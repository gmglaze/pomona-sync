"""Where an album folder's songs are: directly in it, in its disc folders, or in the one album folder it wraps. Shared
by the album folder listing (core/albumfolders.py, and the incoming folder's list in the Auto-import plugin), imports
(the checks, the cleaner and the write-back read an album's songs across its discs) and the Archive plugin (which
copies such an album whole).

A review of the owner's incoming folder (14 Dec 2026) found 37 albums never listed in Ready to import because their
songs sit one level down. The shapes, decided with the owner that day:

  songs     a folder with songs directly in it is that album, whatever subfolders it has ("Scans" beside the songs is
            not a disc), as ever;
  discs     a folder with no songs of its own whose song folders are discs' ("CD1", "Disc 2", "CD 01", "Disc 1 -
            Original Album") is one album, its discs in number order (CD2 before CD10). Folders beside the discs that
            hold no songs ("info", "Scans") are passed over; one that holds songs and isn't a disc makes it no album
            of discs;
  wrapper   a folder with no songs of its own, and exactly one folder in it with music, which is an album (songs or
            discs): that album, under the outer folder's name, so it is listed, imported and filed as the outer
            folder (no empty shell left behind in the incoming folder);
  several   a folder with two or more album folders in it (a two-part album, a discography, a weekly pack): each is an
            album of its own (albums_in). The folder itself is no album.

A disc's number is the one its name gives ("CD 03" is disc 3); an album that isn't in disc folders has disc 0.

Folders whose names start with "_to_delete" or "." are Pomona's own or hidden, never part of an album (SKIP, as in
pomona/incoming.py)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

SKIP = ("_to_delete", ".")  # folder names that start so are never albums nor discs (Pomona's own and hidden ones)
MP3 = (".mp3",)
# what counts as music when a folder is asked whether anything of an album is left in it (filing a folder of several
# albums: the outer folder goes once it holds nothing but empty folders and files that aren't music; 14 Dec 2026)
MUSIC = (".mp3", ".m4a", ".mp4", ".aac", ".flac", ".alac", ".wav", ".aif", ".aiff", ".ogg", ".oga", ".opus", ".wma")
# a disc's folder in an album of several: CD1, Disc 2, CD 01, and with the disc's own title, "CD1 - Nonetheless"
# (moved here from the Archive plugin on 14 Dec 2026, where it was written for 1.12.0-rc.3)
DISC = re.compile(r"(?:cd|dis[ck])[\s_-]*\d{1,2}(?:\s*[-\u2013:._]\s*\S.*)?", re.I)
_NUMBER = re.compile(r"\d{1,2}")


class Song(NamedTuple):
    """One song of an album: its file, and the disc it is on (0: the album isn't in disc folders)."""

    path: Path
    disc: int


def songs_in(folder: Path, exts: tuple[str, ...] = MP3) -> list[os.DirEntry[str]]:
    """The songs directly in a folder, by name: its mp3 files (exts: other endings, for a plugin that takes songs in
    other formats too)."""
    try:
        with os.scandir(folder) as it:
            return sorted((e for e in it if e.is_file() and e.name.lower().endswith(exts)), key=lambda e: e.name)
    except OSError:
        return []


def disc_number(name: str) -> int | None:
    """The disc a folder's name says it is ("CD 03" is 3, "Disc 1 - Original Album" is 1), or None for a name that
    isn't a disc's."""
    if not DISC.fullmatch(name):
        return None
    m = _NUMBER.search(name)
    return int(m.group()) if m else None


def subfolders(folder: Path) -> list[Path]:
    """The folders directly in folder, by name, Pomona's own and hidden ones left out; [] when it can't be listed."""
    try:
        with os.scandir(folder) as it:
            return sorted(
                (Path(e.path) for e in it if e.is_dir() and not e.name.startswith(SKIP)), key=lambda p: p.name
            )
    except OSError:
        return []


def disc_folders(folder: Path, exts: tuple[str, ...] = MP3) -> list[Path]:
    """The disc folders of an album of several discs, in disc order (by number, not by name, so CD2 comes before
    CD10; the same number twice by name); [] when folder has songs of its own, has no disc folder with songs, or has
    a folder beside its discs that holds songs and isn't a disc."""
    if songs_in(folder, exts):
        return []
    found: list[tuple[int, str, Path]] = []
    for sub in subfolders(folder):
        n = disc_number(sub.name)
        has = bool(songs_in(sub, exts))
        if n is None and has:
            return []  # songs in a folder that isn't a disc: not an album of discs
        if n is not None and has:
            found.append((n, sub.name, sub))
    return [p for _n, _name, p in sorted(found)]


def parts(folder: Path, exts: tuple[str, ...] = MP3, wrapped: bool = True) -> list[tuple[Path, int]]:
    """The folders that hold an album's songs, each with its disc number: [(folder, 0)] for songs directly in it,
    its discs for an album of several discs, the inner album's for a wrapper (wrapped: whether a wrapper counts);
    [] when folder is no album."""
    folder = Path(folder)
    if songs_in(folder, exts):
        return [(folder, 0)]
    discs = disc_folders(folder, exts)
    if discs:
        return [(d, disc_number(d.name) or 0) for d in discs]
    if not wrapped:
        return []
    # a wrapper's one folder with music in it (folders beside it with none, its notes and covers, are passed over;
    # two with music are a folder of several albums, or an artist's folders, no wrapper)
    music = [sub for sub in subfolders(folder) if holds_music(sub)]
    return parts(music[0], exts, wrapped=False) if len(music) == 1 else []


def is_album(folder: Path, exts: tuple[str, ...] = MP3, wrapped: bool = True) -> bool:
    """Whether folder is an album: songs in it, in its discs, or (wrapped) in the one album folder it wraps."""
    return bool(parts(folder, exts, wrapped))


def spread(folder: Path, exts: tuple[str, ...] = MP3) -> bool:
    """Whether an album's songs sit below its folder (in disc folders, or in the folder it wraps), not in it."""
    found = parts(folder, exts)
    return bool(found) and found != [(Path(folder), 0)]


def songs(folder: Path, exts: tuple[str, ...] = MP3) -> list[Song]:
    """An album's songs, disc by disc, each disc's by name; [] when folder is no album."""
    return [Song(Path(e.path), n) for d, n in parts(folder, exts) for e in songs_in(d, exts)]


def albums_in(folder: Path, exts: tuple[str, ...] = MP3) -> list[Path]:
    """The album folders in a folder of several albums (a two-part album, a discography, a weekly pack), by name; []
    when folder is an album itself (songs, discs or a wrapper) or holds fewer than two."""
    if is_album(folder, exts):
        return []
    found = [sub for sub in subfolders(folder) if is_album(sub, exts)]
    return found if len(found) > 1 else []


def staged(folder: Path, exts: tuple[str, ...] = MP3) -> dict[str, Song]:
    """{a name in one flat folder: the song} for an album whose songs are spread over its discs, so the checks and the
    cleaner, which read one folder, can read it from a staging copy (jobs/album.selection). Each song keeps its own
    name; a name that two discs share gets the disc's number ("01 Intro (disc 2).mp3")."""
    out: dict[str, Song] = {}
    taken: set[str] = set()
    for s in songs(folder, exts):
        name = s.path.name
        if name.casefold() in taken:
            name = f"{s.path.stem} (disc {s.disc}){s.path.suffix}"
            i = 2
            while name.casefold() in taken:
                name = f"{s.path.stem} (disc {s.disc}, {i}){s.path.suffix}"
                i += 1
        taken.add(name.casefold())
        out[name] = s
    return out


def holds_music(folder: Path) -> bool:
    """Whether any music file (MUSIC) is in folder or anywhere below it."""
    return any(f.lower().endswith(MUSIC) for _top, _dirs, files in os.walk(folder) for f in files)
