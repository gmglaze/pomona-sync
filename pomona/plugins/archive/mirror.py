"""Copying into the archive, with the owner's safety rules (5 Dec 2026) kept in this one place:

  - this PC's files are only ever read;
  - every file is written under a temporary name in its folder in the archive (".pomona-archive-..."), read back and
    checked (its size and SHA-256 equal to the file on this PC, and the file on this PC unchanged while it was
    copied), and only then renamed into place, never over anything;
  - a new album is put together in a temporary folder beside where it goes, and renamed into place once every file is
    in it and checked, so the archive never shows half an album (fsutil.rename_new: the next free "name (2)" when
    the name is taken, never merged into another folder);
  - nothing in the archive is deleted: a file replaced, or one the folder on this PC no longer has, moves into the
    archive's own _to_delete beside the album (<album's parent>/_to_delete/<album>/, fsutil.to_delete_dir, keeping
    its place below the album), under the next free name when one is there already;
  - what fails part way leaves nothing half copied: the temporary file or folder (only ever one made here) goes, and
    a new artist or category folder made for it goes too while it is empty.

A folder's files are those directly in it and in its subfolders (a Scans folder), by their path from it with "/",
leaving out _to_delete, names that start with "." (Pomona's temporary ones, hidden ones) and Windows' desktop.ini and
Thumbs.db, which Explorer writes on its own."""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ...core import fsutil
from .pairs import FileRec

TEMP = ".pomona-archive-"
CHUNK = 1 << 20
IGNORE = frozenset({"desktop.ini", "thumbs.db"})
Check = Callable[[], None]  # raises when the job was cancelled (JobContext.check)
Say = Callable[[str], None]


class NotCopied(ValueError):
    """A file's copy in the archive didn't check out: nothing was put in its place."""


def _skipped(name: str) -> bool:
    return name.startswith((".", fsutil.TO_DELETE)) or name.lower() in IGNORE


def listing(folder: Path) -> dict[str, tuple[int, int]]:
    """A folder's files (see the module's docstring): path from the folder -> (size, time in ns). {} when it can't be
    listed (gone, or out of reach)."""
    out: dict[str, tuple[int, int]] = {}

    def walk(d: Path, rel: str) -> None:
        with os.scandir(d) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            if _skipped(e.name):
                continue
            if e.is_dir(follow_symlinks=False):
                walk(Path(e.path), f"{rel}{e.name}/")
            elif e.is_file(follow_symlinks=False):
                st = e.stat()
                out[f"{rel}{e.name}"] = (st.st_size, st.st_mtime_ns)

    try:
        walk(Path(folder), "")
    except OSError:
        return {}
    return out


def changed(now: Mapping[str, tuple[int, int]], files: Mapping[str, FileRec]) -> list[str]:
    """The files that differ from the record by their name, size or time: new, changed or gone, by path."""
    gone = [rel for rel in files if rel not in now]
    differ = [
        rel for rel, (size, t) in now.items() if (r := files.get(rel)) is None or (r.size, r.mtime_ns) != (size, t)
    ]
    return sorted(differ + gone)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _temp(folder: Path, name: str) -> Path:
    return folder / f"{TEMP}{secrets.token_hex(4)}-{name}"


def _write_copy(src: Path, out: Path) -> FileRec:
    """src written to out (a new file), hashed as it is read; the record of src as it was read."""
    before = src.stat()
    h, size = hashlib.sha256(), 0
    with open(src, "rb") as f, open(out, "xb") as g:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            size += len(chunk)
            g.write(chunk)
        g.flush()
        os.fsync(g.fileno())
    after = src.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or size != after.st_size:
        raise NotCopied(f"{src.name} changed on this PC while it was copied: nothing was put in its place")
    return FileRec(size, h.hexdigest(), after.st_mtime_ns)


def _checked(out: Path, rec: FileRec, name: str) -> None:
    """The copy read back from the archive: its size and SHA-256 must be the PC file's."""
    if out.stat().st_size != rec.size or sha256(out) != rec.sha256:
        raise NotCopied(f"{name}: its copy in the archive didn't read back as the file on this PC")


def copy_in(src: Path, dest: Path, first: Callable[[], object] | None = None) -> FileRec:
    """src copied to dest in the archive: written beside it under a temporary name and checked, then first() (which
    moves what is at dest aside), then renamed into place, never over anything. NotCopied (or OSError) leaves no
    temporary file behind."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp(dest.parent, dest.name)
    try:
        rec = _write_copy(src, tmp)
        _checked(tmp, rec, dest.name)
        if first is not None:
            first()
        if os.path.lexists(dest):
            raise NotCopied(f"{dest.name} is in the archive already: nothing was put over it")
        fsutil.rename_free(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return rec


def aside(album: Path, rel: str) -> Path:
    """A file of the archive's album moved into the archive's _to_delete beside the album, at its place below it (the
    next free name when one is there). Returns where it went."""
    dest = fsutil.to_delete_dir(album) / Path(rel).parent
    dest.mkdir(parents=True, exist_ok=True)
    return fsutil.rename_new(album / rel, dest, Path(rel).name)


# ---- a new album ----------------------------------------------------------------------------------------------
def _made_folders(folder: Path) -> list[Path]:
    """The folders mkdir would make for folder, the outermost first."""
    out = []
    while not folder.exists() and folder.parent != folder:
        out.append(folder)
        folder = folder.parent
    return out[::-1]


def first(pc: Path, into: Path, check: Check, say: Say) -> tuple[Path, dict[str, FileRec]]:
    """A new copy of the album folder pc in folder into (made if need be), under pc's name (the next free one when
    taken): put together in a temporary folder, each file checked, then renamed into place. Returns where it went and
    each file's record. On any failure (or Cancel) nothing of it is left in the archive."""
    files = listing(pc)
    if not files:
        raise ValueError(f"{pc.name} has no files to copy (or isn't there any more)")
    made = _made_folders(into)
    tmp = into / f"{TEMP}{secrets.token_hex(4)}"
    recs: dict[str, FileRec] = {}
    try:
        tmp.mkdir(parents=True)
        for i, rel in enumerate(files, 1):
            check()
            say(f"{pc.name}: copying {i} of {len(files)}, {rel}")
            recs[rel] = copy_in(pc / rel, tmp / rel)
        check()
        final = fsutil.rename_new(tmp, into, pc.name)
    except BaseException:
        if tmp.name.startswith(TEMP):  # only ever the temporary folder made just now
            shutil.rmtree(tmp, ignore_errors=True)
        for f in reversed(made):
            _rmdir_empty(f)
        raise
    return final, recs


def _rmdir_empty(folder: Path) -> None:
    try:
        folder.rmdir()  # only when empty: a folder made for the copy that failed
    except OSError:
        return


# ---- an album already there ---------------------------------------------------------------------------------------
def _mp3s(files: Mapping[str, tuple[int, int]]) -> set[str]:
    return {rel.casefold() for rel in files if rel.casefold().endswith(".mp3")}


def same_album(pc_files: Mapping[str, tuple[int, int]], there: Mapping[str, tuple[int, int]]) -> bool:
    """Whether a folder found in the archive under the album folder's own name is a copy of this album made without a
    record of it (the one-time copy of the done folder, a copy made by hand): at least half of its MP3s have names the
    folder on this PC has. Such a copy is brought in line with this PC's (sync) rather than given a second folder,
    "name (2)", beside it."""
    have = _mp3s(there)
    return bool(have) and 2 * len(have & _mp3s(pc_files)) >= len(have)


@dataclass
class Synced:
    """What a sync did: the files copied, those moved to the archive's _to_delete (where they went), and the record
    of every file as it now is in the archive (kept as it goes, so a sync that stops part way records what it did)."""

    files: dict[str, FileRec]
    copied: list[str] = field(default_factory=list)
    moved: dict[str, str] = field(default_factory=dict)


def _same(pc_file: Path, rec: FileRec | None, now: tuple[int, int]) -> FileRec | None:
    """The record of a file whose content is as last copied (its size and SHA-256), with its time now; else None."""
    if rec is None or rec.size != now[0]:
        return None
    if rec.mtime_ns == now[1]:
        return rec
    return FileRec(rec.size, rec.sha256, now[1]) if sha256(pc_file) == rec.sha256 else None


def _replace(pc: Path, archive: Path, rel: str, there: bool, done: Synced) -> None:
    """One file of the archive's album brought up to this PC's: the copy made beside it and checked first, then what
    was there moved to _to_delete, then the copy renamed into place. A file there already the same (a sync that
    stopped before it noted it) is only noted."""
    if there:
        sha = sha256(pc / rel)
        if sha == sha256(archive / rel):
            st = (pc / rel).stat()
            done.files[rel] = FileRec(st.st_size, sha, st.st_mtime_ns)
            return

    def away() -> None:
        if there:
            done.moved[rel] = str(aside(archive, rel))

    done.files[rel] = copy_in(pc / rel, archive / rel, away)
    done.copied.append(rel)


def sync(
    pc: Path,
    archive: Path,
    files: Mapping[str, FileRec],
    check: Check,
    say: Say,
    done: Synced,
    only_recorded: bool = False,
) -> Synced:
    """The archive's album (archive) brought in line with the album folder on this PC (pc): each file new or changed
    since the last copy is copied (what it replaces moves to the archive's _to_delete), and each file the archive's
    album has that the folder on this PC hasn't moves to _to_delete. done is filled in as it goes.
    only_recorded: only a file the record has (files) moves there, for the temporary copy of an album imported from the
    archive (17 Dec 2026): it holds the songs and small files that were copied, not the whole album, so what it never
    had is not "gone"."""
    now, have = listing(pc), listing(archive)
    if not now:
        raise ValueError(f"{pc.name} has no files now (or isn't there any more): the archive's copy is left as it is")
    for rel in sorted(now):
        check()
        if rel in have and (same := _same(pc / rel, files.get(rel), now[rel])) is not None:
            done.files[rel] = same
            continue
        say(f"{pc.name}: copying {rel}")
        _replace(pc, archive, rel, rel in have, done)
    for rel in sorted(set(have) - set(now)):
        if only_recorded and rel not in files:
            continue
        check()
        done.moved[rel] = str(aside(archive, rel))
        say(f"{pc.name}: {rel} isn't on this PC any more: moved to the archive's _to_delete")
        done.files.pop(rel, None)
    return done
