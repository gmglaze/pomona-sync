"""The Archive plugin's routes for the window's archive views (/api/plugin/archive/<name>), all answered from the index
(index.py) and the iPod's library as last read, never from the archive itself, so a NAS that is out of reach holds
nothing up:

  state   GET   the index's progress: albums found and read, songs, whether it is building, whether the archive was
                reachable at the last look, and its revision (the window asks again when it changes)
  items   GET   what the archive has that the iPod shown (device=<udid>, else the main iPod) doesn't: the albums it
                doesn't have (a row each: id, album, album artist, genre, year, tracks, ms, size, explicit, cover,
                folder) and the songs it doesn't have, in any album (id, album id, title, artist, disc, track, year,
                genre, ms, marking), with the albums they are of (names). Compact: rows are lists, in the order of
                the columns the answer names
  album   GET   one album's songs from the index (id, title, artist, disc, track, ms, marking, file, on the iPod)
  cover   GET   an album's cover thumbnail by id (/api/plugin/archive/cover/<id>.jpg), a file route"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...devices import store
from . import onipod
from .index import Index

if TYPE_CHECKING:
    from ..runtime import Host

ALBUM_COLS = ("id", "album", "album_artist", "genre", "year", "tracks", "ms", "size", "explicit", "cover", "folder")
SONG_COLS = ("id", "album_id", "title", "artist", "disc", "track", "year", "genre", "ms", "mark")
NAME_COLS = ("album", "album_artist", "cover", "genre", "folder")
TRACK_COLS = ("id", "title", "artist", "disc", "track", "ms", "mark", "file", "on")


def _root(host: Host) -> Path:
    from . import folder_of

    root = folder_of(host.settings)
    if root is None:
        raise ValueError("No archive folder is set: set it in the Archive plugin's settings")
    return root


def _udid(host: Host, body: dict[str, Any]) -> str:
    """The iPod asked about: device=<udid> (as the window shows), else the main iPod."""
    given = body.get("device")
    return store.check(given) if given else host.main_ipod()


def state(host: Host, body: dict[str, Any]) -> dict[str, object]:
    """GET state: see the module's docstring."""
    root = _root(host)
    s = Index(host.state_dir).state(str(root))
    return {**s, "folder": str(root)}


def items(host: Host, body: dict[str, Any]) -> dict[str, object]:
    """GET items: the archive's albums and songs the iPod shown doesn't have."""
    root = _root(host)
    idx = Index(host.state_dir)
    s = idx.state(str(root))
    on = onipod.of(idx, host.state_dir, _udid(host, body))
    albums: list[list[object]] = []
    names: dict[str, list[object]] = {}
    songs: list[list[object]] = []
    with idx.connect() as con:
        for a in con.execute("select * from albums where state=1 order by id"):
            if a["id"] not in on.albums:
                albums.append([a[c] if c != "folder" else a["path"] for c in ALBUM_COLS])
        for r in con.execute(
            "select s.id, s.album_id, s.title, s.artist, s.disc, s.track, s.year, s.genre, s.ms, s.mark, a.album,"
            " a.album_artist, a.cover, a.genre as agenre, a.path from songs s join albums a on a.id=s.album_id"
            " where a.state=1 order by s.id"
        ):
            if r["id"] in on.songs:
                continue
            songs.append([r[c] for c in SONG_COLS])
            names.setdefault(str(r["album_id"]), [r["album"], r["album_artist"], r["cover"], r["agenre"], r["path"]])
    return {
        "ipod": on.ipod,
        "read": on.read,
        "state": s,
        "album_cols": ALBUM_COLS,
        "albums": albums,
        "song_cols": SONG_COLS,
        "songs": songs,
        "name_cols": NAME_COLS,
        "names": names,
    }


def album(host: Host, body: dict[str, Any]) -> dict[str, object]:
    """GET album (id=<album id>): its songs from the index, each marked with whether the iPod has it."""
    idx = Index(host.state_dir)
    try:
        aid = int(str(body.get("id")))
    except ValueError:
        raise ValueError("no such album") from None
    on = onipod.of(idx, host.state_dir, _udid(host, body))
    with idx.connect() as con:
        a = con.execute("select * from albums where id=? and state=1", (aid,)).fetchone()
        if a is None:
            raise ValueError("that album isn't in the archive's index (any more)")
        rows = con.execute(
            "select id, title, artist, disc, track, ms, mark, file from songs where album_id=?"
            " order by disc, track, file",
            (aid,),
        ).fetchall()
    return {
        "album": [a[c] if c != "folder" else a["path"] for c in ALBUM_COLS],
        "album_cols": ALBUM_COLS,
        "on": aid in on.albums,
        "song_cols": TRACK_COLS,
        "songs": [[*(r[c] for c in TRACK_COLS[:-1]), int(r["id"] in on.songs)] for r in rows],
    }


def cover(host: Host, body: dict[str, Any]) -> Path:
    """GET cover/<id>.jpg: the album's thumbnail (a file route; the server answers 404 for one that isn't there)."""
    name = str(body["parts"][0])
    return Index(host.state_dir).covers / name
