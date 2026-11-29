"""remove: take songs off the iPod, their files included. params {"ids": [sync_id, ...]}."""

from pathlib import Path

from ...core import plan
from ...core.atcsync import SyncError
from ...core.ipodsession import Ipod
from ...core.models import IpodRow
from ..pipeline import Check, DeviceJob, Ops


class Remove(DeviceJob):
    ids: set[str]
    targets: list[IpodRow]
    removed: int

    def prepare(self) -> None:
        self.ids = {str(i) for i in self.job.params["ids"]}

    async def plan(self, ip: Ipod) -> Ops:
        self.targets = [t for t in plan.find_items(ip.bdir) if str(t["sync_id"]) in self.ids]
        if len(self.targets) != len(self.ids):
            raise SyncError(f"{len(self.ids) - len(self.targets)} of the selected tracks are no longer on the iPod")
        for t in self.targets:
            self.say(f"  removing: {t['album']} #{t['track']:02d} {t['title']} - {t['artist']}")
        return Ops(plan.plan_deletes(ip.db, self.targets))

    def read_back(self, d: Path) -> list[IpodRow]:
        return [t for t in plan.find_items(d) if str(t["sync_id"]) in self.ids]

    async def verify(self, ip: Ipod, left: list[IpodRow]) -> Check:
        gone_files = [t["path"] for t in self.targets if t["path"] and not await ip.afc.exists(t["path"])]
        self.removed = len(self.targets) - len(left)
        return Check(f"removed {self.removed} of {len(self.targets)}; files removed {len(gone_files)}", not left)

    def result(self) -> dict[str, object]:
        return {"removed": self.removed}
