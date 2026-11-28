"""Build tiny synthetic MP3 files for the mp3info tests: every frame is written by hand (a header, then zeros), so
no encoder (lame, ffmpeg) is needed and no real music is ever involved.

The files are generated at test time (tests/test_mp3info.py builds them once per session), because the privacy
scan and .gitignore refuse every .mp3 in the repo except tests/fixtures/silence.mp3. To look at them yourself:

  python tools/make_fixtures.py [out folder]        (default: build/fixtures/mp3, which git ignores)

Each fixture is described by a spec: the MPEG version, the frames (bit rate, padding), an optional header frame
(Info, Xing or VBRI) and optional tags or junk around the audio. build() writes one and returns what it wrote.
"""

import sys
from pathlib import Path

VERSION_BITS = {1: 3, 2: 2, 2.5: 0}  # MPEG-1, MPEG-2, MPEG-2.5
BITRATES = {
    1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
RATES = {1: [44100, 48000, 32000], 2: [22050, 24000, 16000], 2.5: [11025, 12000, 8000]}
MODES = {"stereo": 0, "joint": 1, "dual": 2, "mono": 3}


def frame_length(version, kbps, rate, padding=0) -> int:
    return (144000 if version == 1 else 72000) * kbps // rate + padding


def side_info_size(version, mono) -> int:
    if version == 1:
        return 17 if mono else 32
    return 9 if mono else 17


def header(version=1, kbps=128, rate=44100, padding=0, mode="joint", crc=False, layer=3) -> bytes:
    """The 4-byte frame header for an MPEG audio frame (Layer III unless layer says otherwise)."""
    table = 1 if version == 1 else 2
    h = 0x7FF << 21
    h |= VERSION_BITS[version] << 19
    h |= {3: 1, 2: 2, 1: 3}[layer] << 17
    h |= (0 if crc else 1) << 16
    h |= BITRATES[table].index(kbps) << 12
    h |= RATES[version].index(rate) << 10
    h |= padding << 9
    h |= MODES[mode] << 6
    return h.to_bytes(4, "big")


def frame(version=1, kbps=128, rate=44100, padding=0, mode="joint", layer=3) -> bytes:
    """One silent frame: the header followed by zeros (zero side info means no coded audio)."""
    n = frame_length(version, kbps, rate, padding)
    return header(version, kbps, rate, padding, mode, layer=layer) + bytes(n - 4)


def xing_frame(kind, version, kbps, rate, mode, frames, audio_bytes) -> bytes:
    """A first frame carrying an Info / Xing header (after the side info) or a VBRI header (at byte 36)."""
    b = bytearray(frame(version, kbps, rate, 0, mode))
    if kind in ("Info", "Xing"):
        at = 4 + side_info_size(version, mode == "mono")
        body = kind.encode() + (3).to_bytes(4, "big") + frames.to_bytes(4, "big") + audio_bytes.to_bytes(4, "big")
    elif kind == "VBRI":
        at = 36
        body = (
            b"VBRI"
            + (1).to_bytes(2, "big")
            + (576).to_bytes(2, "big")
            + (75).to_bytes(2, "big")
            + audio_bytes.to_bytes(4, "big")
            + frames.to_bytes(4, "big")
            + bytes(8)
        )
    else:
        raise ValueError(kind)
    if at + len(body) > len(b):
        raise ValueError(f"{kind} header doesn't fit in a {len(b)}-byte frame")
    b[at : at + len(body)] = body
    return bytes(b)


def syncsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def id3v2(body_size=64, footer=False, major=3) -> bytes:
    """An ID3v2 tag of body_size bytes (one text frame, then zero padding), optionally with a v2.4 footer."""
    title = b"\x03Example Title"
    frame_ = b"TIT2" + (len(title).to_bytes(4, "big") if major == 3 else syncsafe(len(title))) + b"\x00\x00" + title
    if body_size < len(frame_):
        raise ValueError("tag too small")
    body = frame_ + bytes(body_size - len(frame_))
    flags = 0x10 if footer else 0
    out = b"ID3" + bytes([major, 0, flags]) + syncsafe(body_size) + body
    if footer:
        out += b"3DI" + bytes([major, 0, flags]) + syncsafe(body_size)
    return out


def id3v1() -> bytes:
    return b"TAG" + b"Example Title".ljust(30, b"\0") + bytes(95)


def apev2_footer_only() -> bytes:
    """A minimal APEv2 tag (one item, footer only, no header), as some taggers leave at the end of a file."""
    item = len(b"Example").to_bytes(4, "little") + (0).to_bytes(4, "little") + b"Title\0" + b"Example"
    size = len(item) + 32
    footer = (
        b"APETAGEX"
        + (2000).to_bytes(4, "little")
        + size.to_bytes(4, "little")
        + (1).to_bytes(4, "little")
        + bytes(4)
        + bytes(8)
    )
    return item + footer


# name -> spec. "frames" is a list of (kbps, padding) for the audio frames; "first" an optional header frame.
SPECS = {
    "cbr_128_info": {"version": 1, "rate": 44100, "mode": "joint", "first": "Info", "frames": [(128, 0)] * 37},
    "cbr_128_plain_tags": {
        "version": 1,
        "rate": 44100,
        "mode": "joint",
        "frames": [(128, 0), (128, 1)] * 10,
        "id3v2": 200,
        "id3v1": True,
    },
    "cbr_320_48k_footer": {
        "version": 1,
        "rate": 48000,
        "mode": "stereo",
        "frames": [(320, 0)] * 12,
        "id3v2": 100,
        "id3v2_footer": True,
        "id3v2_major": 4,
    },
    "vbr_xing": {
        "version": 1,
        "rate": 44100,
        "mode": "joint",
        "first": "Xing",
        "first_kbps": 128,
        "frames": [(128, 0), (160, 0), (192, 1), (96, 0), (256, 0)] * 4,
    },
    "vbr_vbri": {
        "version": 1,
        "rate": 44100,
        "mode": "joint",
        "first": "VBRI",
        "first_kbps": 128,
        "frames": [(112, 0), (224, 0), (160, 1)] * 5,
    },
    "mono_xing": {
        "version": 1,
        "rate": 44100,
        "mode": "mono",
        "first": "Xing",
        "first_kbps": 64,
        "frames": [(64, 0), (96, 0)] * 6,
    },
    "mono_cbr_32k": {"version": 1, "rate": 32000, "mode": "mono", "frames": [(48, 0)] * 15},
    "mpeg2_22k": {"version": 2, "rate": 22050, "mode": "joint", "frames": [(64, 0)] * 30},
    "mpeg2_mono_xing": {
        "version": 2,
        "rate": 24000,
        "mode": "mono",
        "first": "Xing",
        "first_kbps": 64,
        "frames": [(32, 0), (48, 0), (64, 0)] * 5,
    },
    "mpeg25_8k": {"version": 2.5, "rate": 8000, "mode": "mono", "frames": [(16, 0)] * 25},
    "junk_before": {
        "version": 1,
        "rate": 44100,
        "mode": "joint",
        "frames": [(128, 0)] * 8,
        "id3v2": 50,
        "junk": b"\x00\x12junk-bytes-with-no-sync\x00" * 3,
    },
    "false_sync_before": {
        "version": 1,
        "rate": 44100,
        "mode": "joint",
        "frames": [(128, 0)] * 8,
        "id3v2": 50,
        "junk": b"\x00\x01" + header(2, 32, 22050, 0, "mono") + b"\x00\x02\x03",
    },
    "apev2_tail": {
        "version": 1,
        "rate": 44100,
        "mode": "joint",
        "frames": [(128, 0)] * 6,
        "apev2": True,
        "id3v1": True,
    },
    "truncated_last": {"version": 1, "rate": 44100, "mode": "joint", "frames": [(128, 0)] * 6, "cut": 10},
    "layer2_only": {"version": 1, "rate": 44100, "mode": "joint", "frames": [(128, 0)] * 6, "layer": 2},
    "xing_only": {"version": 1, "rate": 44100, "mode": "joint", "first": "Xing", "first_kbps": 128, "frames": []},
}


def build(name: str, out_dir: Path) -> dict:
    """Write fixture `name` into out_dir; -> {"path", "spec", "audio_frames", "audio_bytes", "header_bytes"}."""
    s = SPECS[name]
    v, rate, mode = s["version"], s["rate"], s["mode"]
    audio = b"".join(frame(v, kbps, rate, pad, mode, layer=s.get("layer", 3)) for kbps, pad in s["frames"])
    first = b""
    if s.get("first"):
        first = xing_frame(s["first"], v, s.get("first_kbps", 128), rate, mode, len(s["frames"]), len(audio))
    data = id3v2(s["id3v2"], s.get("id3v2_footer", False), s.get("id3v2_major", 3)) if s.get("id3v2") else b""
    data += s.get("junk", b"") + first + audio
    if s.get("cut"):
        data = data[: -s["cut"]]
    if s.get("apev2"):
        data += apev2_footer_only()
    if s.get("id3v1"):
        data += id3v1()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{name}.mp3"
    p.write_bytes(data)
    return {
        "path": p,
        "spec": s,
        "audio_frames": len(s["frames"]),
        "audio_bytes": len(audio),
        "header_bytes": len(first),
    }


def build_all(out_dir: Path) -> dict:
    return {name: build(name, out_dir) for name in SPECS}


if __name__ == "__main__":
    out = Path(
        sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "build" / "fixtures" / "mp3"
    )
    built = build_all(out)
    total = sum(b["path"].stat().st_size for b in built.values())
    for name, b in built.items():
        print(f"{b['path'].stat().st_size:7d}  {b['path'].name}")
    print(f"{len(built)} files, {total} bytes in {out}")
