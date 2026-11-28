"""send: put an album folder on the iPod: a new album, or the changes to one already there (new, replaced, removed
or updated songs), or the album rebuilt as one when it is split on the iPod. params {"folder": path, "files": names
(a selection), "genre", "remove_missing", "rebuild"}.

The folder is prepared before the session opens (the catalogue and lyrics checks, the tag cleaning); in the session
it is planned against the session's fresh backup, sent, read back and checked track by track, and on a PASS the
cleaned tags are written back to the folder."""

from functools import partial
from pathlib import Path

from ... import config, jobs, syncplan
from ...core import cover, plan
from ...core.atcsync import SyncError
from .. import album
from ..pipeline import Check, DeviceJob, Ops, snapshot


def _took(k, t, r) -> bool:
    """Whether field k of an in-place update shows on the iPod's track t, from the cleaned copy r."""
    if k == "cover":
        return bool(t.get("art_token"))
    if k == "track":
        return t["track"] == r["track"]
    return syncplan.same_value(k, t.get(k), r.get(k))


class Send(DeviceJob):
    def prepare(self):
        self.folder = Path(self.job.params["folder"])
        if not self.folder.is_dir():
            raise SyncError(f"not a folder: {self.folder}")
        self.work = config.WORK / f"send_{self.job.uid}"
        self.genre = album.LibraryGenre(self.job)
        self.src = album.selection(self.job, self.folder)
        try:
            self.prep = album.check(self.job, self.src, self.work, self.genre.ask, self.genre.say)
        except ValueError:  # the cleaner refused the album: with no genre from the backup, it may lack one
            if not self.genre.asked:
                raise
            self.prep = None  # checked again in the session, with the genre from its fresh backup

    async def plan(self, ip):
        job = self.job
        if not self.genre.holds(ip.bdir) or self.prep is None:
            fresh = partial(jobs.library_genre, ip.bdir)
            self.prep = album.check(job, self.src, self.work, fresh, self.genre.say_again)
        self.ip_rows, self.pl = album.plan_against(job, self.prep, ip.bdir, job.params.get("remove_missing", False))
        pl = self.pl
        self.rebuild = not pl.get("partial") and (
            bool(job.params.get("rebuild")) or (pl["mode"] == "update" and not pl["album_id"])
        )
        self.alloc = plan.art_id_allocator(ip.db, ip.artdb_next, state_file=config.state_file())
        self.by_path = {r["path"]: r for r in self.prep.rows}
        self.expect_gone = set()
        ops, assets = [plan.db_info_op(ip.db)], {}
        if pl["mode"] == "new" or self.rebuild:
            self._plan_album(ip.db, ops, assets)
        else:
            self._plan_changes(ip.db, ops, assets)
        if len(ops) == 1:
            self.say("nothing to change: the iPod already matches the folder")
            job.verdict = "PASS"
            await snapshot(self.manager, ip.bdir, ip)
            return {"plan": pl, "ops": 0}
        for a in assets.values():
            if a.get("audio") and await ip.afc.exists(a["audio"][1]):
                raise SyncError(f"permanent path already exists: {a['audio'][1]}")
        self._say_sending(ops, assets)
        return Ops(ops, assets)

    def _plan_album(self, db, ops, assets):
        """The whole album, as a new one: either it isn't on the iPod yet, or it is rebuilt there as one album."""
        rep, ip_rows, carry = self.prep.rep, self.ip_rows, {}
        if self.rebuild:
            self.say(
                f"rebuilding '{rep['album']}' as ONE album ({len(ip_rows)} tracks on the iPod"
                + (", currently split" if not self.pl["album_id"] else "")
                + "); dates added and plays are kept"
            )
            old_by_n = {}
            for t in ip_rows:
                old_by_n.setdefault(t["track"], t)
            for r in self.prep.rows:
                o = old_by_n.get(r["track"])
                if o:
                    carry[r["path"]] = jobs._carry(o)
            ops += plan.plan_deletes(db, ip_rows)[1:]
            self.expect_gone = {t["sync_id"] for t in ip_rows}
        elif any(a[1] == rep["album"] and a[2] == rep["album_artist"] and a[4] > 0 for a in db["albums"]):
            raise SyncError(f"'{rep['album']}' is already on the iPod")
        ins, a2, _meta = plan.plan_inserts(db, self.prep.rows, art_alloc=self.alloc, carry=carry)
        ops += ins[1:]
        assets.update(a2)

    def _plan_changes(self, db, ops, assets):
        """The changes to the album already on the iPod: deletes, new and replaced songs, then in-place updates."""
        acts = self.pl["actions"]
        old = {t["sync_id"]: t for t in self.ip_rows}
        dels = [a for a in acts if a["action"] in ("replace", "remove")]
        if dels:
            ops += plan.plan_deletes(db, [old[a["ipod_id"]] for a in dels])[1:]
            self.expect_gone = {a["ipod_id"] for a in dels}
        self._plan_inserts(db, acts, old, ops, assets)
        ops += [self._update_op(a, assets) for a in acts if a["action"] == "update"]

    def _plan_inserts(self, db, acts, old, ops, assets):
        """New and replaced songs, into the album already on the iPod (a replaced song keeps its date and plays)."""
        new_rows = [self.by_path[a["path"]] for a in acts if a["action"] in ("add", "replace")]
        if not new_rows:
            return
        carry = {a["path"]: jobs._carry(old[a["ipod_id"]]) for a in acts if a["action"] == "replace"}
        tc = max((t["track_count"] or 0) for t in self.ip_rows) if self.ip_rows else 0
        ins, a2, _ = plan.plan_inserts(
            db, new_rows, art_alloc=self.alloc, album_pid=self.pl["album_id"], track_count=tc, carry=carry
        )
        ops += ins[1:]
        assets.update(a2)

    def _update_op(self, a, assets):
        """One in-place update: the fields the plan found changed, from the cleaned copy (a new cover is sent)."""
        r, item, f = self.by_path[a["path"]], {}, a["fields"]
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
            jpg, _ = cover.normalise(cover.front_cover(Path(r["path"]).read_bytes()))  # WP15: file I/O in the session
            item.update(artwork_cache_id=self.alloc(), artwork_checksum=len(jpg) + 1)
            assets[str(a["ipod_id"])] = {"audio": None, "art": jpg}
        return {"operation": "update_track", "pid": int(a["ipod_id"]), "item": item}

    def _say_sending(self, ops, assets):
        self.kinds = {}
        for o in ops[1:]:
            self.kinds[o["operation"]] = self.kinds.get(o["operation"], 0) + 1
        audio = [Path(a["audio"][0]).stat().st_size for a in assets.values() if a.get("audio")]  # WP15: file I/O
        self.say(f"sending: {self.kinds} ({sum(audio) // 1048576} MB of audio)")

    def read_back(self, d):
        rep = self.prep.rep
        after = syncplan.ipod_album(d, rep["album"], rep["album_artist"])
        on_ipod = {t["sync_id"] for t in plan.find_items(d)}
        return after, [s for s in self.expect_gone if s in on_ipod]

    async def verify(self, ip, back):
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
            f"on the iPod: '{self.prep.rep['album']}' {len(after)} tracks in {albums} album(s); "
            f"covers {sum(1 for t in after if t['art_token'])}/{len(after)}",
            problems=problems,
        )

    def _track_problems(self, after):
        """Each song of the folder is on the iPod once, with its title, and with a cover if it has one."""
        got, problems = {}, []
        for t in after:
            got.setdefault(t["track"], []).append(t)
        for n, r in {r["track"]: r for r in self.prep.rows}.items():
            g = got.get(n, [])
            if len(g) != 1:
                problems.append(f"#{n}: {len(g)} tracks")
                continue
            if g[0]["title"] != r["title"]:
                problems.append(f"#{n}: title {g[0]['title']!r}")
            if r["has_cover"] and not g[0]["art_token"]:
                problems.append(f"#{n}: no cover")
        return problems

    def _update_problems(self, after):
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

    async def finish(self, ip):
        self.wb = None
        if self.job.verdict == "PASS" and self.prep.rules.get("write_back_to_source", True):
            self.wb = album.write_back(self.job, self.work, self.folder, self.prep.names, "the files and send")

    def result(self):
        return {
            "plan": self.pl,
            "ops": self.kinds,
            "session": self.session,
            "problems": self.problems,
            "write_back": self.wb,
            "tag_report": self.prep.rep,
            "checks": {k: self.prep.checks.get(k) for k in ("flags", "notes")},
        }
