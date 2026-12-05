"""What each device last synced well with: its iOS (version and build) and Apple's driver on this PC
(appledriver.versions). Recorded after every send whose read-back check passed. Before anything is written to a
device, the versions now are compared with that record, and a change stops the job, saying what changed, until the
user trusts the new versions (the device card's Trust these versions) or puts the old ones back. A device without a
record yet is recorded on its first good send. A version that can't be read now (the driver probe failed) is not
taken for a change. Kept in known_good.json in the device's folder; a copy of the driver of each good send is kept
under the data folder's apple-driver (appledriver.keep_copy), once per set of versions."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import config
from ..core import fsutil
from . import appledriver, store

log = logging.getLogger(__name__)

LABELS = {"ios": "iOS", **appledriver.LABELS}


def copies_dir() -> Path:
    """Where the copies of Apple's driver go: <data>/apple-driver/<versions>."""
    return Path(config.DATA) / "apple-driver"


def current(device: Mapping[str, Any], fresh: bool = False) -> dict[str, str]:
    """The versions now: the device's iOS ("15.8.8 (19H412)") as its lockdown values give it, and the driver's (fresh:
    read now, as a send's check does; otherwise the last reading, which the window's status uses)."""
    now: dict[str, str] = {}
    if device.get("ProductVersion"):
        build = device.get("BuildVersion")
        now["ios"] = f"{device['ProductVersion']} ({build})" if build else str(device["ProductVersion"])
    return {**now, **appledriver.versions(refresh=fresh)}


def _file(udid: str) -> Path:
    return store.dirs(udid).root / "known_good.json"


def load(udid: str) -> dict[str, Any]:
    try:
        raw = json.loads(fsutil.read_text(_file(udid)))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:  # unreadable: as if never recorded (the next good send writes it again)
        log.warning("known_good.json for %s not read: %s", udid[:8], e)
        return {}
    return raw if isinstance(raw, dict) else {}


def changes(udid: str, now: Mapping[str, str]) -> list[str]:
    """What differs from the last good send, as the user reads it ("Apple USB driver 6.0.9999.69 to 7.0.0.1"); empty
    when nothing does, when nothing was recorded yet, or when the user trusted exactly these versions."""
    rec = load(udid)
    good = rec.get("good")
    if not isinstance(good, dict) or not good or rec.get("trusted") == dict(now):
        return []
    return [f"{LABELS.get(k, k)} {good[k]} to {now[k]}" for k in sorted(good.keys() & now.keys()) if good[k] != now[k]]


def stopped(found: list[str]) -> str:
    """Why a send stopped before writing, and what to do."""
    return (
        f"Stopped before writing: since the last good send to this iPod, {'; '.join(found)}. Pomona hasn't sent with "
        f"these versions yet, so nothing was written. If you meant to update, press Trust these versions on the iPod "
        f"card and send again; if not, put the old version back (Pomona keeps a copy of the driver of each good send "
        f"in {copies_dir()})."
    )


def record_good(udid: str, now: Mapping[str, str], job_uid: str) -> None:
    """After a send that passed: these versions are the device's known good ones (a trust given before is spent), and
    a copy of this driver is kept if none of these versions is yet."""
    from ..updater import current_version

    rec = {"good": dict(now), "when": time.strftime("%Y-%m-%d %H:%M:%S"), "job": job_uid, "pomona": current_version()}
    fsutil.atomic_write_json(_file(udid), rec)
    driver = {k: v for k, v in now.items() if k in appledriver.LABELS}
    if driver:
        try:
            appledriver.keep_copy(copies_dir(), found=driver)
        except Exception as e:  # noqa: BLE001 - a copy that fails must not undo a send that worked
            log.warning("no copy of Apple's driver kept: %s: %s", type(e).__name__, e)


def trust(udid: str, now: Mapping[str, str]) -> dict[str, Any]:
    """The user's Trust these versions: sends go ahead with exactly these until the next good send records them."""
    rec = load(udid)
    rec["trusted"] = dict(now)
    fsutil.atomic_write_json(_file(udid), rec)
    return rec


def view(udid: str, device: Mapping[str, Any]) -> dict[str, Any]:
    """For the device card: what changed (if anything), the last good versions and when."""
    rec = load(udid)
    now = current(device)
    return {"changes": changes(udid, now), "good": rec.get("good"), "when": rec.get("when"), "now": now}
