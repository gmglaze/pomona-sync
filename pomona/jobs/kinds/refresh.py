"""refresh: read an iPod's library into the snapshot the window shows. A plain read, so no backup is taken and
nothing is sent; the database stamp it keeps lets the idle check tell later whether the library changed. Once read,
an iPod whose keep rules say auto gets a keep job (devices/rules.py), so what it should hold is sent as it connects."""

from ... import jobs
from ...devices import main, rules
from ...devices.session import Ipod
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
        self.manager.stamps[ip.serial] = await db_stamp(ip.afc)
        return {"stats": st}

    def after(self) -> dict[str, object]:
        udid = self.job.udid
        if self.job.verdict != "PASS" or not udid or self.manager.fake:
            return {}
        r = rules.load(udid)
        if not (r.keep and r.auto):
            return {}
        if any(j.kind == "keep" and j.udid == udid and j.state in jobs.ACTIVE for j in self.manager.list_jobs()):
            return {}
        self.manager.submit(jobs.Job("keep", f"Check what {main.label(udid)} keeps", {}, device=False, udid=udid))
        return {"keep": True}
