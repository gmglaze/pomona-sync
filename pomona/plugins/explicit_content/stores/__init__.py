"""Where Pomona looks for clean versions of explicit songs that are for sale (17 Dec 2026, owner: "I would also
consider other sources ... it would be better to search possible sources and show the options with the best price").

A store is one small module here, listed in STORES below, of one of two kinds:

  PricedStore    its catalogue can be searched with prices by an app (Apple's iTunes Store, apple.py): find() gives
                 offers, each with the store's own ids, names, price, currency and link. The $ button appears only for
                 these, and a click opens the best price.
  SearchStore    no prices to be had (the store's own API is closed to apps): link() builds a link to its own search
                 page for an album or a song, for the owner to look there himself. They are the rows of one table
                 (links.py) and make the "Find a clean version" menu. Never a $: a $ is a confirmed clean match.

What counts as a clean version of a song (the title clean-up, the length, never a remix or live version) is decided in
one place, matching.py, so no store has its own rules. Adding a priced store is one new module and a test (subclass
PricedStore, set id, name and the https hosts its links may use, and list it in all_stores); adding a search page is one
row in links.py. Settings gets a switch for each by itself, and the open route only ever opens a link built here, on
one of its hosts.

An offer is a plain dict (JSON, as the plugin keeps it): store (id), kind ("album" or "song"), song (the title it
answers, None for an album), name, collection (the album or single it is sold on), price (a number or None),
currency, url, songs (an album's count), ids (the store's own), found (when)."""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal

JSONObject = dict[str, Any]


@dataclass(frozen=True)
class WantedSong:
    """An explicit song of the album: its title as the owner has it (no EXPLICIT marker) and its length."""

    title: str
    seconds: float


@dataclass(frozen=True)
class Wanted:
    """What a store is asked to look for: the album and its artist, its explicit songs, and where to look (the store
    country the catalogue already uses, and the cache folder its requests share)."""

    artist: str
    album: str
    songs: tuple[WantedSong, ...]
    country: str
    cache_dir: Path


class Store:
    """What every store has: an id (a short lower-case name, kept in the offers), a name, and the https hosts its links
    may use (the open route refuses any other)."""

    id: str = ""
    name: str = ""
    hosts: tuple[str, ...] = ()
    kind: ClassVar[Literal["priced", "search"]] = "priced"

    def host_ok(self, url: object) -> bool:
        """Whether url is an https link on one of this store's hosts."""
        if not isinstance(url, str):
            return False
        try:
            p = urllib.parse.urlsplit(url)
        except ValueError:
            return False
        return p.scheme == "https" and (p.hostname or "").lower() in self.hosts and not p.username and not p.password

    def opens(self, settings: dict[str, object]) -> str:
        """Where a click takes the owner, for the tooltip ("the iTunes Store")."""
        return f"{self.name} in your browser"

    def final_url(self, url: str, settings: dict[str, object]) -> str:
        """The link as it is opened (a store may change it by a setting); url has passed host_ok."""
        return url


class PricedStore(Store):
    kind = "priced"

    def find(self, want: Wanted) -> list[JSONObject]:
        """The offers for this album: clean editions of the album and clean versions of its songs. Network trouble is
        raised (the caller keeps the failure and tries again later)."""
        raise NotImplementedError


class SearchStore(Store):
    kind = "search"

    def link(self, artist: str, album: str, title: str | None) -> str:
        """A link to the store's own search page for the song (title) or, with no title, the album, with the word
        clean among the search words. Built with urllib.parse, never from pasted strings."""
        raise NotImplementedError


def query(words: list[str], **more: str) -> str:
    """A URL query string of search words and fixed parameters, quoted by urllib.parse."""
    k = " ".join(w.strip() for w in words if w and w.strip())
    return urllib.parse.urlencode({"k": k, **more})


def all_stores() -> tuple[Store, ...]:
    from .apple import AppleStore
    from .links import search_stores

    return (AppleStore(), *search_stores())


def by_id(store_id: object) -> Store | None:
    return next((s for s in all_stores() if s.id == store_id), None)


def setting_key(store: Store) -> str:
    """The plugin setting that switches a store on: store_<id> to look in a priced store, menu_<id> to have a
    search-link store in the "Find a clean version" menu."""
    return f"{'store' if store.kind == 'priced' else 'menu'}_{store.id}"


def enabled(settings: dict[str, object], kind: str | None = None) -> list[Store]:
    """The stores switched on in Settings (on unless it says otherwise), of one kind or all."""
    return [s for s in all_stores() if settings.get(setting_key(s), True) is True and (kind is None or s.kind == kind)]
