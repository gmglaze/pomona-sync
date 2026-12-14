"""Where an album goes in the archive, which is laid out <Category>\\<Artist>\\<Album folder> (Club\\Some Artist\\Album
One; a few albums sit directly in a category). The owner's rule (5 Dec 2026), in this order:

  0. a chart (its folder's name fits a line of the chart folders setting, "Billboard Hot 100* = Charts\\Billboard Hot
     100"): it goes in that place, made if need be, before anything else (the owner, 6 Dec 2026: weekly charts are
     their own kind of album, kept apart from the artists' albums and from Various Artists compilations);
  a. an artist folder for its album artist is in the archive already, in any category: it goes in there. Names match
     ignoring case, spacing and punctuation ("Some  Artist" is "SOME-ARTIST"), and the first artist before "feat.",
     "ft.", "featuring", "&" or "," is tried too ("Some Artist feat. Another" goes to Some Artist). A folder with
     MP3s directly in it is an album, never an artist's folder. Found in more than one category: the one its genre
     names, else the first by name;
  b. else its genre names a category in the genre map (the plugin's setting, one "Genre = Category" a line; genres
     match as names do, and "Dance/Electronic" tries each part; a line with a * matches any genre that fits it,
     "*Latin* = Espanol" taking "Alternative and Latin Rock" too, once no line names the genre itself): a new artist
     folder there, named as its album artist (an album without one goes directly in the category);
     A compilation (most of its songs not by its album artist: "Various Artists", a chart's own name) that has no
     artist folder goes directly in its category, as the archive keeps them ("Korean\\VA - Some Hits");
  c. else it waits: no category is known for its genre, until the owner adds it to the genre map.

An album of several discs (Album\\CD1, Album\\CD2: a folder whose name is a disc's) is the folder above its discs, and
goes in whole (album_root).

The album folder keeps the name it has on this PC; when the artist folder has a folder of that name already (not this
album's own copy), the next free "name (2)" is taken as it goes in (fsutil.rename_new), never merged into. Reading the
archive takes one listing of its top folder and one of each category, once for a look (Archive)."""

from __future__ import annotations

import fnmatch
import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ... import incoming
from ...core import catalog
from ..base import check_lines

# The chart folders a new install starts with (the owner's, 6 Dec 2026): album folder name pattern = place
DEFAULT_CHARTS = "\n".join(
    [
        "Billboard Hot 100* = Charts\\Billboard Hot 100",
        "VA - Billboard Hot 100* = Charts\\Billboard Hot 100",  # monthly packs (not *Billboard Hot 100*: Japan's)
        "Billboard Global 200* = Charts\\Billboard Global 200",
        "Billboard Year End* = Charts\\Billboard Year End",
        "*Official UK Top 100* = Charts\\UK Top 100",
        "*Official UK Top 40* = Charts\\UK Top 40",
        "NOW UK Top 40* = Charts\\UK Top 40",
        "TikTok Billboard Top 50* = Charts\\TikTok Billboard Top 50",
        "Top Songs of * = Charts\\Top Songs of the Year",
        "*Top 100 Italia* = Italiano\\Top 100 Italia",
        "Billboard Japan* = Japanese\\Billboard Japan",
        "Melon Top 100* = Korean\\Melon",
        "멜론* = Korean\\Melon",
        "Top 100 DJs Chart* = Club\\Charts\\Top 100 DJs",
        "Top 100 EDM Chart* = Club\\Charts\\Top 100 EDM",
        "*Tomorrowland*Top 100* = Club\\Charts\\Tomorrowland",
        "*Beatport*Top 100* = Club\\Charts\\Beatport",
        "*Beatport Weekend Picks* = Club\\Charts\\Beatport Weekend Picks",
        "*New Music Releases Week* = Charts\\New Music Releases",
        "MP3 NEW RELEASES*WEEK* = Charts\\New Music Releases",
        "VA - Week Single* = Charts\\New Music Releases",
    ]
)
MAX_CHART_DEPTH = 3  # folders in a chart's place (Club\\Charts\\Beatport)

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
        # added with 1.12.0-rc.2, from the genres in the owner's done folder (6 Dec 2026)
        "Asian Music = Korean",
        "Electro = Club",
        "Électronique = Club",
        "Deep House = Club",
        "Tech House = Club",
        "Techno = Club",
        "Club = Club",
        "Urbano latino = Espanol",
        "Latino = Espanol",
        "Latin Music = Espanol",
        "Soundtracks = Movie Soundtracks",
        "Hard Rock = Rock",
        "Alternative Rock = Rock",
        "French Pop = Francais",
        "80s = 80s",
        "Fitness & Workout = Gym",
        "Workout = Gym",
        "Meditative = Gym",
        "Yoga = Gym",
        # added with 1.12.0-rc.4: any Spanish-language format goes to Espanol (the owner, 6 Dec 2026)
        "*Latin* = Espanol",
        "*Reggaeton* = Espanol",
        "*Espanol* = Espanol",
        "*Español* = Espanol",
        "*Mexica* = Espanol",
        "Salsa = Espanol",
        "Bachata = Espanol",
        "Cumbia = Espanol",
        "Merengue = Espanol",
        "Flamenco = Espanol",
        "Tango = Espanol",
        "Ranchera = Espanol",
        "Corridos = Espanol",
        "Banda = Espanol",
        # added with 1.12.0-rc.5: Japanese and Chinese have categories of their own (the owner, 6 Dec 2026)
        "J-Pop = Japanese",
        "J-Rock = Japanese",
        "Anime = Japanese",
        "C-Pop = Chinese",
        "Mandopop = Chinese",
        "Cantopop = Chinese",
    ]
)
# a disc's folder in an album of several: CD1, Disc 2, and with the disc's own title, CD1 - Nonetheless (rc.3)
DISC = re.compile(r"(?:cd|dis[ck])[\s_-]*\d{1,2}(?:\s*[-\u2013:._]\s*\S.*)?", re.I)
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


def genre_key(genre: str) -> str:
    """A genre line's key: the genre as names match (name_key), or for a pattern each part between its *s so
    ("*Latin* = Espanol" is "*latin*"; a key with a * is a pattern, as no name's key has one)."""
    return "*".join(name_key(part) for part in genre.split("*")) if "*" in genre else name_key(genre)


def genre_map(text: object) -> dict[str, str]:
    """The genre map: genre key (genre_key) -> category, from the setting's lines, in their order (a line that isn't
    one is passed over)."""
    out: dict[str, str] = {}
    for _n, line in _lines(text if isinstance(text, str) else ""):
        genre, eq, cat = line.partition("=")
        if eq and name_key(genre) and folder_name(cat.strip()):
            out.setdefault(genre_key(genre), folder_name(cat.strip()))
    return out


def category_for(genre: str | None, genres: Mapping[str, str]) -> str | None:
    """The category the map gives a genre: the whole genre's, else its first part's that has one; else, the first
    pattern line (with a *) that the whole genre or a part fits."""
    keys = [name_key(g) for g in [genre or "", *PARTS.split(genre or "")] if name_key(g)]
    for k in keys:
        if (cat := genres.get(k)) is not None:
            return cat
    for pattern, cat in genres.items():
        if "*" in pattern and any(fnmatch.fnmatchcase(k, pattern) for k in keys):
            return cat
    return None


def _place_parts(place: str) -> list[str]:
    return [part.strip() for part in re.split(r"[\\/]", place) if part.strip()]


def check_charts(v: object) -> str:
    """The chart folders setting as it is saved: lines of "Folder name pattern = Place", the place one to three folder
    names under the archive (Charts\\Billboard Hot 100). ValueError naming the first line that isn't."""
    text = check_lines(v)
    for n, line in _lines(text):
        pattern, eq, where = line.partition("=")
        parts = _place_parts(where)
        if not eq or not pattern.strip() or not parts:
            raise ValueError(f'line {n} isn\'t "Folder name = Place": {line[:60]}')
        if len(parts) > MAX_CHART_DEPTH or any(folder_name(x) != x or x in (".", "..") for x in parts):
            raise ValueError(f"line {n}: {where.strip()[:60]} isn't up to {MAX_CHART_DEPTH} folder names")
    return text


def chart_map(text: object) -> list[tuple[str, list[str]]]:
    """The chart folders: (pattern, place's folder names), in the setting's order (a line that isn't one is passed
    over). Only * and ? are wildcards in a pattern; case is ignored."""
    out = []
    for _n, line in _lines(text if isinstance(text, str) else ""):
        pattern, eq, where = line.partition("=")
        parts = _place_parts(where)
        if eq and pattern.strip() and parts and all(folder_name(x) == x for x in parts):
            out.append((pattern.strip(), parts))
    return out


def chart_for(name: str, charts: list[tuple[str, list[str]]]) -> tuple[str, list[str]] | None:
    """The first chart line an album folder's name fits, or None."""
    folded = unicodedata.normalize("NFC", name).casefold()
    for pattern, parts in charts:
        literal = unicodedata.normalize("NFC", pattern).casefold().replace("[", "[[]")
        if fnmatch.fnmatchcase(folded, literal):
            return pattern, parts
    return None


# ---- the album on this PC -----------------------------------------------------------------------------------------
def _key(p: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(p)))


def album_root(folder: str | os.PathLike[str]) -> Path:
    """The album folder a folder belongs to: the folder above it when it is one disc of an album of several (CD1,
    Disc 2), the folder above holds no songs of its own and no album folder but its discs, and it isn't a music folder
    (the incoming or done folder, a library folder) or the top of a drive; else the folder itself."""
    from ... import localcopies

    f = Path(folder)
    up = f.parent
    if not DISC.fullmatch(f.name) or up == f or up.parent == up or incoming.songs_in(up):
        return f
    if _key(up) in {_key(r) for r in localcopies.music_roots()}:
        return f
    try:
        with os.scandir(up) as it:
            others = [
                e.name for e in it if e.is_dir() and not DISC.fullmatch(e.name) and incoming.songs_in(Path(e.path))
            ]
    except OSError:
        return f
    return f if others else up


def discs(folder: Path) -> list[Path]:
    """The folders that hold an album's songs: the folder itself when it has songs, else its disc folders, in order."""
    if incoming.songs_in(folder):
        return [folder]
    try:
        with os.scandir(folder) as it:
            subs = sorted((Path(e.path) for e in it if e.is_dir() and DISC.fullmatch(e.name)), key=lambda p: p.name)
    except OSError:
        return []
    return [d for d in subs if incoming.songs_in(d)]


def songs(folder: Path) -> list[str]:
    """The paths of an album's songs, disc by disc."""
    return [e.path for d in discs(folder) for e in incoming.songs_in(d)]


def summary(folder: Path) -> incoming.Album | None:
    """The album (its album artist, its name) from its first disc; None when it has no songs."""
    found = discs(folder)
    return incoming.summary(found[0]) if found else None


def _tag(path: str, frame: str) -> str:
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        f = ID3(path).get(frame)
    except ID3NoHeaderError, OSError, ValueError:
        return ""
    return str(f.text[0]).strip() if f is not None and f.text else ""


def genre_of(folder: Path) -> str:
    """The album's genre: its first song's (the tag cleaner gives every song of an album the same); "" for none."""
    found = songs(folder)
    return _tag(found[0], "TCON") if found else ""


def is_compilation(folder: Path, album_artist: str | None) -> bool:
    """Whether an album is a compilation: fewer than half of its songs are by its album artist (their artist, or its
    first artist, is the album artist's or its first artist). An album without an album artist is one."""
    keys = set(artist_keys(album_artist))
    found = songs(folder)
    if not keys or not found:
        return bool(found)
    mine = sum(1 for p in found if keys & set(artist_keys(_tag(p, "TPE1"))))
    return 2 * mine < len(found)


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

    def place(self, parts: list[str]) -> Path:
        """A chart's place (Charts\\Billboard Hot 100): each folder the one there whose name matches, else a new one."""
        f = self.category(parts[0])
        for part in parts[1:]:
            k = name_key(part)
            f = next((f / d for d in (_dirs(f) if f.is_dir() else []) if name_key(d) == k), f / part)
        return f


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


def where(
    archive: Archive,
    album_artist: str | None,
    genre: str | None,
    genres: Mapping[str, str],
    compilation: bool = False,
    name: str = "",
    charts: list[tuple[str, list[str]]] | None = None,
) -> Spot | Wait:
    """Where an album goes (see the module's docstring): a chart's place when its folder's name (name) fits a chart
    line, else an artist folder that is there, else a new one in the category its genre names (a compilation directly
    in it), else it waits."""
    chart = chart_for(name, charts or []) if name else None
    if chart is not None:
        spot = archive.place(chart[1])
        return Spot(spot, f"a chart ({chart[0]}), so in {spot.relative_to(archive.root)}")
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
    if compilation:
        return Spot(cat, f"{genre} goes in {cat.name} (the genre map); a compilation, so directly in it")
    artist = folder_name(album_artist or "")
    if not artist:
        return Spot(cat, f"{genre} goes in {cat.name} (the genre map); without an album artist, directly in it")
    there = cat / artist
    if incoming.songs_in(there):  # an album folder of that name sits in the category: not an artist's folder
        return Spot(cat, f"{genre} goes in {cat.name} (the genre map); {artist} there is an album, so directly in it")
    return Spot(there, f"{genre} goes in {cat.name} (the genre map), in a folder for {artist}")
