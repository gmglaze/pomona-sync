"""The device session the app uses: core's Ipod, opening only the main iPod (main.py) and adopting the first one, on
USB or, when Settings allow it and the cable isn't plugged in, over Wi-Fi."""

from __future__ import annotations

import logging
from typing import Any

from ..core.atcsync import DeviceGone, SyncError
from ..core.ipodsession import Ipod as CoreIpod
from . import main

log = logging.getLogger(__name__)


class Ipod(CoreIpod):
    def _reachable(self, devs: list[Any]) -> list[Any]:
        return main.reachable(devs)

    def _pick(self, found: list[Any]) -> Any:
        pick = main.choose_now(found)
        if pick.device is not None:
            return pick.device
        if main.main()[0]:  # the main iPod isn't plugged in: the job waits for it, as for an unplugged iPod
            raise DeviceGone(pick.why)
        raise SyncError(pick.why)  # several iPods and none chosen yet

    def _opened(self, serial: str) -> None:
        try:
            if main.adopt(serial, str(self.device.get("DeviceName") or "")):
                self.log(f"{self.device.get('DeviceName') or 'This iPod'} is now Pomona's main iPod.")
        except (OSError, ValueError) as e:  # Settings can't be written: the session goes on, the next one tries again
            log.warning("the main iPod was not saved: %s", e)
