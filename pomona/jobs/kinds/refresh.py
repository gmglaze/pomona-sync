"""refresh: read an iPod's library into the snapshot the window shows. A plain read, so no backup is taken and
nothing is sent; the database stamp it keeps lets the idle check tell later whether the library changed. Once read,
an iPod whose keep rules say auto gets a keep job (devices/rules.py), so what it should hold is sent as it connects.

Each read also looks at the iPod's health (devices/health.py): its music folders are listed, so a song whose file
is gone is found; with "Import without review" on, an album with such songs whose folder Pomona knows is sent
again by itself, which gives those songs their files back (3 Dec 2026)."""

import logging
import time
from pathlib import PureWindowsPath as PurePath  # the folders are the PC's

from ... import config, jobs
from ...devices import health, main, rules
from ...devices.session import Ipod
from ..pipeline import DeviceJob, db_stamp, snapshot
from . import remove

log = logging.getLogger(__name__)


class Refresh(DeviceJob):
    backup = False

    async def plan(self, ip: Ipod) -> dict[str, object]:
        st = await snapshot(self.manager, ip.bdir, ip)
        self.say(
            f"library: {st['songs']} songs in {st['albums']} albums; {st['missing_art']} without a cover; "
            f"{st['empty_album_records']} empty album records"
        )
        self.job.verdict = "PASS"
        self.manager.stamps[ip.serial] = await db_stamp(ip.afc)
        return {"stats": st, "health": await self._health(ip)}

    async def _health(self, ip: Ipod) -> dict[str, int]:
        """List the music folders and say what can't play (the window reads the rest: devices/health.py)."""
        songs = (self.manager.library_of(ip.serial) or {}).get("songs") or []
        try:
            files = await health.music_files(ip.afc)
        except Exception as e:  # noqa: BLE001 - a listing that fails leaves the last one; the read itself stands
            self.say(f"health: the music folders weren't listed ({type(e).__name__}: {e})")
            return {}
        h = health.record(ip.serial, songs, files)
        found = health.problems(ip.serial, songs, h)
        lost = sum(len(g["songs"]) for g in found if g["kind"] == "lost")
        cloud = sum(len(g["songs"]) for g in found if g["kind"] == "cloud")
        if lost or cloud or h["spare"]:
            self.say(
                f"health: {lost} song(s) can't play (no audio file), {cloud} store purchase(s) never downloaded, "
                f"{h['spare']} file(s) in the music folders no song uses"
            )
        else:
            self.say(f"health: every song has its file ({len(files)} files in the music folders)")
        return {"lost": lost, "cloud": cloud, "spare": h["spare"]}

    def after(self) -> dict[str, object]:
        udid = self.job.udid
        if self.job.verdict != "PASS" or not udid or self.manager.fake:
            return {}
        out: dict[str, object] = {}
        if fixing := self._put_right(udid):
            out["put_right"] = fixing
        if gone := self._remove_converted(udid):
            out["store_removed"] = gone
        r = rules.load(udid)
        if not (r.keep and r.auto):
            return out
        if any(j.kind == "keep" and j.udid == udid and j.state in jobs.ACTIVE for j in self.manager.list_jobs()):
            return out
        self.manager.submit(jobs.Job("keep", f"Check what {main.label(udid)} keeps", {}, device=False, udid=udid))
        return {**out, "keep": True}

    def _remove_converted(self, udid: str) -> int:
        """With "Remove store purchases once their MP3 copy is on the iPod" on: remove the store songs a computer
        synced whose MP3 copy is on this iPod (health.converted), in one job, once a day at most for the same songs.
        The ones the iPod added itself can't be removed by a sync; the window says their copy is there."""
        if not config.settings().get("remove_converted_store"):
            return 0
        songs = (self.manager.library_of(udid) or {}).get("songs") or []
        tried_at = health.load(udid).get("tried") or {}
        now = time.time()
        ids = [
            str(s["id"])
            for s in health.converted(songs)
            if remove.SYNC_ID.fullmatch(str(s["id"]))
            and now - float(tried_at.get(f"store:{s['id']}") or 0) > health.RETRY_AFTER
        ]
        if not ids or any(
            j.kind == "remove" and j.udid == udid and j.state in jobs.ACTIVE for j in self.manager.list_jobs()
        ):
            return 0
        health.tried(udid, [f"store:{i}" for i in ids])
        n = len(ids)
        self.manager.submit(
            jobs.Job(
                "remove", f"Remove {n} store purchase{'s' if n > 1 else ''} with an MP3 copy", {"ids": ids}, udid=udid
            )
        )
        log.info("store purchases: %d with an MP3 copy removed by themselves from %s", n, main.label(udid))
        return n

    def _put_right(self, udid: str) -> list[str]:
        """With "Import without review" on: send again each album with songs that lost their file whose folder
        Pomona knows (from its imports), once a day at most. Store purchases never downloaded are left to the owner."""
        if not config.settings().get("import_without_review"):
            return []
        from ... import imports  # the History's records: imports reads jobs, so not at import time

        songs = (self.manager.library_of(udid) or {}).get("songs") or []
        found = health.problems(udid, songs)
        todo = health.due(udid, found, imports.folders(self.manager)) if found else []
        if not todo:
            return []
        health.tried(udid, [k for k, _ in todo])
        for _, folder in todo:
            self.manager.submit(
                jobs.Job("send", f"Send {PurePath(folder).name} again", {"folder": folder, "auto": True}, udid=udid)
            )
        log.info("health: %d album(s) sent again by themselves to %s", len(todo), main.label(udid))
        return [f for _, f in todo]
