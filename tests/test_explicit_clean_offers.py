"""Clean versions for sale, in the Explicit content plugin (17 Dec 2026, owner: after an import of an album with
explicit songs, look in the background for a clean edition of the album and clean versions of its songs, and show a $
where one is for sale). Offline: a small made-up Apple catalogue stands in for the real one (FakeApple: every
album, song and price made up), and the browser is a stub. Songs are 1.5 seconds long, as the silent test files are."""

import json
import re
import threading
import time
import urllib.parse
from pathlib import Path
from types import MappingProxyType

import pytest

from helpers_matching import fold
from pomona import config, server
from pomona.core import catalog
from pomona.plugins import JobEnded
from pomona.plugins.explicit_content import cleancheck, offers, routes
from pomona.plugins.explicit_content import stores as store_pkg
from pomona.plugins.explicit_content.stores import Wanted, WantedSong, apple, links, matching
from sim import album_folder

ARTIST = "Example Artist"
ALBUM = "Example Album"
ALBUM_SONGS = ("Plain Song", "Rude Song EXPLICIT", "Other Rude EXPLICIT")


class FakeApple:
    """catalog.get_json over a made-up catalogue: albums (with a price) and their songs (each with a price, a length
    and trackExplicitness), searched by words as Apple's search is. Every distinct URL asked is kept in .urls."""

    def __init__(self) -> None:
        self.collections: dict[int, dict] = {}
        self.songs: dict[int, list[dict]] = {}
        self.urls: list[str] = []

    def album(self, cid, name, kind="notExplicit", price=9.99, artist=ARTIST):
        self.collections[cid] = {
            "wrapperType": "collection",
            "collectionType": "Album",
            "collectionId": cid,
            "artistId": 77,
            "artistName": artist,
            "collectionName": name,
            "collectionExplicitness": kind,
            "collectionPrice": price,
            "currency": "USD",
            "collectionViewUrl": f"https://music.apple.com/us/album/{cid}?uo=4",
        }
        self.songs[cid] = []
        return cid

    def song(self, cid, title, explicitness="notExplicit", price=1.29, ms=1500, artist=ARTIST):
        n = len(self.songs[cid]) + 1
        c = self.collections[cid]
        self.songs[cid].append(
            {
                "wrapperType": "track",
                "kind": "song",
                "collectionId": cid,
                "trackId": cid * 100 + n,
                "trackName": title,
                "artistName": artist,
                "collectionName": c["collectionName"],
                "trackExplicitness": explicitness,
                "trackPrice": price,
                "currency": "USD",
                "trackTimeMillis": ms,
                "trackViewUrl": f"https://music.apple.com/us/album/{cid}?i={cid * 100 + n}",
            }
        )

    def __call__(self, url, cache_dir=None, max_age_days=30, timeout=12):
        self.urls.append(url)
        parts = urllib.parse.urlsplit(url)
        p = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        if parts.path.endswith("/lookup"):
            ident = int(p["id"])
            if p.get("entity") == "song":
                out = [dict(self.collections[ident]), *map(dict, self.songs[ident])]
            else:
                out = [dict(c) for c in self.collections.values() if c["artistId"] == ident]
        else:
            words = fold(p.get("term", ""))
            if p.get("entity") == "song":
                rows = [(s, f"{s['trackName']} {s['artistName']}") for ss in self.songs.values() for s in ss]
            else:
                rows = [(c, f"{c['collectionName']} {c['artistName']}") for c in self.collections.values()]
            out = [dict(r) for r, text in rows if all(any(t.startswith(w) for t in fold(text)) for w in words)]
        return {"resultCount": len(out), "results": out}

    @property
    def count(self) -> int:
        return len(self.urls)


@pytest.fixture
def fake(monkeypatch):
    f = FakeApple()
    monkeypatch.setattr(catalog, "get_json", f)
    monkeypatch.setattr(catalog._spacing, "wait", lambda: None)
    return f


@pytest.fixture
def opened(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr(routes, "open_url", urls.append)
    return urls


def _want(*songs, album=ALBUM):
    return Wanted(ARTIST, album, tuple(WantedSong(t, 1.5) for t in songs), "us", config.CACHE)


def _clean_album(f, cid=2, price=6.99, name=f"{ALBUM} (Clean)"):
    f.album(cid, name, "cleaned", price)
    f.song(cid, "Plain Song")
    f.song(cid, "Rude Song", "cleaned")
    f.song(cid, "Other Rude", "cleaned")


def _explicit_album(f):
    f.album(1, ALBUM, "explicit", 9.99)
    f.song(1, "Plain Song")
    f.song(1, "Rude Song", "explicit")
    f.song(1, "Other Rude", "explicit")


def _by_kind(found):
    return [o for o in found if o["kind"] == "album"], {o["song"]: o for o in found if o["kind"] == "song"}


# ---- what counts as a clean version (one set of rules, matching.py) --------------------------------------------------
@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Rude Song EXPLICIT", "Rude Song"),
        ("Rude Song (feat. Guest) EXPLICIT", "Rude Song [feat. Other]"),
        ("Rude Song", "Rude Song (Clean)"),
        ("Rude Song", "Rude Song - Radio Edit"),
        ("Rude Song", "Rude Song (Single Version) CLEAN"),
        ("Çike Çike", "Çike Çike (Clean Version)"),
    ],
)
def test_titles_match_apart_from_markers_credits_and_edit_labels(a, b):
    assert matching.base_title(a) == matching.base_title(b)


@pytest.mark.parametrize(
    "other", ["Rude Song (Remix)", "Rude Song (Live)", "Rude Song (Acoustic)", "Rude Songs", "Rude"]
)
def test_another_cut_or_title_is_a_different_song(other):
    assert matching.base_title("Rude Song") != matching.base_title(other)


def test_the_length_must_be_within_six_seconds():
    assert matching.TOLERANCE == 6.0
    assert matching.same_length(200.0, 205_900) and matching.same_length(200.0, 194_100)
    assert not matching.same_length(200.0, 206_100) and not matching.same_length(200.0, 260_000)
    assert not matching.same_length(0, 1500) and not matching.same_length(200.0, None)


def test_best_price_first_with_no_price_last_and_a_currency_after_the_first():
    o = [
        {"price": 2.0, "currency": "USD"},
        {"price": None, "currency": "USD"},
        {"price": 1.0, "currency": "GBP"},
        {"price": 0.5, "currency": "USD"},
    ]
    assert [(x["price"], x["currency"]) for x in matching.best_first(o)] == [
        (0.5, "USD"),
        (2.0, "USD"),
        (1.0, "GBP"),
        (None, "USD"),
    ]


# ---- Apple's store -------------------------------------------------------------------------------------------------
def test_a_clean_album_edition_is_found_with_its_price_songs_and_link(fake):
    _explicit_album(fake)
    _clean_album(fake)
    albums, songs = _by_kind(apple.AppleStore().find(_want("Rude Song", "Other Rude")))
    [a] = albums
    assert (a["store"], a["name"], a["price"], a["currency"], a["songs"]) == (
        "apple",
        f"{ALBUM} (Clean)",
        6.99,
        "USD",
        3,
    )
    assert a["url"] == "https://music.apple.com/us/album/2?uo=4" and a["ids"]["collection_id"] == 2
    assert set(songs) == {"Rude Song", "Other Rude"} and songs["Rude Song"]["ids"]["collection_id"] == 2


def test_a_clean_album_that_misses_an_explicit_song_is_not_offered_but_its_other_songs_are(fake):
    _explicit_album(fake)
    fake.album(2, f"{ALBUM} (Clean)", "cleaned", 6.99)
    fake.song(2, "Rude Song", "cleaned")
    albums, songs = _by_kind(apple.AppleStore().find(_want("Rude Song", "Other Rude")))
    assert albums == [] and set(songs) == {"Rude Song"}


def test_a_clean_single_for_one_song_and_none_for_another(fake):
    _explicit_album(fake)
    fake.album(5, "Rude Song - Single", "cleaned", 1.29)
    fake.song(5, "Rude Song", "cleaned", 1.29)
    albums, songs = _by_kind(apple.AppleStore().find(_want("Rude Song", "Other Rude")))
    assert albums == [] and list(songs) == ["Rude Song"]
    assert songs["Rude Song"]["collection"] == "Rude Song - Single" and songs["Rude Song"]["price"] == 1.29


def test_a_remix_a_live_cut_and_a_song_a_minute_longer_are_never_a_clean_version(fake):
    _explicit_album(fake)
    fake.album(6, "Rude Song (Remix) - Single", "cleaned", 1.29)
    fake.song(6, "Rude Song (Remix)", "cleaned")
    fake.album(7, "Live At A Place", "cleaned", 9.99)
    fake.song(7, "Rude Song", "cleaned")
    fake.album(8, "Rude Song - Single", "cleaned", 1.29)
    fake.song(8, "Rude Song", "cleaned", ms=61_500)
    fake.album(9, "Elsewhere", "cleaned", 1.29)
    fake.song(9, "Rude Song", "cleaned", artist="Someone Else")
    fake.album(10, "Unexplained", "cleaned", 1.29)
    fake.song(10, "Rude Song", "explicit")  # not sold clean
    assert apple.AppleStore().find(_want("Rude Song")) == []


def test_a_song_on_the_clean_album_is_preferred_then_the_cheapest_then_a_single(fake, monkeypatch):
    _explicit_album(fake)
    _clean_album(fake, price=7.99)
    fake.album(5, "Rude Song - Single", "cleaned", 0.99)
    fake.song(5, "Rude Song", "cleaned", 0.99)
    _, songs = _by_kind(apple.AppleStore().find(_want("Rude Song")))
    assert songs["Rude Song"]["ids"]["collection_id"] == 2  # on the clean edition, though the single is cheaper

    f2 = FakeApple()
    f2.album(1, ALBUM, "explicit")
    f2.album(5, "Rude Song - Single", "cleaned", 1.29)
    f2.song(5, "Rude Song", "cleaned", 1.29)
    f2.album(6, "Some Compilation", "cleaned", 12.0)
    f2.song(6, "Rude Song", "cleaned", 1.29)
    f2.album(7, "Another One", "cleaned", 12.0)
    f2.song(7, "Rude Song", "cleaned", 0.69)
    monkeypatch.setattr(catalog, "get_json", f2)
    _, songs = _by_kind(apple.AppleStore().find(_want("Rude Song")))
    assert songs["Rude Song"]["price"] == 0.69
    f2.songs[7][0]["trackPrice"] = 1.29
    _, songs = _by_kind(apple.AppleStore().find(_want("Rude Song")))
    assert songs["Rude Song"]["collection"] == "Rude Song - Single"  # the same price: the single


def test_apple_links_open_in_itunes_or_the_browser():
    st = apple.AppleStore()
    u = "https://music.apple.com/us/album/x/2?i=9&uo=4"
    assert st.final_url(u, {"open_in": "itunes"}) == "https://itunes.apple.com/us/album/x/2?i=9&uo=4&app=itunes"
    assert st.final_url("https://itunes.apple.com/us/album/x/2?app=itunes", {}) == (
        "https://itunes.apple.com/us/album/x/2?app=itunes"
    )
    assert st.final_url("https://itunes.apple.com/us/album/x/2?app=itunes&i=9", {"open_in": "browser"}) == (
        "https://music.apple.com/us/album/x/2?i=9"
    )
    assert all(st.host_ok(f"https://{h}/x") for h in ("music.apple.com", "itunes.apple.com", "geo.itunes.apple.com"))
    assert not any(
        st.host_ok(u)
        for u in (
            "http://music.apple.com/x",
            "https://music.apple.com.evil.example/x",
            "https://evil.example/music.apple.com",
            "file:///c:/x",
            None,
            "https://music.apple.com%40evil.example/x",
        )
    )


SIX = ["itunes", "amazon", "qobuz", "bandcamp", "7digital", "beatport"]


def test_the_menu_has_six_search_stores_in_order_each_built_with_urllib_on_its_own_host():
    menu = links.search_stores()
    assert [m.id for m in menu] == SIX and all(m.kind == "search" for m in menu)
    assert [s.id for s in store_pkg.all_stores()] == ["apple", *SIX]
    for m in menu:
        link = m.link("Example & Co", "Album One", "Rude Song")
        p = urllib.parse.urlsplit(link)
        assert p.scheme == "https" and p.hostname == m.page.host and m.host_ok(link), m.id
        assert p.hostname in m.hosts and "Example%20%26%20Co%20Rude%20Song%20clean" in link, m.id
    amazon = next(m for m in menu if m.id == "amazon")
    link = amazon.link("A", "Album One", None)
    assert link == "https://www.amazon.com/s?k=A%20Album%20One%20clean&i=digital-music"
    assert next(m for m in menu if m.id == "itunes").page.host == "music.apple.com"
    assert not amazon.host_ok("https://www.amazon.com.evil.example/s") and not amazon.host_ok("http://www.amazon.com/s")


# ---- after an import ---------------------------------------------------------------------------------------------
def _album(tmp_path, titles=ALBUM_SONGS, name="Example Album"):
    return album_folder(tmp_path / "Music" / "done" / name, list(titles), album=ALBUM, album_artist=ARTIST)


def _ended(folder, verdict="PASS", state="done", filed=None, kind="send"):
    result = {"filed": {"moved_to": filed}} if filed else {}
    return JobEnded(
        kind, state, verdict, MappingProxyType({"folder": str(folder)}), MappingProxyType(result), "u1", "Send"
    )


def _tell(app, ended):
    app.plugins._tell_ended("explicit", ended)
    assert app.plugins.settle()


@pytest.fixture
def app():
    return server.App(fake=True, watch=False)


def _records():
    return offers.load()


def test_an_import_of_an_album_with_explicit_songs_is_looked_up_in_the_background(app, fake, tmp_path):
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    _tell(app, _ended(folder))
    [rec] = _records().values()
    assert rec["album"] == ALBUM and [s["title"] for s in rec["explicit"]] == ["Rude Song", "Other Rude"]
    kinds = sorted((o["kind"], o["song"]) for o in rec["offers"])
    assert kinds == [("album", None), ("song", "Other Rude"), ("song", "Rude Song")]
    assert all(o["id"] and o["found"] and o["store"] == "apple" for o in rec["offers"])
    assert rec["checks"] == 1 and rec["checked"]
    assert (config.DATA / "explicit" / "clean_offers.json").is_file()


def test_the_title_marker_or_itunesadvisory_names_an_explicit_song(app, fake, tmp_path):
    from mutagen.id3 import ID3, TXXX

    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path, ("Plain Song", "Rude Song", "Other Rude EXPLICIT"))
    f = next(folder.glob("02 *.mp3"))
    tags = ID3(str(f))
    tags.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="1"))
    tags.save(str(f))
    _tell(app, _ended(folder))
    [rec] = _records().values()
    assert [s["title"] for s in rec["explicit"]] == ["Rude Song", "Other Rude"]


def test_an_album_with_no_explicit_songs_is_never_looked_up(app, fake, tmp_path):
    _explicit_album(fake)
    _tell(app, _ended(_album(tmp_path, ("One", "Two"))))
    assert fake.count == 0 and _records() == {}


@pytest.mark.parametrize(
    "ended",
    [
        {"verdict": "REVIEW"},
        {"verdict": "CHECK"},
        {"state": "failed", "verdict": None},
        {"state": "cancelled", "verdict": None},
        {"kind": "preview"},
    ],
)
def test_only_an_import_that_ended_well_is_looked_up(app, fake, tmp_path, ended):
    _explicit_album(fake)
    _clean_album(fake)
    _tell(app, _ended(_album(tmp_path), **ended))
    assert fake.count == 0 and _records() == {}


def test_the_folder_filing_moved_it_to_is_the_one_read(app, fake, tmp_path):
    _explicit_album(fake)
    _clean_album(fake)
    moved = _album(tmp_path, name="Filed Here")
    _tell(app, _ended(tmp_path / "gone", filed=str(moved)))
    [rec] = _records().values()
    assert rec["folder"] == str(moved)


def test_with_the_plugin_or_its_switch_or_the_catalogue_off_no_request_is_made_and_no_dollar_shown(app, fake, tmp_path):
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    config.save_settings({"plugins": {"explicit": {"enabled": True, "settings": {"look": False}}}})
    _tell(app, _ended(folder))
    assert fake.count == 0 and _records() == {}
    config.save_settings({"plugins": {"explicit": {"enabled": False}}})
    _tell(app, _ended(folder))
    assert fake.count == 0 and _records() == {}
    config.save_settings({"plugins": {"explicit": {"enabled": True}}})
    config.RULES.write_text(json.dumps({"catalog": {"enabled": False}}), encoding="utf-8")
    _tell(app, _ended(folder))
    assert fake.count == 0 and _records() == {}


def _window_song(i, title):
    return {"id": str(i), "title": title, "album": ALBUM, "album_artist": ARTIST, "explicit": True}


def _settings(**more):
    return {"look": True, "open_in": "itunes", **more}


def test_the_window_shows_a_dollar_for_each_song_and_the_album_with_a_tooltip_that_lists_the_options(
    app, fake, tmp_path
):
    _explicit_album(fake)
    _clean_album(fake)
    fake.album(5, "Rude Song - Single", "cleaned", 0.99)
    fake.song(5, "Rude Song", "cleaned", 0.99)
    _tell(app, _ended(_album(tmp_path)))
    songs = [_window_song(1, "Plain Song"), _window_song(2, "Rude Song"), _window_song(3, "Other Rude")]
    got = offers.views_for(_settings(), songs)
    assert set(got["songs"]) == {"2", "3"}  # the plain song has no offer, no $
    rude = got["songs"]["2"]
    assert [o["price_text"] for o in rude["offers"]] == ["$1.29"]  # Apple's pick: the one on the clean edition
    assert rude["tip"].startswith("Clean version for sale: ") and "iTunes Store" in rude["tip"]
    assert "Also look" not in rude["tip"] and "Amazon" not in rude["tip"] and "Opens the iTunes Store" in rude["tip"]
    [alb] = got["albums"]
    assert alb["window_album"] == ALBUM and len(alb["offers"]) == 1
    assert alb["tip"].startswith("Clean album for sale: $6.99 iTunes Store (Example Album (Clean), 3 songs)")
    assert [x["title"] for x in alb["songs"]] == ["Rude Song", "Other Rude"]
    assert [m["store"] for m in alb["menu"]] == SIX and "url" not in json.dumps(alb["menu"])  # never a link
    assert got["official"] == [] and [m["store"] for m in got["menu"]] == SIX
    by_folder = offers.views_for(_settings(), folders=[str(tmp_path / "Music" / "done" / "Example Album"), "/nowhere"])
    assert list(by_folder["folders"]) == [str(tmp_path / "Music" / "done" / "Example Album")]


def test_a_song_with_no_confirmed_offer_gets_no_dollar_but_the_menu_has_the_stores(app, fake, tmp_path):
    _explicit_album(fake)
    _tell(app, _ended(_album(tmp_path)))  # nothing for sale
    [rec] = _records().values()
    assert rec["offers"] == []
    got = offers.views_for(_settings(), [_window_song(2, "Rude Song")])
    assert got["songs"] == {} and got["albums"] == [] and got["folders"] == {} and len(got["menu"]) == 6
    tile = offers.tile_view(rec["folder"], ALBUM, ARTIST, _settings())
    assert tile["any"] is False and [m["name"] for m in tile["menu"]][:2] == ["iTunes Store", "Amazon Music"]
    assert all(s["offers"] == [] and s["tip"] == "" for s in tile["songs"])


def test_the_settings_pick_which_stores_are_looked_in_and_which_are_in_the_menu(app, fake, tmp_path):
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    config.save_settings({"plugins": {"explicit": {"enabled": True, "settings": {"store_apple": False}}}})
    _tell(app, _ended(folder))
    assert fake.count == 0 and [r["offers"] for r in _records().values()] == [[]]
    tile = offers.tile_view(folder, ALBUM, ARTIST, _settings(menu_amazon=False, menu_beatport=False))
    assert [m["store"] for m in tile["menu"]] == ["itunes", "qobuz", "bandcamp", "7digital"]
    assert store_pkg.setting_key(store_pkg.by_id("amazon")) == "menu_amazon"
    assert store_pkg.setting_key(store_pkg.by_id("apple")) == "store_apple"


# ---- how long an offer is shown ---------------------------------------------------------------------------------
def test_an_offer_goes_when_the_album_holds_a_clean_copy_of_the_song_or_of_all(app, fake, tmp_path):
    from mutagen.id3 import ID3, TIT2

    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path, (*ALBUM_SONGS, "Rude Song CLEAN"))
    _tell(app, _ended(folder))
    [rec] = _records().values()
    v = offers.album_view(rec, _settings())
    assert [s["title"] for s in v["songs"] if s["done"]] == ["Rude Song"] and len(v["offers"]) == 1
    assert [s["title"] for s in v["songs"] if s["offers"]] == ["Other Rude"]
    f = next(folder.glob("04 *.mp3"))
    other = next(p for p in folder.glob("0*.mp3") if "Other Rude" in str(ID3(str(p))["TIT2"].text[0]))
    t = ID3(str(other))
    t.add(TIT2(encoding=3, text="Other Rude CLEAN"))
    t.save(str(other))
    assert f.is_file()
    time.sleep(0.01)
    v = offers.album_view(rec, _settings())
    assert v["offers"] == [] and v["any"] is False and all(s["done"] for s in v["songs"])


def _make_clean_copy(folder, title, how):
    """A CLEAN copy of a song beside the others: "ours" with Pomona's POMONA_EDIT mark, "official" without it."""
    from mutagen.id3 import ID3, TIT2, TXXX

    src = next(p for p in folder.glob("0*.mp3") if title in str(ID3(str(p))["TIT2"].text[0]))
    dst = folder / f"9{len(list(folder.glob('9*.mp3')))} {title} CLEAN.mp3"
    dst.write_bytes(src.read_bytes())
    t = ID3(str(dst))
    t.setall("TIT2", [TIT2(encoding=3, text=f"{title} CLEAN")])
    t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="2"))
    if how == "ours":
        t.add(TXXX(encoding=3, desc="POMONA_EDIT", text="clean edit"))
    t.save(str(dst))
    return dst


def test_only_an_official_clean_copy_stops_the_offers_and_the_menu_pomonas_own_edit_never_does(app, fake, tmp_path):
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    _tell(app, _ended(folder))
    [rec] = _records().values()
    songs = [_window_song(2, "Rude Song"), _window_song(3, "Other Rude")]
    _make_clean_copy(folder, "Rude Song", "ours")  # carries POMONA_EDIT
    v = offers.album_view(rec, _settings())
    rude = v["songs"][0]
    assert rude["ours"] is True and rude["done"] is False and len(rude["offers"]) == 1
    assert rude["tip"].startswith("You have Pomona's clean edit; iTunes Store sells the official clean version: $1.29")
    assert len(v["offers"]) == 1 and offers.views_for(_settings(), songs)["official"] == []
    _make_clean_copy(folder, "Rude Song", "official")  # a store's, no mark
    v = offers.album_view(rec, _settings())
    assert v["songs"][0]["done"] is True and v["songs"][0]["offers"] == [] and len(v["offers"]) == 1
    got = offers.views_for(_settings(), songs)
    assert got["official"] == ["2"] and set(got["songs"]) == {"3"}
    _make_clean_copy(folder, "Other Rude", "official")
    v = offers.album_view(rec, _settings())
    assert v["offers"] == [] and v["any"] is False  # every explicit song has an official copy: the album offer goes too


def test_a_clean_copy_the_plugins_own_records_say_it_made_is_ours_without_the_mark(app, fake, tmp_path, monkeypatch):
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    _tell(app, _ended(folder))
    [rec] = _records().values()
    copy = _make_clean_copy(folder, "Rude Song", "official")  # no mark: an edit made before the mark existed
    assert offers.album_view(rec, _settings())["songs"][0]["done"] is True
    monkeypatch.setattr(offers, "_made_here", lambda: {offers._key(copy)})
    offers._clean_cache.clear()
    v = offers.album_view(rec, _settings())
    assert v["songs"][0]["ours"] is True and v["songs"][0]["done"] is False and len(v["songs"][0]["offers"]) == 1


def test_a_clean_copy_pomona_renders_carries_the_edit_mark_and_tag_cleanup_keeps_it():
    from mutagen.id3 import ID3, TXXX

    from pomona.core import tagclean
    from pomona.plugins.explicit_content.explicit import install

    assert tagclean.EDIT_MARK == "POMONA_EDIT" and "POMONA_EDIT" in tagclean.KEEP_TXXX
    assert tagclean.frame_allowed("TXXX:POMONA_EDIT", set()) and tagclean.frame_allowed("TXXX:ITUNESADVISORY", set())
    assert not tagclean.frame_allowed("TXXX:Example Tracking", set())
    from sim import song_bytes

    original = song_bytes(title="Rude Song EXPLICIT", artist=ARTIST, album=ALBUM, album_artist=ARTIST, track=2)
    rendered = song_bytes(title="Rude Song EXPLICIT", artist=ARTIST, album=ALBUM, album_artist=ARTIST, track=2)
    out = install.tag_clean_copy(original, rendered, "02 Rude Song EXPLICIT.mp3")
    import io

    t = ID3(io.BytesIO(out))
    assert [str(x.text[0]) for x in t.getall("TXXX:POMONA_EDIT")] == ["clean edit"]
    assert [str(x.text[0]) for x in t.getall("TXXX:ITUNESADVISORY")] == ["2"]
    assert isinstance(t.getall("TXXX:POMONA_EDIT")[0], TXXX)


def test_not_interested_hides_an_offer_for_good_even_after_another_look(app, fake, tmp_path):
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    _tell(app, _ended(folder))
    [rec] = _records().values()
    album_offer = next(o for o in rec["offers"] if o["kind"] == "album")
    assert offers.hide(album_offer["id"]) is True
    assert offers.album_view(next(iter(_records().values())), _settings())["offers"] == []
    cleancheck.look(_settings(), rec["id"])
    again = next(iter(_records().values()))
    assert album_offer["id"] in again["hidden"] and offers.album_view(again, _settings())["offers"] == []
    assert offers.hide("nope") is False
    with pytest.raises(ValueError, match="gone"):
        offers.open_link({"offer": album_offer["id"]}, _settings())


# ---- when it looks again ---------------------------------------------------------------------------------------
def test_a_look_with_no_offer_is_due_again_a_week_on_for_eight_weeks_and_then_never(app, fake, tmp_path):
    _explicit_album(fake)
    _tell(app, _ended(_album(tmp_path)))
    [rec] = _records().values()
    t0 = rec["imported"]
    assert rec["offers"] == [] and rec["checks"] == 1
    assert offers.due(_records(), t0 + 86400) == []  # not before a week
    assert offers.due(_records(), rec["checked"] + offers.WEEK + 1) == [rec["id"]]
    # a week on, then each week: seven more looks, the last one inside the eighth week
    for week in range(2, 9):
        offers.update(lambda r, w=week: r[rec["id"]].update(checked=t0 + (w - 1) * offers.WEEK))
        got = _records()[rec["id"]]
        offers.finish(got, [], None, t0 + week * offers.WEEK - 60)
        offers.update(lambda r, g=got: r.update({rec["id"]: g}))
    assert _records()[rec["id"]]["next_check"] is None  # past eight weeks: never again
    assert offers.due(_records(), t0 + 100 * 86400) == []


def test_the_quiet_look_is_handed_over_once_and_only_while_the_plugin_is_on(app, fake, tmp_path):
    _explicit_album(fake)
    _tell(app, _ended(_album(tmp_path)))
    first = fake.count
    [rec] = _records().values()
    plugin = app.plugins  # the runtime
    from pomona.plugins import registry

    me = registry.REGISTRY.get("explicit")
    host = plugin.host(me)
    cleancheck.recheck(host)
    assert plugin.settle() and fake.count == first  # not due: nothing asked
    offers.update(lambda r: r[rec["id"]].update(next_check=time.time() - 1))
    _clean_album(fake)  # a clean release arrives later
    cleancheck.recheck(host)
    assert plugin.settle() and fake.count > first
    again = _records()[rec["id"]]
    assert again["offers"] and again["next_check"] is None and again["checks"] == 2
    cleancheck.recheck(host)  # offers found: never looked at again
    assert plugin.settle()
    n = fake.count
    config.save_settings({"plugins": {"explicit": {"enabled": True, "settings": {"look": False}}}})
    offers.update(lambda r: r[rec["id"]].update(offers=[], next_check=time.time() - 1))
    cleancheck.recheck(plugin.host(me))
    assert plugin.settle() and fake.count == n


def test_a_failed_look_is_kept_and_tried_again_a_week_on_never_in_a_loop(app, monkeypatch, tmp_path):
    def down(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(catalog, "get_json", down)
    _tell(app, _ended(_album(tmp_path)))
    [rec] = _records().values()
    assert "iTunes Store couldn't be asked" in rec["error"] and rec["offers"] == []
    assert rec["next_check"] >= rec["checked"] + offers.WEEK - 1 and offers.due(_records(), rec["checked"] + 3600) == []


def test_an_import_of_the_same_album_again_does_not_look_again_unless_its_explicit_songs_changed(app, fake, tmp_path):
    _explicit_album(fake)
    folder = _album(tmp_path)
    _tell(app, _ended(folder))
    n = fake.count
    _tell(app, _ended(folder))
    assert fake.count == n
    bigger = _album(tmp_path, (*ALBUM_SONGS, "Fourth EXPLICIT"), name="Again")
    _tell(app, _ended(bigger))
    assert fake.count > n and len(_records()) == 1  # the same album: one record, its folder the new one


def test_a_folder_filing_moved_is_followed(app, fake, tmp_path):
    _explicit_album(fake)
    folder = _album(tmp_path)
    _tell(app, _ended(folder))
    new = tmp_path / "elsewhere"
    offers.moved(folder, new)
    assert next(iter(_records().values()))["folder"] == str(new)


# ---- the click ---------------------------------------------------------------------------------------------------
def _post(req, app, name, body):
    code, _h, text = req(f"/api/plugin/explicit/{name}", json.dumps(body).encode(), {"X-Token": app.token})
    return code, json.loads(text) if text.startswith("{") else text


@pytest.fixture
def looked(api, fake, tmp_path):
    app, _port, req = api
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")]}), encoding="utf-8")
    _explicit_album(fake)
    _clean_album(fake)
    _tell(app, _ended(_album(tmp_path)))
    [rec] = _records().values()
    return app, req, rec


def test_a_click_opens_the_stored_apple_link_in_itunes_or_the_browser_by_the_offers_id(looked, opened):
    app, req, rec = looked
    o = next(o for o in rec["offers"] if o["kind"] == "album")
    code, d = _post(req, app, "offer_open", {"offer": o["id"]})
    assert code == 200 and d == {"opened": True}
    assert opened == ["https://itunes.apple.com/us/album/2?uo=4&app=itunes"]
    config.save_settings({"plugins": {"explicit": {"enabled": True, "settings": {"open_in": "browser"}}}})
    _post(req, app, "offer_open", {"offer": o["id"]})
    assert opened[-1] == "https://music.apple.com/us/album/2?uo=4"


def test_a_forged_id_a_url_from_the_window_or_a_non_apple_link_is_refused(looked, opened):
    app, req, rec = looked
    for body in (
        {"offer": "0" * 16},
        {"offer": "https://evil.example/x"},
        {"offer": 5},
        {"url": "https://music.apple.com/x"},
        {},
    ):
        code, _d = _post(req, app, "offer_open", body)
        assert code == 400
    o = next(o for o in rec["offers"] if o["kind"] == "album")
    for bad in (
        "https://evil.example/x",
        "http://music.apple.com/x",
        "https://music.apple.com.evil.example/x",
        "javascript:alert(1)",
    ):
        offers.update(lambda r, b=bad: [x.update(url=b) for x in r[rec["id"]]["offers"] if x["id"] == o["id"]])
        code, _d = _post(req, app, "offer_open", {"offer": o["id"]})
        assert code == 400, bad
    assert opened == []


def test_a_menu_item_opens_the_stores_search_page_for_the_words_built_here_never_a_url_from_the_window(looked, opened):
    app, req, _rec = looked
    body = {"store": "amazon", "artist": ARTIST, "album": ALBUM, "song": "Rude Song"}
    assert _post(req, app, "offer_open", body)[0] == 200
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(opened[-1]).query)
    assert opened[-1].startswith("https://www.amazon.com/s?") and q["k"] == [f"{ARTIST} Rude Song clean"]
    assert q["i"] == ["digital-music"]
    _post(req, app, "offer_open", {"store": "qobuz", "artist": ARTIST, "album": ALBUM, "song": None})
    assert urllib.parse.urlsplit(opened[-1]).hostname == "www.qobuz.com"
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(opened[-1]).query)["q"] == [f"{ARTIST} {ALBUM} clean"]
    n = len(opened)
    for bad in (
        {"store": "apple", "artist": ARTIST, "album": ALBUM},  # a priced store has no search page
        {"store": "nope", "artist": ARTIST, "album": ALBUM},
        {"store": "amazon"},  # nothing to look for
        {"store": "amazon", "artist": 5, "album": ALBUM},
        {"store": "amazon", "artist": "x" * 500, "album": ALBUM},
    ):
        assert _post(req, app, "offer_open", bad)[0] == 400, bad
    # a URL in the body is only words: the host is the store's, whatever it says
    assert _post(req, app, "offer_open", {**body, "url": "https://evil.example/"})[0] == 200
    assert opened[n:] == [opened[n]] and urllib.parse.urlsplit(opened[n]).hostname == "www.amazon.com"
    assert "evil" not in opened[n]


def test_nothing_opens_while_the_look_is_off(looked, opened):
    app, req, rec = looked
    o = rec["offers"][0]
    config.save_settings({"plugins": {"explicit": {"enabled": True, "settings": {"look": False}}}})
    assert _post(req, app, "offer_open", {"offer": o["id"]})[0] == 400 and opened == []
    code, d = _post(req, app, "offers", {"songs": [_window_song(2, "Rude Song")]})
    assert code == 200 and d == {"on": False, "songs": {}, "albums": [], "folders": {}, "official": [], "menu": []}


def test_the_offers_route_hide_route_and_check_again(looked, fake):
    app, req, rec = looked
    code, d = _post(req, app, "offers", {"songs": [_window_song(2, "Rude Song")], "folders": [rec["folder"]]})
    assert (
        code == 200 and d["on"] and d["songs"]["2"]["offers"][0]["store"] == "apple" and rec["folder"] in d["folders"]
    )
    code, _d = _post(req, app, "offers", {"songs": "x"})
    assert code == 400
    oid = d["songs"]["2"]["offers"][0]["id"]
    assert _post(req, app, "offer_hide", {"offer": oid})[1] == {"hidden": True}
    assert _post(req, app, "offer_hide", {})[0] == 400
    assert not _post(req, app, "offers", {"songs": [_window_song(2, "Rude Song")]})[1]["songs"]
    n = fake.count
    code, d = _post(req, app, "offer_check", {"folder": rec["folder"]})
    assert code == 200 and d == {"queued": True} and app.plugins.settle()
    assert next(iter(_records().values()))["checks"] == 2 and fake.count >= n
    assert _post(req, app, "offer_check", {"folder": str(Path(rec["folder"]).parent / "nope")})[0] == 400


def test_an_album_tile_in_cleanup_carries_its_offers(looked):
    app, req, rec = looked
    asked = _post(req, app, "ask", {"folder": rec["folder"], "album": ALBUM, "album_artist": ARTIST, "scan": False})
    assert asked[0] == 200
    tiles = json.loads(req("/api/plugin/explicit/flagged", headers={"X-Token": app.token})[2])["albums"]
    [tile] = [t for t in tiles if t["folder"] == rec["folder"]]
    assert tile["clean_on"] is True and tile["clean"]["any"] is True and tile["clean"]["offers"]


# ---- the window's script ---------------------------------------------------------------------------------------
UI = Path(__file__).resolve().parent.parent / "pomona" / "plugins" / "explicit_content" / "ui"


def test_the_window_script_calls_only_routes_that_exist_and_loads_before_the_song_column():
    from pomona.plugins.explicit_content import ExplicitContent

    names = {r.name for r in routes.ROUTES}
    called = set(re.findall(r'api\("plugin/explicit/(\w+)"', (UI / "offers.js").read_text(encoding="utf-8")))
    assert called == {"offers", "offer_open", "offer_hide", "offer_check"} and called <= names
    order = list(ExplicitContent.ui_scripts)
    assert order.index("ui/offers.js") < order.index("ui/songs.js")
    js = (UI / "offers.js").read_text(encoding="utf-8")
    assert (
        "data-xo-open" in js
        and "title=" in js
        and "ICONS.dollar" in js
        and "http" not in js.replace("https://www.w3.org", "")
    )
    songs = (UI / "songs.js").read_text(encoding="utf-8")
    assert "xoBtn" in songs and "xoWant" in songs and "xoSongFind" in (UI / "offers.js").read_text(encoding="utf-8")


def test_a_new_store_is_one_small_class_and_a_search_page_one_row(monkeypatch):
    class Other(store_pkg.SearchStore):
        id = "other"
        name = "Other Music"
        hosts = ("shop.example",)

        def link(self, artist, album, title):
            return "https://shop.example/s?" + store_pkg.query([artist, title or album, "clean"])

    monkeypatch.setattr(store_pkg, "all_stores", lambda: (apple.AppleStore(), Other()))
    assert [s.id for s in store_pkg.enabled({"menu_other": False})] == ["apple"]
    assert [s.id for s in store_pkg.enabled({}, "search")] == ["other"]
    assert store_pkg.by_id("other").host_ok(Other().link("A", "B", None))


# ---- albums imported before the feature --------------------------------------------------------------------------
@pytest.fixture
def old_album(api, fake, tmp_path, monkeypatch):
    """An album in the music folders that no import of this run noted: no record."""
    from pomona import localcopies

    app, _port, req = api
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")]}), encoding="utf-8")
    _explicit_album(fake)
    _clean_album(fake)
    folder = _album(tmp_path)
    cleancheck.TRIED.clear()
    cleancheck.LOOKING.clear()
    localcopies.forget()
    yield app, req, folder
    cleancheck.TRIED.clear()
    cleancheck.LOOKING.clear()
    localcopies.forget()


def test_an_album_with_no_record_gets_one_first_look_queued_once_when_the_window_asks(old_album):
    app, req, folder = old_album
    assert _records() == {}
    body = {"songs": [_window_song(2, "Rude Song"), _window_song(3, "Other Rude")]}
    assert _post(req, app, "offers", body)[0] == 200
    assert app.plugins.settle()
    [rec] = _records().values()
    assert rec["folder"] == str(folder) and rec["checks"] == 1 and rec["offers"]
    asked = offers.load()[rec["id"]]["checked"]
    code, d = _post(req, app, "offers", body)
    assert code == 200 and d["songs"] and app.plugins.settle()
    assert _records()[rec["id"]]["checked"] == asked and _records()[rec["id"]]["checks"] == 1  # no second look


def test_the_window_is_told_to_ask_again_while_a_first_look_runs(old_album, monkeypatch):
    """The $ of an album opened for the first time shows up once its first look ends, without opening it again (owner,
    17 Dec 2026: none showed on the album he had just opened)."""
    app, req, _folder = old_album
    gate = threading.Event()
    real = cleancheck._run
    monkeypatch.setattr(cleancheck, "_run", lambda *a, **k: gate.wait(10) and real(*a, **k))
    body = {"songs": [_window_song(2, "Rude Song")]}
    code, d = _post(req, app, "offers", body)
    assert code == 200 and d["looking"] is True and d["songs"] == {}
    gate.set()
    assert app.plugins.settle()
    code, d = _post(req, app, "offers", body)
    assert code == 200 and d["looking"] is False and d["songs"]
    assert not cleancheck.LOOKING


def test_an_album_whose_folder_is_not_found_is_not_searched_for_again(old_album, monkeypatch):
    app, req, _folder = old_album
    searched = []
    from pomona.plugins.runtime import Host

    monkeypatch.setattr(Host, "local_album", lambda self, album, artist: searched.append(album) or None)
    body = {"songs": [{**_window_song(2, "Rude Song"), "album": "Not Here"}]}
    for _ in range(3):
        assert _post(req, app, "offers", body)[0] == 200
        assert app.plugins.settle()
    assert searched == ["Not Here"] and _records() == {}


def test_nothing_is_looked_up_for_an_old_album_while_the_look_is_off(old_album, fake):
    app, req, _folder = old_album
    config.save_settings({"plugins": {"explicit": {"enabled": True, "settings": {"look": False}}}})
    assert _post(req, app, "offers", {"songs": [_window_song(2, "Rude Song")]})[0] == 200
    assert app.plugins.settle() and fake.count == 0 and _records() == {} and not cleancheck.TRIED


def test_the_menus_check_the_stores_now_finds_the_album_by_its_name(old_album):
    app, req, folder = old_album
    code, d = _post(req, app, "offer_check", {"album": ALBUM, "album_artist": ARTIST})
    assert code == 200 and d == {"queued": True} and app.plugins.settle()
    [rec] = _records().values()
    assert rec["folder"] == str(folder) and rec["offers"]
    assert _post(req, app, "offer_check", {"album": "Nowhere", "album_artist": ARTIST})[0] == 400
    js = (UI / "offers.js").read_text(encoding="utf-8")
    assert "Check the stores now" in js and "data-xo-now" in js
