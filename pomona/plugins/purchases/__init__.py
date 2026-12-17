"""Store purchases, one of Pomona's own plugins (id "purchases"): a clean version you buy joins its album by itself (17
Dec 2026, owner: "He clicks the $ ... buys it in iTunes (or on Amazon or another store), and the clean song should then
replace the explicit one in its album and on the iPod by itself"). Today a bought single would be imported as a new
one-song album ("Cike Cike - Single"), and the album would keep its explicit song and its $.

  folders.py    where a store saves: iTunes' media folder and Downloads by default, found as Windows says (the Music and
                Downloads known folders), and the setting that names them
  deepwatch.py  the look at those folders: only songs that appeared after it was switched on, listed and stat'ed, never
                read, settled, and no more often than once a minute
  reader.py     a store file's songs read as tags only (BoughtSong): Apple's ids and rating, Amazon's song id, never the
                buyer's account fields
  look.py       a new file read and asked about (the plugins' bought_song hook), and the plan to join the songs wanted
  job.py        its one job, purchases.join: the MP3 made with the core encoder (core/mp3encode.py), the plugin that
                wanted the song places it (join_bought), the store file moved, the album sent to the main iPod
  state.py      what it remembers in its state folder: when each folder was first looked at, the files dealt with, and
                the outcomes Activity shows
  rows.py       those outcomes as Activity rows

It decides nothing about clean versions itself: the plugins switched on are asked whether they want a bought song
(Plugin.bought_song), and the one that does places it (Plugin.join_bought). Explicit content answers, from its records
of the owner's albums and their offers. A song nobody wants is left exactly where it is, so a new album bought is still
converted and imported the usual way. Joins go straight through (hands-off is on for this plugin until the owner turns
it off), except a song that matches without being confirmed clean, which asks "Is this the clean version?". Apple
Music's copy-protected files (.m4p) are never taken. Nothing is ever deleted, and nothing leaves the computer."""

from __future__ import annotations

import functools
import importlib
import os
import time
from typing import TYPE_CHECKING, Any

from ...jobs import mp3tools
from ..base import JobKind, Plugin, Proposal, Setting, Status
from . import deepwatch, folders, look, rows, state

if TYPE_CHECKING:
    from ..runtime import Host, JobContext


def _join(ctx: JobContext) -> dict[str, object]:
    from . import job

    return job.run(ctx)


def _songs(p: Any) -> int:
    n = p.get("songs")
    return len(n) if isinstance(n, list) else 0


class Purchases(Plugin):
    id = "purchases"
    name = "Store purchases"
    description = (
        "Watches the folders a store saves to (iTunes' media folder and Downloads by default). A clean version you "
        "buy of a song you have is made a 320 kbps MP3, replaces the explicit one in its album, and the iPod follows."
    )
    part_of_pomona = True
    hands_off_default = True  # the joins go straight through (owner, 13 Dec 2026, for Convert to MP3: no manual Go)
    watch_every = 30.0
    settings = (
        Setting(
            "folders",
            "Folders a store saves to",
            "iTunes saves purchases in its media folder (Edit > Preferences > Advanced shows where); add your Amazon "
            "Music app's download folder, or any folder a store saves to. One a line. Only songs that appear after "
            "this plugin was switched on are taken.",
            "lines",
            folders.default_text(),
        ),
        Setting(
            "after",
            "After a song is joined",
            "iTunes will show a song moved away as missing; remove it from iTunes' library if you like.",
            "choice",
            "to_delete",
            choices=(("to_delete", "Move it to _to_delete"), ("leave", "Leave it where it is")),
        ),
    )
    jobs = (JobKind("join", "Join a bought song", _join, lane="purchases", songs=_songs),)

    def __init__(self) -> None:
        self._watches: dict[str, deepwatch.DeepWatch] = {}

    def watch(self, host: Host) -> list[Proposal]:
        """A look at each folder: the new settled files are read and asked about off this look (Host.submit)."""
        now = time.time()
        for folder in folders.chosen(host.settings.get("folders")):
            key = os.path.normcase(os.path.normpath(folder))
            w = self._watch(key, folder, state.since(host.state_dir, key, now))
            for seen in w.look(now):
                if not state.seen(host.state_dir, seen.key):
                    host.submit(functools.partial(self._examine, host, seen), look.plan_key(seen))
        return []

    def _watch(self, key: str, folder: Any, since: float) -> deepwatch.DeepWatch:
        w = self._watches.get(key)
        if w is None or w.since != since:
            w = self._watches[key] = deepwatch.DeepWatch(folder, since)
        return w

    @staticmethod
    def _examine(host: Host, seen: deepwatch.Seen) -> Proposal | None:
        try:
            return look.examine(host, seen)
        except Exception:
            state.mark(host.state_dir, seen.key, "left")  # not asked again: a file it can't read stays as it is
            raise

    def status(self, host: Host) -> Status:
        chosen = folders.chosen(host.settings.get("folders"))
        there = [str(f) for f in chosen if f.is_dir()]
        gone = [f"not found: {f}" for f in chosen if not f.is_dir()]
        line = "Watching " + ", ".join(there) if there else "No folder to watch"
        needs = [mp3tools.NO_FFMPEG] if mp3tools.find() is None else []
        return Status(line=line + (f" ({'; '.join(gone)})" if gone else ""), needs=tuple(needs))

    def activity_rows(self, host: Host) -> list[dict[str, Any]]:
        return rows.rows(host.state_dir)

    def selfcheck(self) -> list[str]:
        out = []
        for m in ("folders", "deepwatch", "reader", "look", "job", "state", "rows"):
            name = f"{__package__}.{m}"
            try:
                importlib.import_module(name)
            except Exception as e:  # noqa: BLE001 - every import that fails is listed, whatever it raises
                out.append(f"{name} ({type(e).__name__}: {e})")
        return out
