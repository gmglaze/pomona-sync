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
from typing import Any

from .. import config, jobs, library
from ..core import fsutil
from ..core.atcsync import DeviceGone, SyncError
from ..core.models import LibrarySnapshot
from ..devices import main as main_device
from . import kinds, pipeline
from .model import Job

log = logging.getLogger(__name__)


class Manager:
    _jobs: dict[int, Job]  # the registry (contract C5): id -> job, behind _jobs_lock
    q: queue.Queue[Job]  # the device queue
    snapshot: LibrarySnapshot | None  # the iPod's library as last read
    device: dict[str, object]  # connected, name, checked, error (and count): what the window shows
    db_stamp: list[tuple[object, str] | None]  # the database files' size and time at the last refresh
    db_stamp_of: str  # the UDID of the iPod that refresh read

    def __init__(
        self,
        art: library.ArtFetcher | None = None,
        fake_device: bool = False,
        wait_for_device: bool = False,
        keep_queue: bool = False,
    ) -> None:
        """wait_for_device: a job whose turn comes while the iPod is unplugged (or iTunes is open) waits for it instead
        of failing. keep_queue: jobs not yet started are saved, and come back the next time the app starts."""
        self._jobs, self.q, self.art, self.fake = {}, queue.Queue(), art, fake_device
        self._jobs_lock = threading.RLock()  # the registry is read by the API and the updater while jobs are added
        self.wait_for_device, self.keep_queue = wait_for_device, keep_queue
        self._qlock = threading.Lock()
        self.previews = ThreadPoolExecutor(2, thread_name_prefix="preview")
        self.slow = ThreadPoolExecutor(1, thread_name_prefix="explicit")  # jobs.SLOW_LOCAL_KINDS, one at a time
        self.snapshot = library.load_snapshot()
        self.device = {"connected": False, "name": None, "checked": None, "error": None, "others": 0}
        self.busy = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name="jobs").start()
        if keep_queue:
            self._restore_queue()

    # ---- the job registry (contract C5): only ever read through a copy -----------------------------------
    @property
    def jobs(self) -> dict[int, Job]:
        """A copy of the registry (id -> Job), safe to iterate from any thread."""
        with self._jobs_lock:
            return dict(self._jobs)

    def list_jobs(self) -> list[Job]:
        """Every job the app still holds, oldest first: a copy, safe to iterate from any thread."""
        with self._jobs_lock:
            return sorted(self._jobs.values(), key=lambda j: j.id)

    def get_job(self, job_id: int) -> Job | None:
        with self._jobs_lock:
            return self._jobs.get(job_id)

    def _register(self, job: Job) -> None:
        with self._jobs_lock:
            self._jobs[job.id] = job
            done = [j for j in sorted(self._jobs.values(), key=lambda j: j.id) if j.state not in jobs.ACTIVE]
            for j in done[: max(0, len(done) - jobs.KEEP_FINISHED)]:
                del self._jobs[j.id]

    # ---- a queue that survives restarts --------------------------------------------------------------------
    def _save_queue(self) -> None:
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

    def _restore_queue(self) -> None:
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
            except Exception as e:  # noqa: BLE001 - one bad entry must not stop the others
                log.warning("skipping a saved job that can't be read back (%r): %s", t, e)

    def cancel(self, job_id: int) -> bool:
        j = self.get_job(job_id)
        if j and j.state == "running" and j.kind in jobs.SLOW_LOCAL_KINDS and not j.cancelled:
            j.cancelled = True  # the job stops its worker and ends after the track it is on
            j.say("cancelling")
            return True
        if not j or j.state not in jobs.PENDING:
            return False
        j.cancelled = True
        if j.state == "queued":
            j.state = "cancelled"
            j.say("cancelled")
            j.finished = time.time()
        self._save_queue()
        return True

    def _device_ready(self) -> tuple[bool, str | None]:
        if self.fake:
            return True, None
        if jobs.itunes_running():
            return False, "iTunes is open"
        d = self.poll_device() if not self.busy.locked() else self.device
        if d.get("connected"):
            return True, None
        if d.get("others"):  # only iPods other than the main one are plugged in (devices/main.py)
            udid, name = main_device.main()
            return False, f"{name or 'the main iPod'} isn't plugged in" if udid else "more than one iPod is plugged in"
        return False, "the iPod isn't plugged in"

    def _await_device(self, job: Job) -> bool:
        """Hold a job until the iPod is plugged in and iTunes is closed. False if it was cancelled meanwhile."""
        said: str | None = None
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
                    else f"{why[:1].upper()}{why[1:]}."
                    if why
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
            (self.slow if job.kind in jobs.SLOW_LOCAL_KINDS else self.previews).submit(self._run, job)
        return job

    def run_now(self, job: Job) -> Job:
        """For the command line: run in this thread."""
        if job.kind not in jobs.DEVICE_KINDS | jobs.LOCAL_KINDS:
            raise ValueError(f"unknown job kind: {job.kind!r}")
        self._register(job)
        self._run(job)
        return job

    def _worker(self) -> None:
        """The device queue: one job at a time, for as long as the app runs. Nothing a job does can end it."""
        while True:
            try:
                job = self.q.get()
                if job.cancelled:
                    continue
                self._run(job)
            except Exception:  # broad on purpose: the device queue must never stop
                log.exception("job worker: unexpected error (the queue carries on)")

    def _run(self, job: Job) -> None:
        try:
            fn = self._job_runner(job)
            if not job.device and job.cancelled:  # cancelled while it waited for a free thread
                return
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
                        job.result = self._run_on_device(job, fn)
                    finally:
                        if self.art:
                            self.art.paused.clear()
                            self.art.reset()
            else:
                job.result = fn()
            job.state = "cancelled" if job.cancelled and not job.device else "done"  # a slow local job stopped part-way
        except Exception as e:  # broad on purpose: whatever a job raises ends that job, as failed, and nothing else
            job.state, job.error = "failed", f"{type(e).__name__}: {e}"
            job.say(f"STOPPED: {job.error}")
            log.info("job %s (%s) stopped: %s", job.uid, job.kind, job.error, exc_info=not isinstance(e, SyncError))
            if not isinstance(e, SyncError):
                job.result = {"trace": traceback.format_exc()}
        self._clean_up(job)
        job.finished = time.time()
        if job.device:
            self._save_queue()
        job.report()
        config.share_state()

    RETRY_PAUSE = 3.0  # seconds to give USB before looking for an iPod that dropped off again

    def _run_on_device(self, job: Job, fn):
        """A device job's run, once more if the iPod dropped off USB just as it started (nothing read or written yet;
        seen on 27 Nov between two jobs of a batch, which then failed)."""
        try:
            return asyncio.run(fn())
        except DeviceGone as e:
            job.say(f"the iPod could not be reached as the job started ({e}); trying once more when it is back")
            time.sleep(self.RETRY_PAUSE)
            if not self._await_device(job):
                raise SyncError("cancelled while waiting for the iPod to come back") from e
            return asyncio.run(fn())

    def _job_runner(self, job):
        """What runs a job: a device kind's DeviceJob through the device pipeline, a local kind's function."""
        if job.kind in kinds.DEVICE:
            return lambda: pipeline.run(self, job, kinds.DEVICE[job.kind])
        if job.kind in kinds.LOCAL:
            return lambda: kinds.LOCAL[job.kind](self, job)
        raise ValueError(f"unknown job kind: {job.kind!r}")

    def _clean_up(self, job: Job) -> None:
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
    def _ipod(self, job: Job, backup: bool = True):  # an Ipod, or the FakeIpod that stands in for one
        d = config.BACKUPS / f"ipod_backup_{job.uid}" if backup else config.SNAP / "db"  # a plain read is not a backup
        if self.fake:
            from ..fakeipod import FakeIpod

            return FakeIpod(d, job.say)
        return jobs.Ipod(d, job.say)

    def light_check(self) -> bool:
        """Every few minutes when idle: re-read the library only if the iPod's database changed (e.g. songs
        deleted or played on the iPod itself)."""
        if self.fake or self.busy.locked():
            return False

        async def probe():
            from pymobiledevice3 import usbmux
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.afc import AfcService

            pick = main_device.choose_now(main_device.reachable(await usbmux.list_devices()))
            if pick.device is None:
                return None
            serial, kind = pick.device.serial, str(pick.device.connection_type)
            ld = await create_using_usbmux(serial=serial, autopair=False, connection_type=kind)
            async with AfcService(ld) as afc:
                return serial, await pipeline.db_stamp(afc)

        try:
            now = asyncio.run(probe())
        except Exception as e:  # noqa: BLE001 - the device service fails in many ways (unplugged, locked, busy); this check is skipped
            log.debug("light check skipped: %s: %s", type(e).__name__, e)
            return False
        if now and now != (getattr(self, "db_stamp_of", ""), getattr(self, "db_stamp", None)):
            self.submit(jobs.Job("refresh", "Read the iPod's library (it changed)", {"auto": True}))
            return True
        return False

    # ---- device presence ------------------------------------------------------------------------------------
    def poll_device(self) -> dict[str, object]:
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

            return main_device.reachable(await usbmux.list_devices())

        try:
            found = asyncio.run(probe())
            pick = main_device.choose_now(found)  # only the main iPod counts: any other is left alone (devices/main.py)
            self.device.update(
                connected=pick.device is not None,
                via=main_device.via(pick.device) if pick.device is not None else None,
                count=len(found),
                others=pick.others,
                error=pick.why or None,
            )
            if pick.device is not None:  # the main iPod's name; before there is one, the name last read
                self.device["name"] = main_device.main()[1] or (self.snapshot or {}).get("device", {}).get("DeviceName")
        except Exception as e:  # noqa: BLE001 - the device service fails in many ways; the window shows it as not reachable
            self.device.update(
                connected=False, others=0, error=f"Apple's device service isn't reachable ({type(e).__name__})"
            )
            log.debug("device poll: %s: %s", type(e).__name__, e)
        self.device["checked"] = time.time()
        return self.device

    def watch(self, every: float = 3.0, auto_refresh: bool = True) -> None:
        def loop() -> None:
            state: dict[str, Any] = {"was": False, "last_check": time.time()}
            while True:
                self.watch_step(state, auto_refresh)
                time.sleep(every)

        threading.Thread(target=loop, daemon=True, name="watch").start()

    def watch_step(self, state: dict[str, Any], auto_refresh: bool = True) -> None:
        """One look by the watcher. state: was (connected at the last look) and last_check (time). When the iPod
        connects, its library is read; when it comes back after this run has read it (the cable plugged in again, or
        the iPod back on Wi-Fi after sleeping), only if it changed. Every auto_refresh_minutes while connected, the
        light check."""
        if self.busy.locked():
            return
        d = self.poll_device()
        idle = not any(j.state in jobs.ACTIVE and j.device for j in self.list_jobs())
        if d["connected"] and not state["was"] and auto_refresh and idle:
            if getattr(self, "db_stamp", None) is not None:
                self.light_check()
            else:
                self.submit(jobs.Job("refresh", "Read the iPod's library", {}))
            state["last_check"] = time.time()
        mins = float(config.settings().get("auto_refresh_minutes", 5) or 0)
        if d["connected"] and state["was"] and idle and mins > 0 and time.time() - state["last_check"] > mins * 60:
            state["last_check"] = time.time()
            self.light_check()
        state["was"] = d["connected"]
