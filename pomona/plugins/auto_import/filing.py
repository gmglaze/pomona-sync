"""Filing: a finished album's folder moves from the incoming folder to the done folder (decided 30 Nov 2026: "once a
new album is fully updated with tags and deployed to the main iPod, and that is all verified, then we can move the
folder to done").

Since 15 Dec 2026 it is part of the Auto-import plugin (the owner: "separate it out into an auto-import plugin"), which
runs it from the after_send hook, so only while the plugin is on. Settings: file_done (the switch, off by default),
file_from (the incoming folder) and file_to (the done folder), both inside the music folders Pomona may use
(config.library_roots), kept at the top of settings.json where they always were. Filing applies to a send of a whole
folder that sits directly in file_from, and runs once its session has closed (Send.after, which asks the plugins). The
folder moves, keeping its name, when:

  - the send ended PASS: everything planned is on the iPod, read back and checked, and the anchor held;
  - the cleaned tags were written back to the folder without a failure (when write-back is on);
  - no other job waits for or works on that folder;
  - no gate holds it: each plugin switched on has one (Plugin.holds_folder), such as Explicit content's (a song
    waiting for an explicit-content decision, or one the send's checks flagged as maybe explicit without a settled
    outcome). The flagged songs are the send's own (Send.after names them as they are in the folder after the
    write-back; jobs.concerns.flagged_songs). A gate that raises holds the folder: one held can be filed later;
  - nothing of that name is in file_to already.

Otherwise it stays, and Activity (and History, on the import's line) says why. Once moved, the gates are told
(Plugin.folder_moved: Explicit content repoints the records of its songs). Nothing is copied over anything: the move
is a rename on the same drive (a copy, then the old folder removed, across drives), and a folder of the same name in
file_to stops it.

An album in disc folders, or in the one album folder another wraps, is its outer folder (core/albumfolder.py): it
sits directly in file_from and moves whole, no empty shell left behind. An album in a folder of several albums
(a two-part album, a discography, a weekly pack directly in file_from) is filed on its own, into file_to; the folder
of several follows once it holds no music any more, only empty folders and files that aren't music (14 Dec 2026)."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import config
from ...core import albumfolder

if TYPE_CHECKING:
    from ...jobs.manager import Manager
    from ...jobs.model import Job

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
    """Whether filing is on and this folder sits directly in the incoming folder, or in a folder of several albums
    there (within)."""
    pair = folders(settings)
    return pair is not None and (_key(folder.parent) == _key(pair[0]) or within(folder, pair[0]) is not None)


def within(folder: Path, incoming: Path) -> Path | None:
    """The folder directly in the incoming folder that holds this album folder as one of its albums (a folder of
    several; 14 Dec 2026), else None. A disc's folder is never one: its album is the folder above it. Once all but one
    of its albums are filed, the folder left wraps the last, which is still filed on its own when it was imported so."""
    up = folder.parent
    if _key(up.parent) != _key(incoming) or _key(up) == _key(incoming) or not folder.is_dir():
        return None
    if albumfolder.parts(up, wrapped=False) or not albumfolder.is_album(folder, wrapped=False):
        return None  # up is an album itself (songs of its own, or folder is one of its discs), or folder is none
    return up


def blocker(
    job: Job,
    folder: Path,
    write_back: Sequence[Mapping[str, Any]] | None,
    others: Sequence[Job],
    done: Path,
    holds: Callable[[Path], str] = lambda folder: "",
) -> str:
    """Why the folder can't move now ("" when it can). holds: why the gates hold it ("" when they don't)."""
    if job.verdict != "PASS":
        return f"the send ended {job.verdict or 'without a verdict'}"
    if job.params.get("files"):
        return "only some of its songs were sent"
    failed = [w for w in write_back or [] if w.get("error")]
    if failed:
        return f"the tags couldn't be written back to {len(failed)} of its songs"
    if not folder.is_dir():
        return "the folder is no longer there"
    from .. import registry

    if registry.kept(folder):
        return "its folder is in the archive, which Pomona never moves anything out of"
    if not done.is_dir():
        return f"the done folder ({done}) isn't there"
    busy = [j for j in others if j is not job and _key(str(j.params.get("folder") or "")) == _key(folder)]
    if busy:
        return f"another job is using it ({busy[0].title})"
    why = holds(folder)
    if why:
        return why
    if (done / folder.name).exists():
        return f"{folder.name} is in the done folder already"
    return ""


def gates(folder: Path, flagged: Sequence[str]) -> str:
    """Why a gate holds the folder: the first plugin switched on whose gate does ("" when none does). One that
    raises holds it."""
    from .. import registry

    return registry.holds_folder(folder, tuple(flagged))


def moved(old: Path, new: Path) -> None:
    """Tell the gates the folder moved: each plugin switched on (Explicit content repoints its records)."""
    from .. import registry

    registry.folder_moved(old, new)


def file_album(
    manager: Manager,
    job: Job,
    folder: Path,
    write_back: Sequence[Mapping[str, Any]] | None,
    flagged: Sequence[str] = (),
) -> Outcome:
    """After a send's session: move its folder to the done folder if it is finished (see above). Says what it did.
    flagged: the names (in the folder now) of the songs the send's checks flagged as maybe explicit."""
    pair = folders()
    if pair is None or not applies(folder):
        return Outcome(None, "")
    done, outer = pair[1], within(folder, pair[0])
    active = [j for j in manager.list_jobs() if j.state in ("queued", "waiting", "running")]
    why = blocker(job, folder, write_back, active, done, lambda f: gates(f, flagged))
    if why:
        job.say(f"stays in {folder.parent.name}: {why}")
        return Outcome(None, why)
    dest = done / folder.name
    try:
        shutil.move(os.fspath(folder), os.fspath(dest))
    except OSError as e:  # a file open in another program, the drive full: the folder stays where it was
        job.say(f"stays in {folder.parent.name}: it couldn't be moved ({type(e).__name__}: {e})")
        return Outcome(None, f"it couldn't be moved ({type(e).__name__})")
    moved(folder, dest)
    job.say(f"filed: moved {folder.name} to {done.name}")
    log.info("filed %s into %s", folder, done)
    if outer is not None:
        _emptied(job, outer, done)
    return Outcome(str(dest), "")


def _emptied(job: Job, outer: Path, done: Path) -> None:
    """A folder of several albums whose last album was filed: it follows into the done folder once nothing in it is
    music (what is left is its notes, its covers and empty folders). One that still holds music stays, quietly: its
    other albums wait in Ready to import."""
    if albumfolder.holds_music(outer):
        return
    dest = done / outer.name
    if dest.exists():
        job.say(f"{outer.name} stays in {outer.parent.name}: {outer.name} is in the done folder already")
        return
    try:
        shutil.move(os.fspath(outer), os.fspath(dest))
    except OSError as e:  # a file open in another program: it stays, and nothing of an album is in it
        job.say(f"{outer.name} stays in {outer.parent.name}: it couldn't be moved ({type(e).__name__}: {e})")
        return
    job.say(f"filed: moved {outer.name} to {done.name}, as no album is left in it")
    log.info("filed %s into %s (its albums filed)", outer, done)
