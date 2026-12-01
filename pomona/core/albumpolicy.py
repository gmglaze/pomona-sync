"""Album policies: how the checks and the tag cleaner treat an album that something other than Pomona's general rules
owns (a plugin's albums, pomona/plugins). Every other album gets GENERAL, which changes nothing.

A policy is plain data, decided once per album before any check runs (jobs/album.py asks pomona.plugins for it, by
the album's folder and album artist) and passed down: albumcheck.decide skips what the policy says to skip, and its
cleaner options carry the rest to tagclean.clean_album. The engine itself never asks which plugin owns an album.

  catalog             look the album up in Apple's catalogue (titles, explicit flags, a missing cover)
  lyrics              the lyrics-first explicit screen
  keep_titles         titles as the files have them: no official title from Apple, no underscore made an
                      apostrophe, no featured-artist credit moved into the title (the explicit marker still applies)
  keep_track_numbers  the track number frame as the file has it (it must still start with a number)
  keep_frames         frames kept beyond the allowlist: a frame id ("TIT3"), or a frame id and description for a
                      comment or a user text frame ("COMM:iTunNORM", "TXXX:Example"), the description in any case
  marker              how EXPLICIT / CLEAN shows at the end of a title: "word" (" EXPLICIT", Pomona's general rule)
                      or "bracket" (" (Explicit)", " (Clean)")
  rename_marked       the marker goes into the file name too (Pomona's general rule); False leaves names alone"""

from dataclasses import dataclass
from typing import Literal

Marker = Literal["word", "bracket"]
MARKERS: tuple[Marker, ...] = ("word", "bracket")


@dataclass(frozen=True)
class AlbumPolicy:
    owner: str = ""  # who set it: a plugin's id; "" for Pomona's general rules
    catalog: bool = True
    lyrics: bool = True
    keep_titles: bool = False
    keep_track_numbers: bool = False
    keep_frames: tuple[str, ...] = ()
    marker: Marker = "word"
    rename_marked: bool = True

    def __post_init__(self) -> None:
        if self.marker not in MARKERS:
            raise ValueError(f"an album policy's marker must be one of {', '.join(MARKERS)}, not {self.marker!r}")
        if not all(isinstance(k, str) and k and len(k) <= 64 for k in self.keep_frames):
            raise ValueError("an album policy's keep_frames must be frame names")

    @property
    def general(self) -> bool:
        return self == GENERAL

    def describe(self) -> str:
        """The policy in one line for a job's log ("" for the general rules)."""
        if self.general:
            return ""
        parts = []
        skipped = [n for n, on in (("Apple's catalogue", self.catalog), ("the lyrics screen", self.lyrics)) if not on]
        if skipped:
            parts.append(f"{' and '.join(skipped)} skipped")
        kept = [n for n, on in (("titles", self.keep_titles), ("track numbers", self.keep_track_numbers)) if on]
        kept += list(self.keep_frames)
        if kept:
            parts.append(f"kept as they are: {', '.join(kept)}")
        if self.marker == "bracket":
            parts.append('explicit songs marked "(Explicit)" in the title')
        if not self.rename_marked:
            parts.append("file names left alone")
        return f"{self.owner or 'its own'} album policy: " + ("; ".join(parts) or "as the general rules")


GENERAL = AlbumPolicy()

MARKER_TEXT: dict[Marker, dict[str, str]] = {
    "word": {"EXPLICIT": "EXPLICIT", "CLEAN": "CLEAN"},
    "bracket": {"EXPLICIT": "(Explicit)", "CLEAN": "(Clean)"},
}


def marker_text(marker: str, style: str = "word") -> str:
    """What ends a title marked EXPLICIT or CLEAN in this style: "EXPLICIT", or "(Explicit)"."""
    return MARKER_TEXT["bracket" if style == "bracket" else "word"][marker]


def frame_kept(key: str, keep: tuple[str, ...] | list[str]) -> bool:
    """Whether a frame (mutagen's key: "TIT3", "COMM:iTunNORM:eng", "TXXX:Example") is one keep_frames names."""
    fid, _, rest = key.partition(":")
    desc = rest.split(":", 1)[0] if fid == "COMM" else rest
    for k in keep:
        kid, sep, kdesc = k.partition(":")
        if kid != fid:
            continue
        if not sep or kdesc.casefold() == desc.casefold():
            return True
    return False
