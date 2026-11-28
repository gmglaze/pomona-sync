"""Jobs: everything that touches the iPod runs here, one at a time, each in its own signed session that never
moves the sync anchor. Previews (no iPod needed) run beside the queue.

Device jobs: refresh, send (new album, or update an album already on the iPod), replace, remove.
Every device job backs up the iPod's database first, reads the iPod back afterwards and verifies."""

import asyncio
import datetime
import itertools
import json
import logging
import os
import queue
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, library, syncplan
from .core import albumcheck, cover, fsutil, plan, tagclean, tagwriteback
from .core.atcsync import SyncError
from .core.ipodsession import Ipod

_ids = itertools.count(1)
log = logging.getLogger("pomona")

# Every kind of job there is (contract C4): the device queue takes DEVICE_KINDS, previews take LOCAL_KINDS,
# and anything else is refused on submit and skipped when an old queue.json is read back.
DEVICE_KINDS = frozenset({"refresh", "send", "replace", "remove", "renumber", "fix_covers", "flag_explicit"})
LOCAL_KINDS = frozenset({"preview", "audit"})
KEEP_FINISHED = 200  # finished jobs kept in memory (their reports stay on disk)


def stamp():
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def new_uid() -> str:
    """A job's unique id (contract C2): the time it was created, which keeps ids sorted by time, plus a random
    suffix, so two jobs created in the same second never share a backup, report or working folder."""
    return f"{stamp()}_{secrets.token_hex(3)}"


def tag_backup_dir(job) -> Path:
    return config.REPORTS / "tag_backups" / job.uid


IS_WINDOWS = os.name == "nt"
_itunes = {"at": 0.0, "running": False}
_itunes_lock = threading.Lock()


def itunes_running(max_age: float = 5.0) -> bool:
    """Whether iTunes is open. Asked on every status poll (every 1.5 s), so the answer is kept for max_age seconds
    instead of starting a tasklist process each time."""
    if not IS_WINDOWS:
        return False
    with _itunes_lock:
        if time.monotonic() - _itunes["at"] < max_age:
            return _itunes["running"]
        try:
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq iTunes.exe"],
                check=False,
                capture_output=True,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            running = "itunes.exe" in out.lower()
        except Exception as e:
            log.warning("could not ask Windows whether iTunes is open: %s", e)
            running = False
        _itunes.update(at=time.monotonic(), running=running)
        return running


def latest_backup() -> Path:
    ds = sorted(
        (p for p in config.BACKUPS.iterdir() if (p / "MediaLibrary.sqlitedb").exists()),
        key=lambda p: p.name,
        reverse=True,
    )
    return ds[0] if ds else None


def library_genre(dbdir, artist):
    c, tmp = plan.open_copy(dbdir)
    try:
        rows = c.execute(
            """select g.genre, count(*) from item i join item_artist ia on ia.item_artist_pid=i.item_artist_pid
               join genre g on g.genre_id=i.genre_id where lower(ia.item_artist) like ? and g.genre != ''
               group by 1 order by 2 desc""",
            (f"%{(artist or '').lower()}%",),
        ).fetchall()
        return (rows[0][0] if rows else None), rows[:5]
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _songs_in(kind, params):
    """A first count of the songs a job covers, before it has read anything."""
    p = params or {}
    try:
        if kind in ("preview", "send"):
            return len(p["files"]) if p.get("files") else len(list(Path(p["folder"]).glob("*.mp3")))
        if kind == "remove":
            return len(p.get("ids") or [])
        if kind == "replace":
            return 1
        if kind == "renumber":
            return len(p.get("numbers") or {})
        if kind == "fix_covers":
            return len(p.get("images") or p.get("ids") or [])
    except Exception:
        pass
    return 0


class Job:
    def __init__(self, kind, title, params, device=True):
        self.id, self.kind, self.title, self.params, self.device = next(_ids), kind, title, params, device
        self.state, self.verdict, self.error, self.result = "queued", None, None, None
        self.log, self.created, self.started, self.finished = [], time.time(), None, None
        self.uid = new_uid()
        self.stamp = self.uid[:15]  # the time part, for display
        self.tracks = _songs_in(kind, params)  # songs this job works on; refined once the job knows exactly
        self.cancelled = False
        self.temp_paths = []  # working folders removed when the job ends, whatever happens
        self.keep_work = False  # set when a failed write-back leaves the cleaned copies needed

    def say(self, m):
        line = f"{datetime.datetime.now():%H:%M:%S} {m}"
        self.log.append(line)
        if self.listener:
            self.listener(self, line)

    listener = None

    def view(self, full=False):
        v = {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "state": self.state,
            "verdict": self.verdict,
            "error": self.error,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "tracks": self.tracks,
            "log": self.log if full else self.log[-6:],
        }
        if full:
            v["result"] = self.result
            v["params"] = self.params
        return v

    def report(self):
        try:
            fsutil.atomic_write_json(config.REPORTS / f"{self.kind}_{self.uid}.json", self.view(full=True), indent=2)
        except (OSError, TypeError, ValueError) as e:
            log.warning("could not save the report of job %s: %s", self.uid, e)


PENDING = ("queued", "waiting")
ACTIVE = ("queued", "waiting", "running")
CARRY_KINDS = (
    "send",
    "remove",
    "replace",
    "renumber",
    "fix_covers",
    "flag_explicit",
)  # iPod changes worth keeping across restarts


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
            done = [j for j in sorted(self._jobs.values(), key=lambda j: j.id) if j.state not in ACTIVE]
            for j in done[: max(0, len(done) - KEEP_FINISHED)]:
                del self._jobs[j.id]

    # ---- a queue that survives restarts --------------------------------------------------------------------
    def _save_queue(self):
        if not self.keep_queue:
            return
        with self._qlock:
            todo = [
                {"kind": j.kind, "title": j.title, "params": j.params, "created": j.created}
                for j in self.list_jobs()
                if j.device and j.kind in CARRY_KINDS and j.state in PENDING and not j.cancelled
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
                if t.get("kind") not in DEVICE_KINDS:
                    log.warning("skipping a saved job of unknown kind %r", t.get("kind"))
                    continue
                j = Job(t["kind"], t.get("title") or t["kind"], t.get("params") or {})
                j.say("carried over from the last time the app was open; it runs when the iPod is ready (or cancel it)")
                self.submit(j)
            except Exception as e:  # one bad entry must not stop the others
                log.warning("skipping a saved job that can't be read back (%r): %s", t, e)

    def cancel(self, job_id: int) -> bool:
        j = self.get_job(job_id)
        if not j or j.state not in PENDING:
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
        if itunes_running():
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
        if job.kind not in (DEVICE_KINDS if job.device else LOCAL_KINDS):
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
        if job.kind not in DEVICE_KINDS | LOCAL_KINDS:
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
            fn = getattr(self, f"_job_{job.kind}")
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
                        job.result = asyncio.run(fn(job))
                    finally:
                        if self.art:
                            self.art.paused.clear()
                            self.art.reset()
            else:
                job.result = fn(job)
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
            from .fakeipod import FakeIpod

            return FakeIpod(d, job.say)
        return Ipod(d, job.say)

    async def _space(self, ip):
        try:
            info = await ip.afc.get_device_info()
            return {"total": int(info.get("FSTotalBytes", 0)), "free": int(info.get("FSFreeBytes", 0))}
        except Exception:
            return {}

    def _new_snapshot(self, dbdir, ip, space):
        snap = library.build_snapshot(dbdir, device=ip.device, space=space)
        library.save_snapshot(snap)
        self.snapshot = snap
        return snap["stats"]

    async def _job_refresh(self, job):
        async with self._ipod(job, backup=False) as ip:
            space = await self._space(ip)
            st = self._new_snapshot(ip.bdir, ip, space)
            job.say(
                f"library: {st['songs']} songs in {st['albums']} albums; {st['missing_art']} without a cover; "
                f"{st['empty_album_records']} empty album records"
            )
            job.verdict = "PASS"
            self.db_stamp = await self._db_stamp(ip.afc)
        return {"stats": st}

    async def _db_stamp(self, afc):
        """Size and time of the iPod's database files: a cheap way to tell whether its library changed."""
        out = []
        for f in ("iTunes_Control/iTunes/MediaLibrary.sqlitedb", "iTunes_Control/iTunes/MediaLibrary.sqlitedb-wal"):
            try:
                st = await afc.stat(f)
                out.append((st.get("st_size"), str(st.get("st_mtime"))))
            except Exception:
                out.append(None)
        return out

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
                return await self._db_stamp(afc)

        try:
            now = asyncio.run(probe())
        except Exception:
            return False
        if now and now != getattr(self, "db_stamp", None):
            self.submit(Job("refresh", "Read the iPod's library (it changed)", {"auto": True}))
            return True
        return False

    # ---- iPod-only fixes -----------------------------------------------------------------------------------
    async def _job_flag_explicit(self, job):
        """Set the iPod's own explicit / clean flag (the Music app's E badge)
        from the EXPLICIT / CLEAN title markers."""
        async with self._ipod(job) as ip:
            c, tmp = plan.open_copy(ip.bdir)
            try:
                rows = c.execute("""select s.sync_id, e.title, e.content_rating
                                    from item i join item_extra e using(item_pid)
                                    join item_store s using(item_pid) where i.media_type = 8""").fetchall()
            finally:
                c.close()
                shutil.rmtree(tmp, ignore_errors=True)
            wrong = [
                (sid, t, plan.content_rating(t))
                for sid, t, cr in rows
                if plan.content_rating(t) and plan.content_rating(t) != (cr or 0)
            ]
            todo = [x for x in wrong if x[0]]  # sync id 0: a song this computer didn't sync, which it can't address
            if len(todo) < len(wrong):
                job.say(f"{len(wrong) - len(todo)} songs this computer didn't sync are left alone")
            job.tracks = len(todo)
            if job.params.get("ids"):
                todo = [x for x in todo if str(x[0]) in {str(i) for i in job.params["ids"]}]
            if not todo:
                job.say("every EXPLICIT / CLEAN song is already flagged on the iPod")
                job.verdict = "PASS"
                return {"flagged": 0}
            job.say(
                f"flagging {sum(1 for x in todo if x[2] == 1)} explicit and "
                f"{sum(1 for x in todo if x[2] == 2)} clean songs on the iPod"
            )
            ops = [plan.db_info_op(ip.db)] + [
                {"operation": "update_track", "pid": int(sid), "item": {"content_rating": cr}} for sid, _, cr in todo
            ]
            await ip.run(ops, {})
            d = await ip.reread()
            try:
                c, tmp = plan.open_copy(d)
                try:
                    after = dict(
                        c.execute(
                            "select s.sync_id, e.content_rating from item_extra e join item_store s using(item_pid)"
                        ).fetchall()
                    )
                finally:
                    c.close()
                    shutil.rmtree(tmp, ignore_errors=True)
                db2 = plan.read_db(d)
                self._new_snapshot(d, ip, await self._space(ip))
            finally:
                shutil.rmtree(d, ignore_errors=True)
            ok = sum(1 for sid, _, cr in todo if after.get(sid) == cr)
            job.verdict = "PASS" if ok == len(todo) and db2["anchor"] == ip.anchor else "CHECK"
            job.say(f"flag set on {ok} of {len(todo)} songs; anchor {db2['anchor']} -> {job.verdict}")
        config.prune_backups()
        return {"flagged": ok, "of": len(todo)}

    async def _job_fix_covers(self, job):
        """Give cover-less songs a cover: the same song elsewhere on the iPod first, then Apple's art for the album
        (or the single), never a remix's art for an original (titles must match exactly, remix text included).
        params {"images": {sync_id: image path}} sets (or replaces) covers from your own image files instead."""
        import urllib.request

        from .core import catalog

        async with self._ipod(job) as ip:
            rows = plan.find_items(ip.bdir)
            c, tmp = plan.open_copy(ip.bdir)
            try:
                rel = dict(
                    c.execute("select artwork_token, relative_path from artwork where relative_path is not null")
                )
            finally:
                c.close()
                shutil.rmtree(tmp, ignore_errors=True)
            images = {str(k): v for k, v in (job.params.get("images") or {}).items()}
            want = set(images) or {str(i) for i in job.params.get("ids") or []}
            missing = [
                t
                for t in rows
                if t["sync_id"]
                and (
                    str(t["sync_id"]) in images
                    or (not images and not t["art_token"] and (not want or str(t["sync_id"]) in want))
                )
            ]
            if images and len(missing) != len(images):
                raise SyncError(f"{len(images) - len(missing)} of the songs are no longer on the iPod")
            before_art = {t["sync_id"]: t["art_token"] for t in missing}
            job.tracks = len(missing)
            donors = {}
            for t in rows:
                if t["art_token"] and str(t["art_token"]) in {str(k) for k in rel}:
                    donors.setdefault((catalog.title_key(t["title"]), catalog.title_key(t["artist"])), []).append(t)
            relk = {str(k): v for k, v in rel.items()}
            found, why = {}, {}
            for t in missing:
                if str(t["sync_id"]) in images:
                    src = Path(images[str(t["sync_id"])])
                    found[t["sync_id"]] = src.read_bytes()  # noqa: ASYNC240 - WP15 moves file I/O out of the device session
                    why[t["sync_id"]] = f"your image {src.name}"
                    continue
                for d in donors.get((catalog.title_key(t["title"]), catalog.title_key(t["artist"])), []):
                    if abs((d["total_time_ms"] or 0) - (t["total_time_ms"] or 0)) > 2500:
                        continue
                    for base in ("iTunes_Control/iTunes/Artwork/Originals", "iTunes_Control/Artwork/Originals"):
                        p = f"{base}/{relk[str(d['art_token'])]}"
                        if await ip.afc.exists(p):
                            found[t["sync_id"]] = await ip.afc.get_file_contents(p)
                            why[t["sync_id"]] = f"same song in '{d['album']}'"
                            break
                    if t["sync_id"] in found:
                        break
            left = [t for t in missing if t["sync_id"] not in found]
            by_album = {}
            for t in left:
                by_album.setdefault((t["album"], t["album_artist"]), []).append(t)

            def fetch(url):
                req = urllib.request.Request(url, headers={"User-Agent": catalog.UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return r.read()

            for (album, aa), ts in by_album.items():
                allin = [x for x in rows if x["album"] == album and x["album_artist"] == aa]
                local = [
                    {
                        "n": x["track"] or i + 1,
                        "title": x["title"],
                        "artist": x["artist"],
                        "duration": (x["total_time_ms"] or 0) / 1000,
                    }
                    for i, x in enumerate(allin)
                ]
                res = await asyncio.to_thread(
                    catalog.lookup_album, aa or (ts[0]["artist"] or ""), album, local, config.CACHE
                )
                if res.get("ok") and res["collection"].get("artwork600"):
                    try:
                        data = await asyncio.to_thread(fetch, res["collection"]["artwork600"])
                        for t in ts:
                            found[t["sync_id"]] = data
                            why[t["sync_id"]] = f"Apple's cover for '{res['collection']['name']}'"
                        continue
                    except Exception as e:
                        job.say(f"  could not fetch Apple's cover for '{album}' ({e})")
                for t in ts:
                    r1 = await asyncio.to_thread(
                        catalog.lookup_tracks,
                        [
                            {
                                "n": 1,
                                "title": t["title"],
                                "artist": t["artist"],
                                "duration": (t["total_time_ms"] or 0) / 1000,
                            }
                        ],
                        config.CACHE,
                    )
                    hit = (r1.get("tracks") or {}).get(1)
                    if hit and hit.get("artwork600"):
                        try:
                            found[t["sync_id"]] = await asyncio.to_thread(fetch, hit["artwork600"])
                            why[t["sync_id"]] = f"Apple's cover for '{hit['album']}'"
                        except Exception:
                            pass
            for t in missing:
                job.say(
                    f"  {t['album']} #{t['track'] or 0:02d} {t['title']}: "
                    + (why.get(t["sync_id"]) or "no cover found (update it from its folder)")
                )
            if not found:
                job.verdict = "CHECK" if missing else "PASS"
                return {"fixed": 0, "missing": len(missing)}
            alloc = plan.art_id_allocator(ip.db, ip.artdb_next, state_file=config.state_file())
            ops, assets = [plan.db_info_op(ip.db)], {}
            for sid, data in found.items():
                jpg, _ = cover.normalise(data)
                ops.append(
                    {
                        "operation": "update_track",
                        "pid": int(sid),
                        "item": {"artwork_cache_id": alloc(), "artwork_checksum": len(jpg) + 1},
                    }
                )
                assets[str(sid)] = {"audio": None, "art": jpg}
            await ip.run(ops, assets)
            d = await ip.reread()
            try:
                after = {t["sync_id"]: t for t in plan.find_items(d)}
                db2 = plan.read_db(d)
                self._new_snapshot(d, ip, await self._space(ip))
            finally:
                shutil.rmtree(d, ignore_errors=True)
            ok = sum(
                1
                for sid in found
                if after.get(sid, {}).get("art_token")
                and (not before_art.get(sid) or after[sid]["art_token"] != before_art[sid])
            )
            job.verdict = "PASS" if ok == len(found) and db2["anchor"] == ip.anchor else "CHECK"
            job.say(
                f"covers added to {ok} of {len(found)}; {len(missing) - len(found)} still without; "
                f"anchor {db2['anchor']} -> {job.verdict}"
            )
        config.prune_backups()
        return {"fixed": ok, "found": len(found), "missing": len(missing)}

    # ---- album: preview and send ---------------------------------------------------------------------------
    def _selection(self, job, src: Path) -> Path:
        """A drop of some songs, not the whole folder: params["files"] names them. Copies of just those songs (and the
        folder's images) go to a staging folder that the checks and the cleaner read; write-back still targets the
        real files, since the cleaned copies keep the source names."""
        files = job.params.get("files") or []
        if not files:
            return src
        missing = [f for f in files if not (src / f).is_file()]
        if missing:
            raise SyncError(f"not found in {src.name}: {', '.join(missing)}")
        stage = config.WORK / "selection" / f"{job.id}"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True)
        for f in files:
            shutil.copy2(src / f, stage / f)
        for img in list(src.glob("*.jpg")) + list(src.glob("*.jpeg")) + list(src.glob("*.png")):
            shutil.copy2(img, stage / img.name)
        job.say(
            f"{len(files)} selected song{'s' if len(files) != 1 else ''} from {src.name}; "
            "the album's other songs on the iPod stay as they are"
        )
        return stage

    def _prepare(self, job, src: Path, dbdir: Path, work: Path, remove_missing=False):
        partial = bool(job.params.get("files"))
        if partial:
            remove_missing = False  # a selection never removes the songs it leaves out
        src = self._selection(job, src)
        rules = config.rules()
        lg = (lambda a: library_genre(dbdir, a)) if dbdir else None
        opts, checks = albumcheck.decide(
            src, rules, genre_arg=job.params.get("genre"), library_genre=lg, cache_dir=config.CACHE, log=job.say
        )
        if work.exists():
            shutil.rmtree(work)
        rep = tagclean.clean_album(src, work, opts)
        rows = plan.read_album_folder(work)
        names = {t["out_file"]: t["file"] for t in rep["tracks"]}
        sizes = {}
        for r in rows:
            p = Path(r["path"])
            sizes[r["path"]] = {p.stat().st_size, (src / names.get(p.name, p.name)).stat().st_size}
            r["has_cover"] = bool(cover.front_cover(p.read_bytes()))
        ip_rows = syncplan.ipod_album(dbdir, rep["album"], rep["album_artist"]) if dbdir else []
        pl = syncplan.plan_album(rows, sizes, ip_rows, remove_missing=remove_missing)
        job.tracks = len(rows) + sum(1 for a in pl["actions"] if a["action"] == "remove")
        if partial:
            if pl["mode"] == "update" and not pl["album_id"]:
                raise SyncError(
                    f"'{rep['album']}' is split into several albums on the iPod; "
                    "drop the whole album folder to rebuild it as one"
                )
            for a in pl["actions"]:
                if a["action"] == "keep":
                    a["reasons"] = ["not in this selection"]
            checks["notes"] = [n for n in checks.get("notes") or [] if not n.startswith("Apple's album also has")]
            pl["partial"] = len(rows)
        return rules, opts, checks, rep, rows, names, ip_rows, pl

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
                        wb = tagwriteback.write_back(work, src, tag_backup_dir(job), names=names, log=lambda m: None)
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
                f"; {totals['written']} songs fixed, old tags saved in {tag_backup_dir(job)}"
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
        dbdir = latest_backup()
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

    async def _job_send(self, job):
        src = Path(job.params["folder"])
        if not src.is_dir():  # noqa: ASYNC240 - WP15 moves file I/O out of the device session
            raise SyncError(f"not a folder: {src}")
        async with self._ipod(job) as ip:
            work = config.WORK / f"send_{job.uid}"
            rules, _opts, checks, rep, rows, names, ip_rows, pl = self._prepare(
                job, src, ip.bdir, work, job.params.get("remove_missing", False)
            )
            rebuild = not pl.get("partial") and (
                bool(job.params.get("rebuild")) or (pl["mode"] == "update" and not pl["album_id"])
            )
            db = ip.db
            alloc = plan.art_id_allocator(db, ip.artdb_next, state_file=config.state_file())
            by_path = {r["path"]: r for r in rows}
            ops, assets, expect_gone = [plan.db_info_op(db)], {}, set()
            if pl["mode"] == "new" or rebuild:
                carry = {}
                if rebuild:
                    job.say(
                        f"rebuilding '{rep['album']}' as ONE album ({len(ip_rows)} tracks on the iPod"
                        + (", currently split" if not pl["album_id"] else "")
                        + "); dates added and plays are kept"
                    )
                    old_by_n = {}
                    for t in ip_rows:
                        old_by_n.setdefault(t["track"], t)
                    for r in rows:
                        o = old_by_n.get(r["track"])
                        if o:
                            carry[r["path"]] = _carry(o)
                    ops += plan.plan_deletes(db, ip_rows)[1:]
                    expect_gone = {t["sync_id"] for t in ip_rows}
                elif any(a[1] == rep["album"] and a[2] == rep["album_artist"] and a[4] > 0 for a in db["albums"]):
                    raise SyncError(f"'{rep['album']}' is already on the iPod")
                ins, a2, meta = plan.plan_inserts(db, rows, art_alloc=alloc, carry=carry)
                ops += ins[1:]
                assets.update(a2)
                album_pid = meta["album_pid"]
            else:
                album_pid = pl["album_id"]
                acts = pl["actions"]
                dels = [a for a in acts if a["action"] in ("replace", "remove")]
                old = {t["sync_id"]: t for t in ip_rows}
                if dels:
                    ops += plan.plan_deletes(db, [old[a["ipod_id"]] for a in dels])[1:]
                    expect_gone = {a["ipod_id"] for a in dels}
                new_rows = [by_path[a["path"]] for a in acts if a["action"] in ("add", "replace")]
                if new_rows:
                    carry = {a["path"]: _carry(old[a["ipod_id"]]) for a in acts if a["action"] == "replace"}
                    tc = max((t["track_count"] or 0) for t in ip_rows) if ip_rows else 0
                    ins, a2, _ = plan.plan_inserts(
                        db, new_rows, art_alloc=alloc, album_pid=album_pid, track_count=tc, carry=carry
                    )
                    ops += ins[1:]
                    assets.update(a2)
                for a in acts:
                    if a["action"] != "update":
                        continue
                    r, item = by_path[a["path"]], {}
                    f = a["fields"]
                    if "title" in f:
                        item.update(title=r["title"], sort_name=r["sort_title"] or r["title"])
                    if "artist" in f:
                        item.update(artist=r["artist"], sort_artist=r["sort_artist"] or r["artist"])
                    for k in ("genre", "year", "bpm"):
                        if k in f:
                            item[k] = r[k]
                    if "track" in f:
                        item["track_number"] = r["track"]
                    if "content_rating" in f:
                        item["content_rating"] = r["content_rating"]
                    if f.get("cover"):
                        jpg, _ = cover.normalise(cover.front_cover(Path(r["path"]).read_bytes()))  # noqa: ASYNC240 - WP15 moves file I/O out of the device session
                        item.update(artwork_cache_id=alloc(), artwork_checksum=len(jpg) + 1)
                        assets[str(a["ipod_id"])] = {"audio": None, "art": jpg}
                    ops.append({"operation": "update_track", "pid": int(a["ipod_id"]), "item": item})
            n_ops = len(ops) - 1
            if not n_ops:
                job.say("nothing to change: the iPod already matches the folder")
                job.verdict = "PASS"
                self._new_snapshot(ip.bdir, ip, await self._space(ip))
                return {"plan": pl, "ops": 0}
            for a in assets.values():
                if a.get("audio") and await ip.afc.exists(a["audio"][1]):
                    raise SyncError(f"permanent path already exists: {a['audio'][1]}")
            kinds = {}
            for o in ops[1:]:
                kinds[o["operation"]] = kinds.get(o["operation"], 0) + 1
            mb = sum(Path(a["audio"][0]).stat().st_size for a in assets.values() if a.get("audio")) // 1048576  # noqa: ASYNC240 - WP15 moves file I/O out of the device session
            job.say(f"sending: {kinds} ({mb} MB of audio)")
            session = await ip.run(ops, assets)
            d = await ip.reread()
            try:
                after = syncplan.ipod_album(d, rep["album"], rep["album_artist"])
                db2 = plan.read_db(d)
                leftover = [s for s in expect_gone if s in {t["sync_id"] for t in plan.find_items(d)}]
                space = await self._space(ip)
                self._new_snapshot(d, ip, space)
            finally:
                shutil.rmtree(d, ignore_errors=True)
            want = {r["track"]: r for r in rows}
            got = {}
            for t in after:
                got.setdefault(t["track"], []).append(t)
            problems = []
            if len({t["album_pid"] for t in after}) != 1:
                problems.append(f"{len({t['album_pid'] for t in after})} albums")
            for n, r in want.items():
                g = got.get(n, [])
                if len(g) != 1:
                    problems.append(f"#{n}: {len(g)} tracks")
                    continue
                if g[0]["title"] != r["title"]:
                    problems.append(f"#{n}: title {g[0]['title']!r}")
                if r["has_cover"] and not g[0]["art_token"]:
                    problems.append(f"#{n}: no cover")
            if leftover:
                problems.append(f"{len(leftover)} old track(s) still listed")
            if pl["mode"] == "update" and not rebuild:  # every in-place fix must have taken
                by_id = {t["sync_id"]: t for t in after}
                for a in pl["actions"]:
                    if a["action"] != "update":
                        continue
                    t, r = by_id.get(a["ipod_id"]), by_path[a["path"]]
                    if not t:
                        problems.append(f"#{a['n']}: updated track missing")
                        continue
                    for k in a["fields"]:
                        ok = (
                            bool(t.get("art_token"))
                            if k == "cover"
                            else t["track"] == r["track"]
                            if k == "track"
                            else syncplan.same_value(k, t.get(k), r.get(k))
                        )
                        if not ok:
                            problems.append(f"#{a['n']}: {k} did not update")
            if db2["anchor"] != ip.anchor:
                problems.append(f"anchor moved to {db2['anchor']}")
            job.verdict = "PASS" if not problems else "CHECK"
            job.say(
                f"on the iPod: '{rep['album']}' {len(after)} "
                f"tracks in {len({t['album_pid'] for t in after})} album(s); "
                f"covers {sum(1 for t in after if t['art_token'])}/{len(after)}; "
                f"anchor {db2['anchor']} -> {job.verdict}" + (f" ({'; '.join(problems[:6])})" if problems else "")
            )
            wb = None
            if job.verdict == "PASS" and rules.get("write_back_to_source", True):
                try:
                    wb = tagwriteback.write_back(work, src, tag_backup_dir(job), names=names, log=job.say)
                except Exception as e:
                    job.keep_work = True
                    job.say(f"write-back failed ({e}); the iPod is fine. Close any app using the files and send again.")
        config.prune_backups()
        return {
            "plan": pl,
            "ops": kinds,
            "session": session,
            "problems": problems,
            "write_back": wb,
            "tag_report": rep,
            "checks": {k: checks.get(k) for k in ("flags", "notes")},
        }

    # ---- single tracks ---------------------------------------------------------------------------------------
    async def _job_remove(self, job):
        ids = {str(i) for i in job.params["ids"]}
        async with self._ipod(job) as ip:
            targets = [t for t in plan.find_items(ip.bdir) if str(t["sync_id"]) in ids]
            if len(targets) != len(ids):
                raise SyncError(f"{len(ids) - len(targets)} of the selected tracks are no longer on the iPod")
            for t in targets:
                job.say(f"  removing: {t['album']} #{t['track']:02d} {t['title']} - {t['artist']}")
            await ip.run(plan.plan_deletes(ip.db, targets), {})
            d = await ip.reread()
            try:
                left = [t for t in plan.find_items(d) if str(t["sync_id"]) in ids]
                db2 = plan.read_db(d)
                self._new_snapshot(d, ip, await self._space(ip))
            finally:
                shutil.rmtree(d, ignore_errors=True)
            gone_files = [t["path"] for t in targets if t["path"] and not await ip.afc.exists(t["path"])]
            job.verdict = "PASS" if not left and db2["anchor"] == ip.anchor else "CHECK"
            job.say(
                f"removed {len(targets) - len(left)} of {len(targets)}; files removed {len(gone_files)}; "
                f"anchor {db2['anchor']} -> {job.verdict}"
            )
        config.prune_backups()
        return {"removed": len(targets) - len(left)}

    async def _job_replace(self, job):
        new, tid = Path(job.params["file"]), str(job.params["id"])
        if not new.is_file():  # noqa: ASYNC240 - WP15 moves file I/O out of the device session
            raise SyncError(f"not a file: {new}")
        async with self._ipod(job) as ip:
            allrows = plan.find_items(ip.bdir)
            old = next((t for t in allrows if str(t["sync_id"]) == tid), None)
            if not old:
                raise SyncError("that track is no longer on the iPod")
            album_rows = [t for t in allrows if t["album_pid"] == old["album_pid"]]
            stage = Path(tempfile.mkdtemp(prefix="pomona_new_"))
            job.temp_paths.append(stage)
            shutil.copy2(new, stage / new.name)
            work = config.WORK / f"replace_{job.uid}"
            rules = config.rules()
            opts, _checks = albumcheck.decide(
                stage,
                rules,
                genre_arg=job.params.get("genre"),
                library_genre=lambda a: library_genre(ip.bdir, a),
                cache_dir=config.CACHE,
                log=job.say,
            )
            opts.update(album=old["album"], album_artist=old["album_artist"], track_override=old["track"])
            if not opts.get("genre"):  # fall back to the album's own genre on the iPod
                lg = syncplan.ipod_album(ip.bdir, old["album"], old["album_artist"])
                gs = [t["genre"] for t in lg if t.get("genre")]
                if gs:
                    opts["genre"] = max(set(gs), key=gs.count)
            if work.exists():
                shutil.rmtree(work)
            rep = tagclean.clean_album(stage, work, opts)
            rows = plan.read_album_folder(work)
            r = rows[0]
            job.say(
                f"  out: {old['album']} #{old['track']:02d} {old['title']} "
                f"({_mmss(old['total_time_ms'])}, {old['play_count_user'] or 0} plays)"
            )
            job.say(
                f"  in:  #{r['track']:02d} {r['title']} - {r['artist']} "
                f"({_mmss(r['total_time_ms'])}, {r['bit_rate']} kbps)"
            )
            carry = {} if job.params.get("new_date") else {r["path"]: _carry(old)}
            alloc = plan.art_id_allocator(ip.db, ip.artdb_next, state_file=config.state_file())
            ins, assets, _ = plan.plan_inserts(
                ip.db,
                rows,
                art_alloc=alloc,
                album_pid=old["album_pid"],
                track_count=old["track_count"] or 0,
                carry=carry,
            )
            ops = plan.plan_deletes(ip.db, [old]) + ins[1:]
            await ip.run(ops, assets)
            d = await ip.reread()
            try:
                after = [t for t in plan.find_items(d) if t["album_pid"] == old["album_pid"]]
                db2 = plan.read_db(d)
                self._new_snapshot(d, ip, await self._space(ip))
            finally:
                shutil.rmtree(d, ignore_errors=True)
            now = [t for t in after if t["track"] == old["track"]]
            ok = (
                len(now) == 1
                and now[0]["title"] == r["title"]
                and str(now[0]["sync_id"]) != tid
                and len(after) == len(album_rows)
                and db2["anchor"] == ip.anchor
            )
            job.verdict = "PASS" if ok else "CHECK"
            job.say(
                f"on the iPod: #{old['track']:02d} is now '{now[0]['title'] if now else 'MISSING'}' "
                f"({'cover' if now and now[0]['art_token'] else 'no cover'}); anchor {db2['anchor']} -> {job.verdict}"
            )
            if ok and rules.get("write_back_to_source", True):
                try:
                    tagwriteback.write_back(
                        work,
                        new.parent,
                        tag_backup_dir(job),
                        names={t["out_file"]: t["file"] for t in rep["tracks"]},
                        log=job.say,
                    )
                except Exception as e:
                    job.keep_work = True
                    job.say(
                        f"write-back failed ({e}); the iPod is fine. Close any app using the file and replace again."
                    )
            shutil.rmtree(stage, ignore_errors=True)
        config.prune_backups()
        return {"tag_report": rep}

    async def _job_renumber(self, job):
        """Set track numbers in place (no audio re-sent): params {"numbers": {sync_id: n}}."""
        want = {str(k): int(v) for k, v in job.params["numbers"].items()}
        async with self._ipod(job) as ip:
            rows = {str(t["sync_id"]): t for t in plan.find_items(ip.bdir)}
            miss = [k for k in want if k not in rows]
            if miss:
                raise SyncError(f"{len(miss)} of the tracks are no longer on the iPod")
            for k, n in want.items():
                job.say(f"  {rows[k]['album']}: '{rows[k]['title']}' #{rows[k]['track']} -> #{n}")
            ops = [plan.db_info_op(ip.db)] + [
                {"operation": "update_track", "pid": int(k), "item": {"track_number": n}} for k, n in want.items()
            ]
            await ip.run(ops, {})
            d = await ip.reread()
            try:
                after = {str(t["sync_id"]): t for t in plan.find_items(d)}
                db2 = plan.read_db(d)
                self._new_snapshot(d, ip, await self._space(ip))
            finally:
                shutil.rmtree(d, ignore_errors=True)
            ok = sum(1 for k, n in want.items() if after.get(k, {}).get("track") == n)
            job.verdict = "PASS" if ok == len(want) and db2["anchor"] == ip.anchor else "CHECK"
            job.say(f"renumbered {ok} of {len(want)}; anchor {db2['anchor']} -> {job.verdict}")
        config.prune_backups()
        return {"renumbered": ok}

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
                    idle = not any(j.state in ACTIVE and j.device for j in self.list_jobs())
                    if d["connected"] and not was and auto_refresh and idle:
                        self.submit(Job("refresh", "Read the iPod's library", {}))
                        last_check = time.time()
                    mins = float(config.settings().get("auto_refresh_minutes", 5) or 0)
                    if d["connected"] and was and idle and mins > 0 and time.time() - last_check > mins * 60:
                        last_check = time.time()
                        self.light_check()
                    was = d["connected"]
                time.sleep(every)

        threading.Thread(target=loop, daemon=True, name="watch").start()


def _carry(old: dict) -> dict:
    return {
        "date_added": plan.mac_time(old["date_added"]),
        "stats": {
            "play_count_user": int(old["play_count_user"] or 0),
            "play_count_recent": int(old["play_count_recent"] or 0),
            "skip_count_user": int(old["skip_count_user"] or 0),
            "skip_count_recent": int(old["skip_count_recent"] or 0),
            "has_been_played": bool(old["has_been_played"]),
        },
    }


def _mmss(ms):
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"
