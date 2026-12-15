"""Auto-import's routes in the local API (Plugin.routes), at /api/plugin/auto_import/<name>, behind the checks every
route has (host, origin, token, size, JSON, and every path a request names checked like every path from the window):

  GET incoming   the New list (it was GET /api/incoming before 15 Dec 2026): the album folders waiting in the
                 incoming folder (Settings' file_from), newest first, each with on_ipod (the main iPod has it already),
                 sending (a job for it is queued, waiting or running), kept_off (a plugin says it isn't for the iPod)
                 and what Apple's catalogue said (readycheck.py), and the zips waiting
  GET art/<key>  the cover of one of them, a small square (?s= its size), found by its key (rows.new_key) in the list
                 so no path comes from the request; kept in the plugin's own folder"""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import imports, jobs, library
from ...devices import main as main_device
from ..base import Route
from . import listing, readycheck, rows

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)


def incoming(host: Host, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """GET incoming, the New list: the album folders waiting in the incoming folder (Settings' file_from), newest first,
    each with on_ipod (the main iPod has it already) and sending (a job for it is queued, waiting or running)."""
    manager = host.runtime.manager
    root = str(host.settings.get("file_from") or "")
    # the main iPod; before one is chosen, the one shown, where Send puts an album then (14 Dec 2026: with no main
    # iPod an album just sent stayed in Activity's Ready to import, checked against no iPod at all)
    udid = main_device.main()[0] or manager.shown or ""
    out: dict[str, Any] = {"folder": root, "albums": [], "loose": 0}
    if root and Path(root).is_dir():
        out = listing.waiting(Path(root), manager.library_of(udid) if udid else None)
    busy = {
        os.path.normcase(str(j.params.get("folder") or "")): j.state
        for j in manager.list_jobs()
        if j.kind in ("send", "preview") and j.state in jobs.ACTIVE
    }
    albums: list[dict[str, Any]] = out["albums"]
    # what the plugins say isn't for the iPod (chart packs kept there for remixes): Ready to import leaves it out
    # A folder of several albums is asked about too, and what is said of it is said of each album in it: a chart
    # pack of weekly albums is named in the chart folders by the pack's folder, not by each week's (14 Dec 2026)
    asked = [Path(str(a["path"])) for a in albums if not a.get("on_ipod")]
    outer = {Path(str(a["path"])).parent for a in albums if a.get("within") and not a.get("on_ipod")}
    off = host.runtime.kept_off(asked + sorted(outer))
    for a in albums:
        key = os.path.normcase(str(a["path"]))
        a["sending"] = busy.get(key)
        up = os.path.normcase(str(Path(str(a["path"])).parent)) if a.get("within") else ""
        a["kept_off"] = off.get(key) or (off.get(up) if up else None)
    # only albums Apple's catalogue knows are offered (the owner, 14 Dec 2026): what it says, and how many wait
    check = readycheck.checker(host.runtime)
    out["apple"] = check.mark(albums)
    if root and Path(root).is_dir():
        check.forget_gone(albums)
    unzipping = {os.path.normcase(str(j.params.get("zip"))) for j in manager.list_jobs() if j.kind == "unzip"}
    zs: list[dict[str, Any]] = out.get("zips") or []
    for z in zs:
        z["unzipping"] = os.path.normcase(str(z["path"])) in unzipping
    out.update(ipod=udid, ipod_name=main_device.label(udid) if udid else "", set=bool(root))
    return out


def art(host: Host, body: dict[str, Any]) -> Path | None:
    """GET art/<key>: the cover of an album folder waiting in the incoming folder, for its row in Activity's Ready to
    import (14 Dec 2026): found by its key in the list, so, as for an import's, no path comes from the request."""
    out = incoming(host)
    albums: list[dict[str, Any]] = out.get("albums") or []
    key = (body.get("parts") or [""])[0]
    folder = next((str(a["path"]) for a in albums if rows.new_key(a["path"]) == key), None)
    found = imports.cover(Path(folder)) if folder and Path(folder).is_dir() else None
    if found is None:
        return None
    data, changed = found
    side = max(40, min(360, int(body.get("s") or 120)))
    # named by the folder the list found, never by anything in the request
    name = hashlib.sha256(os.path.normcase(str(folder)).encode("utf-8")).hexdigest()[:24]
    dest = host.state_dir / "covers" / f"{name}_{side}.jpg"
    try:
        if not dest.exists() or dest.stat().st_mtime < changed:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(library._thumb(data, side, quality=82))
    except OSError as e:
        log.debug("cover of a new album not cached: %s", e)
        return None
    return dest


ROUTES = (
    Route("incoming", "GET", incoming),
    Route("art", "GET", art, file=True, parts=(r"[0-9a-f]{16}",)),
)
