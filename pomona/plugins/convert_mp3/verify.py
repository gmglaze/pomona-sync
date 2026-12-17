"""The check of each new MP3 before anything else happens: its audio (core/mp3encode.check_audio: every MPEG frame
read, a constant 320 kbps at the sample rate asked for, as long as the song it came from) and its tags and cover read
back as they were written."""

from __future__ import annotations

from pathlib import Path

from ...core import mp3encode
from . import carry
from .source import Carried, Song

TOLERANCE = mp3encode.TOLERANCE
ESTIMATED = mp3encode.ESTIMATED


def check(mp3: Path, song: Song, tags: Carried) -> None:
    """ValueError, saying what is wrong, unless the MP3 made from song is whole and carries tags."""
    name = song.path.name
    mp3encode.check_audio(mp3, name, song.rate, song.length, song.estimated)
    from mutagen import MutagenError

    try:
        back = carry.read_back(mp3)
    except (MutagenError, ValueError, OSError) as e:
        raise ValueError(f"{name}: its MP3's tag can't be read back ({type(e).__name__})") from None
    wrong = carry.differences(tags, back)
    if wrong:
        raise ValueError(f"{name}: its MP3's {', '.join(wrong)} didn't read back as written")
