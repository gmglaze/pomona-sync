"""flag_explicit: set the iPod's own explicit / clean flag (the Music app's E badge) from the EXPLICIT / CLEAN title
markers. params {"ids": [sync_id, ...]} limits it to those songs."""

from ...core import plan
from ..pipeline import Check, DeviceJob, Ops, query


def _wrong(dbdir) -> list:
    """(sync id, title, the flag its title's marker asks for) for each song whose flag on the iPod is wrong."""
    rows = query(
        dbdir,
        """select s.sync_id, e.title, e.content_rating from item i join item_extra e using(item_pid)
           join item_store s using(item_pid) where i.media_type = 8""",
    )
    return [
        (sid, t, plan.content_rating(t))
        for sid, t, cr in rows
        if plan.content_rating(t) and plan.content_rating(t) != (cr or 0)
    ]


class FlagExplicit(DeviceJob):
    async def plan(self, ip):
        wrong = _wrong(ip.bdir)
        todo = [x for x in wrong if x[0]]  # sync id 0: a song this computer didn't sync, which it can't address
        if len(todo) < len(wrong):
            self.say(f"{len(wrong) - len(todo)} songs this computer didn't sync are left alone")
        self.job.tracks = len(todo)
        if self.job.params.get("ids"):
            todo = [x for x in todo if str(x[0]) in {str(i) for i in self.job.params["ids"]}]
        if not todo:
            self.say("every EXPLICIT / CLEAN song is already flagged on the iPod")
            self.job.verdict = "PASS"
            return {"flagged": 0}
        self.say(
            f"flagging {sum(1 for x in todo if x[2] == 1)} explicit and "
            f"{sum(1 for x in todo if x[2] == 2)} clean songs on the iPod"
        )
        self.todo = todo
        return Ops(
            [plan.db_info_op(ip.db)]
            + [{"operation": "update_track", "pid": int(sid), "item": {"content_rating": cr}} for sid, _, cr in todo]
        )

    def read_back(self, d):
        return dict(query(d, "select s.sync_id, e.content_rating from item_extra e join item_store s using(item_pid)"))

    async def verify(self, ip, after):
        self.ok = sum(1 for sid, _, cr in self.todo if after.get(sid) == cr)
        return Check(f"flag set on {self.ok} of {len(self.todo)} songs", self.ok == len(self.todo))

    def result(self):
        return {"flagged": self.ok, "of": len(self.todo)}
