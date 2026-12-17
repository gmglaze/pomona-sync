"""What Store purchases keeps in its own state folder (<data>/plugins/purchases/state.json), written crash-safe:

  folders   when each watched folder was first looked at (its `since`): only songs that appeared after it are taken,
            so an existing iTunes library or Downloads folder is never swept, and a folder added later starts then
  seen      the files already dealt with, by path, size and time: a song nobody wanted (never asked about again, and
            left exactly where it is), and one joined or used (a file the setting left is not joined twice)
  results   what happened to the songs it joined or left, newest last: Activity's Done rows (14 days, 40 at most)

Nothing in it names the owner, an account, or what a store wrote about its customer."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from ...core import fsutil

log = logging.getLogger(__name__)

FILE = "state.json"
MAX_SEEN = 4000
MAX_RESULTS = 40
KEEP_RESULTS = 14 * 86400.0
_lock = threading.RLock()


def _blank() -> dict[str, Any]:
    return {"version": 1, "folders": {}, "seen": {}, "results": []}


def load(folder: Path) -> dict[str, Any]:
    """The state; a blank one for none (or one that can't be read: a state folder's file is only a memory of what was
    looked at, so the worst a lost one does is take no old file, as `since` starts again)."""
    try:
        got = fsutil.read_json(Path(folder) / FILE)
    except FileNotFoundError:
        return _blank()
    except (OSError, ValueError) as e:
        log.warning("Store purchases: its state can't be read (%s: %s); starting again", type(e).__name__, e)
        return _blank()
    if not isinstance(got, dict):
        return _blank()
    return {**_blank(), **{k: got[k] for k in ("folders", "seen", "results") if isinstance(got.get(k), (dict, list))}}


def update(folder: Path, change: Any) -> Any:
    """Read the state, let change(state) edit it, save it (one at a time: the watcher's look and the runtime's own
    thread both write). Returns what change returns."""
    with _lock:
        st = load(folder)
        out = change(st)
        if len(st["seen"]) > MAX_SEEN:
            keep = sorted(st["seen"].items(), key=lambda kv: float(kv[1].get("at") or 0), reverse=True)[:MAX_SEEN]
            st["seen"] = dict(keep)
        cut = time.time() - KEEP_RESULTS
        st["results"] = [r for r in st["results"] if float(r.get("at") or 0) >= cut][-MAX_RESULTS:]
        Path(folder).mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_text(Path(folder) / FILE, json.dumps(st, indent=1))
        return out


def since(folder: Path, watched: str, now: float) -> float:
    """When a watched folder was first looked at (now, the first time: the state remembers it from then on)."""

    def first(st: dict[str, Any]) -> float:
        return float(st["folders"].setdefault(watched, now))

    return float(update(folder, first))


def seen(folder: Path, key: str) -> bool:
    """Whether a file (its key: path, size, time) was dealt with already."""
    return key in load(folder)["seen"]


def mark(folder: Path, key: str, what: str, now: float | None = None) -> None:
    """A file dealt with: what = "unwanted" (no plugin wanted it), "left" (a plugin knew it but left it where it is) or
    "done" (joined, or found already in its album)."""
    update(folder, lambda st: st["seen"].__setitem__(key, {"what": what, "at": time.time() if now is None else now}))


def result(folder: Path, rid: str, state: str, title: str, sub: str, line: str, where: str = "") -> None:
    """One song's outcome, for Activity's Done rows: state "bought", "left" or "failed"; where: the album's folder."""
    row = {"id": rid, "state": state, "title": title, "sub": sub, "line": line, "folder": where, "at": time.time()}
    update(folder, lambda st: st["results"].append(row))


def results(folder: Path) -> list[dict[str, Any]]:
    """The outcomes kept, newest first."""
    return list(reversed(load(folder)["results"]))
