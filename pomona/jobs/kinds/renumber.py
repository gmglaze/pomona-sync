"""renumber: set track numbers in place (no audio re-sent). params {"numbers": {sync_id: n}}."""

from ...core import plan
from ...core.atcsync import SyncError
from ..pipeline import Check, DeviceJob, Ops


class Renumber(DeviceJob):
    def prepare(self):
        self.want = {str(k): int(v) for k, v in self.job.params["numbers"].items()}

    async def plan(self, ip):
        rows = {str(t["sync_id"]): t for t in plan.find_items(ip.bdir)}
        miss = [k for k in self.want if k not in rows]
        if miss:
            raise SyncError(f"{len(miss)} of the tracks are no longer on the iPod")
        for k, n in self.want.items():
            self.say(f"  {rows[k]['album']}: '{rows[k]['title']}' #{rows[k]['track']} -> #{n}")
        return Ops(
            [plan.db_info_op(ip.db)]
            + [{"operation": "update_track", "pid": int(k), "item": {"track_number": n}} for k, n in self.want.items()]
        )

    def read_back(self, d):
        return {str(t["sync_id"]): t for t in plan.find_items(d)}

    async def verify(self, ip, after):
        self.ok = sum(1 for k, n in self.want.items() if after.get(k, {}).get("track") == n)
        return Check(f"renumbered {self.ok} of {len(self.want)}", self.ok == len(self.want))

    def result(self):
        return {"renumbered": self.ok}
