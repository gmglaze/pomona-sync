"""refresh: read the iPod's library into the snapshot the window shows. A plain read, so no backup is taken and
nothing is sent; the database stamp it keeps lets the idle check tell later whether the library changed."""

from ...core.ipodsession import Ipod
from ..pipeline import DeviceJob, db_stamp, snapshot


class Refresh(DeviceJob):
    backup = False

    async def plan(self, ip: Ipod) -> dict[str, object]:
        st = await snapshot(self.manager, ip.bdir, ip)
        self.say(
            f"library: {st['songs']} songs in {st['albums']} albums; {st['missing_art']} without a cover; "
            f"{st['empty_album_records']} empty album records"
        )
        self.job.verdict = "PASS"
        self.manager.db_stamp = await db_stamp(ip.afc)
        return {"stats": st}
