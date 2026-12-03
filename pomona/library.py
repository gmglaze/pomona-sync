"""The iPod's library as the app sees it: a snapshot built from a pulled copy of its music database,
plus a disk cache of album covers read from the iPod on demand.

Ids (pids) are 64-bit and are sent to the UI as strings, since JavaScript numbers can't hold them."""

import asyncio
import collections
import concurrent.futures
import datetime
import json
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .core import afcread, plan
from .core.ipodsession import TimedAfc
from .core.models import LibrarySnapshot
from .devices import main as main_device
from .devices import store

log = logging.getLogger(__name__)

ART_BASES = ["iTunes_Control/iTunes/Artwork/Originals", "iTunes_Control/Artwork/Originals"]
_MAC = datetime.datetime(2001, 1, 1)


def _iso(mac_seconds: float | None) -> str | None:
    try:
        return (
            (_MAC + datetime.timedelta(seconds=float(mac_seconds))).isoformat(timespec="seconds") + "Z"
            if mac_seconds
            else None
        )
    except (ValueError, TypeError, OverflowError) as e:  # a date the iPod stores oddly is shown as none
        log.debug("unreadable date %r: %s", mac_seconds, e)
        return None


def build_snapshot(
    dbdir: Path, device: dict[str, object] | None = None, space: dict[str, int] | None = None
) -> LibrarySnapshot:
    c, tmp = plan.open_copy(Path(dbdir))
    try:
        rows = c.execute("""
            select s.sync_id, i.item_pid, e.title, ia.item_artist, a.album, a.album_pid, aa.album_artist, g.genre,
                   e.year, i.track_number, e.total_time_ms, e.file_size, i.date_added, st.play_count_user, e.bpm,
                   e.content_rating, bt.available_artwork_token, b.path || '/' || e.location, i.media_type,
                   st.date_played, i.disc_number, s.store_item_id
            from item i join item_extra e using(item_pid) join item_store s using(item_pid)
            left join album a on a.album_pid=i.album_pid
            left join album_artist aa on aa.album_artist_pid=a.album_artist_pid
            left join item_artist ia on ia.item_artist_pid=i.item_artist_pid left join genre g on g.genre_id=i.genre_id
            left join item_stats st using(item_pid) left join base_location b on b.base_location_id=i.base_location_id
            left join best_artwork_token bt on bt.entity_pid=i.item_pid and bt.entity_type=0""").fetchall()
        art = dict(
            c.execute(
                "select artwork_token, relative_path from artwork where relative_path is not null "
                "and artwork_source_type != 500"
            )
        )
        empty_albums = c.execute(
            "select count(*) from album a where not exists (select 1 from item i where i.album_pid=a.album_pid)"
        ).fetchone()[0]
        props = dict(c.execute("select key, value from _MLDatabaseProperties").fetchall())
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)
    songs, by_album = [], collections.defaultdict(list)
    for r in rows:
        tok = str(r[16]) if r[16] is not None else None
        s = {
            # the sync id names a song to the sync; one no computer synced has none (0), so its own id is the iPod's
            "id": str(r[0]) if r[0] else f"p{r[1]}",
            "pid": str(r[1]),
            "synced": bool(r[0]),
            "title": r[2] or "",
            "artist": r[3] or "",
            "album": r[4] or "",
            "album_id": str(r[5]) if r[5] is not None else "",
            "album_artist": r[6] or "",
            "genre": r[7] or "",
            "year": r[8] or None,
            "track": r[9] or 0,
            "ms": int(r[10] or 0),
            "size": int(r[11] or 0),
            "added": _iso(r[12]),
            "plays": int(r[13] or 0),
            "bpm": r[14] or None,
            "cr": int(r[15] or 0),
            "art": tok if tok and tok in art else None,
            "path": r[17],
            "kind": "music" if r[18] == 8 else str(r[18]),
            "played": _iso(r[19]),
            "disc": r[20] or 0,
            "store": bool(r[21]),  # bought from a store: with no file, a purchase never downloaded (devices/health)
        }
        want = plan.content_rating(s["title"])  # what the title says (EXPLICIT / CLEAN)
        s["explicit"] = s["cr"] == 1 or want == 1
        s["clean"] = not s["explicit"] and (s["cr"] == 2 or want == 2)
        s["flag"] = want if s["kind"] == "music" and want and want != s["cr"] else 0  # the iPod's flag needs setting
        songs.append(s)
        by_album[s["album_id"]].append(s)
    albums = []
    for aid, ts in by_album.items():
        ts.sort(key=lambda t: t["track"])
        nums = [(t["disc"] or 1, t["track"]) for t in ts if t["track"]]
        genres = collections.Counter(t["genre"] for t in ts if t["genre"])
        albums.append(
            {
                "id": aid,
                "album": ts[0]["album"],
                "album_artist": ts[0]["album_artist"],
                "tracks": len(ts),
                "ms": sum(t["ms"] for t in ts),
                "size": sum(t["size"] for t in ts),
                "year": max((t["year"] for t in ts if t["year"]), default=None),
                "genre": genres.most_common(1)[0][0] if genres else "",
                "added": max((t["added"] for t in ts if t["added"]), default=None),
                "art": next((t["art"] for t in ts if t["art"]), None),
                "missing_art": sum(1 for t in ts if not t["art"]),
                "duplicate_numbers": sorted({n[1] for n in nums if nums.count(n) > 1}),
                "discs": len({n[0] for n in nums}),
                "plays": sum(t["plays"] for t in ts),
                "explicit": any(t["explicit"] for t in ts),
                "dupes": _dupes(ts),
            }
        )
    albums.sort(key=lambda a: (a["album_artist"].casefold(), a["album"].casefold()))
    snap: LibrarySnapshot = {
        "taken": datetime.datetime.now().isoformat(timespec="seconds"),
        "device": device or {},
        "space": space or {},
        "anchor": str(props.get("MLSyncClientSyncAnchor", "")),
        "songs": songs,
        "albums": albums,
        "stats": {
            "songs": len(songs),
            "albums": len(albums),
            "empty_album_records": empty_albums,
            "explicit": sum(1 for s in songs if s["explicit"]),
            "flag_needed": sum(1 for s in songs if s["flag"]),
            "duplicate_copies": sum(len(a["dupes"]) for a in albums),
            "missing_art": sum(1 for s in songs if not s["art"]),
            "bytes": sum(s["size"] for s in songs),
        },
        "art_paths": {k: v for k, v in art.items()},
    }
    return snap


def _dupes(ts):
    """Exact second copies inside one album: same title, artist, length (within 1.5 s) and file size.
    Returns the ids to remove; the copy with the most plays (then the oldest) stays."""
    from .core.catalog import title_key

    groups = collections.defaultdict(list)
    for t in ts:
        groups[(title_key(t["title"]), title_key(t["artist"]), t["size"])].append(t)
    out = []
    for g in groups.values():
        if len(g) < 2:
            continue
        same = [x for x in g if abs(x["ms"] - g[0]["ms"]) <= 1500]
        if len(same) < 2:
            continue
        same.sort(key=lambda x: (-x["plays"], x["added"] or ""))
        out += [x["id"] for x in same[1:]]
    return out


def save_snapshot(snap: LibrarySnapshot, d: store.Dirs) -> None:
    """An iPod's library as last read, in its own folder (devices/store.py)."""
    f = d.snapshot / "library.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap), encoding="utf-8")
    tmp.replace(f)


def load_snapshot(d: store.Dirs) -> LibrarySnapshot | None:
    f = d.snapshot / "library.json"
    try:
        snap: LibrarySnapshot | None = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None  # as saved
    except (OSError, ValueError) as e:  # cut short or unreadable: shown as not read yet, and read again
        log.warning("%s can't be read (%s): the iPod's library is read again", f, e)
        return None
    return snap


class ArtFetcher:
    """Reads covers off an iPod into its own art folder (devices/<udid>/art/<token>.jpg), one persistent connection
    on its own thread, to the iPod last asked about. Paused while a device job runs."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="art").start()
        self.afc: Any = None  # the cover reader's file service (TimedAfc), opened on first use
        self.udid = ""  # the iPod the connection is to
        self.base = None
        self.missing: set[tuple[str, str]] = set()  # (udid, token): covers the iPod has no file for
        self.paused = threading.Event()
        self.lock = asyncio.Lock()

    @staticmethod
    def cached(token: str, udid: str) -> Path | None:
        f = store.dirs(udid).art / f"{re.sub(r'[^0-9A-Za-z_-]', '', token)}.jpg"
        return f if f.exists() else None

    def get(self, token: str, rel_path: str, udid: str, timeout: float = 12) -> Path | None:
        f = self.cached(token, udid)
        if f or not rel_path or (udid, token) in self.missing or self.paused.is_set():
            return f
        try:
            return asyncio.run_coroutine_threadsafe(self._fetch(token, rel_path, udid), self.loop).result(timeout)
        except (TimeoutError, concurrent.futures.CancelledError, RuntimeError) as e:  # slow, cancelled, loop closed
            log.debug("a cover was not read from the iPod: %s: %s", type(e).__name__, e)
            return None

    async def _connect(self, udid: str):
        from pymobiledevice3 import usbmux
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService

        dev = main_device.pick(main_device.reachable(await usbmux.list_devices()), udid)
        if dev is None:
            raise RuntimeError(f"{main_device.label(udid)} isn't connected")
        ld = await create_using_usbmux(serial=udid, autopair=False, connection_type=str(dev.connection_type))
        afc = AfcService(ld)
        await afc.__aenter__()
        self.afc, self.udid, self.base = TimedAfc(afc, 30.0), udid, None  # a cover read never holds the lock for good

    async def _fetch(self, token, rel, udid):
        async with self.lock:
            out = store.dirs(udid).art / f"{re.sub(r'[^0-9A-Za-z_-]', '', token)}.jpg"
            if self.afc is not None and self.udid != udid:  # covers of another iPod now
                old, self.afc = self.afc, None
                await self._close(old)
            for attempt in (1, 2):
                try:
                    if self.afc is None:
                        await self._connect(udid)
                    for base in ([self.base] if self.base else []) + [b for b in ART_BASES if b != self.base]:
                        p = f"{base}/{rel}"
                        if await self.afc.exists(p):
                            data = await afcread.read_file(self.afc, p)
                            self.base = base
                            out.write_bytes(_thumb(data))
                            return out
                    self.missing.add((udid, token))
                    return None
                except Exception as e:  # noqa: BLE001 - the device service fails in many ways; the connection is made again once
                    log.debug("reading a cover from the iPod (try %d of 2): %s: %s", attempt, type(e).__name__, e)
                    broken, self.afc = self.afc, None
                    await self._close(broken)
                    if attempt == 2:
                        return None

    def reset(self) -> None:
        """Let the connection go (every device job does this as it ends): closed on the reader's own loop, once any
        cover being read is done. It used to be dropped unclosed, leaving the iPod's file service open."""
        old, self.afc = self.afc, None
        if old is not None:
            asyncio.run_coroutine_threadsafe(self._close_when_idle(old), self.loop)

    async def _close_when_idle(self, afc) -> None:
        async with self.lock:
            await self._close(afc)

    @staticmethod
    async def _close(afc) -> None:
        if afc is None:
            return
        try:
            await afc.__aexit__(None, None, None)
        except Exception as e:  # noqa: BLE001 - closing a connection that already failed fails in many ways; it is gone either way
            log.debug("closing the cover reader's connection: %s: %s", type(e).__name__, e)


def _thumb(data: bytes, side: int = 360, quality: int = 85) -> bytes:
    import io

    from PIL import Image

    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((side, side), Image.Resampling.LANCZOS)
        b = io.BytesIO()
        im.save(b, "JPEG", quality=quality)
        return b.getvalue()
    except Exception as e:  # noqa: BLE001 - Pillow raises many kinds of error on a damaged image; it is served as it is
        log.debug("cover not made smaller: %s: %s", type(e).__name__, e)
        return data
