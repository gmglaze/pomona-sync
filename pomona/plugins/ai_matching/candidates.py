"""The albums Apple's catalogue offers the judge to choose from: up to four, with their songs (14 Dec 2026, as the
test collected them).

They are the rules' own candidates (catalog._find_album: the album search with the artist's album lists, and the
later routes when that finds nothing close), and when the rules matched nothing, also a search by the folder's cleaned
name and a song search with the first song and the artist. All are ranked by how alike the name is, whether the artist
fits and how near the song count is. When the rules matched nothing, the album list of the top candidate's artist is
added too: for an untagged album Apple's search returned only the clean editions, and the artist's list carries
both. Two candidates that are the same album as an explicit and a clean edition stay together in the four. The
songs of each come from lookup by album id, with the limit 200 the catalogue uses (Apple gives 50 without one)."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from difflib import SequenceMatcher
from typing import Any

from ...core import catalog
from ...core.albummatch import MatchAsk

TOP = 4  # candidates shown to the judge

# what a download's folder name carries besides the album: tags in brackets, years, bit rates, release notes
JUNK = re.compile(
    r"\[[^\]]*\]|\{[^}]*\}|\((?:19|20)\d\d\)|\b(?:19|20)\d\d\b|\bmp3\b|\b\d{3}\s*_?kbps\b|\b320k?\b|\bkbps\b|\bweb\b|"
    r"beats|pmedia|[⭐️]|\bflac\b|\b\d+cd\b",
    re.I,
)


def clean_name(name: str) -> str:
    """A folder's name without its download notes: "Artist - Album (2024) Mp3 320kbps [x]" -> "Artist - Album"."""
    s = JUNK.sub(" ", name).replace("_", " ")
    return re.sub(r"\s+", " ", s).strip(" -\N{EN DASH}.")


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, catalog.match_key(a), catalog.match_key(b)).ratio() if a and b else 0.0


def _search(term: str, entity: str, ask: MatchAsk) -> list[Any]:
    q = urllib.parse.urlencode({"term": term, "entity": entity, "country": ask.country, "limit": 25})
    return list(catalog.get_json(f"{catalog.API}/search?{q}", ask.cache_dir).get("results", []))


def _add_searched(cands: dict[int, Any], ask: MatchAsk, term: str, who: str) -> None:
    """The albums a search by the folder's name finds, and the albums of the songs a search by the first song finds."""
    for c in _search(term, "album", ask):
        if c.get("wrapperType") == "collection" and c.get("collectionId"):
            cands.setdefault(c["collectionId"], c)
    first = str(ask.tracks[0].get("title") or "") if ask.tracks else ""
    if first:
        for s in _search(f"{who} {first}", "song", ask):
            if s.get("wrapperType") == "track" and s.get("collectionId"):
                cands.setdefault(s["collectionId"], catalog._collection_of(s))


def _ranker(ask: MatchAsk, term: str, who: str) -> Any:
    want = ask.album or term

    def rank(c: Mapping[str, Any]) -> float:
        name = str(c.get("collectionName") or "")
        s = max(_sim(want, name), _sim(term, f"{c.get('artistName', '')} {name}"))
        if who and catalog.artist_ok(who, str(c.get("artistName") or "")):
            s += 0.25
        return float(s - 0.004 * abs((c.get("trackCount") or 0) - len(ask.tracks)))

    return rank


def _twin(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Whether two albums are one album as an explicit and a clean edition."""
    return (
        a.get("collectionId") != b.get("collectionId")
        and catalog.match_key(str(a.get("collectionName") or ""))
        == catalog.match_key(str(b.get("collectionName") or ""))
        and a.get("artistName") == b.get("artistName")
        and {a.get("collectionExplicitness"), b.get("collectionExplicitness")} == {"explicit", "cleaned"}
    )


def pick(ranked: list[Any], top: int = TOP) -> list[Any]:
    """The first `top` of the ranked albums, with the twin (the other edition) of any of them brought in when it ranked
    lower: it takes the place of the lowest-ranked album that is nobody's twin."""
    chosen = ranked[:top]
    for c in list(chosen):
        for t in ranked[top:]:
            if _twin(c, t) and t not in chosen:
                spare = [x for x in reversed(chosen) if not any(_twin(x, y) for y in chosen if y is not x)]
                if spare:
                    chosen[chosen.index(spare[0])] = t
    return chosen


def tracklist(album_id: int, ask: MatchAsk) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(the album's own record, its songs as the prompt lists them) from Apple's lookup by album id."""
    q = urllib.parse.urlencode({"id": album_id, "entity": "song", "country": ask.country, "limit": catalog.SONG_LIMIT})
    res = catalog.get_json(f"{catalog.API}/lookup?{q}", ask.cache_dir).get("results", [])
    own: dict[str, Any] = next((x for x in res if x.get("wrapperType") == "collection"), {})
    songs = [
        {
            "n": x.get("trackNumber"),
            "disc": x.get("discNumber"),
            "title": x.get("trackName"),
            "artist": x.get("artistName"),
            "duration": round((x.get("trackTimeMillis") or 0) / 1000),
            "explicit": x.get("trackExplicitness"),
        }
        for x in res
        if x.get("wrapperType") == "track" and x.get("kind") == "song"
    ]
    return own, songs


def view(c: Mapping[str, Any], own: Mapping[str, Any], songs: list[dict[str, Any]]) -> dict[str, Any]:
    c = {**c, **own}
    return {
        "id": c.get("collectionId"),
        "name": c.get("collectionName"),
        "artist": c.get("artistName"),
        "year": (c.get("releaseDate") or "")[:4],
        "track_count": c.get("trackCount"),
        "explicitness": c.get("collectionExplicitness"),
        "songs": songs,
    }


def gather(ask: MatchAsk) -> list[dict[str, Any]]:
    """The candidates for one album folder, best first, each with its songs (see the module's docstring). The
    catalogue's own errors (catalog.FETCH_ERRORS) are for the caller: Apple couldn't be asked."""
    cands: dict[int, Any] = {}
    if ask.album and ask.artist and ask.tracks:
        found, _scored, _how = catalog._find_album(ask.artist, ask.album, len(ask.tracks), ask.cache_dir, ask.country)
        cands.update(found)
    term = clean_name(ask.folder.name)
    who = ask.artist or (str(ask.tracks[0].get("artist") or "") if ask.tracks else "")
    wide = ask.rules_id is None
    if wide:
        _add_searched(cands, ask, term, who)
    rank = _ranker(ask, term, who)
    ranked = sorted(cands.values(), key=rank, reverse=True)
    if wide and ranked:  # the top candidate's artist's whole album list: both editions of an album are in it
        top = ranked[0]
        more: dict[int, Any] = {}
        ids = [top["artistId"]] if top.get("artistId") else []
        catalog._add_artist_albums(more, str(top.get("artistName") or ""), ask.cache_dir, ask.country, ids=ids)
        for cid, c in more.items():
            cands.setdefault(cid, c)
        ranked = sorted(cands.values(), key=rank, reverse=True)
    top4 = pick(ranked)
    if ask.rules_id is not None and ask.rules_id not in {c.get("collectionId") for c in top4}:
        # the album the rules matched is always among them, also when a later route of the rules found it (the name
        # search, for compilations and classical) and the album search here didn't: its own record comes with its
        # songs (14 Dec 2026, the live test: a compilation the rules matched was judged against no albums at all)
        top4 = [cands.get(ask.rules_id) or {"collectionId": ask.rules_id}, *top4[: TOP - 1]]
    out = []
    for c in top4:
        own, songs = tracklist(c["collectionId"], ask)
        out.append(view(c, own, songs))
    return out
