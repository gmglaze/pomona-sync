"""The iPods Pomona has seen (devices.json in the data folder), by UDID: the name, model and iOS they had when last
opened, when they were first and last seen, and how (USB or Wi-Fi). An iPod is added the first time a session opens
it (devices.session.Ipod._opened); its library lives in its own folder (store.py)."""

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

_lock = threading.Lock()


class Device(TypedDict):
    name: str
    product_type: str
    ios: str
    first_seen: float
    last_seen: float
    via: str  # "USB" or "Wi-Fi", the last time it was opened


def _file() -> Path:
    return config.DATA / "devices.json"


def all_devices() -> dict[str, Device]:
    """Every iPod seen, by UDID. A file that can't be read counts as none (and is logged)."""
    f = _file()
    try:
        raw = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError) as e:
        log.warning("devices.json can't be read (%s); no iPods are known until it is written again", e)
        return {}
    devs = raw.get("devices") if isinstance(raw, dict) else None
    return {k: cast(Device, v) for k, v in (devs or {}).items() if isinstance(v, dict) and store.UDID.fullmatch(k)}


def get(udid: str) -> Device | None:
    return all_devices().get(udid)


def name_of(udid: str, fallback: str = "iPod") -> str:
    d = get(udid)
    return str(d["name"]) if d and d.get("name") else fallback


def seen(udid: str, name: str, product_type: str = "", ios: str = "", via: str = "USB") -> bool:
    """Record an iPod as just opened. True when Pomona hadn't seen it before."""
    store.check(udid)
    clean = "".join(c for c in name if ord(c) >= 32)[:100] or "iPod"
    with _lock:
        devs = all_devices()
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
