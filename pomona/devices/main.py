"""Which plugged-in iPod Pomona works with: its main iPod.

Pomona keeps one set of everything it reads from an iPod (library, snapshot, backups), so until it keeps one set per
iPod it must work with one iPod only, or a second iPod read for a moment replaces the first one's set and a drop goes
to whichever is plugged in. The first iPod Pomona opens a session with becomes the main iPod: its UDID and name go
into Settings (main_device, main_device_name). Any other iPod is left alone: never opened (opening an iPod this PC
isn't paired with would make it ask "Trust this computer?"), never read, never written, and the window says so.
Settings can forget the main iPod, and the next iPod plugged in on its own becomes the main one.

With Settings' wifi_sync on, the main iPod can also be reached over Wi-Fi when it isn't plugged in (reachable): Apple's
device service lists an iPod that allows Wi-Fi sync a second time, with the connection type "Network". Only the main
iPod is ever reached that way: another iPod on the network isn't listed for Pomona at all, and a new main iPod is
always the one plugged in on its own. USB is used whenever the cable is in, being about six times faster.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .. import config


@dataclass(frozen=True)
class Choice:
    """The device to use (None: none of the plugged-in ones), how many others are plugged in, and why when none."""

    device: Any | None
    others: int
    why: str


def main() -> tuple[str, str]:
    """The main iPod's UDID and name; ("", "") before one has been chosen."""
    s = config.settings()
    return str(s.get("main_device") or ""), str(s.get("main_device_name") or "")


def choose(usb: Sequence[Any], udid: str = "", name: str = "") -> Choice:
    """Pick from the USB devices usbmux lists (each with .serial, its UDID). With a main iPod, only that one; without,
    the only one plugged in, which becomes the main iPod when a session opens it (adopt)."""
    if udid:
        mine = [d for d in usb if d.serial == udid]
        if mine:
            return Choice(mine[0], len(usb) - 1, "")
        if not usb:
            return Choice(None, 0, "")
        what = "Another iPod is" if len(usb) == 1 else f"{len(usb)} other iPods are"
        return Choice(None, len(usb), f"{what} plugged in. Pomona works only with {name or 'its main iPod'} for now.")
    if len(usb) == 1:
        return Choice(usb[0], 0, "")
    if not usb:
        return Choice(None, 0, "")
    return Choice(
        None, len(usb), "More than one iPod is plugged in. Plug in only the one Pomona should use, the first time."
    )


def is_usb(device: Any) -> bool:
    return str(device.connection_type).upper().startswith("USB")


def via(device: Any) -> str:
    """How a listed device is reached: "USB" or "Wi-Fi"."""
    return "USB" if is_usb(device) else "Wi-Fi"


def reachable(devices: Sequence[Any], wifi: bool | None = None) -> list[Any]:
    """The listed devices Pomona may use: those on USB, and the main iPod over Wi-Fi when wifi (default: Settings'
    wifi_sync) allows it and it isn't plugged in."""
    usb = [d for d in devices if is_usb(d)]
    udid = main()[0]
    allowed = bool(config.settings().get("wifi_sync")) if wifi is None else wifi
    if not allowed or not udid or any(d.serial == udid for d in usb):
        return usb
    return usb + [d for d in devices if d.serial == udid and not is_usb(d)][:1]


def choose_now(usb: Sequence[Any]) -> Choice:
    """choose() with the main iPod from Settings."""
    udid, name = main()
    return choose(usb, udid, name)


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


def forget() -> None:
    """No main iPod: the next one plugged in on its own becomes it."""
    config.save_settings({"main_device": "", "main_device_name": ""})
