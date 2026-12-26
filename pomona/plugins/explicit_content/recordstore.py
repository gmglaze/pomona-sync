"""A small file of records, one an album, for the Explicit content plugin's stores (offers.py, unchecked.py):
{"version": 1, "albums": {id: record}}, written crash-safe, never over a file that couldn't be read
(fsutil.read_json), the oldest records (by "imported") let go past a cap."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...core import fsutil

log = logging.getLogger(__name__)


def read(path: Path) -> dict[str, dict[str, Any]] | None:
    """The records by id; {} for no file; None for one that can't be read now (then it is left as it is)."""
    try:
        data = fsutil.read_json(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("%s can't be read now (%s: %s): left as it is", path.name, type(e).__name__, e)
        return None
    recs = data.get("albums") if isinstance(data, dict) else None
    return {k: v for k, v in recs.items() if isinstance(v, dict)} if isinstance(recs, dict) else {}


def update(path: Path, lock: threading.RLock, cap: int, change: Callable[[dict[str, dict[str, Any]]], Any]) -> Any:
    """Read the records, let change(records) edit them in place, and save them: under one lock. Returns what change
    returns; nothing is changed or saved when the file can't be read."""
    with lock:
        recs = read(path)
        if recs is None:
            return None
        out = change(recs)
        if len(recs) > cap:
            newest = sorted(recs.items(), key=lambda kv: float(kv[1].get("imported") or 0.0), reverse=True)
            recs = dict(newest[:cap])
        path.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_text(path, json.dumps({"version": 1, "albums": recs}, indent=1))
        return out
