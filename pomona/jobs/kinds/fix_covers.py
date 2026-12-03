"""fix_covers: give cover-less songs a cover: the same song elsewhere on the iPod first, then Apple's art for the album
(or the single), never a remix's art for an original (titles must match exactly, remix text included). Apple is asked
only while both Settings switches allow it (the Apple catalogue, and Apple's cover when an album has none).
params {"images": {sync_id: image path}} sets (or replaces) covers from your own image files instead;
params {"ids": [sync_id, ...]} limits the search to those songs."""

import asyncio
import logging
import urllib.request
from collections.abc import Mapping
from pathlib import Path

from ... import config
from ...core import afcread, catalog, cover, plan
from ...core.atcsync import SyncError
from ...core.models import Asset, CatalogQuery, IpodRow, Operation
from ...devices import store
from ...devices.session import Ipod
from ..pipeline import Check, DeviceJob, Ops, query

log = logging.getLogger(__name__)

ARTWORK = ("iTunes_Control/iTunes/Artwork/Originals", "iTunes_Control/Artwork/Originals")


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": catalog.UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def _key(t: IpodRow) -> tuple[str, str]:
    return catalog.title_key(t["title"]), catalog.title_key(t["artist"])


def _seconds(t: IpodRow) -> float:
    return (t["total_time_ms"] or 0) / 1000


class FixCovers(DeviceJob):
    images: dict[str, str]  # sync id -> an image file of yours
    missing: list[IpodRow]  # the songs to give a cover
    before_art: dict[int, str | None]
    found: dict[int, bytes]  # sync id -> cover bytes
    why: dict[int, str]  # sync id -> where its cover came from
    ok: int

    async def plan(self, ip: Ipod) -> Ops | dict[str, object]:
        rows = plan.find_items(ip.bdir)
        self.images = {str(k): v for k, v in (self.job.params.get("images") or {}).items()}
        self.missing = self._missing(rows)
        if self.images and len(self.missing) != len(self.images):
            raise SyncError(f"{len(self.images) - len(self.missing)} of the songs are no longer on the iPod")
        self.before_art = {t["sync_id"]: t["art_token"] for t in self.missing}
        self.job.tracks = len(self.missing)
        self.found, self.why = {}, {}  # sync id -> cover bytes, and where they came from (in the order found)
        await self._from_files_and_ipod(ip, rows)
        if config.apple_covers():
            await self._from_apple(rows)
        elif any(t["sync_id"] not in self.found for t in self.missing):
            self.say("Apple's covers not looked up: switched off in Settings")
        for t in self.missing:
            self.say(
                f"  {t['album']} #{t['track'] or 0:02d} {t['title']}: "
                + (self.why.get(t["sync_id"]) or "no cover found (update it from its folder)")
            )
        if not self.found:
            self.job.verdict = "CHECK" if self.missing else "PASS"
            return {"fixed": 0, "missing": len(self.missing)}
        return self._ops(ip)

    def _missing(self, rows: list[IpodRow]) -> list[IpodRow]:
        """The songs to give a cover: those named in images, or else every song without one (of ids, if given).
        Sync id 0 is a song this computer didn't sync, which it can't address."""
        images = self.images
        want = set(images) or {str(i) for i in self.job.params.get("ids") or []}
        return [
            t
            for t in rows
            if t["sync_id"]
            and (
                str(t["sync_id"]) in images
                or (not images and not t["art_token"] and (not want or str(t["sync_id"]) in want))
            )
        ]

    async def _from_files_and_ipod(self, ip: Ipod, rows: list[IpodRow]) -> None:
        """Your own image files first, then the same song elsewhere on the iPod."""
        rel = dict(query(ip.bdir, "select artwork_token, relative_path from artwork where relative_path is not null"))
        donors: dict[tuple[str, str], list[IpodRow]] = {}
        for t in rows:
            if t["art_token"] and str(t["art_token"]) in {str(k) for k in rel}:
                donors.setdefault(_key(t), []).append(t)
        relk = {str(k): v for k, v in rel.items()}
        for t in self.missing:
            sid = t["sync_id"]
            if str(sid) in self.images:
                src = Path(self.images[str(sid)])
                self.found[sid] = await asyncio.to_thread(src.read_bytes)  # an image of any size: off the loop
                self.why[sid] = f"your image {src.name}"
                continue
            hit = await self._same_song(ip, t, donors.get(_key(t), []), relk)
            if hit:
                self.found[sid], self.why[sid] = hit

    async def _same_song(
        self, ip: Ipod, t: IpodRow, donors: list[IpodRow], relk: Mapping[str, str]
    ) -> tuple[bytes, str] | None:
        """The cover of the same song (title and artist) on another album, if the two are about as long."""
        for d in donors:
            if abs((d["total_time_ms"] or 0) - (t["total_time_ms"] or 0)) > 2500:
                continue
            for base in ARTWORK:
                p = f"{base}/{relk[str(d['art_token'])]}"
                if await ip.afc.exists(p):
                    return await afcread.read_file(ip.afc, p), f"same song in '{d['album']}'"
        return None

    async def _from_apple(self, rows: list[IpodRow]) -> None:
        """Apple's cover for each album that still has songs without one; failing that, each song's single."""
        by_album: dict[tuple[str, str | None], list[IpodRow]] = {}
        for t in self.missing:
            if t["sync_id"] not in self.found:
                by_album.setdefault((t["album"], t["album_artist"]), []).append(t)
        for (album, aa), ts in by_album.items():
            if await self._album_cover(rows, album, aa, ts):
                continue
            for t in ts:
                await self._single_cover(t)

    async def _album_cover(self, rows: list[IpodRow], album: str, aa: str | None, ts: list[IpodRow]) -> bool:
        allin = [x for x in rows if x["album"] == album and x["album_artist"] == aa]
        local: list[CatalogQuery] = [
            {"n": x["track"] or i + 1, "title": x["title"], "artist": x["artist"], "duration": _seconds(x)}
            for i, x in enumerate(allin)
        ]
        res = await asyncio.to_thread(catalog.lookup_album, aa or (ts[0]["artist"] or ""), album, local, config.CACHE)
        if not (res.get("ok") and (url := res["collection"].get("artwork600"))):
            return False
        try:
            data = await asyncio.to_thread(_fetch, url)
            for t in ts:
                self.found[t["sync_id"]] = data
                self.why[t["sync_id"]] = f"Apple's cover for '{res['collection']['name']}'"
            return True
        except catalog.FETCH_ERRORS as e:
            self.say(f"  could not fetch Apple's cover for '{album}' ({e})")
            log.debug("Apple's cover for %r: %s: %s", album, type(e).__name__, e)
            return False

    async def _single_cover(self, t: IpodRow) -> None:
        one: list[CatalogQuery] = [{"n": 1, "title": t["title"], "artist": t["artist"], "duration": _seconds(t)}]
        r1 = await asyncio.to_thread(catalog.lookup_tracks, one, config.CACHE)
        hit = (r1.get("tracks") or {}).get(1)
        if hit and (url := hit.get("artwork600")):
            try:
                self.found[t["sync_id"]] = await asyncio.to_thread(_fetch, url)
                self.why[t["sync_id"]] = f"Apple's cover for '{hit['album']}'"
            except catalog.FETCH_ERRORS as e:  # the song keeps no cover, as before; only this line says why
                log.warning("could not fetch Apple's cover for %r: %s: %s", t["title"], type(e).__name__, e)

    def _ops(self, ip: Ipod) -> Ops:
        alloc = plan.art_id_allocator(ip.db, ip.artdb_next, state_file=store.dirs(ip.serial).state)
        ops: list[Operation] = [plan.db_info_op(ip.db)]
        assets: dict[str, Asset] = {}
        for sid, data in self.found.items():
            jpg, _ = cover.normalise(data)
            ops.append(
                {
                    "operation": "update_track",
                    "pid": int(sid),
                    "item": {"artwork_cache_id": alloc(), "artwork_checksum": len(jpg) + 1},
                }
            )
            assets[str(sid)] = {"audio": None, "art": jpg}
        return Ops(ops, assets)

    def read_back(self, d: Path) -> dict[int, IpodRow]:
        return {t["sync_id"]: t for t in plan.find_items(d)}

    async def verify(self, ip: Ipod, after: Mapping[int, Mapping[str, object]]) -> Check:  # read_back's rows
        before = self.before_art
        self.ok = sum(
            1
            for sid in self.found
            if after.get(sid, {}).get("art_token") and (not before.get(sid) or after[sid]["art_token"] != before[sid])
        )
        found, missing = len(self.found), len(self.missing)
        return Check(f"covers added to {self.ok} of {found}; {missing - found} still without", self.ok == found)

    def result(self) -> dict[str, object]:
        return {"fixed": self.ok, "found": len(self.found), "missing": len(self.missing)}
