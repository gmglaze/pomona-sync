"""Ready to import offers only real albums (the owner, 14 Dec 2026: "to be offered it needs to be a real matched
album"): each album folder waiting in the incoming folder is looked up in Apple's catalogue the way an import looks its
album up (catalog.lookup_album: the album by its artist and name, then its songs matched by title, length and number),
in the background, one album at a time, the newest first. An album Apple doesn't know (a remix pack, a bootleg, a
compilation of one's own) isn't offered; it is imported by dropping it on Pomona.

With the catalogue switched off (rules.json catalog.enabled) nothing can be checked, and every album is offered, as
before. While Apple can't be asked (no network), the albums it hasn't answered for wait and are asked about again
after RETRY seconds; an import running meanwhile goes first (the check waits while busy() says so), since both share
Apple's request spacing.

Whether an album is explicit (the "E" on its row, so the owner knows whether Explicit cleanup is worth opening): a
CLEAN or EXPLICIT marker in the folder's name, the album's name or a song's title decides it, as the owner marks his
files (EXPLICIT at the end of a title; "(Clean)" on an album); else Apple's match: the songs explicit in the
original, or an explicit edition (owner, 14 Dec 2026; Apple's clean edition says nothing about the copy). The import
still checks each song as before (the Explicit content plugin); this only says what to expect.

The answers are kept in <data>/ready_check.json by folder, with the folder's signature (its newest song's time, its
song count and its album tags): a folder that changes (retagged, a song added) is looked up again, and so is one
looked up by an older Pomona (VERSION), from the catalogue's own cache."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypedDict

from . import config
from .core import fsutil

log = logging.getLogger(__name__)

FOUND, NOT_FOUND, NO_TAGS, CHECKING, UNAVAILABLE = "found", "not_found", "no_tags", "checking", "unavailable"
RETRY = 600.0  # seconds before an album Apple couldn't be asked about is asked about again
# what an answer holds: 2 added whether the album is explicit, 3 read Apple's clean editions right, 4 (14 Dec 2026)
# read untagged, many-artist and classical albums and folders that name another act (which the answer now says)
VERSION = 4
EXPLICIT, CLEAN = "explicit", "clean"
# a marker: "(Clean)", "[Explicit Version]" in any case, or the owner's CLEAN / EXPLICIT in capitals ("Clean Bandit"
# isn't one)
_BRACKETED = re.compile(r"[\(\[]\s*(clean|explicit)(?:\s+(?:version|edition))?\s*[\)\]]", re.I)
_CAPITALS = re.compile(r"\b(CLEAN|EXPLICIT)\b")
BUSY_WAIT = 5.0  # seconds between looks at whether an import still runs


class Answer(TypedDict, total=False):
    """What Apple said about one album folder: state (FOUND, NOT_FOUND, NO_TAGS or UNAVAILABLE), the album's name on
    Apple when found, why when not."""

    state: str
    name: str
    why: str
    explicit: str  # EXPLICIT, CLEAN or "" (not explicit, or not known)
    explicit_songs: int  # how many songs Apple marks explicit
    explicit_by: str  # what said so: "name", "titles" or "apple"
    found_by: str  # how Apple's album was found (catalog.lookup_album's found_by)
    folder_artist: str  # the artist the folder's name starts with, when it is neither the album artist nor most songs'
    songs_artist: str  # ... and the artist the songs have (set with folder_artist)


def catalog_on() -> bool:
    """Whether Apple's catalogue may be asked (rules.json catalog.enabled, on unless switched off)."""
    cr = config.rules().get("catalog")
    return not isinstance(cr, Mapping) or cr.get("enabled", True) is not False


def look_up(folder: Path) -> Answer:
    """Apple's answer for one album folder, as an import would get it (albumask.build: the songs numbered straight
    through where the numbers start again, an untagged album read from its folder's name, the performers a classical
    folder names). An album that has no album and no artist in its tags nor in its folder's name can't be looked up,
    and isn't a real album yet (NO_TAGS). A folder named for one artist that holds another's songs says so."""
    from . import incoming
    from .core import albumask, albumcheck, catalog

    try:
        local = albumcheck.local_tracks(folder)
    except OSError as e:
        return {"state": UNAVAILABLE, "why": f"its songs couldn't be read ({e})"}
    songs = incoming.songs_in(folder)
    album, artist = incoming.first_tags(songs[0].path) if songs else ("", "")
    ask = albumask.build(folder.name, album, artist, local)
    if ask is None:
        return {"state": NO_TAGS, "why": "no album name or artist in its tags or its folder's name"}
    cr = config.rules().get("catalog")
    country = str(cr.get("country") or "us") if isinstance(cr, Mapping) else "us"
    more = {"hints": ask["hints"]} if ask["hints"] else {}  # said only when there are some
    cat = catalog.lookup_album(ask["artist"], ask["album"], ask["queries"], config.CACHE, country, **more)
    if cat["ok"] and "collection" in cat:
        said = [bool(t.get("explicit_original")) for t in (cat.get("tracks") or {}).values()]
        explicit_edition = "editions" in cat and cat["editions"]["explicit"]
        found: Answer = {
            "state": FOUND,
            "name": str(cat["collection"].get("name") or ""),
            **explicitness(folder.name, ask["album"], [t["title"] for t in local], said, explicit_edition),
        }
        if cat.get("found_by") and cat["found_by"] != "album search":
            found["found_by"] = cat["found_by"]
        if disagree := albumask.folder_disagrees(folder.name, artist, local):
            found["folder_artist"], found["songs_artist"] = disagree
        return found
    if catalog.unavailable(cat):
        return {"state": UNAVAILABLE, "why": cat["reason"] or ""}
    return {"state": NOT_FOUND, "why": cat["reason"] or ""}


def marker(text: str) -> str:
    """EXPLICIT or CLEAN when text carries the marker ("(Clean)", "[Explicit Version]", the owner's EXPLICIT at the end
    of a title), else ""."""
    m = _BRACKETED.search(text) or _CAPITALS.search(text)
    return m.group(1).lower() if m else ""


def explicitness(folder: str, album: str, titles: list[str], apple: list[bool], explicit_edition: bool) -> Answer:
    """Whether an album is explicit: a marker in its folder's or album's name first, then in its songs' titles (one
    EXPLICIT song makes it explicit; CLEAN songs and none EXPLICIT, clean), then Apple: the songs explicit in the
    original (apple: each matched song's explicit_original, true for a song Apple marks explicit and for one cleaned
    in a clean edition), or an explicit edition of the album. Apple's clean edition never says a copy is clean: both
    editions have the same titles and lengths, so the match can land on either (Afrojack's Forget the World and Don
    Toliver's NITROUS showed Clean, 14 Dec 2026); only the owner's CLEAN markers do."""
    for text in (album, folder):
        if got := marker(text):
            return {"explicit": got, "explicit_songs": 0, "explicit_by": "name"}
    marks = {marker(t) for t in titles}
    if EXPLICIT in marks or CLEAN in marks:
        return {"explicit": EXPLICIT if EXPLICIT in marks else CLEAN, "explicit_songs": 0, "explicit_by": "titles"}
    n = sum(apple)
    return {"explicit": EXPLICIT if n or explicit_edition else "", "explicit_songs": n, "explicit_by": "apple"}


def _key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _sig(a: Mapping[str, Any]) -> list[object]:
    return [a.get("changed"), a.get("songs"), a.get("album"), a.get("album_artist")]


class ReadyCheck:
    """The incoming folder's albums checked against Apple's catalogue (see the module's docstring). mark() is asked
    with each listing and answers at once from what is known; what isn't known is looked up on a thread of its own.
    lookup and busy are there for tests and the app: the lookup of one folder, and whether an import runs now."""

    def __init__(
        self,
        path: Path | None = None,
        lookup: Callable[[Path], Answer] = look_up,
        busy: Callable[[], bool] = lambda: False,
    ) -> None:
        self.path = path or config.DATA / "ready_check.json"
        self._lookup, self._busy = lookup, busy
        self._lock = threading.Lock()
        self._known: dict[str, dict[str, Any]] = self._load()
        self._queue: dict[str, tuple[Path, list[object]]] = {}  # in the order asked: the newest album first
        self._thread: threading.Thread | None = None

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            got = fsutil.read_json(self.path)
        except OSError, ValueError:
            return {}
        return {str(k): v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}

    def _save(self) -> None:
        try:
            fsutil.atomic_write_json(self.path, self._known)
        except OSError as e:  # kept in memory; asked again after a restart at worst
            log.debug("ready check not saved: %s", e)

    def mark(self, albums: list[dict[str, Any]]) -> dict[str, Any]:
        """Sets each album's apple (FOUND, NOT_FOUND, NO_TAGS or CHECKING; None when the catalogue is off, so every
        album is offered) and apple_name, for those the main iPod doesn't have and nothing keeps off or is sending;
        queues what isn't known. Returns {checking, not_offered, offline}: what Ready to import says about the rest."""
        out: dict[str, Any] = {"checking": 0, "not_offered": 0, "offline": False}
        if not catalog_on():
            for a in albums:
                a["apple"], a["apple_name"] = None, None
            return out
        now, start = time.time(), False
        with self._lock:
            for a in albums:
                a["apple"], a["apple_name"], a["explicit"], a["explicit_songs"] = None, None, "", 0
                a["folder_artist"], a["songs_artist"] = "", ""
                if a.get("on_ipod") or a.get("kept_off") or a.get("sending"):
                    continue
                key, sig = _key(a["path"]), _sig(a)
                k = self._known.get(key)
                fresh = k is not None and k.get("sig") == sig and k.get("v") == VERSION
                if fresh and k is not None and k.get("state") != UNAVAILABLE:
                    a["apple"], a["apple_name"] = k.get("state"), k.get("name")
                    a["explicit"], a["explicit_songs"] = k.get("explicit") or "", int(k.get("explicit_songs") or 0)
                    a["folder_artist"], a["songs_artist"] = k.get("folder_artist") or "", k.get("songs_artist") or ""
                    out["not_offered"] += k.get("state") != FOUND
                    continue
                if fresh and k is not None:
                    out["offline"] = True
                a["apple"] = CHECKING
                out["checking"] += 1
                if key not in self._queue and not (fresh and k is not None and now < float(k.get("at") or 0) + RETRY):
                    self._queue[key] = (Path(str(a["path"])), sig)
                    start = True
            if start and self._thread is None:
                self._thread = threading.Thread(target=self._run, name="ready-check", daemon=True)
                self._thread.start()
        return out

    def forget_gone(self, albums: list[dict[str, Any]]) -> None:
        """Forgets the answers for folders no longer in the incoming folder (sent and filed, or moved away)."""
        here = {_key(a["path"]) for a in albums}
        with self._lock:
            gone = [k for k in self._known if k not in here]
            for k in gone:
                del self._known[k]
            if gone:
                self._save()

    def _run(self) -> None:
        while True:
            while self._busy():
                time.sleep(BUSY_WAIT)
            with self._lock:
                if not self._queue:
                    self._thread = None
                    return
                key = next(iter(self._queue))
                folder, sig = self._queue.pop(key)
            try:
                ans = self._lookup(folder)
            except Exception as e:  # noqa: BLE001 - one folder's failure is its answer, never the check's end
                ans = {"state": UNAVAILABLE, "why": f"{type(e).__name__}: {e}"}
            log.info(
                "ready check: %s: %s%s", folder.name, ans.get("state"), f" ({ans['why']})" if ans.get("why") else ""
            )
            with self._lock:
                self._known[key] = {**ans, "sig": sig, "at": time.time(), "v": VERSION}
                self._save()

    def settle(self, timeout: float = 10.0) -> bool:
        """For tests: wait until nothing is queued (True) or timeout passes (False)."""
        end = time.time() + timeout
        while time.time() < end:
            with self._lock:
                if not self._queue and self._thread is None:
                    return True
            time.sleep(0.02)
        return False
