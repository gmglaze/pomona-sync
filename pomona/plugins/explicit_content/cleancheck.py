"""The look for clean versions for sale (17 Dec 2026, owner: "the check for clean editions for sale to happen in the
background after any import for an album with explicit tracks - automatically look for clean album and/or clean tracks,
and offer either or both").

When it runs (all off the job's thread and the window's, on the plugin runtime's own thread, one piece at a time, over
the catalogue's own pacing of about one request every three seconds):
  - after an import: a send that ended well (any way it was started) of an album with explicit songs: the songs the
    EXPLICIT marker or ITUNESADVISORY 1 name (the import already marks what Apple's own explicit flag says);
  - Check again, for one album, when the owner asks (Cleanup's tile);
  - a quiet look, from the plugin's watch, at albums that had explicit songs and no offer yet, at most once a week for
    eight weeks after the import (offers.due): clean releases sometimes come later.
Never more than that, and none while the plugin or "Look for clean versions for sale" is off, or the catalogue switch in
Settings is: no request is made and nothing is shown. An album with no explicit songs is never looked up.

Each store switched on is asked for the album (stores/): its offers are kept with the others (offers.py) and sorted
best price first when shown. A store that fails (no network, an odd answer) is the look's failure: kept in the album's
record, tried again at the next due look, never in a loop."""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import config
from ...core import catalog
from . import offers, stores
from .stores import JSONObject, Wanted, WantedSong, matching

if TYPE_CHECKING:
    from ..base import JobEnded
    from ..runtime import Host

log = logging.getLogger(__name__)


def active(settings: Mapping[str, object]) -> bool:
    """Whether Pomona may ask stores at all: the switch is on and Settings' catalogue lookups are."""
    return settings.get("look") is True and bool(config.rule_switches()["catalog"])


def explicit_songs(folder: Path) -> tuple[str, str, str, list[JSONObject]]:
    """(album, album artist, lead artist, explicit songs) of an album folder from its tags: the songs whose title ends
    EXPLICIT or whose ITUNESADVISORY is 1, each {title, seconds, file}; the title without the marker."""
    from mutagen.mp3 import MP3

    album = album_artist = artist = ""
    songs: list[JSONObject] = []
    try:
        files = sorted(folder.rglob("*.mp3"))
    except OSError:
        return "", "", "", []
    for f in files:
        try:
            m = MP3(str(f))
        except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a damaged file; it is left out
            log.debug("tags of %s not read: %s", f.name, e)
            continue
        tags: Mapping[str, Any] = m.tags or {}

        def txt(k: str, tags: Mapping[str, Any] = tags) -> str:
            v = tags.get(k)
            return str(v.text[0]) if v is not None and getattr(v, "text", None) else ""

        album = album or txt("TALB")
        album_artist = album_artist or txt("TPE2")
        artist = artist or txt("TPE1")
        title = txt("TIT2")
        adv = [str(x.text[0]) for x in tags.getall("TXXX:ITUNESADVISORY") if x.text] if hasattr(tags, "getall") else []
        if title.endswith(" EXPLICIT") or "1" in adv:
            songs.append(
                {
                    "title": catalog.MARKER.sub("", title).strip(),
                    "seconds": round(float(getattr(m.info, "length", 0) or 0), 1),
                    "file": str(f.relative_to(folder)),
                }
            )
    return album, album_artist or artist, artist, songs


def folder_of(job: JobEnded) -> Path | None:
    """The album folder a send worked on, where it is now (filing may have moved it)."""
    filed = job.result.get("filed")
    moved = filed.get("moved_to") if isinstance(filed, Mapping) else None
    folder = moved or job.params.get("folder")
    return Path(str(folder)) if folder else None


def wants(job: JobEnded) -> bool:
    """A send that ended well: done, and not stopped for review or a failed read-back."""
    return job.kind == "send" and job.state == "done" and job.verdict not in ("REVIEW", "CHECK")


def after_import(host: Host, job: JobEnded) -> None:
    """The job_ended hook's work: quick checks here, the reading of the folder and the lookups handed to the runtime's
    own thread (Host.submit)."""
    if not wants(job) or not active(host.settings):
        return
    folder = folder_of(job)
    if folder is None:
        return
    host.submit(lambda: _run(host.settings, folder, force=False), f"clean|{job.uid}")


def _run(settings: Mapping[str, object], folder: Path, force: bool) -> None:
    """Note the album from its folder, and look it up if a look is due (force: now, for Check again)."""
    if not active(settings) or not folder.is_dir():
        return
    album, album_artist, artist, songs = explicit_songs(folder)
    if not songs or not album:
        return
    now = time.time()

    def note(recs: dict[str, JSONObject]) -> tuple[str, bool]:
        rid, fresh = offers.note_import(recs, folder, album, album_artist, artist, songs, now)
        if force:
            recs[rid]["next_check"] = now
        return rid, fresh or force

    got = offers.update(note)
    if got is not None and got[1]:
        look(dict(settings), got[0])


def look(settings: dict[str, object], rid: str) -> None:
    """Ask every store switched on about one album and keep what they say."""
    rec = offers.load().get(rid)
    if rec is None or not rec.get("explicit") or not active(settings):
        return
    have = offers.official_titles(rec.get("folder"))  # a song the album has an official clean copy of is not looked for
    wanted = [s for s in rec["explicit"] if matching.base_title(str(s["title"])) not in have]
    if not wanted:
        return
    want = Wanted(
        artist=str(rec.get("artist") or rec.get("album_artist") or ""),
        album=str(rec.get("album") or ""),
        songs=tuple(WantedSong(str(s["title"]), float(s.get("seconds") or 0)) for s in wanted),
        country=str(config.rules().get("catalog", {}).get("country") or "us"),
        cache_dir=config.CACHE,
    )
    found: list[JSONObject] = []
    error = ""
    for store in stores.enabled(settings, "priced"):
        if not isinstance(store, stores.PricedStore):
            continue
        try:
            found += store.find(want)
        except Exception as e:  # noqa: BLE001 - an optional online check: any failure is kept as the look's reason
            error = f"{store.name} couldn't be asked ({type(e).__name__}: {e})"[:300]
            log.debug("clean versions: %s", error)
    cid = next((o["ids"].get("collection_id") for o in found if o.get("kind") == "album"), None)

    def save(recs: dict[str, JSONObject]) -> None:
        if rid in recs:
            offers.finish(recs[rid], found, cid, time.time(), error)

    offers.update(save)


def recheck(host: Host) -> None:
    """The plugin's watch: an album whose quiet look is due is handed to the runtime's own thread, one at a time."""
    if not active(host.settings):
        return
    recs = offers.load()
    for rid in offers.due(recs, time.time()):
        if offers.covered(recs[rid], offers.official_titles(recs[rid].get("folder"))):  # bought since: nothing to find
            offers.update(lambda r, rid=rid: r[rid].update(next_check=None) if rid in r else None)
            continue
        key = f"clean-due|{rid}|{int(recs[rid].get('checks') or 0)}"
        host.submit(functools.partial(_look_due, host.settings, rid), key)
        break


def _look_due(settings: Mapping[str, object], rid: str) -> None:
    look(dict(settings), rid)


TRIED: set[str] = set()  # albums a first look was queued for (or whose folder wasn't found) in this run
LOOKING: set[str] = set()  # albums whose first look is queued or running: the window asks again until it ends


def first_looks(host: Host, songs: Sequence[Mapping[str, Any]]) -> None:
    """Albums imported before this feature have no record, so they never got a $: the window asking about their songs
    (an album opened, the Songs list) queues one first look for each album among them that has none, at most once per
    album per run (TRIED), on the runtime's own thread like the look after an import, not forced: the record it notes
    is what stops a second look. Its folder is found on this PC (Host.local_album); one not found is not searched
    again until the next run. Only while the look is on (17 Dec 2026). While a first look is queued or running its
    album is in LOOKING, and the window's answer says so (looking), so the window asks again once it has ended: the $
    shows up without the album being opened again (owner, 17 Dec 2026: none showed on the album he had just opened)."""
    if not active(host.settings):
        return
    have = offers.load()
    groups: dict[str, tuple[str, str]] = {}
    for s in songs:
        rid = offers.record_id(s.get("album"), s.get("album_artist"))
        if rid not in have and rid not in TRIED and rid not in groups:
            groups[rid] = (str(s.get("album") or ""), str(s.get("album_artist") or ""))
    for rid, (album, album_artist) in groups.items():
        TRIED.add(rid)
        LOOKING.add(rid)
        try:
            queued = host.submit(functools.partial(_first_look, host, rid, album, album_artist), f"clean-first|{rid}")
        except ValueError:
            queued = False
        if not queued:
            LOOKING.discard(rid)


def looking(songs: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a first look is queued or running for the album of any of these songs (the window then asks again)."""
    return any(offers.record_id(s.get("album"), s.get("album_artist")) in LOOKING for s in songs)


def _first_look(host: Host, rid: str, album: str, album_artist: str) -> None:
    try:
        folder = host.local_album(album, album_artist)
        if folder is not None:
            _run(host.settings, folder, force=False)
    finally:
        LOOKING.discard(rid)


def check_again(host: Host, folder: Path) -> bool:
    """Check again, asked by the owner for one album: queued like the others; False when it isn't on."""
    if not active(host.settings):
        return False
    return host.submit(lambda: _run(host.settings, folder, force=True), f"clean-again|{folder}|{int(time.time())}")
