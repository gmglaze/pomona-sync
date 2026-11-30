"""Wi-Fi sync, first step: can Pomona reach its main iPod over Wi-Fi, and how fast? (Decided 30 Nov 2026: tried at
home, on a trusted network, before Wi-Fi becomes a second way to reach a known iPod.)

The setting is iTunes' "Sync with this iPod over Wi-Fi": EnableWifiConnections in the iPod's
com.apple.mobile.wireless_lockdown domain. With it on, the iPod announces itself on the network it is on, Apple's
device service lists it a second time with the connection type "Network" (same UDID), and a lockdown connection over
the network works with this PC's pairing keys. Nothing else here writes to the iPod: the check reads one file over
each connection to time it. Pomona's sessions keep to USB (connection_type="USB") whatever this setting is.

The connection points are pymobiledevice3's by default; the simulator's are passed in for the demo mode and tests."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..core import afcread

DOMAIN, KEY = "com.apple.mobile.wireless_lockdown", "EnableWifiConnections"
PROBE_FILE = "iTunes_Control/iTunes/MediaLibrary.sqlitedb"  # read over each connection to time it
MAX_WAIT = 120  # seconds the check waits at most for the iPod to show up over Wi-Fi
TURN = (None, "on", "off")


@dataclass(frozen=True)
class Points:
    """Where the check connects: listing devices, opening lockdown, opening the file service."""

    list_devices: Callable[[], Awaitable[list[Any]]]
    create: Callable[..., Awaitable[Any]]
    afc: Callable[[Any], Any]


def real_points() -> Points:
    from pymobiledevice3 import lockdown, usbmux
    from pymobiledevice3.services import afc

    return Points(usbmux.list_devices, lockdown.create_using_usbmux, afc.AfcService)


def params(body: dict[str, Any]) -> tuple[str | None, int]:
    """The job's params: turn ("on", "off" or none, to only look) and wait (seconds, 0 to MAX_WAIT; default 60)."""
    turn, wait = body.get("turn"), body.get("wait", 60)
    if turn not in TURN:
        raise ValueError(f"turn must be on, off or left out, not {turn!r}")
    if isinstance(wait, bool) or not isinstance(wait, int) or not 0 <= wait <= MAX_WAIT:
        raise ValueError(f"wait must be a whole number of seconds from 0 to {MAX_WAIT}")
    return turn, wait


async def setting(ld: Any) -> bool:
    """Whether the iPod allows this PC to reach it over Wi-Fi."""
    return bool(await ld.get_value(domain=DOMAIN, key=KEY))


async def switch(ld: Any, on: bool) -> bool:
    """Turn the setting on or off, and read it back."""
    await ld.set_value(on, domain=DOMAIN, key=KEY)
    return await setting(ld)


def _on_wifi(devices: list[Any], udid: str) -> bool:
    return any(d.serial == udid and str(d.connection_type) == "Network" for d in devices)


async def wait_listed(
    udid: str,
    seconds: float,
    points: Points,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> float | None:
    """Seconds until Apple's device service lists the iPod over the network, or None if it didn't within seconds."""
    start = clock()
    while True:
        if _on_wifi(await points.list_devices(), udid):
            return round(clock() - start, 1)
        if clock() - start >= seconds:
            return None
        await sleep(2)


async def timed_read(afc: Any, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Read the library database once and say how long it took."""
    t = clock()
    data = await afcread.read_file(afc, PROBE_FILE)
    took = max(clock() - t, 1e-6)
    return {"bytes": len(data), "seconds": round(took, 2), "mb_per_s": round(len(data) / 1e6 / took, 2)}


async def over_wifi(udid: str, points: Points, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Open lockdown and the file service over the network, and time one read. Raises what the connection raises."""
    t = clock()
    ld = await points.create(serial=udid, autopair=False, connection_type="Network")
    try:
        out: dict[str, Any] = {
            "name": ld.all_values.get("DeviceName"),
            "ios": ld.all_values.get("ProductVersion"),
            "connect_seconds": round(clock() - t, 2),
        }
        async with points.afc(ld) as afc:
            out["read"] = await timed_read(afc, clock)
        return out
    finally:
        await ld.close()


def summary(found: dict[str, Any]) -> str:
    """One line for Activity: what the check found."""
    if not found["now"]:
        return "Wi-Fi sync is off on the iPod" + (" (turned off now)" if found["before"] else "")
    lead = "Wi-Fi sync is on" + (" (turned on now)" if not found["before"] else "")
    s = found["session_read"]
    if found.get("via") == "Wi-Fi":
        size = f"{s['bytes'] / 1e6:.1f} MB"
        return f"{lead}; this session is over Wi-Fi: the library database ({size}) read at {s['mb_per_s']} MB/s"
    if found.get("waited") is None:
        return f"{lead}, but the iPod wasn't reached over Wi-Fi"
    if "error" in found:
        return f"{lead}; the iPod is listed over Wi-Fi but couldn't be opened: {found['error']}"
    w = found["wifi"]["read"]
    return (
        f"{lead}; reached over Wi-Fi in {found['wifi']['connect_seconds']} s: the library database "
        f"({w['bytes'] / 1e6:.1f} MB) read at {w['mb_per_s']} MB/s over Wi-Fi, {s['mb_per_s']} MB/s over USB"
    )
