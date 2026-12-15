"""The device pipeline: every iPod job runs through these steps, in this order, whatever its kind.

  prepare     before the session opens: the checks and file work that need no iPod       DeviceJob.prepare
  open        find the iPod, open a session on it and back up its database                Manager._ipod
              (refresh only reads it: DeviceJob.backup is False)
  plan        read the session's copy of the database and decide the operations and the  DeviceJob.plan
              files to send. A check that fails raises SyncError here, before anything
              is sent; a job with nothing to send returns its result instead
  run         one signed sync session that keeps the anchor                               Ipod.run
  read back   a fresh copy of the database: what the job checks, the anchor, and the      DeviceJob.read_back
              library snapshot the window shows
  verify      the job's own check, then the anchor: PASS or CHECK                         DeviceJob.verify
  finish      still in the session, after the verdict (write the cleaned tags back)       DeviceJob.finish
  after       once the session has closed, sent or not (what plugins do with the folder)   DeviceJob.after
  prune       the iPod's old backups go once a job has sent something                     store.prune_backups

Each kind of device job is a DeviceJob in jobs/kinds/ that only plans and verifies."""

import asyncio
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import library
from ..core import plan
from ..core.atcsync import SyncError
from ..core.models import Afc, Asset, LibraryStats, Operation, SyncSummary
from ..devices import knowngood, store
from ..devices.session import Ipod
from .model import Job

if TYPE_CHECKING:
    from .manager import Manager

log = logging.getLogger(__name__)


@dataclass
class Ops:
    """What a job sends in its session: the operations (the first is the database's own info op) and the files
    they need, by track."""

    ops: list[Operation]
    assets: dict[str, Asset] = field(default_factory=dict)


@dataclass
class Check:
    """What a job's own verification found. summary is said before the anchor and the verdict, and ok is the job's
    own check. A job that lists its problems gives them here (a list, even an empty one); a moved anchor is added to
    them, and they are said after the verdict."""

    summary: str
    ok: bool = True
    problems: list[str] | None = None


class DeviceJob:
    """One kind of device job. A kind plans (the operations and files to send) and verifies (what the read-back must
    show); the pipeline above does everything else, the same way for every kind."""

    backup = True  # back up the iPod's database when the session opens (a plain read is not a backup)

    def __init__(self, manager: Manager, job: Job) -> None:
        self.manager, self.job = manager, job
        self.session: SyncSummary | None = None  # what the sync session reported

    def say(self, m: str) -> None:
        self.job.say(m)

    def prepare(self) -> None:
        """Before the session opens: check the job's own inputs and do the file work that needs no iPod."""

    async def plan(self, ip: Ipod) -> Ops | dict[str, object]:
        """Read the session's copy of the iPod (ip.bdir, ip.db) and decide what to send. Raise SyncError to stop
        before anything is sent. A dict instead of Ops is the job's result: there is nothing to send."""
        raise NotImplementedError

    def read_back(self, d: Path) -> object:
        """What verify needs, read from the fresh copy of the iPod's database in d (removed afterwards)."""

    async def verify(self, ip: Ipod, back: Any) -> Check:  # back: what this kind's read_back returned
        """What the read-back shows, against what was sent. The pipeline adds the anchor and gives the verdict."""
        raise NotImplementedError

    async def finish(self, ip: Ipod) -> None:
        """After the verdict, still in the session."""

    def after(self) -> dict[str, object]:
        """Once the session has closed, whether or not anything was sent: what this kind does then, and what it
        adds to the job's result."""
        return {}

    def result(self) -> dict[str, object]:
        """The job's result once it has sent something."""
        return {}


async def run(manager: Manager, job: Job, kind: type[DeviceJob]) -> dict[str, object]:
    """Run one device job of the given kind, start to finish."""
    k = kind(manager, job)
    k.prepare()
    async with manager._ipod(job, backup=k.backup) as ip:
        now = await asyncio.to_thread(knowngood.current, getattr(ip, "device", None) or {}, True) if k.backup else {}
        if k.backup and (changed := knowngood.changes(ip.serial, now)):  # versions a send hasn't been proven with
            raise SyncError(knowngood.stopped(changed))
        todo = await k.plan(ip)
        if isinstance(todo, Ops):
            k.session = await ip.run(todo.ops, todo.assets)
            back, anchor = await _read_back(manager, ip, k)
            _verdict(job, ip, anchor, await k.verify(ip, back))
            if job.verdict == "PASS":
                await asyncio.to_thread(knowngood.record_good, ip.serial, now, job.uid)
            await k.finish(ip)
    extra = await asyncio.to_thread(k.after)  # the session is closed
    if not isinstance(todo, Ops):
        return {**todo, **extra}  # nothing sent, so (as always) no backups are pruned
    store.prune_backups(store.dirs(ip.serial))
    return {**k.result(), **extra}


async def _read_back(manager: Manager, ip: Ipod, k: DeviceJob) -> tuple[object, str]:
    """A fresh copy of the iPod's database after the session: the job's own read, the anchor, the new snapshot."""
    d, kept = await ip.reread(), False
    try:
        back = k.read_back(d)
        anchor = plan.read_db(d)["anchor"]
        await snapshot(manager, d, ip)
        kept = keep_read(d, k.job.uid, store.dirs(ip.serial))
    finally:
        if not kept:
            shutil.rmtree(d, ignore_errors=True)
    return back, anchor


def keep_read(d: Path, uid: str, dd: store.Dirs) -> bool:
    """Keep the read taken after a session as the iPod's snapshot/db_<uid>, the newest copy of its database
    (jobs.latest_db), and let older ones go. A new folder each time, never one a preview may be reading. False: not
    kept."""
    dest = dd.snapshot / f"db_{uid}"
    try:
        shutil.move(str(d), str(dest))
    except OSError as e:
        log.warning("could not keep the database read after the session: %s", e)
        return False
    for old in dd.snapshot.glob("db_*"):
        if old != dest:
            shutil.rmtree(old, ignore_errors=True)  # one a preview is reading goes next time
    return True


def _verdict(job: Job, ip: Ipod, anchor: str, check: Check) -> None:
    """PASS only when the job's own check passed and the anchor did not move; said with what the read-back showed."""
    problems = check.problems
    if problems is not None and anchor != ip.anchor:
        problems.append(f"anchor moved to {anchor}")
    ok = check.ok and anchor == ip.anchor and not problems
    job.verdict = "PASS" if ok else "CHECK"
    listed = f" ({'; '.join(problems[:6])})" if problems else ""
    job.say(f"{check.summary}; anchor {anchor} -> {job.verdict}{listed}")


# ---- the iPod's library, as the window shows it ------------------------------------------------------------------
def query(dbdir: Path, sql: str) -> list[Any]:  # sqlite rows, as the query asks for them
    """Rows from a copy of the iPod's database in dbdir (read from a scratch copy, so the folder is never changed)."""
    c, tmp = plan.open_copy(dbdir)
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


async def space(ip: Ipod) -> dict[str, int]:
    try:
        info = await ip.afc.get_device_info()
        return {"total": int(info.get("FSTotalBytes", 0)), "free": int(info.get("FSFreeBytes", 0))}
    except Exception as e:  # noqa: BLE001 - the device service fails in many ways; the window then shows no free space
        log.info("the iPod's free space is unknown: %s: %s", type(e).__name__, e)
        return {}


async def snapshot(manager: Manager, dbdir: Path, ip: Ipod) -> LibraryStats:
    """Build and save this iPod's library snapshot from a copy of its database; returns its stats."""
    snap = library.build_snapshot(dbdir, device=ip.device, space=await space(ip))
    library.save_snapshot(snap, store.dirs(ip.serial))
    manager.set_library(ip.serial, snap)
    return snap["stats"]


async def db_stamp(afc: Afc) -> list[tuple[object, str] | None]:
    """Size and time of the iPod's database files: a cheap way to tell whether its library changed."""
    out: list[tuple[object, str] | None] = []  # (size, time) of each file; None for one it can't stat
    for f in ("iTunes_Control/iTunes/MediaLibrary.sqlitedb", "iTunes_Control/iTunes/MediaLibrary.sqlitedb-wal"):
        try:
            st = await afc.stat(f)
            out.append((st.get("st_size"), str(st.get("st_mtime"))))
        except Exception as e:  # noqa: BLE001 - a file the iPod can't stat (the -wal file comes and goes) has no stamp
            log.debug("no stamp for %s: %s: %s", f.rsplit("/", 1)[-1], type(e).__name__, e)
            out.append(None)
    return out
