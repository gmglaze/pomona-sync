"""What a drop on the window becomes: each dropped path classified by the file system (never by its name: a folder
called "Vol. 2" is a folder), then turned into imports (POST /api/drop, server.App.drop).

  folder   with mp3s directly in it: that album; with album folders under it instead (no mp3 directly inside): each
           of them, to MAX_DEPTH levels; with neither: skipped
  mp3      grouped by the folder each sits in: one import per folder, of just those songs
  zip      an "unzip" job: extracted (pomona/zips.py) into a new folder, then each album folder in it imported as a
           drop's would be; a zip with no mp3 album in it is skipped with the reason
  other    skipped, and said so

Plugins see the items first (pomona/plugins: a plugin recognises its own zips or folders); what they take is not
imported here. One drop makes at most MAX_ALBUMS imports; the rest are skipped with a reason.

An import is what a drop or Import does: with "Import without review" on, a send that goes straight onto the iPod
unless something needs the owner (params auto, jobs/concerns.py); with it off, a preview for the review sheet."""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import config, jobs, zips
from .core.models import JSONObject
from .plugins.base import DropItem

MAX_DEPTH = 4  # how deep a dropped folder is looked into for album folders
MAX_ALBUMS = 200  # imports one drop may make


def classify(path: str) -> DropItem:
    """A dropped path as the file system says it is."""
    try:
        if os.path.isdir(path):
            return DropItem(path, "folder")
        if os.path.isfile(path):
            low = path.lower()
            if low.endswith(".mp3"):
                return DropItem(path, "mp3")
            if low.endswith(".zip") and zipfile.is_zipfile(path):
                return DropItem(path, "zip")
            return DropItem(path, "other")
    except OSError:
        pass  # unreadable: reported as missing below
    return DropItem(path, "missing")


@dataclass
class Plan:
    """What a drop's items become: the imports (each an import body: folder, and files for a selection of songs),
    the zips to extract, and what is skipped (path, why)."""

    imports: list[JSONObject] = field(default_factory=list)
    zips: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)

    def skip(self, path: str, why: str) -> None:
        self.skipped.append({"path": path, "name": Path(path).name or path, "why": why})


WHY = {
    "other": "not a folder, a song or a zip",
    "missing": "not there any more",
}


def plan(items: list[DropItem]) -> Plan:
    """The imports, zips and skipped items of a drop (after the plugins took theirs)."""
    out = Plan()
    songs: dict[str, list[str]] = {}
    for it in items:
        if it.kind == "folder":
            _folder(Path(it.path), out)
        elif it.kind == "mp3":
            songs.setdefault(os.path.dirname(it.path), []).append(os.path.basename(it.path))
        elif it.kind == "zip":
            lk = zips.look_cached(it.path)
            if lk.why:
                out.skip(it.path, lk.why)
            elif not lk.albums:
                out.skip(it.path, "no mp3 album in it")
            else:
                out.zips.append(it.path)
        else:
            out.skip(it.path, WHY.get(it.kind, "not something Pomona imports"))
    for folder, files in songs.items():
        out.imports.append({"folder": folder, "files": sorted(set(files))})
    if len(out.imports) > MAX_ALBUMS:
        for extra in out.imports[MAX_ALBUMS:]:
            out.skip(str(extra["folder"]), f"more than {MAX_ALBUMS} albums in one drop: drop fewer at a time")
        out.imports = out.imports[:MAX_ALBUMS]
    return out


def _folder(folder: Path, out: Plan) -> None:
    albums = zips.album_dirs(folder, MAX_DEPTH)
    if not albums:
        out.skip(str(folder), "no songs in it, or in album folders under it")
    out.imports += [{"folder": str(a)} for a in albums]


def import_job(body: JSONObject, what: str) -> jobs.Job:
    """The job an import is: a hands-off send (with "Import without review" on) or a preview for the review sheet.
    A whole folder is the album: songs gone from it leave the iPod too (the owner's call, 27 Nov: "sometimes removal
    is the point"); a selection of files never removes anything."""
    if config.import_without_review():
        mirror = body.get("remove_missing", not body.get("files"))
        return jobs.Job("send", f"Import {what}", {**body, "auto": True, "remove_missing": bool(mirror)})
    return jobs.Job("preview", f"Check {what}", body, device=False)
