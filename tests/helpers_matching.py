"""A fake Apple for the matching tests: catalog.get_json answered from tests/fixtures/matching/apple.json (a slice of
Apple's catalogue recorded on 14 Dec 2026), and the recorded cases (cases.json) as the tracks a lookup is asked about.
The network is never used.

How it answers (the fixtures' own note says how they were recorded):
- a search recorded with the same parameters returns what was recorded (apple.json "requests", then "searches");
- any other search returns the recorded albums (entity=album) or songs (entity=song) whose name and artist hold every
  word of the term (case and accents aside; a word may be the start of one of the name's words), best first;
- lookup?id=<album>&entity=song returns that album and its songs, lookup?id=<artist>&entity=album the recorded albums
  of that artist.
Every distinct URL asked counts as one request (the real get_json keeps what it was told on disk, so asking the same
URL again is free): FakeApple.urls says which, in order."""

import json
import re
import unicodedata
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent / "fixtures" / "matching"


def load_cases() -> list[dict[str, Any]]:
    return json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"]


def fold(s: object) -> list[str]:
    """Words of plain lower-case letters and digits."""
    text = unicodedata.normalize("NFKD", str(s or "")).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.findall(r"[a-z0-9]+", text)


class FakeApple:
    """catalog.get_json, from the recorded catalogue. Call it as get_json(url, cache_dir, max_age_days, timeout)."""

    def __init__(self) -> None:
        raw = json.loads((HERE / "apple.json").read_text(encoding="utf-8"))
        self.raw = raw
        self.collections: dict[int, dict[str, Any]] = {int(k): v for k, v in raw["collections"].items()}
        self.tracks: dict[int, dict[str, Any]] = {int(k): v for k, v in raw["tracks"].items()}
        self.songs: dict[int, list[int]] = {int(k): v for k, v in raw["songs"].items()}
        self.artists: dict[int, dict[str, Any]] = {}
        for r in raw["requests"].values():
            for x in r["results"]:
                if x.get("wrapperType") == "artist":
                    self.artists[int(x["artistId"])] = x
        self.urls: list[str] = []
        self.fresh_urls: list[str] = []  # asked with the cache switched off (max_age_days 0)

    # ---- the counted requests ------------------------------------------------------------------------------------
    @property
    def count(self) -> int:
        return len(self.urls)

    def reset(self) -> None:
        self.urls.clear()
        self.fresh_urls.clear()

    # ---- get_json -------------------------------------------------------------------------------------------------
    def __call__(self, url: str, cache_dir: object = None, max_age_days: float = 30, timeout: float = 12) -> dict:
        if max_age_days == 0:
            self.fresh_urls.append(url)
            self.urls.append(url)
        elif url not in self.urls:
            self.urls.append(url)
        parts = urllib.parse.urlsplit(url)
        path = parts.path.rsplit("/", 1)[-1]
        query = parts.query
        recorded = self.raw["requests"].get(query)
        if recorded is not None and recorded["path"] == path:
            return {"resultCount": len(recorded["results"]), "results": self._expand(recorded["results"])}
        params = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        results = self._lookup(params) if path == "lookup" else self._search(params)
        return {"resultCount": len(results), "results": results}

    def _expand(self, refs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for x in refs:
            if "collection" in x:
                out.append(dict(self.collections[int(x["collection"])]))
            elif "track" in x:
                out.append(dict(self.tracks[int(x["track"])]))
            else:
                out.append(dict(x))
        return out

    def _lookup(self, p: Mapping[str, str]) -> list[dict[str, Any]]:
        ident = int(p["id"])
        if p.get("entity") == "song" and ident in self.collections:
            # Apple answers 50 songs unless the request says a limit (up to 200), with or without the parameter
            songs = [dict(self.tracks[t]) for t in self.songs.get(ident, [])][: int(p.get("limit", 50))]
            return [dict(self.collections[ident]), *songs]
        if p.get("entity") == "album":
            head = [dict(self.artists[ident])] if ident in self.artists else []
            return head + [dict(c) for c in self.collections.values() if c.get("artistId") == ident]
        return [dict(self.collections[ident])] if ident in self.collections else []

    def _search(self, p: Mapping[str, str]) -> list[dict[str, Any]]:
        term, entity = p.get("term", ""), p.get("entity", "album")
        limit = int(p.get("limit", 50))
        for s in self.raw["searches"]:
            if s["params"]["term"] == term and s["params"]["entity"] == entity and int(s["params"]["limit"]) == limit:
                pool = self.collections if entity == "album" else self.tracks
                return [dict(pool[int(i)]) for i in s["ids"]]
        words = fold(term)
        if not words:
            return []
        if entity == "musicArtist":
            return [dict(a) for a in self.artists.values() if self._holds(words, fold(a["artistName"]))][:limit]
        if entity == "album":
            rows = [(c["collectionName"], c["artistName"], c) for c in self.collections.values()]
        else:
            rows = [(t["trackName"], t["artistName"], t) for t in self.tracks.values() if t.get("kind") == "song"]
        hits = [(name, row) for name, artist, row in rows if self._holds(words, fold(f"{name} {artist}"))]
        hits.sort(key=lambda h: self._rank(words, str(h[0])))
        return [dict(row) for _name, row in hits[:limit]]

    @staticmethod
    def _holds(words: Sequence[str], text: Sequence[str]) -> bool:
        """Whether every word of the term is a word of the text, or the start of one."""
        return all(any(t.startswith(w) for t in text) for w in words)

    @staticmethod
    def _rank(words: Sequence[str], name: str) -> tuple[int, int, int]:
        got = fold(name)
        return (got != list(words), -sum(w in got for w in words), len(got))


# ---- the cases as the tracks a lookup is asked about -----------------------------------------------------------------
def number(text: object) -> int | None:
    m = re.match(r"\d+", str(text or ""))
    return int(m.group()) if m else None


def case_tracks(case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The case's songs as albumcheck.local_tracks reads them (no files: the cases keep the tags and the seconds)."""
    from pomona.core import tagclean

    out: list[dict[str, Any]] = []
    for s in case["songs"]:
        named = tagclean.from_filename(Path(s["file"]).stem)  # what read_tags fills in for a song with no tag
        out.append(
            {
                "file": s["file"],
                "disc": 0,
                "tag_disc": number(s["disc"]) or 0,
                "n": number(s["track"]) or named.get("track"),
                "title": s["title"] or named.get("title") or "",
                "artist": s["artist"] or named.get("artist") or "",
                "album_artist": s["album_artist"],
                "composer": s["composer"],
                "conductor": s.get("conductor", ""),
                "duration": s["seconds"],
                "has_cover": False,
            }
        )
    return out


def ask_for(case: Mapping[str, Any]) -> Any:
    """What readycheck asks lookup_album for the case: the first song's album and album artist (artist when none), as
    albumfolders.first_tags reads them, then albumask.build over the songs and the folder's name. None: not askable."""
    from pomona.core import albumask

    first = case["songs"][0]
    return albumask.build(case["folder"], first["album"], first["album_artist"] or first["artist"], case_tracks(case))
