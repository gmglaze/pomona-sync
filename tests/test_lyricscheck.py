"""The lyrics-first explicit screen (lyricscheck.py): the word counts, the lrclib lookups (get, then search, then a
shorter title), the cache, the rate limit and failures, and that the lyrics themselves are never returned or cached.

Responses come from tests/fixtures/lyrics/*.json, shaped like lrclib's, with made-up songs and lines."""

import json
import os
import urllib.error
import urllib.parse

import pytest

from helpers_logic import FakeClock, FakeHTTP, fixture_json, http_error
from pomona.core import pacing
from pomona.plugins.explicit_content import lyricscheck


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(lyricscheck, "time", c)
    monkeypatch.setattr(lyricscheck, "_spacing", pacing.Spacing(1.0, clock=c.time, sleep=c.sleep))
    return c


@pytest.fixture
def lrclib(monkeypatch, clock):
    """lrclib(get=..., search=...): each is a dict track_name -> response, or a function of the query."""

    def use(get=None, search=None, error=None):
        def answer(url):
            if error is not None:
                return error
            u = urllib.parse.urlparse(url)
            q = dict(urllib.parse.parse_qsl(u.query))
            table = get if u.path.endswith("/get") else search
            if callable(table):
                return table(q)
            return (table or {}).get(q["track_name"])

        fake = FakeHTTP(answer)
        monkeypatch.setattr(lyricscheck.urllib.request, "urlopen", fake)
        return fake

    return use


def _paths(http):
    return [urllib.parse.urlparse(u).path.rsplit("/", 1)[-1] for u in http.calls]


# ---- scan ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, strong, mild, labels",
    [
        ("", 0, 0, []),
        (None, 0, 0, []),
        ("a quiet made-up line", 0, 0, []),
        ("shit happens, SHIT", 2, 0, ["s-word"]),
        ("bullshit and sh1t", 2, 0, ["s-word"]),
        ("what the hell, damn it, goddamn", 0, 3, ["damn", "hell"]),
        ("shell, hello, Hellas", 0, 0, []),  # hell only as a word
        ("class, assassin, bass", 0, 0, []),  # ass only as a word
        ("Scunthorpe and Dickens and a cocktail", 0, 0, []),  # no word inside another word
        ("shoes and heroes", 0, 0, []),
        ("hoes", 1, 0, ["whore"]),
        ("bitches and a dick", 2, 0, ["b-word", "d-word"]),
        ("pissed off", 0, 1, ["piss"]),
        ("씨발 그리고 존나", 1, 1, ["ko-mild", "ko-strong"]),
    ],
)
def test_scan_counts_words_not_letters(text, strong, mild, labels):
    assert lyricscheck.scan(text) == {"strong": strong, "mild": mild, "labels": labels, "lang": None}


@pytest.mark.parametrize(
    "title, short",
    [
        ("First Song", "First Song"),
        ("First Song EXPLICIT", "First Song"),
        ("First Song CLEAN", "First Song"),
        ("First Song (feat. Guest Star)", "First Song"),
        ("First Song [ft. Guest] EXPLICIT", "First Song"),
        ("First Song (Live Version)", "First Song (Live Version)"),
        ("", ""),
        (None, ""),
    ],
)
def test_short_title(title, short):
    assert lyricscheck._short(title) == short


# ---- check -----------------------------------------------------------------------------------------------------


def test_found_by_get_counts_words_and_never_keeps_the_lyrics(tmp_path, lrclib):
    hit = fixture_json("lyrics", "get_strong.json")
    http = lrclib(get={"First Song": hit})
    r = lyricscheck.check("Example Artist", "First Song (feat. Guest) EXPLICIT", "Album One", 200.4, tmp_path)
    assert r == {
        "found": True,
        "instrumental": False,
        "strong": 2,
        "mild": 2,
        "labels": ["damn", "hell", "s-word"],
        "lang": "en",
        "match": {"id": 9001, "track": "First Song", "album": "Album One", "duration": 200.0},
        "v": lyricscheck.RESULT_VERSION,
    }
    assert http.queries() == [
        {"artist_name": "Example Artist", "track_name": "First Song", "album_name": "Album One", "duration": "200"}
    ]
    cached = next(tmp_path.glob("lyr_*.json")).read_text(encoding="utf-8")
    for line in hit["plainLyrics"].split("\n"):
        assert line not in cached and line not in json.dumps(r)
    assert json.loads(cached) == r


def test_get_miss_falls_back_to_search_and_picks_the_closest_length(tmp_path, lrclib):
    http = lrclib(get={}, search={"Second Song": fixture_json("lyrics", "search_rows.json")})
    r = lyricscheck.check("Example Artist", "Second Song", "", 181.0, tmp_path)
    assert r["found"] and r["match"]["id"] == 9013 and (r["strong"], r["mild"]) == (0, 1)
    assert _paths(http) == ["get", "search"]
    assert "album_name" not in http.queries()[0]  # no album: not sent


def test_search_rows_too_far_off_in_length_are_not_a_match(tmp_path, lrclib):
    rows = fixture_json("lyrics", "search_rows.json")
    lrclib(get={}, search={"Second Song": rows})
    r = lyricscheck.check("Example Artist", "Second Song", "", 240.0, tmp_path)
    assert r["found"] is False and r["match"] is None


def test_without_a_length_every_search_row_counts(tmp_path, lrclib):
    http = lrclib(get={}, search={"Second Song": fixture_json("lyrics", "search_rows.json")})
    r = lyricscheck.check("Example Artist", "Second Song", "", None, tmp_path)
    assert r["found"] and r["match"]["id"] == 9012  # closest to 0 among rows with lyrics
    assert "duration" not in http.queries()[0]


def test_a_shorter_title_is_tried_when_the_full_one_is_unknown(tmp_path, lrclib):
    http = lrclib(get={"Second Song": None}, search={"Second Song": fixture_json("lyrics", "search_rows.json")})
    r = lyricscheck.check("Example Artist", "Second Song (Live Version)", "Live Album", 182, tmp_path)
    assert r["found"] and r["match"]["id"] == 9013
    assert [(p, q["track_name"]) for p, q in zip(_paths(http), http.queries(), strict=True)] == [
        ("get", "Second Song (Live Version)"),
        ("search", "Second Song (Live Version)"),
        ("get", "Second Song"),
        ("search", "Second Song"),
    ]


def test_instrumental(tmp_path, lrclib):
    lrclib(get={"Interlude": fixture_json("lyrics", "get_instrumental.json")})
    r = lyricscheck.check("Example Artist", "Interlude", "Album One", 61, tmp_path)
    assert r["found"] and r["instrumental"] and (r["strong"], r["mild"], r["labels"]) == (0, 0, [])


def test_not_found_is_cached(tmp_path, lrclib):
    http = lrclib(get={}, search={})
    assert lyricscheck.check("Example Artist", "Unknown Song", "", 100, tmp_path)["found"] is False
    assert lyricscheck.check("Example Artist", "unknown song", "", 100.3, tmp_path)["found"] is False  # same key
    assert len(http.calls) == 2


def test_a_cache_entry_older_than_30_days_is_looked_up_again(tmp_path, lrclib, clock):
    http = lrclib(get={}, search={})
    lyricscheck.check("Example Artist", "Unknown Song", "", 100, tmp_path)
    f = next(tmp_path.glob("lyr_*.json"))
    old = clock.time() - 31 * 86400
    os.utime(f, (old, old))
    lyricscheck.check("Example Artist", "Unknown Song", "", 100, tmp_path)
    assert len(http.calls) == 4


@pytest.mark.parametrize(
    "error, shown",
    [
        (urllib.error.URLError("offline"), "URLError"),
        (TimeoutError("timed out"), "TimeoutError"),
        (http_error("u", 500), "HTTPError"),
        (http_error("u", 429), "HTTPError"),
    ],
)
def test_a_failed_lookup_says_so_and_is_not_cached(tmp_path, lrclib, error, shown):
    http = lrclib(error=error)
    r = lyricscheck.check("Example Artist", "First Song", "Album One", 200, tmp_path)
    assert r["found"] is False and r["error"].startswith(shown)
    assert not list(tmp_path.glob("lyr_*.json"))
    lyricscheck.check("Example Artist", "First Song", "Album One", 200, tmp_path)
    assert len(http.calls) == 2  # retried next time


def test_requests_are_a_second_apart(tmp_path, lrclib, clock):
    lrclib(get={}, search={})
    lyricscheck.check("Example Artist", "Unknown Song", "", 100, tmp_path)
    assert clock.sleeps == [1.0]  # get, then search a second later
    clock.advance(5)
    lyricscheck.check("Example Artist", "Another Song", "", 100, tmp_path)
    assert clock.sleeps == [1.0, 1.0]


def test_get_answers_none_for_not_found_and_raises_otherwise(lrclib):
    lrclib(get=lambda q: None)
    assert lyricscheck._get(lyricscheck.API + "/get?track_name=x") is None
    lrclib(error=http_error("u", 503))
    with pytest.raises(urllib.error.HTTPError):
        lyricscheck._get(lyricscheck.API + "/get?track_name=x")
