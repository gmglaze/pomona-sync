"""Apple's iTunes Store, the first priced store (stores/__init__.py): Apple's public catalogue, asked as the
import's own album check asks it, through the catalogue's request helper, cache, pacing and store country
(core/catalog.py).

For an album it looks for
  - a clean edition of the album: an Apple album by the same artist, of the same name (catalog.match_key), sold as
    "cleaned" with a price, whose songs cover every explicit song of the album (title and length, matching.py);
  - a clean version of each explicit song: a "cleaned" song by the same artist with a price, on the clean album edition,
    a single or any album. When several fit, the one on the clean album edition, else the cheapest, else the single.
A click opens the link with app=itunes (iTunes opens it where it is installed) or the browser's music.apple.com, by the
setting "Open store pages in" (default iTunes). Nothing is ever bought by Pomona: Apple offers apps no way to buy for
someone else."""

from __future__ import annotations

import time
import urllib.parse
from collections.abc import Iterable

from ....core import catalog
from . import JSONObject, PricedStore, Wanted, WantedSong, matching

MAX_EDITIONS = 3  # clean editions of an album whose songs are looked up (the cheapest first)
MAX_SONGS = 30  # explicit songs searched for one by one, at most, for one album
HOSTS = ("music.apple.com", "itunes.apple.com", "geo.itunes.apple.com")


class AppleStore(PricedStore):
    id = "apple"
    name = "iTunes Store"
    hosts = HOSTS

    def opens(self, settings: dict[str, object]) -> str:
        return "Apple Music in your browser" if settings.get("open_in") == "browser" else "the iTunes Store"

    def final_url(self, url: str, settings: dict[str, object]) -> str:
        """iTunes: the itunes.apple.com link with app=itunes. Your browser: the music.apple.com link, without it."""
        p = urllib.parse.urlsplit(url)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if k != "app"]
        if settings.get("open_in") == "browser":
            host = "music.apple.com"
        else:
            host = "itunes.apple.com"
            q.append(("app", "itunes"))
        return urllib.parse.urlunsplit(("https", host, p.path, urllib.parse.urlencode(q), ""))

    # ---- the offers ----------------------------------------------------------------------------------------------
    def find(self, want: Wanted) -> list[JSONObject]:
        found = time.time()
        artists = [want.artist]
        editions = [
            c
            for c in catalog.albums_named(want.artist, want.album, want.cache_dir, want.country)
            if c.get("collectionExplicitness") == "cleaned" and matching.price_of(c.get("collectionPrice")) is not None
        ]
        editions.sort(key=lambda c: matching.price_of(c.get("collectionPrice")) or 0.0)
        offers: list[JSONObject] = []
        pool: dict[str, list[tuple[bool, JSONObject]]] = {}  # base title -> (on a clean album edition, song item)
        for c in editions[:MAX_EDITIONS]:
            songs = self._songs_of(c, want)
            clean = {s["trackId"]: s for s in songs if s.get("trackExplicitness") == "cleaned"}
            covered = [self._pick(w, want, artists, clean.values()) for w in want.songs]
            if want.songs and all(covered) and not any(o["ids"]["collection_id"] == c["collectionId"] for o in offers):
                offers.append(self._album_offer(c, len(songs), found))
            for w, s in zip(want.songs, covered, strict=True):
                if s is not None:
                    pool.setdefault(matching.base_title(w.title), []).append((True, s))
        for w in want.songs[:MAX_SONGS]:
            key = matching.base_title(w.title)
            if key not in pool:
                got = self._search(w, want, artists)
                if got:
                    pool[key] = [(False, s) for s in got]
        for w in want.songs:
            cands = pool.get(matching.base_title(w.title))
            if cands:
                offers.append(self._song_offer(w, self._best(cands), found))
        return offers

    def _songs_of(self, c: JSONObject, want: Wanted) -> list[JSONObject]:
        q = urllib.parse.urlencode(
            {"id": c["collectionId"], "entity": "song", "country": want.country, "limit": catalog.SONG_LIMIT}
        )
        got = catalog.get_json(f"{catalog.API}/lookup?{q}", want.cache_dir).get("results", [])
        return [s for s in got if s.get("kind") == "song"]

    def _search(self, w: WantedSong, want: Wanted, artists: list[str]) -> list[JSONObject]:
        q = urllib.parse.urlencode(
            {
                "term": f"{want.artist} {catalog.title_key(matching.base_title(w.title))}",
                "entity": "song",
                "country": want.country,
                "limit": 25,
            }
        )
        got = catalog.get_json(f"{catalog.API}/search?{q}", want.cache_dir).get("results", [])
        return [
            s
            for s in got
            if s.get("kind") == "song"
            and s.get("trackExplicitness") == "cleaned"
            and matching.price_of(s.get("trackPrice")) is not None
            and matching.is_clean_version(w, want.album, artists, s)
        ]

    def _pick(self, w: WantedSong, want: Wanted, artists: list[str], songs: Iterable[JSONObject]) -> JSONObject | None:
        """The song of a clean edition that is the clean version of w, if there is one."""
        for s in songs:
            if (
                matching.is_clean_version(w, want.album, artists, s)
                and matching.price_of(s.get("trackPrice")) is not None
            ):
                return s
        return None

    def _best(self, cands: list[tuple[bool, JSONObject]]) -> JSONObject:
        """On the clean album edition, else the cheapest, else a single (the album's name ends with "- Single")."""

        def key(c: tuple[bool, JSONObject]) -> tuple[bool, float, bool]:
            on_album, s = c
            single = str(s.get("collectionName") or "").endswith("- Single")
            return (not on_album, matching.price_of(s.get("trackPrice")) or 0.0, not single)

        return min(cands, key=key)[1]

    def _album_offer(self, c: JSONObject, n: int, found: float) -> JSONObject:
        return {
            "store": self.id,
            "kind": "album",
            "song": None,
            "name": str(c.get("collectionName") or ""),
            "collection": str(c.get("collectionName") or ""),
            "price": matching.price_of(c.get("collectionPrice")),
            "currency": str(c.get("currency") or ""),
            "url": str(c.get("collectionViewUrl") or ""),
            "songs": n or int(c.get("trackCount") or 0),
            "ids": {"collection_id": c.get("collectionId"), "track_id": None},
            "found": found,
        }

    def _song_offer(self, w: WantedSong, s: JSONObject, found: float) -> JSONObject:
        return {
            "store": self.id,
            "kind": "song",
            "song": w.title,
            "name": catalog.house_title(str(s.get("trackName") or "")),
            "collection": str(s.get("collectionName") or ""),
            "price": matching.price_of(s.get("trackPrice")),
            "currency": str(s.get("currency") or ""),
            "url": str(s.get("trackViewUrl") or s.get("collectionViewUrl") or ""),
            "songs": 0,
            "ids": {"collection_id": s.get("collectionId"), "track_id": s.get("trackId")},
            "found": found,
        }
