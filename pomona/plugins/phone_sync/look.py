"""A look at a phone that is plugged in: where its kept folders are, what it lacks, and the plan for it (a Proposal the
plugin's page shows with Go). The first plan for a phone always waits for the owner's Go (owner_only), whatever
hands-off says, because its Go also confirms the folder Pomona found on the phone; later plans go straight through
when the plugin is hands-off."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from ..base import MAX_STEPS, MAX_TEXT, Proposal, Step
from . import phones, tree
from .adb import Adb, Device, phone_path
from .options import Options


@dataclass
class Survey:
    """Both sides of one phone, now."""

    root: str  # the folder on the phone holding the kept folders ("Music/Gym")
    found: tree.Root | None  # what the look found there, when it looked (no folder set or confirmed)
    first: bool  # the folder isn't confirmed yet: the plan's Go confirms it
    local: dict[str, tree.FileInfo]
    phone: dict[str, tree.FileInfo]
    plan: tree.Plan


def root_for(adb: Adb, dev: Device, opts: Options, known: phones.Phone | None) -> tuple[str, tree.Root | None, bool]:
    """(folder on the phone, what was found there, whether it still needs confirming): the folder Settings names, else
    the one confirmed for this phone, else the one that holds the most kept folders (DEFAULT_ROOT when none does)."""
    if opts.phone_folder:
        return opts.phone_folder, None, False
    if known is not None and known.confirmed:
        return known.root, None, False
    found = tree.find_root(adb.dirs(dev.serial), opts.folders)
    return (found.rel if found else tree.DEFAULT_ROOT), found, True


def as_on_phone(adb: Adb, dev: Device, root: str, folders: tuple[str, ...]) -> list[str]:
    """The kept folders' names as the phone spells them, where it has them in another case ("BOXING" for "Boxing"): a
    phone's shared storage may or may not tell them apart, so the phone's own spelling is listed."""
    base = phone_path(root)
    have = {d.rpartition("/")[2].casefold(): d.rpartition("/")[2] for d in adb.dirs(dev.serial, base, 1) if d != base}
    return [have.get(f.casefold(), f) for f in folders]


def survey(adb: Adb, dev: Device, opts: Options, state: Path, root: str = "") -> Survey:
    """Look at both sides. root: the folder to use (a plan's, when its job runs), else root_for decides."""
    if opts.source is None:
        raise ValueError("Phone sync has no folder to copy from: set Copy from in its Settings")
    if root:
        where, found, first = root, None, False
    else:
        where, found, first = root_for(adb, dev, opts, phones.load(state).get(dev.serial))
    local = tree.local_files(opts.source, opts.folders)
    on_phone = adb.files(dev.serial, phone_path(where), as_on_phone(adb, dev, where, opts.folders))
    return Survey(where, found, first, local, on_phone, tree.plan(local, on_phone))


def _cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def proposal(dev: Device, sv: Survey, opts: Options) -> Proposal | None:
    """The plan for this phone, or None when it has everything and its folder is confirmed."""
    pl = sv.plan
    if not pl.copies and not sv.first:
        return None
    where = sv.root or "its storage"
    steps: list[Step] = []
    if sv.first:
        if sv.found is not None:
            holds = ", ".join(sv.found.holds)
            steps.append(Step("note", _cut(f"Use {where} on {dev.name}: it holds {holds} already. Go confirms it.")))
        else:
            steps.append(
                Step(
                    "note",
                    _cut(
                        f"No folder on {dev.name} holds {', '.join(opts.folders)} yet: they go into {where}. To use "
                        "another folder, set Folder on the phone in Settings before Go."
                    ),
                )
            )
    albums = tree.by_album(pl.copies)
    room = MAX_STEPS - len(steps) - 1
    for folder, n, size in albums[:room]:
        steps.append(
            Step(
                "copy",
                _cut(f"{folder}: {tree.files_text(n)}, {tree.size_text(size)}"),
                str(opts.source / folder) if opts.source else "",
                f"{dev.name}: {phone_path(sv.root, folder)}",
            )
        )
    if len(albums) > room:
        rest = albums[room:]
        n, size = sum(a[1] for a in rest), sum(a[2] for a in rest)
        steps.append(Step("copy", f"and {len(rest)} more folders: {tree.files_text(n)}, {tree.size_text(size)}"))
    if not pl.copies:
        steps.append(Step("note", f"{dev.name} has everything already ({tree.files_text(pl.same)})."))
    new = sum(1 for c in pl.copies if c.why == "new")
    changed = len(pl.copies) - new
    what = ", ".join(x for x in (f"{new} new" if new else "", f"{changed} changed" if changed else "") if x)
    if pl.copies:
        title = f"Copy {tree.files_text(len(pl.copies))} ({tree.size_text(pl.bytes)}) to {dev.name}"
        summary = f"{what}, into {where}. {tree.files_text(pl.same)} there already."
    else:
        title = f"Use {where} on {dev.name} for phone sync"
        summary = f"{dev.name} has every file already. Go confirms the folder."
    if pl.extra:
        summary += f" {tree.files_text(len(pl.extra))} only on the phone, left as they are."
    return Proposal(
        key=f"copy:{dev.serial}:{sv.root}:{pl.digest()}",
        title=_cut(title),
        summary=_cut(summary),
        steps=steps,
        kind="copy",
        params={"serial": dev.serial, "name": dev.name, "root": sv.root, "confirm": sv.first},
        owner_only=sv.first,
    )


def note_seen(state: Path, dev: Device, sv: Survey | None = None) -> None:
    changes: dict[str, object] = {"name": dev.name, "seen": time.time()}
    if sv is not None and not sv.plan.copies and not sv.first:
        changes["up_to_date"] = time.time()
    phones.update(state, dev.serial, **changes)
