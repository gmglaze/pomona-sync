"""The device session the app uses: core's Ipod, opening the iPod its job names (want), on USB or, when Settings allow
it and the cable isn't plugged in, over Wi-Fi (main.reachable). Once open, the iPod is recorded as seen (registry), and
the first iPod opened becomes the main one (main.adopt)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..core.atcsync import DeviceGone, SyncError
from ..core.ipodsession import Ipod as CoreIpod
from ..core.models import Log
from . import main, registry, store

log = logging.getLogger(__name__)


class Ipod(CoreIpod):
    def __init__(self, backup_dir: Path, log: Log = print, want: str = "") -> None:
        super().__init__(backup_dir, log)
        self.want = want  # the UDID of the iPod to open ("": the default, main.default_target)

    def _reachable(self, devs: list[Any]) -> list[Any]:
        return main.reachable(devs)

    def _pick(self, found: list[Any]) -> Any:
        udid, why = (self.want, "") if self.want else main.default_target(found)
        if not udid:
            raise SyncError(why)
        dev = main.pick(found, udid)
        if dev is None:  # not connected: the job waits for it, as for an unplugged iPod
            raise DeviceGone(f"{main.label(udid)} isn't connected")
        return dev

    def _opened(self, serial: str) -> None:
        name = str(self.device.get("DeviceName") or "")
        try:
            kind, ios = str(self.device.get("ProductType") or ""), str(self.device.get("ProductVersion") or "")
            new = registry.seen(serial, name, kind, ios, self.via)
            if new:
                self.log(f"{name or 'This iPod'} is new to Pomona: its library is kept apart from any other iPod's.")
            if main.adopt(serial, name):
                self.log(f"{name or 'This iPod'} is now Pomona's main iPod.")
                store.migrate(serial)  # what an earlier Pomona kept for "the iPod" was this one's
        except (OSError, ValueError) as e:  # the record can't be written: the session goes on, the next one tries again
            log.warning("the iPod was not recorded: %s", e)
