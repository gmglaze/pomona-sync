"""wifi: whether the main iPod can be reached over Wi-Fi (pomona/devices/wifi.py). params: turn ("on", "off" or
none, to only look) and wait (seconds to wait for the iPod to show up over Wi-Fi). Opens the usual USB session, reads
the setting (and switches it if asked), times one read of the library database over USB, then, with the setting on,
waits for the iPod over the network, opens it there and times the same read. With the cable out and Settings' Wi-Fi
sync on, the session itself is over Wi-Fi, and its read is the measure (the setting can't be turned off from there).
Nothing is sent; no backup is taken. PASS: the setting is off, or on and the iPod was reached over Wi-Fi. CHECK: on,
but not reached."""

from typing import Any

from ...core.atcsync import SyncError
from ...devices import wifi
from ...devices.session import Ipod
from ..pipeline import DeviceJob


class Wifi(DeviceJob):
    backup = False

    def prepare(self) -> None:
        try:
            self.turn, self.wait = wifi.params(self.job.params)
        except ValueError as e:
            raise SyncError(str(e)) from e

    async def plan(self, ip: Ipod) -> dict[str, object]:
        sim = getattr(ip, "sim", None)  # the demo mode's simulated iPod
        points = wifi.Points(sim.list_devices, sim.create_using_usbmux, sim.afc_service) if sim else wifi.real_points()
        udid = sim.serial if sim else ip.serial  # the demo mode's iPod is listed as the simulator's
        found: dict[str, Any] = {"via": ip.via, "before": await wifi.setting(ip.ld)}
        found["now"] = found["before"]
        if self.turn and (self.turn == "on") != found["before"]:
            if ip.via == "Wi-Fi":  # turning it off would cut this very session
                raise SyncError("this session is over Wi-Fi: plug the iPod in to turn Wi-Fi sync off")
            found["now"] = await wifi.switch(ip.ld, self.turn == "on")
            self.say(f"Wi-Fi sync turned {'on' if found['now'] else 'off'} on the iPod")
        found["session_read"] = await wifi.timed_read(ip.afc)
        if ip.via == "Wi-Fi":  # the cable isn't in: the session itself shows Wi-Fi works
            found["waited"] = 0.0
        elif found["now"]:
            self.say(f"looking for the iPod over Wi-Fi (up to {self.wait} s)")
            found["waited"] = await wifi.wait_listed(udid, self.wait, points)
            if found["waited"] is not None:
                try:
                    found["wifi"] = await wifi.over_wifi(udid, points)
                except Exception as e:  # noqa: BLE001 - what failed is the finding: a network connection fails many ways
                    found["error"] = f"{type(e).__name__}: {e}"
            else:
                self.say(
                    "not listed over Wi-Fi: the iPod and this PC must be on the same network. Unlocking the iPod, "
                    "or turning its Wi-Fi off and on, makes it announce itself again"
                )
        self.say(wifi.summary(found))
        self.job.verdict = "PASS" if not found["now"] or "wifi" in found or ip.via == "Wi-Fi" else "CHECK"
        return {"wifi": found}
