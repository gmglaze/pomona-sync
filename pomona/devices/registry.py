"""The iPods Pomona has seen (devices.json in the data folder), by UDID: the name, model and iOS they had when last
opened, when they were first and last seen, and how (USB or Wi-Fi). An iPod is added the first time a session opens
it (devices.session.Ipod._opened); its library lives in its own folder (store.py).

The list is never written from a read that failed. On Windows the file can't be opened for a moment while it is
being saved (from another thread) or scanned; the read is retried (fsutil.read_text) and, if it still fails, the
iPod being opened isn't recorded this time rather than saved alone over the others (2 Dec 2026). A file that opens
but isn't a device list is kept aside (devices.json.unreadable-<time>) before a new list is started."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import TypedDict, cast

from .. import config
from ..core import fsutil
from . import store

log = logging.getLogger(__name__)

_lock = threading.RLock()  # seen() reads inside it; readers take it so they never meet a save


class Device(TypedDict):
    name: str
    product_type: str
    ios: str
    first_seen: float
    last_seen: float
    via: str  # "USB" or "Wi-Fi", the last time it was opened


def _file() -> Path:
    return config.DATA / "devices.json"


def _load() -> dict[str, Device] | None:
    """The iPods in devices.json: {} before the first is recorded; None when the file is there but can't be opened
    now (logged). ValueError when it opens but isn't a device list."""
    f = _file()
    try:
        text = fsutil.read_text(f)
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.warning("devices.json can't be read (%s); no iPods are known until it can be", e)
        return None
    raw = json.loads(text)
    devs = raw.get("devices") if isinstance(raw, dict) else None
    if not isinstance(devs, dict):
        raise ValueError("no device list in it")
    return {k: cast(Device, v) for k, v in devs.items() if isinstance(v, dict) and store.UDID.fullmatch(k)}


def all_devices() -> dict[str, Device]:
    """Every iPod seen, by UDID. A file that can't be read counts as none (and is logged)."""
    with _lock:
        try:
            return _load() or {}
        except ValueError as e:
            log.warning("devices.json isn't a device list (%s); no iPods are known until it is written again", e)
            return {}


def _set_aside(why: Exception) -> None:
    """devices.json that isn't a device list: kept beside it under another name, so a new list can start."""
    f = _file()
    kept = f.with_name(f"{f.name}.unreadable-{time.strftime('%Y%m%d_%H%M%S')}")
    fsutil.replace(f, kept)
    log.warning("devices.json isn't a device list (%s): kept as %s, and a new list started", why, kept.name)


def get(udid: str) -> Device | None:
    return all_devices().get(udid)


def name_of(udid: str, fallback: str = "iPod") -> str:
    d = get(udid)
    return str(d["name"]) if d and d.get("name") else fallback


def seen(udid: str, name: str, product_type: str = "", ios: str = "", via: str = "USB") -> bool:
    """Record an iPod as just opened. True when Pomona hadn't seen it before. OSError, with nothing written, when
    devices.json is there but can't be read now (the caller goes on; the next opening records it)."""
    store.check(udid)
    clean = "".join(c for c in name if ord(c) >= 32)[:100] or "iPod"
    with _lock:
        try:
            got = _load()
        except ValueError as e:
            _set_aside(e)  # OSError if even that fails: then nothing is written
            got = {}
        if got is None:
            raise OSError("devices.json can't be read now, so it is left as it is (no iPod in it is lost)")
        devs = got
        now, new = time.time(), udid not in devs
        old = devs.get(udid)
        devs[udid] = {
            "name": clean,
            "product_type": product_type[:40],
            "ios": ios[:20],
            "first_seen": old["first_seen"] if old else now,
            "last_seen": now,
            "via": via if via in ("USB", "Wi-Fi") else "USB",
        }
        fsutil.atomic_write_json(_file(), {"version": 1, "devices": devs})
    return new
