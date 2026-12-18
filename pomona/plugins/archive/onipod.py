"""Which of the indexed archive's albums and songs are on the iPod shown (17 Dec 2026, "relative to the iPod shown, like
the rest of the window"), worked out from the index and that iPod's library as Pomona last read it, never from the
archive itself, and kept until either changes:

  an album is on the iPod when
    - this plugin's own pair links it (the album folder on this PC whose copy it is) to an album the iPod has, or
    - its album and album artist match an album of the iPod, folded as imports fold them (catalog.album_key), or
    - most of its songs (ALBUM_SHARE, 80%) are on the iPod;
  a song is on the iPod when a song of the same key (devices/health.song_key: its title without an EXPLICIT or CLEAN
    marker or a featured artist, and its artist) with a length within LENGTH_SLACK ms is there, in any album.

A length the index doesn't know (0) matches on the key alone."""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ... import library
from ...core import albumfolders, catalog, fsutil
from ...devices import health, store
from .index import Index
from .pairs import Pairs, key

ALBUM_SHARE = 0.8  # of an album's songs that are on the iPod for the album to be
LENGTH_SLACK = 3000  # ms: two lengths this close are the same song

_lock = threading.Lock()
_cache: dict[tuple[str, str], tuple[tuple[object, ...], OnIpod]] = {}


@dataclass(frozen=True)
class OnIpod:
    """The indexed albums (ids) and songs (ids) that the iPod has."""

    albums: frozenset[int]
    songs: frozenset[int]
    ipod: str  # the iPod's UDID ("" when none is known)
    read: bool  # whether that iPod's library has been read (else nothing is on it: every item is archive-only)


def snapshot(udid: str) -> tuple[dict[str, Any] | None, tuple[int, int]]:
    """The iPod's library as last read, and a token that changes when it is read again; (None, (0, 0)) before."""
    if not udid:
        return None, (0, 0)
    d = store.Dirs(store.check(udid), fsutil.within(store.root(), udid))
    try:
        st = (d.snapshot / "library.json").stat()
    except OSError:
        return None, (0, 0)
    return library.load_snapshot(d), (st.st_mtime_ns, st.st_size)  # type: ignore[return-value]


def _songs_by_key(snap: dict[str, Any]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for s in snap.get("songs") or []:
        out.setdefault(health.song_key(s.get("title"), s.get("artist")), []).append(int(s.get("ms") or 0))
    return out


def _has(by_key: dict[str, list[int]], k: str, ms: int) -> bool:
    got = by_key.get(k) or []
    return bool(got) and (ms <= 0 or any(m <= 0 or abs(m - ms) <= LENGTH_SLACK for m in got))


def _paired(state: Path, ipod_keys: set[tuple[str, str]], by_path: dict[str, int]) -> set[int]:
    """The indexed albums a pair links to an album the iPod has: the pair's album folder on this PC names an album the
    iPod has, and the pair's copy is the indexed album."""
    out: set[int] = set()
    for pair in Pairs(state).all():
        aid = by_path.get(key(pair.archive)) if pair.archive else None
        if aid is None or not Path(pair.pc).is_dir():
            continue
        a = albumfolders.summary(Path(pair.pc))
        if a is not None and albumfolders.on_ipod(a, ipod_keys):
            out.add(aid)
    return out


def compute(idx: Index, state: Path, snap: dict[str, Any] | None, udid: str) -> OnIpod:
    """What is on the iPod now (see the module's docstring)."""
    if snap is None:
        return OnIpod(frozenset(), frozenset(), udid, False)
    ipod_keys = albumfolders.library_keys(snap)
    by_key = _songs_by_key(snap)
    with idx.connect() as con:
        paths = {key(r["path"]): int(r["id"]) for r in con.execute("select id, path from albums where state=1")}
        linked = _paired(state, ipod_keys, paths)
        albums, songs = _match(con, ipod_keys, by_key, linked)
    return OnIpod(frozenset(albums), frozenset(songs), udid, True)


def _match(
    con: sqlite3.Connection, ipod_keys: set[tuple[str, str]], by_key: dict[str, list[int]], linked: set[int]
) -> tuple[set[int], set[int]]:
    albums: set[int] = set(linked)
    songs: set[int] = set()
    have: dict[int, int] = {}
    count: dict[int, int] = {}
    for a in con.execute("select id, album, album_artist from albums where state=1"):
        count[a["id"]] = 0
        if (catalog.album_key(a["album"]), catalog.album_key(a["album_artist"])) in ipod_keys and a["album"]:
            albums.add(int(a["id"]))
    for s in con.execute("select id, album_id, title, artist, ms from songs"):
        aid = int(s["album_id"])
        count[aid] = count.get(aid, 0) + 1
        if _has(by_key, health.song_key(s["title"], s["artist"]), int(s["ms"] or 0)):
            songs.add(int(s["id"]))
            have[aid] = have.get(aid, 0) + 1
    for aid, n in count.items():
        if n and have.get(aid, 0) >= ALBUM_SHARE * n:
            albums.add(aid)
    return albums, songs


def of(idx: Index, state: Path, udid: str) -> OnIpod:
    """What is on the iPod (its UDID, "" for none known): cached until the index or that iPod's library changes."""
    snap, token = snapshot(udid)
    with idx.connect() as con:
        rev = idx.get(con, "rev", "0")
    pairs_at = _mtime(state / "pairs.json")
    stamp = (rev, token, pairs_at)
    k = (os.fspath(state), udid)
    with _lock:
        hit = _cache.get(k)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    got = compute(idx, state, snap, udid)
    with _lock:
        _cache[k] = (stamp, got)
    return got


def _mtime(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return 0
