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
  rename_marked       the marker goes into the file name too (Pomona's general rule); False leaves names alone
  bpm_range           (lo, hi): a song without a BPM gets one detected in this tempo range (core/tempo.py), shown
                      in the review with the other tag changes; a BPM already set is never changed. None: the
                      general rules (tag_policy.bpm_detect in the rules file) decide
  bpm_hint            the tempo the plugin expects, which settles a half / double question (85 or 170)
  bpm_hints           track number -> the tempo expected for that track, for an album whose tracks differ (a slow
                      last track, a fast third): a track's own hint wins over bpm_hint, which the other tracks get
                      (hint_for). Read-only once made: track numbers from 1, tempos 10 to 1000 BPM, kept as floats
  former_names        names this album may have on an iPod from before its owner's naming changed (a symbol since
                      dropped, a prefix, a program's old name): an iPod album under one of them, while none has the
                      album's own name, is this album, so a send updates it in place (dates added and plays kept)
                      even when its titles changed too. Exact names, compared without case and with runs of spaces
                      as one; at most MAX_FORMER of them"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

Marker = Literal["word", "bracket"]
MARKERS: tuple[Marker, ...] = ("word", "bracket")
MAX_FORMER = 64  # former names a policy may give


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
    bpm_range: tuple[float, float] | None = None
    bpm_hint: float | None = None
    # read-only (a mapping proxy), so left out of the hash; == still compares it
    bpm_hints: Mapping[int, float] = field(default_factory=lambda: MappingProxyType({}), hash=False)
    former_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.marker not in MARKERS:
            raise ValueError(f"an album policy's marker must be one of {', '.join(MARKERS)}, not {self.marker!r}")
        if not all(isinstance(k, str) and k and len(k) <= 64 for k in self.keep_frames):
            raise ValueError("an album policy's keep_frames must be frame names")
        r = self.bpm_range
        if r is not None and not (
            isinstance(r, tuple)
            and len(r) == 2
            and all(isinstance(x, (int, float)) for x in r)
            and 20 <= r[0] < r[1] <= 400
        ):
            raise ValueError("an album policy's bpm_range must be (lo, hi) in BPM, 20 to 400, lo below hi")
        if self.bpm_hint is not None and not (isinstance(self.bpm_hint, (int, float)) and 10 <= self.bpm_hint <= 1000):
            raise ValueError("an album policy's bpm_hint must be a tempo in BPM")
        object.__setattr__(self, "bpm_hints", _hints(self.bpm_hints))  # frozen: set once, here
        f = self.former_names
        if not (
            isinstance(f, tuple)
            and len(f) <= MAX_FORMER
            and all(isinstance(n, str) and n.strip() and len(n) <= 200 for n in f)
        ):
            raise ValueError(f"an album policy's former_names must be up to {MAX_FORMER} album names")

    @property
    def general(self) -> bool:
        return self == GENERAL

    def hint_for(self, track: int | None) -> float | None:
        """The tempo hint for a song with this track number: its own (bpm_hints), else bpm_hint, else None."""
        return track_hint(self.bpm_hints, self.bpm_hint, track)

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
        if self.bpm_range:
            parts.append(f"a missing BPM detected between {self.bpm_range[0]:g} and {self.bpm_range[1]:g}")
        if self.bpm_hints:
            n = len(self.bpm_hints)
            parts.append(f"a tempo hint of its own for {n} track number{'s' if n != 1 else ''}")
        if self.former_names:
            n = len(self.former_names)
            parts.append(f"found on an iPod under {n} older name{'s' if n != 1 else ''} too")
        return f"{self.owner or 'its own'} album policy: " + ("; ".join(parts) or "as the general rules")


def _is_tempo(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and 10 <= x <= 1000


def _hints(h: object) -> Mapping[int, float]:
    """bpm_hints checked and made read-only: track number (an int from 1) -> tempo (10 to 1000 BPM, so never NaN or
    infinite), the tempos as floats, in track order."""
    if not isinstance(h, Mapping) or not all(
        isinstance(k, int) and not isinstance(k, bool) and k >= 1 and _is_tempo(v) for k, v in h.items()
    ):
        raise ValueError("an album policy's bpm_hints must map track numbers (1 up) to tempos in BPM (10 to 1000)")
    return MappingProxyType({int(k): float(v) for k, v in sorted(h.items())})


def name_key(album: str | None) -> str:
    """An album name as former_names are compared: without case, runs of spaces as one, no spaces at the ends."""
    return " ".join((album or "").split()).casefold()


def track_hint(hints: Mapping[int, float], hint: float | None, track: int | None) -> float | None:
    """The tempo hint for a track: its own in hints, else hint (None: no hint, so the detector's own preference)."""
    own = hints.get(track) if track is not None else None
    return own if own is not None else hint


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
