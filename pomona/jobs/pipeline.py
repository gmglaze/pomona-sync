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
  prune       old backups go once a job has sent something                                config.prune_backups

Each kind of device job is a DeviceJob in jobs/kinds/ that only plans and verifies."""

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .. import config, library
from ..core import plan

log = logging.getLogger(__name__)


@dataclass
class Ops:
    """What a job sends in its session: the operations (the first is the database's own info op) and the files
    they need, by track."""

    ops: list
    assets: dict = field(default_factory=dict)


@dataclass
class Check:
    """What a job's own verification found. summary is said before the anchor and the verdict, and ok is the job's
    own check. A job that lists its problems gives them here (a list, even an empty one); a moved anchor is added to
    them, and they are said after the verdict."""

    summary: str
    ok: bool = True
    problems: list | None = None


class DeviceJob:
    """One kind of device job. A kind plans (the operations and files to send) and verifies (what the read-back must
    show); the pipeline above does everything else, the same way for every kind."""

    backup = True  # back up the iPod's database when the session opens (a plain read is not a backup)

    def __init__(self, manager, job):
        self.manager, self.job = manager, job
        self.session = None  # what the sync session reported

    def say(self, m):
        self.job.say(m)

    def prepare(self) -> None:
        """Before the session opens: check the job's own inputs and do the file work that needs no iPod."""

    async def plan(self, ip) -> Ops | dict:
        """Read the session's copy of the iPod (ip.bdir, ip.db) and decide what to send. Raise SyncError to stop
        before anything is sent. A dict instead of Ops is the job's result: there is nothing to send."""
        raise NotImplementedError

    def read_back(self, d: Path):
        """What verify needs, read from the fresh copy of the iPod's database in d (removed afterwards)."""

    async def verify(self, ip, back) -> Check:
        """What the read-back shows, against what was sent. The pipeline adds the anchor and gives the verdict."""
        raise NotImplementedError

    async def finish(self, ip) -> None:
        """After the verdict, still in the session."""

    def result(self) -> dict:
        """The job's result once it has sent something."""
        return {}


async def run(manager, job, kind: type[DeviceJob]) -> dict:
    """Run one device job of the given kind, start to finish."""
    k = kind(manager, job)
    k.prepare()
    async with manager._ipod(job, backup=k.backup) as ip:
        todo = await k.plan(ip)
        if not isinstance(todo, Ops):
            return todo  # nothing sent, so (as always) no backups are pruned
        k.session = await ip.run(todo.ops, todo.assets)
        back, anchor = await _read_back(manager, ip, k)
        _verdict(job, ip, anchor, await k.verify(ip, back))
        await k.finish(ip)
    config.prune_backups()
    return k.result()


async def _read_back(manager, ip, k: DeviceJob):
    """A fresh copy of the iPod's database after the session: the job's own read, the anchor, the new snapshot."""
    d = await ip.reread()
    try:
        back = k.read_back(d)
        anchor = plan.read_db(d)["anchor"]
        await snapshot(manager, d, ip)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return back, anchor


def _verdict(job, ip, anchor, check: Check):
    """PASS only when the job's own check passed and the anchor did not move; said with what the read-back showed."""
    problems = check.problems
    if problems is not None and anchor != ip.anchor:
        problems.append(f"anchor moved to {anchor}")
    ok = check.ok and anchor == ip.anchor and not problems
    job.verdict = "PASS" if ok else "CHECK"
    listed = f" ({'; '.join(problems[:6])})" if problems else ""
    job.say(f"{check.summary}; anchor {anchor} -> {job.verdict}{listed}")


# ---- the iPod's library, as the window shows it ------------------------------------------------------------------
def query(dbdir, sql: str) -> list:
    """Rows from a copy of the iPod's database in dbdir (read from a scratch copy, so the folder is never changed)."""
    c, tmp = plan.open_copy(dbdir)
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


async def space(ip) -> dict:
    try:
        info = await ip.afc.get_device_info()
        return {"total": int(info.get("FSTotalBytes", 0)), "free": int(info.get("FSFreeBytes", 0))}
    except Exception as e:  # noqa: BLE001 - the device service fails in many ways; the window then shows no free space
        log.info("the iPod's free space is unknown: %s: %s", type(e).__name__, e)
        return {}


async def snapshot(manager, dbdir, ip) -> dict:
    """Build and save the library snapshot from a copy of the iPod's database; returns its stats."""
    snap = library.build_snapshot(dbdir, device=ip.device, space=await space(ip))
    library.save_snapshot(snap)
    manager.snapshot = snap
    return snap["stats"]


async def db_stamp(afc) -> list:
    """Size and time of the iPod's database files: a cheap way to tell whether its library changed."""
    out = []
    for f in ("iTunes_Control/iTunes/MediaLibrary.sqlitedb", "iTunes_Control/iTunes/MediaLibrary.sqlitedb-wal"):
        try:
            st = await afc.stat(f)
            out.append((st.get("st_size"), str(st.get("st_mtime"))))
        except Exception as e:  # noqa: BLE001 - a file the iPod can't stat (the -wal file comes and goes) has no stamp
            log.debug("no stamp for %s: %s: %s", f.rsplit("/", 1)[-1], type(e).__name__, e)
            out.append(None)
    return out
