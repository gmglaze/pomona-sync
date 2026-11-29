"""renumber: set track numbers in place (no audio re-sent). params {"numbers": {sync_id: n}}."""

from collections.abc import Mapping
from pathlib import Path

from ...core import plan
from ...core.atcsync import SyncError
from ...core.ipodsession import Ipod
from ...core.models import IpodRow
from ..pipeline import Check, DeviceJob, Ops


class Renumber(DeviceJob):
    want: dict[str, int]  # sync id -> its new track number
    ok: int

    def prepare(self) -> None:
        self.want = {str(k): int(v) for k, v in self.job.params["numbers"].items()}

    async def plan(self, ip: Ipod) -> Ops:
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

    def read_back(self, d: Path) -> dict[str, IpodRow]:
        return {str(t["sync_id"]): t for t in plan.find_items(d)}

    async def verify(self, ip: Ipod, after: Mapping[str, Mapping[str, object]]) -> Check:  # read_back's rows
        self.ok = sum(1 for k, n in self.want.items() if after.get(k, {}).get("track") == n)
        return Check(f"renumbered {self.ok} of {len(self.want)}", self.ok == len(self.want))

    def result(self) -> dict[str, object]:
        return {"renumbered": self.ok}
