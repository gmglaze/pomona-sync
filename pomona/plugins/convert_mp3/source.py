"""A song to convert, read with mutagen (its headers and tags, never its audio): how long it is, its sample rate and
channels, for the encoder and the check after it, and what its tags carry over to the MP3 (Carried).

Each format keeps its tags its own way, and each is read into the same Carried: Vorbis comments (FLAC, Ogg Vorbis,
Opus, FLAC in Ogg), MP4 atoms (AAC and ALAC in .m4a), ASF attributes (WMA) and ID3 (in a WAV or an AIFF). The tags
are carried as they are: the normal import cleans them afterwards (its tag policy), so nothing here second-guesses
them. A tag with several values (two artists, say) is carried as one text, the values joined with "; ", which is how
Pomona's tag cleaner splits artists. Only what Pomona's import uses is carried: title, artist, album, album artist,
track and disc numbers (with their totals), year, genre, composer, lyrics, ITUNESADVISORY and the front cover."""

from __future__ import annotations

import base64
import struct
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ADVISORY = "ITUNESADVISORY"
SEP = "; "
PNG = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Picture:
    data: bytes
    mime: str  # image/jpeg or image/png


Typed = tuple[int, Picture]  # a picture with its type, as a tag keeps it (3: the front cover)


@dataclass(frozen=True)
class Carried:
    """What a song's tags carry over to its MP3 ("" for a tag it doesn't have)."""

    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    track: str = ""  # "3", or "3/12" with the album's count
    disc: str = ""  # "1", or "1/2"
    year: str = ""  # as the song has it: "2019", or "2019-05-03"
    genre: str = ""
    composer: str = ""
    lyrics: str = ""
    advisory: str = ""  # ITUNESADVISORY: "1" explicit, "2" clean
    cover: Picture | None = None


@dataclass(frozen=True)
class Song:
    path: Path
    length: float  # seconds
    rate: int  # samples a second; 0 when the format doesn't say (Opus decodes at 48 kHz)
    channels: int  # 0 when the format doesn't say
    estimated: bool  # its length is an estimate from its bit rate (a raw AAC stream has no count of its samples)
    tags: Carried


def read(path: Path) -> Song:
    """The song's length, rate, channels and tags. ValueError, in the owner's words, for a file mutagen can't read."""
    import mutagen
    from mutagen.aac import AAC

    try:
        f = mutagen.File(str(path))
    except (mutagen.MutagenError, OSError, ValueError, EOFError, struct.error) as e:
        raise ValueError(f"{path.name} can't be read as a song ({type(e).__name__}: {e})") from None
    if f is None:
        raise ValueError(f"{path.name} isn't in a format Pomona can read")
    info = f.info
    length = float(getattr(info, "length", 0) or 0)
    if length <= 0:
        raise ValueError(f"{path.name}: how long it is can't be read")
    rate, channels = int(getattr(info, "sample_rate", 0) or 0), int(getattr(info, "channels", 0) or 0)
    return Song(path, length, rate, channels, isinstance(f, AAC), carried(f))


def carried(f: Any) -> Carried:
    """What a file mutagen read carries over, by the kind of tag its format has."""
    from mutagen.asf import ASF
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4

    tags = f.tags
    if tags is None:
        return Carried()
    if isinstance(f, MP4):
        return from_mp4(tags)
    if isinstance(f, ASF):
        return from_asf(tags)
    if isinstance(tags, ID3):
        return from_id3(tags)
    if not hasattr(tags, "as_dict"):  # not Vorbis comments either: a tag of a kind it doesn't carry
        return Carried()
    comments = {k.lower(): [str(v) for v in vs] for k, vs in tags.as_dict().items()}
    pics = [_flac_picture(p) for p in f.pictures] if isinstance(f, FLAC) else _ogg_pictures(comments)
    return from_vorbis(comments, [p for p in pics if p is not None])


# ---- each format's tags -------------------------------------------------------------------------------------------
def _join(values: Iterable[object]) -> str:
    return SEP.join(dict.fromkeys(s for s in (str(v).strip() for v in values) if s))


def _numbered(number: str, total: str) -> str:
    """A track or disc number with its total ("3", "12" -> "3/12"); the number as it is when it has one already."""
    number, total = number.strip(), total.strip()
    return f"{number}/{total}" if number and total and "/" not in number else number


def _advisory(value: str) -> str:
    return value if value in ("1", "2") else ""


def from_vorbis(comments: Mapping[str, Sequence[str]], pictures: Sequence[Typed] = ()) -> Carried:
    """Vorbis comments (FLAC, Ogg Vorbis, Opus), their keys in lower case, and the pictures beside them."""

    def first(*keys: str) -> str:
        for k in keys:
            if got := _join(comments.get(k) or []):
                return got
        return ""

    return Carried(
        title=first("title"),
        artist=first("artist"),
        album=first("album"),
        album_artist=first("albumartist", "album artist", "album_artist"),
        track=_numbered(first("tracknumber"), first("tracktotal", "totaltracks")),
        disc=_numbered(first("discnumber"), first("disctotal", "totaldiscs")),
        year=first("date", "year"),
        genre=first("genre"),
        composer=first("composer"),
        lyrics=first("lyrics", "unsyncedlyrics"),
        advisory=_advisory(first("itunesadvisory")),
        cover=_front(pictures),
    )


def from_mp4(tags: Mapping[str, Any]) -> Carried:
    """MP4 atoms (AAC and ALAC in an .m4a)."""

    def text(key: str) -> str:
        return _join(tags.get(key) or [])

    def pair(key: str) -> str:
        got = tags.get(key) or []
        if not got or not isinstance(got[0], tuple) or not got[0][0]:
            return ""
        n, total = got[0]
        return _numbered(str(n), str(total) if total else "")

    covers = [_picture(bytes(c)) for c in tags.get("covr") or []]
    return Carried(
        title=text("\xa9nam"),
        artist=text("\xa9ART"),
        album=text("\xa9alb"),
        album_artist=text("aART"),
        track=pair("trkn"),
        disc=pair("disk"),
        year=text("\xa9day"),
        genre=text("\xa9gen"),
        composer=text("\xa9wrt"),
        lyrics=text("\xa9lyr"),
        advisory=_mp4_advisory(tags),
        cover=next((c for c in covers if c is not None), None),
    )


def _mp4_advisory(tags: Mapping[str, Any]) -> str:
    """iTunes' own ITUNESADVISORY atom when there is one, else its rating atom (rtng: 1 or 4 explicit, 2 clean)."""
    free = [bytes(v).decode("utf-8", "replace").strip() for v in tags.get(f"----:com.apple.iTunes:{ADVISORY}") or []]
    if free:
        return _advisory(free[0])
    rating = [v for v in tags.get("rtng") or [] if isinstance(v, int)]
    return {1: "1", 4: "1", 2: "2"}.get(rating[0], "") if rating else ""


def from_asf(tags: Mapping[str, Any]) -> Carried:
    """ASF attributes (WMA). WM/TrackNumber counts from 1; the older WM/Track counts from 0."""

    def text(*keys: str) -> str:
        for k in keys:
            if got := _join(getattr(v, "value", v) for v in tags.get(k) or []):
                return got
        return ""

    track = text("WM/TrackNumber")
    if not track and (old := text("WM/Track")).isdigit():
        track = str(int(old) + 1)
    pics = [_asf_picture(bytes(getattr(v, "value", b""))) for v in tags.get("WM/Picture") or []]
    return Carried(
        title=text("Title"),
        artist=text("Author"),
        album=text("WM/AlbumTitle"),
        album_artist=text("WM/AlbumArtist"),
        track=track,
        disc=text("WM/PartOfSet"),
        year=text("WM/Year"),
        genre=text("WM/Genre"),
        composer=text("WM/Composer"),
        lyrics=text("WM/Lyrics"),
        advisory=_advisory(text(ADVISORY)),
        cover=_front([p for p in pics if p is not None]),
    )


def from_id3(tags: Any) -> Carried:
    """An ID3 tag (in a WAV or an AIFF; and the MP3 it made, read back)."""

    def text(key: str) -> str:
        frame = tags.get(key)
        return _join(frame.text) if frame is not None and getattr(frame, "text", None) else ""

    genre = tags.get("TCON")
    lyrics = tags.getall("USLT")
    advisory = [f for f in tags.getall("TXXX") if str(f.desc).upper() == ADVISORY]
    pics = sorted(tags.getall("APIC"), key=lambda p: 0 if p.type == 3 else 1)
    return Carried(
        title=text("TIT2"),
        artist=text("TPE1"),
        album=text("TALB"),
        album_artist=text("TPE2"),
        track=text("TRCK"),
        disc=text("TPOS"),
        year=text("TDRC"),
        genre=_join(genre.genres) if genre is not None else "",
        composer=text("TCOM"),
        lyrics=str(lyrics[0].text).strip() if lyrics else "",
        advisory=_advisory(_join(advisory[0].text)) if advisory else "",
        cover=Picture(bytes(pics[0].data), str(pics[0].mime) or "image/jpeg") if pics else None,
    )


# ---- pictures -----------------------------------------------------------------------------------------------------
def _front(pictures: Sequence[Typed]) -> Picture | None:
    """The front cover among a song's pictures (each with its type: 3 is the front cover), else its first."""
    fronts = [p for kind, p in pictures if kind == 3]
    return fronts[0] if fronts else pictures[0][1] if pictures else None


def _flac_picture(p: Any) -> Typed | None:
    data = bytes(getattr(p, "data", b"") or b"")
    return (int(p.type), Picture(data, str(p.mime or "image/jpeg"))) if data else None


def _ogg_pictures(comments: Mapping[str, Sequence[str]]) -> list[Typed | None]:
    """The pictures an Ogg file keeps in its comments: METADATA_BLOCK_PICTURE, a FLAC picture block in base64."""
    from mutagen.flac import Picture as FlacPicture

    out: list[Typed | None] = []
    for b64 in comments.get("metadata_block_picture") or []:
        try:
            out.append(_flac_picture(FlacPicture(base64.b64decode(b64))))
        except ValueError, struct.error, TypeError:
            continue  # a damaged block: the song's other pictures, or the folder's image, are used
    return out


def _asf_picture(raw: bytes) -> Typed | None:
    """A WM/Picture value: its type (a byte), the picture's length (4 bytes), its MIME type and its description (each
    UTF-16 ending in a zero), then the picture. None for one that doesn't read so."""
    try:
        kind, size = raw[0], struct.unpack_from("<I", raw, 1)[0]
    except IndexError, struct.error:
        return None
    pos, texts = 5, []
    for _ in range(2):
        end = pos
        while end + 1 < len(raw) and raw[end : end + 2] != b"\x00\x00":
            end += 2
        if end + 1 >= len(raw):
            return None
        texts.append(raw[pos:end].decode("utf-16-le", "replace"))
        pos = end + 2
    data = raw[pos : pos + size]
    return (kind, Picture(data, texts[0] or "image/jpeg")) if data else None


def with_cover(tags: Carried, cover: Picture | None) -> Carried:
    """The tags with the album's cover where the song has none of its own."""
    return tags if tags.cover is not None or cover is None else replace(tags, cover=cover)


def _picture(data: bytes) -> Picture | None:
    """A JPEG or PNG picture, by its first bytes; None for anything else."""
    if data.startswith(PNG):
        return Picture(data, "image/png")
    return Picture(data, "image/jpeg") if data.startswith(b"\xff\xd8") else None


def picture_of(path: Path) -> Picture | None:
    """An image file as a cover (the folder's own, when the songs carry none)."""
    return _picture(path.read_bytes())
