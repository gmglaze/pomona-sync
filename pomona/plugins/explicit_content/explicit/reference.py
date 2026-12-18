"""S2 Reference check: what the original is expected to hold, before any audio is heard.

Apple's flag for the original comes from S1. The lyric map comes from the published lyrics (core/lyricscheck.lines,
lrclib.net, used only while the lyrics screen is switched on in Settings). For a remix the original's lyrics are
looked up (by its title and lead artist, any length). The lines are turned at once into:

  - the masked lyric map kept in the record: for each line with a listed word, its label, class, masked form, count,
    stanza and line number, and the totals per class;
  - the lyric tokens S4 aligns with the transcript: one key per word (policy.token_key, salted for this scan), with
    the label, class, mask, stanza and line of a listed word. They are held in memory for the one scan only.

A listed word that is also a common name (Dick, Cock) written as a name (lyricscheck.is_name: capitalised, not the
first word of its line, not after a sentence end) is not an entry, not in the totals and not an expected word: its
token has no label or class, keeps the labelled key so a transcript word heard there still aligns with it, and
carries `name: <label>`. The record counts them as "names" (18 Dec 2026: a spoken list of names ended a Christmas
song and the song was listed for listening).

The text itself is never stored, logged or shown. Stanzas are the blocks between blank lines; a line that is only a
bracketed heading ("[Chorus]") is not a lyric line."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NotRequired, TypedDict

from ....core.models import LyricLines
from .. import lyricscheck
from .policy import Cls, Policy, mask, norm, token_key
from .record import LyricEntry, Lyrics, Song

_SPLIT = re.compile("[\\s/" + chr(0x2013) + chr(0x2014) + "-]+")  # spaces, slashes, hyphens and dashes
_HEADING = re.compile(r"^\s*[\[(][^\])]*[\])]\s*$")

Fetch = Callable[[str, str, str | None, float | None], LyricLines]


class LyricToken(TypedDict):
    k: str
    label: str | None
    cls: Cls | None
    m: str | None
    stanza: int
    line: int
    name: NotRequired[str]  # the label of a listed word the lyrics write as a name here


@dataclass
class Reference:
    lyrics: Lyrics  # for the record: masked
    tokens: list[LyricToken] = field(default_factory=list)  # for S4 only, in memory

    @property
    def usable(self) -> bool:
        return self.lyrics["found"] and not self.lyrics["instrumental"] and bool(self.tokens)


def _empty(note: str | None, found: bool = False, instrumental: bool = False) -> Lyrics:
    return {
        "found": found,
        "instrumental": instrumental,
        "note": note,
        "totals": {"strong": 0, "mild_clean": 0, "mild_keep": 0},
        "entries": [],
        "stanzas": 0,
    }


def from_lines(lines: list[str], pol: Policy, salt: str) -> Reference:
    """The masked lyric map and the alignment tokens of the lyrics' lines (pure: the lines are not kept)."""
    lyr = _empty(None, found=True)
    tokens: list[LyricToken] = []
    entries: dict[tuple[str, int, int], LyricEntry] = {}
    stanza, line, in_stanza, names = 0, 0, False, 0
    for raw in lines:
        if not raw.strip():
            in_stanza = False
            continue
        if _HEADING.match(raw):
            continue
        if not in_stanza:
            stanza, in_stanza = stanza + 1, True
        line += 1
        before: list[str] = []  # the line's pieces so far, as written (the case is needed to tell a name)
        for piece in _SPLIT.split(raw):
            w = norm(piece)
            if not w or not any(c.isalnum() or c == "*" for c in w):
                continue
            hit = pol.classify(w)
            label, cls = hit if hit else (None, None)
            name = bool(label) and lyricscheck.is_name(piece, " ".join(before))
            before.append(piece)
            tok: LyricToken = {
                "k": token_key(w, label, salt),
                "label": None if name else label,
                "cls": None if name else cls,
                "m": mask(w) if label and not name else None,
                "stanza": stanza,
                "line": line,
            }
            if name and label:
                tok["name"] = label
                names += 1
            tokens.append(tok)
            if label and cls and not name:
                e = entries.setdefault(
                    (label, stanza, line),
                    {"label": label, "cls": cls, "masked": mask(w), "count": 0, "stanza": stanza, "line": line},
                )
                e["count"] += 1
                lyr["totals"][cls] += 1
    lyr["entries"] = list(entries.values())
    lyr["stanzas"] = stanza
    lyr["names"] = names
    return Reference(lyr, tokens)


def check(song: Song, pol: Policy, lyrics_on: bool, salt: str, fetch: Fetch = lyricscheck.lines) -> Reference:
    """S2 for one track: the lyrics of its original, as the masked map and the alignment tokens."""
    if not lyrics_on:
        return Reference(_empty("the lyrics screen is switched off in Settings"))
    if not song["lead_artist"] or not song["title"]:
        return Reference(_empty("no artist or title to look the lyrics up by"))
    remix = song["is_remix"]
    got = fetch(song["lead_artist"], song["title"], None, None if remix else song["duration"] or None)
    if got.get("error"):
        return Reference(_empty("the lyrics could not be looked up"))
    if not got["found"]:
        return Reference(_empty("no published lyrics found"))
    if got["instrumental"]:
        return Reference(_empty("an instrumental", found=True, instrumental=True))
    ref = from_lines(got["lines"], pol, salt)
    if not ref.tokens:
        ref.lyrics["note"] = "the published lyrics have no words"
    return ref
