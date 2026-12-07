"""The Archive plugin's plans (Proposals: each waits for Go, unless the plugin is hands-off):

  first  an album's first copy: where it goes and why (place.py), the folders that makes, its files and their size
  sync   an album copied before brought in line with this PC's folder: each file to copy (new or changed here) and
         each to move to the archive's _to_delete (this PC's folder no longer has it)

A plan's key names its pair (pairs.py), for a sync the files the folder has now (names, sizes and times), and the
pair's tries (bumped when a job found the archive out of reach). So the same thing is never proposed twice
(Host.known), a skipped sync isn't proposed again until the folder changes again, and a plan whose job found the
archive out of reach is made again once it is back. What is there when a plan's job runs is what it copies."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from ...core import fsutil
from ..base import MAX_STEPS, MAX_TEXT, Proposal, Step
from .pairs import Pair
from .place import Spot

KIND_FIRST, KIND_SYNC = "copy", "sync"
Listing = Mapping[str, tuple[int, int]]


def clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB" if n else "0 MB"


def first_key(pair: Pair) -> str:
    """An album's first copy, or (a pair whose copy has gone from the archive) its copy made again after the last."""
    if pair.archive:
        return f"again|{pair.id}|{int(pair.copied)}|{pair.tries}"
    return f"first|{pair.id}|{pair.tries}"


def sync_key(pair: Pair, now: Listing) -> str:
    digest = hashlib.sha256(json.dumps(sorted(now.items())).encode()).hexdigest()[:24]
    return f"sync|{pair.id}|{digest}|{pair.tries}"


def first(pair: Pair, root: Path, spot: Spot, files: Listing, there: Listing | None = None) -> Proposal:
    """The plan for an album's first copy into the archive; there: the files of a copy of it already in the archive
    under its own name (mirror.same_album), which is brought in line with this PC's folder instead."""
    name = pair.name
    if there is not None:
        return _adopt(pair, spot, files, there)
    dest = fsutil.free_name(spot.folder, name) if spot.folder.is_dir() else spot.folder / name
    steps = [Step("note", clip(spot.why[:1].upper() + spot.why[1:]))]
    if pair.archive:
        steps.append(Step("note", clip(f"Its copy in the archive isn't at {pair.archive} any more: copied again")))
    if made := spot.made(root):
        steps.append(Step("note", clip(f"New in the archive: {', '.join(made)}")))
    if dest.name != name:
        steps.append(
            Step("note", clip(f"{spot.folder.name} has another folder named {name}: this one goes in as {dest.name}"))
        )
    total = sum(s for s, _t in files.values())
    what = f"{count(len(files), 'file')}, {size(total)}"
    steps.append(
        Step("archive", clip(f"Copy {name} ({what}), each file checked against this PC's"), pair.pc, str(dest))
    )
    steps.append(
        Step(
            "note",
            "Put together under a temporary name and renamed into place once every file is checked: nothing on this "
            "PC changes, and nothing in the archive is written over",
        )
    )
    return Proposal(
        key=first_key(pair),
        title=clip(f"Copy {name} to the archive"),
        summary=clip(f"Into {dest.parent}: {what}."),
        steps=steps,
        kind=KIND_FIRST,
        params={"pair": pair.id, "pc": pair.pc},
    )


def _adopt(pair: Pair, spot: Spot, files: Listing, there: Listing) -> Proposal:
    """The plan for an album the archive has already, under its own name, though Pomona made no record of it: brought
    in line with this PC's folder, the files both have compared and copied only where they differ."""
    name, dest = pair.name, spot.folder / pair.name
    new, both, extra = sorted(set(files) - set(there)), set(files) & set(there), sorted(set(there) - set(files))
    steps = [
        Step("note", clip(spot.why[:1].upper() + spot.why[1:])),
        Step("note", clip(f"{name} is in the archive already: brought in line with this PC's, not copied again")),
        Step(
            "archive",
            clip(
                f"Copy {count(len(new), 'file')} it hasn't, and of the {count(len(both), 'file')} both have, only "
                "those that differ (each checked against this PC's)"
            ),
            pair.pc,
            str(dest),
        ),
    ]
    if extra:
        shown = ", ".join(extra[:5]) + (f" and {len(extra) - 5} more" if len(extra) > 5 else "")
        steps.append(Step("note", clip(f"Moved to the archive's _to_delete, as this PC's folder hasn't them: {shown}")))
    steps.append(
        Step("note", "A file it replaces in the archive moves to the archive's _to_delete first: nothing is deleted")
    )
    return Proposal(
        key=first_key(pair),
        title=clip(f"Bring {name} in the archive in line with this PC's"),
        summary=clip(f"In {dest.parent}: {count(len(new), 'file')} to copy, {count(len(both), 'file')} to compare."),
        steps=steps,
        kind=KIND_FIRST,
        params={"pair": pair.id, "pc": pair.pc},
    )


def sync(pair: Pair, now: Listing, todo: list[str], gone: list[str]) -> Proposal:
    """The plan that brings an album's copy in the archive in line with this PC's folder."""
    archive = Path(pair.archive)
    away = fsutil.to_delete_dir(archive)
    steps = [
        Step(
            "copy",
            clip(f"Copy {rel}" + ("" if rel in pair.files else " (new)")),
            str(Path(pair.pc) / rel),
            str(archive / rel),
        )
        for rel in todo
    ]
    steps += [
        Step(
            "move",
            clip(f"Move {rel} to the archive's _to_delete: this PC's folder no longer has it"),
            str(archive / rel),
            str(away / rel),
        )
        for rel in gone
    ]
    if len(steps) > MAX_STEPS - 1:
        left = len(steps) - (MAX_STEPS - 2)
        steps = [*steps[: MAX_STEPS - 2], Step("note", f"And {left} more like these")]
    steps.append(
        Step("note", "A file it replaces in the archive moves to the archive's _to_delete first: nothing is deleted")
    )
    what = [count(len(todo), "file") + " to copy"] if todo else []
    what += [count(len(gone), "file") + " to move to the archive's _to_delete"] if gone else []
    return Proposal(
        key=sync_key(pair, now),
        title=clip(f"Bring {pair.name} up to date in the archive"),
        summary=clip(f"{' and '.join(what).capitalize()}, so its copy in {archive.parent} matches this PC's again."),
        steps=steps,
        kind=KIND_SYNC,
        params={"pair": pair.id, "pc": pair.pc},
    )
