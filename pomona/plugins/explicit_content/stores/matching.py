"""What counts as a clean version, for every store (17 Dec 2026, owner: the check for clean editions for sale): one
set of rules here, so no store has its own.

A song is a clean version of the owner's explicit song when it has the same title (the EXPLICIT and CLEAN markers, the
"(feat. ...)" credit and edit labels such as "Clean", "Radio Edit" or "Single Version" left out), the same artist, a
length within TOLERANCE seconds, and the store says it is the clean edition. A remix, live, acoustic or instrumental
version, a karaoke or cover version, never is: its title or the edition it is sold on says so, and a title that
differs by a word is a different song. 6 seconds: an edit that mutes a word keeps the song's length to the second, a
radio edit of a longer song is a minute shorter, and the files' lengths differ by a few tenths between rips."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from ....core import catalog
from . import JSONObject, WantedSong

TOLERANCE = 6.0  # seconds a clean version's length may differ from the song's
# Words of a bracketed or dashed label that only says which cut it is: "(Clean)", "(Radio Edit)", "- Single Version"
LABEL_WORDS = frozenset(
    (
        "clean",
        "explicit",
        "radio",
        "edit",
        "edited",
        "version",
        "single",
        "album",
        "main",
        "censored",
        "cut",
        "mix",
        "original",
        "the",
    )
)
BRACKET = re.compile(r"\s*[\(\[]([^\)\]]*)[\)\]]")
DASH = re.compile(r"\s+-\s+([^-]*)$")
# A different version of the song, named in the edition it is sold on (the title's own words make a different title)
OTHER_EDITION = re.compile(r"\b(remix(es)?|live|acoustic|instrumental|karaoke|unplugged|demos?)\b", re.I)


def _only_label(text: str) -> bool:
    words = re.findall(r"[a-z]+", text.lower())
    return bool(words) and all(w in LABEL_WORDS for w in words)


def base_title(title: str | None) -> str:
    """A title as songs are compared: without edit labels, feat. credit and EXPLICIT / CLEAN marker, folded to plain
    lower-case words (catalog.title_key)."""
    t = catalog.straight(title)
    t = BRACKET.sub(lambda m: "" if _only_label(m.group(1)) else m.group(0), t)
    t = DASH.sub(lambda m: "" if _only_label(m.group(1)) else m.group(0), t)
    return catalog.title_key(t)


def same_length(wanted: float, apple_ms: object) -> bool:
    """Whether a length in milliseconds is within TOLERANCE seconds of the song's (a song with no length known is
    never taken for a match)."""
    if not wanted or not isinstance(apple_ms, (int, float)) or isinstance(apple_ms, bool):
        return False
    return abs(wanted - apple_ms / 1000) <= TOLERANCE


def other_edition(collection_name: object, album: str) -> bool:
    """Whether the album or single a song is sold on is a live, remix, acoustic or instrumental one the owner's album
    isn't."""
    got = {m.group(0).lower() for m in OTHER_EDITION.finditer(str(collection_name or ""))}
    mine = {m.group(0).lower() for m in OTHER_EDITION.finditer(album)}
    return bool(got - mine)


def is_clean_version(song: WantedSong, album: str, artists: Sequence[str], item: JSONObject) -> bool:
    """Whether an Apple-style song item (trackName, artistName, collectionName, trackTimeMillis) is a clean version of
    this song: same title, an artist of the album, the length, and not another cut of it."""
    name = str(item.get("trackName") or "")
    if base_title(name) != base_title(song.title) or not same_length(song.seconds, item.get("trackTimeMillis")):
        return False
    if not any(catalog.artist_ok(a, str(item.get("artistName") or "")) for a in artists if a):
        return False
    if other_edition(item.get("collectionName"), album) or (
        OTHER_EDITION.search(name) and not OTHER_EDITION.search(song.title)
    ):
        return False
    return not catalog.COVER_VERSION.search(f"{name} {item.get('collectionName') or ''}")


def price_of(v: object) -> float | None:
    """A price as a number, None for none or for Apple's "not for sale" (a negative one)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        return None
    return float(v)


def best_first(offers: Iterable[JSONObject]) -> list[JSONObject]:
    """Offers best price first: prices in one currency are compared directly, a currency after the first one seen is
    listed after it, and an offer with no price comes last."""
    items = list(offers)
    order: dict[str, int] = {}
    for o in items:
        order.setdefault(str(o.get("currency") or ""), len(order))

    def key(o: JSONObject) -> tuple[int, int, float]:
        p = o.get("price")
        return (p is None, order[str(o.get("currency") or "")], float(p) if isinstance(p, (int, float)) else 0.0)

    return sorted(items, key=key)
