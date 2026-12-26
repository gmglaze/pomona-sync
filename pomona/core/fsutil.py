"""Crash-safe file writes (contract C1 in the review handover).

Every file Pomona rewrites (your MP3s during tag write-back, and its own JSON files) is written to a temporary file
beside the target, flushed to disk, and then swapped into place with os.replace, which is atomic on the same
volume. A crash, a pulled plug or a file locked by another program leaves either the old file or the new one,
never half of each.

On Windows a file another program has open (an antivirus scan, Explorer's preview) refuses the swap for a
moment with PermissionError; the swap is retried a few times before giving up. Reading such a file can be refused
the same way, so read_bytes and read_text retry too.

Two conventions for folders live here too, so every part of Pomona keeps them alike: a new folder never goes over
one that is there (rename_new takes the next free "name (2)", as an extracted zip does), and what Pomona replaces is
moved into _to_delete, never deleted (to_delete_dir), for the owner to empty.
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

RETRIES, RETRY_DELAY = 5, 0.2
StrPath = str | os.PathLike[str]  # a path as a string or a Path
TO_DELETE = "_to_delete"  # where Pomona moves what it replaces; nothing in it is deleted by Pomona


def within(root: StrPath, *parts: str) -> Path:
    """root joined with parts, refused (ValueError) unless the result stays inside root. For paths built from
    values that came in a request (an import's id, a track's key, a probe's name): each is checked where it arrives
    too, and this keeps every path builder safe on its own rather than trusting its callers."""
    base = os.path.normpath(os.fspath(root))
    full = os.path.normpath(os.path.join(base, *parts))
    if not full.startswith(base + os.sep):
        raise ValueError(f"{os.path.join(*parts) if parts else ''!r} is not a name inside {base}")
    return Path(full)


def _tmp_beside(path: Path) -> Path:
    """A temporary name beside path, unique to this process and thread: two writers of the same file at once (two
    threads, or two job managers in one process) must never share one, or the second finds it gone (1 Dec 2026)."""
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def replace(src: StrPath, dst: StrPath, retries: int = RETRIES, delay: float = RETRY_DELAY) -> None:
    """os.replace(src, dst), retried on PermissionError (Windows sharing violations)."""
    for i in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == retries - 1:
                raise
            time.sleep(delay)


def read_bytes(path: StrPath, retries: int = RETRIES, delay: float = RETRY_DELAY) -> bytes:
    """path's bytes, retried on PermissionError: on Windows a file can't be opened for a moment while another
    program has it open without sharing (an antivirus scan) or while it is being swapped in by replace(). Seen on
    devices.json, read by the window while a job saved it, about twenty times in an evening (2 Dec 2026).
    FileNotFoundError is never retried."""
    for _ in range(retries - 1):
        try:
            return Path(path).read_bytes()
        except PermissionError:
            time.sleep(delay)
    return Path(path).read_bytes()  # the last try: its PermissionError is the caller's


def read_text(path: StrPath, encoding: str = "utf-8", retries: int = RETRIES, delay: float = RETRY_DELAY) -> str:
    return read_bytes(path, retries, delay).decode(encoding)


def read_json(path: StrPath) -> object:
    """path's JSON, read with retries (read_text): FileNotFoundError when there is no file, OSError when it is there
    but can't be opened now, ValueError when it opens but isn't JSON. A caller that saves the file again must not
    save over one that is there but couldn't be read (5 Dec 2026: settings.json read as the defaults once while an
    antivirus scan held it, and the next save wrote the defaults over the owner's settings)."""
    return json.loads(read_text(path))


def set_aside(path: StrPath, why: object) -> Path:
    """A file that opens but can't be used (not JSON, or not what it should hold): kept beside it as
    <name>.unreadable-<time>, so a new one can start and nothing is lost. Returns its new path; OSError if it can't
    be moved (then the caller writes nothing)."""
    path = Path(path)
    kept = path.with_name(f"{path.name}.unreadable-{time.strftime('%Y%m%d_%H%M%S')}")
    replace(path, kept)
    log.warning("%s can't be used (%s): kept as %s, and a new one started", path.name, why, kept.name)
    return kept


def atomic_write_bytes(path: StrPath, data: bytes) -> None:
    """Write data to path so that path always holds either its old content or all of data."""
    path = Path(path)
    tmp = _tmp_beside(path)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_text(path: StrPath, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: StrPath, obj: object, indent: int = 1) -> None:
    atomic_write_text(path, json.dumps(obj, indent=indent, ensure_ascii=False, default=str) + "\n")


def atomic_copy(src: StrPath, dst: StrPath) -> None:
    """Copy src over dst atomically (dst always whole: the old file or the full copy)."""
    atomic_write_bytes(dst, Path(src).read_bytes())


def write_new(path: StrPath, data: bytes) -> None:
    """Create path with data; refuse (FileExistsError) if it already exists. For backups that must never be
    overwritten."""
    with open(path, "xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def free_name(parent: Path, name: str) -> Path:
    """parent/name when nothing has that name, else the next free "name (2)", "name (3)"... ValueError when 999 are
    taken."""
    for i in range(1, 1000):
        cand = parent / (name if i == 1 else f"{name} ({i})")
        if not os.path.lexists(cand):
            return cand
    raise ValueError(f"{parent} already has {name} and 998 more of that name")


def rename_free(src: StrPath, dst: StrPath, retries: int = RETRIES, delay: float = RETRY_DELAY) -> None:
    """os.rename(src, dst), retried on PermissionError (Windows: a file something else is reading for a moment, such as
    an antivirus scan or an indexer, can't be renamed). Never retried onto a name that is taken by then."""
    for i in range(retries):
        if i and os.path.lexists(dst):
            raise FileExistsError(f"{os.fspath(dst)} is there already")
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if i == retries - 1 or os.path.lexists(dst):
                raise
            time.sleep(delay)


def rename_new(src: StrPath, parent: Path, name: str) -> Path:
    """Rename src (a folder, or a file) into parent under name, or the next free "name (2)" when that is taken: in one
    step, and never over anything (os.rename, never os.replace). Returns where it went. ValueError when no free name
    can be found; OSError when the rename itself fails (another drive, a file in use)."""
    for _ in range(5):
        final = free_name(parent, name)
        try:
            rename_free(src, final)
            return final
        except FileExistsError:
            continue  # taken meanwhile: the next free name
        except OSError:
            if os.path.lexists(final):
                continue  # Windows says "access denied" for a name that appeared meanwhile
            raise
    raise ValueError(f"couldn't find a free folder name for {name} in {parent}")


def to_delete_dir(album: Path, where: str = "beside") -> Path:
    """Where an original goes: <parent>/_to_delete/<album>/ ("beside"), or <album>/_to_delete/ ("inside", and for an
    album folder at the top of a drive)."""
    album = Path(album)
    if where == "inside" or album.parent == album:
        return album / TO_DELETE
    return album.parent / TO_DELETE / album.name
