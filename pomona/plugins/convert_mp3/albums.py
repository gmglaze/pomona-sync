"""The album folders in a drop, with the same folder rules as a drop of MP3s (pomona/drops.py, zips.album_dirs): a
folder with songs directly in it is that album; one with album folders under it instead is each of them, up to
drops.MAX_DEPTH levels down. A song here is a file in any format the plugin takes, or an MP3.

Read from the folders' listings alone (names), so a claim stays quick; only a .m4a, .wma or .oga has its header
read, once an album, to tell a lossless format from a lossy one (formats.sniff)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ... import drops, zips
from . import formats

MAX_ALBUMS = 60  # album folders one plan converts: each is two steps of the plan


@dataclass(frozen=True)
class Album:
    """One album folder: the songs it converts and the MP3s it copies as they are (names, sorted), the formats of the
    songs it converts (lossy ones listed apart), the songs in its subfolders (they go with the folder, not converted)
    and the names two of its songs would both take as MP3s."""

    folder: Path
    convert: tuple[str, ...]
    mp3s: tuple[str, ...]
    formats: tuple[str, ...]
    lossy: tuple[str, ...]
    nested: tuple[tuple[str, int], ...] = ()
    clashes: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def songs(self) -> int:
        return len(self.convert) + len(self.mp3s)


def _names(folder: Path) -> tuple[list[str], list[str]]:
    """(files, subfolders) directly in a folder, by name."""
    files: list[str] = []
    subs: list[str] = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                (subs if e.is_dir() else files).append(e.name)
    except OSError:
        return [], []
    return sorted(files), sorted(subs)


def clashes(convert: list[str], mp3s: list[str]) -> list[str]:
    """Each MP3 name two of the songs would both take (in any letter case, as Windows sees it), saying which."""
    seen: dict[str, str] = {m.casefold(): m for m in mp3s}
    out = []
    for name in convert:
        mp3 = Path(name).stem + formats.MP3
        other = seen.get(mp3.casefold())
        if other is not None:
            out.append(f"{other} and {name} would both be {mp3}")
        else:
            seen[mp3.casefold()] = name
    return out


def look(folder: Path) -> Album:
    """One album folder, from its listing."""
    files, subs = _names(folder)
    convert = [f for f in files if formats.converted(f)]
    mp3s = [f for f in files if formats.is_mp3(f)]
    found: dict[str, formats.Format] = {}
    for f in convert:  # one file of each ending is enough: an album's songs share a format, as a rule
        end = formats.ending(f)
        if end not in found:
            found[end] = formats.of(folder / f) or formats.BY_ENDING[end]
    kinds = list(dict.fromkeys(fmt.name for fmt in found.values()))
    lossy = list(dict.fromkeys(fmt.name for fmt in found.values() if fmt.lossy))
    nested = []
    for s in subs:
        n = sum(1 for f in _names(folder / s)[0] if formats.converted(f) or formats.is_mp3(f))
        if n and not s.startswith("."):
            nested.append((s, n))
    return Album(
        folder, tuple(convert), tuple(mp3s), tuple(kinds), tuple(lossy), tuple(nested), tuple(clashes(convert, mp3s))
    )


def find(root: Path) -> list[Album]:
    """The album folders a dropped folder holds (itself, or those under it), each looked at; [] when none holds a song
    of any kind."""
    # songs directly in a folder only (shapes False): an album's subfolders are looked at as nested (look), as before
    # disc folders were albums of their own for imports (14 Dec 2026)
    return [look(f) for f in zips.album_dirs(root, drops.MAX_DEPTH, formats.AUDIO, shapes=False)]


def to_convert(albums: list[Album]) -> bool:
    """Whether any of them has a song to convert: a drop of MP3s alone is the normal import's."""
    return any(a.convert for a in albums)
