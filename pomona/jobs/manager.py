"""The job manager: the device queue (one job at a time, each in its own signed session that never moves the sync
anchor), the preview pool beside it, the job registry (contract C5), the queue carried over between runs, and the
watcher that notices the iPod being plugged in."""

import asyncio
import json
import logging
import shutil
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .. import config, jobs, library
from ..core import fsutil
from ..core.atcsync import TRUST_HINT, DeviceGone, NotTrusted, SyncError
from ..core.models import LibrarySnapshot
from ..devices import main as main_device
from ..devices import registry, store
from . import kinds, pipeline
from .model import Job

log = logging.getLogger(__name__)


class Manager:
    _jobs: dict[int, Job]  # the registry (contract C5): id -> job, behind _jobs_lock
    shown: str  # the UDID of the iPod the window shows ("" before any is known)
    libraries: dict[str, LibrarySnapshot | None]  # each iPod's library as last read, by UDID
    devices: dict[str, dict[str, object]]  # the iPods connected at the last poll, by UDID
    device: dict[str, object]  # the shown iPod: connected, name, via, checked, error, count (iPods connected)
    stamps: dict[str, list[tuple[object, str] | None]]  # each iPod's database size and time at its last refresh

    def __init__(
        self,
        art: library.ArtFetcher | None = None,
        fake_device: bool = False,
        wait_for_device: bool = False,
        keep_queue: bool = False,
    ) -> None:
        """wait_for_device: a job whose turn comes while the iPod is unplugged (or iTunes is open) waits for it instead
        of failing. keep_queue: jobs not yet started are saved, and come back the next time the app starts."""
        self._jobs, self.art, self.fake = {}, art, fake_device
        self._pending: list[Job] = []  # device jobs not started yet, oldest first (_next_job)
        self._cv = threading.Condition()
        self._jobs_lock = threading.RLock()  # the registry is read by the API and the updater while jobs are added
        self.wait_for_device, self.keep_queue = wait_for_device, keep_queue
        self._qlock = threading.Lock()
        self.previews = ThreadPoolExecutor(2, thread_name_prefix="preview")
        self.plugin_pool = ThreadPoolExecutor(1, thread_name_prefix="plugin")  # the plugins' own jobs, one at a time
        self._lanes: dict[str, ThreadPoolExecutor] = {}  # "<plugin id>.<lane>" -> its own thread (JobKind.lane)
        self._lanes_lock = threading.Lock()
        self.plugins: Any = None  # the plugins' runtime (pomona/plugins/runtime.py), which runs their jobs
        self.watchers: list[Callable[[], object]] = []  # called at the end of every look by the watcher (plugins)
        udid = store.FAKE if fake_device else main_device.main()[0]
        if udid and not fake_device:
            store.migrate(udid)  # the folders before 1.5.0 held the main iPod's library: they move into its own
        last = "" if fake_device else main_device.last_shown()
        self.shown, self.shown_at = last or udid, 0.0  # shown_at: when the owner last chose or used the shown iPod
        # the window opens on the iPod it showed last; for a minute it waits for that one to be found before moving
        # to one that is connected (watch_step)
        self._hold_until = time.time() + self.STARTUP_WAIT if last else 0.0
        self.libraries, self.devices, self.stamps = {}, {}, {}
        # iPods on the cable that haven't trusted this PC (NotTrusted), and when each was last looked at again
        self.untrusted: dict[str, float] = {}
        self._found: list[Any] = []  # the reachable entries at the last poll (main.default_target)
        self.device = {
            "connected": False,
            "name": None,
            "via": None,
            "checked": None,
            "error": None,
            "trust": None,
            "count": 0,
        }
        self.busy = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name="jobs").start()
        if keep_queue:
            self._restore_queue()

    # ---- each iPod's library ------------------------------------------------------------------------------
    def library_of(self, udid: str) -> LibrarySnapshot | None:
        """An iPod's library as last read (from its folder the first time)."""
        if not udid:
            return None
        if udid not in self.libraries:
            self.libraries[udid] = library.load_snapshot(store.dirs(udid))
        return self.libraries[udid]

    def set_library(self, udid: str, snap: LibrarySnapshot | None) -> None:
        self.libraries[udid] = snap

    @property
    def snapshot(self) -> LibrarySnapshot | None:
        """The shown iPod's library: what the window, the command line and Cleanup see."""
        return self.library_of(self.shown)

    @snapshot.setter
    def snapshot(self, snap: LibrarySnapshot | None) -> None:
        self.libraries[self.shown] = snap

    def show(self, udid: str, by_owner: bool = True) -> None:
        """The window shows this iPod. by_owner: the owner chose it (it isn't switched away from while in use)."""
        self.shown = store.check(udid)
        if by_owner:
            self.shown_at = time.time()
        if not self.fake:
            try:
                main_device.remember_shown(self.shown)
            except (OSError, ValueError) as e:  # the window still shows it; only the next start won't know
                log.warning("couldn't note the iPod shown: %s", e)
        self._shown_view()

    def target(self, wanted: object = "") -> str:
        """The iPod a new device job is for: the one named (any iPod Pomona knows or that is connected), else the
        shown iPod, else the main one ("" when none is known yet: the job takes the default when it starts)."""
        if wanted:
            udid = store.check(wanted)
            if udid not in registry.all_devices() and udid not in self.devices and udid != main_device.main()[0]:
                raise ValueError(f"Pomona doesn't know an iPod {udid}")
            return udid
        return self.shown or main_device.main()[0]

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
                {"kind": j.kind, "title": j.title, "params": j.params, "created": j.created, "ipod": j.udid}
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
                udid = t.get("ipod") if isinstance(t.get("ipod"), str) and store.UDID.fullmatch(t["ipod"]) else ""
                j = jobs.Job(t["kind"], t.get("title") or t["kind"], t.get("params") or {}, udid=udid)
                j.say("carried over from the last time the app was open; it runs when the iPod is ready (or cancel it)")
                self.submit(j)
            except Exception as e:  # noqa: BLE001 - one bad entry must not stop the others
                log.warning("skipping a saved job that can't be read back (%r): %s", t, e)

    def cancel(self, job_id: int) -> bool:
        j = self.get_job(job_id)
        stoppable = j is not None and j.kind in jobs.plugin_kinds()
        if j and j.state == "running" and stoppable and not j.cancelled:
            j.cancelled = True  # the job stops its worker and ends after the track it is on
            j.say("cancelling")
            return True
        if not j or j.state not in jobs.PENDING:
            return False
        j.cancelled = True
        with self._cv:
            held = j in self._pending  # not started: queued, or waiting for its iPod
            if held:
                self._pending.remove(j)
            self._cv.notify()
        if j.state == "queued" or held:
            j.say("cancelled")
            j.finished = time.time()
            self._ended(j, "cancelled")
            j.state = "cancelled"
        self._save_queue()
        return True

    def _device_ready(self, job: Job, poll: bool = True) -> tuple[bool, str | None]:
        """Whether this job's iPod is connected (and iTunes closed), and why not. A job that names no iPod takes the
        default now (main.default_target). poll: look again (not while another job holds the iPods)."""
        if self.fake:
            job.udid = job.udid or store.FAKE
            return True, None
        if jobs.itunes_running():
            return False, "iTunes is open"
        if poll and not self.busy.locked():
            self.poll_devices()
        if not job.udid:
            udid, why = main_device.default_target(self._found)
            if not udid:
                return False, why
            job.udid = udid
        if job.udid in self.devices:
            if job.udid in self.untrusted and not self.trusted_now(job.udid):
                return False, f"{main_device.label(job.udid)} {TRUST_HINT}"
            return True, None
        return False, f"{main_device.label(job.udid)} isn't connected"

    def _await_device(self, job: Job) -> bool:
        """Hold a job until its iPod is connected and iTunes is closed. False if it was cancelled meanwhile."""
        said: str | None = None
        while True:
            if job.cancelled:
                return False
            ok, why = self._device_ready(job)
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
                self._say_waiting(job, why)
                said = why
            time.sleep(2)

    @staticmethod
    def _say_waiting(job: Job, why: str | None) -> None:
        job.state = "waiting"
        job.say(f"waiting: {why}; this runs as soon as the iPod is ready (nothing is lost)")
        job.waiting_for = why
        config.share_state()

    # ---- queue -------------------------------------------------------------------------------------------
    def submit(self, job: Job) -> Job:
        plugin = not job.device and job.kind in jobs.plugin_kinds()
        if job.kind not in (jobs.DEVICE_KINDS if job.device else jobs.LOCAL_KINDS) and not plugin:
            raise ValueError(f"unknown {'device' if job.device else 'local'} job kind: {job.kind!r}")
        self._register(job)
        if job.device:
            with self._cv:
                self._pending.append(job)
                self._cv.notify()
            self._save_queue()
        elif plugin:
            self._pool_for(job.kind).submit(self._run, job)
        else:
            self.previews.submit(self._run, job)
        return job

    def _pool_for(self, kind: str) -> ThreadPoolExecutor:
        """A plugin job's thread: its lane's own (one job at a time across that plugin's kinds in the lane), else the
        plugins' shared one."""
        found = jobs.plugin_kind(kind)
        if found is None or not found[1].lane:
            return self.plugin_pool
        key = f"{found[0].id}.{found[1].lane}"
        with self._lanes_lock:
            if key not in self._lanes:
                self._lanes[key] = ThreadPoolExecutor(1, thread_name_prefix=f"plugin-{key}")
            return self._lanes[key]

    def run_now(self, job: Job) -> Job:
        """For the command line: run in this thread."""
        if job.kind not in jobs.DEVICE_KINDS | jobs.LOCAL_KINDS | jobs.plugin_kinds():
            raise ValueError(f"unknown job kind: {job.kind!r}")
        self._register(job)
        self._run(job)
        return job

    def _worker(self) -> None:
        """The device queue: one job at a time, for as long as the app runs. Nothing a job does can end it."""
        while True:
            try:
                job = self._next_job()
                self._run(job)  # looked up now, once the job is chosen
            except Exception:  # broad on purpose: the device queue must never stop
                log.exception("job worker: unexpected error (the queue carries on)")

    def _next_job(self, wait: float = 2.0) -> Job:
        """The next device job to run: the oldest whose iPod is connected, so a job waiting for one iPod never holds
        up another iPod's (each iPod's own jobs still run in the order they came). Without wait_for_device, simply
        the oldest: its run fails at once if its iPod isn't there."""
        while True:
            with self._cv:
                gone = [j for j in self._pending if j.cancelled]
                self._pending = [j for j in self._pending if not j.cancelled]
                todo = list(self._pending)
            for j in gone:  # cancelled while it waited for its iPod
                if j.state in jobs.PENDING:
                    j.finished = time.time()
                    j.say("cancelled")
                    self._ended(j, "cancelled")
                    j.state = "cancelled"
            if gone:
                self._save_queue()
            if not todo:
                with self._cv:
                    if not self._pending:
                        self._cv.wait(wait)
                continue
            pick = todo[0] if not self.wait_for_device else None
            if pick is None:
                polled = False
                for j in todo:
                    ok, why = self._device_ready(j, poll=not polled)
                    polled = True
                    if ok:
                        pick = j
                        break
                    if getattr(j, "waiting_for", None) != why:
                        self._say_waiting(j, why)
            if pick is not None:
                with self._cv:
                    if pick in self._pending:
                        self._pending.remove(pick)
                        return pick
                continue
            with self._cv:
                self._cv.wait(wait)

    def _run(self, job: Job) -> None:
        try:
            fn = self._job_runner(job)
            if not job.device and job.cancelled:  # cancelled while it waited for a free thread
                return
            if job.device and not self._await_device(job):
                job.say("cancelled")
                job.finished = time.time()
                self._ended(job, "cancelled")
                job.state = "cancelled"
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
            end = "cancelled" if job.cancelled and not job.device else "done"  # a plugin's job stopped part-way
        except Exception as e:  # broad on purpose: whatever a job raises ends that job, as failed, and nothing else
            end, job.error = "failed", f"{type(e).__name__}: {e}"
            job.say(f"STOPPED: {job.error}")
            log.info("job %s (%s) stopped: %s", job.uid, job.kind, job.error, exc_info=not isinstance(e, SyncError))
            if not isinstance(e, SyncError):
                job.result = {"trace": traceback.format_exc()}
        self._clean_up(job)
        job.finished = time.time()
        # the report first, then the end shows: whoever sees a job ended (History, a plugin's plan, a test) finds its
        # report there (3 Dec 2026: a report written after "done" could land in the next test's data folder)
        job.report(state=end)
        self._ended(job, end)
        job.state = end
        if job.device:
            self._save_queue()
        config.share_state()

    def _ended(self, job: Job, state: str) -> None:
        """A job is ending in state (done, failed or cancelled), told just before that state shows: the plugins'
        runtime takes it, once per job, for the plugins switched on that listen (Plugin.job_ended), which hear of it
        on the runtime's own thread once the state shows. Told first, so whoever sees the job ended and waits for the
        plugins (Runtime.settle) finds it counted. Nothing it does can change the job or stop the queue."""
        with self._jobs_lock:
            if job.told_ended:
                return
            job.told_ended = True
        if self.plugins is None:
            return
        try:
            self.plugins.job_ended(job, state)
        except Exception:  # broad on purpose: telling the plugins must never stop the queue
            log.exception("the plugins couldn't be told that job %s ended (the queue carries on)", job.uid)

    RETRY_PAUSE = 3.0  # seconds to give USB before looking for an iPod that dropped off again

    def _run_on_device(self, job: Job, fn):
        """A device job's run, once more if the iPod dropped off USB just as it started (nothing read or written yet;
        seen on 27 Nov between two jobs of a batch, which then failed)."""
        try:
            return asyncio.run(fn())
        except DeviceGone as e:
            if isinstance(e, NotTrusted) and job.udid:
                self.untrusted[job.udid] = time.time()
                self._shown_view()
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
        found = jobs.plugin_kind(job.kind) if job.kind in jobs.plugin_kinds() else None
        if found is not None and self.plugins is None and found[0].part_of_pomona:
            from ..plugins.runtime import Runtime

            Runtime(self)  # a manager made without the app (the command line, a script) still runs the app's features
        if found is not None and self.plugins is not None:
            return lambda: self.plugins.run_job(job)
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
        dd = store.dirs(job.udid or (store.FAKE if self.fake else main_device.main()[0] or store.FAKE))
        d = dd.backups / f"ipod_backup_{job.uid}" if backup else dd.snapshot / "db"  # a plain read is not a backup
        if self.fake:
            from ..fakeipod import FakeIpod

            return FakeIpod(d, job.say)
        return jobs.Ipod(d, job.say, want=job.udid)

    def light_check(self, udid: str | None = None) -> bool:
        """Every few minutes while an iPod is connected, and when one comes back: re-read its library only if its
        database changed (songs played or deleted on the iPod itself). True when a read was queued."""
        udid = udid or self.shown
        if self.fake or self.busy.locked() or not udid:
            return False

        async def probe():
            from pymobiledevice3 import usbmux
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.afc import AfcService

            dev = main_device.pick(main_device.reachable(await usbmux.list_devices()), udid)
            if dev is None:
                return None
            ld = await create_using_usbmux(serial=udid, autopair=False, connection_type=str(dev.connection_type))
            if getattr(ld, "paired", True) is False:
                raise NotTrusted(TRUST_HINT)
            async with AfcService(ld) as afc:
                return await pipeline.db_stamp(afc)

        try:
            now = asyncio.run(asyncio.wait_for(probe(), 60))  # an iPod asleep mid-look: given up, not waited on
        except NotTrusted:
            self.untrusted[udid] = time.time()
            self._shown_view()
            return False
        except Exception as e:  # noqa: BLE001 - the device service fails in many ways (unplugged, locked, busy); this check is skipped
            log.debug("light check skipped: %s: %s", type(e).__name__, e)
            return False
        if now and now != self.stamps.get(udid):
            title = f"Read {main_device.label(udid)}'s library (it changed)"
            self.submit(jobs.Job("refresh", title, {"auto": True}, udid=udid))
            return True
        return False

    TRUST_EVERY = 2.0  # seconds between looks at an iPod that hasn't trusted this PC

    def trusted_now(self, udid: str) -> bool:
        """An iPod that hadn't trusted this PC, looked at again (at most every TRUST_EVERY s): whether it has now.
        Opening its lockdown only checks the trust Apple's service holds; it never asks the iPod for one."""
        if udid not in self.untrusted:
            return True
        if time.time() - self.untrusted[udid] < self.TRUST_EVERY:
            return False

        async def probe() -> bool:
            from pymobiledevice3 import usbmux
            from pymobiledevice3.lockdown import create_using_usbmux

            dev = main_device.pick(main_device.reachable(await usbmux.list_devices()), udid)
            if dev is None:
                return False
            ld = await create_using_usbmux(serial=udid, autopair=False, connection_type=str(dev.connection_type))
            try:
                return getattr(ld, "paired", True) is not False
            finally:
                close = getattr(ld, "close", None)
                if close is not None:
                    await close()

        try:
            ok = asyncio.run(asyncio.wait_for(probe(), 30))
        except Exception as e:  # noqa: BLE001 - the device service fails in many ways; looked at again next time
            log.debug("trust check: %s: %s", type(e).__name__, e)
            ok = False
        if ok:
            del self.untrusted[udid]
            log.info("%s now trusts this computer", main_device.label(udid))
        else:
            self.untrusted[udid] = time.time()
        self._shown_view()
        return ok

    # ---- device presence ------------------------------------------------------------------------------------
    def poll_devices(self) -> dict[str, dict[str, object]]:
        """The iPods connected now, by UDID (each with udid, name, via, main), and the shown one's view in device."""
        if self.fake:
            name = (self.library_of(store.FAKE) or {}).get("device", {}).get("DeviceName") or "Test iPod"
            self.devices = {store.FAKE: {"udid": store.FAKE, "name": name, "via": "USB", "main": True}}
            self._found = []
            self.shown = self.shown or store.FAKE
            self.device.update(connected=True, name=name, via="USB", checked=time.time(), error=None, count=1)
            return self.devices

        async def probe():
            from pymobiledevice3 import usbmux

            return main_device.reachable(await usbmux.list_devices())

        try:
            found = asyncio.run(probe())
            main_udid = main_device.main()[0]
            self._found = found
            known = set(registry.all_devices()) | {main_udid}
            self.devices = {
                str(d.serial): {
                    "udid": str(d.serial),
                    "name": main_device.label(str(d.serial)) if str(d.serial) in known else "New iPod",
                    "via": main_device.via(d),
                    "main": str(d.serial) == main_udid,
                }
                for d in found
            }
            for gone in set(self.untrusted) - set(self.devices):  # unplugged: looked at afresh when it comes back
                del self.untrusted[gone]
            self.device["error"] = None
        except Exception as e:  # noqa: BLE001 - the device service fails in many ways; the window shows it as not reachable
            self.devices, self._found = {}, []
            self.device["error"] = f"Apple's device service isn't reachable ({type(e).__name__})"
            log.debug("device poll: %s: %s", type(e).__name__, e)
        if not self.shown and self.devices:
            self.shown = next(iter(self.devices))
        self._shown_view()
        return self.devices

    def poll_device(self) -> dict[str, object]:
        """poll_devices(), answering with the shown iPod's view (connected, name, via, checked, error, count)."""
        self.poll_devices()
        return self.device

    def _shown_view(self) -> None:
        d = self.devices.get(self.shown)
        name: str | None = main_device.label(self.shown) if self.shown else None
        lib = self.library_of(self.shown) or {}
        if self.shown and name == "iPod":  # never recorded: the name its library gave when last read, if any
            name = str(lib.get("device", {}).get("DeviceName") or name)
        if d is not None and d.get("name") != "New iPod":
            name = str(d.get("name"))
        who = name if name and name not in ("iPod", "New iPod") else "This iPod"  # one never opened has no name yet
        trust = f"{who} {TRUST_HINT}" if d is not None and self.shown in self.untrusted else None
        self.device.update(
            connected=d is not None,
            name=name,
            via=(d or {}).get("via"),
            checked=time.time(),
            count=len(self.devices),
            trust=trust,
        )

    def known_devices(self) -> list[dict[str, object]]:
        """Every iPod for the switcher: those Pomona has opened and those connected now, the main one first."""
        main_udid = main_device.main()[0]
        out: dict[str, dict[str, object]] = {}
        for udid, rec in registry.all_devices().items():
            stats: dict[str, Any] = dict((self.library_of(udid) or {}).get("stats") or {})
            out[udid] = {
                "udid": udid,
                "name": rec.get("name") or "iPod",
                "product_type": rec.get("product_type") or "",
                "ios": rec.get("ios") or "",
                "last_seen": rec.get("last_seen"),
                "songs": stats.get("songs"),
            }
        for udid, c in self.devices.items():
            out.setdefault(udid, {"udid": udid, "name": c.get("name") or "New iPod", "songs": None})
        if self.fake:
            out.setdefault(store.FAKE, {"udid": store.FAKE, "name": self.device.get("name") or "Test iPod"})
        for udid, d in out.items():
            on = self.devices.get(udid)
            is_main = udid == main_udid or (self.fake and udid == store.FAKE)
            d.update(
                connected=on is not None,
                via=(on or {}).get("via"),
                main=is_main,
                shown=udid == self.shown,
                trusted=udid not in self.untrusted,
            )
        return sorted(out.values(), key=lambda d: (not d["main"], str(d["name"]).lower()))

    def watch(self, every: float = 3.0, auto_refresh: bool = True) -> None:
        def loop() -> None:
            state: dict[str, Any] = {"was": set(), "last_check": {}}
            while True:
                self.watch_step(state, auto_refresh)
                self._tell_watchers()  # even while a job holds the iPods: the plugins' folders are not the iPod's
                time.sleep(every)

        threading.Thread(target=loop, daemon=True, name="watch").start()

    BUSY_FOR = 300.0  # seconds after the owner last chose or used the shown iPod that a new iPod doesn't take over
    STARTUP_WAIT = 60.0  # seconds a start gives the iPod shown last to be found before showing one that is connected

    def _idle(self, udid: str) -> bool:
        """No job for this iPod is queued, waiting or running."""
        return not any(j.state in jobs.ACTIVE and j.device and j.udid == udid for j in self.list_jobs())

    def _in_use(self, udid: str) -> bool:
        """An iPod the owner is working with: a job for it waiting or running, or chosen or used in the last minutes."""
        if not self._idle(udid):
            return True
        return udid == self.shown and time.time() - self.shown_at < self.BUSY_FOR

    def watch_step(self, state: dict[str, Any], auto_refresh: bool = True) -> None:
        """One look by the watcher. state: was (the UDIDs connected at the last look), usb (those on the cable then;
        absent before the first look) and last_check (UDID -> time).
        An iPod that connects has its library read, or, when this run has read it before (the cable plugged in
        again, the iPod back on Wi-Fi after sleeping), only if it changed. An iPod plugged in by cable is shown,
        unless the shown iPod is still connected and in use (decided 30 Nov 2026); one that turns up on Wi-Fi, or is
        already there when Pomona starts, isn't (it would take the window over each time it wakes). When the shown
        iPod goes away, the window shows one that is connected (the main one first), unless the owner chose the shown
        one in the last minutes, or Pomona has just started on it. Every auto_refresh_minutes while connected, the
        light check."""
        if self.busy.locked():
            return
        now_on = set(self.poll_devices())
        first, usb = "usb" not in state, {u for u, d in self.devices.items() if d.get("via") == "USB"}
        plugged = [] if first else [u for u in self.devices if u in usb and u not in state["usb"]]
        came = [u for u in self.devices if u not in state["was"]]
        # an iPod that has just trusted this PC is read as if it had just come
        came += [u for u in sorted(set(self.untrusted) & now_on) if u not in came and self.trusted_now(u)]
        for udid in came:
            if not auto_refresh or not self._idle(udid):
                continue
            if udid in self.stamps:
                self.light_check(udid)
            else:
                self.submit(jobs.Job("refresh", f"Read {main_device.label(udid)}'s library", {}, udid=udid))
            state["last_check"][udid] = time.time()
        if plugged and plugged[-1] != self.shown and not (self.shown in now_on and self._in_use(self.shown)):
            self.show(plugged[-1], by_owner=False)
        elif (
            self.shown not in now_on
            and now_on
            and time.time() - self.shown_at >= self.BUSY_FOR
            and time.time() >= self._hold_until
        ):
            # the shown iPod went away and the owner isn't looking at it on purpose: show one that is connected,
            # the main iPod if it is
            main_udid = main_device.main()[0]
            self.show(main_udid if main_udid in now_on else sorted(now_on)[0], by_owner=False)
        mins = float(config.settings().get("auto_refresh_minutes", 5) or 0)
        for udid in now_on & state["was"]:
            if self._idle(udid) and mins > 0 and time.time() - state["last_check"].get(udid, 0.0) > mins * 60:
                state["last_check"][udid] = time.time()
                self.light_check(udid)
        state["was"], state["usb"] = now_on, usb

    def _tell_watchers(self) -> None:
        """The plugins' looks at their folders (each decides whether its turn has come). Nothing they do can stop
        the watcher."""
        for w in list(self.watchers):
            try:
                w()
            except Exception:  # broad on purpose: a watcher's mistake must not stop the iPods being watched
                log.exception("a watcher failed (the watcher carries on)")
