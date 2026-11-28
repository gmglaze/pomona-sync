"""The job manager: the device queue (one job at a time, each in its own signed session that never moves the sync
anchor), the preview pool beside it, the job registry (contract C5), the queue carried over between runs, and the
watcher that notices the iPod being plugged in."""

import asyncio
import json
import logging
import queue
import shutil
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import config, jobs, library
from ..core import albumcheck, cover, fsutil, tagclean, tagwriteback
from ..core.atcsync import SyncError
from . import album, kinds, pipeline
from .model import Job

log = logging.getLogger("pomona")


class Manager:
    def __init__(
        self,
        art: library.ArtFetcher = None,
        fake_device: bool = False,
        wait_for_device: bool = False,
        keep_queue: bool = False,
    ):
        """wait_for_device: a job whose turn comes while the iPod is unplugged (or iTunes is open) waits for it instead
        of failing. keep_queue: jobs not yet started are saved, and come back the next time the app starts."""
        self._jobs, self.q, self.art, self.fake = {}, queue.Queue(), art, fake_device
        self._jobs_lock = threading.RLock()  # the registry is read by the API and the updater while jobs are added
        self.wait_for_device, self.keep_queue = wait_for_device, keep_queue
        self._qlock = threading.Lock()
        self.previews = ThreadPoolExecutor(2, thread_name_prefix="preview")
        self.snapshot = library.load_snapshot()
        self.device = {"connected": False, "name": None, "checked": None, "error": None}
        self.busy = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name="jobs").start()
        if keep_queue:
            self._restore_queue()

    # ---- the job registry (contract C5): only ever read through a copy -----------------------------------
    @property
    def jobs(self) -> dict:
        """A copy of the registry (id -> Job), safe to iterate from any thread."""
        with self._jobs_lock:
            return dict(self._jobs)

    def list_jobs(self) -> list:
        """Every job the app still holds, oldest first: a copy, safe to iterate from any thread."""
        with self._jobs_lock:
            return sorted(self._jobs.values(), key=lambda j: j.id)

    def get_job(self, job_id: int):
        with self._jobs_lock:
            return self._jobs.get(job_id)

    def _register(self, job):
        with self._jobs_lock:
            self._jobs[job.id] = job
            done = [j for j in sorted(self._jobs.values(), key=lambda j: j.id) if j.state not in jobs.ACTIVE]
            for j in done[: max(0, len(done) - jobs.KEEP_FINISHED)]:
                del self._jobs[j.id]

    # ---- a queue that survives restarts --------------------------------------------------------------------
    def _save_queue(self):
        if not self.keep_queue:
            return
        with self._qlock:
            todo = [
                {"kind": j.kind, "title": j.title, "params": j.params, "created": j.created}
                for j in self.list_jobs()
                if j.device and j.kind in jobs.CARRY_KINDS and j.state in jobs.PENDING and not j.cancelled
            ]
            try:
                fsutil.atomic_write_json(config.DATA / "queue.json", todo)
            except OSError as e:
                log.warning("could not save the job queue: %s", e)

    def _restore_queue(self):
        f = config.DATA / "queue.json"
        try:
            todo = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        except (OSError, ValueError) as e:
            log.warning("could not read the saved job queue (%s); starting with an empty queue", e)
            todo = []
        for t in todo if isinstance(todo, list) else []:
            try:
                if t.get("kind") not in jobs.DEVICE_KINDS:
                    log.warning("skipping a saved job of unknown kind %r", t.get("kind"))
                    continue
                j = jobs.Job(t["kind"], t.get("title") or t["kind"], t.get("params") or {})
                j.say("carried over from the last time the app was open; it runs when the iPod is ready (or cancel it)")
                self.submit(j)
            except Exception as e:  # one bad entry must not stop the others
                log.warning("skipping a saved job that can't be read back (%r): %s", t, e)

    def cancel(self, job_id: int) -> bool:
        j = self.get_job(job_id)
        if not j or j.state not in jobs.PENDING:
            return False
        j.cancelled = True
        if j.state == "queued":
            j.state = "cancelled"
            j.say("cancelled")
            j.finished = time.time()
        self._save_queue()
        return True

    def _device_ready(self):
        if self.fake:
            return True, None
        if jobs.itunes_running():
            return False, "iTunes is open"
        d = self.poll_device() if not self.busy.locked() else self.device
        return bool(d.get("connected")), (None if d.get("connected") else "the iPod isn't plugged in")

    def _await_device(self, job) -> bool:
        """Hold a job until the iPod is plugged in and iTunes is closed. False if it was cancelled meanwhile."""
        said = None
        while True:
            if job.cancelled:
                return False
            ok, why = self._device_ready()
            if ok:
                if said:
                    job.say("the iPod is ready; starting")
                return True
            if not self.wait_for_device:
                raise SyncError(
                    "iTunes is running. Quit iTunes, then try again."
                    if why == "iTunes is open"
                    else "The iPod isn't plugged in."
                )
            if why != said:
                job.state = "waiting"
                job.say(f"waiting: {why}; this runs as soon as the iPod is ready (nothing is lost)")
                said = why
                config.share_state()
            time.sleep(2)

    # ---- queue -------------------------------------------------------------------------------------------
    def submit(self, job: Job) -> Job:
        if job.kind not in (jobs.DEVICE_KINDS if job.device else jobs.LOCAL_KINDS):
            raise ValueError(f"unknown {'device' if job.device else 'local'} job kind: {job.kind!r}")
        self._register(job)
        if job.device:
            self.q.put(job)
            self._save_queue()
        else:
            self.previews.submit(self._run, job)
        return job

    def run_now(self, job: Job) -> Job:
        """For the command line: run in this thread."""
        if job.kind not in jobs.DEVICE_KINDS | jobs.LOCAL_KINDS:
            raise ValueError(f"unknown job kind: {job.kind!r}")
        self._register(job)
        self._run(job)
        return job

    def _worker(self):
        """The device queue: one job at a time, for as long as the app runs. Nothing a job does can end it."""
        while True:
            try:
                job = self.q.get()
                if job.cancelled:
                    continue
                self._run(job)
            except Exception:
                log.exception("job worker: unexpected error (the queue carries on)")

    def _run(self, job: Job):
        try:
            fn = self._job_runner(job)
            if job.device and not self._await_device(job):
                job.state = "cancelled"
                job.say("cancelled")
                job.finished = time.time()
                self._save_queue()
                return
            job.state, job.started = "running", time.time()
            self._save_queue()
            if job.device:
                with self.busy:
                    if self.art:
                        self.art.paused.set()
                    try:
                        job.result = asyncio.run(fn())
                    finally:
                        if self.art:
                            self.art.paused.clear()
                            self.art.reset()
            else:
                job.result = fn()
            job.state = "done"
        except Exception as e:
            job.state, job.error = "failed", f"{type(e).__name__}: {e}"
            job.say(f"STOPPED: {job.error}")
            if not isinstance(e, SyncError):
                job.result = {"trace": traceback.format_exc()}
        self._clean_up(job)
        job.finished = time.time()
        if job.device:
            self._save_queue()
        job.report()
        config.share_state()

    def _job_runner(self, job):
        """What runs a job: a device kind's DeviceJob through the device pipeline, a local kind's function."""
        if job.kind in kinds.DEVICE:
            return lambda: pipeline.run(self, job, kinds.DEVICE[job.kind])
        if job.kind in kinds.LOCAL:
            return lambda: kinds.LOCAL[job.kind](self, job)
        fn = getattr(self, f"_job_{job.kind}")  # a kind not yet moved to jobs/kinds
        return lambda: fn(job)

    def _clean_up(self, job):
        """A job's working copies go when it ends (a full copy of every album sent used to stay in work forever):
        a dropped selection's staging copies, the cleaned copies of a send or replace, a preview's copies and any
        temporary folder the job registered. Kept only when a failed write-back still needs the cleaned copies."""
        paths = [config.WORK / "selection" / f"{job.id}", config.WORK / "preview" / f"{job.id}", *job.temp_paths]
        if not job.keep_work:
            paths += [config.WORK / f"send_{job.uid}", config.WORK / f"replace_{job.uid}"]
        for p in paths:
            try:
                shutil.rmtree(p)
            except FileNotFoundError:
                pass
            except OSError as e:
                log.warning("could not remove the working folder %s: %s", p, e)

    # ---- device -----------------------------------------------------------------------------------------
    def _ipod(self, job, backup=True):
        d = config.BACKUPS / f"ipod_backup_{job.uid}" if backup else config.SNAP / "db"  # a plain read is not a backup
        if self.fake:
            from ..fakeipod import FakeIpod

            return FakeIpod(d, job.say)
        return jobs.Ipod(d, job.say)

    def light_check(self):
        """Every few minutes when idle: re-read the library only if the iPod's database changed (e.g. songs
        deleted or played on the iPod itself)."""
        if self.fake or self.busy.locked():
            return False

        async def probe():
            from pymobiledevice3 import usbmux
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.afc import AfcService

            usb = [x for x in await usbmux.list_devices() if str(x.connection_type).upper().startswith("USB")]
            if len(usb) != 1:
                return None
            ld = await create_using_usbmux(serial=usb[0].serial, autopair=False)
            async with AfcService(ld) as afc:
                return await pipeline.db_stamp(afc)

        try:
            now = asyncio.run(probe())
        except Exception:
            return False
        if now and now != getattr(self, "db_stamp", None):
            self.submit(jobs.Job("refresh", "Read the iPod's library (it changed)", {"auto": True}))
            return True
        return False

    # ---- album: preview and send ---------------------------------------------------------------------------
    def _prepare(self, job, src: Path, dbdir: Path, work: Path, remove_missing=False):
        lg = (lambda a: jobs.library_genre(dbdir, a)) if dbdir else None
        prep = album.prepare(job, src, work, lg, job.say)
        ip_rows, pl = album.plan_against(job, prep, dbdir, remove_missing)
        return prep.rules, prep.opts, prep.checks, prep.rep, prep.rows, prep.names, ip_rows, pl

    def _job_audit(self, job):
        """The mp3tag / Desiccate replacement for library folders: check (and with write=True fix in place) every album
        folder against the tag policy. Offline unless full=True (Apple's catalogue and the lyrics screen add titles and
        explicit flags). params: folder, recursive, write, full."""
        root = Path(job.params["folder"])
        if not root.is_dir():
            raise SyncError(f"not a folder: {root}")
        rules = config.rules()
        if not job.params.get("full"):
            rules = {
                **rules,
                "catalog": {**rules.get("catalog", {}), "enabled": False},
                "lyrics_check": {"enabled": False},
            }
        folders = [root] if not job.params.get("recursive") else sorted({p.parent for p in root.rglob("*.mp3")})
        folders = [f for f in folders if any(f.glob("*.mp3"))]
        job.tracks = sum(len(list(f.glob("*.mp3"))) for f in folders)
        job.say(
            f"{'fixing' if job.params.get('write') else 'checking'} {len(folders)} "
            f"album folder{'s' if len(folders) != 1 else ''}, "
            f"{job.tracks} songs, against tag policy v{tagclean.POLICY_VERSION}"
            + ("" if job.params.get("full") else " (offline)")
        )
        out, totals = [], {"folders": len(folders), "songs": 0, "songs_changed": 0, "problems": 0, "written": 0}
        for i, src in enumerate(folders, 1):
            work = config.WORK / "audit" / f"{job.id}_{i}"
            entry = {"folder": str(src), "songs": 0, "changed": [], "problem": None}
            try:
                if work.exists():
                    shutil.rmtree(work)
                opts, _ = albumcheck.decide(src, rules, cache_dir=config.CACHE, log=lambda m: None)
                rep = tagclean.clean_album(src, work, opts)
                entry["album"], entry["album_artist"] = rep["album"], rep["album_artist"]
                entry["songs"] = len(rep["tracks"])
                for t in rep["tracks"]:
                    ch = [c for c in t["changes"] if not c.startswith("WARNING")]
                    if ch:
                        entry["changed"].append({"file": t["file"], "out_file": t["out_file"], "changes": ch})
                    warn = [c for c in t["changes"] if c.startswith("WARNING")]
                    if warn:
                        entry.setdefault("warnings", []).append(f"{t['file']}: {'; '.join(warn)}")
                if job.params.get("write") and entry["changed"]:
                    names = {t["out_file"]: t["file"] for t in rep["tracks"]}
                    for t in rep["tracks"]:  # only the files that change are written back
                        if not any(c["file"] == t["file"] for c in entry["changed"]):
                            (work / t["out_file"]).unlink()
                    try:
                        wb = tagwriteback.write_back(
                            work, src, jobs.tag_backup_dir(job), names=names, log=lambda m: None
                        )
                    except tagwriteback.WriteBackError as e:
                        wb = e.done
                        entry["problem"] = f"write-back stopped: {e}"
                        totals["problems"] += 1
                    entry["written"] = sum(1 for w in wb if w.get("verified"))
                    totals["written"] += entry["written"]
            except Exception as e:
                entry["problem"] = f"{type(e).__name__}: {e}"
                totals["problems"] += 1
            finally:
                shutil.rmtree(work, ignore_errors=True)
            totals["songs"] += entry["songs"]
            totals["songs_changed"] += len(entry["changed"])
            line = f"  {src.name}: " + (
                f"PROBLEM {entry['problem']}"
                if entry["problem"]
                else f"{len(entry['changed'])} of {entry['songs']} songs need changes"
                + (f", {entry.get('written', 0)} fixed" if job.params.get("write") else "")
            )
            job.say(line)
            out.append(entry)
        job.say(
            f"{totals['songs_changed']} of {totals['songs']} songs need changes in {totals['folders']} folders; "
            f"{totals['problems']} folder(s) with a problem"
            + (
                f"; {totals['written']} songs fixed, old tags saved in {jobs.tag_backup_dir(job)}"
                if job.params.get("write")
                else ""
            )
        )
        job.verdict = (
            "PASS" if not totals["problems"] and (job.params.get("write") or not totals["songs_changed"]) else "CHECK"
        )
        return {"totals": totals, "folders": out, "policy_version": tagclean.POLICY_VERSION}

    def _job_preview(self, job):
        src = Path(job.params["folder"])
        if not src.is_dir():
            raise SyncError(f"not a folder: {src}")
        dbdir = jobs.latest_backup()
        work = config.WORK / "preview" / f"{job.id}"
        _, _, checks, rep, rows, names, _ip_rows, pl = self._prepare(
            job, src, dbdir, work, job.params.get("remove_missing", False)
        )
        art = None
        for r in rows:
            data = cover.front_cover(Path(r["path"]).read_bytes())
            if data:
                import base64

                art = "data:image/jpeg;base64," + base64.b64encode(library._thumb(data, 300)).decode()
                break
        changes = {
            t["out_file"]: [
                c for c in t["changes"] if not c.startswith(("removed GEOB", "removed PRIV", "removed MCDI"))
            ]
            for t in rep["tracks"]
        }
        tracks = [
            {
                "n": r["track"],
                "title": r["title"],
                "artist": r["artist"],
                "ms": r["total_time_ms"],
                "kbps": r["bit_rate"],
                "file": names.get(Path(r["path"]).name, Path(r["path"]).name),
                "changes": changes.get(Path(r["path"]).name, []),
            }
            for r in rows
        ]
        shutil.rmtree(work, ignore_errors=True)
        verb = {"new": "new album", "update": "already on the iPod"}[pl["mode"]]
        job.say(f"'{rep['album']}' by {rep['album_artist']}: {len(rows)} tracks, {verb}; plan {pl['counts']}")
        job.verdict = "READY"
        return {
            "folder": str(src),
            "files": job.params.get("files") or None,
            "album": rep["album"],
            "album_artist": rep["album_artist"],
            "genre": rep["genre"],
            "year": rep["year"],
            "cover": art,
            "tracks": tracks,
            "plan": pl,
            "checks": {k: checks.get(k) for k in ("flags", "notes", "titles", "explicit")},
            "catalog": (checks.get("catalog") or {}).get("collection"),
            "snapshot_from": dbdir.name if dbdir else None,
        }

    # ---- device presence ------------------------------------------------------------------------------------
    def poll_device(self):
        if self.fake:
            self.device.update(
                connected=True,
                name=(self.snapshot or {}).get("device", {}).get("DeviceName") or "Test iPod",
                checked=time.time(),
                error=None,
            )
            return self.device

        async def probe():
            from pymobiledevice3 import usbmux

            return [x for x in await usbmux.list_devices() if str(x.connection_type).upper().startswith("USB")]

        try:
            usb = asyncio.run(probe())
            self.device.update(
                connected=len(usb) == 1, count=len(usb), error=None if len(usb) <= 1 else "more than one device"
            )
            if usb and not self.device.get("name"):
                self.device["name"] = (self.snapshot or {}).get("device", {}).get("DeviceName")
        except Exception as e:
            self.device.update(connected=False, error=f"Apple's device service isn't reachable ({type(e).__name__})")
        self.device["checked"] = time.time()
        return self.device

    def watch(self, every=3.0, auto_refresh=True):
        def loop():
            was, last_check = False, time.time()
            while True:
                if not self.busy.locked():
                    d = self.poll_device()
                    idle = not any(j.state in jobs.ACTIVE and j.device for j in self.list_jobs())
                    if d["connected"] and not was and auto_refresh and idle:
                        self.submit(jobs.Job("refresh", "Read the iPod's library", {}))
                        last_check = time.time()
                    mins = float(config.settings().get("auto_refresh_minutes", 5) or 0)
                    if d["connected"] and was and idle and mins > 0 and time.time() - last_check > mins * 60:
                        last_check = time.time()
                        self.light_check()
                    was = d["connected"]
                time.sleep(every)

        threading.Thread(target=loop, daemon=True, name="watch").start()
