"""An iPod's health (3 Dec 2026): the songs on it that can't play, and the files in its music folders no song uses.

Found on every library read (jobs/kinds/refresh.py). The snapshot says which songs have no audio file recorded at
all; a listing of the music folders, taken in the same read, says which recorded files aren't there and which files
no song names. What only the listing can tell is kept in health.json in the iPod's folder; the rest is read from the
snapshot as it is now, so a song put right by a send drops off the list as soon as the library is read again.

Kinds of problem, per album:
  lost   songs whose audio file is gone (none recorded, or the recorded one isn't there): they can't play. Sending
         their album again puts them right (a send replaces a song whose file is missing, keeping its plays); with
         "Import without review" on, Pomona does that by itself when it knows the album's folder (Refresh.after).
  cloud  store purchases never downloaded to the iPod (no file, a store id): they play only from the owner's account
         online. One a computer synced can be removed; one the iPod added itself from the owner's account (no sync
         id) can't be by any computer (3 Dec 2026: iTunes couldn't either), so the window says how to remove it on
         the iPod and to hide it in the account's purchases so it stays gone.
Store purchases with an MP3 copy (4 Dec 2026): the owner downloads what he buys and converts it to an MP3 album, so a
store song (downloaded or not) is no longer wanted once a song of the same title by the same artist, with a file and
no store id, is on that iPod (converted). With "Remove store purchases once their MP3 copy is on the iPod" on,
Pomona removes those a computer synced after a library read (jobs/kinds/refresh.py); the others it can't, and the
window says their copy is there.
Spare files (in the music folders, named by no song) take space only; they are counted, not touched.

Where this was first seen: an iPod that fell asleep in the middle of a send kept one song with no file, and three
iPods held an album from a store giveaway that was never downloaded (found by hand, which this replaces)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ..core import fsutil
from ..core.models import Afc
from . import store

log = logging.getLogger(__name__)

MUSIC = "iTunes_Control/Music"
FOLDER = re.compile(r"F\d{2}")
SPARE_KEPT = 200  # spare files named in health.json (all are counted)
RETRY_AFTER = 24 * 3600  # seconds before Pomona tries again by itself to put right an album it tried already


def album_key(album: object, album_artist: object) -> str:
    """One album, as health.json and the API name it: album and album artist, case folded."""
    return f"{str(album or '').casefold()}\x1f{str(album_artist or '').casefold()}"


_MARKER = re.compile(r"\s+(?:EXPLICIT|CLEAN)$")
_FEAT = re.compile(r"\s*[\(\[](?:feat|ft|featuring)\.?\s[^\)\]]*[\)\]]", re.I)
_PUNCT = re.compile(r"[^\w]+")


def song_key(title: object, artist: object) -> str:
    """One song, as an MP3 copy and a store purchase are matched: its title without an EXPLICIT or CLEAN marker or a
    featured artist, and its artist, case folded, punctuation and spacing dropped."""
    t = _FEAT.sub("", _MARKER.sub("", str(title or "").strip()))
    return f"{_PUNCT.sub('', t.casefold())}\x1f{_PUNCT.sub('', str(artist or '').casefold())}"


def _artists(s: Mapping[str, Any]) -> set[str]:
    return {str(a) for a in (s.get("album_artist"), s.get("artist")) if a}


def converted(songs: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The store purchases (a store id, a file or not) with an MP3 copy on the same iPod: a song with a file, no store
    id and the same title by the same artist (album artist or artist, either side)."""
    songs = list(songs)
    copies = {song_key(s.get("title"), a) for s in songs if not s.get("store") and has_file(s) for a in _artists(s)}
    return [s for s in songs if s.get("store") and any(song_key(s.get("title"), a) in copies for a in _artists(s))]


def has_file(song: Mapping[str, Any]) -> bool:
    """A song the database records an audio file for (a path with a file name). A song read without a path at all
    (a library read by an older version) says nothing about its file, so it counts as having one."""
    if "path" not in song:
        return True
    p = str(song.get("path") or "")
    return bool(p.strip("/")) and not p.endswith("/")


async def music_files(afc: Afc) -> set[str]:
    """Every file in the iPod's music folders (F00, F01, ...), as the database names them."""
    out: set[str] = set()
    for d in await afc.listdir(MUSIC):
        if FOLDER.fullmatch(d):
            out.update(f"{MUSIC}/{d}/{f}" for f in await afc.listdir(f"{MUSIC}/{d}") if f not in (".", ".."))
    return out


# ---- health.json ---------------------------------------------------------------------------------------------------
def _file(udid: str) -> Path:
    return store.dirs(udid).root / "health.json"


def load(udid: str) -> dict[str, Any]:
    try:
        raw = json.loads(fsutil.read_text(_file(udid)))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:  # unreadable: as if never checked (the next read writes it again)
        log.warning("health.json for %s not read: %s", udid[:8], e)
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(udid: str, h: Mapping[str, Any]) -> None:
    fsutil.atomic_write_json(_file(udid), h)


def record(udid: str, songs: Iterable[Mapping[str, Any]], files: set[str]) -> dict[str, Any]:
    """After a listing of the music folders: the songs whose recorded file isn't there (id -> that path, so a song
    sent again with a new file isn't counted), and the spare files. What the owner said (albums kept, albums Pomona
    tried to put right) is carried over."""
    named: set[str] = set()
    gone: dict[str, str] = {}
    for s in songs:
        if has_file(s):
            named.add(str(s["path"]))
            if s["path"] not in files:
                gone[str(s["id"])] = str(s["path"])
    spare = sorted(files - named)
    old = load(udid)
    h = {
        "checked": time.time(),
        "gone": gone,
        "spare": len(spare),
        "spare_files": spare[:SPARE_KEPT],
        "kept": list(old.get("kept") or []),
        "tried": dict(old.get("tried") or {}),
    }
    _save(udid, h)
    return h


def keep(udid: str, key: str) -> None:
    """The owner keeps an album's store purchases as they are: no longer listed."""
    h = load(udid)
    kept = list(h.get("kept") or [])
    if key not in kept:
        kept.append(key)
    _save(udid, {**h, "kept": kept})


def tried(udid: str, keys: Iterable[str]) -> None:
    h = load(udid)
    _save(udid, {**h, "tried": {**(h.get("tried") or {}), **dict.fromkeys(keys, time.time())}})


# ---- what the window shows -----------------------------------------------------------------------------------------
def problems(udid: str, songs: Iterable[Mapping[str, Any]], h: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The albums with songs that can't play: kind (lost or cloud), key, album, album artist, artist (the album
    artist, else the first song's), a cover token, whether a sync can act on every song (synced: a computer put
    them there; Send again and Remove need that) and the songs (id, title, track number), lost before cloud, then
    by artist and album."""
    h = load(udid) if h is None else h
    gone, kept = h.get("gone") or {}, set(h.get("kept") or [])
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    songs = list(songs)
    copied = {str(s["id"]) for s in converted(songs)}
    for s in songs:
        if has_file(s):
            was = gone.get(str(s["id"]))
            if was is None or was != s.get("path"):  # its file was there at the last listing, or it has a new one
                continue
        kind = "cloud" if s.get("store") and not has_file(s) else "lost"
        key = album_key(s.get("album"), s.get("album_artist"))
        if kind == "cloud" and key in kept:
            continue
        g = groups.setdefault(
            (kind, key),
            {
                "kind": kind,
                "key": key,
                "album": s.get("album") or "",
                "album_artist": s.get("album_artist") or "",
                "artist": s.get("album_artist") or s.get("artist") or "",
                "art": None,
                "synced": True,
                "converted": True,  # every song has its MP3 copy on the iPod (store purchases only)
                "songs": [],
            },
        )
        g["converted"] = g["converted"] and kind == "cloud" and str(s["id"]) in copied
        g["art"] = g["art"] or s.get("art")
        g["synced"] = g["synced"] and s.get("synced", True) is not False
        g["songs"].append({"id": str(s["id"]), "title": s.get("title") or "", "track": s.get("track") or 0})
    for g in groups.values():
        g["songs"].sort(key=lambda x: x["track"])
    return sorted(groups.values(), key=lambda g: (g["kind"] != "lost", g["artist"].casefold(), g["album"].casefold()))


def summary(udid: str, songs: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The counts the window's status shows: songs that can't play (lost), store purchases not downloaded (cloud),
    spare files, and when the folders were last listed."""
    h = load(udid)
    found = problems(udid, songs, h)
    return {
        "lost": sum(len(g["songs"]) for g in found if g["kind"] == "lost"),
        "cloud": sum(len(g["songs"]) for g in found if g["kind"] == "cloud"),
        "spare": int(h.get("spare") or 0),
        "checked": h.get("checked"),
    }


def due(udid: str, found: Iterable[Mapping[str, Any]], folders: Mapping[str, str]) -> list[tuple[str, str]]:
    """(album key, folder) of the lost albums Pomona can put right by itself: their folder is known and it hasn't
    tried them in the last RETRY_AFTER seconds (a send that didn't help isn't sent again and again)."""
    tried_at = load(udid).get("tried") or {}
    now = time.time()
    return [
        (g["key"], folders[g["key"]])
        for g in found
        if g["kind"] == "lost"
        and g["synced"]
        and g["key"] in folders
        and now - float(tried_at.get(g["key"]) or 0) > RETRY_AFTER
    ]
