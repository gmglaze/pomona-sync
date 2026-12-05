"""The phones Pomona has seen, kept in the plugin's own folder (phones.json): each one's name, the folder on it that
holds the kept folders once the owner's Go confirmed it, and its last copy. A phone is known by its serial number,
so two phones keep their folders apart, as each iPod does."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ...core import fsutil

FILE = "phones.json"
MAX_PHONES = 20
_lock = threading.Lock()


@dataclass
class Phone:
    serial: str
    name: str = ""
    root: str = ""  # the folder in its storage that holds the kept folders ("Music/Gym"), once confirmed
    confirmed: bool = False
    seen: float = 0.0  # last time it was plugged in
    copied_at: float = 0.0  # its last copy that finished
    copied: int = 0  # files that copy put on it
    up_to_date: float = 0.0  # last time a look found nothing to copy


def load(folder: Path) -> dict[str, Phone]:
    try:
        raw = json.loads((folder / FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    names = {f.name for f in fields(Phone)}
    out = {}
    for serial, v in raw.items() if isinstance(raw, dict) else []:
        if isinstance(serial, str) and isinstance(v, dict):
            try:
                out[serial] = Phone(**{k: x for k, x in v.items() if k in names} | {"serial": serial})
            except TypeError:
                continue
    return out


def update(folder: Path, serial: str, **changes: object) -> Phone:
    """Change one phone's record (made when new) and save; the record as it is now."""
    with _lock:
        all_ = load(folder)
        ph = all_.get(serial) or Phone(serial)
        for k, v in changes.items():
            setattr(ph, k, v)
        all_[serial] = ph
        keep = sorted(all_.values(), key=lambda p: p.seen, reverse=True)[:MAX_PHONES]
        folder.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(folder / FILE, {p.serial: asdict(p) for p in keep})
        return ph


def ago(t: float, now: float | None = None) -> str:
    """'just now', '5 min ago', 'today 21:10', '3 Dec'."""
    if not t:
        return "never"
    now = time.time() if now is None else now
    if now - t < 90:
        return "just now"
    if now - t < 3600:
        return f"{round((now - t) / 60)} min ago"
    lt, ln = time.localtime(t), time.localtime(now)
    if lt[:3] == ln[:3]:
        return time.strftime("today %H:%M", lt)
    return f"{lt.tm_mday} {time.strftime('%b', lt)}"
