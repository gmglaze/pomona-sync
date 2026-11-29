"""Crash-safe file writes (contract C1 in the review handover).

Every file Pomona rewrites (your MP3s during tag write-back, and its own JSON files) is written to a temporary file
beside the target, flushed to disk, and then swapped into place with os.replace, which is atomic on the same
volume. A crash, a pulled plug or a file locked by another program leaves either the old file or the new one,
never half of each.

On Windows a file another program has open (an antivirus scan, Explorer's preview) refuses the swap for a
moment with PermissionError; the swap is retried a few times before giving up.
"""

import json
import os
import time
from pathlib import Path

RETRIES, RETRY_DELAY = 5, 0.2
StrPath = str | os.PathLike[str]  # a path as a string or a Path


def _tmp_beside(path: Path) -> Path:
    return path.with_name(f".{path.name}.{os.getpid()}.tmp")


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
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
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
