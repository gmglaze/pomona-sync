"""Album folders on the PC, and whether an iPod has them: finding the album folders under a folder, reading an album
folder's summary, and the quick match against an iPod's library that an iPod's keep rules (devices/rules.py), the
local-copy search (localcopies.py), the zips' folders (zips.py) and plugins use. Generic: nothing here knows of the
incoming folder (since 15 Dec 2026 that is the Auto-import plugin's, pomona/plugins/auto_import/); the shapes of an
album folder are core/albumfolder.py's.

An album folder is a folder with mp3 files directly in it, or (since 14 Dec 2026) one whose songs sit in its disc
folders or in the one album folder it wraps (core/albumfolder.py: one album, listed, imported and filed as the outer
folder). A folder of several albums (a two-part album, a discography, a weekly pack) is no album. Its summary is read
from the tags of its first song (album, album artist) and its songs' sizes and times (across its discs), and kept while
the folder's own times and the newest file time stay the same. Whether an iPod has it is a quick match of album and
album artist (catalog.album_key) against that iPod's library as last read: enough to list and to choose what to send;
the send itself decides what changes."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import albumfolder, albummatch, catalog

log = logging.getLogger(__name__)

SKIP = albumfolder.SKIP  # folder names that start so are never albums (Pomona's own and hidden ones)
MAX_DEPTH = 4  # how deep keep rules look under a folder


@dataclass(frozen=True)
class Album:
    path: str
    name: str  # the folder's name
    songs: int
    size: int
    changed: float  # the newest song's time
    album: str  # from the first song's tags, "" if it has none
    album_artist: str
    added: float = 0.0  # when the folder was added (added_time)
    within: str = ""  # the name of the folder of several albums it is in, set by the listing that finds it ("": none)

    def view(self) -> dict[str, Any]:
        return asdict(self)


_cache: dict[str, tuple[tuple[float, float, float, int, int], Album]] = {}
_lock = threading.Lock()


def songs_in(folder: Path, exts: tuple[str, ...] = (".mp3",)) -> list[os.DirEntry[str]]:
    """An album folder's songs: its mp3 files (exts: other endings, for a plugin that takes songs in other formats
    too), directly in it, or (since 14 Dec 2026) disc by disc, or in the one album folder it wraps; [] for a folder
    that is no album. The songs directly in a folder alone are core's albumfolder.songs_in."""
    return [e for d, _n in albumfolder.parts(folder, exts) for e in albumfolder.songs_in(d, exts)]


def first_tags(path: str) -> tuple[str, str]:
    """(album, album artist) from a song's ID3 tag (artist when there is no album artist): core/albummatch.py reads
    them, since the folder's signature (which an import needs too) holds them."""
    return albummatch.first_tags(path)


def added_time(st: os.stat_result) -> float:
    """When a folder was added where it is: its creation time where the system keeps one (Windows and macOS; a folder
    copied or extracted there is created then), else its own last change."""
    born = getattr(st, "st_birthtime", None)
    return float(born) if born else float(st.st_mtime)


def summary(folder: Path, within: str = "") -> Album | None:
    """The folder as an album, or None if it is none (no mp3 files in it, its discs or the folder it wraps). within:
    the folder of several albums it is in, for its second line."""
    songs = albumfolder.songs(folder)
    if not songs:
        return None
    try:
        stats = [s.path.stat() for s in songs]
        st = folder.stat()
    except OSError:
        return None
    newest = max(s.st_mtime for s in stats)
    added = added_time(st)
    size = sum(s.st_size for s in stats)
    # the songs' count and size too: a song added to or taken from a disc folder changes neither the outer folder's
    # time nor, always, the newest song's
    key, sig = str(folder), (st.st_mtime, newest, added, len(songs), size)
    with _lock:
        hit = _cache.get(key)
    if hit and hit[0] == sig and hit[1].within == within:
        return hit[1]
    album, artist = first_tags(str(songs[0].path))
    a = Album(str(folder), folder.name, len(songs), size, newest, album, artist, added, within)
    with _lock:
        _cache[key] = (sig, a)
    return a


def album_folders(root: Path, depth: int = 1, exts: tuple[str, ...] = (".mp3",), shapes: bool = True) -> list[Path]:
    """The album folders under root, to depth levels (1: its direct subfolders). A folder that is an album (songs in
    it, or in its disc folders: core/albumfolder.py) isn't looked into further.
    exts: the endings of the files that make a song (songs_in). shapes False: only a folder with songs directly in
    it is an album, as before 14 Dec 2026 (the Convert to MP3 plugin, which looks into an album's subfolders
    itself)."""
    out: list[Path] = []

    def walk(d: Path, left: int) -> None:
        try:
            with os.scandir(d) as it:
                subs = sorted((Path(e.path) for e in it if e.is_dir() and not e.name.startswith(SKIP)), key=str)
        except OSError:
            return
        for s in subs:
            # below root a folder that only wraps another is looked into, not taken for the album: an artist's
            # folder holding one album, in a collection dropped or in the library, is no album (14 Dec 2026)
            if albumfolder.is_album(s, exts, wrapped=False) if shapes else albumfolder.songs_in(s, exts):
                out.append(s)
            elif left > 1:
                walk(s, left - 1)

    walk(root, depth)
    return out


def library_keys(snapshot: Mapping[str, Any] | None) -> set[tuple[str, str]]:
    """(album, album artist) keys of an iPod's library as last read."""
    return {
        (catalog.album_key(a.get("album")), catalog.album_key(a.get("album_artist")))
        for a in (snapshot or {}).get("albums") or []
    }


def on_ipod(a: Album, keys: set[tuple[str, str]]) -> bool:
    return bool(a.album) and (catalog.album_key(a.album), catalog.album_key(a.album_artist)) in keys


def missing(roots: Iterable[Path], snapshot: Mapping[str, Any] | None) -> list[Album]:
    """The album folders under roots (to MAX_DEPTH) whose album the iPod doesn't have, oldest first."""
    keys = library_keys(snapshot)
    found: dict[str, Album] = {}
    for r in roots:
        for f in album_folders(r, MAX_DEPTH):
            a = summary(f)
            if a is not None and not on_ipod(a, keys):
                found.setdefault(a.path, a)
    return sorted(found.values(), key=lambda a: a.changed)
