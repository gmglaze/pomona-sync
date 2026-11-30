"""Each iPod's own folder in Pomona's data folder (decided 30 Nov 2026: "a second iPod must not replace the first one's
cache or sync status").

  <data folder>/devices/<udid>/snapshot/   its library as last read (library.json), the plain read a refresh takes
                                           (db) and the read kept after a session (db_<job uid>)
  <data folder>/devices/<udid>/backups/    the backup of its database each writing session takes first
  <data folder>/devices/<udid>/art/        its covers, read off it for the window
  <data folder>/devices/<udid>/state.json  its cover-id high-water mark

Before 1.5.0 the data folder held one of each (snapshot/, backups/, art/, state.json), for whichever iPod was read
last. migrate() moves them into the main iPod's folder, once, the first time the main iPod is known."""

from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .. import config
from ..core import fsutil

log = logging.getLogger(__name__)

UDID = re.compile(r"[0-9A-Za-z-]{1,64}")  # as Settings keep it (config._TEXT["main_device"])
KEEP_BACKUPS = 10  # per iPod
FAKE = "TEST-IPOD"  # the demo mode's iPod


@dataclass(frozen=True)
class Dirs:
    """One iPod's folders. made() creates them."""

    udid: str
    root: Path

    @property
    def snapshot(self) -> Path:
        return self.root / "snapshot"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def art(self) -> Path:
        return self.root / "art"

    @property
    def state(self) -> Path:
        return self.root / "state.json"

    def made(self) -> Dirs:
        for d in (self.snapshot, self.backups, self.art):
            d.mkdir(parents=True, exist_ok=True)
        return self


def check(udid: object) -> str:
    """A UDID as a folder name: letters, digits and dashes. Raises ValueError for anything else."""
    if not isinstance(udid, str) or not UDID.fullmatch(udid):
        raise ValueError(f"not an iPod's UDID: {udid!r}")
    return udid


def root() -> Path:
    return config.DATA / "devices"


def dirs(udid: str) -> Dirs:
    """The iPod's folders, made if they aren't there yet."""
    return Dirs(check(udid), fsutil.within(root(), udid)).made()


def known() -> list[str]:
    """The UDIDs that have a folder."""
    r = root()
    return sorted(p.name for p in r.iterdir() if p.is_dir() and UDID.fullmatch(p.name)) if r.is_dir() else []


def prune_backups(d: Dirs, keep: int = KEEP_BACKUPS) -> None:
    """An iPod's newest backups stay; older ones go."""
    olds = sorted((p for p in d.backups.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)[keep:]
    for p in olds:
        shutil.rmtree(p, ignore_errors=True)


def _legacy() -> list[tuple[Path, str]]:
    """The pre-1.5.0 folders and file in the data folder that still hold something: (path, name in the iPod's)."""
    found = []
    for name in ("snapshot", "backups", "art"):
        p = config.DATA / name
        if p.is_dir() and any(p.iterdir()):
            found.append((p, name))
    if (config.DATA / "state.json").is_file():
        found.append((config.DATA / "state.json", "state.json"))
    return found


def migrate(udid: str) -> list[str]:
    """Move the pre-1.5.0 snapshot, backups, covers and cover-id mark into this iPod's folder (the main iPod's: it
    was the only one Pomona read since 1.3.2). A part the iPod's folder already has is left where it is. Returns
    what moved."""
    d, moved = dirs(udid), []
    for src, name in _legacy():
        dest = d.root / name
        if (dest.is_dir() and any(dest.iterdir())) or dest.is_file():
            log.info("not moving %s: %s already has one", src, d.root)
            continue
        try:
            if dest.is_dir():
                dest.rmdir()  # made empty by dirs()
            os.replace(src, dest)
            moved.append(name)
        except OSError as e:  # in use, or another drive: it stays, and is tried again at the next start
            log.warning("could not move %s into %s: %s", src, d.root, e)
    if moved:
        log.info("moved %s into the folder of iPod %s", ", ".join(moved), udid)
    return moved
