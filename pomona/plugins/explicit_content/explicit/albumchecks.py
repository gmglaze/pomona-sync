"""Explicit content's album check contributor (core/models.AlbumContributor): what a send, a preview and a replace learn
about an album's explicit songs before any tag is written, besides the EXPLICIT the base app adds for an album Apple
sells only as explicit.

- Apple's original is explicit and Apple also sells a clean edition, the folder is a download batch, or the album's
  tracks were matched one by one -> flagged for the explicit detector, not tagged
- published lyrics carry strong words that Apple doesn't flag -> flagged for the explicit detector (the lyrics screen,
  when the rules' lyrics_check is on and the album's policy allows it); a copy marked CLEAN gets a note instead
A title or filename already carrying EXPLICIT or CLEAN is never flagged for Apple's flag.

The lyrics counts per track are kept in the report (extra "lyrics"). No lyric text is ever stored, logged or shown.

The songs nothing could check are kept too (extra "unchecked", unchecked.py; 26 Dec 2026). A song is checked when
Apple's match covers it, its lyrics were found (or it is instrumental) in a language Pomona has words for, it is
marked EXPLICIT or CLEAN, its album policy switches the lyrics check off, or a scan found an explicit word in it and
it is settled. A scan that heard nothing doesn't count, in any language: it misses words, French ones in about 1 song
of 3 (the test of 26 Dec 2026). A lookup that failed (no network) counts as not checked. Not a flag or a concern: the
import goes through."""

import re
from pathlib import Path
from typing import cast

from ....core.albumcheck import first_artist, matched_album, nn
from ....core.models import AlbumData, AlbumFindings, LocalTrack, LyricsResult
from .. import languages, lyricscheck, unchecked


def check(album: AlbumData) -> AlbumFindings:
    """The flags, notes and lyrics counts of one album (core/albumcheck.decide calls it after the catalogue)."""
    out: AlbumFindings = {"flags": [], "notes": []}
    _apple_flags(album, out)
    lr = album["rules"].get("lyrics_check", {})
    if lr.get("enabled", True) and album["policy"].lyrics:
        out["extra"] = {"lyrics": _lyrics_screen(album, out)}
    if album["policy"].lyrics:  # an album whose lyrics check is off is never listed
        out.setdefault("extra", {})["unchecked"] = _unchecked(album, out)
    return out


def _unchecked(album: AlbumData, out: AlbumFindings) -> list[dict[str, object]]:
    """[{"n", "title", "file"}] of the songs nothing could check, said in the log and in a note when there are any."""
    cat = album["catalog"]
    covered = cat["tracks"] if cat and cat["ok"] else {}
    lyrics = out.get("extra", {}).get("lyrics")
    found = lyrics if isinstance(lyrics, dict) else {}
    songs: list[dict[str, object]] = []
    for t in album["tracks"]:
        said_by = found.get(t["n"]) or {}
        unknown = lyricscheck.unknown_words(cast("LyricsResult", said_by))
        if (t["n"] is not None and t["n"] in covered) or (said_by.get("found") and not unknown):
            continue
        if unchecked.marked(t) or unchecked.settled(album["folder"] / t["file"]):
            continue
        song: dict[str, object] = {"n": t["n"], "title": t["title"], "file": Path(t["file"]).name}
        if unknown:
            song["language"] = languages.name_of(str(said_by["lang"]))
        songs.append(song)
    if songs:
        total = len(album["tracks"])
        said = (
            f"explicit: {len(songs)} of {total} song{'s' if total != 1 else ''} not checked "
            f"(not at Apple, no published lyrics{' Pomona can check' if any('language' in x for x in songs) else ''})"
        )
        album["log"](said)
        out["notes"].append(said)
    return songs


def _apple_flags(album: AlbumData, out: AlbumFindings) -> None:
    """A track explicit in Apple's original that the base app didn't mark (Apple also sells it clean, a download
    batch, or matched track by track) and that carries no EXPLICIT or CLEAN: a flag for the explicit detector."""
    cat, per_track = album["catalog"], album["per_track"]
    if not (cat and cat["ok"]):
        return
    by_n = {t["n"]: t for t in album["tracks"]}
    editions = None if per_track else cat.get("editions")
    both = bool(editions and editions["explicit"] and editions["clean"])
    for n, t in sorted(cat["tracks"].items()):
        if (
            n in album["explicit"]
            or not t.get("explicit_original")
            or re.search(r"\b(EXPLICIT|CLEAN)\b", by_n[n]["title"] + " " + by_n[n]["file"])
        ):
            continue
        why = (
            "Apple also sells a clean version"
            if (both or t.get("both_editions"))
            else ("download batch" if per_track else "matched track by track")
        )
        out["flags"].append(
            f"{nn(n)} {t['title']}: explicit in Apple's original; {why}, "
            "so run the explicit detector to tell which this copy is"
        )


def _lyrics_screen(album: AlbumData, out: AlbumFindings) -> dict[int | None, dict[str, object]]:
    """Look up each track's published lyrics (counts of strong and mild words only) and flag strong ones Apple
    doesn't mark explicit. Returns the counts per track number."""
    local, per_track, log = album["tracks"], album["per_track"], album["log"]
    cat = album["catalog"]
    album_for_lyrics = (c["name"] or "") if not per_track and (c := matched_album(cat)) else ""
    counts: dict[int | None, dict[str, object]] = {}
    found = strong_tracks = 0
    for t in local:
        title = album["titles"].get(t["n"], t["title"]) if t["n"] is not None else t["title"]
        artist = first_artist(t["artist"]) if per_track else (album["album_artist"] or first_artist(t["artist"]))
        r = lyricscheck.check(artist, title, album_for_lyrics, t["duration"], album["cache_dir"])
        counts[t["n"]] = {k: r.get(k) for k in ("found", "instrumental", "strong", "mild", "labels", "error")}
        if r.get("lang") not in (None, languages.BASE):
            counts[t["n"]]["lang"] = r["lang"]
        found += bool(r.get("found"))
        strong_tracks += bool(r.get("strong"))
        if r.get("strong"):
            _strong_lyrics(album, t, title, r, out)
    errs = sum(1 for x in counts.values() if x.get("error"))
    log(
        "lyrics screen unavailable (no connection to lrclib.net); carrying on"
        if errs == len(local)
        else f"lyrics: found for {found} of {len(local)} tracks; strong words in {strong_tracks}"
        + (f"; {errs} lookup(s) failed" if errs else "")
    )
    return counts


def _strong_lyrics(album: AlbumData, t: LocalTrack, title: str, r: LyricsResult, out: AlbumFindings) -> None:
    """A track whose published lyrics have strong words: a note if this copy is marked CLEAN, else a flag for the
    explicit detector unless it is EXPLICIT already (marked, or added from the catalogue) or flagged already."""
    if re.search(r"\bCLEAN\s*$", t["title"]):
        out["notes"].append(
            f"{nn(t['n'])} {title}: published lyrics have strong words; this copy is marked CLEAN, so not flagged"
        )
    flags = [*album["flags"], *out["flags"]]
    if (
        t["n"] not in album["explicit"]
        and not re.search(r"\b(EXPLICIT|CLEAN)\s*$", t["title"])
        and not any(x.startswith(f"{nn(t['n'])} ") for x in flags)
    ):
        out["flags"].append(
            f"{nn(t['n'])} {title}: published lyrics have {r['strong']} strong word(s) "
            f"({', '.join(x for x in r['labels'])}) "
            "but Apple doesn't flag it; run the explicit detector"
        )
