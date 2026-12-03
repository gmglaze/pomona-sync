"""Which iPod a job uses, and Pomona's main iPod.

Each iPod has its own library in Pomona (store.py) and every device job names the iPod it is for (Job.udid), so any
iPod can be used and one never stands in for another: a job for an iPod that isn't connected waits for it (decided
30 Nov 2026: an iPod plugged in for the first time is read and can be used at once).

The main iPod is the default: what scripts, the automation inbox and the command line use when they name none, and
the only one whose sends file albums into the done folder. The first iPod Pomona opens becomes it (adopt); its UDID
and name are in Settings (main_device, main_device_name), and Settings can forget it.

With Settings' wifi_sync on, an iPod Pomona knows can also be reached over Wi-Fi when it isn't plugged in
(reachable): Apple's device service lists an iPod that allows Wi-Fi sync a second time, with the connection type
"Network". An iPod Pomona hasn't opened before is never reached that way: the first time is always on the cable.
USB is used whenever the cable is in, being about six times faster.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .. import config
from . import registry


def main() -> tuple[str, str]:
    """The main iPod's UDID and name; ("", "") before one has been chosen."""
    s = config.settings()
    return str(s.get("main_device") or ""), str(s.get("main_device_name") or "")


def last_shown() -> str:
    """The iPod the window showed when Pomona last ran, if Pomona still knows it ("" otherwise): the window opens on
    it again (asked for 30 Nov 2026)."""
    udid = str(config.settings().get("shown_device") or "")
    return udid if udid and (udid == main()[0] or udid in registry.all_devices()) else ""


def remember_shown(udid: str) -> None:
    """Note the iPod the window shows, for the next start."""
    if udid != str(config.settings().get("shown_device") or ""):
        config.save_settings({"shown_device": udid})


def is_usb(device: Any) -> bool:
    return str(device.connection_type).upper().startswith("USB")


def via(device: Any) -> str:
    """How a listed device is reached: "USB" or "Wi-Fi"."""
    return "USB" if is_usb(device) else "Wi-Fi"


def reachable(devices: Sequence[Any], wifi: bool | None = None) -> list[Any]:
    """The listed devices Pomona may use, one entry per iPod: those on USB, and an iPod Pomona knows over Wi-Fi when
    wifi (default: Settings' wifi_sync) allows it and it isn't plugged in."""
    usb = [d for d in devices if is_usb(d)]
    allowed = bool(config.settings().get("wifi_sync")) if wifi is None else wifi
    if not allowed:
        return usb
    on_usb, known = {d.serial for d in usb}, set(registry.all_devices()) | {main()[0]} - {""}
    seen: set[str] = set()
    out = list(usb)
    for d in devices:
        if not is_usb(d) and d.serial in known and d.serial not in on_usb and d.serial not in seen:
            seen.add(d.serial)
            out.append(d)
    return out


def pick(found: Sequence[Any], udid: str) -> Any | None:
    """The entry for this iPod among the reachable ones, or None."""
    return next((d for d in found if d.serial == udid), None)


def default_target(found: Sequence[Any]) -> tuple[str, str]:
    """(UDID, why) for a job that names no iPod: the main iPod (connected or not: the job waits for it); with none
    yet, the only iPod connected. ("", why) when that doesn't say which."""
    udid = main()[0]
    if udid:
        return udid, ""
    if len(found) == 1:
        return str(found[0].serial), ""
    if not found:
        return "", "no iPod is connected"
    return "", "more than one iPod is connected: choose one in the window"


def label(udid: str) -> str:
    """The name to show for an iPod: the name it had when last opened, the main iPod's name, or "iPod"."""
    m, name = main()
    return registry.name_of(udid, name if udid == m and name else "iPod")


def adopt(udid: str, name: str) -> bool:
    """Make this iPod the main one, if there is none yet (True), or keep the main iPod's name current (it can be
    renamed on the iPod itself). Raises ValueError for a UDID or name Settings can't keep."""
    have, had = main()
    name = "".join(c for c in name if ord(c) >= 32)[:100]
    if not udid or (have and have != udid):
        return False
    if have:
        if name and name != had:
            config.save_settings({"main_device_name": name})
        return False
    config.save_settings({"main_device": udid, "main_device_name": name or "iPod"})
    return True


def make_main(udid: str) -> None:
    """This iPod becomes the main one (Settings, Make main)."""
    config.save_settings({"main_device": udid, "main_device_name": registry.name_of(udid)})


def forget() -> None:
    """No main iPod: the next one Pomona opens becomes it."""
    config.save_settings({"main_device": "", "main_device_name": ""})
