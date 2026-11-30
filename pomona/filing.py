"""Filing: a finished album's folder moves from the incoming folder to the done folder (decided 30 Nov 2026: "once a
new album is fully updated with tags and deployed to the main iPod, and that is all verified, then we can move the
folder to done").

Settings: file_done (the switch, off by default), file_from (the incoming folder) and file_to (the done folder), both
inside the music folders Pomona may use (config.library_roots). Filing applies to a send of a whole folder that sits
directly in file_from, and runs once its session has closed (Send.after). The folder moves, keeping its name, when:

  - the send ended PASS: everything planned is on the iPod, read back and checked, and the anchor held;
  - the cleaned tags were written back to the folder without a failure (when write-back is on);
  - no other job waits for or works on that folder;
  - no song in it waits for an explicit-content decision (Cleanup, Explicit content);
  - nothing of that name is in file_to already.

Otherwise it stays, and Activity says why. Once moved, the explicit-content records of its songs point at the new
place. Nothing is copied over anything: the move is a rename on the same drive (a copy, then the old folder removed,
across drives), and a folder of the same name in file_to stops it."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import config

if TYPE_CHECKING:
    from .jobs.manager import Manager
    from .jobs.model import Job

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Outcome:
    """Where the folder went (None: it stayed), and why it stayed ("" when it moved)."""

    moved_to: str | None
    why: str

    def view(self) -> dict[str, str | None]:
        return {"moved_to": self.moved_to, "why": self.why or None}


def _key(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(p)))


def folders(settings: Mapping[str, Any] | None = None) -> tuple[Path, Path] | None:
    """(incoming, done) when filing is switched on and both folders are set; else None."""
    s = config.settings() if settings is None else settings
    a, b = str(s.get("file_from") or ""), str(s.get("file_to") or "")
    return (Path(a), Path(b)) if s.get("file_done") is True and a and b else None


def applies(folder: Path, settings: Mapping[str, Any] | None = None) -> bool:
    """Whether filing is on and this folder sits directly in the incoming folder."""
    pair = folders(settings)
    return pair is not None and _key(folder.parent) == _key(pair[0])


def blocker(
    job: Job,
    folder: Path,
    write_back: Sequence[Mapping[str, Any]] | None,
    others: Sequence[Job],
    waiting_for_decision: Callable[[Path], int],
    done: Path,
) -> str:
    """Why the folder can't move now ("" when it can)."""
    if job.verdict != "PASS":
        return f"the send ended {job.verdict or 'without a verdict'}"
    if job.params.get("files"):
        return "only some of its songs were sent"
    failed = [w for w in write_back or [] if w.get("error")]
    if failed:
        return f"the tags couldn't be written back to {len(failed)} of its songs"
    if not folder.is_dir():
        return "the folder is no longer there"
    if not done.is_dir():
        return f"the done folder ({done}) isn't there"
    busy = [j for j in others if j is not job and _key(str(j.params.get("folder") or "")) == _key(folder)]
    if busy:
        return f"another job is using it ({busy[0].title})"
    n = waiting_for_decision(folder)
    if n:
        return f"{n} of its songs wait for an explicit-content decision (Cleanup)"
    if (done / folder.name).exists():
        return f"{folder.name} is in the done folder already"
    return ""


def _waiting_for_decision(folder: Path) -> int:
    from .explicit import record, service

    inside = _key(folder) + os.sep
    return sum(
        1
        for rec in service.store().all()
        if _key(rec["file"]).startswith(inside) and any(record.needs_decision(c) for c in rec.get("candidates", []))
    )


def _repoint(old: Path, new: Path) -> int:
    """The explicit-content records of the moved songs now name their new place. How many changed."""
    from .explicit import service

    st, inside, n = service.store(), _key(old) + os.sep, 0
    for rec in st.all():
        if _key(rec["file"]).startswith(inside):
            rec["file"] = str(new / os.path.relpath(rec["file"], old))
            st.save(rec)
            n += 1
    return n


def file_album(manager: Manager, job: Job, folder: Path, write_back: Sequence[Mapping[str, Any]] | None) -> Outcome:
    """After a send's session: move its folder to the done folder if it is finished (see above). Says what it did."""
    pair = folders()
    if pair is None or not applies(folder):
        return Outcome(None, "")
    done = pair[1]
    active = [j for j in manager.list_jobs() if j.state in ("queued", "waiting", "running")]
    why = blocker(job, folder, write_back, active, _waiting_for_decision, done)
    if why:
        job.say(f"stays in {folder.parent.name}: {why}")
        return Outcome(None, why)
    dest = done / folder.name
    try:
        shutil.move(os.fspath(folder), os.fspath(dest))
    except OSError as e:  # a file open in another program, the drive full: the folder stays where it was
        job.say(f"stays in {folder.parent.name}: it couldn't be moved ({type(e).__name__}: {e})")
        return Outcome(None, f"it couldn't be moved ({type(e).__name__})")
    try:
        _repoint(folder, dest)
    except (OSError, ValueError) as e:  # the move stands; a record left pointing at the old place is found again
        log.warning("explicit-content records not repointed after filing %s: %s", folder.name, e)
    job.say(f"filed: moved {folder.name} to {done.name}")
    log.info("filed %s into %s", folder, done)
    return Outcome(str(dest), "")
