"""wifi: whether the main iPod can be reached over Wi-Fi (pomona/devices/wifi.py). params: turn ("on", "off" or
none, to only look) and wait (seconds to wait for the iPod to show up over Wi-Fi). Opens the usual USB session, reads
the setting (and switches it if asked), times one read of the library database over USB, then, with the setting on,
waits for the iPod over the network, opens it there and times the same read. Nothing is sent; no backup is taken.
PASS: the setting is off, or on and the iPod was reached over Wi-Fi. CHECK: on, but not reached."""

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
        found: dict[str, Any] = {"before": await wifi.setting(ip.ld)}
        found["now"] = found["before"]
        if self.turn and (self.turn == "on") != found["before"]:
            found["now"] = await wifi.switch(ip.ld, self.turn == "on")
            self.say(f"Wi-Fi sync turned {'on' if found['now'] else 'off'} on the iPod")
        found["usb_read"] = await wifi.timed_read(ip.afc)
        if found["now"]:
            self.say(f"looking for the iPod over Wi-Fi (up to {self.wait} s)")
            found["waited"] = await wifi.wait_listed(ip.serial, self.wait, points)
            if found["waited"] is not None:
                try:
                    found["wifi"] = await wifi.over_wifi(ip.serial, points)
                except Exception as e:  # noqa: BLE001 - what failed is the finding: a network connection fails many ways
                    found["error"] = f"{type(e).__name__}: {e}"
            else:
                self.say(
                    "not listed over Wi-Fi: the iPod and this PC must be on the same network. Unlocking the iPod, "
                    "or turning its Wi-Fi off and on, makes it announce itself again"
                )
        self.say(wifi.summary(found))
        self.job.verdict = "PASS" if not found["now"] or "wifi" in found else "CHECK"
        return {"wifi": found}
