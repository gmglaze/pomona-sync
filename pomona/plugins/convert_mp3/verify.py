"""The check of each new MP3 before anything else happens: every one of its MPEG frames read (Pomona's own frame walker,
pomona/core/mp3info.py, the one an iPod send describes songs with), a constant 320 kbps at the sample rate asked for,
as long as the song it came from, and its tags and cover read back as they were written.

How long: within TOLERANCE seconds of the song (an MP3 adds a few frames of the encoder's own, about 0.05 s). A raw AAC
stream (.aac) says how long it is only as an estimate from its bit rate, so within ESTIMATED of its length too."""

from __future__ import annotations

from pathlib import Path

from ...core import mp3info
from . import carry, encode
from .source import Carried, Song

TOLERANCE = 0.5  # seconds
ESTIMATED = 0.05  # of the length, for a song whose length is an estimate


def check(mp3: Path, song: Song, tags: Carried) -> None:
    """ValueError, saying what is wrong, unless the MP3 made from song is whole and carries tags."""
    name = song.path.name
    try:
        info = mp3info.analyse(mp3)
    except (ValueError, OSError) as e:
        raise ValueError(f"{name}: its MP3 can't be read back ({e})") from None
    if info["bit_rate"] != encode.BITRATE or info["vbr_header"]:
        raise ValueError(f"{name}: its MP3 isn't a constant {encode.BITRATE} kbps ({info['bit_rate']} kbps)")
    rates = (encode.rate_for(song.rate),) if song.rate else encode.KEPT
    if info["sample_rate"] not in rates:
        raise ValueError(f"{name}: its MP3 is at {info['sample_rate']} Hz, not {' or '.join(map(str, rates))} Hz")
    seconds = info["total_time_ms"] / 1000
    allowed = max(TOLERANCE, ESTIMATED * song.length) if song.estimated else TOLERANCE
    if abs(seconds - song.length) > allowed:
        raise ValueError(f"{name}: its MP3 is {seconds:.1f} s long, the song {song.length:.1f} s")
    from mutagen import MutagenError

    try:
        back = carry.read_back(mp3)
    except (MutagenError, ValueError, OSError) as e:
        raise ValueError(f"{name}: its MP3's tag can't be read back ({type(e).__name__})") from None
    wrong = carry.differences(tags, back)
    if wrong:
        raise ValueError(f"{name}: its MP3's {', '.join(wrong)} didn't read back as written")
