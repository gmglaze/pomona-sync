"""The Archive plugin's record of its pairs: each album folder on this PC it looks after, that folder's copy in the
archive, and each file's size, SHA-256 and time at the last copy that was checked. Kept in
<data>/plugins/archive/pairs.json (the plugin's own folder, Host.state_dir), written crash-safe
(fsutil.atomic_write_json) and never saved over when it is there but can't be read now: an OSError leaves it alone
until it opens, and a file that isn't JSON is kept aside (fsutil.set_aside), as asked.json and settings.json are.

A pair (Pair):
  id       its own name, never shown: a plan names its pair by it, so the plan follows the folder when filing moves it
  pc       the album folder on this PC
  archive  its copy in the archive; "" until the first copy is made
  files    each file's path in the folder ("Scans/front.jpg" in a subfolder) -> its size, SHA-256 and time (ns) when
           it was last copied and checked
  copied   when that was (0 before the first copy)
  want     "first" (the first copy waits), "sync" (a job changed the folder: Make clean versions), or "" (the watch
           compares the folder with files)
  tries    how often a plan's job found the archive out of reach: a new plan is made for it once the archive is back
  note     why it waits ("" when it doesn't): no category known for its genre, say

An album imported from the archive (17 Dec 2026, staging.py) has a pair too, whose pc is its temporary copy on this PC
and whose archive is the album folder it was copied from, so it is never a new album to archive and the later-changes
sync writes what the import changed back over it. Its extra fields:
  staged    the temporary folder it lives in (<state>/staging/<job uid>), which is removed once nothing needs it; ""
            for an album that came from this PC
  sent      when the send of the copy passed and its tags were written back to it (0: not yet)
  send_uid  the send job's uid, for Activity's row
  flagged   the songs the send flagged as maybe explicit, by their names in the copy (asked of the plugins' gates)
  updated   how many files the sync has written to the archive so far
  line      what Activity says about it now"""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

from ...core import fsutil

log = logging.getLogger(__name__)

FILE = "pairs.json"
FIRST, SYNC = "first", "sync"
_LOCK = threading.RLock()  # every read-change-write of the record, from any thread (the look, a job, filing)


def key(path: str | os.PathLike[str]) -> str:
    """A folder's path as pairs are matched by it: normalised, and without case where the system ignores it."""
    return os.path.normcase(os.path.normpath(os.fspath(path)))


def under(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """Whether path is root or inside it."""
    a, b = key(path), key(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


@dataclass(frozen=True)
class FileRec:
    """A file as it was last copied and checked: its size, SHA-256 and time (ns) on this PC."""

    size: int
    sha256: str
    mtime_ns: int


@dataclass
class Pair:
    id: str
    pc: str
    archive: str = ""
    files: dict[str, FileRec] = field(default_factory=dict)
    copied: float = 0.0
    want: str = FIRST
    tries: int = 0
    note: str = ""
    added: float = 0.0
    staged: str = ""
    sent: float = 0.0
    send_uid: str = ""
    flagged: list[str] = field(default_factory=list)
    updated: int = 0
    line: str = ""

    @property
    def name(self) -> str:
        """The album folder's name (the archive's copy keeps it)."""
        return Path(self.pc).name

    def view(self) -> dict[str, Any]:
        return asdict(self)


def _file_rec(v: object) -> FileRec | None:
    if not isinstance(v, dict):
        return None
    size, sha, t = v.get("size"), v.get("sha256"), v.get("mtime_ns")
    if isinstance(size, int) and isinstance(sha, str) and isinstance(t, int):
        return FileRec(size, sha, t)
    return None


def _num(v: object) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _pair(d: object) -> Pair | None:
    """A pair read back, or None for an entry that isn't one."""
    if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not isinstance(d.get("pc"), str):
        return None
    files = d.get("files")
    return Pair(
        id=d["id"],
        pc=d["pc"],
        archive=str(d.get("archive") or ""),
        files={str(k): r for k, v in files.items() if (r := _file_rec(v))} if isinstance(files, dict) else {},
        copied=_num(d.get("copied")),
        want=d["want"] if d.get("want") in (FIRST, SYNC) else "",
        tries=int(_num(d.get("tries"))),
        note=str(d.get("note") or ""),
        added=_num(d.get("added")),
        staged=str(d.get("staged") or ""),
        sent=_num(d.get("sent")),
        send_uid=str(d.get("send_uid") or ""),
        flagged=[str(x) for x in d["flagged"]] if isinstance(d.get("flagged"), list) else [],
        updated=int(_num(d.get("updated"))),
        line=str(d.get("line") or ""),
    )


class Pairs:
    """The record in one folder (the plugin's state folder)."""

    def __init__(self, folder: Path) -> None:
        self.file = Path(folder) / FILE

    def _read(self) -> list[Pair] | None:
        """The pairs; None when the file is there but can't be opened now (then nothing is written)."""
        try:
            raw = fsutil.read_json(self.file)
        except FileNotFoundError:
            return []
        except OSError as e:
            log.warning("the archive's record of albums can't be read now (%s)", e)
            return None
        except ValueError as e:
            fsutil.set_aside(self.file, e)
            return []
        items = raw.get("pairs") if isinstance(raw, dict) else None
        return [p for d in items or [] if (p := _pair(d)) is not None]

    def _write(self, items: list[Pair]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(self.file, {"pairs": [p.view() for p in items]})

    def all(self) -> list[Pair]:
        """Every pair, oldest first; [] while the file can't be read."""
        with _LOCK:
            return self._read() or []

    def get(self, pid: object) -> Pair | None:
        return next((p for p in self.all() if p.id == pid), None)

    def find(self, pc: str | os.PathLike[str]) -> Pair | None:
        """The pair of an album folder on this PC, if it has one."""
        k = key(pc)
        return next((p for p in self.all() if key(p.pc) == k), None)

    def _change(self, fn: Callable[[list[Pair]], object]) -> object:
        """Read, change and write the record under the lock. OSError when it can't be read now: nothing is saved."""
        with _LOCK:
            items = self._read()
            if items is None:
                raise OSError("the archive's record of albums can't be opened now: try again in a moment")
            out = fn(items)
            self._write(items)
            return out

    def add(self, pc: str | os.PathLike[str]) -> Pair:
        """The pair of an album folder, made (its first copy waiting) if it has none yet."""

        def add(items: list[Pair]) -> Pair:
            have = next((p for p in items if key(p.pc) == key(pc)), None)
            if have is not None:
                return have
            p = Pair(id=secrets.token_hex(6), pc=os.fspath(pc), added=time.time())
            items.append(p)
            return p

        return cast(Pair, self._change(add))

    def add_staged(self, pc: str | os.PathLike[str], archive: str, files: dict[str, FileRec], staged: str) -> Pair:
        """The pair of an album imported from the archive, made whole in one step (its archive folder and the files as
        copied from it are there from the start, so no look takes it for a new album to archive)."""

        def add(items: list[Pair]) -> Pair:
            p = Pair(
                id=secrets.token_hex(6),
                pc=os.fspath(pc),
                archive=archive,
                files=files,
                copied=time.time(),
                want="",
                added=time.time(),
                staged=staged,
            )
            items[:] = [x for x in items if key(x.pc) != key(pc)] + [p]
            return p

        return cast(Pair, self._change(add))

    def remove(self, pid: str) -> bool:
        """A pair dropped from the record (its temporary copy is gone). Whether it was there."""

        def rm(items: list[Pair]) -> bool:
            n = len(items)
            items[:] = [p for p in items if p.id != pid]
            return len(items) != n

        return bool(self._change(rm))

    def update(self, pid: str, **changes: object) -> Pair | None:
        """Set some of a pair's fields (want, note, tries, archive, files, copied); None when it has gone."""

        def upd(items: list[Pair]) -> Pair | None:
            p = next((p for p in items if p.id == pid), None)
            if p is not None:
                for k, v in changes.items():
                    setattr(p, k, v)
            return p

        got = self._change(upd)
        return got if isinstance(got, Pair) else None

    def moved(self, old: str | os.PathLike[str], new: str | os.PathLike[str]) -> bool:
        """An album folder moved on this PC (filing): its pair follows it. Whether it had one."""

        def mv(items: list[Pair]) -> bool:
            p = next((p for p in items if key(p.pc) == key(old)), None)
            if p is not None:
                p.pc = os.fspath(new)
            return p is not None

        return bool(self._change(mv))
