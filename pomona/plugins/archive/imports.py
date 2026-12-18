"""Imports from the archive (17 Dec 2026): what asks for one, and the plan or job it becomes.

  claim   a drop of a folder or songs inside the archive folder is taken before the generic import sees it (importing
          straight from a share would write the cleaned tags into the archive, or loop on its own archiving step). One
          plan per album: "Import <album> from the archive", planned off the drop's own thread (listing a share can take
          a while) and going straight through when the plugin is hands-off, else waiting for Go. A folder of album
          folders is each of them; songs are the songs of one folder, a selection.
  route   POST /api/plugin/archive/import {"folder": an album folder in the archive, "files": [song names in it],
          "device": an iPod's id}: the window's import button. The owner asked, so the job is queued now (no plan), for
          the iPod named or the one shown. Anything outside the archive folder is refused, and an archive that can't be
          reached is said at once, with nothing queued.

Both end in the plugin's archive.import job (job.py), which copies the album to this PC and sends the copy."""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import drops, zips
from ..base import Drop, DropItem, Proposal, Route, Step
from . import fetch, plan, staging
from .pairs import key, under

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)

Album = tuple[Path, list[str]]  # an album folder in the archive, and the songs of it chosen ([]: the whole album)


def _root(host: Host) -> Path:
    from . import folder_of

    root = folder_of(host.settings)
    if root is None:
        raise ValueError("No archive folder is set: set it in the Archive plugin's settings")
    return root


def inside(path: str | os.PathLike[str], root: Path) -> bool:
    """Whether a path is in the archive folder (and is not the archive folder itself)."""
    return under(path, root) and key(path) != key(root)


def claim(host: Host, drop: Drop) -> list[tuple[DropItem, Proposal | None]]:
    """The dropped folders and songs inside the archive folder, taken (see the module's docstring). Their plans come
    from the runtime's own thread a moment later."""
    from . import folder_of

    root = folder_of(host.settings)
    if root is None:
        return []
    mine = [it for it in drop.items if it.kind in ("folder", "mp3") and inside(it.path, root)]
    mine += [it for it in drop.items if it.kind == "folder" and key(it.path) == key(root)]  # taken, and refused below
    if mine:
        batch = str(time.time_ns())
        try:
            host.submit(functools.partial(_plans, host, tuple(mine), drop.udid, batch), f"archive-import|{batch}")
        except ValueError as e:
            log.warning("imports from the archive: %s", e)
    return [(it, None) for it in mine]


def albums_in(items: tuple[DropItem, ...], root: Path) -> list[Album]:
    """The albums the dropped items name: each album folder in a dropped folder (the archive folder itself is
    refused: it holds thousands), and the chosen songs of each folder, in the order dropped, without repeats."""
    out: dict[str, Album] = {}
    songs: dict[str, list[str]] = {}
    for it in items:
        if it.kind == "folder" and inside(it.path, root):
            for a in zips.album_dirs(Path(it.path), drops.MAX_DEPTH):
                out.setdefault(key(a), (a, []))
        elif it.kind == "mp3" and inside(it.path, root):
            songs.setdefault(os.path.dirname(it.path), []).append(os.path.basename(it.path))
    for folder, names in songs.items():
        out[key(folder) + "|songs"] = (Path(folder), sorted(set(names)))
    return list(out.values())[: drops.MAX_ALBUMS]


def _plans(host: Host, items: tuple[DropItem, ...], udid: str, batch: str) -> list[Proposal]:
    """The plans for a drop, one per album, made on the runtime's own thread (a listing of a share is slow)."""
    root = _root(host)
    out: list[Proposal] = []
    for folder, songs in albums_in(items, root):
        try:
            out.append(proposal(host, folder, songs, udid, batch))
        except (ValueError, OSError) as e:
            log.warning("imports from the archive: %s skipped: %s", folder.name, e)
    return out


def _size(n: int) -> str:
    return plan.size(n)


def proposal(host: Host, folder: Path, songs: list[str], udid: str, batch: str) -> Proposal:
    """The plan to import an album (or some of its songs) from the archive: what is copied, what the import does, and
    what becomes of the copy. ValueError when there is nothing to import."""
    files = fetch.wanted(folder, songs)
    mp3s = [rel for rel in files if rel.casefold().endswith(fetch.SONG)]
    total = sum(s for s, _t in files.values())
    what = plan.count(len(mp3s), "song") + ", " + _size(total)
    name = folder.name
    title = (
        f"Import {name} from the archive"
        if not songs
        else f"Import {plan.count(len(songs), 'song')} of {name} from the archive"
    )
    digest = hashlib.sha256(f"{key(folder)}|{sorted(songs)}".encode()).hexdigest()[:20]
    where = staging.root_of(host.state_dir)
    steps = [
        Step(
            "copy",
            plan.clip(f"Copy {name} ({what}) to a temporary folder on this PC, each file checked"),
            str(folder),
            str(where),
        ),
        Step(
            "send",
            "Import the copy to the iPod as a dropped album is: its tags and cover checked and cleaned, "
            + ("these songs added" if songs else "an album already there updated in place, plays kept"),
        ),
        Step(
            "note",
            "What the import changes is written to the copy, and then over the archive's files, whose old versions "
            "move to the archive's _to_delete. Nothing changed: nothing is written to the archive",
        ),
        Step("note", "The temporary copy is removed once the archive has every change and no explicit song waits"),
    ]
    return Proposal(
        key=f"import|{batch}|{digest}",
        title=plan.clip(title),
        summary=plan.clip(f"{what}, from {folder.parent}."),
        steps=steps,
        kind="import",
        params={"folder": str(folder), "files": list(songs)},
        udid=udid,
    )


def run_route(host: Host, body: dict[str, Any]) -> dict[str, object]:
    """POST import (see the module's docstring): the job or jobs queued, for the iPod named or the one shown."""
    root = _root(host)
    folder, files = body.get("folder"), body.get("files") or []
    if not isinstance(folder, str) or not folder.strip() or "\x00" in folder:
        raise ValueError("folder must be the path of an album folder in the archive")
    if not isinstance(files, list) or not all(isinstance(f, str) and f.strip() for f in files):
        raise ValueError("files must be a list of song file names")
    if not inside(folder, root):
        raise ValueError(f"{folder} is not inside the archive folder: only the archive's albums are imported from here")
    if not root.is_dir():
        raise ValueError("The archive isn't reachable now: nothing was queued")
    if not Path(folder).is_dir():
        raise ValueError(f"{folder} isn't in the archive any more (or can't be read now): nothing was queued")
    udid = host.runtime.manager.target(body.get("device"))
    albums: list[Album] = (
        [(Path(folder), [str(f) for f in files])]
        if files
        else [(a, []) for a in zips.album_dirs(Path(folder), drops.MAX_DEPTH)]
    )
    if not albums:
        raise ValueError(f"no songs in {Path(folder).name} or in album folders under it: nothing was queued")
    views = []
    for album, songs in albums[: drops.MAX_ALBUMS]:
        fetch.wanted(album, songs)  # a song that isn't there, or no songs: refused now, before anything is queued
        title = f"Import {album.name} from the archive"
        views.append(host.queue("import", {"folder": str(album), "files": songs, "udid": udid}, title))
    return {"jobs": views}


ROUTE = Route("import", "POST", run_route)
