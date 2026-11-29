"""The simulated iPod's music database: MediaLibrary.sqlitedb created from the schema exported from a real
iPod touch (tests/fixtures/medialibrary_schema.sql, DDL only), and the device side of every operation Pomona sends.

What the simulator does with an operation is what Pomona relies on the iPod doing (pomona/core/plan.py, pomona/jobs/):
- insert_track: the operation's pid becomes the track's sync_id; the iPod gives the track its own item_pid. The
  album keeps the computer's album_pid, the album artist row is the given pid or an existing row of the same name,
  and track artists are filed by a case-blind key, so "Nova McKay" lands on an existing "Nova Mckay" row.
- update_track: changes the fields it names, on the track whose sync_id is the operation's pid.
- delete_track: removes the track and its file; the album row stays (the iPod keeps empty album records).
- a new artwork_cache_id gives the track a cover token at once, but its image (and the "best" token the Music app
  shows) only once the host has sent the cover.
Keys the simulator doesn't know are recorded in SimDevice.ignored, operations it can't apply in SimDevice.problems.

The database is kept in WAL mode, with the latest changes still in MediaLibrary.sqlitedb-wal, as on the iPod: a copy
of the main file alone doesn't show them.

One difference from the device: the schema's item_to_container is a virtual table of Apple's own module
(ML3ContainerItemToContainer), which plain SQLite can't create, so here it is an ordinary table. Pomona never reads it.
Nothing in the schema calls an Apple SQL function, so no stand-ins are registered."""

import contextlib
import datetime
import hashlib
import posixpath
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

SCHEMA = Path(__file__).resolve().parent.parent / "fixtures" / "medialibrary_schema.sql"
DB = "iTunes_Control/iTunes/MediaLibrary.sqlitedb"
ARTWORK_ROOT = "iTunes_Control/iTunes/Artwork/Originals"
MAC_EPOCH = datetime.datetime(2001, 1, 1)
MUSIC = 8  # item.media_type of a song
ART_SOURCE = 300  # artwork_source_type of a host-synced cover (500, which the app skips, is another kind)
ART_TYPE = 1

INSERT_KEYS = {
    "album_pid",
    "artist_pid",
    "title",
    "sort_name",
    "artist",
    "sort_artist",
    "album",
    "sort_album",
    "album_artist",
    "sort_album_artist",
    "genre",
    "track_number",
    "track_count",
    "disc_number",
    "total_time_ms",
    "is_song",
    "remember_bookmark",
    "artwork_checksum",
    "artwork_cache_id",
    "date_created",
    "date_added",
    "date_modified",
    "year",
    "bpm",
    "content_rating",
}
UPDATE_KEYS = {
    "title",
    "sort_name",
    "artist",
    "sort_artist",
    "genre",
    "year",
    "bpm",
    "track_number",
    "content_rating",
    "artwork_cache_id",
    "artwork_checksum",
}
STATS_KEYS = {"play_count_user", "play_count_recent", "skip_count_user", "skip_count_recent", "has_been_played"}
AVFORMAT_KEYS = {"audio_format", "bit_rate", "sample_rate", "channels", "duration"}


class OpError(ValueError):
    """An operation the simulated iPod refuses: the session ends with SyncFailed."""


def schema_sql() -> str:
    sql = SCHEMA.read_text(encoding="utf-8")
    return re.sub(r"CREATE VIRTUAL TABLE (\w+) USING \w+ \(", r"CREATE TABLE \1 (", sql)


def mac_seconds(value) -> int:
    if value is None:
        return 0
    if isinstance(value, datetime.datetime):
        return int((value.replace(tzinfo=None) - MAC_EPOCH).total_seconds())
    return int(value)


def _casefold(s) -> str:
    return (s or "").casefold()


class Database:
    """The database file pair (main and WAL), held as bytes in the device's file tree."""

    def __init__(self, tree, scratch: Path, rng, wal: bool = True):
        self.tree, self.scratch, self.rng, self.wal = tree, Path(scratch), rng, wal
        self.scratch.mkdir(parents=True, exist_ok=True)

    def create(self, db_pid: int, container_pid: int, anchor: int, revision: int):
        self.tree.write(DB, _empty_database(self.scratch))
        self.tree.write(DB + "-wal", b"")
        self.tree.write(DB + "-shm", b"")
        with self.edit() as e:
            e.c.execute(
                "insert into db_info (db_pid, primary_container_pid, media_folder_url, "
                "audio_language, subtitle_language) "
                "values (?, ?, '', 0, 0)",
                (db_pid, container_pid),
            )
            e.c.execute(
                "insert into container (container_pid, distinguished_kind, name, is_hidden) "
                "values (?, 0, 'Library', 1)",
                (container_pid,),
            )
            e.c.executemany(
                "insert into _MLDatabaseProperties (key, value) values (?, ?)",
                [
                    ("MLSyncClientSyncAnchor", str(anchor)),
                    ("MLSyncClientLastSyncedRevision", str(revision)),
                    ("MLDatabaseVersion", "1950040"),
                ],
            )

    @contextlib.contextmanager
    def edit(self):
        """An open read-write connection on a private copy; on success the device's files become the new state:
        the main file as it was plus a WAL holding the changes (or one merged file when wal is off)."""
        d = Path(tempfile.mkdtemp(prefix="db_", dir=self.scratch))
        main, wal = d / "MediaLibrary.sqlitedb", d / "MediaLibrary.sqlitedb-wal"
        try:
            main.write_bytes(self.tree.read(DB))
            if self.tree.files.get(DB + "-wal"):
                wal.write_bytes(self.tree.read(DB + "-wal"))
            c = sqlite3.connect(str(main), isolation_level=None)
            try:
                c.execute("pragma synchronous=off")  # a throwaway copy: no need to wait for the disk
                if self.wal:
                    c.execute("pragma journal_mode=wal")
                    c.execute("pragma wal_autocheckpoint=0")
                c.execute("begin immediate")
                try:
                    yield Edit(c, self.rng)
                    c.execute("commit")
                except BaseException:
                    c.execute("rollback")
                    raise
                if self.wal:  # the iPod's state: the main file untouched, the changes in the WAL
                    new_main, new_wal = main.read_bytes(), wal.read_bytes() if wal.exists() else b""
            finally:
                c.close()
            if not self.wal:
                new_main, new_wal = main.read_bytes(), b""
            self.tree.write(DB, new_main)
            self.tree.write(DB + "-wal", new_wal)
            self.tree.write(DB + "-shm", b"")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @contextlib.contextmanager
    def read(self):
        """A read-only look at the current state (main file and WAL together)."""
        d = Path(tempfile.mkdtemp(prefix="db_", dir=self.scratch))
        try:
            (d / "MediaLibrary.sqlitedb").write_bytes(self.tree.read(DB))
            if self.tree.files.get(DB + "-wal"):
                (d / "MediaLibrary.sqlitedb-wal").write_bytes(self.tree.read(DB + "-wal"))
            c = sqlite3.connect(str(d / "MediaLibrary.sqlitedb"))
            try:
                yield c
            finally:
                c.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


_EMPTY = {}


def _empty_database(scratch: Path) -> bytes:
    """The schema in a fresh database file, built once per run (every simulated iPod starts from a copy)."""
    if "db" not in _EMPTY:
        d = Path(tempfile.mkdtemp(prefix="schema_", dir=scratch))
        try:
            c = sqlite3.connect(str(d / "MediaLibrary.sqlitedb"))
            try:
                c.execute("pragma synchronous=off")
                c.executescript(schema_sql())
                c.commit()
            finally:
                c.close()
            _EMPTY["db"] = (d / "MediaLibrary.sqlitedb").read_bytes()
        finally:
            shutil.rmtree(d, ignore_errors=True)
    return _EMPTY["db"]


class Edit:
    """The device side of each operation, on one open connection."""

    def __init__(self, c: sqlite3.Connection, rng):
        self.c, self.rng = c, rng
        self.ignored, self.problems = [], []

    # ---- ids and lookups ------------------------------------------------------------------------------------
    def new_pid(self) -> int:
        taken = set()
        for q in (
            "select item_pid from item",
            "select sync_id from item_store",
            "select album_pid from album",
            "select album_artist_pid from album_artist",
            "select item_artist_pid from item_artist",
            "select container_pid from container",
        ):
            taken.update(r[0] for r in self.c.execute(q))
        while True:
            v = self.rng.getrandbits(63) or 1
            if v not in taken:
                return v

    def item_pid(self, sync_id):
        r = self.c.execute(
            "select item_pid from item_store where sync_id=? and sync_id != 0", (int(sync_id),)
        ).fetchone()
        return r[0] if r else None

    def album_artist(self, pid, name, sort=None) -> int:
        if pid and self.c.execute("select 1 from album_artist where album_artist_pid=?", (pid,)).fetchone():
            return pid
        for p, n in self.c.execute("select album_artist_pid, album_artist from album_artist"):
            if _casefold(n) == _casefold(name):
                return p
        pid = pid or self.new_pid()
        self.c.execute(
            "insert into album_artist (album_artist_pid, album_artist, sort_album_artist, sync_id) values (?, ?, ?, ?)",
            (pid, name or "", sort or name, pid),
        )
        return pid

    def album(self, pid, name, sort, album_artist_pid, year) -> int:
        if not pid:
            raise OpError("insert_track without an album_pid")
        if not self.c.execute("select 1 from album where album_pid=?", (pid,)).fetchone():
            self.c.execute(
                "insert into album (album_pid, album, sort_album, album_artist_pid, album_year, sync_id) "
                "values (?, ?, ?, ?, ?, ?)",
                (pid, name or "", sort or name, album_artist_pid, int(year or 0), pid),
            )
        return pid

    def item_artist(self, name, sort=None) -> int:
        for p, n in self.c.execute("select item_artist_pid, item_artist from item_artist"):
            if _casefold(n) == _casefold(name):
                return p
        pid = self.new_pid()
        self.c.execute(
            "insert into item_artist (item_artist_pid, item_artist, sort_item_artist, sync_id) values (?, ?, ?, ?)",
            (pid, name or "", sort or name, pid),
        )
        return pid

    def genre(self, name) -> int:
        if not name:
            return 0
        for gid, g in self.c.execute("select genre_id, genre from genre"):
            if _casefold(g) == _casefold(name):
                return gid
        gid = (self.c.execute("select max(genre_id) from genre").fetchone()[0] or 0) + 1
        self.c.execute("insert into genre (genre_id, genre) values (?, ?)", (gid, name))
        return gid

    def base_location(self, folder: str) -> int:
        r = self.c.execute("select base_location_id from base_location where path=?", (folder,)).fetchone()
        if r:
            return r[0]
        bid = max(3840, (self.c.execute("select max(base_location_id) from base_location").fetchone()[0] or 0) + 1)
        self.c.execute("insert into base_location (base_location_id, path) values (?, ?)", (bid, folder))
        return bid

    def _unknown(self, op, keys, known):
        for k in sorted(set(keys) - known):
            self.ignored.append(f"{op}: {k}")

    # ---- operations -----------------------------------------------------------------------------------------
    def update_db_info(self, op):
        db_pid, primary = self.c.execute("select db_pid, primary_container_pid from db_info").fetchone()
        if op.get("pid") != db_pid:
            raise OpError(f"update_db_info for database {op.get('pid')}, but this iPod's is {db_pid}")
        want = (op.get("db_info") or {}).get("primary_container_pid", primary)
        if want != primary:
            raise OpError(f"update_db_info moves the primary container ({primary} -> {want})")

    def insert_track(self, op) -> int:
        """Returns the AssetParts the iPod will ask for: 1 (audio), plus 2 when the track has a cover id."""
        sync_id, item = int(op["pid"]), dict(op.get("item") or {})
        if self.item_pid(sync_id):
            raise OpError(f"insert_track: a track with sync id {sync_id} is already here")
        self._unknown("insert_track", item, INSERT_KEYS)
        for k in ("title", "artist", "album", "album_artist", "album_pid"):
            if item.get(k) in (None, ""):
                raise OpError(f"insert_track {sync_id}: no {k}")
        av, stats = dict(op.get("avformat_info") or {}), dict(op.get("item_stats") or {})
        self._unknown("avformat_info", av, AVFORMAT_KEYS)
        self._unknown("item_stats", stats, STATS_KEYS)
        pid = self.new_pid()
        aa = self.album_artist(item.get("artist_pid"), item["album_artist"], item.get("sort_album_artist"))
        album = self.album(item["album_pid"], item["album"], item.get("sort_album"), aa, item.get("year"))
        self.c.execute(
            """insert into item (item_pid, media_type, item_artist_pid, album_pid, album_artist_pid, genre_id,
                          disc_number, track_number, date_added) values (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                pid,
                MUSIC if item.get("is_song", True) else 0,
                self.item_artist(item["artist"], item.get("sort_artist")),
                album,
                aa,
                self.genre(item.get("genre")),
                int(item.get("disc_number") or 0),
                int(item.get("track_number") or 0),
                mac_seconds(item.get("date_added") or item.get("date_created")),
            ),
        )
        self.c.execute(
            """insert into item_extra (item_pid, title, sort_title, track_count, total_time_ms, year, date_modified,
                          media_kind, content_rating, bpm) values (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                pid,
                item["title"],
                item.get("sort_name") or item["title"],
                int(item.get("track_count") or 0),
                float(item.get("total_time_ms") or 0),
                int(item.get("year") or 0),
                mac_seconds(item.get("date_modified")),
                int(item.get("content_rating") or 0),
                int(item.get("bpm") or 0),
            ),
        )
        # after the item row: item_store's triggers set in_my_library and remote_location_id on it
        self.c.execute(
            "insert into item_store (item_pid, sync_id, sync_in_my_library, sync_redownload_params) "
            "values (?, ?, 1, 'local')",
            (pid, sync_id),
        )
        self.c.execute(
            """insert into item_stats (item_pid, play_count_user, play_count_recent, skip_count_user, skip_count_recent,
                          has_been_played, remember_bookmark) values (?, ?, ?, ?, ?, ?, ?)""",
            (
                pid,
                int(stats.get("play_count_user") or 0),
                int(stats.get("play_count_recent") or 0),
                int(stats.get("skip_count_user") or 0),
                int(stats.get("skip_count_recent") or 0),
                int(bool(stats.get("has_been_played"))),
                int(bool(item.get("remember_bookmark"))),
            ),
        )
        self.c.execute(
            "insert into item_playback (item_pid, audio_format, bit_rate, sample_rate, duration) "
            "values (?, ?, ?, ?, ?)",
            (
                pid,
                int(av.get("audio_format") or 0),
                int(av.get("bit_rate") or 0),
                float(av.get("sample_rate") or 0),
                int(av.get("duration") or 0),
            ),
        )
        self.c.execute(
            "update album set representative_item_pid=? where album_pid=? and representative_item_pid=0", (pid, album)
        )
        parts = 1
        if item.get("artwork_cache_id"):
            self.set_cover_id(pid, item["artwork_cache_id"])
            parts |= 2
        return parts

    def update_track(self, op) -> int:
        """Returns the AssetParts the iPod will ask for: 2 when the cover id changed, else 0."""
        sync_id, item = op.get("pid"), dict(op.get("item") or {})
        pid = self.item_pid(sync_id) if sync_id is not None else None
        if pid is None:
            self.problems.append(f"update_track: no track with sync id {sync_id}")
            return 0
        self._unknown("update_track", item, UPDATE_KEYS)
        extra = {
            "title": "title",
            "sort_name": "sort_title",
            "year": "year",
            "bpm": "bpm",
            "content_rating": "content_rating",
        }
        for k, col in extra.items():
            if k not in item:
                continue
            value = item[k] if k in ("title", "sort_name") else int(item[k] or 0)
            self.c.execute(f"update item_extra set {col}=? where item_pid=?", (value, pid))
        if "artist" in item:
            self.c.execute(
                "update item set item_artist_pid=? where item_pid=?",
                (self.item_artist(item["artist"], item.get("sort_artist")), pid),
            )
        if "genre" in item:
            self.c.execute("update item set genre_id=? where item_pid=?", (self.genre(item["genre"]), pid))
        if "track_number" in item:
            self.c.execute("update item set track_number=? where item_pid=?", (int(item["track_number"] or 0), pid))
        if item.get("artwork_cache_id"):
            self.set_cover_id(pid, item["artwork_cache_id"])
            return 2
        return 0

    def delete_track(self, op):
        """Returns the path of the track's audio file (the caller removes it), or None."""
        pid = self.item_pid(op.get("pid"))
        if pid is None:
            self.problems.append(f"delete_track: no track with sync id {op.get('pid')}")
            return None
        path = self.audio_path(pid)
        for t in (
            "item_extra",
            "item_store",
            "item_stats",
            "item_playback",
            "item_search",
            "item_kvs",
            "lyrics",
            "item_video",
        ):
            self.c.execute(f"delete from {t} where item_pid=?", (pid,))
        self.c.execute("delete from artwork_token where entity_pid=? and entity_type=0", (pid,))
        self.c.execute("delete from best_artwork_token where entity_pid=? and entity_type=0", (pid,))
        self.c.execute("delete from item where item_pid=?", (pid,))
        return path

    # ---- what the assets do ---------------------------------------------------------------------------------
    def audio_path(self, pid):
        r = self.c.execute(
            """select b.path || '/' || e.location from item i join item_extra e using(item_pid)
                              join base_location b on b.base_location_id=i.base_location_id
                              where i.item_pid=? and e.location != ''""",
            (pid,),
        ).fetchone()
        return r[0] if r else None

    def set_audio(self, pid, path: str, size: int):
        self.c.execute(
            "update item set base_location_id=? where item_pid=?", (self.base_location(posixpath.dirname(path)), pid)
        )
        self.c.execute(
            "update item_extra set location=?, file_size=? where item_pid=?", (posixpath.basename(path), int(size), pid)
        )

    def set_cover_id(self, pid, cache_id):
        """A new cover id: the token is there at once, the image (and the token the Music app shows) once it arrives."""
        self.c.execute("delete from artwork_token where entity_pid=? and entity_type=0", (pid,))
        self.c.execute(
            "insert into artwork_token (artwork_token, artwork_source_type, artwork_type, entity_pid, entity_type) "
            "values (?, ?, ?, ?, 0)",
            (str(int(cache_id)), ART_SOURCE, ART_TYPE, pid),
        )
        self.c.execute(
            "update best_artwork_token set available_artwork_token='' where entity_pid=? and entity_type=0", (pid,)
        )

    def set_cover_image(self, pid, image: bytes):
        """Files the cover the host sent; returns its path under ARTWORK_ROOT, or None if the track has no cover id."""
        r = self.c.execute(
            "select artwork_token from artwork_token where entity_pid=? and entity_type=0", (pid,)
        ).fetchone()
        if not r:
            self.problems.append(f"a cover arrived for track {pid}, which has no cover id")
            return None
        token = r[0]
        h = hashlib.sha1(image).hexdigest()
        rel = f"{h[:2]}/{h[2:]}"
        self.c.execute(
            "insert or replace into artwork (artwork_token, artwork_source_type, relative_path, artwork_type) "
            "values (?, ?, ?, ?)",
            (token, ART_SOURCE, rel, ART_TYPE),
        )
        self.c.execute(
            """insert or replace into best_artwork_token (entity_pid, entity_type, artwork_type,
                          available_artwork_token, fetchable_artwork_token, fetchable_artwork_source_type)
                          values (?, 0, ?, ?, ?, ?)""",
            (pid, ART_TYPE, token, token, ART_SOURCE),
        )
        return rel

    def set_props(self, anchor: str, revision):
        for k, v in (("MLSyncClientSyncAnchor", str(anchor)), ("MLSyncClientLastSyncedRevision", str(revision))):
            self.c.execute("insert or replace into _MLDatabaseProperties (key, value) values (?, ?)", (k, v))

    def play(self, pid, times: int = 1, when: int = 0):
        self.c.execute(
            "update item_stats set play_count_user=play_count_user+?, play_count_recent=play_count_recent+?, "
            "has_been_played=1, date_played=? where item_pid=?",
            (times, times, when, pid),
        )
