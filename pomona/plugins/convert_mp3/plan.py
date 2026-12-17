"""The plan a drop makes (a Proposal, waiting for Go): which songs of which album folders become 320 kbps MP3s and
where, that the originals then move to _to_delete, and the send to the iPod shown. A lossy source is said plainly:
320 kbps keeps everything it has, and can't bring back what its format already lost.

The MP3 folder is the plugin's own setting when it names one, else the incoming folder while Auto-import is on
(Settings, Auto-import; 15 Dec 2026: the incoming folder is that plugin's): where a new album waits to be sent, and is
filed from. What would stop the job (no MP3 folder, two songs
that would take one name, a folder that can't move whole) is a note in the plan, so the owner sees it before Go."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from ...core import fsutil
from ...core import mp3encode as encode
from .. import registry
from ..base import MAX_TEXT, Proposal, Step
from . import folders
from .albums import MAX_ALBUMS, Album

KIND = "convert"
NO_FOLDER = (
    "No folder for the MP3s yet: set this plugin's MP3 folder (or switch on Auto-import and set its incoming folder), "
    "then press Go."
)
SET_FOLDER = (
    "Set this plugin's MP3 folder (or switch on Auto-import and set its incoming folder): converted albums go there."
)


def destination(settings: Mapping[str, object]) -> Path | None:
    """The MP3 folder: the plugin's own setting, else the incoming folder while Auto-import is on; None when neither is
    set and there."""
    for f in (settings.get("folder"), registry.own_setting("auto_import", "file_from")):
        if isinstance(f, str) and f and os.path.isdir(f):
            return Path(f)
    return None


def cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def songs(n: int) -> str:
    return f"{n} song" if n == 1 else f"{n} songs"


def listed(names: Iterable[str]) -> str:
    """Names joined as a sentence says them: "FLAC", "FLAC and AAC", "FLAC, WAV and AAC"."""
    xs = list(dict.fromkeys(names))
    if len(xs) < 2:
        return "".join(xs)
    return f"{', '.join(xs[:-1])} and {xs[-1]}"


def lossy(albums: list[Album]) -> str:
    """What a plan says about lossy formats ("" when none is): plainly, what 320 kbps does and doesn't do."""
    names = list(dict.fromkeys(n for a in albums for n in a.lossy))
    if not names:
        return ""
    if len(names) == 1:
        return (
            f"{names[0]} is a lossy format: {encode.BITRATE} kbps MP3 keeps everything these songs have, but can't "
            f"bring back what {names[0]} already lost."
        )
    return (
        f"{listed(names)} are lossy formats: {encode.BITRATE} kbps MP3 keeps everything these songs have, but can't "
        "bring back what those formats already lost."
    )


def problems(a: Album, dest: Path | None) -> list[str]:
    """What stops the job for this album (it refuses before converting anything), in the owner's words."""
    out = [f"{c}: keep one of them" for c in a.clashes[:1]]
    if len(a.clashes) > 1:
        out[0] += f" ({len(a.clashes) - 1} more like it)"
    if why := folders.why_not_movable(a.folder, dest):
        out.append(f"it can't go to _to_delete whole ({why}): put its songs in a folder of their own and drop that")
    return out


def _notes(a: Album, dest: Path | None) -> list[Step]:
    said = problems(a, dest)
    if a.nested:
        sub, n = a.nested[0]
        more = f" (and {len(a.nested) - 1} more folders with songs)" if len(a.nested) > 1 else ""
        said.append(f"{sub} in it holds {songs(n)}{more}: they go to _to_delete with it, not converted")
    return [Step("note", cut(f"{a.name}: {'; '.join(said)}."))] if said else []


def _album_steps(a: Album, dest: Path | None) -> list[Step]:
    if not a.convert:
        return [Step("send", cut(f"{a.name} has MP3s only: sent as it is"), str(a.folder))]
    what = f"{songs(len(a.convert))} ({listed(a.formats)}) to {encode.BITRATE} kbps MP3, tags and cover carried over"
    if a.mp3s:
        what += f"; {songs(len(a.mp3s))} already MP3, copied as {'it is' if len(a.mp3s) == 1 else 'they are'}"
    into = str(folders.planned(dest, a.folder)) if dest else ""
    away = f"Once its MP3s are checked, {a.name} moves to _to_delete whole, with its other files: nothing is deleted"
    return [
        *_notes(a, dest),
        Step("convert", cut(f"{a.name}: {what}"), str(a.folder), into),
        Step("move", cut(away), str(a.folder), str(fsutil.to_delete_dir(a.folder))),
    ]


def proposal(dropped: Path, albums: list[Album], dest: Path | None, ipod: str) -> Proposal:
    """The plan for a dropped folder whose albums have songs to convert (albums.find)."""
    ordered = sorted(albums, key=lambda a: not a.convert)  # those with songs to convert first, in folder order
    planned, left = ordered[:MAX_ALBUMS], ordered[MAX_ALBUMS:]
    todo = [a for a in planned if a.convert]
    n = sum(len(a.convert) for a in todo)
    one = len(planned) == 1
    name = planned[0].name if one else dropped.name
    steps = [Step("note", NO_FOLDER)] if dest is None else []
    if said := lossy(todo):
        steps.append(Step("note", said))
    for a in planned:
        steps += _album_steps(a, dest)
    if left:
        steps.append(Step("note", f"{len(left)} more album folders in it are left as they are: drop them after these."))
    sent = f"Send {name} to {ipod}" if one else f"Send each album to {ipod} once its MP3s are in place"
    steps.append(Step("send", cut(f"{sent}: Pomona's import cleans the tags and checks it, as for any album")))
    where = str(folders.planned(dest, todo[0].folder)) if dest and len(todo) == 1 else str(dest or "the MP3 folder")
    summary = (
        f"{listed(f for a in todo for f in a.formats)} to {encode.BITRATE} kbps MP3, into {where}. The originals move "
        f"to _to_delete once the MP3s are checked; then {'it is' if one else 'each album is'} sent to {ipod}."
    )
    return Proposal(
        key=cut(f"convert|{dropped}"),
        title=cut(f"Convert {songs(n)} of {name} to {encode.BITRATE} kbps MP3"),
        summary=cut(summary),
        steps=steps,
        kind=KIND,
        params={"folder": str(dropped), "albums": [str(a.folder) for a in planned], "songs": n},
    )
