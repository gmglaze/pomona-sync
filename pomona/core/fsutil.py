"""Crash-safe file writes (contract C1 in the review handover).

Every file Pomona rewrites (your MP3s during tag write-back, and its own JSON files) is written to a temporary file
beside the target, flushed to disk, and then swapped into place with os.replace, which is atomic on the same
volume. A crash, a pulled plug or a file locked by another program leaves either the old file or the new one,
never half of each.

On Windows a file another program has open (an antivirus scan, Explorer's preview) refuses the swap for a
moment with PermissionError; the swap is retried a few times before giving up. Reading such a file can be refused
the same way, so read_bytes and read_text retry too.
"""

import json
import os
import threading
import time
from pathlib import Path

RETRIES, RETRY_DELAY = 5, 0.2
StrPath = str | os.PathLike[str]  # a path as a string or a Path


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
