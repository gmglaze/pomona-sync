"""What is known about songs being explicit, for the window's song lists (5 Dec 2026: "for all existing and new found
albums, I should be able to see all tracks with their current status").

For each song: what its published lyrics say (the lyrics screen's own cache: strong words, clean, not found,
instrumental, or other_language for lyrics in a language Pomona has no words for; "unknown" until it is looked up),
the language when it isn't English, and, when its MP3 is found on this PC (Host.local_album and
local_songs), where its scan stands (service.song). Its marker (E or C) the window has already, from the iPod.

Nothing here reaches the internet while the window waits: an album opened in the window has its songs' lyrics looked
up afterwards, one song at a time, on this module's own thread (lrclib's gap between requests is kept by
lyricscheck), and the window asks again. The lyrics themselves are never kept or shown; only the counts and the
word labels ("f-word").

Only Pomona's own plugin API is used for the folders (Host); the lyrics screen and the scan's records are this
plugin's own."""

from __future__ import annotations

import collections
import logging
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import config
from ...core.albumcheck import first_artist
from ...core.models import JSONObject, LyricsResult
from .. import registry
from . import languages, lyricscheck

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)

MAX_SONGS = 600  # songs one request may ask about (the Songs list asks for what it shows)
LOOKUPS_WAITING = 400  # songs waiting for a lookup at most; more are left for the next time they are shown


def lyrics_artist(artist: object, album_artist: object) -> str:
    """The artist a song's lyrics are looked up under, as the import's lyrics screen does: the album artist when the
    song's artist names it (an album's own songs), else the song's first artist (a download batch, a compilation)."""
    a, aa = str(artist or "").strip(), str(album_artist or "").strip()
    return aa if aa and aa.casefold() in a.casefold() else (first_artist(a) or aa)


def lyrics_state(r: LyricsResult | None) -> str:
    """What the lyrics say, in one word: strong (strong words), clean (found, none), instrumental, not_found,
    other_language (in a language Pomona has no words for, so they say nothing), or unknown (not looked up yet, or
    the lookup failed: a failure isn't kept, so it is tried again)."""
    if r is None or r.get("error"):
        return "unknown"
    if r.get("instrumental"):
        return "instrumental"
    if not r.get("found"):
        return "not_found"
    if r.get("strong"):
        return "strong"
    return "other_language" if lyricscheck.unknown_words(r) else "clean"


def language(*codes: object) -> dict[str, str]:
    """{"language": its name} for the first of these codes that is known, when it isn't English; else {}."""
    code = next((str(c) for c in codes if c), "")
    return {"language": languages.name_of(code)} if code and code != languages.BASE else {}


def _lyrics_of(s: Mapping[str, Any]) -> tuple[str, str, float]:
    artist = lyrics_artist(s.get("artist"), s.get("album_artist"))
    return artist, str(s.get("title") or ""), float(s.get("ms") or 0) / 1000


def file_song(path: Path) -> dict[str, Any] | None:
    """An MP3 as a song of the window's lists (title, artist, album, album artist, ms), from its tags; None when it
    can't be read."""
    from mutagen.mp3 import MP3

    try:
        m = MP3(str(path))
    except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a missing or damaged file
        log.debug("tags of %s not read: %s: %s", path.name, type(e).__name__, e)
        return None
    tags: Mapping[str, Any] = m.tags or {}

    def txt(k: str) -> str:
        v = tags.get(k)
        return str(v.text[0]) if v is not None and getattr(v, "text", None) else ""

    ms = float(getattr(m.info, "length", 0) or 0) * 1000
    return {"title": txt("TIT2"), "artist": txt("TPE1"), "album_artist": txt("TPE2"), "album": txt("TALB"), "ms": ms}


def file_lyrics(path: Path) -> JSONObject:
    """What an MP3's published lyrics say (the lyrics screen's cache): lyrics (lyrics_state, or off) and labels."""
    if not config.rule_switches()["lyrics"]:
        return {"lyrics": "off", "labels": []}
    s = file_song(path)
    r = lyricscheck.cached(*_lyrics_of(s), config.CACHE) if s else None
    said = {"lyrics": lyrics_state(r), "labels": list(r.get("labels") or []) if r else []}
    return {**said, **language(r.get("lang") if r else None)}


def look_up_files(paths: Iterable[Path]) -> None:
    """Look up these MP3s' lyrics in the background (LOOKUPS), when the lyrics screen is on."""
    if config.rule_switches()["lyrics"]:
        LOOKUPS.add(s for s in (file_song(p) for p in paths) if s)


def songs_evidence(host: Host, songs: list[Mapping[str, Any]], lookup: bool) -> JSONObject:
    """POST /api/plugin/explicit/evidence: for each song (as the window has it: id, title, artist, album, album
    artist, ms, track, disc), what its lyrics say and where its scan stands; lookup: look up the songs whose lyrics
    aren't known yet, in the background (an album opened, not the Songs list scrolled)."""
    from .explicit import service

    songs = songs[:MAX_SONGS]
    on = config.rule_switches()["lyrics"]
    st = service.store()
    made = service.made_lookup(st)
    scanning = service.scanning_in(_active_scans(host))
    out: dict[str, JSONObject] = {}
    unknown: list[Mapping[str, Any]] = []
    for (album, album_artist), group in albums_of(songs).items():
        folder = host.local_album(album, album_artist)
        files = host.local_songs(folder, group) if folder else {}
        for s in group:
            r = lyricscheck.cached(*_lyrics_of(s), config.CACHE) if on else None
            state = lyrics_state(r) if on else "off"
            if state == "unknown":
                unknown.append(s)
            name = files.get(str(s.get("id")))
            scan = _scan(service, folder / name, st, scanning, made) if folder and name else None
            out[str(s.get("id"))] = {
                "lyrics": "checking" if state == "unknown" and lookup else state,
                "labels": list(r.get("labels") or []) if r else [],
                "strong": int(r.get("strong") or 0) if r else 0,
                "folder": str(folder) if folder else None,
                "archive": folder is not None and registry.kept(folder),  # scanned there, cleaned only here
                "file": name,
                **language(r.get("lang") if r else None),
                **(scan or {"scan": "no_copy" if not name else None}),
            }
    if lookup and unknown:
        LOOKUPS.add(unknown)
    return {"songs": out, "checking": LOOKUPS.busy(), "ready": scan_ready(), "archive": host.archive_state()}


def _scan(service: Any, path: Path, st: Any, scanning: Any, made: Any) -> JSONObject:
    """Where the song's scan stands (service.song's status, its sha for Listen, and words waiting)."""
    try:
        got = service.song(path, st, scanning, made)
    except OSError as e:  # being written, or gone since it was matched
        log.debug("explicit status of %s: %s", path.name, e)
        return {"scan": "unreadable"}
    out = {"scan": got.get("status"), "sha": got.get("sha"), "pending": got.get("pending") or 0}
    return {**out, "language": got["language"]} if "language" in got else out


def albums_of(songs: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], list[Mapping[str, Any]]]:
    """Songs by their album and album artist, in the order they came."""
    out: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for s in songs:
        out.setdefault((str(s.get("album") or ""), str(s.get("album_artist") or "")), []).append(s)
    return out


def _active_scans(host: Host) -> list[tuple[Mapping[str, object], float | None]]:
    from ... import jobs

    return [
        (j.params, j.started)
        for j in host.runtime.manager.list_jobs()
        if j.kind == "explicit.scan" and j.state in jobs.ACTIVE
    ]


def scan_ready() -> bool:
    """Whether the audio scan is on and set up, so a scan asked for can start."""
    from .explicit import service

    return config.settings().get("explicit_scan") is True and service.worker_setup()[0] is not None


class Lookups:
    """Songs waiting for their lyrics to be looked up, done one at a time on a thread of their own, started when
    there is something to do and ending when there is nothing left. A song is waiting at most once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._todo: collections.OrderedDict[tuple[str, str, int], tuple[str, str, str, float]]
        self._todo = collections.OrderedDict()
        self._thread: threading.Thread | None = None

    def add(self, songs: Iterable[Mapping[str, Any]]) -> None:
        with self._lock:
            for s in songs:
                artist, title, secs = _lyrics_of(s)
                key = (artist.casefold(), title.casefold(), round(secs))
                if key not in self._todo and len(self._todo) < LOOKUPS_WAITING and title:
                    self._todo[key] = (artist, title, str(s.get("album") or ""), secs)
            if self._todo and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, name="explicit-lyrics", daemon=True)
                self._thread.start()

    def busy(self) -> bool:
        with self._lock:
            return bool(self._todo)

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._todo:
                    return
                key, (artist, title, album, secs) = next(iter(self._todo.items()))
            try:
                lyricscheck.check(artist, title, album or None, secs, config.CACHE)
            except Exception as e:  # noqa: BLE001 - an optional online check: one song's failure leaves the others to go on
                log.debug("lyrics lookup for a song failed: %s", e)
            with self._lock:
                self._todo.pop(key, None)

    def wait(self, timeout: float = 10.0) -> None:
        """Until the thread is done (for tests)."""
        t = self._thread
        if t is not None:
            t.join(timeout)


LOOKUPS = Lookups()
