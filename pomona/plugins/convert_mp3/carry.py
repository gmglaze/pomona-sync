"""The carried tags written into a new MP3 as ID3v2.3 (what the iPod and Pomona's own tag cleaner read), without
ID3v1, and read back to check them.

ffmpeg writes the audio alone (no tag at all), so the tag holds only what the song carried: its text frames, the
lyrics (USLT), ITUNESADVISORY (a TXXX frame) and the cover as the front cover (APIC type 3). A date with a day ("2019-
05-03") is written as ID3v2.3 keeps it (TYER and TDAT)."""

from __future__ import annotations

from pathlib import Path

from .source import ADVISORY, Carried, from_id3

TEXT = (
    ("title", "TIT2"),
    ("artist", "TPE1"),
    ("album", "TALB"),
    ("album_artist", "TPE2"),
    ("track", "TRCK"),
    ("disc", "TPOS"),
    ("year", "TDRC"),
    ("genre", "TCON"),
    ("composer", "TCOM"),
)
# What must read back exactly as it was written. Year and genre are left out: ID3v2.3 keeps a date its own way
# (TYER), and a genre that is a number reads back as the ID3v1 genre it names.
CHECKED = ("title", "artist", "album", "album_artist", "track", "disc", "composer", "lyrics", "advisory")


def write(mp3: Path, tags: Carried) -> None:
    """Give the MP3 its tag: every carried value that isn't empty, saved as ID3v2.3 without ID3v1."""
    from mutagen import id3

    t = id3.ID3()
    for key, frame in TEXT:
        value = getattr(tags, key)
        if value:
            t.add(getattr(id3, frame)(encoding=3, text=value))
    if tags.lyrics:
        t.add(id3.USLT(encoding=3, lang="eng", desc="", text=tags.lyrics))
    if tags.advisory:
        t.add(id3.TXXX(encoding=3, desc=ADVISORY, text=tags.advisory))
    if tags.cover is not None:
        t.add(id3.APIC(encoding=3, mime=tags.cover.mime, type=3, desc="", data=tags.cover.data))
    t.update_to_v23()
    t.save(str(mp3), v2_version=3, v1=0)


def read_back(mp3: Path) -> Carried:
    """The tags the MP3 carries now."""
    from mutagen.id3 import ID3

    return from_id3(ID3(str(mp3)))


def differences(want: Carried, got: Carried) -> list[str]:
    """What didn't read back as it was written: the checked tags by name, and the cover."""
    out = [k.replace("_", " ") for k in CHECKED if getattr(want, k) != getattr(got, k)]
    if want.cover is not None and (got.cover is None or got.cover.data != want.cover.data):
        out.append("cover")
    return out
