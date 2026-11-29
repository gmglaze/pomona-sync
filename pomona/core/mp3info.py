"""Minimal MPEG audio frame walker: what an insert_track needs to describe an MP3
(format code, sample rate, channels, frame count, coded samples, total time, bit rate).
Counting follows the rustunes write-up of Apple's rule (docs/06 section 13.1):
an 'Info' (CBR) header frame is counted, a 'Xing' or 'VBRI' header frame is not."""

from pathlib import Path
from typing import TypedDict

from .models import Mp3Info

BR = {
    1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
SR = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
FMT = {3: 301, 2: 302, 0: 303}


class _Header(TypedDict):
    """One MPEG frame header: version, bit rate (kbps), sample rate, frame length, mono, samples per frame."""

    ver: int
    br: int
    sr: int
    len: int
    mono: bool
    spf: int


def _id3_end(b: bytes) -> int:
    if b[:3] != b"ID3":
        return 0
    size = (b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9]
    return 10 + size + (10 if b[5] & 0x10 else 0)


def _hdr(b: bytes, pos: int) -> _Header | None:
    if pos + 4 > len(b):
        return None
    h = int.from_bytes(b[pos : pos + 4], "big")
    if (h >> 21) & 0x7FF != 0x7FF:
        return None
    ver = (h >> 19) & 3
    layer = (h >> 17) & 3
    bri = (h >> 12) & 0xF
    sri = (h >> 10) & 3
    if ver == 1 or layer != 1 or bri in (0, 15) or sri == 3:
        return None  # Layer III only
    tbl = 1 if ver == 3 else 2
    br = BR[tbl][bri]
    sr = SR[ver][sri]
    pad = (h >> 9) & 1
    mode = (h >> 6) & 3
    length = (144000 * br // sr + pad) if ver == 3 else (72000 * br // sr + pad)
    return {"ver": ver, "br": br, "sr": sr, "len": length, "mono": mode == 3, "spf": 1152 if ver == 3 else 576}


def _locks(b: bytes, pos: int, h: _Header, end: int) -> bool:
    """The first frame counts only if the next header follows right after it (or the audio ends there), so a stray
    sync in junk before the audio can't set the file's format."""
    nxt = _hdr(b, pos + h["len"]) if pos + h["len"] < end else h
    return nxt is not None and (nxt["ver"], nxt["sr"]) == (h["ver"], h["sr"])


def analyse(path: str | Path, data: bytes | None = None) -> Mp3Info:
    """The MP3 at path, or its bytes in data when the caller has them (path then only names it in an error)."""
    b = Path(path).read_bytes() if data is None else data
    pos = _id3_end(b)
    end = len(b)
    if end >= 128 and b[end - 128 : end - 125] == b"TAG":
        end -= 128
    first = None
    frames = 0
    audio_bytes = 0
    vbr_header = False
    skipped = 0
    while pos < end:
        h = _hdr(b, pos)
        if h is not None and first is None and not _locks(b, pos, h, end):
            h = None
        if h is None or pos + h["len"] > end + 1:
            nxt = b.find(b"\xff", pos + 1, end)
            if nxt < 0:
                break
            skipped += nxt - pos
            pos = nxt
            continue
        if first is None:
            first = h
            side = (32 if not h["mono"] else 17) if h["ver"] == 3 else (17 if not h["mono"] else 9)
            tag = b[pos + 4 + side : pos + 8 + side]
            if tag == b"Xing" or b[pos + 36 : pos + 40] == b"VBRI":
                vbr_header = True
                pos += h["len"]
                continue  # not counted
        frames += 1
        audio_bytes += h["len"]
        pos += h["len"]
    if first is None or frames == 0:
        raise ValueError(f"no MPEG Layer III frames in {path}")
    samples = frames * first["spf"]
    total_ms = samples * 1000 // first["sr"]
    bit_rate = (audio_bytes * 8 // total_ms) if vbr_header else first["br"]
    return {
        "audio_format": FMT[first["ver"]],
        "sample_rate": first["sr"],
        "channels": 1 if first["mono"] else 2,
        "frames": frames,
        "samples": samples,
        "total_time_ms": total_ms,
        "bit_rate": bit_rate,
        "vbr_header": vbr_header,
        "skipped_bytes": skipped,
    }
