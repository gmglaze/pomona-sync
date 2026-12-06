"""The formats Convert to MP3 takes, by file ending: FLAC, WAV, AIFF, ALAC or AAC (.m4a, .mp4, .aac), WMA, Ogg (Vorbis,
or FLAC or Opus in an .oga) and Opus. Whether a format is lossy is what the plan says about it.

Three endings hold either a lossless or a lossy format: .m4a and .mp4 (ALAC or AAC), .wma (WMA Lossless or WMA) and
.oga (FLAC, Vorbis or Opus). For those the file's header says which (sniff: mutagen reads the container's
description, or the first bytes of an Ogg stream), never the whole file; one that can't be read is taken as the lossy
one, so the plan never claims more than a song has."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MP3 = ".mp3"


@dataclass(frozen=True)
class Format:
    name: str  # as the plan says it: "FLAC", "AAC"
    lossy: bool


FLAC = Format("FLAC", False)
ALAC = Format("ALAC", False)
AAC = Format("AAC", True)
WMA = Format("WMA", True)
WMA_LOSSLESS = Format("WMA Lossless", False)
VORBIS = Format("Ogg Vorbis", True)
OPUS = Format("Opus", True)

BY_ENDING: dict[str, Format] = {
    ".flac": FLAC,
    ".wav": Format("WAV", False),
    ".aif": Format("AIFF", False),
    ".aiff": Format("AIFF", False),
    ".aifc": Format("AIFF", False),
    ".m4a": AAC,
    ".mp4": AAC,
    ".aac": AAC,
    ".wma": WMA,
    ".ogg": VORBIS,
    ".oga": VORBIS,
    ".opus": OPUS,
}
SNIFFED = (".m4a", ".mp4", ".wma", ".oga")  # endings whose file says which format it holds
CONVERTED = tuple(BY_ENDING)  # the endings of the songs it converts
AUDIO = (*CONVERTED, MP3)  # the endings of every song in an album folder


def ending(name: str) -> str:
    return Path(name).suffix.lower()


def converted(name: str) -> bool:
    """Whether a file is a song this plugin converts (by its name; hidden files, such as the "._" ones a Mac leaves,
    are not songs)."""
    return not name.startswith(".") and ending(name) in BY_ENDING


def is_mp3(name: str) -> bool:
    return not name.startswith(".") and ending(name) == MP3


def of(path: Path) -> Format | None:
    """The format of a song, by its ending; for the endings that hold either kind, as its header says (sniff)."""
    fmt = BY_ENDING.get(ending(path.name))
    if fmt is None or ending(path.name) not in SNIFFED:
        return fmt
    return sniff(path, fmt)


def sniff(path: Path, fallback: Format) -> Format:
    """Which format a .m4a, .mp4, .wma or .oga holds, from its header; fallback when the header can't be read."""
    end = ending(path.name)
    try:
        if end == ".oga":
            with open(path, "rb") as f:
                head = f.read(64)
            return FLAC if b"\x7fFLAC" in head else OPUS if b"OpusHead" in head else VORBIS
        if end == ".wma":
            from mutagen.asf import ASF

            name = str(getattr(ASF(str(path)).info, "codec_name", "") or "")
            return WMA_LOSSLESS if "lossless" in name.lower() else WMA
        from mutagen.mp4 import MP4

        return ALAC if str(getattr(MP4(str(path)).info, "codec", "") or "").startswith("alac") else AAC
    except Exception:  # noqa: BLE001 - mutagen raises many kinds of error on a damaged header; it reads as fallback
        return fallback
