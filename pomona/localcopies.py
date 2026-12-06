"""Where an album on the iPod is on this PC, and which of its files each song is (5 Dec 2026: a scan for explicit
words can be asked for from any album or song in the window, and a scan reads the song's MP3 on the PC).

The folder is the one Pomona last sent the whole album from (imports.folders), else an album folder in the music
folders (the incoming and done folders of Filing, and the library roots) whose first song's tags name the same album
and album artist (incoming.summary, cached until the folder changes). Within it, a song is the file with its disc and
track number and its title (health.song_key: without an EXPLICIT or CLEAN marker or a featured artist), else the one
file with its title.

Folders are found by name and tags only: no audio is read here. What was found is kept for FRESH seconds, so the
Songs list can ask for many albums as it scrolls."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, TypedDict

from . import config, imports, incoming, jobs
from .core import catalog
from .devices import health

MAX_DEPTH = 3  # album folders this deep under a music folder (Genre\Series\Album, say)
FRESH = 60.0  # seconds a found folder or file list is kept


class Song(TypedDict, total=False):
    """A song as the window has it (library.build_snapshot): what a file is matched on."""

    id: str
    title: str
    artist: str
    track: int
    disc: int


_lock = threading.Lock()
_folders: dict[str, tuple[float, str | None]] = {}  # album key -> (when, folder or None)
_files: dict[str, tuple[tuple[int, float], list[tuple[str, int, int, str]]]] = {}  # folder -> (stat, songs' tags)


def music_roots() -> list[Path]:
    """The folders albums are looked for in: Filing's incoming and done folders, then the library roots, those that
    are there, each once."""
    s = config.settings()
    given = [str(s.get("file_from") or ""), str(s.get("file_to") or "")]
    out: list[Path] = []
    seen: set[str] = set()
    for p in [*(Path(g) for g in given if g.strip()), *config.library_roots()]:
        key = os.path.normcase(os.path.normpath(str(p)))
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out


def find_folder(manager: jobs.Manager, album: object, album_artist: object) -> Path | None:
    """The album's folder on this PC (see the module's docstring), or None when none is found."""
    key = health.album_key(album, album_artist)
    now = time.monotonic()
    with _lock:
        hit = _folders.get(key)
    if hit and now - hit[0] < FRESH and (hit[1] is None or Path(hit[1]).is_dir()):
        return Path(hit[1]) if hit[1] else None
    found = _search(manager, str(album or ""), str(album_artist or ""))
    with _lock:
        _folders[key] = (now, str(found) if found else None)
    return found


def _search(manager: jobs.Manager, album: str, album_artist: str) -> Path | None:
    sent = imports.folders(manager).get(health.album_key(album, album_artist))
    if sent and Path(sent).is_dir():
        return Path(sent)
    want = (catalog.album_key(album), catalog.album_key(album_artist))
    if not any(want):
        return None
    for root in music_roots():
        for f in incoming.album_folders(root, MAX_DEPTH):
            a = incoming.summary(f)
            if a is not None and (catalog.album_key(a.album), catalog.album_key(a.album_artist)) == want:
                return f
    return None


def match_files(folder: Path, songs: Iterable[Mapping[str, Any]]) -> dict[str, str | None]:
    """For each song (by its id): the name of its file in the folder, or None when none is clearly it."""
    have = _tags_of(folder)
    by_number: dict[tuple[int, int], list[tuple[str, str]]] = {}
    by_title: dict[str, list[str]] = {}
    for name, disc, track, title in have:
        by_number.setdefault((disc or 1, track), []).append((name, title))
        by_title.setdefault(title, []).append(name)
    out: dict[str, str | None] = {}
    for s in songs:
        title = _title_key(s.get("title"))
        named = [n for n, t in by_number.get((int(s.get("disc") or 1), int(s.get("track") or 0)), []) if t == title]
        only = by_title.get(title, [])
        out[str(s.get("id"))] = named[0] if len(named) == 1 else only[0] if len(only) == 1 else None
    return out


def _title_key(title: object) -> str:
    return health.song_key(title, "").split("\x1f")[0]


def _tags_of(folder: Path) -> list[tuple[str, int, int, str]]:
    """(file name, disc, track, title key) of each MP3 in the folder, read again only when the folder changes."""
    key = os.path.normcase(str(folder))
    try:
        st = folder.stat()
        names = sorted(e.name for e in os.scandir(folder) if e.is_file() and e.name.lower().endswith(".mp3"))
    except OSError:
        return []
    sig = (len(names), st.st_mtime)
    with _lock:
        hit = _files.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    got = [(n, *_numbers_title(folder / n)) for n in names]
    with _lock:
        _files[key] = (sig, got)
    return got


def _numbers_title(path: Path) -> tuple[int, int, str]:
    """(disc, track, title key) from a song's ID3 tag; zeros and "" when it has none."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        t = ID3(path)
    except ID3NoHeaderError, OSError, ValueError:
        return 0, 0, ""

    def num(k: str) -> int:
        f = t.get(k)
        s = str(f.text[0]).split("/")[0].strip() if f is not None and f.text else ""
        return int(s) if s.isdigit() else 0

    f = t.get("TIT2")
    return num("TPOS"), num("TRCK"), _title_key(str(f.text[0]) if f is not None and f.text else "")


def forget() -> None:
    """Drop what was found (for tests, and after a folder is filed elsewhere)."""
    with _lock:
        _folders.clear()
        _files.clear()
