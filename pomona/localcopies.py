"""Where an album on the iPod is on this PC, and which of its files each song is (5 Dec 2026: a scan for explicit
words can be asked for from any album or song in the window, and a scan reads the song's MP3 on the PC).

The folder is the one Pomona last sent the whole album from (imports.folders), else an album folder in the music
folders (the incoming and done folders Auto-import's settings name, whether or not the plugin is on: they hold the
owner's albums either way, and the library roots) whose first song's tags name the same album
and album artist (albumfolders.summary, cached until the folder changes), else one in a kept folder (the Archive
plugin's archive folder: the NAS, say), found in a saved list of its albums (archive_albums.json in the cache) made
on a thread of its own and made again when it is ARCHIVE_FRESH old, so a lookup never walks the network share. A copy
on this PC comes first; one in the archive is read for a scan only, never written (registry.kept). Within the
folder, a song is the file with its disc and track number and its title (health.song_key: without an EXPLICIT or
CLEAN marker or a featured artist), else the one file with its title.

Folders are found by name and tags only: no audio is read here. What was found is kept for FRESH seconds, so the
Songs list can ask for many albums as it scrolls."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, TypedDict

from . import config, imports, jobs
from .core import albumfolders, catalog, fsutil
from .devices import health

log = logging.getLogger(__name__)

MAX_DEPTH = 3  # album folders this deep under a music folder (Genre\Series\Album, say)
FRESH = 60.0  # seconds a found folder or file list is kept
ARCHIVE_DEPTH = 4  # album folders this deep under the archive folder
ARCHIVE_FRESH = 12 * 3600.0  # seconds the saved list of the archive's albums is used before it is made again


def archive_root() -> Path | None:
    """The folder a plugin switched on keeps (the Archive plugin's archive folder), or None: the first one when
    several name one. Asked through the plugin registry, imported here, as the plugins import the jobs."""
    from .plugins import registry

    folders = registry.kept_folders()
    return folders[0] if folders else None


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
    """The folders albums are looked for in: the incoming and done folders (Auto-import's settings, still looked in
    while the plugin is off: they are the owner's album folders whatever its switch), then the library roots, those
    that are there, each once."""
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
        for f in albumfolders.album_folders(root, MAX_DEPTH):
            a = albumfolders.summary(f)
            if a is not None and (catalog.album_key(a.album), catalog.album_key(a.album_artist)) == want:
                return f
    return ARCHIVE.find(want)


class ArchiveIndex:
    """The albums in the archive folder, by (album key, album artist key), saved in the cache and made again on a
    thread of its own when the archive folder changes or the list is ARCHIVE_FRESH old. A lookup uses what is there
    now: nothing while the first list is being made (state() says so)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._root: str | None = None
        self._made = 0.0
        self._albums: dict[tuple[str, str], str] = {}
        self._thread: threading.Thread | None = None

    @staticmethod
    def _file() -> Path:
        return config.CACHE / "archive_albums.json"

    def find(self, want: tuple[str, str]) -> Path | None:
        root = archive_root()
        if root is None:
            return None
        self._fresh(str(root))
        with self._lock:
            hit = self._albums.get(want)
        return Path(hit) if hit and Path(hit).is_dir() else None

    def state(self) -> dict[str, object]:
        """For the window: the archive folder, when its list was made, how many albums, and whether a list is being
        made now."""
        root = archive_root()
        if root is not None:
            self._fresh(str(root))
        with self._lock:
            making = self._thread is not None and self._thread.is_alive()
            made = self._made or None
            return {"folder": str(root) if root else None, "made": made, "albums": len(self._albums), "making": making}

    def _fresh(self, root: str) -> None:
        """The saved list for this root loaded, and made again when it is missing or old."""
        with self._lock:
            if self._root != root:
                self._root, self._made = root, 0.0
                self._albums = self._load(root)  # sets _made to the saved list's
            running = self._thread is not None and self._thread.is_alive()
            if time.time() - self._made >= ARCHIVE_FRESH and not running:
                self._thread = threading.Thread(target=self._make, args=(root,), name="archive-albums", daemon=True)
                self._thread.start()

    def _load(self, root: str) -> dict[tuple[str, str], str]:
        try:
            raw = fsutil.read_json(self._file())
        except OSError, ValueError:
            return {}
        if not (isinstance(raw, dict) and raw.get("root") == root and isinstance(raw.get("albums"), list)):
            return {}
        self._made = float(raw.get("made") or 0)
        rows = [a for a in raw["albums"] if isinstance(a, list) and len(a) == 3]
        return {(str(a[1]), str(a[2])): str(a[0]) for a in rows}

    def _make(self, root: str) -> None:
        base, start = Path(root), time.monotonic()
        if not base.is_dir():
            log.info("the archive folder %s isn't there now (offline?): its albums are listed once it is", root)
            return
        found: dict[tuple[str, str], str] = {}
        for f in albumfolders.album_folders(base, ARCHIVE_DEPTH):
            a = albumfolders.summary(f)
            if a is not None and a.album:
                found.setdefault((catalog.album_key(a.album), catalog.album_key(a.album_artist)), str(f))
        made = time.time()
        with self._lock:
            if self._root != root:
                return  # the setting changed meanwhile
            self._albums, self._made = found, made
        try:
            fsutil.atomic_write_json(
                self._file(), {"root": root, "made": made, "albums": [[f, a, b] for (a, b), f in found.items()]}
            )
        except OSError as e:
            log.warning("the archive's album list couldn't be saved: %s", e)
        log.info("archive %s: %d albums listed in %.0f s", root, len(found), time.monotonic() - start)

    def wait(self, timeout: float = 30.0) -> None:
        """Until a list being made is done (for tests)."""
        t = self._thread
        if t is not None:
            t.join(timeout)


ARCHIVE = ArchiveIndex()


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
    """Drop what was found, the archive's list too (for tests: as at a new start)."""
    global ARCHIVE  # noqa: PLW0603 - a fresh index, as at a new start
    with _lock:
        _folders.clear()
        _files.clear()
    ARCHIVE.wait()
    ARCHIVE = ArchiveIndex()
