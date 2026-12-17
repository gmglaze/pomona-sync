"""Pomona tag cleaner: the album rules, applied to COPIES, with the audio verified byte-identical.

Rules (preferences, 26 Nov 2026):
- an ALLOWLIST (27 Nov 2026): only the supported frames survive; everything else (hidden / tracking frames, store and
  label data, publisher, ISRC, length, podcast frames...) is removed, plus the APEv2 and ID3v1 blocks
  (the Desiccate pass)
- kept when present (his choice): lyrics, composer, sort fields; a file with no tag at all gets one, title, artist and
  track number taken from its "NN. Artist - Title" filename
- clear disc number, compilation, content group, grouping, subtitle, every URL frame
- year: 4 digits only
- album and album artist set and identical on every track (track artist may vary); songs whose album artists differ
  only by a guest ("Bebe Rexha" on most, "Bebe Rexha & Faithless" on a few) get the one most songs have (13 Dec
  2026); songs by different album artists still stop the album
- track numbers that start again partway (a second disc numbered 01 on, as on Fever XXV Anniversary Edition: 23 songs,
  12 then 11 numbered from 01) are numbered straight through: by disc where the songs' disc numbers differ, else by
  the numbers their file names start with (13 Dec 2026); numbers that repeat any other way still stop the album
- genre always set; a store's catch-all category tacked onto it ("Dance,Musique": Music in the store's language) is
  dropped, and a genre that is only one counts as none (13 Dec 2026)
- sort fields may stay, but the album-level ones (TSOA, TSO2) must match across the album or are cleared
- track number: zero-padded number only ("01")
- one front cover, at most 600x600, JPEG
- ID3v2.3, no ID3v1
- titles carry the official featured-artist credit: when the track artist lists more names than the
  album artist ("Nova; Guest Star" on an album by "Nova"), the title gets " (feat. Guest Star)" unless
  it already credits them; a per-track override map (Apple's official titles) can set any title outright
- a guest credited in the title comes out of the artist field
- an underscore standing for an apostrophe in a title's English contraction or possessive becomes one
  ("We_ll Be Ok" -> "We'll Be Ok", "Don_t", "Mama_s"; 1 Dec 2026); every other underscore stays
- EXPLICIT / CLEAN stays at the end of the title; tracks listed in defaults["explicit"] get EXPLICIT at the
  end of the title AND the filename
- a missing cover can be supplied (defaults["cover_jpeg"], Apple's 600x600 cover)

An album a plugin owns may come with its own album policy (core/albumpolicy.py), in the options: keep_titles (no
official title, contraction fix or featured-artist credit), keep_track_numbers (TRCK as the file has it), keep_frames
(frames kept beyond the allowlist, such as TIT3 or the iTunes COMM:iTunNORM) and marker_style "bracket" (" (Explicit)"
ending the title in place of " EXPLICIT"); rename_marked off leaves file names alone. Without those keys every rule
above applies as written.
"""

import collections
import hashlib
import io
import itertools
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from .albumpolicy import frame_kept, marker_text
from .models import CleanedFile, CleanOptions, CleanReport, TagPlan
from .trackfiles import TrackFiles

if TYPE_CHECKING:
    from mutagen.id3 import ID3

log = logging.getLogger(__name__)

POLICY_VERSION = 2
# always written by the cleaner (APIC is normalised separately; TDRC is rewritten as TYER)
CORE_FRAMES = {"TIT2", "TPE1", "TPE2", "TALB", "TRCK", "TYER", "TDRC", "TCON", "TBPM", "APIC"}
# kept when a file has them, unless the rules say otherwise (tag_policy.keep_when_present)
OPTIONAL_FRAMES = {"lyrics": {"USLT"}, "composer": {"TCOM"}, "sort": {"TSOP", "TSOA", "TSO2", "TSOT", "TSOC"}}
DEFAULT_OPTIONAL = ("lyrics", "composer", "sort")
# ITUNESADVISORY is the explicit / clean flag. POMONA_EDIT is a provenance mark, "clean edit" today: a plugin that made
# a copy of the owner's own song writes it, so tag cleanup keeps it and a copy Pomona made can be told from one that
# came from a store (17 Dec 2026, owner: only an official clean version stops a clean version for sale being offered).
EDIT_MARK = "POMONA_EDIT"
KEEP_TXXX = {"ITUNESADVISORY", EDIT_MARK}
# An underscore where a file-name-safe spelling dropped an apostrophe: a word of letters (not glued to the word before
# by another underscore), then one of the English endings, ending the word ("We_ll", "Don_t", "Mama_s", "I_m").
CONTRACTION = re.compile(r"(?<![\w'])([^\W\d_]+)_(ll|s|t|re|ve|d|m)(?![\w'])", re.I)


class _FromName(TypedDict, total=False):
    """What a file name gives: each key only when the name has it."""

    track: int
    artist: str
    title: str


def allowed_frames(optional: Iterable[str] | None = DEFAULT_OPTIONAL) -> set[str]:
    keep = set(CORE_FRAMES)
    for name in optional or ():
        keep |= OPTIONAL_FRAMES.get(name, set())
    return keep


def frame_allowed(key: str, keep: set[str], extra: tuple[str, ...] | list[str] = ()) -> bool:
    """Whether a frame stays: its id is in keep (a TXXX only by the names in KEEP_TXXX), or an album policy's
    keep_frames names it (extra)."""
    fid = key.split(":")[0][:4]
    if extra and frame_kept(key, extra):
        return True
    if fid == "TXXX":
        return key.split(":", 1)[1].upper() in KEEP_TXXX if ":" in key else False
    return fid in keep


def fix_contractions(text: str | None) -> str | None:
    """'We_ll Be Ok' -> "We'll Be Ok": an underscore for an apostrophe in an English contraction or possessive ('ll,
    's, 're, 've, 'd; 't only after an n, as in "Don_t"; 'm only after I). The ending is in the word's case
    ("WE_LL", "We_ll"; "I_m" too), so "Mix_D" stays, as does a name whose underscores are its spaces
    ("we_ll_be_ok") and every other underscore."""
    if not text or "_" not in text:
        return text

    def apostrophe(m: re.Match[str]) -> str:
        word, end = m.group(1), m.group(2)
        same_case = end.islower() or (end.isupper() and word.isupper())
        fits = {"t": word[-1:].lower() == "n", "m": word.lower() == "i"}.get(end.lower(), True)
        return f"{word}'{end}" if same_case and fits else m.group(0)

    return CONTRACTION.sub(apostrophe, text)


def from_filename(stem: str) -> _FromName:
    """Title, artist and track number from a filename like "05. Artist - Title", "05 - Artist - Title",
    "Artist - Title". A " - " inside brackets is part of the title ("Song (Remix - Breakdown Version)")."""
    out: _FromName = {}
    m = re.match(r"^\s*(\d{1,3})\s*(?:[.\-_)]\s*|\s+)(.*)$", stem)
    rest = stem
    if m:
        out["track"], rest = int(m.group(1)), m.group(2)
    split = top_level_split(rest)
    if split:
        out["artist"], out["title"] = split[0].strip(), split[1].strip()
    else:
        out["title"] = rest.strip()
    return out


def top_level_split(text: str, sep: str = " - ") -> tuple[str, str] | None:
    """text split at the first sep outside brackets, or None if there is none there."""
    depth = 0
    for i, c in enumerate(text):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and text.startswith(sep, i):
            return text[:i], text[i + len(sep) :]
    return None


VARIOUS = "Various Artists"
_VA = {"va", "v.a.", "v/a", "various", "various artists"}
# a format note: a file format, a bit rate, a sample rate or depth (not inside a longer word: "Orbit" is a title)
_FORMAT = re.compile(r"(?<![a-z])(mp3|flac|wav|aiff?|alac|aac|m4a|ogg|opus|wma|kbps|khz|bit|lossless)(?![a-z])", re.I)
_TRAILING_FORMAT = re.compile(
    r"(?:\s+(?:mp3|flac|wav|aiff?|alac|aac|m4a|ogg|opus|wma|web|lossless)(?:\s*\d{2,4}\s*(?:kbps|k)?)?"
    r"|\s+\d{2,4}\s*kbps)+\s*$",
    re.I,
)


def folder_album(name: str) -> tuple[str | None, str]:
    """(the artist, the album) an album folder's name gives: "Artist - Album (2024) Mp3 320kbps" gives ("Artist",
    "Album"); a name without a " - " outside brackets is all album. Leading underscores go, and so do bracketed years
    and format notes and trailing format notes ("Mp3 320kbps"); "VA" and its kin are Various Artists."""
    n = name.strip().lstrip("_").strip()
    n = re.sub(
        r"\s*[\(\[]([^()\[\]]*)[\)\]]",
        lambda m: "" if re.fullmatch(r"\s*\d{4}\s*", m.group(1)) or _FORMAT.search(m.group(1)) else m.group(0),
        n,
    )
    n = _TRAILING_FORMAT.sub("", n).strip() or name.strip()
    split = top_level_split(n)
    if not split or not split[0].strip() or not split[1].strip():
        return None, n
    artist, album = split[0].strip(), split[1].strip()
    return (VARIOUS if artist.casefold() in _VA else artist), album


def read_tags(path: Path, data: bytes | None = None) -> ID3:
    """The file's ID3 tag (an empty one if it has none), with a missing title, artist or track number filled from the
    "NN. Artist - Title" filename. The filled fields are listed in t._pomona_filled. data: the file's bytes, when the
    caller has them (the tag is then read from them, not from disk)."""
    from mutagen.id3 import ID3, TIT2, TPE1, TRCK, ID3NoHeaderError

    filled: list[str]  # "no tag", then the fields taken from the name
    try:
        t = ID3(str(path) if data is None else io.BytesIO(data))
        filled = []
    except ID3NoHeaderError:
        t = ID3()
        filled = ["no tag"]
    g = from_filename(Path(path).stem)
    if not _txt(t, "TIT2") and g.get("title"):
        t.add(TIT2(encoding=3, text=g["title"]))
        filled.append("title")
    if not _txt(t, "TPE1") and g.get("artist"):
        t.add(TPE1(encoding=3, text=g["artist"]))
        filled.append("artist")
    if not _txt(t, "TRCK") and g.get("track"):
        t.add(TRCK(encoding=3, text=str(g["track"]).zfill(2)))
        filled.append("track number")
    t._pomona_filled = filled  # type: ignore[attr-defined]  # our own note on mutagen's tag object (see _clean_track)
    return t


def v1_tail(b: bytes, start: int = 0) -> int:
    """Where the ID3v1 blocks at the end begin. Usually one; some tools leave a second (often empty) block in front of
    the one they append, so every 128-byte "TAG" block at the end counts (seen on 28 Nov in a real file)."""
    end = len(b)
    while end - start >= 128 and b[end - 128 : end - 125] == b"TAG":
        end -= 128
    return end


def audio_region(b: bytes) -> bytes:
    """The bytes between the tags. Before 1.1.0-rc.5 only the last ID3v1 block was discounted, so a file with two
    stopped the cleaner ("audio changed during tagging"); such a file never reached write-back, so no tag backup
    was made under the old rule that the new one would read differently."""
    start, end = audio_bounds(b)
    return b[start:end]


def audio_bounds(b: bytes) -> tuple[int, int]:
    """Where audio_region(b) starts and ends in b."""
    start = 0
    if b[:3] == b"ID3":
        start = 10 + ((b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9]) + (10 if b[5] & 0x10 else 0)
    end = v1_tail(b, start)
    ape = b.rfind(b"APETAGEX", max(start, end - 65536), end)
    if ape != -1 and ape + 32 <= end:
        size = int.from_bytes(b[ape + 12 : ape + 16], "little")
        flags = int.from_bytes(b[ape + 20 : ape + 24], "little")
        tag_start = ape + 32 - size - (32 if flags & (1 << 31) else 0)
        if start <= tag_start < end:
            end = tag_start
    return start, end


def title_marker(title: str | None) -> str | None:
    """EXPLICIT / CLEAN at the end of a title: bare in capitals, or bracketed in any case ("(Explicit)")."""
    m = re.search(r"(?:^|\s)(EXPLICIT|CLEAN)\s*$", title or "") or re.search(
        r"[\(\[](explicit|clean)[\)\]]\s*$", title or "", re.I
    )
    return m.group(1).upper() if m else None


def _marker(path: Path, explicit: Iterable[int] = (), t: ID3 | None = None) -> str | None:
    """EXPLICIT / CLEAN for a track: the title's marker, else the filename's, else EXPLICIT if listed, else None.
    t: the file's tags (read_tags), when the caller has read them."""
    t = read_tags(path) if t is None else t
    tm = title_marker(_txt(t, "TIT2"))
    if tm:
        return tm
    m = re.search(r"\b(EXPLICIT|CLEAN)\b", Path(path).stem)
    if m:
        return m.group(1)
    adv = advisory(t)  # ITUNESADVISORY 1 = explicit, 2 = clean (the MP3 equivalent of iTunes' flag)
    if adv in (1, 2):
        return {1: "EXPLICIT", 2: "CLEAN"}[adv]
    trk = re.match(r"\d+", _txt(t, "TRCK") or "")
    return "EXPLICIT" if trk and int(trk.group()) in set(explicit) else None


def advisory(t: ID3) -> int | None:
    for fr in t.getall("TXXX"):
        if (fr.desc or "").upper() == "ITUNESADVISORY":
            try:
                return int(str(fr.text[0]).strip())
            except (ValueError, IndexError) as e:  # not a number, or no value at all: no advisory
                log.debug("ITUNESADVISORY ignored: %s: %s", type(e).__name__, e)
                return None
    return None


def _txt(t: ID3, k: str) -> str | None:
    return str(t[k].text[0]).strip() if k in t and t[k].text and str(t[k].text[0]).strip() else None


# What may follow the lead artist in an album artist that credits a guest too: "Nova & Guest", "Nova, Guest",
# "Nova feat. Guest", "Nova (with Guest)", "Nova x Guest". A word join needs a space before it ("Novax" is a name).
GUEST_CREDIT = re.compile(r"\s*[&,;+]|\s+\(?(?:feat\.?|ft\.?|featuring|with|x|and|vs\.?)(?=\s|$)", re.I)

# A store's catch-all category, which some downloads list after the real genre ("Dance,Musique"): Music in the
# store's language, never a genre of its own.
STORE_CATEGORIES = frozenset(
    {"music", "musique", "musik", "musikk", "música", "musica", "muziek", "muzyka", "musiikki"}
)


def lead_album_artist(counts: Mapping[str, int]) -> str | None:
    """The album artist for songs that disagree only by a guest: the one most songs have, when every other one is it
    with a guest credited after it (13 songs "Bebe Rexha" and 4 "Bebe Rexha & <guest>": "Bebe Rexha"). None when
    the songs name different artists, when another value is as common and isn't a guest credit of it, or when a name
    merely starts the same ("Nova" and "Novak")."""
    if len(counts) < 2:
        return None
    lead = min(counts, key=len)
    if counts[lead] < max(counts.values()):
        return None
    key = lead.casefold()
    for v in counts:
        if v != lead and not (v[: len(lead)].casefold() == key and GUEST_CREDIT.match(v, len(lead))):
            return None
    return lead


def real_genre(text: str | None) -> str | None:
    """A genre without a store's catch-all category: "Dance,Musique" is Dance, "Musique" alone is no genre (None),
    and a genre with none in it stays as it is ("Pop, Rock", "Dance/Electronic")."""
    text = (text or "").strip()
    parts = [x.strip() for x in re.split(r"[,;]", text) if x.strip()]
    kept = [x for x in parts if x.casefold() not in STORE_CATEGORIES]
    if len(kept) == len(parts):
        return text or None
    return ", ".join(kept) or None


def plan_album(folder: Path, defaults: CleanOptions | None = None, store: TrackFiles | None = None) -> TagPlan:
    """Read the album and decide album-level values. defaults may give genre / album_artist. store: the job's files
    (read once; a store of its own if not given)."""
    defaults = defaults or {}
    store = store or TrackFiles()
    # an album in disc folders is read from its staging copy, with each song's disc (defaults["discs"], 14 Dec 2026):
    # its songs disc by disc
    discs = defaults.get("discs") or {}
    files = sorted(Path(folder).glob("*.mp3"), key=lambda f: (discs.get(f.name, 0), f.name))
    tags = {f: read_tags(f, store.load(f)) for f in files}
    albums, aas = _values(tags, "TALB"), _values(tags, "TPE2")
    source = Path(defaults.get("source_folder") or folder)  # the album's own folder (a selection is staged)
    issues: list[str] = []
    filled: list[str] = []  # what no song had, and the album was given (untagged songs: 7 Dec 2026)
    conformed: list[str] = []  # what the songs disagreed on, and how the album settles it (13 Dec 2026)
    album = defaults.get("album") or _only(albums)
    if album is None and not albums and files:
        album = folder_album(source.name)[1]
        filled.append(f'album "{album}", from the folder\'s name')
    if album is None:
        issues.append(f"album not identical or missing: {albums}")
    aa = defaults.get("album_artist") or _only(aas)
    if aa is None and not aas and files:
        aa, why = _album_artist_for(tags, source.name, tuple(defaults.get("feat_separators", [";"])))
        filled.append(f'album artist "{aa}", {why}')
    if aa is None and (lead := lead_album_artist(by_aa := _counts(tags, "TPE2"))):
        aa = lead
        n = sum(c for v, c in by_aa.items() if v != lead)
        conformed.append(
            f'album artist "{lead}", which {by_aa[lead]} of the songs have; the other {n} credit a guest too '
            f"({', '.join(sorted(v for v in by_aa if v != lead))}), and keep them as their artist"
        )
    if aa is None:
        issues.append(f"album artist not identical or missing: {aas}")
    numbers = _numbers_by_name(files, tags, source, discs)
    if numbers:
        filled.append(f"track numbers 1 to {max(numbers.values())}, in the order of the file names")
    else:
        numbers, why = _straight_through(files, tags, source, discs)
        if why:
            conformed.append(why)
    counts = collections.Counter(g for t in tags.values() if (g := real_genre(_txt(t, "TCON"))))
    genre, genre_fill = _album_genre(counts, len(tags), defaults.get("genre"))
    if genre is None and genre_fill is None:
        issues.append("genre missing on every track; give a default")
    year = _only({(_txt(t, "TDRC") or _txt(t, "TYER") or "")[:4] for t in tags.values()} - {""})
    return {
        "files": files,
        "album": album,
        "album_artist": aa,
        "genre": genre,
        "genre_fill": genre_fill,
        "mixed_genres": len(counts) > 1 and not defaults.get("genre"),
        "genres": dict(counts),
        "year": year if year and year.isdigit() else None,  # years may differ per track
        "issues": issues,
        "keep_sort_album": _shared(tags, "TSOA"),
        "keep_sort_aa": _shared(tags, "TSO2"),
        "width": max(2, len(str(max([len(files), *numbers.values()])))),
        "filled": filled,
        "conformed": conformed,
        "numbers": numbers,
        "named_from_folder": bool(album) and not albums and not defaults.get("album"),
    }


def _album_artist_for(tags: Mapping[Path, ID3], folder_name: str, seps: Sequence[str]) -> tuple[str, str]:
    """(the album artist, why) for songs none of which has one: the artist every song has (its first, before any
    guests), else the artist the folder's name gives, else Various Artists."""
    firsts = {(split_artists(_txt(t, "TPE1"), seps) or [""])[0] for t in tags.values()}
    if len(firsts) == 1 and (only := next(iter(firsts))):
        return only, "the artist every song has"
    artist, _album = folder_album(folder_name)
    if artist:
        return artist, "from the folder's name"
    return VARIOUS, "as the songs' artists differ" if any(firsts) else "as no song names its artist"


# A song's number at the start of its file name: "01 - Title", "01. Title", "01 Title", "13_Title"
NAME_NUMBER = re.compile(r"^\s*(\d{1,3})(?=\s|[-._)\]])")


def _straight_through(
    files: Sequence[Path], tags: Mapping[Path, ID3], source: Path, folders: Mapping[str, int] | None = None
) -> tuple[dict[str, int], str]:
    """({file name: track number}, why) for an album whose track numbers repeat because they start again partway,
    as a second disc's do: numbered straight through by disc when the songs' disc numbers differ (disc 2's songs
    after disc 1's highest number), else by the numbers their file names start with, when those are all different
    and in each run the songs' own numbers rise ("01".."12", then "01".."11" again). ({}, "") when no number repeats,
    a song has none, or the repeats fit neither way (then they stop the album, as ever). A selection's songs are
    numbered within the whole album folder. folders: {file name: disc} for an album in disc folders, whose disc
    folders say each song's disc whatever its tag says (14 Dec 2026)."""
    songs = _album_songs(files, tags, source)
    own: dict[str, int] = {}
    for name, t in songs.items():
        m = re.match(r"\d+", _txt(t, "TRCK") or "")
        if not m:
            return {}, ""
        own[name] = int(m.group())
    if len(set(own.values())) == len(own):
        return {}, ""
    picked = {f.name for f in files}
    discs = {name: int(m.group()) if (m := re.match(r"\d+", _txt(t, "TPOS") or "")) else 0 for name, t in songs.items()}
    discs |= {name: d for name, d in (folders or {}).items() if name in discs and d}
    numbers, why = straight_numbers(own, discs, {x: x for x in own})
    return {x: n for x, n in numbers.items() if x in picked}, why


def straight_numbers(
    own: Mapping[str, int], discs: Mapping[str, int], names: Mapping[str, str]
) -> tuple[dict[str, int], str]:
    """({song: track number}, why) for songs whose own numbers repeat (see _straight_through, which says how they are
    numbered): own: each song's own number, discs: its disc (0: none known), names: the file name its number may be
    read from. The songs are named by any key; the same rules number them for the import and for the catalogue
    lookup (14 Dec 2026, so a second disc's 1 to 17 no longer collapse onto the first's)."""
    if len(set(own.values())) == len(own):
        return {}, ""
    if 0 not in discs.values() and len(set(discs.values())) > 1 and len({(discs[x], own[x]) for x in own}) == len(own):
        offset: dict[int, int] = {}
        total = 0
        for d in sorted(set(discs.values())):
            offset[d] = total
            total += max(own[x] for x in own if discs[x] == d)
        out = {x: offset[discs[x]] + own[x] for x in own}
        later = ", ".join(f"disc {d} from {offset[d] + 1}" for d in sorted(offset) if offset[d])
        why = f"track numbers 1 to {max(out.values())} straight through, by disc ({later}); the disc numbers go"
        return out, why
    by_name: dict[str, int] = {}
    for x in own:
        m = NAME_NUMBER.match(names[x])
        if not m:
            return {}, ""
        by_name[x] = int(m.group(1))
    if len(set(by_name.values())) != len(by_name):
        return {}, ""
    order = sorted(own, key=lambda x: by_name[x])
    starts = [b for a, b in itertools.pairwise(order) if own[b] < own[a]]
    if any(own[b] == own[a] for a, b in itertools.pairwise(order)) or not starts:
        return {}, ""
    first = by_name[starts[0]]
    why = (
        f"track numbers {by_name[order[0]]} to {by_name[order[-1]]} as the file names number them: the songs' own "
        f"numbers start again at {own[starts[0]]:02d} from the song named {first:02d}"
        + (f" (and {len(starts) - 1} more time{'s' if len(starts) > 2 else ''})" if len(starts) > 1 else "")
    )
    return by_name, why


def _album_songs(files: Sequence[Path], tags: Mapping[Path, ID3], source: Path) -> dict[str, ID3]:
    """Every song of the album, by file name: the files' own tags, and for a selection of some songs the album
    folder's other songs too (unreadable ones left out)."""
    songs = {f.name: tags[f] for f in files if f in tags}
    if files and source != files[0].parent:
        try:
            for p in source.glob("*.mp3"):
                if p.name not in songs:
                    songs[p.name] = read_tags(p)
        except OSError as e:
            log.debug("the album folder's other songs not read: %s", e)
    return songs


def _numbers_by_name(
    files: Sequence[Path], tags: Mapping[Path, ID3], source: Path, discs: Mapping[str, int] | None = None
) -> dict[str, int]:
    """Track numbers for songs none of which has one (not even in its file name): their places in the album folder's
    list of MP3s by name, as Explorer sorts them (a selection's songs keep their places in the whole album; an
    album's in disc folders, disc by disc: discs, 14 Dec 2026). Empty when any song has a number: a gap then is a
    real one, which the cleaner names."""
    if not files or any(_txt(t, "TRCK") for t in tags.values()):
        return {}
    staged = {f.name for f in files}
    if source != files[0].parent:  # a selection: the album's other songs count too (a number there: a real gap)
        try:
            if any(_txt(read_tags(p), "TRCK") for p in source.glob("*.mp3") if p.name not in staged):
                return {}
        except OSError as e:
            log.debug("the album folder's other songs not read: %s", e)
    try:
        names = sorted((p.name for p in source.glob("*.mp3")), key=str.casefold)
    except OSError:
        names = []
    if not {f.name for f in files} <= set(names):
        names = sorted((f.name for f in files), key=lambda x: ((discs or {}).get(x, 0), x.casefold()))
    return {f.name: names.index(f.name) + 1 for f in files}


def _counts(tags: Mapping[Path, ID3], key: str) -> collections.Counter[str]:
    """How many tracks have each value of a frame (tracks without one left out)."""
    return collections.Counter(v for t in tags.values() if (v := _txt(t, key)) is not None)


def _values(tags: Mapping[Path, ID3], key: str) -> set[str]:
    """The different values the album's tracks have for a frame (tracks without one left out)."""
    return {v for v in (_txt(t, key) for t in tags.values()) if v is not None}


def _only(values: set[str]) -> str | None:
    """The value, if there is exactly one; else None."""
    return next(iter(values)) if len(values) == 1 else None


def _shared(tags: Mapping[Path, ID3], key: str) -> str | None:
    """The value every track has, the same on all of them; else None (an album-level sort field that may stay)."""
    return _only(_values(tags, key)) if all(_txt(t, key) for t in tags.values()) else None


def _album_genre(counts: collections.Counter[str], n_tracks: int, given: str | None) -> tuple[str | None, str | None]:
    """(the album's genre, the genre a track without one gets): the one given, else the one genre every track has.
    A mixed album (download batch, compilation) keeps each track's genre; a track without one gets the most common."""
    genre = given or (next(iter(counts)) if len(counts) == 1 and sum(counts.values()) == n_tracks else None)
    genre_fill = given or (counts.most_common(1)[0][0] if counts else None)
    return genre, genre_fill


def feat_title(
    title: str | None, artist: str | None, album_artist: str | None, seps: Sequence[str] = (";",)
) -> str | None:
    """'Song' + 'Nova; Guest Star' (album artist 'Nova') -> 'Song (feat. Guest Star)'."""
    if not title or not artist or re.search(r"\b(feat\.?|ft\.?|featuring)\b|[\(\[]with\s", title, re.I):
        return title
    parts = [artist]
    for sep in seps:
        parts = [x.strip() for p_ in parts for x in p_.split(sep)]
    guests = [x for x in parts if x and x.lower() != (album_artist or "").lower()]
    if len(guests) == len(parts) or not guests:  # album artist not among them, or nobody extra: leave alone
        return title
    return f"{title} (feat. {' & '.join(guests)})"


def split_artists(artist: str | None, seps: Sequence[str] = (";",)) -> list[str]:
    parts = [artist or ""]
    for sep in seps:
        parts = [x.strip() for p_ in parts for x in p_.split(sep)]
    return [x for x in parts if x]


def artist_without_credited_guests(
    artist: str | None, title: str | None, album_artist: str | None, seps: Sequence[str] = (";",)
) -> str | None:
    """Once a guest is credited in the title ('(feat. Guest Star)'), the artist field drops them:
    'Nova; Guest Star' -> 'Nova'."""
    m = re.search(r"[\(\[](?:feat\.?|ft\.?|featuring|with)\s+([^)\]]*)[\)\]]", title or "", re.I)
    if not m:
        return artist
    credited = {x.strip().lower() for x in re.split(r"\s*(?:&|,| and | x )\s*", m.group(1)) if x.strip()}
    keep = [a for a in split_artists(artist, seps) if a.lower() not in credited]
    return "; ".join(keep) if keep else artist


def is_korean(names: Iterable[str | None], kpop_artists: Iterable[str]) -> bool:
    known = {a.lower() for a in kpop_artists}
    for n in names:
        if not n:
            continue
        if re.search(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]", n):
            return True  # Hangul
        if any(a.lower() in known for a in split_artists(n, (";", ",", "&"))):
            return True
    return False


def clean_album(
    folder: Path, out_dir: Path, defaults: CleanOptions | None = None, store: TrackFiles | None = None
) -> CleanReport:
    """Clean copies of the album's files into out_dir by the rules above, checking each copy's audio against its
    source. defaults: the album's options (albumcheck.decide). Returns the album values and, per track, the
    changes made and the frames before and after. store: the job's files; each source is cleaned from the bytes
    read for the checks (then let go), and each cleaned copy is handed to it, so the copy is never read back."""
    store = store or TrackFiles()
    p = plan_album(folder, defaults, store)
    if p["issues"] or p["album"] is None or p["album_artist"] is None:  # either missing is an issue already
        raise ValueError("; ".join(p["issues"]))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    opts: CleanOptions = defaults or {}
    report: CleanReport = {
        "album": p["album"],
        "album_artist": p["album_artist"],
        "genre": p["genre"] or ("mixed" if p["mixed_genres"] else p["genre_fill"]),
        "year": p["year"] or "mixed",
        "tracks": [],
    }
    explicit = set(opts.get("explicit", []))
    # a track without a cover gets the album's own, unless covers are per track (download batches)
    album_cover = _album_cover(p["files"], store) if opts.get("share_cover", True) else None
    for f in p["files"]:
        report["tracks"].append(_clean_track(f, out_dir, p, opts, explicit, album_cover, store))
    return report


def _album_cover(files: Sequence[Path], store: TrackFiles | None = None) -> tuple[bytes, str] | None:
    """(normalised JPEG, file name) of the first file with a picture, its front cover first; None if none has one."""
    from .cover import normalise

    store = store or TrackFiles()
    for f in files:
        pics = sorted(read_tags(f, store.load(f)).getall("APIC"), key=lambda x: 0 if x.type == 3 else 1)
        if pics:
            return (normalise(pics[0].data)[0], f.name)
    return None


def _clean_track(
    f: Path,
    out_dir: Path,
    p: TagPlan,
    opts: CleanOptions,
    explicit: set[int],
    album_cover: tuple[bytes, str] | None,
    store: TrackFiles,
) -> CleanedFile:
    """Copy one file into out_dir and apply the rules to the copy; its report entry. Each step appends what it
    changed, in the order the report lists them. The copy is made and cleaned in memory, checked, then written once
    (and handed to store); the source's bytes are let go."""
    from mutagen.id3 import ID3

    src = store.data(f)
    marker = _marker(f, explicit, read_tags(f, src))  # one marker for title and filename: existing one wins
    out_name = f.name
    if marker and opts.get("rename_marked", True) and not re.search(r"\b(EXPLICIT|CLEAN)\b", f.stem):
        out_name = f"{f.stem} {marker}{f.suffix}"
    dst = out_dir / out_name
    copy = io.BytesIO(src)  # the copy being cleaned
    t = read_tags(dst, src)  # the copy's tags: a missing field comes from the copy's own name
    before = _frames_shown(t)
    changes = _filled_note(getattr(t, "_pomona_filled", []))
    allowed = allowed_frames(opts.get("keep_optional", DEFAULT_OPTIONAL))
    changes += _drop_unlisted(t, allowed, opts.get("keep_frames") or ())
    changes += _set_album_values(t, p)
    changes += _artist_from_album_artist(t, p["album_artist"])
    changes += _set_year(t, p["year"])
    trk, n = _track_number(t, f.name, opts, len(p["files"]), p["numbers"])
    old_title, new_title = _new_title(t, n, marker, p["album_artist"], opts)
    changes += _set_advisory(t, marker)
    changes += _set_title(t, old_title, new_title)
    changes += _set_artist(t, new_title, p["album_artist"], opts)
    changes += _set_track(t, trk, trk if opts.get("keep_track_numbers") and trk else str(n).zfill(p["width"]))
    changes += _drop_unshared_sort(t, p)
    changes += _set_cover(t, opts, album_cover)
    changes += _set_bpm(t, (opts.get("bpm") or {}).get(f.name))
    _save_v23(t, copy, allowed)
    changes += _strip_ape_and_v1(copy, src, dst.name)
    out = copy.getvalue()
    del copy
    if hashlib.sha256(audio_region(src)).digest() != hashlib.sha256(audio_region(out)).digest():
        raise RuntimeError(f"{f.name}: audio changed during tagging; stopping")
    after = _frames_shown(ID3(io.BytesIO(out)))
    dst.write_bytes(out)
    store.drop(f)
    store.put(dst, out)
    if out_name != f.name:
        changes.append(f"filename: {f.name!r} -> {out_name!r}")
    return {
        "file": f.name,
        "out_file": out_name,
        "changes": changes,
        "before": before,
        "after": after,
        "audio_identical": True,
    }


def _set_bpm(t: ID3, detected: int | None) -> list[str]:
    """A BPM detected for a song (core/tempo.py), only where it has none: a BPM already set is never changed."""
    from mutagen.id3 import TBPM

    if not detected or _txt(t, "TBPM") not in (None, "0"):
        return []
    t.setall("TBPM", [TBPM(encoding=3, text=[str(int(detected))])])
    return [f"TBPM: None -> '{int(detected)}' (detected)"]


def _frames_shown(t: ID3) -> dict[str, str]:
    """Every frame as the report shows it: text cut to 80 characters, a picture as its type and size."""
    return {k: (str(v)[:80] if not k.startswith("APIC") else f"{v.mime} {len(v.data)} bytes") for k, v in t.items()}


def _filled_note(filled: list[str]) -> list[str]:
    """The change line for the fields read_tags took from the filename (none if it took none)."""
    named = [x for x in filled if x != "no tag"]
    if not named:
        return []
    return [("no tag in file; " if "no tag" in filled else "") + "from the filename: " + ", ".join(named)]


def _drop_unlisted(t: ID3, allowed: set[str], extra: tuple[str, ...] | list[str] = ()) -> list[str]:
    """Remove every frame the allowlist doesn't keep (nor an album policy's keep_frames, extra); hidden and binary
    frames are named without their content."""
    changes: list[str] = []
    for k in list(t.keys()):
        if frame_allowed(k, allowed, extra):
            continue
        fid = k.split(":")[0]
        label = k if fid in ("TXXX", "COMM", "PRIV", "GEOB", "WXXX") and ":" in k else fid
        shown = "" if fid in ("PRIV", "GEOB", "MCDI", "USLT", "SYLT", "APIC") else f" ({str(t[k])[:40]})"
        changes.append(f"removed {label}{shown}")
        del t[k]
    return changes


def _artist_from_album_artist(t: ID3, album_artist: str | None) -> list[str]:
    """A song that names no artist (not even in its file name) gets the album's artist, unless that is Various
    Artists, which names nobody."""
    from mutagen.id3 import TPE1

    if _txt(t, "TPE1") or not album_artist or album_artist == VARIOUS:
        return []
    t.setall("TPE1", [TPE1(encoding=3, text=album_artist)])
    return [f"TPE1: None -> {album_artist!r} (the album artist)"]


def _set_album_values(t: ID3, p: TagPlan) -> list[str]:
    """Album, album artist and genre: the album's own values (a mixed album keeps the track's genre)."""
    from mutagen.id3 import TALB, TCON, TPE2

    changes: list[str] = []
    g = p["genre"] or (real_genre(_txt(t, "TCON")) if p["mixed_genres"] else None) or p["genre_fill"]
    for frame, cls, val in (("TALB", TALB, p["album"]), ("TPE2", TPE2, p["album_artist"]), ("TCON", TCON, g)):
        if _txt(t, frame) != val:
            changes.append(f"{frame}: {_txt(t, frame)!r} -> {val!r}")
            t.setall(frame, [cls(encoding=3, text=val)])
    return changes


def _set_year(t: ID3, album_year: str | None) -> list[str]:
    """The year as a 4-digit TYER: the track's own, else the album's; TDRC goes."""
    from mutagen.id3 import TYER

    y = (_txt(t, "TDRC") or _txt(t, "TYER") or "")[:4] or album_year
    old_y = _txt(t, "TDRC") or _txt(t, "TYER")
    t.delall("TDRC")
    t.delall("TYER")
    if not y:
        return []
    t.add(TYER(encoding=3, text=y))
    return [f"year: {old_y!r} -> {y!r}"] if old_y != y else []


def _track_number(
    t: ID3, name: str, opts: CleanOptions, n_files: int, numbers: Mapping[str, int] | None = None
) -> tuple[str | None, int]:
    """(the TRCK text, the track number): plan_album's number for it where it has one (no song of the album had a
    number, or the numbers start again partway), else its leading digits, or the override for a one-file album."""
    trk = _txt(t, "TRCK")
    m = re.match(r"\d+", trk) if trk else None
    n = (numbers or {}).get(name) or (int(m.group()) if m else None)
    if opts.get("track_override") and n_files == 1:
        n = int(opts["track_override"])
    if n is None:
        raise ValueError(f"{name}: no track number")
    return trk, n


def _new_title(
    t: ID3, n: int, marker: str | None, album_artist: str | None, opts: CleanOptions
) -> tuple[str | None, str | None]:
    """(the title now, the title it gets): the official title if one is given, the guest credit, then the
    EXPLICIT / CLEAN marker at the end. An album policy's keep_titles keeps the title as it is but for the marker;
    its marker_style "bracket" ends the title " (Explicit)" (a bare " EXPLICIT" becomes that)."""
    old_title = _txt(t, "TIT2")
    bracket = opts.get("marker_style") == "bracket"
    mk = re.search(r"\s+(EXPLICIT|CLEAN)\s*$", old_title or "")
    base_title = (old_title or "")[: mk.start()] if mk else old_title  # a match means a title
    if opts.get("keep_titles"):
        new_title = base_title
    else:
        titles = opts.get("titles", {})
        base_title = titles.get(n) or titles.get(str(n)) or fix_contractions(base_title)
        new_title = (
            feat_title(base_title, _txt(t, "TPE1"), album_artist, tuple(opts.get("feat_separators", [";"])))
            if opts.get("feat_in_title", True)
            else base_title
        )
    if marker and not title_marker(new_title):
        new_title = f"{new_title} {marker_text(marker, 'bracket' if bracket else 'word')}"
    return old_title, new_title


def _set_advisory(t: ID3, marker: str | None) -> list[str]:
    """ITUNESADVISORY 1 for EXPLICIT, 2 for CLEAN, and none at all otherwise (tag policy v2)."""
    from mutagen.id3 import TXXX

    want_adv = {"EXPLICIT": "1", "CLEAN": "2"}.get(marker) if marker else None
    have_adv = advisory(t)
    if marker and want_adv and str(have_adv) != want_adv:
        t.delall("TXXX:ITUNESADVISORY")
        t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text=want_adv))
        return [f"explicit flag: ITUNESADVISORY = {want_adv} ({marker.lower()})"]
    if not want_adv and (have_adv is not None or t.getall("TXXX:ITUNESADVISORY")):
        t.delall("TXXX:ITUNESADVISORY")
        return ["removed ITUNESADVISORY (no EXPLICIT/CLEAN marker)"]
    return []


def _set_title(t: ID3, old_title: str | None, new_title: str | None) -> list[str]:
    from mutagen.id3 import TIT2

    if new_title == old_title:
        return []
    t.setall("TIT2", [TIT2(encoding=3, text=new_title)])
    return [f"title: {old_title!r} -> {new_title!r}"]


def _set_artist(t: ID3, new_title: str | None, album_artist: str | None, opts: CleanOptions) -> list[str]:
    """A guest the title now credits comes out of the artist field (unless guest_out_of_artist is off)."""
    from mutagen.id3 import TPE1

    if not opts.get("guest_out_of_artist", True):
        return []
    old_artist = _txt(t, "TPE1")
    new_artist = artist_without_credited_guests(
        old_artist, new_title, album_artist, tuple(opts.get("feat_separators", [";"]))
    )
    if new_artist == old_artist:
        return []
    t.setall("TPE1", [TPE1(encoding=3, text=new_artist)])
    return [f"artist: {old_artist!r} -> {new_artist!r}"]


def _set_track(t: ID3, trk: str | None, new_trk: str) -> list[str]:
    """The track number as zero-padded digits only; written every time, reported only when it changes."""
    from mutagen.id3 import TRCK

    t.setall("TRCK", [TRCK(encoding=3, text=new_trk)])
    return [f"TRCK: {trk!r} -> {new_trk!r}"] if trk != new_trk else []


def _drop_unshared_sort(t: ID3, p: TagPlan) -> list[str]:
    """The album-level sort fields stay only when every track of the album has the same one."""
    changes: list[str] = []
    for k, keep in (("TSOA", p["keep_sort_album"]), ("TSO2", p["keep_sort_aa"])):
        if k in t and keep is None:
            changes.append(f"removed {k} (not identical across album)")
            t.delall(k)
    return changes


def _set_cover(t: ID3, opts: CleanOptions, album_cover: tuple[bytes, str] | None) -> list[str]:
    """One front cover, JPEG, at most 600x600: the file's own (normalised), else Apple's, else the album's."""
    from mutagen.id3 import APIC

    from .cover import normalise

    pics = t.getall("APIC")
    if pics:
        pics.sort(key=lambda x: 0 if x.type == 3 else 1)
        jpg, info = normalise(pics[0].data)
        if len(pics) == 1 and info.get("unchanged"):
            return []
        said = (
            f"cover: {len(pics)} picture(s), {info['source_format']} {tuple(info['source_size'])} "
            f"{len(pics[0].data) // 1024} KB -> one JPEG {tuple(info['size'])} {len(jpg) // 1024} KB"
        )
        t.delall("APIC")
        t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpg))
        return [said]
    if opts.get("cover_jpeg"):
        jpg, info = normalise(opts["cover_jpeg"])
        said = f"cover: none in file -> Apple's cover, JPEG {info['size']}"
        t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpg))
        return [said]
    if album_cover:
        t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=album_cover[0]))
        return [f"cover: none in file -> the album's cover (from {album_cover[1]})"]
    return ["WARNING: no cover in file"]


def _save_v23(t: ID3, dst: Path | io.BytesIO, allowed: set[str]) -> None:
    """Save as ID3v2.3 without ID3v1, keeping the v2.4 sort frames iTunes reads in v2.3 (update_to_v23 drops them).
    dst: the file, or the copy in memory."""
    carry = [fr for k in ("TSOP", "TSOA", "TSOT") if k in allowed for fr in t.getall(k)]
    t.update_to_v23()
    for fr in carry:
        t.add(fr)
    t.save(dst if isinstance(dst, io.BytesIO) else str(dst), v2_version=3, v1=0)


def _strip_ape_and_v1(dst: Path | io.BytesIO, src: bytes, name: str | None = None) -> list[str]:
    """Remove an APEv2 block, and every ID3v1 block the source ended with (save(v1=0) drops only the last one).
    dst: the file, or the copy in memory (name names it in the log)."""
    from mutagen.apev2 import APENoHeaderError, APEv2

    if isinstance(dst, Path):
        before = dst.read_bytes()
        copy = io.BytesIO(before)
        said = _strip_ape_and_v1(copy, src, dst.name)
        if copy.getvalue() != before:
            dst.write_bytes(copy.getvalue())
        return said
    changes: list[str] = []
    try:
        dst.seek(0)
        APEv2(dst).delete(dst)
        changes.append("removed APEv2 block")
    except APENoHeaderError:
        pass  # the usual case: the file has no APEv2 block
    except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a damaged block; the copy goes on with it, as before
        log.warning("%s: the APEv2 block could not be removed: %s: %s", name, type(e).__name__, e)
    if src[-128:-125] == b"TAG":
        changes.append("removed ID3v1 block")
        out = dst.getvalue()
        keep = v1_tail(out)
        if keep < len(out):
            dst.truncate(keep)
            changes.append(f"removed {(len(out) - keep) // 128} more ID3v1 block(s)")
    return changes
