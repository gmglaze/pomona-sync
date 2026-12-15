"""What an iPod keeps (decided 30 Nov 2026 for the iPod touch 6th generation: "part of the G7, by folder"): folders
whose albums are kept on the iPod. When it connects and its library has been read (auto), or on Check now, a keep job
(jobs/kinds/keep.py) sends each album in those folders the iPod doesn't have yet. A rule never removes anything from
the iPod, and the main iPod's own sends stay as they are (filed into done, and so on).

devices/<udid>/rules.json holds keep (the folders, inside the music folders) and auto; devices/<udid>/kept.json the
album folders a keep send finished, with the songs' count and newest time then, so an album whose tags don't match the
quick check (albumfolders.on_ipod) isn't sent again until it changes."""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .. import config
from ..core import albumfolders, fsutil
from . import store

log = logging.getLogger(__name__)

MAX_FOLDERS = 50
_lock = threading.Lock()


@dataclass(frozen=True)
class Rules:
    keep: list[str] = field(default_factory=list)
    auto: bool = True  # send what is missing when the iPod connects

    def view(self) -> dict[str, object]:
        return {"keep": list(self.keep), "auto": self.auto}


def _read(f: Path) -> dict[str, object]:
    try:
        raw = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError) as e:
        log.warning("%s can't be read (%s): taken as empty", f, e)
        return {}
    return raw if isinstance(raw, dict) else {}


def load(udid: str) -> Rules:
    raw = _read(store.dirs(udid).root / "rules.json")
    kept = raw.get("keep")
    keep = [k for k in kept if isinstance(k, str)] if isinstance(kept, list) else []
    return Rules(keep, raw.get("auto") is not False)


def save(udid: str, keep: object, auto: object = True) -> Rules:
    """Settle an iPod's rules: each folder must be a folder inside the music folders (config.check_music_folder).
    Raises ValueError for anything else."""
    if not isinstance(keep, list) or len(keep) > MAX_FOLDERS:
        raise ValueError(f"keep must be a list of at most {MAX_FOLDERS} folders")
    if not isinstance(auto, bool):
        raise ValueError("auto must be true or false")
    seen: dict[str, str] = {}
    for k in keep:
        v = config.check_music_folder(k)
        if v:
            seen.setdefault(os.path.normcase(os.path.normpath(v)), v)
    rules = Rules(list(seen.values()), auto)
    with _lock:
        fsutil.atomic_write_json(store.dirs(udid).root / "rules.json", {"version": 1, **rules.view()})
    return rules


def _kept(udid: str) -> dict[str, list[float]]:
    raw = _read(store.dirs(udid).root / "kept.json").get("kept")
    return raw if isinstance(raw, dict) else {}


def record(udid: str, a: albumfolders.Album) -> None:
    """A keep send of this album folder finished: it isn't sent again until its songs change."""
    with _lock:
        kept = _kept(udid)
        kept[os.path.normcase(a.path)] = [a.songs, a.changed]
        fsutil.atomic_write_json(store.dirs(udid).root / "kept.json", {"version": 1, "kept": kept})


def due(udid: str, snapshot: object) -> list[albumfolders.Album]:
    """The album folders under the iPod's keep folders that it doesn't have yet (by the quick check) and that no keep
    send has finished since they last changed; oldest first."""
    rules, kept = load(udid), _kept(udid)
    roots = [Path(k) for k in rules.keep if Path(k).is_dir()]
    out = []
    for a in albumfolders.missing(roots, snapshot if isinstance(snapshot, dict) else None):
        done = kept.get(os.path.normcase(a.path))
        if done and done == [a.songs, a.changed]:
            continue
        out.append(a)
    return out


def keeps(udid: str, folder: str) -> bool:
    """Whether a folder lies under one of the iPod's keep folders."""
    key = os.path.normcase(os.path.normpath(folder))
    return any(
        key == (r := os.path.normcase(os.path.normpath(k))) or key.startswith(r.rstrip(os.sep) + os.sep)
        for k in load(udid).keep
    )
