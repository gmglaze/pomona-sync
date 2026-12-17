"""What a new store file becomes: read (its songs' tags), asked (the plugins that may want a bought song) and, when one
does, a plan (Proposal) to join it. All of it runs in Host.submit's work, on the runtime's own thread, never in the
watcher's look.

  examine(host, seen)   the file's songs read and each asked of the plugins (registry.bought_song): a song nobody wants
                        is remembered (by path, size and time) and never asked about again, and its file is left exactly
                        where it is, so an album bought new is converted and imported the usual way. A song that is
                        a version of one of the owner's albums gives a plan; one whose album is only on the NAS, or
                        has no such song, is left where it is and named in Activity.
  proposal(...)         the plan: what will be converted, tagged, placed and moved, and the send to the main iPod. It
                        waits for the owner when any song isn't confirmed clean ("Is this the clean version?"); the rest
                        go straight through (hands-off, on by default for this plugin)."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ...core.boughtsong import ABSENT, ELSEWHERE, JOIN, PRESENT, BoughtSong, BoughtUse
from .. import registry
from ..base import MAX_TEXT, Proposal, Step
from . import reader, state
from .deepwatch import Seen

if TYPE_CHECKING:
    from ..runtime import Host

KIND = "join"
STORE_NAMES = {"itunes": "iTunes", "amazon": "Amazon", "other": "the store"}
ASK = "Is this the clean version?"
ASK_GO, ASK_SKIP = "Use it as the clean version", "Leave it"


def cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "\u2026"


def plan_key(seen: Seen) -> str:
    """A plan's key: the file's path hashed (a path can be longer than a key may be), its size and its time."""
    digest = hashlib.sha256(os.path.normcase(seen.path).encode("utf-8")).hexdigest()[:16]
    return f"bought|{digest}|{seen.size}|{int(seen.mtime)}"


def store_name(song: BoughtSong) -> str:
    return STORE_NAMES.get(song.store, "the store")


def examine(host: Host, seen: Seen) -> Proposal | None:
    """Read a new file, ask the plugins about each of its songs, and make the plan to join the ones that are wanted."""
    folder = host.state_dir
    readings, total = reader.read_all(seen.path)
    asked = [(r.song, registry.bought_song(r.song)) for r in readings]
    wanted = [(s, u) for s, u in asked if u is not None and u.action in (JOIN, PRESENT)]
    for s, u in asked:
        if u is not None and u.action in (ELSEWHERE, ABSENT):
            state.result(
                folder,
                f"{plan_key(seen)}|{s.member or s.name}",
                "left",
                _title(s, u),
                _sub(s, u),
                u.note,
                str(u.folder),
            )
    if not wanted:
        state.mark(folder, seen.key, "left" if any(u is not None for _s, u in asked) else "unwanted")
        return None
    return proposal(seen, wanted, total, str(host.settings.get("after") or "to_delete"))


def _title(song: BoughtSong, use: BoughtUse) -> str:
    return use.title or song.title


def _sub(song: BoughtSong, use: BoughtUse) -> str:
    return f"{use.album or song.album} \u00b7 {store_name(song)}"


def proposal(
    seen: Seen, wanted: Sequence[tuple[BoughtSong, BoughtUse]], total: int, after: str = "to_delete"
) -> Proposal:
    """The plan for a file with songs wanted: every step readable on its own. after: the setting for the store file."""
    songs = [s for s, _u in wanted]
    unsure = [(s, u) for s, u in wanted if u.action == JOIN and not u.confirmed]
    joins = [(s, u) for s, u in wanted if u.action == JOIN]
    albums = list(dict.fromkeys(u.album for _s, u in wanted))
    name = _title(*wanted[0]) if len(wanted) == 1 else f"{len(wanted)} songs"
    where = albums[0] if len(albums) == 1 else f"{len(albums)} albums"
    steps: list[Step] = []
    if unsure:
        first = unsure[0]
        steps.append(
            Step(
                "note",
                cut(f"{ASK} {_title(*first)} matches {first[1].album} by {first[1].why}; nothing says it is clean."),
                first[0].path,
            )
        )
    for s, u in wanted:
        steps += _steps(s, u)
    if joins:
        steps.append(
            Step(
                "move",
                cut(
                    "The explicit song goes to _to_delete or stays beside the clean one, as Explicit content's setting "
                    "When a clean version arrives says; Pomona's own clean edit of it goes to _to_delete"
                ),
            )
        )
    if after == "to_delete":
        steps.append(
            Step(
                "move",
                cut("The store file moves to _to_delete in its own folder once everything in it is placed"),
                seen.path,
            )
        )
    if joins:
        steps.append(
            Step(
                "send",
                cut(f"Bring {where} on the main iPod up to date (the clean version takes the explicit one's place)"),
            )
        )
    if unsure:
        title, summary = f"{ASK} {name}", cut(f"{ASK} It matches {where}: use it only if you bought the clean version.")
    else:
        title = f"Bought: {name} joins {where}" if joins else f"Bought: {name} is in {where} already"
        summary = cut(f"{store_name(songs[0])}: {name} is placed in {where}.")
    return Proposal(
        key=plan_key(seen),
        title=cut(title),
        summary=summary,
        steps=steps,
        kind=KIND,
        params={"file": seen.path, "root": seen.root, "total": total, "songs": [s.view() for s in songs]},
        owner_only=bool(unsure),
        go_label=ASK_GO if unsure else "",
        skip_label=ASK_SKIP if unsure else "",
    )


def _steps(song: BoughtSong, use: BoughtUse) -> list[Step]:
    """What happens to one wanted song, in the words a plan uses."""
    if use.action == PRESENT:
        return [Step("note", cut(f"{use.title}: {use.note}; the store file is treated as used"), song.path)]
    return [
        Step("convert", cut(f"{use.title}: made a 320 kbps MP3 and checked it"), song.path),
        Step(
            "tag",
            cut(f"{use.title}: tagged as {use.album} track {use.track or '?'}, its title ending CLEAN"),
            song.path,
            str(use.folder),
        ),
        Step("file", cut(f"{use.title}: placed in {use.album} ({use.why})"), song.path, str(use.folder)),
    ]
