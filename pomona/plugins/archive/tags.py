"""The Archive plugin's cheap read of a song: its tags, length and cover, from the start of the file alone (the owner,
17 Dec 2026: an index of about 80,000 songs on a NAS must never read whole files).

An MP3 starts with its ID3v2 tag: 10 bytes that say how big the tag is, then frames (a name, a size and the text or
picture). Reading goes frame by frame: a small frame (title, artist, album, track, a TXXX) is read; a big one (the
cover, a lyrics frame, a private blob) is stepped over with a seek, so a song with a 2 MB cover costs a few KB. The
cover is read only when asked for (once per album). The length comes from the audio's first frame header and, for a
variable bit rate, its Xing/Info header (or VBRI), found in the few KB after the tag; a constant bit rate's is the
audio's size over its rate. Nothing past those is read.

A tag this reader doesn't follow (ID3v2.2, an unsynchronised tag, a damaged frame) is handed to mutagen on the tag's own
bytes (still only the tag region, never the audio). A file with no ID3v2 tag has only its length."""

from __future__ import annotations

import io
import logging
import os
import re
import struct
from dataclasses import dataclass
from typing import IO, Any

from mutagen import MutagenError

log = logging.getLogger(__name__)

# What opens a file: tests put a counting one here to prove how little is read
OPEN: Any = open
MAX_TEXT_FRAME = 4096  # a text frame bigger than this isn't a title or a name: stepped over
MAX_PICTURE = 8 * 1024 * 1024  # a cover bigger than this isn't read for a thumbnail
AUDIO_PEEK = 8192  # bytes read after the tag to find the first audio frame header
MAX_FRAMES = 400  # frames looked at in one tag (a damaged size can't make this loop on)
_MARK = re.compile(r"\s+(EXPLICIT|CLEAN)\s*$", re.I)
_NUM = re.compile(r"\d+")

_FIELDS = {
    "TIT2": "title",
    "TPE1": "artist",
    "TALB": "album",
    "TPE2": "album_artist",
    "TPOS": "disc",
    "TRCK": "track",
    "TYER": "year",
    "TDRC": "year",
    "TCON": "genre",
}
_BITRATES = {
    (1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_RATES = {1: (44100, 48000, 32000), 2: (22050, 24000, 16000), 25: (11025, 12000, 8000)}


@dataclass
class Song:
    """What a song says of itself: its tags (text, "" for none), its length in ms (0 when no frame header was found),
    and its explicit marking: 0 none, 1 explicit, 2 clean (a title ending EXPLICIT or CLEAN, else ITUNESADVISORY)."""

    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    disc: int = 0
    track: int = 0
    year: int = 0
    genre: str = ""
    ms: int = 0
    mark: int = 0
    tag_end: int = 0  # where the ID3v2 tag ends in the file (0: none)
    picture: tuple[int, int] | None = None  # (offset, size) of the cover frame's data in the file


def _syncsafe(b: bytes) -> int:
    return (b[0] & 0x7F) << 21 | (b[1] & 0x7F) << 14 | (b[2] & 0x7F) << 7 | (b[3] & 0x7F)


def _decode(body: bytes) -> list[str]:
    """The strings of a text frame's body (its first byte names the encoding)."""
    if not body:
        return []
    enc, data = body[0], body[1:]
    try:
        if enc == 1:
            text = data.decode("utf-16")
        elif enc == 2:
            text = data.decode("utf-16-be")
        elif enc == 3:
            text = data.decode("utf-8")
        else:
            text = data.decode("latin-1")
    except UnicodeError:
        text = data.decode("latin-1", "replace")
    return [t.strip() for t in text.replace("\ufeff", "").split("\x00")]


def _number(text: str) -> int:
    m = _NUM.match(text.strip())
    return int(m.group()) if m else 0


def _put(song: Song, field: str, text: str) -> None:
    if field in ("disc", "track"):
        setattr(song, field, _number(text.split("/")[0]))
    elif field == "year":
        m = re.match(r"\d{4}", text.strip())
        song.year = song.year or (int(m.group()) if m else 0)
    elif not getattr(song, field):
        setattr(song, field, text)


def _advisory(body: bytes) -> int:
    """The ITUNESADVISORY TXXX frame's value: 1 explicit, 2 clean, else 0."""
    parts = _decode(body)
    if len(parts) >= 2 and parts[0].upper() == "ITUNESADVISORY":
        return {"1": 1, "2": 2}.get(parts[1].strip(), 0)
    return 0


def _frames(f: IO[bytes], header: bytes, song: Song, want_picture: bool) -> bool:
    """Read the tag's frames into song; False when the tag isn't one this reader follows (the caller falls back)."""
    ver, flags = header[3], header[5]
    size = _syncsafe(header[6:10])
    song.tag_end = 10 + size + (10 if ver == 4 and flags & 0x10 else 0)
    if ver not in (3, 4) or flags & 0x80:  # v2.2, or a tag unsynchronised as a whole
        return False
    pos, end = 10, 10 + size
    if flags & 0x40:  # an extended header: skipped
        f.seek(10)
        ext = f.read(4)
        if len(ext) < 4:
            return False
        pos += _syncsafe(ext) if ver == 4 else int.from_bytes(ext, "big") + 4
    advisory = 0
    for _ in range(MAX_FRAMES):
        if pos + 10 > end:
            break
        f.seek(pos)
        h = f.read(10)
        if len(h) < 10 or h[0] == 0:  # the padding
            break
        name = h[:4].decode("latin-1")
        n = _syncsafe(h[4:8]) if ver == 4 else int.from_bytes(h[4:8], "big")
        fl = int.from_bytes(h[8:10], "big")
        if not re.fullmatch(r"[A-Z0-9]{4}", name) or pos + 10 + n > end + 1:
            return False
        compressed = fl & (0x004F if ver == 4 else 0x00E0)  # compressed, encrypted, grouped or unsynchronised
        field = _FIELDS.get(name)
        if field and not compressed and 0 < n <= MAX_TEXT_FRAME:
            _put(song, field, next((t for t in _decode(f.read(n)) if t), ""))
        elif name == "TXXX" and not compressed and 0 < n <= MAX_TEXT_FRAME:
            advisory = advisory or _advisory(f.read(n))
        elif name == "APIC" and want_picture and song.picture is None and n <= MAX_PICTURE + 200:
            song.picture = (pos + 10, n)
        pos += 10 + n
    if not song.mark:
        m = _MARK.search(song.title)
        song.mark = (1 if m.group(1).upper() == "EXPLICIT" else 2) if m else advisory
    return True


def _mutagen(path: str, tag: bytes, song: Song) -> None:
    """The tag's own bytes read by mutagen (a tag this reader doesn't follow)."""
    from mutagen.id3 import ID3

    try:
        t = ID3(fileobj=io.BytesIO(tag))
    except (MutagenError, ValueError, struct.error, IndexError, UnicodeError, OverflowError) as e:  # a damaged tag
        log.debug("%s: its tag can't be read: %s", path, e)
        return

    def text(key: str) -> str:
        f = t.get(key)
        return str(f.text[0]) if f is not None and getattr(f, "text", None) else ""

    song.title, song.artist, song.album = text("TIT2"), text("TPE1"), text("TALB")
    song.album_artist, song.genre = text("TPE2"), text("TCON")
    song.disc, song.track = _number(text("TPOS").split("/")[0]), _number(text("TRCK").split("/")[0])
    m = re.match(r"\d{4}", text("TDRC") or text("TYER"))
    song.year = int(m.group()) if m else 0
    adv = next((str(f.text[0]) for f in t.getall("TXXX") if f.desc.upper() == "ITUNESADVISORY" and f.text), "")
    mark = _MARK.search(song.title)
    song.mark = (1 if mark.group(1).upper() == "EXPLICIT" else 2) if mark else {"1": 1, "2": 2}.get(adv.strip(), 0)
    pics = t.getall("APIC")
    if pics:
        song.picture = (-1, len(pics[0].data))  # -1: the picture is taken from the tag again, by read_picture


def _length(f: IO[bytes], start: int, total: int) -> int:
    """The length in ms from the first audio frame at or after start (the Xing/Info or VBRI header's frame count, else
    the audio's size over the first frame's bit rate); 0 when no frame header is found."""
    f.seek(start)
    data = f.read(AUDIO_PEEK)
    i = 0
    while i + 4 <= len(data):
        if data[i] == 0xFF and data[i + 1] & 0xE0 == 0xE0:
            got = _frame(data, i, start, total)
            if got:
                return got
        i += 1
    return 0


def _frame(data: bytes, i: int, start: int, total: int) -> int:
    b1, b2, b3 = data[i + 1], data[i + 2], data[i + 3]
    vcode, layer = (b1 >> 3) & 3, 4 - ((b1 >> 1) & 3)
    if vcode == 1 or layer == 4 or b2 >> 4 == 15 or (b2 >> 2) & 3 == 3 or b2 >> 4 == 0:
        return 0
    version = {3: 1, 2: 2, 0: 25}[vcode]
    rate = _RATES[version][(b2 >> 2) & 3]
    table = _BITRATES.get((1 if version == 1 else 2, layer))
    if table is None:
        return 0
    kbps = table[b2 >> 4]
    spf = 384 if layer == 1 else 1152 if layer == 2 or version == 1 else 576
    mono = (b3 >> 6) == 3
    side = (17 if mono else 32) if version == 1 else (9 if mono else 17)
    frames = 0
    for tag, at in ((b"Xing", i + 4 + side), (b"Info", i + 4 + side), (b"VBRI", i + 4 + 32)):
        if data[at : at + 4] == tag:
            if tag == b"VBRI":
                frames = int.from_bytes(data[at + 14 : at + 18], "big")
            elif int.from_bytes(data[at + 4 : at + 8], "big") & 1:
                frames = int.from_bytes(data[at + 8 : at + 12], "big")
            break
    if frames:
        return round(frames * spf * 1000 / rate)
    return round(max(0, total - start - i) * 8 / kbps) if kbps else 0


def read(path: str | os.PathLike[str], size: int | None = None, want_picture: bool = False) -> Song:
    """A song's tags and length, read from the start of the file alone (see the module's docstring). size: the file's
    size when the caller has it (the listing did); want_picture: also where its cover is (Song.picture)."""
    song = Song()
    with OPEN(path, "rb") as f:
        head = f.read(10)
        if (
            head[:3] == b"ID3"
            and len(head) == 10
            and not any(b & 0x80 for b in head[6:10])
            and not _frames(f, head, song, want_picture)
        ):
            f.seek(0)
            _mutagen(os.fspath(path), f.read(song.tag_end), song)
        if size is None:
            f.seek(0, os.SEEK_END)
            size = f.tell()
        song.ms = _length(f, song.tag_end, size)
    return song


def picture(path: str | os.PathLike[str], song: Song) -> bytes:
    """The cover's bytes of a song read with want_picture (b"" for none): its APIC frame's data, past the encoding, the
    MIME type, the picture type and the description."""
    if song.picture is None:
        return b""
    off, n = song.picture
    with OPEN(path, "rb") as f:
        if off < 0:  # mutagen's: the tag again
            from mutagen.id3 import ID3

            f.seek(0)
            try:
                pics = ID3(fileobj=io.BytesIO(f.read(song.tag_end))).getall("APIC")
            except MutagenError, ValueError, struct.error, IndexError, UnicodeError, OverflowError:
                return b""
            return bytes(pics[0].data) if pics else b""
        f.seek(off)
        body = f.read(n)
    return _apic_data(body)


def _apic_data(body: bytes) -> bytes:
    if len(body) < 4:
        return b""
    enc = body[0]
    mime_end = body.find(b"\x00", 1)
    if mime_end < 0:
        return b""
    i = mime_end + 2  # past the picture type byte
    if enc in (1, 2):  # a UTF-16 description ends with two zero bytes on an even boundary
        while i + 1 < len(body) and not (body[i] == 0 and body[i + 1] == 0):
            i += 2
        i += 2
    else:
        i = body.find(b"\x00", i) + 1
        if i == 0:
            return b""
    return body[i:]
