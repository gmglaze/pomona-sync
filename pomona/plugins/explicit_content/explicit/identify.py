"""S1 Identify: which song a track is, and which version of it.

The artist and title come from the tags (or, for an untagged file, from its "NN. Artist - Title" name). The title is
read as "Title (feat. X) (Name Remix|Flip|Edit|Bootleg|Mix|Rework|VIP) EXPLICIT|CLEAN": the EXPLICIT / CLEAN marker and
the version suffix come off, leaving the original song's title. A Radio Edit, an Extended or Original Mix and the like
are the original, not a remix.

The original is then looked up in Apple's catalogue (catalog.lookup_song: the lead artist and exactly this title,
never a karaoke, cover or tribute version), which gives Apple's own explicit flag. Nothing is looked up when the
Apple catalogue is switched off in Settings. When no song matches, the track goes on without Apple's flag (the
design's BB1, a language model for messy names, is not part of phase 1)."""

import re
from pathlib import Path
from typing import TypedDict

from ....core import catalog, mp3info, tagclean
from .record import Song

KINDS = ("remix", "flip", "edit", "bootleg", "mix", "rework", "vip")
REMIX_KINDS = {"remix", "flip", "bootleg", "rework", "vip"}
# "<these> Edit" or "<these> Mix" is the original song in another length, not someone's remix of it.
NOT_A_REMIX = {"", "radio", "extended", "original", "clean", "explicit", "dirty", "album", "single", "main", "club"}
NOT_A_REMIX |= {"short", "full", "official", "edit", "mix", "version"}
_GROUP = re.compile(r"\s*[\(\[]([^()\[\]]*)[\)\]]")
_KIND = re.compile(r"\b(" + "|".join(KINDS) + r")\b", re.I)
_LEADS = re.compile(r"\s*(?:,|;|&|\sx\s|\bfeat\.?\s|\bft\.?\s|\bfeaturing\s|\bwith\s)\s*", re.I)
_BARE = re.compile(r"\s+(EXPLICIT|CLEAN)\s*$")
_BRACKETED = re.compile(r"\s*[\(\[](explicit|clean)[\)\]]\s*$", re.I)


class Parsed(TypedDict):
    artist: str
    lead_artist: str
    title: str  # the original's title
    version: str | None
    is_remix: bool
    marker: str | None


def strip_marker(title: str) -> tuple[str, str | None]:
    """(the title without its EXPLICIT / CLEAN marker, the marker): bare in capitals, or bracketed in any case."""
    for rx in (_BARE, _BRACKETED):
        m = rx.search(title)
        if m:
            return title[: m.start()].rstrip(), m.group(1).upper()
    return title, None


def split_version(title: str) -> tuple[str, str | None, bool]:
    """(the title without its version suffix, the suffix, whether it is a remix). The last bracketed part naming a
    version kind is the suffix; a feat. credit stays in the title."""
    groups = [m for m in _GROUP.finditer(title) if _KIND.search(m.group(1))]
    if not groups:
        return title.strip(), None, False
    g = groups[-1]
    body = g.group(1).strip()
    kind = _KIND.search(body)
    who = body[: kind.start()].strip() if kind else body
    k = kind.group(1).lower() if kind else ""
    remix = k in REMIX_KINDS or (k in ("edit", "mix") and who.casefold() not in NOT_A_REMIX)
    rest = (title[: g.start()] + title[g.end() :]).strip()
    return re.sub(r"\s{2,}", " ", rest), body, remix


def lead_artist(artist: str) -> str:
    """The first artist named: "A, B & C", "A x B", "A feat. B" all give A."""
    parts = [p.strip() for p in _LEADS.split(artist or "") if p and p.strip()]
    return parts[0] if parts else (artist or "").strip()


def parse(artist: str, title: str, file_stem: str = "") -> Parsed:
    t, marker = strip_marker((title or "").strip())
    t, version, remix = split_version(t)
    if marker is None:
        m = re.search(r"\b(EXPLICIT|CLEAN)\b", file_stem)
        marker = m.group(1) if m else None
    return {
        "artist": (artist or "").strip(),
        "lead_artist": lead_artist(artist),
        "title": t,
        "version": version,
        "is_remix": remix,
        "marker": marker,
    }


def read(path: Path, data: bytes) -> tuple[Parsed, str, float]:
    """(the parsed name, where it came from, the length in seconds) of an MP3 and its bytes."""
    t = tagclean.read_tags(path, data)
    filled = getattr(t, "_pomona_filled", [])
    title = tagclean._txt(t, "TIT2") or ""
    artist = tagclean._txt(t, "TPE1") or ""
    source = "filename" if ("title" in filled or "artist" in filled) else "tags"
    try:
        seconds = mp3info.analyse(path, data)["total_time_ms"] / 1000
    except ValueError:  # no MPEG frames found: the length stays unknown
        seconds = 0.0
    return parse(artist, title, path.stem), source, round(seconds, 3)


def identify(path: Path, data: bytes, cache_dir: Path, catalog_on: bool, country: str = "us") -> Song:
    """S1 for one MP3 (its bytes in data)."""
    p, source, seconds = read(path, data)
    song: Song = {
        "artist": p["artist"],
        "lead_artist": p["lead_artist"],
        "title": p["title"],
        "version": p["version"],
        "is_remix": p["is_remix"],
        "marker": p["marker"],
        "source": "filename" if source == "filename" else "tags",
        "duration": seconds,
        "apple": None,
        "apple_note": None,
    }
    if not catalog_on:
        song["apple_note"] = "Apple's catalogue is switched off in Settings"
        return song
    if not p["lead_artist"] or not p["title"]:
        song["apple_note"] = "no artist or title to look up"
        return song
    titles = [p["title"]] if p["is_remix"] or not p["version"] else [f"{p['title']} ({p['version']})", p["title"]]
    for t in titles:
        r = catalog.lookup_song(p["lead_artist"], t, cache_dir, country, None if p["is_remix"] else seconds or None)
        if r["ok"] and "song" in r:
            song["apple"] = r["song"]
            song["apple_note"] = None
            return song
        song["apple_note"] = r["reason"]
    return song
