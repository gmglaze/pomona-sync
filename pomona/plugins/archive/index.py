"""The Archive plugin's index of the archive folder: every album in it, its songs' tags and lengths, and one small cover
each, kept in the plugin's own folder so Albums and Songs can show the archive without waiting on the network (the
owner, 17 Dec 2026). On the owner's archive that is about 3,000 albums and 50,000 songs, listed in about 2 minutes the
first time and then only where something changed.

  <state>/index.db       SQLite (write-ahead): meta (the archive folder it is of, when it last looked, its revision),
                         dirs (each folder seen: its time, whether it is an album), albums, songs
  <state>/covers/<id>.jpg  an album's cover as a thumbnail of about THUMB_PX pixels, made from one song's picture

Which folders: every album folder under the archive folder (core/albumfolder.py's shapes, as Pomona lists any folder of
albums) except those of the setting "Archive folders left out of the index", matched as top-level folder names
(default _new and e-Books). Pimsleur and everything else are ordinary albums.

Looking is incremental. A folder's own time says whether its entries changed, so one that hasn't is not listed again;
an album folder that has is listed with each song's size and time and compared with what the index holds, and it is
read again only if its files differ, and then only the songs whose size or time changed (tags.py reads each from the
start of the file alone). Every FULL_EVERY a pass lists everything, since an edit made in place changes a file's time
and not its folder's. A folder that is gone is dropped, but only after a pass that listed the archive without a
failure. When the archive can't be reached (away from home) nothing is changed: the index keeps what it has, and the
next look tries again.

The work is done in pieces on a thread of its own (a short-lived one, started from the plugin's watch, after a copy or
by touch) that commits after each album, so a restart resumes where it was, and it never holds up the jobs, the iPod or
the window: the window only ever reads the index. One pass runs at a time (_RUN)."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from ...core import albumfolder
from . import tags

log = logging.getLogger(__name__)

FILE = "index.db"
LOOK_EVERY = 3 * 3600.0  # seconds between looks at the archive (a constant: no setting is needed)
FULL_EVERY = 7 * 86400.0  # seconds between passes that list every folder, whatever its time says
THUMB_PX = 300  # the longest side of an album's cover in the index
DEPTH = (
    4  # album folders this deep under the archive folder (as localcopies' list: Category\Artist\Album, a place more)
)
PAUSE = 0.004  # seconds between albums read: the work stays out of the way of the app and the NAS
DEFAULT_LEFT_OUT = "_new\ne-Books"
COVER_TRIES = 3  # songs of an album tried for a picture
BATCH = 200  # folders looked at between commits while listing

_RUN = threading.Lock()  # one pass at a time
_touched: set[str] = set()  # album folders to look at again at once (a copy just made)
_touch_lock = threading.Lock()

SCHEMA = """
create table if not exists meta (key text primary key, value text);
create table if not exists dirs (path text primary key, parent text, mtime_ns integer, album integer);
create index if not exists dirs_parent on dirs (parent);
create table if not exists albums (
    id integer primary key, path text unique, mtime_ns integer, sig text, state integer default 0,
    name text, album text, album_artist text, genre text, year integer, tracks integer, ms integer, size integer,
    explicit integer, cover integer default -1);
create table if not exists songs (
    id integer primary key, album_id integer references albums(id) on delete cascade, file text, size integer,
    mtime_ns integer, title text, artist text, album text, album_artist text, disc integer, track integer,
    year integer, genre text, ms integer, mark integer);
create index if not exists songs_album on songs (album_id);
"""


def check_left_out(v: object) -> str:
    """The setting of folders left out as it is saved: one folder name a line (blank lines and # notes allowed),
    none of them a path."""
    from ..base import check_lines

    text = check_lines(v)
    for n, line in enumerate(text.split("\n"), 1):
        name = line.strip()
        if name and not name.startswith("#") and (any(c in name for c in '\\/:*?"<>|') or name in (".", "..")):
            raise ValueError(f"line {n} isn't a folder's name: {name[:60]}")
    return text


def left_out(text: object) -> set[str]:
    """The folder names left out (case folded) from the setting's lines."""
    lines = text.split("\n") if isinstance(text, str) else []
    return {s.casefold() for line in lines if (s := line.strip()) and not s.startswith("#")}


_NONE: dict[str, Any] = {
    "albums": 0,
    "done": 0,
    "songs": 0,
    "building": False,
    "listing": False,
    "reachable": True,
    "rev": 0,
    "looked": 0.0,
}


class Stopped(Exception):
    """A pass asked to stop (the app is closing, or the plugin was switched off)."""


class Index:
    """The index in one folder (the plugin's state folder). Each call opens its own connection, so the window's reads
    never wait on the builder's work (write-ahead)."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.file = self.folder / FILE
        self.covers = self.folder / "covers"

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.folder.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.file, timeout=30)) as con:
            con.row_factory = sqlite3.Row
            con.execute("pragma journal_mode=wal")
            con.executescript(SCHEMA)
            yield con

    # ---- meta ----
    @staticmethod
    def get(con: sqlite3.Connection, key: str, default: str = "") -> str:
        row = con.execute("select value from meta where key=?", (key,)).fetchone()
        return str(row[0]) if row else default

    @staticmethod
    def put(con: sqlite3.Connection, **values: object) -> None:
        for k, v in values.items():
            con.execute("insert or replace into meta (key, value) values (?, ?)", (k, str(v)))

    def bump(self, con: sqlite3.Connection) -> None:
        """A new revision: what the window's cached answers are keyed by."""
        self.put(con, rev=int(self.get(con, "rev", "0")) + 1)

    def reset(self, con: sqlite3.Connection, root: str) -> None:
        """The index of another archive folder: what it held goes."""
        con.executescript("delete from songs; delete from albums; delete from dirs; delete from meta;")
        self.put(con, root=root, rev=1)
        con.commit()
        for f in self.covers.glob("*.jpg") if self.covers.is_dir() else []:
            f.unlink(missing_ok=True)

    def state(self, root: str = "") -> dict[str, Any]:
        """What the window and the status line say: albums found and read, songs, whether it is building, when it last
        looked and whether the archive was reachable then. Reads the index only (never the archive)."""
        if not self.file.is_file():
            return dict(_NONE, building=False)
        with self.connect() as con:
            if root and self.get(con, "root") not in ("", root):
                return dict(_NONE, building=True)
            total, done = con.execute("select count(*), coalesce(sum(state=1), 0) from albums").fetchone()
            songs = con.execute("select count(*) from songs").fetchone()[0]
            looked = float(self.get(con, "looked_at", "0"))
            return {
                "albums": total,
                "done": done,
                "songs": songs,
                "building": looked == 0 or done < total or self.get(con, "phase") == "listing",
                "listing": self.get(con, "phase") == "listing",
                "reachable": self.get(con, "reachable", "1") != "0",
                "rev": int(self.get(con, "rev", "0")),
                "looked": looked,
            }

    def due(self, root: str, now: float | None = None) -> bool:
        """Whether a pass is needed now: never looked, albums waiting to be read, or the last look a while ago."""
        now = time.time() if now is None else now
        with _touch_lock:
            if _touched:
                return True
        s = self.state(root)
        if s["looked"] == 0 or s["done"] < s["albums"] or now - s["looked"] >= LOOK_EVERY:
            return True
        with self.connect() as con:
            return now - float(self.get(con, "full_at", "0")) >= FULL_EVERY

    # ---- the pass ----
    def run(
        self,
        root: Path,
        out: set[str],
        stop: Callable[[], bool] = lambda: False,
        full: bool | None = None,
        now: float | None = None,
    ) -> str:
        """One look at the archive and the reading of what changed: "done", "unreachable" (nothing changed) or "stopped"
        (a restart resumes it). full: list every folder (default: one is due, FULL_EVERY since the last)."""
        if not _RUN.acquire(blocking=False):
            return "busy"
        try:
            return self._run(root, out, stop, full, time.time() if now is None else now)
        finally:
            _RUN.release()

    def _run(self, root: Path, out: set[str], stop: Callable[[], bool], full: bool | None, now: float) -> str:
        with self.connect() as con:
            if self.get(con, "root") != str(root):
                self.reset(con, str(root))
            reachable = root.is_dir()
            self.put(con, reachable=int(reachable), checked_at=now)
            con.commit()
            if not reachable:
                log.info("the archive folder %s isn't reachable: the index keeps what it has", root)
                return "unreachable"
            try:
                looked = float(self.get(con, "looked_at", "0"))
                if full is None:
                    full = now - float(self.get(con, "full_at", "0")) >= FULL_EVERY
                if looked == 0 or full or now - looked >= LOOK_EVERY:
                    self._list(con, root, out, stop, full, now)
                self._read_dirty(con, stop)
                self._touches(con, root, out, stop)
            except Stopped:
                con.commit()
                return "stopped"
            self.put(con, phase="idle")
            con.commit()
            return "done"

    # ---- listing: which folders are albums and which changed ----
    def _list(
        self, con: sqlite3.Connection, root: Path, out: set[str], stop: Callable[[], bool], full: bool, now: float
    ) -> None:
        """Look at the archive's folders (see the module's docstring): the folders whose time changed are listed, the
        albums among them noted, and what is gone dropped."""
        start = time.monotonic()
        walk = _Walk(self, con, stop, full)
        self.put(con, phase="listing", found=len(walk.have))
        con.commit()
        for top in albumfolder.subfolders(root):
            if top.name.casefold() not in out:
                walk.visit(str(top), DEPTH, str(root))
        if not walk.errors:  # a listing that failed anywhere drops nothing
            for p in set(walk.dirs) - walk.seen_dirs:
                con.execute("delete from dirs where path=?", (p,))
            for p, (_sig, aid) in walk.have.items():
                if p not in walk.seen_albums:
                    self._drop(con, aid)
        self.put(con, looked_at=now, phase="reading", found=len(walk.seen_albums))
        if full and not walk.errors:
            self.put(con, full_at=now)
        self.bump(con)
        con.commit()
        log.info("archive index: %d folders looked at in %.1f s", walk.count, time.monotonic() - start)

    def note_album(self, con: sqlite3.Connection, path: str, mt: int, have: dict[str, tuple[str, int]]) -> None:
        """An album folder whose time changed (or that is new): its files listed, and it is marked to be read again if
        they differ from the index's."""
        sig = _signature(_listing(Path(path)))
        known = have.get(path)
        if known is not None and known[0] == sig:
            con.execute("update albums set mtime_ns=? where id=?", (mt, known[1]))
            return
        if known is None:
            cur = con.execute("insert into albums (path, mtime_ns, sig, state) values (?, ?, ?, 0)", (path, mt, sig))
            have[path] = (sig, int(cur.lastrowid or 0))
        else:
            con.execute("update albums set mtime_ns=?, sig=?, state=0 where id=?", (mt, sig, known[1]))

    def _drop(self, con: sqlite3.Connection, aid: int) -> None:
        con.execute("delete from songs where album_id=?", (aid,))
        con.execute("delete from albums where id=?", (aid,))
        (self.covers / f"{aid}.jpg").unlink(missing_ok=True)

    # ---- reading ----
    def _read_dirty(self, con: sqlite3.Connection, stop: Callable[[], bool]) -> None:
        while True:
            row = con.execute("select id, path from albums where state=0 order by id limit 1").fetchone()
            if row is None:
                break
            if stop():
                raise Stopped
            self.read_album(con, int(row["id"]), str(row["path"]))
            time.sleep(PAUSE)

    def read_album(self, con: sqlite3.Connection, aid: int, path: str) -> None:
        """An album's songs read (only those whose size or time changed since the index last read them), its row and its
        cover made, committed as one piece. An album folder that is gone or has no songs now is dropped."""
        files = _listing(Path(path))
        if not files:
            self._drop(con, aid)
            con.commit()
            return
        old = {r["file"]: r for r in con.execute("select * from songs where album_id=?", (aid,))}
        songs: list[tuple[str, int, int, tags.Song]] = []
        changed = False  # the first song, which the cover is made from, was read again
        for n, (rel, size, mt) in enumerate(files):
            prev = old.get(rel)
            if prev is not None and prev["size"] == size and prev["mtime_ns"] == mt:
                songs.append((rel, size, mt, _song_of(prev)))
                continue
            try:
                got = tags.read(Path(path) / rel, size)
            except OSError as e:
                log.warning("archive index: %s can't be read now: %s", Path(path) / rel, e)
                got = tags.Song(title=Path(rel).stem)
            songs.append((rel, size, mt, got))
            changed = changed or n == 0
        con.execute("delete from songs where album_id=?", (aid,))
        con.executemany(
            "insert into songs (album_id, file, size, mtime_ns, title, artist, album, album_artist, disc, track, year,"
            " genre, ms, mark) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    aid,
                    rel,
                    size,
                    mt,
                    s.title,
                    s.artist,
                    s.album,
                    s.album_artist,
                    s.disc,
                    s.track,
                    s.year,
                    s.genre,
                    s.ms,
                    s.mark,
                )
                for rel, size, mt, s in songs
            ],
        )
        cover = int(con.execute("select cover from albums where id=?", (aid,)).fetchone()[0])
        if changed or cover < 0 or (cover == 1 and not (self.covers / f"{aid}.jpg").is_file()):
            cover = self._cover(Path(path), aid, files)
        con.execute(
            "update albums set state=1, name=?, album=?, album_artist=?, genre=?, year=?, tracks=?, ms=?, size=?,"
            " explicit=?, cover=? where id=?",
            (*_summary(Path(path), songs), cover, aid),
        )
        self.bump(con)
        con.commit()

    def _cover(self, folder: Path, aid: int, files: list[tuple[str, int, int]]) -> int:
        """The album's cover made from the first of its songs with a picture (at most COVER_TRIES tried); 1 when made,
        else 0 (the old thumbnail goes, as the picture it was made from did)."""
        for rel, size, _mt in files[:COVER_TRIES]:
            path = folder / rel
            try:
                song = tags.read(path, size, want_picture=True)
                data = tags.picture(path, song)
            except OSError:
                continue
            if data and self._thumb(data, aid):
                return 1
        (self.covers / f"{aid}.jpg").unlink(missing_ok=True)
        return 0

    def _thumb(self, data: bytes, aid: int) -> bool:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as pic:
                small = pic.convert("RGB")
            small.thumbnail((THUMB_PX, THUMB_PX))
            self.covers.mkdir(parents=True, exist_ok=True)
            tmp = self.covers / f"{aid}.tmp"
            small.save(tmp, "JPEG", quality=80)
            os.replace(tmp, self.covers / f"{aid}.jpg")
            return True
        except (OSError, ValueError, Image.DecompressionBombError) as e:
            log.debug("archive index: a cover can't be made (%s)", e)
            return False

    # ---- one album, at once (a copy was just made) ----
    def _touches(self, con: sqlite3.Connection, root: Path, out: set[str], stop: Callable[[], bool]) -> None:
        while True:
            with _touch_lock:
                path = _touched.pop() if _touched else ""
            if not path:
                return
            if stop():
                raise Stopped
            self.refresh(con, root, out, path)

    def refresh(self, con: sqlite3.Connection, root: Path, out: set[str], path: str) -> None:
        """One album folder looked at again now: added when it is new, read again when its files differ, dropped when it
        is gone. Only albums under the archive folder and outside the folders left out are kept."""
        p = Path(path)
        try:
            rel = p.relative_to(root)
        except ValueError:
            return
        row = con.execute("select id, sig from albums where path=?", (path,)).fetchone()
        if not rel.parts or rel.parts[0].casefold() in out or not albumfolder.parts(p, wrapped=False):
            if row is not None:
                self._drop(con, int(row["id"]))
                con.commit()
            return
        sig = _signature(_listing(p))
        try:
            mt = os.stat(path).st_mtime_ns
        except OSError:
            return
        if row is None:
            cur = con.execute("insert into albums (path, mtime_ns, sig, state) values (?, ?, ?, 0)", (path, mt, sig))
            aid = int(cur.lastrowid or 0)
        elif row["sig"] != sig:
            con.execute("update albums set mtime_ns=?, sig=?, state=0 where id=?", (mt, sig, row["id"]))
            aid = int(row["id"])
        else:
            return
        self.read_album(con, aid, path)


class _Walk:
    """One listing of the archive's folders: what the index knew of them (their times, which are albums, the albums'
    file lists), and what this look has seen."""

    def __init__(self, idx: Index, con: sqlite3.Connection, stop: Callable[[], bool], full: bool) -> None:
        self.idx, self.con, self.stop, self.full = idx, con, stop, full
        self.dirs = {
            r["path"]: (r["mtime_ns"], r["album"]) for r in con.execute("select path, mtime_ns, album from dirs")
        }
        self.kids: dict[str, list[str]] = {}
        for r in con.execute("select path, parent from dirs"):
            self.kids.setdefault(r["parent"], []).append(r["path"])
        self.have = {r["path"]: (r["sig"], r["id"]) for r in con.execute("select path, sig, id from albums")}
        self.seen_dirs: set[str] = set()
        self.seen_albums: set[str] = set()
        self.errors = 0
        self.count = 0

    def visit(self, path: str, depth: int, parent: str) -> None:
        """A folder: its time compared with the index's (a folder that hasn't changed isn't listed again, only looked
        into below), and, below it, the folders it holds, to depth levels."""
        if self.stop():
            raise Stopped
        try:
            mt = os.stat(path).st_mtime_ns
        except OSError:
            self.errors += 1
            return
        self.seen_dirs.add(path)
        same = not self.full and path in self.dirs and self.dirs[path][0] == mt
        if same:
            is_album, below = bool(self.dirs[path][1]), self.kids.get(path, [])
        else:
            is_album = bool(albumfolder.parts(Path(path), wrapped=False))
            below = [] if is_album else [str(p) for p in albumfolder.subfolders(Path(path))]
            self.con.execute(
                "insert or replace into dirs (path, parent, mtime_ns, album) values (?, ?, ?, ?)",
                (path, parent, mt, int(is_album)),
            )
        self.count += 1
        if self.count % BATCH == 0:
            self.idx.put(self.con, found=len(self.seen_albums))
            self.con.commit()
        if is_album:
            self.seen_albums.add(path)
            if not same or path not in self.have:
                self.idx.note_album(self.con, path, mt, self.have)
        elif depth > 1:
            for k in below:
                self.visit(k, depth - 1, path)


def touch(folder: str | os.PathLike[str]) -> None:
    """An album folder in the archive that was just copied or brought up to date: the next pass looks at it, and only
    it, first."""
    with _touch_lock:
        _touched.add(os.fspath(folder))


def _listing(folder: Path) -> list[tuple[str, int, int]]:
    """An album's song files as (name from the folder, size, time in ns), by disc and name; [] when it has none or
    can't be listed."""
    out: list[tuple[str, int, int]] = []
    for d, _disc in albumfolder.parts(folder, wrapped=False):
        try:
            with os.scandir(d) as it:
                for e in sorted(it, key=lambda e: e.name):
                    if e.is_file() and e.name.lower().endswith(".mp3"):
                        st = e.stat()
                        out.append((os.path.relpath(e.path, folder).replace(os.sep, "/"), st.st_size, st.st_mtime_ns))
        except OSError:
            continue
    return out


def _signature(files: list[tuple[str, int, int]]) -> str:
    return hashlib.sha1(repr(files).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()


def _song_of(r: sqlite3.Row) -> tags.Song:
    return tags.Song(
        title=r["title"], artist=r["artist"], album=r["album"], album_artist=r["album_artist"], disc=r["disc"],
        track=r["track"], year=r["year"], genre=r["genre"], ms=r["ms"], mark=r["mark"],
    )  # fmt: skip


def _most(values: list[str]) -> str:
    got = Counter(v for v in values if v).most_common(1)
    return got[0][0] if got else ""


def _summary(folder: Path, songs: list[tuple[str, int, int, tags.Song]]) -> tuple[Any, ...]:
    """(name, album, album artist, genre, year, tracks, ms, size, explicit) of an album's songs: the album and artist
    most of its songs say (the folder's name when none says), as the iPod shows an album."""
    ss = [s for _r, _z, _m, s in songs]
    album = _most([s.album for s in ss]) or folder.name
    artist = _most([s.album_artist for s in ss]) or _most([s.artist for s in ss])
    years = [s.year for s in ss if s.year]
    return (
        folder.name,
        album,
        artist,
        _most([s.genre for s in ss]),
        max(years) if years else 0,
        len(ss),
        sum(s.ms for s in ss),
        sum(z for _r, z, _m, _s in songs),
        int(any(s.mark == 1 for s in ss)),
    )
