"""send: put an album folder on the iPod: a new album, or the changes to one already there (new, replaced, removed
or updated songs), or the album rebuilt as one when it is split on the iPod. params {"folder": path, "files": names
(a selection), "genre", "remove_missing", "rebuild", "auto"}.

The folder is prepared before the session opens (the catalogue and lyrics checks, the tag cleaning); in the session
it is planned against the session's fresh backup, sent, read back and checked track by track, and on a PASS the
cleaned tags are written back to the folder.

An import (params "auto": true, from a drop or Import with "Import without review" on, or a script) is a send that
nobody has reviewed: once planned, jobs.concerns says whether anything needs the owner. If nothing does, it goes on
as any send. If something does, nothing is sent: the verdict is REVIEW and the result holds what the review sheet
shows (its "review"), so the owner can look and send it from there."""

import asyncio
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import cast

from ... import config, jobs, syncplan
from ...core import albumfolders, cover, plan
from ...core.atcsync import SyncError
from ...core.models import (
    AlbumPlan,
    Asset,
    Carry,
    Concern,
    IpodDb,
    IpodRow,
    Operation,
    PlanAction,
    RenamedFrom,
    SendTrack,
    WriteBackResult,
)
from ...core.trackfiles import TrackFiles
from ...devices import main, rules, store
from ...devices.session import Ipod
from .. import album, concerns
from ..pipeline import Check, DeviceJob, Ops, snapshot


def _took(k: str, t: IpodRow, r: SendTrack) -> bool:
    """Whether field k of an in-place update shows on the iPod's track t, from the cleaned copy r."""
    if k == "cover":
        return bool(t.get("art_token"))
    if k == "track":
        return t["track"] == r["track"]
    return syncplan.same_value(k, t.get(k), r.get(k))


class Send(DeviceJob):
    folder: Path  # the album folder dropped
    work: Path  # the cleaned copies
    files: TrackFiles  # the album's MP3s, each read once (album.check)
    genre: album.LibraryGenre
    src: Path  # what the checks read: the folder, or a selection's staging copy
    prep: album.Prepared | None  # None until the session's fresh backup supplies a genre (see prepare)
    ip_rows: list[IpodRow]  # the album on the iPod, before
    pl: AlbumPlan
    rebuild: bool
    alloc: Callable[[], int]
    by_path: dict[str, SendTrack]
    expect_gone: set[int]  # sync ids the session removes
    kinds: dict[str, int]  # operation -> how many sent
    problems: list[str]
    wb: list[WriteBackResult] | None  # the write-back's report
    wb_skipped: str  # why the write-back was skipped (the folder is kept, album.kept_skip), "" when it wasn't

    def prepare(self) -> None:
        self.folder = Path(self.job.params["folder"])
        if not self.folder.is_dir():
            raise SyncError(f"not a folder: {self.folder}")
        self.work = config.WORK / f"send_{self.job.uid}"
        self.genre = album.LibraryGenre(self.job)
        self.files = TrackFiles(keep=config.keep_bytes())
        self.src = album.selection(self.job, self.folder, self.files)
        try:
            self.prep = album.check(self.job, self.src, self.work, self.genre.ask, self.genre.say, self.files)
        except ValueError:  # the cleaner refused the album: with no genre from the backup, it may lack one
            if not self.genre.asked:
                raise
            self.prep = None  # checked again in the session, with the genre from its fresh backup

    async def _lost(self, ip: Ipod) -> set[int]:
        """Sync ids of the album's songs on the iPod with no audio file: none recorded (an interrupted sync, a store
        purchase never downloaded), or one recorded that the iPod doesn't have."""
        out = set()
        for r in self.ip_rows:
            p = r.get("path") or ""
            if not p.strip("/") or p.endswith("/") or not await ip.afc.exists(p):
                out.add(r["sync_id"])
        return out

    async def plan(self, ip: Ipod) -> Ops | dict[str, object]:
        job = self.job
        if not self.genre.holds(ip.bdir) or self.prep is None:
            fresh = partial(jobs.library_genre, ip.bdir)
            # checked again from the files on disk, off the event loop
            self.files = TrackFiles(keep=config.keep_bytes())
            self.prep = await asyncio.to_thread(
                album.check, job, self.src, self.work, fresh, self.genre.say_again, self.files
            )
        update_only = job.params.get("update_only") is True  # never adds an album, never removes a song
        remove = bool(job.params.get("remove_missing", False)) and not update_only
        self.ip_rows, self.pl = album.plan_against(job, self.prep, ip.bdir, remove)
        if lost := await self._lost(ip):  # songs there whose file is gone get it back (3 Dec 2026)
            self.say(f"{len(lost)} song(s) of this album on the iPod have lost their file: they are sent again")
            self.ip_rows, self.pl = album.plan_against(job, self.prep, ip.bdir, remove, lost=lost)
        pl = self.pl
        if update_only and pl["mode"] == "new":
            rep = self._prepared().rep
            self.say(f"'{rep['album']}' isn't on this iPod (by its name or an older one): an update never adds it")
            job.verdict = "PASS"
            return {"plan": pl, "ops": 0, "album": rep["album"], "album_artist": rep["album_artist"], "not_there": True}
        if job.params.get("auto") is True and (found := concerns.concerns(pl, self.prep.checks, self.prep.partial)):
            return self._stop_for_review(ip, found)
        self.rebuild = not pl.get("partial") and (
            bool(job.params.get("rebuild")) or (pl["mode"] == "update" and not pl["album_id"]) or "renamed_from" in pl
        )
        self.alloc = plan.art_id_allocator(ip.db, ip.artdb_next, state_file=store.dirs(ip.serial).state)
        self.by_path = {r["path"]: r for r in self.prep.rows}
        self.expect_gone = set()
        ops: list[Operation] = [plan.db_info_op(ip.db)]
        assets: dict[str, Asset] = {}
        if pl["mode"] == "new" or self.rebuild:
            self._plan_album(ip.db, ops, assets)
        else:
            self._plan_changes(ip.db, ops, assets)
        if len(ops) == 1:
            self.say("nothing to change: the iPod already matches the folder")
            job.verdict = "PASS"
            await snapshot(self.manager, ip.bdir, ip)
            await self.finish(ip)  # the iPod has the cleaned tags: the folder gets them too
            rep = self._prepared().rep
            return {
                "plan": pl,
                "ops": 0,
                "album": rep["album"],
                "album_artist": rep["album_artist"],
                "write_back": self.wb,
                "write_back_skipped": self.wb_skipped,
                "match": self._prepared().checks.get("match"),
                # what each plugin's checks kept (no flags: nothing is sent, so nothing waits on this send)
                "checks": {"extra": self._prepared().checks.get("extra")},
            }
        for a in assets.values():
            if (audio := a.get("audio")) and await ip.afc.exists(audio[1]):
                raise SyncError(f"permanent path already exists: {audio[1]}")
        self._say_sending(ops, assets)
        return Ops(ops, assets)

    def _stop_for_review(self, ip: Ipod, found: list[Concern]) -> dict[str, object]:
        """An import with something the owner should see: nothing is sent, and the import waits for the owner (the
        verdict REVIEW) with what the review sheet shows, planned against this session's fresh backup."""
        prep = self._prepared()
        self.job.verdict = "REVIEW"
        why = "; ".join(c["reason"] for c in found[:4]) + (f"; and {len(found) - 4} more" if len(found) > 4 else "")
        self.say(f"not sent: this import needs you ({why})")
        return {
            "plan": self.pl,
            "ops": 0,
            "album": prep.rep["album"],
            "album_artist": prep.rep["album_artist"],
            "concerns": found,
            "match": prep.checks.get("match"),
            "review": album.review(self.job, prep, self.pl, self.folder, ip.bdir.name, found),
            "checks": {k: prep.checks.get(k) for k in ("flags", "notes", "extra")},  # extra: each plugin's own
        }

    def _prepared(self) -> album.Prepared:
        """The album as prepared: plan() has made sure of it (prepare leaves None only for plan to check again)."""
        return cast(album.Prepared, self.prep)

    def _plan_album(self, db: IpodDb, ops: list[Operation], assets: dict[str, Asset]) -> None:
        """The whole album, as a new one: either it isn't on the iPod yet, or it is rebuilt there as one album."""
        rep, ip_rows = self._prepared().rep, self.ip_rows
        carry: dict[str, Carry] = {}
        if self.rebuild and (old := self.pl.get("renamed_from")):
            self._plan_rename(db, old, ops, carry)
        elif self.rebuild:
            self.say(
                f"rebuilding '{rep['album']}' as ONE album ({len(ip_rows)} tracks on the iPod"
                + (", currently split" if not self.pl["album_id"] else "")
                + "); dates added and plays are kept"
            )
            old_by_n: dict[int | None, IpodRow] = {}
            for t in ip_rows:
                old_by_n.setdefault(t["track"], t)
            for r in self._prepared().rows:
                o = old_by_n.get(r["track"])
                if o:
                    carry[r["path"]] = jobs._carry(o)
            ops += plan.plan_deletes(db, ip_rows)[1:]
            self.expect_gone = {t["sync_id"] for t in ip_rows}
        elif any(a[1] == rep["album"] and a[2] == rep["album_artist"] and a[4] > 0 for a in db["albums"]):
            if not self.ip_rows:  # only songs no computer synced hold that name: the iPod's own store purchase
                raise SyncError(
                    f"'{rep['album']}' is already on the iPod as a store purchase the iPod added itself, which no "
                    "computer can change: delete it on the iPod and hide it in your Apple account's purchases, "
                    "then send this folder again"
                )
            raise SyncError(f"'{rep['album']}' is already on the iPod")
        ins, a2, _meta = plan.plan_inserts(
            db, self._prepared().rows, art_alloc=self.alloc, carry=carry, store=self.files
        )
        ops += ins[1:]
        assets.update(a2)

    def _plan_rename(self, db: IpodDb, old: RenamedFrom, ops: list[Operation], carry: dict[str, Carry]) -> None:
        """An album renamed since the iPod got it: its songs there go, and come back under the new name, each keeping
        the date it was added and its plays (the iPod takes no new album name in place). Only the songs the folder
        has go, and those the plan removes; any other song of the old album stays as it is."""
        acts, by_id = self.pl["actions"], {t["sync_id"]: t for t in self.ip_rows}
        paired = [a for a in acts if "ipod_id" in a and "path" in a]
        gone = [by_id[a["ipod_id"]] for a in acts if "ipod_id" in a and a["action"] != "keep"]
        self.say(
            f"renaming '{old['album']}' to '{self._prepared().rep['album']}' on the iPod ({len(paired)} songs); "
            "dates added and plays are kept"
        )
        for a in paired:
            carry[a["path"]] = jobs._carry(by_id[a["ipod_id"]])
        ops += plan.plan_deletes(db, gone)[1:]
        self.expect_gone = {t["sync_id"] for t in gone}

    def _plan_changes(self, db: IpodDb, ops: list[Operation], assets: dict[str, Asset]) -> None:
        """The changes to the album already on the iPod: deletes, new and replaced songs, then in-place updates."""
        acts = self.pl["actions"]
        old = {t["sync_id"]: t for t in self.ip_rows}
        dels = [a for a in acts if a["action"] in ("replace", "remove")]
        if dels:
            ops += plan.plan_deletes(db, [old[a["ipod_id"]] for a in dels])[1:]
            self.expect_gone = {a["ipod_id"] for a in dels}
        self._plan_inserts(db, acts, old, ops, assets)
        ops += [self._update_op(a, assets) for a in acts if a["action"] == "update"]

    def _plan_inserts(
        self,
        db: IpodDb,
        acts: list[PlanAction],
        old: Mapping[int, IpodRow],
        ops: list[Operation],
        assets: dict[str, Asset],
    ) -> None:
        """New and replaced songs, into the album already on the iPod (a replaced song keeps its date and plays)."""
        new_rows = [self.by_path[a["path"]] for a in acts if a["action"] in ("add", "replace")]
        if not new_rows:
            return
        carry = {a["path"]: jobs._carry(old[a["ipod_id"]]) for a in acts if a["action"] == "replace"}
        tc = max((t["track_count"] or 0) for t in self.ip_rows) if self.ip_rows else 0
        ins, a2, _ = plan.plan_inserts(
            db,
            new_rows,
            art_alloc=self.alloc,
            album_pid=self.pl["album_id"],
            track_count=tc,
            carry=carry,
            store=self.files,
        )
        ops += ins[1:]
        assets.update(a2)

    def _update_op(self, a: PlanAction, assets: dict[str, Asset]) -> Operation:
        """One in-place update: the fields the plan found changed, from the cleaned copy (a new cover is sent)."""
        r, f = self.by_path[a["path"]], a["fields"]
        item: dict[str, object] = {}
        if "title" in f:
            item.update(title=r["title"], sort_name=r["sort_title"] or r["title"])
        if "artist" in f:
            item.update(artist=r["artist"], sort_artist=r["sort_artist"] or r["artist"])
        item.update({k: r[k] for k in ("genre", "year", "bpm") if k in f})
        if "track" in f:
            item["track_number"] = r["track"]
        if "content_rating" in f:
            item["content_rating"] = r["content_rating"]
        if f.get("cover"):
            art = cast(bytes, self.files.cover(r["path"]))  # planned only for a copy with a cover
            jpg, _ = cover.normalise(art)
            item.update(artwork_cache_id=self.alloc(), artwork_checksum=len(jpg) + 1)
            assets[str(a["ipod_id"])] = {"audio": None, "art": jpg}
        return {"operation": "update_track", "pid": int(a["ipod_id"]), "item": item}

    def _say_sending(self, ops: list[Operation], assets: dict[str, Asset]) -> None:
        self.kinds = {}
        for o in ops[1:]:
            self.kinds[o["operation"]] = self.kinds.get(o["operation"], 0) + 1
        audio = [self.files.size(x[0]) for a in assets.values() if (x := a.get("audio"))]
        self.say(f"sending: {self.kinds} ({sum(audio) // 1048576} MB of audio)")

    def read_back(self, d: Path) -> tuple[list[IpodRow], list[int]]:
        rep = self._prepared().rep
        after = syncplan.ipod_album(d, rep["album"], rep["album_artist"])
        on_ipod = {t["sync_id"] for t in plan.find_items(d)}
        return after, [s for s in self.expect_gone if s in on_ipod]

    async def verify(self, ip: Ipod, back: tuple[list[IpodRow], list[int]]) -> Check:
        after, leftover = back
        albums = len({t["album_pid"] for t in after})
        problems = [f"{albums} albums"] if albums != 1 else []
        problems += self._track_problems(after)
        if leftover:
            problems.append(f"{len(leftover)} old track(s) still listed")
        if self.pl["mode"] == "update" and not self.rebuild:  # every in-place fix must have taken
            problems += self._update_problems(after)
        self.problems = problems
        return Check(
            f"on the iPod: '{self._prepared().rep['album']}' {len(after)} tracks in {albums} album(s); "
            f"covers {sum(1 for t in after if t['art_token'])}/{len(after)}",
            problems=problems,
        )

    def _track_problems(self, after: list[IpodRow]) -> list[str]:
        """Each song of the folder is on the iPod once, with its title, and with a cover if it has one."""
        got: dict[int | None, list[IpodRow]] = {}
        problems: list[str] = []
        for t in after:
            got.setdefault(t["track"], []).append(t)
        for n, r in {r["track"]: r for r in self._prepared().rows}.items():
            g = got.get(n, [])
            if len(g) != 1:
                problems.append(f"#{n}: {len(g)} tracks")
                continue
            if g[0]["title"] != r["title"]:
                problems.append(f"#{n}: title {g[0]['title']!r}")
            if r["has_cover"] and not g[0]["art_token"]:
                problems.append(f"#{n}: no cover")
        return problems

    def _update_problems(self, after: list[IpodRow]) -> list[str]:
        by_id, problems = {t["sync_id"]: t for t in after}, []
        for a in self.pl["actions"]:
            if a["action"] != "update":
                continue
            t, r = by_id.get(a["ipod_id"]), self.by_path[a["path"]]
            if not t:
                problems.append(f"#{a['n']}: updated track missing")
                continue
            problems += [f"#{a['n']}: {k} did not update" for k in a["fields"] if not _took(k, t, r)]
        return problems

    async def finish(self, ip: Ipod) -> None:
        self.wb, self.wb_skipped = None, ""
        prep = self._prepared()
        if self.job.verdict == "PASS" and prep.rules.get("write_back_to_source", True):
            self.wb_skipped = album.kept_skip(self.job, self.folder)
        if self.job.verdict == "PASS" and prep.rules.get("write_back_to_source", True) and not self.wb_skipped:
            self.wb = await asyncio.to_thread(  # the whole album's files: off the event loop
                album.write_back,
                self.job,
                self.work,
                self.folder,
                prep.places or prep.names,  # an album in disc folders: each song where it is (14 Dec 2026)
                "the files and send",
                self.files,
                prep.targets,
            )

    def after(self) -> dict[str, object]:
        """A finished album's folder is handed to the plugins that act on a sent folder (Plugin.after_send: Auto-import
        files it into the done folder, when Settings say so), and what they add is the send's result; a keep send
        records the album as kept on its iPod (devices/rules.py)."""
        if self.job.verdict not in ("PASS", "CHECK"):  # stopped for review: the owner has it in hand
            return {}
        if self.job.params.get("keep") and self.job.verdict == "PASS":
            a = albumfolders.summary(self.folder)
            if a is not None:
                rules.record(self.job.udid, a)
        from ... import plugins  # not at the top: the plugins import the jobs

        sent = plugins.SentAlbum(
            self.job,
            self.manager,
            self.folder,
            getattr(self, "wb", None),
            tuple(self._flagged()),
            main=self.job.udid == main.main()[0] or self.manager.fake,
        )
        return plugins.after_send(sent)

    def _flagged(self) -> list[str]:
        """The songs this send's checks flagged as maybe explicit (Apple's catalogue or the lyrics screen), by the
        names they have in the folder now (the write-back may have renamed them): filing waits for each to be
        settled while the explicit scan is on (Auto-import's filing, pomona/plugins/auto_import/filing.py)."""
        prep = getattr(self, "prep", None)
        if prep is None:
            return []
        flagged = concerns.flagged_songs(prep.checks)
        out = []
        for r in prep.rows:
            if r["track"] in flagged:
                # the cleaned copy's name, which the write-back gives the source (in its disc folder for one there)
                out.append(prep.in_folder(Path(r["path"]).name, self.folder))
        return out

    def result(self) -> dict[str, object]:
        return {
            "plan": self.pl,
            "ops": self.kinds,
            "session": self.session,
            "problems": self.problems,
            "write_back": self.wb,
            "write_back_skipped": self.wb_skipped,
            "tag_report": self._prepared().rep,
            "checks": {k: self._prepared().checks.get(k) for k in ("flags", "notes", "extra")},
            "match": self._prepared().checks.get("match"),  # who matched the album, when a plugin was asked
        }
