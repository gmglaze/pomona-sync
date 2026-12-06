"""Where an album goes in the archive, which is laid out <Category>\\<Artist>\\<Album folder> (Club\\Some Artist\\Album
One; a few albums sit directly in a category). The owner's rule (5 Dec 2026), in this order:

  a. an artist folder for its album artist is in the archive already, in any category: it goes in there. Names match
     ignoring case, spacing and punctuation ("Some  Artist" is "SOME-ARTIST"), and the first artist before "feat.",
     "ft.", "featuring", "&" or "," is tried too ("Some Artist feat. Another" goes to Some Artist). A folder with
     MP3s directly in it is an album, never an artist's folder. Found in more than one category: the one its genre
     names, else the first by name;
  b. else its genre names a category in the genre map (the plugin's setting, one "Genre = Category" a line; genres
     match as names do, and "Dance/Electronic" tries each part): a new artist folder there, named as its album
     artist (an album without one goes directly in the category);
  c. else it waits: no category is known for its genre, until the owner adds it to the genre map.

The album folder keeps the name it has on this PC; when the artist folder has a folder of that name already (not this
album's own copy), the next free "name (2)" is taken as it goes in (fsutil.rename_new), never merged into. Reading the
archive takes one listing of its top folder and one of each category, once for a look (Archive)."""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ... import incoming
from ...core import catalog
from ..base import check_lines

# The genre map a new install starts with (the owner's, 5 Dec 2026)
DEFAULT_GENRES = "\n".join(
    [
        "K-Pop = Korean",
        "Dance = Club",
        "Electronic = Club",
        "House = Club",
        "EDM = Club",
        "Trance = Club",
        "Pop = Pop",
        "Hip-Hop = Rap",
        "Hip Hop = Rap",
        "Rap = Rap",
        "R&B = R&B",
        "Soul = R&B",
        "Rock = Rock",
        "Alternative = Rock",
        "Metal = Rock",
        "Latin = Espanol",
        "Reggaeton = Espanol",
        "Country = Country",
        "Soundtrack = Movie Soundtracks",
        "Christmas = Christmas",
        "Holiday = Christmas",
        "Classical = Classical",
        "Opera = Opera",
        "Jazz = Jazz",
    ]
)
FEAT = re.compile(r"\s+(?:feat\.?|ft\.|featuring)\s+|\s*[&,]\s*", re.I)  # where the first artist ends
PARTS = re.compile(r"\s*[/;,|]\s*")  # between the parts of a genre ("Dance/Electronic")
BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # characters a Windows folder name can't hold
SKIP = ("_", ".")  # folders of the archive that are never a category or an artist's (_to_delete, hidden ones)


def name_key(s: str | None) -> str:
    """A name as names are matched: catalog's normal form (straight quotes, NFKC, no case), without its spaces and
    punctuation either, so "Some  Artist", "some-artist" and "SOME ARTIST" are one."""
    s = unicodedata.normalize("NFKC", catalog.straight(s)).casefold()
    return re.sub(r"[\W_]+", "", s)


def artist_keys(album_artist: str | None) -> list[str]:
    """The keys an album artist's folder is looked for by: the whole name, then the first artist in it."""
    whole = name_key(album_artist)
    first = name_key(FEAT.split(album_artist or "", maxsplit=1)[0])
    return [k for k in dict.fromkeys((whole, first)) if k]


def folder_name(s: str) -> str:
    """A name as a folder in the archive can have it: the characters Windows refuses as "_", no dot or space at its
    end, and "" for a name with nothing left."""
    out = BAD_NAME.sub("_", s).strip().rstrip(". ")
    return "" if out in ("", ".", "..") else out


# ---- the genre map ------------------------------------------------------------------------------------------------
def _lines(text: str) -> list[tuple[int, str]]:
    """The map's lines that say something: (line number, the line), blank ones and "#" notes left out."""
    return [
        (n, ln.strip()) for n, ln in enumerate(text.splitlines(), 1) if ln.strip() and not ln.strip().startswith("#")
    ]


def check_genres(v: object) -> str:
    """The genre map setting as it is saved: lines of "Genre = Category", each category a name a folder can have.
    ValueError naming the first line that isn't."""
    text = check_lines(v)
    for n, line in _lines(text):
        genre, eq, cat = line.partition("=")
        if not eq or not name_key(genre) or not cat.strip():
            raise ValueError(f'line {n} isn\'t "Genre = Category": {line[:60]}')
        if folder_name(cat.strip()) != cat.strip():
            raise ValueError(f"line {n}: {cat.strip()[:60]} can't be a folder's name")
    return text


def genre_map(text: object) -> dict[str, str]:
    """The genre map: genre key -> category, from the setting's lines (a line that isn't one is passed over)."""
    out: dict[str, str] = {}
    for _n, line in _lines(text if isinstance(text, str) else ""):
        genre, eq, cat = line.partition("=")
        if eq and name_key(genre) and folder_name(cat.strip()):
            out.setdefault(name_key(genre), folder_name(cat.strip()))
    return out


def category_for(genre: str | None, genres: Mapping[str, str]) -> str | None:
    """The category the map gives a genre: the whole genre's, else its first part's that has one."""
    for g in [genre or "", *PARTS.split(genre or "")]:
        if (cat := genres.get(name_key(g))) is not None:
            return cat
    return None


def genre_of(folder: Path) -> str:
    """The album's genre: its first song's (the tag cleaner gives every song of an album the same); "" for none."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    songs = incoming.songs_in(folder)
    if not songs:
        return ""
    try:
        frame = ID3(songs[0].path).get("TCON")
    except ID3NoHeaderError, OSError, ValueError:
        return ""
    return str(frame.text[0]).strip() if frame is not None and frame.text else ""


# ---- the archive as it is -----------------------------------------------------------------------------------------
def _dirs(folder: Path) -> list[str]:
    """The names of the folders directly in folder that can be a category or an artist's, sorted; [] when it can't be
    listed."""
    try:
        with os.scandir(folder) as it:
            return sorted(e.name for e in it if e.is_dir() and not e.name.startswith(SKIP))
    except OSError:
        return []


class Archive:
    """The archive's categories and the folders in each, listed when first asked for, for one look or one job."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._index: dict[str, list[Path]] | None = None

    def categories(self) -> list[str]:
        return _dirs(self.root)

    def _artists(self) -> dict[str, list[Path]]:
        if self._index is None:
            self._index = {}
            for cat in self.categories():
                for name in _dirs(self.root / cat):
                    self._index.setdefault(name_key(name), []).append(self.root / cat / name)
        return self._index

    def artist_folders(self, k: str) -> list[Path]:
        """The folders of an artist (by name_key) in any category that aren't albums themselves."""
        return [f for f in self._artists().get(k, []) if not incoming.songs_in(f)]

    def category(self, name: str) -> Path:
        """A category's folder: the one there whose name matches (as names do), else a new one of that name."""
        k = name_key(name)
        return next((self.root / c for c in self.categories() if name_key(c) == k), self.root / name)


@dataclass(frozen=True)
class Spot:
    """Where an album folder goes: the folder it goes into (an artist's, or a category), and why, in a sentence."""

    folder: Path
    why: str

    def made(self, root: Path) -> list[str]:
        """The folders that aren't there yet and going in makes, as the archive names them ("Club", "Club\\Name")."""
        out, f = [], self.folder
        while f != root and root in f.parents and not f.is_dir():
            out.append(str(f.relative_to(root)))
            f = f.parent
        return out[::-1]


@dataclass(frozen=True)
class Wait:
    """Why an album can't be placed yet (no category is known for its genre)."""

    why: str


def where(archive: Archive, album_artist: str | None, genre: str | None, genres: Mapping[str, str]) -> Spot | Wait:
    """Where an album goes (see the module's docstring): an artist folder that is there, else a new one in the
    category its genre names, else it waits."""
    wanted = category_for(genre, genres)
    for k in artist_keys(album_artist):
        found = archive.artist_folders(k)
        if found:
            pick = next((f for f in found if wanted and name_key(f.parent.name) == name_key(wanted)), found[0])
            return Spot(pick, f"{album_artist} has a folder in the archive: {pick.relative_to(archive.root)}")
    if wanted is None:
        what = f'its genre "{genre}"' if genre else "an album without a genre"
        return Wait(f"no category is known for {what}: add it to the genre map in Settings, Plugins, Archive")
    cat = archive.category(wanted)
    artist = folder_name(album_artist or "")
    if not artist:
        return Spot(cat, f"{genre} goes in {cat.name} (the genre map); without an album artist, directly in it")
    there = cat / artist
    if incoming.songs_in(there):  # an album folder of that name sits in the category: not an artist's folder
        return Spot(cat, f"{genre} goes in {cat.name} (the genre map); {artist} there is an album, so directly in it")
    return Spot(there, f"{genre} goes in {cat.name} (the genre map), in a folder for {artist}")
