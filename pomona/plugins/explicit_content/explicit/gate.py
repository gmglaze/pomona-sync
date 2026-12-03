"""Explicit content's filing gate (filing.py): what holds a sent album's folder in the incoming folder, and its records
repointed once the folder has moved to the done folder.

The folder stays while a song in it waits for an explicit-content decision (Cleanup, Explicit content), and, while the
audio scan is switched on and set up, while a song the send's checks flagged as maybe explicit (Apple's catalogue or
the lyrics screen) has no settled outcome: nothing to clean, all its words not explicit, a clean version made, or kept
explicit (service.unsettled). One not scanned yet, being scanned, waiting for a listen or approved with no clean
version made keeps the folder. The flagged songs are the send's own, named as they are in the folder after the
write-back, and each is found by its audio, so a song renamed since (EXPLICIT added) or a folder sent again is judged
the same way. With the scan off or not set up, flagged songs don't hold the folder."""

import logging
import os
from collections.abc import Sequence
from pathlib import Path

from . import record, service

log = logging.getLogger(__name__)


def _key(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(p)))


def holds(folder: Path, flagged: Sequence[str]) -> str:
    """Why the folder can't move yet ("" when explicit content lets it go)."""
    n = waiting_for_decision(folder)
    if n:
        return f"{n} of its songs wait for an explicit-content decision (Cleanup)"
    return unsettled(folder, flagged)


def waiting_for_decision(folder: Path) -> int:
    """How many songs in the folder wait for a listen (an explicit-content decision)."""
    inside = _key(folder) + os.sep
    return sum(1 for rec in service.store().all() if _key(rec["file"]).startswith(inside) and record.waiting(rec))


def unsettled(folder: Path, flagged: Sequence[str]) -> str:
    """Why the songs the send flagged hold the folder ("" when they don't)."""
    try:
        return service.unsettled(folder, flagged)
    except (OSError, ValueError) as e:  # the send stands: the folder just stays, and says why
        log.warning("flagged songs of %s not checked: %s: %s", folder.name, type(e).__name__, e)
        return f"its songs flagged as maybe explicit couldn't be checked ({type(e).__name__})"


def moved(old: Path, new: Path) -> int:
    """The explicit-content records of the moved songs (and of the clean copies made in it) now name their new
    place. How many changed."""
    st, inside, n = service.store(), _key(old) + os.sep, 0
    for rec in st.all():
        out, changed = rec.get("output"), False
        if _key(rec["file"]).startswith(inside):
            rec["file"] = str(new / os.path.relpath(rec["file"], old))
            changed = True
        if out and _key(out["file"]).startswith(inside):
            out["file"] = str(new / os.path.relpath(out["file"], old))
            changed = True
        if changed:
            st.save(rec)
            n += 1
    return n
