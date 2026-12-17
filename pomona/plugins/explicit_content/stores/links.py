"""The search pages of the stores that sell music, for the "Find a clean version" menu (17 Dec 2026, owner: "I would
not want to see a dollar sign button simply to go to a search": a $ means a confirmed clean match, and a search is a
menu of its own). One table: each store's name, the https host its link may use, and its search URL's path and query
parameters, so a store's format is trivial to correct. The words searched for are "<artist> <title> clean" (for an
album, "<artist> <album> clean"), quoted by urllib.parse. None of these stores has a price API an app may use, so no
price is shown and no $: Pomona only opens the store's own search page, where the owner looks and buys.

Each entry: id, name, host, path, the query parameter that holds the words, and fixed parameters. The templates were
written from each store's public site and are to be checked against it before a release (the owner checks them live).
Adding a store is one more row; stores/__init__.py makes the stores of this table the menu's."""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field

from . import SearchStore


@dataclass(frozen=True)
class SearchPage:
    id: str
    name: str
    host: str
    path: str
    param: str
    fixed: dict[str, str] = field(default_factory=dict)


# In the menu's order: iTunes Store, Amazon Music, Qobuz, Bandcamp, 7digital, Beatport
PAGES = (
    SearchPage("itunes", "iTunes Store", "music.apple.com", "/us/search", "term"),
    SearchPage("amazon", "Amazon Music", "www.amazon.com", "/s", "k", {"i": "digital-music"}),
    SearchPage("qobuz", "Qobuz", "www.qobuz.com", "/us-en/search", "q"),
    SearchPage("bandcamp", "Bandcamp", "bandcamp.com", "/search", "q"),
    SearchPage("7digital", "7digital", "us.7digital.com", "/search", "q"),
    SearchPage("beatport", "Beatport", "www.beatport.com", "/search", "q"),
)


class PageStore(SearchStore):
    """A search-link store made from one row of PAGES."""

    def __init__(self, page: SearchPage) -> None:
        self.page = page
        self.id = page.id
        self.name = page.name
        self.hosts = (page.host,)

    def link(self, artist: str, album: str, title: str | None) -> str:
        words = " ".join(w.strip() for w in (artist, title or album, "clean") if w and w.strip())
        q = urllib.parse.urlencode({self.page.param: words, **self.page.fixed}, quote_via=urllib.parse.quote)
        return urllib.parse.urlunsplit(("https", self.page.host, self.page.path, q, ""))


def search_stores() -> tuple[PageStore, ...]:
    return tuple(PageStore(p) for p in PAGES)
