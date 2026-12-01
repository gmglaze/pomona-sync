"""keep: send an iPod the albums its keep rules want and it doesn't have yet (devices/rules.py). A local job: it
looks at the iPod's library as last read and queues one send per album folder (hands-off, never removing anything),
at most MAX at a time; each waits for the iPod like any other. Run after the iPod's library is read when its rules
say auto, and on Check now (POST /api/keep)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ... import jobs
from ...devices import main, rules
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager

MAX = 40  # sends queued by one keep job; the rest go at the next one


def run(manager: Manager, job: Job) -> dict[str, object]:
    udid = job.udid
    name = main.label(udid) if udid else "the iPod"
    if not udid:
        raise ValueError("keep needs an iPod (device)")
    r = rules.load(udid)
    if not r.keep:
        job.say(f"{name} keeps no folders: nothing to send")
        job.verdict = "PASS"
        return {"queued": [], "folders": 0}
    snap = manager.library_of(udid)
    if snap is None:
        job.say(f"{name}'s library hasn't been read yet: plug it in, and its rules run once it is read")
        job.verdict = "CHECK"
        return {"queued": [], "folders": len(r.keep)}
    busy = {
        str(j.params.get("folder"))
        for j in manager.list_jobs()
        if j.kind == "send" and j.udid == udid and j.state in jobs.ACTIVE
    }
    todo = [a for a in rules.due(udid, snap) if a.path not in busy]
    for a in todo[:MAX]:
        what = a.album or a.name
        params = {"folder": a.path, "auto": True, "remove_missing": False, "keep": True}
        manager.submit(jobs.Job("send", f"Keep {what} on {name}", params, udid=udid))
    left = len(todo) - min(len(todo), MAX)
    job.say(
        f"{len(r.keep)} folder(s) kept on {name}: {min(len(todo), MAX)} album(s) to send"
        + (f", {left} more at the next check" if left else "")
        + ("" if todo else " (it has them all)")
    )
    job.verdict = "PASS"
    return {"queued": [a.path for a in todo[:MAX]], "more": left, "folders": len(r.keep)}
