"""What to ask Apple's catalogue about an album folder (14 Dec 2026): the one place that turns a folder's songs into
catalog.lookup_album's arguments, for the import (albumcheck) and for Ready to import (readycheck) alike, so both
read an album the same way.

- Track numbers: numbers that start again partway (a second disc numbered 1 on) are made unique the way the import's
  cleaner numbers them (tagclean.straight_numbers), so the discs' songs don't collapse onto each other's numbers.
- An album with no album or artist tag is read from its folder's name, as the import does (tagclean.folder_album).
- The performers a classical album's folder names ("Mozart- Piano Concerto 18 & 24, Serkin, Abbado, DG") or its
  songs' conductor tag gives, for lookup_album's last routes: Apple sells such an album under its performers, while
  the files name the composer.
- Whether the folder's own artist disagrees with the songs' (a folder named for one act holding another's songs)."""

import re
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import TypedDict

from . import tagclean
from .catalog import ARTIST_SEPARATORS, EDITION, _fold
from .models import CatalogHints, CatalogQuery, LocalTrack

MAX_PERFORMERS = 4


class AlbumAsk(TypedDict):
    """The arguments of catalog.lookup_album for one album folder."""

    artist: str
    album: str
    queries: list[CatalogQuery]
    hints: CatalogHints


def tag_or_folder(folder_name: str, album: str, artist: str) -> tuple[str, str]:
    """(album, artist) with what the songs' tags lack read from the folder's name, as the import does for an untagged
    album ("Eminem - The Death of Slim Shady (Coup de Grace) (2026)": the artist and the album, the bracketed years
    and download notes left out). An artist the folder's name doesn't give stays missing ("")."""
    if album and artist:
        return album, artist
    folder_artist, folder_album = tagclean.folder_album(folder_name)
    return album or folder_album, artist or folder_artist or ""


def numbers(local: Sequence[LocalTrack]) -> list[int]:
    """Each song's number for the lookup, unique where they can be made so: its own number, or when its own numbers
    repeat, the number tagclean.straight_numbers gives (by disc, else by the file names' numbers); a song with no
    number takes its place in the list."""
    own = {t["file"]: t["n"] for t in local if t["n"]}
    if len(own) == len(local) and len(set(own.values())) < len(own):
        discs = {t["file"]: t.get("disc") or t.get("tag_disc") or 0 for t in local}
        names = {t["file"]: PurePosixPath(t["file"]).name for t in local}
        straight, _why = tagclean.straight_numbers(own, discs, names)
        own = straight or own
    return [own.get(t["file"]) or i for i, t in enumerate(local, 1)]


def performers(folder_name: str, album: str, local: Sequence[LocalTrack]) -> list[str]:
    """The performers the songs' conductor tags, the album's name ("... (Serkin, Abbado)") or the folder's name
    ("Mozart- Piano Concerto 18 & 24, Serkin, Abbado, DG") give, at most MAX_PERFORMERS, as names."""
    found: list[str] = []

    def add(name: str) -> None:
        name = name.strip(" .")
        if name and not any(_fold(name) == _fold(x) for x in found):
            found.append(name)

    for t in local:
        for part in re.split(r"[;/]|\s&\s", t.get("conductor") or ""):
            add(part)
    if m := re.search(r"[\(\[]([^\)\]]*,[^\)\]]*)[\)\]]\s*$", album):
        for part in m.group(1).split(","):
            if _is_name(part):
                add(part)
    if tagclean.folder_album(folder_name)[0] is None:  # a folder named for no artist: its commas may name performers
        parts = tagclean.folder_album(folder_name)[1].split(",")
        if len(parts) > 1 and re.search(r"\d", parts[0]):
            for part in parts[1:]:
                if _is_name(part):
                    add(part)
    return found[:MAX_PERFORMERS]


def _is_name(text: str) -> bool:
    """Whether text reads as a person's or ensemble's name: letters and spaces, capitalised, and neither a label's
    initials ("DG") nor an edition's note ("Remastered")."""
    t = text.strip()
    if not re.fullmatch(r"[^\W\d_][\w.'\u2019 -]*", t) or not t[0].isupper() or EDITION.search(f"({t})"):
        return False
    return not (t.isupper() and len(t) <= 4)


def build(folder_name: str, album: str, artist: str, local: Sequence[LocalTrack]) -> AlbumAsk | None:
    """lookup_album's arguments for a folder: its album and artist (from the tags, else its name), its songs numbered
    for the lookup and the hints; None when no album or no artist can be told (no tags and a name that says none)."""
    album, artist = tag_or_folder(folder_name, album, artist)
    if not local or not album or not artist:
        return None
    queries: list[CatalogQuery] = [
        {"n": n, "title": t["title"], "artist": t["artist"], "duration": t["duration"]}
        for n, t in zip(numbers(local), local, strict=True)
    ]
    hints: CatalogHints = {}
    if named := performers(folder_name, album, local):
        hints["performers"] = named
    return {"artist": artist, "album": album, "queries": queries, "hints": hints}


def _names(artist: str) -> set[str]:
    """The names in an artist field ("A & B", "A feat. B", "A x B"), plain letters and digits."""
    return {x for part in ARTIST_SEPARATORS.split(artist or "") if (x := _fold(part))} | {_fold(artist)} - {""}


def _agree(a: set[str], b: set[str]) -> bool:
    """Whether two sets of names share one: the same, or one holding the other when long enough to say something."""
    return any(x == y or (min(len(x), len(y)) >= 4 and (x in y or y in x)) for x in a for y in b)


def folder_disagrees(folder_name: str, album_artist: str, local: Sequence[LocalTrack]) -> tuple[str, str] | None:
    """(the artist the folder's name starts with, the songs' artist) when the folder names an artist that is neither
    the album artist nor the artist of most songs (case, accents and "&", "feat.", "x" splits aside); else None. A
    folder named for Various Artists, or for no artist, never disagrees; nor does an album with no artist at all."""
    named = tagclean.folder_album(folder_name)[0]
    if not named or named == tagclean.VARIOUS:
        return None
    songs = [t["artist"] for t in local if t["artist"]]
    firsts = [ARTIST_SEPARATORS.split(a)[0] for a in songs]
    most = max(firsts, key=lambda x: sum(_fold(y) == _fold(x) for y in firsts)) if firsts else ""
    ours = [x for x in (album_artist, most) if x]
    if not ours or any(_agree(_names(named), _names(x)) for x in ours):
        return None
    return named, ours[0]
