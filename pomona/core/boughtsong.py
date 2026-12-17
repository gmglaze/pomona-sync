"""A song bought from a store, and what Pomona's own plugins make of it (17 Dec 2026, owner: "He clicks the $ (a clean
version for sale), buys it in iTunes ... and the clean song should then replace the explicit one in its album and on the
iPod by itself").

Store purchases (plugins/purchases) watches the folders a store saves to, reads each new song's tags and asks the
plugins switched on, through the "Pomona's own plugins only" hooks of Plugin (bought_song, join_bought), whether they
want it: the way core/albummatch.py lets a matching plugin decide which album a folder is. This module holds what is
passed through those hooks, so the engine and the plugins share one shape and no plugin imports another:

  BoughtSong   what the store file says about the song: where it is, the store, its names and numbers, the store's own
               ids, and what the file says about explicitness
  BoughtUse    what a plugin makes of it: which album folder and which album song it is a version of, why, whether it is
               confirmed clean, and what joining it does (join it, the album has it, the album hasn't it, the album is
               elsewhere)

Both are plain data, so a plan can keep a song as JSON (view, of_view). Nothing here reads a file or writes one."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

STORES = ("itunes", "amazon", "other")
# What the file says about explicitness: Apple's rtng atom (2 clean, 1 or 4 explicit, 0 none), or a store's own
# marker; "unknown" when it says nothing
CLEAN, EXPLICIT, NONE, UNKNOWN = "clean", "explicit", "none", "unknown"
EXPLICITNESS = (CLEAN, EXPLICIT, NONE, UNKNOWN)
# What joining does (BoughtUse.action)
JOIN = "join"  # the song is a version of an album song: placed in the album
PRESENT = "present"  # the album has the song already (it was never explicit, or an official clean copy is there)
ABSENT = "absent"  # the album is the owner's, but has no such song
ELSEWHERE = "elsewhere"  # the album isn't on this computer (the NAS only): Pomona changes nothing there
ACTIONS = (JOIN, PRESENT, ABSENT, ELSEWHERE)


@dataclass(frozen=True)
class BoughtSong:
    """A song in a store's file. path: the file (the zip, for a song in one) and member: the song's name inside the
    zip ("" for a file of its own). store: "itunes", "amazon" or "other". The store's own ids: Apple's track (cnID),
    album (plID) and artist (atID) numbers, 0 for none, and Amazon's song id from its tag comment, "" for none.
    explicitness: "clean", "explicit", "none" or "unknown" (what the file says: Apple's rtng atom)."""

    path: str
    member: str = ""
    store: str = "other"
    artist: str = ""
    album_artist: str = ""
    album: str = ""
    title: str = ""
    track: int = 0
    seconds: float = 0.0
    apple_track: int = 0
    apple_album: int = 0
    apple_artist: int = 0
    amazon_id: str = ""
    explicitness: str = UNKNOWN

    @property
    def name(self) -> str:
        """The song's file name: its member's name inside a zip, else the file's."""
        return (self.member or self.path).replace("\\", "/").rsplit("/", 1)[-1]

    def view(self) -> dict[str, Any]:
        """The song as JSON, for a plan's params."""
        return asdict(self)

    @classmethod
    def of_view(cls, v: object) -> BoughtSong:
        """The song from a plan's params (view's answer); ValueError for anything else."""
        if not isinstance(v, Mapping) or not isinstance(v.get("path"), str):
            raise ValueError("a bought song needs the path of its file")
        have = {f.name for f in fields(cls)}
        got = cls(**{k: x for k, x in v.items() if k in have})
        if got.store not in STORES or got.explicitness not in EXPLICITNESS:
            raise ValueError("a bought song names a store or an explicitness it doesn't know")
        return got


@dataclass(frozen=True)
class BoughtUse:
    """What a plugin makes of a bought song (Plugin.bought_song): action (JOIN, PRESENT, ABSENT or ELSEWHERE), the
    album folder and its album's name, the album song's title (without a marker) and track number as the album has
    it ("04"), why the plugin takes it for that song ("Apple's id for the clean version of Cike Cike", "the same artist,
    title and length"), and whether it is confirmed clean (Apple's own id or rating, or the store's marker). A song
    that matches but isn't confirmed clean is joined only on the owner's say. note: a plain sentence for the row of
    Activity when nothing is joined (ABSENT, ELSEWHERE, PRESENT). plugin: the plugin's id, which the registry fills
    in."""

    action: str
    folder: Path
    album: str = ""
    title: str = ""
    track: str = ""
    why: str = ""
    confirmed: bool = False
    note: str = ""
    plugin: str = ""
