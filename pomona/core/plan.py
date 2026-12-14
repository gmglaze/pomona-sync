"""Pomona planning: read a copy of the iPod's Music database and build operation lists.
Pure functions, no device access, so they can be tested offline on any database copy."""

import datetime
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast

from . import albumfolder
from .atcsync import permanent_path, random_pid
from .models import Asset, Carry, FolderTrack, IpodDb, IpodRow, JSONObject, Operation
from .trackfiles import TrackFiles

if TYPE_CHECKING:
    from mutagen.id3 import ID3


def open_copy(dbdir: Path) -> tuple[sqlite3.Connection, Path]:
    """Open a private copy (sqlite needs to write the -shm of a WAL database)."""
    tmp = Path(tempfile.mkdtemp(prefix="ipdbq_"))
    for n in ("MediaLibrary.sqlitedb", "MediaLibrary.sqlitedb-wal", "MediaLibrary.sqlitedb-shm"):
        if (Path(dbdir) / n).exists():
            shutil.copyfile(Path(dbdir) / n, tmp / n)
    return sqlite3.connect(str(tmp / "MediaLibrary.sqlitedb")), tmp


def read_db(dbdir: Path) -> IpodDb:
    c, tmp = open_copy(dbdir)
    try:
        props = dict(c.execute("select key, value from _MLDatabaseProperties").fetchall())
        db_pid, primary = c.execute("select db_pid, primary_container_pid from db_info").fetchone()
        taken: set[int] = set()
        for q in (
            "select sync_id from item_store",
            "select item_pid from item",
            "select album_pid from album",
            "select album_artist_pid from album_artist",
            "select item_artist_pid from item_artist",
            "select container_pid from container",
        ):
            taken.update(r[0] for r in c.execute(q) if r[0])
        locs = {
            f"{bp}/{loc}".lower()
            for bp, loc in c.execute(
                "select b.path, e.location from item i join item_extra e using(item_pid) "
                "join base_location b on b.base_location_id=i.base_location_id"
            )
        }
        albums = c.execute("""select a.album_pid, a.album, aa.album_artist, a.sync_id,
                (select count(*) from item i where i.album_pid=a.album_pid)
                from album a left join album_artist aa on aa.album_artist_pid=a.album_artist_pid""").fetchall()
        artists = c.execute("select album_artist_pid, album_artist, sync_id from album_artist").fetchall()
        items = c.execute("select count(*) from item").fetchone()[0]
        art_tokens = {int(t) for (t,) in c.execute("select artwork_token from artwork_token") if str(t).isdigit()}
        return {
            "anchor": str(props.get("MLSyncClientSyncAnchor", "0")),
            "revision": props.get("MLSyncClientLastSyncedRevision"),
            "db_pid": db_pid,
            "primary_container_pid": primary,
            "taken": taken,
            "locations": locs,
            "albums": albums,
            "album_artists": artists,
            "items": items,
            "art_tokens": art_tokens,
        }
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


def tracks_of_albums(dbdir: Path, album_like: str) -> list[dict[str, object]]:
    c, tmp = open_copy(dbdir)
    try:
        return [
            dict(zip(("item_pid", "sync_id", "title", "album", "album_pid", "path"), r, strict=True))
            for r in c.execute(
                """select i.item_pid, s.sync_id, e.title, a.album, i.album_pid, b.path || '/' || e.location
               from item i join item_extra e using(item_pid) join item_store s using(item_pid)
               join album a on a.album_pid=i.album_pid
               left join base_location b on b.base_location_id=i.base_location_id
               where a.album like ? order by a.album, i.track_number""",
                (album_like,),
            )
        ]
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


def art_id_allocator(db: IpodDb, artworkdb_next: int = 0, state_file: Path | None = None) -> Callable[[], int]:
    """Cover cache ids are host-assigned. Ours start at 1,000,000, far above iTunes' own counter
    (ArtworkDB nextRecordID, 20721 on 26 Nov 2026), and are never reused: a high-water mark is kept
    in state_file, so a deleted track's id (whose image the iPod may still cache) is not handed out again."""
    import json

    state: JSONObject = {}  # state.json, the cover-id high-water mark
    if state_file and Path(state_file).exists():
        state = json.loads(Path(state_file).read_text())
    nxt = [max(1_000_000, max(db["art_tokens"] or {0}) + 1, artworkdb_next + 1, int(state.get("next_art_id", 0)))]

    def alloc() -> int:
        while nxt[0] in db["art_tokens"]:
            nxt[0] += 1
        v = nxt[0]
        db["art_tokens"].add(v)
        nxt[0] += 1
        if state_file:
            state["next_art_id"] = nxt[0]
            from . import fsutil

            fsutil.atomic_write_json(state_file, state)
        return v

    return alloc


def broken_artwork(dbdir: Path) -> list[dict[str, object]]:
    """Host-synced songs whose cover the iPod still lacks: a cover token with no image, or no token at all."""
    c, tmp = open_copy(dbdir)
    try:
        rows = c.execute("""select s.sync_id, i.item_pid, e.title, a.album, b.path || '/' || e.location,
                 (select t.artwork_token from artwork_token t where t.entity_pid=i.item_pid and t.entity_type=0 limit 1)
                 from item i join item_store s using(item_pid) join item_extra e using(item_pid)
                 left join album a on a.album_pid=i.album_pid
                 left join base_location b on b.base_location_id=i.base_location_id
                 where i.media_type=8 and s.sync_id != 0 and not exists (select 1 from best_artwork_token bt
                   where bt.entity_pid=i.item_pid and bt.entity_type=0
                   and bt.available_artwork_token != '')""").fetchall()
        out = []
        for sid, pid, title, album, path, tok in rows:
            has_row = (
                bool(tok) and c.execute("select 1 from artwork where artwork_token=?", (tok,)).fetchone() is not None
            )
            out.append(
                {
                    "sync_id": sid,
                    "item_pid": pid,
                    "title": title,
                    "album": album,
                    "path": path,
                    "token": tok,
                    "token_has_image": has_row,
                }
            )
        return out
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


def db_info_op(db: IpodDb) -> Operation:
    return {
        "operation": "update_db_info",
        "pid": db["db_pid"],
        "db_info": {"primary_container_pid": db["primary_container_pid"]},
    }


def plan_deletes(db: IpodDb, tracks: Sequence[IpodRow]) -> list[Operation]:
    ops = [db_info_op(db)]
    for t in tracks:
        if not t["sync_id"]:
            raise ValueError(f"track {t['title']} has no sync_id; not a host-synced track")
        ops.append({"operation": "delete_track", "pid": t["sync_id"]})
    return ops


def _txt(tags: ID3, *ids: str) -> str | None:
    for i in ids:
        if i in tags and str(tags[i].text[0]).strip():
            return str(tags[i].text[0]).strip()
    return None


def content_rating(title: str | None, stem: str = "") -> int:
    """1 explicit, 2 clean, 0 none, from the EXPLICIT / CLEAN marker at the end of the title (or in the filename)."""
    import re as _re

    # a bare marker only in capitals ("... EXPLICIT"), a bracketed one in any case ("(Explicit)", "[CLEAN]"),
    # so a song simply called "Clean" is not a clean version
    m = (
        _re.search(r"(?:^|\s)(EXPLICIT|CLEAN)\s*$", title or "")
        or _re.search(r"[\(\[](explicit|clean)[\)\]]\s*$", title or "", _re.I)
        or _re.search(r"\b(EXPLICIT|CLEAN)\b", stem or "")
    )
    return {"EXPLICIT": 1, "CLEAN": 2}[m.group(1).upper()] if m else 0


def read_album_folder(folder: Path, store: TrackFiles | None = None) -> list[FolderTrack]:
    """The folder's MP3s as tracks to send, disc by disc for an album in disc folders or in a folder another wraps
    (core/albumfolder.py, 14 Dec 2026), each keeping its own path. store: the job's files (the cleaner's copies are in
    memory there; a store of its own if not given)."""
    store = store or TrackFiles()
    out: list[FolderTrack] = []
    for f, _disc in albumfolder.songs(Path(folder)):
        t = store.id3(f)
        info = store.info(f)
        year = _txt(t, "TDRC", "TYER")
        trk = _txt(t, "TRCK")
        bpm = _txt(t, "TBPM")
        out.append(
            {
                "path": str(f),
                "title": _txt(t, "TIT2"),
                "artist": _txt(t, "TPE1"),
                "album": _txt(t, "TALB"),
                "album_artist": _txt(t, "TPE2"),
                "genre": _txt(t, "TCON"),
                "year": int(year[:4]) if year and year[:4].isdigit() else None,
                "track": int(trk.split("/")[0]) if trk and trk.split("/")[0].isdigit() else None,
                "sort_title": _txt(t, "TSOT"),
                "sort_artist": _txt(t, "TSOP"),
                "sort_album": _txt(t, "TSOA"),
                "sort_album_artist": _txt(t, "TSO2"),
                "bpm": int(float(bpm)) if bpm and bpm.replace(".", "", 1).isdigit() else None,
                "content_rating": content_rating(_txt(t, "TIT2"), f.stem),
                **info,
            }
        )
    return out


def plan_inserts(
    db: IpodDb,
    tracks: Sequence[FolderTrack],
    now: datetime.datetime | None = None,
    art_alloc: Callable[[], int] | None = None,
    album_pid: int | None = None,
    track_count: int | None = None,
    carry: Mapping[str, Carry] | None = None,
    store: TrackFiles | None = None,
) -> tuple[list[Operation], dict[str, Asset], dict[str, object]]:
    """One album per call: every track shares one album_pid and one album-artist pid.
    album_pid: add to an album already on the iPod (the iPod uses the computer's album id as its own; test 8).
    carry: {local path: {"date_added": datetime, "stats": {...}}} for a replacement that keeps date and plays.
    store: the job's files: covers come from it, and a track's asset carries its bytes when they are in memory
    there, so the upload doesn't read the file again (without one, each cover is read from its file's tag)."""
    store = store or TrackFiles(keep=0)
    if not tracks:
        raise ValueError("no tracks")
    albums = {t["album"] for t in tracks}
    aas = {t["album_artist"] for t in tracks}
    if len(albums) != 1 or len(aas) != 1 or None in albums or None in aas:
        raise ValueError(f"album and album artist must be set and identical on every track: {albums} / {aas}")
    album, aa = albums.pop(), aas.pop()
    for t in tracks:
        for k in ("title", "artist", "genre", "track"):
            if not t.get(k):
                raise ValueError(f"{Path(t['path']).name}: missing {k}")
    taken = set(db["taken"])
    # reuse an existing album-artist row of the same name; always a fresh album id for a new album
    existing_aa = [p for p, name, sid in db["album_artists"] if name == aa]
    artist_pid = existing_aa[0] if existing_aa else random_pid(taken)
    album_pid = album_pid or random_pid(taken)
    now = now or datetime.datetime.now(datetime.UTC).replace(tzinfo=None, microsecond=0)
    taken_paths = set(db["locations"])
    ops: list[Operation] = [db_info_op(db)]
    assets: dict[str, Asset] = {}
    n = len(tracks) if track_count is None else track_count
    for t in tracks:
        pid = random_pid(taken)
        item: dict[str, object] = {
            "album_pid": album_pid,
            "artist_pid": artist_pid,
            "title": t["title"],
            "sort_name": t["sort_title"] or t["title"],
            "artist": t["artist"],
            "sort_artist": t["sort_artist"] or t["artist"],
            "album": album,
            "sort_album": t["sort_album"] or album,
            "album_artist": aa,
            "sort_album_artist": t["sort_album_artist"] or aa,
            "genre": t["genre"],
            "track_number": t["track"],
            "track_count": n,
            "total_time_ms": t["total_time_ms"],
            "is_song": True,
            "remember_bookmark": False,
            "artwork_checksum": 0,
            # without a date the iPod files the track under 1 Jan 2001 (test 5b, 26 Nov 2026)
            "date_created": now,
            "date_added": now,
            "date_modified": now,
        }
        keep: Carry = (carry or {}).get(t["path"], {})
        if keep.get("date_added"):
            item["date_created"] = item["date_added"] = keep["date_added"]
        if t.get("year"):
            item["year"] = t["year"]
        if t.get("bpm"):
            item["bpm"] = t["bpm"]  # key confirmed by test 5b
        if t.get("content_rating"):
            item["content_rating"] = t["content_rating"]  # 1 explicit, 2 clean: the Music app's E badge
        ops.append(
            {
                "operation": "insert_track",
                "pid": pid,
                "item": item,
                "avformat_info": {
                    "audio_format": t["audio_format"],
                    "bit_rate": t["bit_rate"],
                    "sample_rate": float(t["sample_rate"]),
                    "channels": t["channels"],
                    "duration": t["samples"],
                },
                "location": {"kind": "MPEG audio file"},
                "item_stats": {
                    "play_count_recent": 0,
                    "play_count_user": 0,
                    "skip_count_recent": 0,
                    "skip_count_user": 0,
                    "has_been_played": False,
                    **keep.get("stats", {}),
                },
            }
        )
        art = None
        if art_alloc is not None:
            from .cover import normalise

            raw = store.cover(t["path"])
            if raw:
                art, _ = normalise(raw)
                item["artwork_cache_id"] = art_alloc()
                item["artwork_checksum"] = len(art) + 1
        assets[str(pid)] = {"audio": (t["path"], permanent_path(taken_paths)), "art": art}
        if (data := store.kept(t["path"])) is not None:
            assets[str(pid)]["data"] = data
    return (
        ops,
        assets,
        {
            "album_pid": album_pid,
            "artist_pid": artist_pid,
            "album": album,
            "album_artist": aa,
            "reused_album_artist": bool(existing_aa),
        },
    )


def mac_time(seconds: float | None) -> datetime.datetime | None:
    return datetime.datetime(2001, 1, 1) + datetime.timedelta(seconds=float(seconds)) if seconds else None


def find_items(
    dbdir: Path,
    album: str | None = None,
    album_artist: str | None = None,
    track: int | None = None,
    title_like: str | None = None,
) -> list[IpodRow]:
    """iPod tracks by album / album artist / track number / title (SQL LIKE, case-insensitive)."""
    c, tmp = open_copy(dbdir)
    try:
        q = """select i.item_pid, s.sync_id, e.title, ia.item_artist, a.album, a.album_pid, aa.album_artist,
                      i.track_number, e.total_time_ms, e.file_size, b.path || '/' || e.location, i.date_added,
                      e.track_count, st.play_count_user, st.play_count_recent, st.skip_count_user,
                      st.skip_count_recent, st.has_been_played,
                      (select bt.available_artwork_token from best_artwork_token bt
                         where bt.entity_pid=i.item_pid and bt.entity_type=0)
               from item i join item_extra e using(item_pid) join item_store s using(item_pid)
               join album a on a.album_pid=i.album_pid
               left join album_artist aa on aa.album_artist_pid=a.album_artist_pid
               left join item_artist ia on ia.item_artist_pid=i.item_artist_pid
               left join base_location b on b.base_location_id=i.base_location_id
               left join item_stats st using(item_pid) where 1=1"""
        args: list[str | int] = []
        if album is not None:
            q += " and a.album = ?"
            args.append(album)
        if album_artist is not None:
            q += " and aa.album_artist = ?"
            args.append(album_artist)
        if track is not None:
            q += " and i.track_number = ?"
            args.append(track)
        if title_like is not None:
            q += " and lower(e.title) like lower(?)"
            args.append(title_like)
        keys = (
            "item_pid",
            "sync_id",
            "title",
            "artist",
            "album",
            "album_pid",
            "album_artist",
            "track",
            "total_time_ms",
            "file_size",
            "path",
            "date_added",
            "track_count",
            "play_count_user",
            "play_count_recent",
            "skip_count_user",
            "skip_count_recent",
            "has_been_played",
            "art_token",
        )
        rows = c.execute(q + " order by a.album, i.track_number", args)
        return [cast(IpodRow, dict(zip(keys, r, strict=True))) for r in rows]  # the columns above, by name
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)


def check_album(dbdir: Path, album_name: str) -> dict[str, object]:
    c, tmp = open_copy(dbdir)
    try:
        rows = c.execute(
            """select e.title, i.album_pid, ia.item_artist, i.track_number, p.duration, e.total_time_ms,
                 b.path || '/' || e.location, s.sync_id
                 from item i join item_extra e using(item_pid) join item_store s using(item_pid)
                 join album a on a.album_pid=i.album_pid
                 left join item_artist ia on ia.item_artist_pid=i.item_artist_pid
                 left join item_playback p using(item_pid)
                 left join base_location b on b.base_location_id=i.base_location_id
                 where a.album = ? order by i.track_number""",
            (album_name,),
        ).fetchall()
        aa = c.execute(
            """select distinct aa.album_artist from album a
                 join album_artist aa on aa.album_artist_pid=a.album_artist_pid
                 join item i on i.album_pid=a.album_pid where a.album=?""",
            (album_name,),
        ).fetchall()
        return {
            "tracks": len(rows),
            "albums": len({r[1] for r in rows}),
            "album_artists": [r[0] for r in aa],
            "rows": [
                dict(
                    zip(
                        ("title", "album_pid", "artist", "track", "duration", "total_time_ms", "path", "sync_id"),
                        r,
                        strict=True,
                    )
                )
                for r in rows
            ],
        }
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)
