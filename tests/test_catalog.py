"""The Apple catalogue lookup (catalog.py): title and album keys, track matching, the album and track-by-track
lookups, the disk cache, the rate limiter and every way the network can fail.

Responses come from tests/fixtures/catalog/*.json, shaped like the public iTunes Search API's, with made-up
artists, albums and songs. urlopen is replaced for each test, and the rate limiter's clock is a fake one, so
nothing is sent and nothing sleeps."""

import os
import urllib.error

import pytest

from helpers_logic import FakeClock, FakeHTTP, fixture_json, http_error, itunes_router
from pomona.core import catalog, pacing


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(catalog, "time", c)
    monkeypatch.setattr(catalog, "_spacing", pacing.Spacing(catalog.MIN_GAP, clock=c.time, sleep=c.sleep))
    return c


@pytest.fixture
def itunes(monkeypatch, clock):
    """Point the catalogue at a fixture: itunes("album_explicit_only.json") -> the FakeHTTP recording the calls."""

    def use(name=None, answer=None):
        fake = FakeHTTP(answer or itunes_router(fixture_json("catalog", name)))
        monkeypatch.setattr(catalog.urllib.request, "urlopen", fake)
        return fake

    return use


def L(n, title, duration=None, artist="Example Artist"):
    return {"n": n, "title": title, "artist": artist, "duration": duration}


# ---- keys and house style --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, key",
    [
        ("First Song", "first song"),
        ("First Song EXPLICIT", "first song"),
        ("First Song CLEAN ", "first song"),
        ("First Song (feat. Guest Star)", "first song"),
        ("First Song [ft. Guest]", "first song"),
        ("First Song (with Guest)", "first song"),
        ("First Song featuring Guest Star", "first song"),
        ("Don’t Stop", "don t stop"),  # noqa: RUF001 - a curly apostrophe, as Apple writes one
        ("Don't Stop!", "don t stop"),
        ("ＦＵＬＬ　ＷＩＤＴＨ", "full width"),  # noqa: RUF001 - full-width letters fold to plain ones
        ("Clean", "clean"),  # a song called Clean keeps its name
        ("", ""),
        (None, ""),
    ],
)
def test_title_key(raw, key):
    assert catalog.title_key(raw) == key


@pytest.mark.parametrize(
    "raw, key",
    [
        ("Album One", "album one"),
        ("Album One (Deluxe Edition)", "album one"),
        ("Album One [Remastered 2020]", "album one"),
        ("Album One (10th Anniversary Expanded)", "album one"),
        ("Album One (Explicit)", "album one"),
        ("Night Drive - Single", "night drive"),
        ("Night Drive - EP", "night drive"),
        ("Album One (Live)", "album one live"),  # not an edition word: kept
        ("", ""),
        (None, ""),
    ],
)
def test_album_key(raw, key):
    assert catalog.album_key(raw) == key


@pytest.mark.parametrize(
    "apple, house",
    [
        ("Second Song [feat. Guest Star]", "Second Song (feat. Guest Star)"),
        ("Second Song [with Guest]", "Second Song (with Guest)"),
        ("Second Song (feat. Guest Star)", "Second Song (feat. Guest Star)"),
        ("Don’t “Stop” ‘Now’", "Don't \"Stop\" 'Now'"),  # noqa: RUF001 - curly quotes become straight ones
        ("Song [Live]", "Song [Live]"),
    ],
)
def test_house_title(apple, house):
    assert catalog.house_title(apple) == house


@pytest.mark.parametrize(
    "local, apple, ok",
    [
        ("Example Artist", "Example Artist", True),
        ("example artist", "EXAMPLE ARTIST", True),
        ("Example Artist", "Example Artist & Guest Star", True),  # one name inside the other
        ("Example Artist & Guest Star", "Example Artist", True),
        ("Example Artist", "Somebody Else", False),
        ("", "Example Artist", False),
        ("Example Artist", "", False),
    ],
)
def test_artist_ok(local, apple, ok):
    assert catalog.artist_ok(local, apple) is ok


def test_guests_are_read_from_the_credit():
    assert catalog._guests("Song (feat. Guest Star & Other One)") == {"guest star", "other one"}
    assert catalog._guests("Song [with A, B and C x D]") == {"a", "b", "c", "d"}
    assert catalog._guests("Song") == set() and catalog._guests(None) == set()


# ---- track matching --------------------------------------------------------------------------------------------


def A(n, name, ms, disc=1):
    return {"trackNumber": n, "trackName": name, "trackTimeMillis": ms, "discNumber": disc}


def test_match_by_title_and_length_wherever_numbered():
    apple = [A(1, "Intro", 60000), A(2, "First Song", 200000), A(3, "Second Song", 180000)]
    m = catalog.match_tracks([L(1, "First Song", 200.4), L(2, "Second Song", 181)], apple)
    assert {n: a["trackName"] for n, a in m.items()} == {1: "First Song", 2: "Second Song"}


def test_each_apple_track_is_matched_once_best_score_first():
    apple = [A(1, "Song", 200000), A(2, "Song", 300000)]
    m = catalog.match_tracks([L(1, "Song", 300), L(2, "Song", 200)], apple)
    assert m[1]["trackNumber"] == 2 and m[2]["trackNumber"] == 1


def test_a_loose_title_needs_the_length_or_the_number():
    apple = [A(1, "Completely Other Words", 200000)]
    assert catalog.match_tracks([L(1, "Totally Other Wording", 200)], apple)  # same slot, same length
    assert not catalog.match_tracks([L(2, "Totally Other Wording", 400)], apple)  # nothing agrees
    assert not catalog.match_tracks([L(1, "Zzz", 200)], apple)  # title too far off


def test_without_a_local_length_the_title_must_be_close():
    apple = [A(1, "First Song", 200000)]
    assert catalog.match_tracks([L(1, "First Song")], apple)
    assert not catalog.match_tracks([L(1, "First Sing Along")], apple)


def test_track_numbers_dont_count_on_a_multi_disc_album():
    apple = [A(1, "Alpha", 100000, 1), A(1, "Omega", 100000, 2)]
    m = catalog.match_tracks([L(1, "Omega", 100)], apple)
    assert m[1]["trackName"] == "Omega"


def test_a_credited_guest_breaks_a_tie():
    apple = [A(1, "Song (feat. Nobody)", 200000), A(2, "Song (feat. Guest Star)", 200000)]
    m = catalog.match_tracks([L(5, "Song", 200, artist="Example Artist; Guest Star")], apple)
    assert m[5]["trackNumber"] == 2


# ---- lookup_album ----------------------------------------------------------------------------------------------


def test_album_with_one_explicit_edition(tmp_path, itunes):
    http = itunes("album_explicit_only.json")
    local = [L(1, "First Song", 200.4), L(2, "Second Song", 181, "Example Artist; Guest Star"), L(3, "Don't Stop", 239)]
    r = catalog.lookup_album("Example Artist", "Album One", local, tmp_path)
    assert r["ok"] and r["reason"] is None
    assert r["collection"] == {
        "id": 1001,
        "name": "Album One",
        "artist": "Example Artist",
        "genre": "Pop",
        "year": "2023",
        "explicitness": "explicit",
        "songs": 4,
        "url": "https://example.com/album/1001",
        "artwork600": "https://example.com/art/1001/600x600bb.jpg",
    }
    assert r["editions"] == {"explicit": True, "clean": False}
    assert {n: t["title"] for n, t in r["tracks"].items()} == {
        1: "First Song",
        2: "Second Song (feat. Guest Star)",
        3: "Don't Stop",
    }
    assert r["tracks"][2]["apple_title"] == "Second Song [feat. Guest Star]"
    assert sorted(n for n, t in r["tracks"].items() if t["explicit_original"]) == [1, 3]
    assert r["tracks"][2] == {
        "apple_number": 2,
        "apple_title": "Second Song [feat. Guest Star]",
        "title": "Second Song (feat. Guest Star)",
        "explicit": "notExplicit",
        "explicit_original": False,
        "duration": 180.5,
    }
    assert r["unmatched"] == [] and r["missing"] == ["04. Bonus Song"]
    q = http.queries()
    assert [x.get("entity") for x in q] == ["album", "album", "song"]  # search, the artist's albums, the songs
    assert all(x["country"] == "us" for x in q)


def test_search_hides_the_explicit_edition_but_the_artist_list_has_it(tmp_path, itunes):
    itunes("album_two_editions.json")
    local = [L(1, "Opening", 190), L(2, "Middle Part", 210), L(3, "Closing Time", 230)]
    r = catalog.lookup_album("Example Duo", "Album Two", local, tmp_path)
    assert r["ok"] and r["collection"]["id"] == 2001 and r["collection"]["explicitness"] == "explicit"
    assert r["editions"] == {"explicit": True, "clean": True}
    assert r["tracks"][1]["explicit"] == "explicit" and r["tracks"][2]["explicit"] == "notExplicit"


def test_a_clean_folder_still_finds_both_editions(tmp_path, itunes):
    """Only the clean edition's tracks are listed as 'cleaned', but the album is known in both editions."""
    http = itunes("album_two_editions.json")
    local = [L(1, "Opening CLEAN", 190), L(2, "Middle Part", 210), L(3, "Closing Time CLEAN", 230)]
    r = catalog.lookup_album("Example Duo", "Album Two (Clean)", local, tmp_path)
    assert r["ok"] and r["editions"] == {"explicit": True, "clean": True}
    assert http.queries()[0]["term"] == "Example Duo album two"


def test_a_deluxe_folder_finds_the_album(tmp_path, itunes):
    itunes("album_explicit_only.json")
    local = [L(1, "First Song", 200), L(2, "Second Song", 180), L(3, "Don't Stop", 240), L(4, "Bonus Song", 150)]
    r = catalog.lookup_album("Example Artist", "Album One (Deluxe Edition)", local, tmp_path)
    assert r["ok"] and r["missing"] == [] and len(r["tracks"]) == 4


def test_multi_disc_album_found_by_the_album_only_search(tmp_path, itunes):
    http = itunes("album_multi_disc.json")
    local = [L(1, "Side A Start", 181), L(2, "Side A End", 202), L(3, "Side B Start", 223), L(4, "Side B End", 244)]
    r = catalog.lookup_album("Example Band", "Album Three", local, tmp_path, country="gb")
    assert r["ok"] and {n: t["apple_number"] for n, t in r["tracks"].items()} == {1: 1, 2: 2, 3: 1, 4: 2}
    assert r["collection"]["year"] == "2021" and r["collection"]["genre"] == "Rock"
    assert [x.get("term") for x in http.queries()[:2]] == ["Example Band album three", "Album Three"]
    assert all(x["country"] == "gb" for x in http.queries())


def test_some_tracks_unmatched_are_listed(tmp_path, itunes):
    itunes("album_explicit_only.json")
    local = [L(1, "First Song", 200), L(2, "Second Song", 181), L(3, "Don't Stop", 240), L(9, "Hidden Extra Thing", 30)]
    r = catalog.lookup_album("Example Artist", "Album One", local, tmp_path)
    assert r["ok"] and r["unmatched"] == [9] and r["missing"] == ["04. Bonus Song"]


@pytest.mark.parametrize(
    "artist, album, reason",
    [
        ("Nobody Here", "Album Four", "album not found in Apple's catalogue"),
        ("Example Singer", "Album Four", "no catalogue album close enough to the album name"),
        ("Somebody Else", "Album Four", "only 0 of 3 tracks matched the closest catalogue album (Album Four)"),
    ],
)
def test_no_usable_album(tmp_path, itunes, artist, album, reason):
    itunes("album_near_misses.json")
    local = [L(1, "Mine One", 900), L(2, "Mine Two", 950), L(3, "Mine Three", 999)]
    r = catalog.lookup_album(artist, album, local, tmp_path)
    assert r == {"ok": False, "reason": reason}


@pytest.mark.parametrize(
    "error, shown",
    [
        (urllib.error.URLError("no route to host"), "URLError"),
        (OSError("network is unreachable"), "OSError"),
        (TimeoutError("timed out"), "TimeoutError"),
        (ConnectionResetError("reset by peer"), "ConnectionResetError"),
        (ValueError("bad JSON"), "ValueError"),
    ],
)
def test_network_trouble_is_a_result_not_an_exception(tmp_path, itunes, error, shown):
    itunes(answer=lambda url: error)
    r = catalog.lookup_album("Example Artist", "Album One", [L(1, "First Song", 200)], tmp_path)
    assert r["ok"] is False and r["reason"].startswith(f"catalogue lookup unavailable ({shown}")


def test_a_server_error_is_not_retried(tmp_path, itunes, clock):
    http = itunes(answer=lambda url: http_error(url, 500))
    r = catalog.lookup_album("Example Artist", "Album One", [L(1, "First Song", 200)], tmp_path)
    assert "HTTPError" in r["reason"] and len(http.calls) == 1 and clock.sleeps == []


def test_malformed_json_is_unavailable_not_a_crash(tmp_path, itunes):
    itunes(answer=lambda url: b"<html>not json</html>")
    r = catalog.lookup_album("Example Artist", "Album One", [L(1, "First Song", 200)], tmp_path)
    assert r["ok"] is False and "JSONDecodeError" in r["reason"]


# ---- lookup_tracks (download batches) --------------------------------------------------------------------------


def test_track_by_track_lookup(tmp_path, itunes):
    http = itunes("tracks_batch.json")
    local = [
        L(1, "First Song", 200, "Example Artist; Guest Star"),
        L(2, "Night Drive EXPLICIT", 290, "Second Act x Other"),
        L(3, "Morning (feat. Someone)", None, "Third Act feat. Someone"),
        L(4, "Unknown Thing", 100, "Fourth Act"),
    ]
    r = catalog.lookup_tracks(local, tmp_path)
    assert r["ok"] and r["mode"] == "tracks" and r["unmatched"] == [2, 4]
    one, three = r["tracks"][1], r["tracks"][3]
    assert one["explicit"] == "explicit" and one["explicit_original"] and one["both_editions"]  # explicit and cleaned
    assert one["album"] == "Single One" and one["artwork600"] == "https://example.com/art/5001/600x600bb.jpg"
    assert three["title"] == "Morning (feat. Someone)" and three["explicit"] == "explicit" and three["both_editions"]
    assert three["genre"] == "K-Pop"
    assert [q["term"] for q in http.queries()] == [
        "Example Artist first song",
        "Second Act night drive",
        "Third Act morning",
        "Fourth Act unknown thing",
    ]


def test_track_lookup_with_nothing_found(tmp_path, itunes):
    itunes("tracks_batch.json")
    r = catalog.lookup_tracks([L(1, "Unknown Thing", 100, "Fourth Act")], tmp_path)
    assert r == {
        "ok": False,
        "reason": "no tracks found in Apple's catalogue",
        "mode": "tracks",
        "tracks": {},
        "unmatched": [1],
    }


def test_track_lookup_offline(tmp_path, itunes):
    itunes(answer=lambda url: urllib.error.URLError("offline"))
    r = catalog.lookup_tracks([L(1, "First Song", 200)], tmp_path)
    assert r["ok"] is False and r["reason"].startswith("catalogue lookup unavailable (URLError")


# ---- get_json: cache, rate limit, retries ----------------------------------------------------------------------


def test_responses_are_cached_on_disk(tmp_path, itunes):
    http = itunes("album_explicit_only.json")
    local = [L(1, "First Song", 200), L(2, "Second Song", 181), L(3, "Don't Stop", 240)]
    first = catalog.lookup_album("Example Artist", "Album One", local, tmp_path / "cache")
    n = len(http.calls)
    assert catalog.lookup_album("Example Artist", "Album One", local, tmp_path / "cache") == first
    assert len(http.calls) == n and len(list((tmp_path / "cache").glob("*.json"))) == n


def test_a_stale_cache_entry_is_fetched_again(tmp_path, itunes, clock):
    http = itunes(answer=lambda url: {"results": [{"n": len(http.calls)}]})
    url = catalog.API + "/search?term=x"
    assert catalog.get_json(url, tmp_path) == {"results": [{"n": 1}]}
    f = next(tmp_path.glob("*.json"))
    old = clock.time() - 31 * 86400
    os.utime(f, (old, old))
    assert catalog.get_json(url, tmp_path) == {"results": [{"n": 2}]}
    assert catalog.get_json(url, tmp_path, max_age_days=30) == {"results": [{"n": 2}]} and len(http.calls) == 2


def test_requests_are_spaced_and_identify_the_app(tmp_path, monkeypatch, clock):
    seen = []

    def fake(req, timeout=None):
        seen.append((req.get_header("User-agent"), timeout, clock.time()))
        return FakeHTTP(lambda u: {"results": []})(req, timeout)

    monkeypatch.setattr(catalog.urllib.request, "urlopen", fake)
    for i in range(3):
        catalog.get_json(f"{catalog.API}/search?term={i}", tmp_path)
    assert [s[0] for s in seen] == [catalog.UA] * 3 and [s[1] for s in seen] == [12] * 3
    assert clock.sleeps == [catalog.MIN_GAP, catalog.MIN_GAP]  # the first request goes at once
    assert round(seen[2][2] - seen[1][2], 3) >= catalog.MIN_GAP


def test_no_wait_after_a_long_enough_pause(tmp_path, itunes, clock):
    itunes(answer=lambda url: {"results": []})
    catalog.get_json(catalog.API + "/a", tmp_path)
    clock.advance(10)
    catalog.get_json(catalog.API + "/b", tmp_path)
    assert clock.sleeps == []


@pytest.mark.parametrize("code", [403, 429, 503])
def test_a_rate_limit_answer_backs_off_and_retries(tmp_path, itunes, clock, code):
    answers = [http_error("u", code), http_error("u", code), {"results": ["ok"]}]
    http = itunes(answer=lambda url: answers.pop(0))
    assert catalog.get_json(catalog.API + "/search?term=x", tmp_path) == {"results": ["ok"]}
    assert len(http.calls) == 3
    assert [s for s in clock.sleeps if s != catalog.MIN_GAP] == [5, 15]


def test_gives_up_after_the_last_back_off(tmp_path, itunes, clock):
    http = itunes(answer=lambda url: http_error(url, 429))
    with pytest.raises(urllib.error.HTTPError):
        catalog.get_json(catalog.API + "/search?term=x", tmp_path)
    assert len(http.calls) == len(catalog.RETRY_WAITS) + 1
    assert [s for s in clock.sleeps if s != catalog.MIN_GAP] == list(catalog.RETRY_WAITS)
    assert not list(tmp_path.glob("*.json"))  # a failure is never cached


def test_not_found_is_raised_at_once(tmp_path, itunes, clock):
    http = itunes(answer=lambda url: None)
    with pytest.raises(urllib.error.HTTPError):
        catalog.get_json(catalog.API + "/lookup?id=1", tmp_path)
    assert len(http.calls) == 1
