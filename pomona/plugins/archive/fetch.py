"""Copying an album out of the archive into the plugin's own temporary folder on this PC (17 Dec 2026), so an import
from the archive reads its files once, in big sequential reads over the network, and every later step (the checks, the
cleanup, the send, the tag write-back) works on a local folder instead of the share.

  what    the album's songs and its small files (covers, a booklet: SMALL bytes at most each); a selection of songs
          takes just those songs and the same small files. A big file that is no song (a video) stays in the archive.
  how     each file is read with 1 MB reads, written beside its place under a temporary name, read back and checked
          (size and SHA-256 against what was read), and only then renamed into place (mirror.copy_in); the archive's
          file is checked to be unchanged while it was read. The copy keeps the file's time, so a file the import
          leaves alone is the same file as the archive's by name, size and time, and the record needs no re-reading.
  where   <state folder>/staging/<job uid>/<album folder name>/ (staging_dir): never the new or done folders.
  said    one line in the job's log with what was copied and how fast ("copied 14 songs, 112 MB, in 9.8 s, 11.4 MB/s").

The archive's files are only ever read here; nothing in the archive is written or removed."""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Sequence
from pathlib import Path

from . import mirror
from .pairs import FileRec

SMALL = 8 * 1024 * 1024  # bytes: the largest file that is no song but is copied with the album (covers, a booklet)
SPARE = 256 * 1024 * 1024  # bytes of free space left after a copy
SONG = ".mp3"


class NotEnoughRoom(ValueError):
    """The temporary folder's drive can't hold the copy."""


def staging_dir(state: Path, uid: str) -> Path:
    """The folder one import's copy lives in: <state folder>/staging/<job uid>."""
    return Path(state) / "staging" / uid


def wanted(album: Path, songs: Sequence[str] = ()) -> dict[str, tuple[int, int]]:
    """The files of an archive album folder to copy, by their path from it with "/": each of its songs (just those
    named in songs, when any are) and every other file of at most SMALL bytes. ValueError for a named song that isn't
    there, or when no song is left."""
    have = mirror.listing(album)
    names = {rel.casefold(): rel for rel in have}
    chosen: set[str] = set()
    for s in songs:
        rel = names.get(str(s).replace("\\", "/").casefold())
        if rel is None or not rel.casefold().endswith(SONG):
            raise ValueError(f"{s} is not in {album.name} in the archive")
        chosen.add(rel)
    out: dict[str, tuple[int, int]] = {}
    for rel, v in have.items():
        if rel.casefold().endswith(SONG):
            if not songs or rel in chosen:
                out[rel] = v
        elif v[0] <= SMALL:
            out[rel] = v
    if not any(rel.casefold().endswith(SONG) for rel in out):
        raise ValueError(f"{album.name} has no MP3s in the archive (or isn't reachable now): nothing was copied")
    return out


def _mb(n: int) -> str:
    return f"{n / 1e6:.0f} MB" if n >= 1e6 else f"{max(n, 1) // 1000 or 1} KB"


def copy_album(
    album: Path, dest: Path, files: dict[str, tuple[int, int]], check: mirror.Check, say: mirror.Say
) -> dict[str, FileRec]:
    """The album's files (wanted) copied to dest (a new folder, made here), each checked; each file's record as it is in
    dest (size, SHA-256, time). On any failure, or Cancel, dest is removed again (it is this plugin's own, new
    folder), so no half copy is left."""
    total = sum(s for s, _t in files.values())
    free = shutil.disk_usage(dest.parent if dest.parent.is_dir() else _existing(dest.parent)).free
    if free < total + SPARE:
        raise NotEnoughRoom(
            f"not enough free space for the temporary copy of {album.name}: {_mb(total)} needed, {_mb(free)} free"
        )
    if dest.exists():
        raise ValueError(f"{dest} is there already: nothing was copied")
    recs: dict[str, FileRec] = {}
    began = time.perf_counter()
    try:
        dest.mkdir(parents=True)
        for i, rel in enumerate(sorted(files), 1):
            check()
            say(f"{album.name}: copying {i} of {len(files)}, {rel}")
            got = mirror.copy_in(album / rel, dest / rel)
            os.utime(dest / rel, ns=(os.stat(dest / rel).st_atime_ns, files[rel][1]))  # the archive's time kept
            recs[rel] = FileRec(got.size, got.sha256, os.stat(dest / rel).st_mtime_ns)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    took = max(time.perf_counter() - began, 1e-6)
    n = sum(1 for rel in recs if rel.casefold().endswith(SONG))
    say(
        f"copied {n} song{'' if n == 1 else 's'}, {_mb(total)}, in {took:.1f} s, "
        f"{total / 1e6 / took:.1f} MB/s: each file checked against the archive's"
    )
    return recs


def _existing(folder: Path) -> Path:
    """The nearest folder at or above folder that is there (where its drive's free space is asked)."""
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    return folder
