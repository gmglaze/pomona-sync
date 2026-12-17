"""A store's file read for what a plugin needs to know of it: which song it is (BoughtSong), and what converting it
takes (its length, sample rate and channels). Tags only, through mutagen: never the audio, and never what a store writes
about its customer.

Apple's purchases (.m4a) carry the song's ids in atoms: cnID (the track), plID (the album or playlist), atID (the
artist) and rtng (2 clean, 1 or 4 explicit, 0 none). They also carry apID (the buyer's Apple ID e-mail), ownr (their
name) and purd (when it was bought): those three are never read, so they can't reach a log, a plan, a report or a
record (17 Dec 2026, owner's privacy rule). Amazon's MP3s name the song in a comment ("Amazon.com Song ID: 123456"),
and its order number is not read either. Any other format is read for its title, artist, album, album artist and track,
and ITUNESADVISORY when it has one.

A zip is read member by member from its listing (a member's tags are read in place, nothing is extracted here): the
songs it holds, each as a BoughtSong naming the zip and the member."""

from __future__ import annotations

import re
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from ...core.boughtsong import CLEAN, EXPLICIT, NONE, UNKNOWN, BoughtSong
from .deepwatch import SONGS

MAX_MEMBERS = 300  # songs read from one zip
MAX_MEMBER_BYTES = 2 << 30  # a member larger than this isn't a song
AMAZON = re.compile(r"Amazon\.com Song ID:\s*(\d+)", re.I)


@dataclass(frozen=True)
class Reading:
    """A song read from a store file: who it is, and what converting it takes (its sample rate and channels, 0 when
    the format doesn't say; estimated: its length is an estimate from a raw AAC stream's bit rate)."""

    song: BoughtSong
    rate: int
    channels: int
    estimated: bool


def _first(v: object) -> str:
    """The first text of a tag's value: an ID3 frame's text, a list's first, or the text itself ("" for none)."""
    if v is None:
        return ""
    if hasattr(v, "text"):
        v = v.text
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    return str(v).strip()


def _track(v: object) -> int:
    """A track number from "4", "4/12" or an MP4 (4, 12) pair (0 for none)."""
    if isinstance(v, list) and v and isinstance(v[0], tuple):
        return v[0][0] if isinstance(v[0][0], int) else 0
    m = re.match(r"\s*(\d+)", _first(v))
    return int(m.group(1)) if m else 0


def _int(tags: Any, key: str) -> int:
    v = tags.get(key)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else 0
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def read(source: str | Path | IO[bytes], path: str, member: str = "") -> Reading | None:
    """The song in a file (or a zip's member, opened as source), or None for one that isn't a song mutagen can read.
    path and member name it in the BoughtSong."""
    import mutagen
    from mutagen.mp4 import MP4

    name = member or path
    try:
        f = mutagen.File(source)
    except mutagen.MutagenError, OSError, ValueError, EOFError, struct.error, AttributeError:
        return None
    if f is None or f.info is None:
        return None
    length = float(getattr(f.info, "length", 0) or 0)
    if length <= 0:
        return None
    rate, channels = int(getattr(f.info, "sample_rate", 0) or 0), int(getattr(f.info, "channels", 0) or 0)
    estimated = type(f).__name__ == "AAC"
    song = _mp4(f.tags or {}, path, member, length) if isinstance(f, MP4) else _other(f, path, member, length)
    if not song.title:  # a song with no title in its tags is named by its file
        stem = Path(name.replace("\\", "/")).stem
        song = BoughtSong(**{**song.view(), "title": re.sub(r"^\d+[\s._-]+", "", stem)})
    return Reading(song, rate, channels, estimated)


def _mp4(tags: Any, path: str, member: str, length: float) -> BoughtSong:
    rating = tags.get("rtng")
    rating = rating[0] if isinstance(rating, list) and rating else None
    explicitness = (
        {0: NONE, 1: EXPLICIT, 4: EXPLICIT, 2: CLEAN}.get(rating, UNKNOWN) if isinstance(rating, int) else UNKNOWN
    )
    ids = (_int(tags, "cnID"), _int(tags, "plID"), _int(tags, "atID"))
    return BoughtSong(
        path=path,
        member=member,
        store="itunes" if any(ids) else "other",
        artist=_first(tags.get("\xa9ART")),
        album_artist=_first(tags.get("aART")),
        album=_first(tags.get("\xa9alb")),
        title=_first(tags.get("\xa9nam")),
        track=_track(tags.get("trkn")),
        seconds=length,
        apple_track=ids[0],
        apple_album=ids[1],
        apple_artist=ids[2],
        explicitness=explicitness,
    )


def _other(f: Any, path: str, member: str, length: float) -> BoughtSong:
    """MP3, FLAC, Ogg, Opus, WMA, WAV and AIFF: their text tags by each kind's own names."""
    from mutagen.asf import ASF
    from mutagen.id3 import ID3

    tags = f.tags
    amazon = ""
    advisory = ""
    if tags is None:
        names = {}
    elif isinstance(tags, ID3):
        names = {
            "title": _first(tags.get("TIT2")),
            "artist": _first(tags.get("TPE1")),
            "album_artist": _first(tags.get("TPE2")),
            "album": _first(tags.get("TALB")),
            "track": _first(tags.get("TRCK")),
        }
        for c in tags.getall("COMM"):
            m = AMAZON.search(" ".join(str(x) for x in c.text))
            if m:
                amazon = m.group(1)
        for x in tags.getall("TXXX"):
            if str(x.desc).upper() == "ITUNESADVISORY":
                advisory = _first(x.text)
    elif isinstance(f, ASF):
        names = {
            "title": _first([getattr(v, "value", v) for v in tags.get("Title") or []]),
            "artist": _first([getattr(v, "value", v) for v in tags.get("Author") or []]),
            "album_artist": _first([getattr(v, "value", v) for v in tags.get("WM/AlbumArtist") or []]),
            "album": _first([getattr(v, "value", v) for v in tags.get("WM/AlbumTitle") or []]),
            "track": _first([getattr(v, "value", v) for v in tags.get("WM/TrackNumber") or []]),
        }
    else:
        low = {str(k).lower(): v for k, v in dict(tags.as_dict() if hasattr(tags, "as_dict") else tags).items()}
        names = {
            "title": _first(low.get("title")),
            "artist": _first(low.get("artist")),
            "album_artist": _first(low.get("albumartist") or low.get("album artist")),
            "album": _first(low.get("album")),
            "track": _first(low.get("tracknumber")),
        }
        advisory = _first(low.get("itunesadvisory"))
    return BoughtSong(
        path=path,
        member=member,
        store="amazon" if amazon else "other",
        artist=names.get("artist", ""),
        album_artist=names.get("album_artist", ""),
        album=names.get("album", ""),
        title=names.get("title", ""),
        track=_track(names.get("track", "")),
        seconds=length,
        amazon_id=amazon,
        explicitness={"1": EXPLICIT, "2": CLEAN}.get(advisory, UNKNOWN),
    )


def members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The songs a zip holds, by their names (never a folder, a hidden or macOS resource file, or an oversize member),
    in the zip's order, at most MAX_MEMBERS."""
    out = []
    for i in zf.infolist():
        parts = i.filename.replace("\\", "/").split("/")
        if i.is_dir() or parts[0] == "__MACOSX" or any(p.startswith(".") for p in parts):
            continue
        if parts[-1].lower().endswith(SONGS) and 0 < i.file_size <= MAX_MEMBER_BYTES:
            out.append(i)
    return out[:MAX_MEMBERS]


def read_all(path: str | Path) -> tuple[list[Reading], int]:
    """Every song in a store file: the file's own song, or each song of a zip. Returns them with how many audio files
    the file held (a song mutagen couldn't read counts, so a zip with one is never taken for fully used). A zip that
    isn't one, or a file that isn't a song, gives none."""
    p = Path(path)
    if p.suffix.lower() != ".zip":
        got = read(str(p), str(p))
        return ([got] if got else []), 1
    out: list[Reading] = []
    try:
        with zipfile.ZipFile(p) as zf:
            names = members(zf)
            for info in names:
                with zf.open(info) as fh:
                    got = read(fh, str(p), info.filename)
                if got is not None:
                    out.append(got)
            return out, len(names)
    except zipfile.BadZipFile, OSError, NotImplementedError, RuntimeError, ValueError:
        return [], 0
