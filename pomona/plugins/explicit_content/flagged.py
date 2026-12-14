"""Explicit content's plans (its watch, every WATCH_EVERY seconds): the songs an import flagged as maybe explicit
(Apple's catalogue or the lyrics screen) that wait in their folder unscanned, one plan per import, to scan just those
songs. The plans show in its Cleanup tab with Go and Skip; with the plugin's hands-off switch on they start as soon as
they are found, so the scan runs in the background and its results (the words it heard, how sure it is, what the
lyrics say, the edit it suggests) wait in the listening queue (3 Dec 2026).

A plan is made only while the audio scan is switched on and set up (a scan without the worker would check Apple's
flag and the lyrics again, which the import did already), only for songs not scanned yet (a scan that stopped is
started again from the tab or the review, never on its own), and only once for the same songs (Host.known)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import MAX_STEPS, MAX_TEXT, ActivityNote, Proposal, Step

if TYPE_CHECKING:
    from ...imports import Flagged
    from ..runtime import Host

WATCH_EVERY = 20.0  # seconds between looks (Plugin.watch_every)


def plans(host: Host) -> list[Proposal]:
    """A plan for each import whose flagged songs wait in its folder unscanned (see the module's docstring)."""
    from ... import config, imports, jobs
    from .explicit import service

    if config.settings().get("explicit_scan") is not True or service.worker_setup()[0] is None:
        return []
    manager = host.runtime.manager
    scans = [(j.params, j.started) for j in manager.list_jobs() if j.kind == "explicit.scan" and j.state in jobs.ACTIVE]
    scanning = service.scanning_in(scans)
    out = []
    for imp in imports.flagged(manager):
        folder = Path(imp["folder"])
        st = service.songs(folder, imp["files"], scanning)["songs"]
        todo = [str(s["file"]) for s in st if isinstance(s, dict) and s.get("status") == "not_scanned"]
        if not todo:
            continue
        key = "scan|" + hashlib.sha256(json.dumps([str(folder), sorted(todo)]).encode()).hexdigest()[:24]
        if host.known(key):
            continue
        out.append(_plan(key, imp, folder, todo))
    return out


def _plan(key: str, imp: Flagged, folder: Path, todo: list[str]) -> Proposal:
    name = " - ".join(x for x in (imp["album_artist"], imp["album"]) if x) or folder.name
    n = len(todo)
    songs = f"{n} flagged song{'s' if n != 1 else ''}"
    why = "; ".join(r for r in imp["reasons"] if r)
    steps = [Step("note", _clip(f), str(folder / f)) for f in todo[: MAX_STEPS - 1]]
    steps.append(Step("note", "The results wait in the album's row in Activity, ready to listen to"))
    return Proposal(
        key=key,
        title=_clip(f"Scan {songs} of {name}"),
        summary=_clip(f"The import flagged them as maybe explicit: {why}" if why else "The import flagged them"),
        steps=steps,
        kind="scan",
        params={"folder": str(folder), "files": todo},
    )


# What a flagged song still waiting needs, as Activity's line says it (an unsettled status: service.OPEN)
_NEEDS = {
    "listen": "waiting for a listen",
    "approved": "approved, clean version to make",
    "failed": "scan stopped",
    "unreadable": "couldn't be read",
    "not_scanned": "not scanned yet",
}


def activity(host: Host) -> list[ActivityNote]:
    """A note for each import whose flagged songs still wait in its folder (imports.flagged), for its row in Activity
    (Plugin.activity, 14 Dec 2026): the row opens on this plugin's panel, and while a song waits for the owner (a
    listen, a clean version to make, a scan that stopped, or one not scanned with no scan coming) the row needs them,
    so a sent album held from filing by its flagged songs is in Needs you. A scan under way makes it busy instead."""
    from ... import imports, jobs
    from .explicit import service

    manager = host.runtime.manager
    scans = [(j.params, j.started) for j in manager.list_jobs() if j.kind == "explicit.scan" and j.state in jobs.ACTIVE]
    scanning = service.scanning_in(scans)
    out = []
    for imp in imports.flagged(manager):
        st = service.songs(Path(imp["folder"]), imp["files"], scanning)["songs"]
        counts: dict[str, int] = {}
        for x in st:
            if isinstance(x, dict) and isinstance(x.get("status"), str):
                counts[x["status"]] = counts.get(x["status"], 0) + 1
        todo = {k: n for k, n in counts.items() if k in _NEEDS}
        busy = counts.get("scanning", 0)
        if todo:
            what = ", ".join(f"{n} {_NEEDS[k]}" for k, n in todo.items())
            line = f"Flagged as maybe explicit: {what}" + (f"; {busy} being scanned" if busy else "")
        elif busy:
            line = f"Scanning {busy} flagged song{'s' if busy != 1 else ''}"
        else:
            line = "Its flagged songs are settled: review and send it" if imp["review"] else ""
        out.append(ActivityNote(imp["uid"], _clip(line), need=bool(todo), busy=bool(busy) and not todo, panel=True))
    return out


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."
