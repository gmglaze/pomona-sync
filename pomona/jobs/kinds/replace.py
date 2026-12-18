"""replace: put a new file in an iPod song's place (same album and slot), keeping its plays and date added unless
params["new_date"]. params {"file": path, "id": sync_id, "genre": optional}.

The new file's catalogue and lyrics checks run inside the session: its album, slot and fallback genre come from the
iPod's record of the song it replaces, which is only known once the session has backed up the database."""

import asyncio
import shutil
import tempfile
from pathlib import Path

from ... import config, jobs, plugins, syncplan
from ...core import albumcheck, plan, tagclean
from ...core.atcsync import SyncError
from ...core.models import CleanReport, FolderTrack, IpodRow, JSONObject
from ...core.trackfiles import TrackFiles
from ...devices import store
from ...devices.session import Ipod
from .. import album
from ..album import kept_skip, write_back
from ..pipeline import Check, DeviceJob, Ops


class Replace(DeviceJob):
    new: Path  # the new file
    tid: str  # the sync id of the song it replaces
    old: IpodRow
    album_rows: list[IpodRow]
    r: FolderTrack  # the new file's cleaned copy
    stage: Path
    work: Path
    rules: JSONObject
    rep: CleanReport
    files: TrackFiles  # the new file and its cleaned copy, each read once
    wb_skipped: str  # why the write-back was skipped (the folder is kept), "" when it wasn't

    def prepare(self) -> None:
        self.new, self.tid = Path(self.job.params["file"]), str(self.job.params["id"])
        self.files = TrackFiles(keep=config.keep_bytes())
        if not self.new.is_file():
            raise SyncError(f"not a file: {self.new}")

    async def plan(self, ip: Ipod) -> Ops:
        allrows = plan.find_items(ip.bdir)
        old = next((t for t in allrows if str(t["sync_id"]) == self.tid), None)
        if not old:
            raise SyncError("that track is no longer on the iPod")
        self.old = old
        self.album_rows = [t for t in allrows if t["album_pid"] == old["album_pid"]]
        rows = await asyncio.to_thread(self._clean, ip.bdir, old)  # the checks and the cleaner: off the event loop
        self.r = r = rows[0]
        self.say(
            f"  out: {old['album']} #{old['track']:02d} {old['title']} "
            f"({jobs._mmss(old['total_time_ms'])}, {old['play_count_user'] or 0} plays)"
        )
        self.say(
            f"  in:  #{r['track']:02d} {r['title']} - {r['artist']} "
            f"({jobs._mmss(r['total_time_ms'])}, {r['bit_rate']} kbps)"
        )
        carry = {} if self.job.params.get("new_date") else {r["path"]: jobs._carry(old)}
        alloc = plan.art_id_allocator(ip.db, ip.artdb_next, state_file=store.dirs(ip.serial).state)
        ins, assets, _ = plan.plan_inserts(
            ip.db,
            rows,
            art_alloc=alloc,
            album_pid=old["album_pid"],
            track_count=old["track_count"] or 0,
            carry=carry,
            store=self.files,
        )
        return Ops(plan.plan_deletes(ip.db, [old]) + ins[1:], assets)

    def _clean(self, dbdir: Path, old: IpodRow) -> list[FolderTrack]:
        """A copy of the new file, checked and tagged for the old one's album and slot; returns its row."""
        self.stage = stage = Path(tempfile.mkdtemp(prefix="pomona_new_"))
        self.job.temp_paths.append(stage)
        self.files.copy(self.new, stage / self.new.name)
        self.work = config.WORK / f"replace_{self.job.uid}"
        self.rules = config.rules()
        opts, _checks = albumcheck.decide(
            stage,
            self.rules,
            genre_arg=self.job.params.get("genre"),
            library_genre=lambda a: jobs.library_genre(dbdir, a),
            cache_dir=config.CACHE,
            log=self.job.say,
            store=self.files,
            policy=lambda _aa: plugins.album_policy(self.new.parent, old["album_artist"]),  # the album it goes into
            contributors=album.contributors(),
        )
        opts.update({"album": old["album"], "album_artist": old["album_artist"], "track_override": old["track"]})
        if not opts.get("genre"):  # fall back to the album's own genre on the iPod
            lg = syncplan.ipod_album(dbdir, old["album"], old["album_artist"])
            gs = [g for t in lg if (g := t.get("genre"))]
            if gs:
                opts["genre"] = max(set(gs), key=gs.count)
        if self.work.exists():
            shutil.rmtree(self.work)
        self.rep = tagclean.clean_album(stage, self.work, opts, self.files)
        return plan.read_album_folder(self.work, self.files)

    def read_back(self, d: Path) -> list[IpodRow]:
        return [t for t in plan.find_items(d) if t["album_pid"] == self.old["album_pid"]]

    async def verify(self, ip: Ipod, after: list[IpodRow]) -> Check:
        old = self.old
        now = [t for t in after if t["track"] == old["track"]]
        ok = (
            len(now) == 1
            and now[0]["title"] == self.r["title"]
            and str(now[0]["sync_id"]) != self.tid
            and len(after) == len(self.album_rows)
        )
        return Check(
            f"on the iPod: #{old['track']:02d} is now '{now[0]['title'] if now else 'MISSING'}' "
            f"({'cover' if now and now[0]['art_token'] else 'no cover'})",
            ok,
        )

    async def finish(self, ip: Ipod) -> None:
        self.wb_skipped = ""
        if self.job.verdict == "PASS" and self.rules.get("write_back_to_source", True):
            self.wb_skipped = kept_skip(self.job, self.new.parent)
        if self.job.verdict == "PASS" and self.rules.get("write_back_to_source", True) and not self.wb_skipped:
            names = {t["out_file"]: t["file"] for t in self.rep["tracks"]}
            await asyncio.to_thread(
                write_back, self.job, self.work, self.new.parent, names, "the file and replace", self.files
            )
        shutil.rmtree(self.stage, ignore_errors=True)

    def result(self) -> dict[str, object]:
        return {"tag_report": self.rep, "write_back_skipped": getattr(self, "wb_skipped", "")}
