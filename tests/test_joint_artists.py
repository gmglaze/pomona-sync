"""Joint albums (26 Dec 2026): two credits of the same artists match however they are joined, an album Apple's
searches don't have yet is found on the album list of one of its artists, its lyrics are looked up under one artist
too, and a lyrics result that found nothing is kept for days, not weeks. Made-up catalogue answers."""

import json
import os
import time
from urllib.parse import parse_qs, urlparse

import pytest

from pomona.core import catalog
from pomona.plugins.explicit_content import lyricscheck
from test_catalog_steps import album, song

ALBUM = "CODE NOIR"
TITLES = [f"Piste {i}" for i in range(1, 11)]


def local(artist):
    return [{"n": i, "title": t, "artist": artist, "duration": 1.5} for i, t in enumerate(TITLES, 1)]


@pytest.mark.parametrize(
    "credit, parts",
    [
        ("Gazo Et Freeze Corleone", ["Gazo", "Freeze Corleone"]),
        ("Gazo & Freeze Corleone", ["Gazo", "Freeze Corleone"]),
        ("Uno y Dos e Tres und Vier", ["Uno", "Dos", "Tres", "Vier"]),
        ("E-40", ["E-40"]),
        ("Y&T", ["Y&T"]),
        ("Et Cetera", ["Et Cetera"]),
        ("Earth, Wind & Fire", ["Earth", "Wind", "Fire"]),
        ("", []),
    ],
)
def test_the_artists_of_a_credit(credit, parts):
    assert catalog.artists_of(credit) == parts


def test_the_same_artists_however_they_are_joined():
    assert catalog.same_artists("Gazo Et Freeze Corleone", "Gazo & Freeze Corleone")
    assert catalog.same_artists("Freeze Corleone, Gazo", "Gazo Et Freeze Corleone")
    for name in ("E-40", "Y&T", "Earth, Wind & Fire", "Florence And The Machine"):
        assert catalog.same_artists(name, name)
    assert not catalog.same_artists("Gazo Et Freeze Corleone", "Someone Else")
    assert not catalog.same_artists("", "")


class Apple:
    """get_json: every search for albums and songs is empty; the artists "Gazo" and "Freeze Corleone" exist, and the
    first one's album list holds the joint album and a solo album of the same name."""

    def __init__(self, joint=True, solo=True):
        self.urls: list[str] = []
        listed = []
        if solo:
            listed.append(album(6, ALBUM, artist="Gazo", artist_id=1, tracks=10, explicitness="notExplicit"))
        if joint:
            listed.append(album(7, ALBUM, artist="Gazo & Freeze Corleone", artist_id=1, tracks=10))
        self.listed = listed
        self.songs = [album(7, ALBUM, artist="Gazo & Freeze Corleone", artist_id=1, tracks=10)] + [
            song(i, t, "explicit") for i, t in enumerate(TITLES, 1)
        ]

    def __call__(self, url, cache_dir, max_age_days=30):
        self.urls.append(url)
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.endswith("/search"):
            if q["entity"] == "musicArtist" and q["term"] in ("Gazo", "Freeze Corleone"):
                return {"results": [{"artistId": 1 if q["term"] == "Gazo" else 2, "artistName": q["term"]}]}
            return {"results": []}
        if q["entity"] == "album":
            return {"results": self.listed if q["id"] == "1" else []}
        return {"results": self.songs if q["id"] == "7" else []}


@pytest.mark.parametrize("credit", ["Gazo Et Freeze Corleone", "Gazo & Freeze Corleone"])
def test_a_joint_album_the_searches_dont_have_is_found_on_one_artists_list(monkeypatch, tmp_path, credit):
    apple = Apple()
    monkeypatch.setattr(catalog, "get_json", apple)
    res = catalog.lookup_album(credit, ALBUM, local(credit), tmp_path)
    assert res["ok"] and res["found_by"] == "joint artists" and res["collection"]["id"] == 7
    assert len(res["tracks"]) == 10 and all(t["explicit"] == "explicit" for t in res["tracks"].values())
    lists = [u for u in apple.urls if "/lookup?id=1&entity=album" in u]
    assert len(lists) == 1  # a list read once


def test_a_solo_album_of_the_same_name_by_one_of_them_isnt_taken(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog, "get_json", Apple(joint=False))
    res = catalog.lookup_album("Gazo Et Freeze Corleone", ALBUM, local("Gazo"), tmp_path)
    assert not res["ok"] and res["reason"] == "album not found in Apple's catalogue"


def test_an_album_found_by_an_earlier_route_asks_as_before(monkeypatch, tmp_path):
    asked = []

    def get_json(url, cache_dir):
        asked.append(urlparse(url).path + "?" + urlparse(url).query.split("&")[0])
        q = parse_qs(urlparse(url).query)
        found = album(5, ALBUM, artist="Gazo & Freeze Corleone", artist_id=1, tracks=10)
        if q["entity"][0] == "song":
            return {"results": [found, *(song(i, t) for i, t in enumerate(TITLES, 1))]}
        return {"results": [found]}

    monkeypatch.setattr(catalog, "get_json", get_json)
    res = catalog.lookup_album("Gazo Et Freeze Corleone", ALBUM, local("Gazo"), tmp_path)
    assert res["found_by"] == "album search" and len(asked) == 3  # the search, the artist's list, the songs


def test_fresh_answers_are_asked_from_the_start(monkeypatch, tmp_path):
    ages = []

    def get_json(url, cache_dir, max_age_days=30):
        ages.append(max_age_days)
        return {"results": []}

    monkeypatch.setattr(catalog, "get_json", get_json)
    catalog.lookup_album("Example Artist", "Album One", local("Example Artist"), tmp_path, fresh=True)
    assert ages and set(ages) == {0}


# ---- lyrics ---------------------------------------------------------------------------------------------------------
def lrclib(monkeypatch, under):
    """_get for lrclib: the song is posted under the artist `under` alone. Returns the artists asked for."""
    asked = []

    def get(url, timeout=12):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        asked.append(q["artist_name"])
        if q["artist_name"] != under:
            return [] if "/search" in url else None
        return {"plainLyrics": "mot mot", "trackName": q["track_name"], "duration": 1.5}

    monkeypatch.setattr(lyricscheck, "_get", get)
    return asked


@pytest.mark.parametrize("under", ["Gazo", "Freeze Corleone"])
def test_lyrics_under_one_artist_of_a_joint_credit_are_found(monkeypatch, tmp_path, under):
    asked = lrclib(monkeypatch, under)
    assert lyricscheck.check("Gazo Et Freeze Corleone", "Piste 1", None, 1.5, tmp_path)["found"]
    assert asked[0] == "Gazo Et Freeze Corleone" and asked[-1] == under
    assert lyricscheck.lines("Gazo Et Freeze Corleone", "Piste 1", None, 1.5)["found"]


def test_a_single_artist_is_asked_as_before_and_a_third_artist_never(monkeypatch, tmp_path):
    asked = lrclib(monkeypatch, "Nobody")
    lyricscheck.check("Gazo", "Piste 1", None, 1.5, tmp_path)
    assert asked == ["Gazo", "Gazo"]  # exact, then search
    asked.clear()
    lyricscheck.check("Un & Deux & Trois", "Piste 1", None, 1.5, tmp_path)
    assert "Trois" not in asked and "Deux" in asked


def _age(folder, days):
    for f in folder.glob("lyr_*.json"):
        then = time.time() - days * 86400
        os.utime(f, (then, then))


def test_nothing_found_is_asked_again_after_three_days_and_fresh_asks_anyway(monkeypatch, tmp_path):
    asked = lrclib(monkeypatch, "Gazo")
    lyricscheck.check("Nobody", "Piste 1", None, 1.5, tmp_path)
    lyricscheck.check("Gazo", "Piste 2", None, 1.5, tmp_path)
    _age(tmp_path, 2)
    asked.clear()
    lyricscheck.check("Nobody", "Piste 1", None, 1.5, tmp_path)
    assert asked == []
    _age(tmp_path, 4)
    assert lyricscheck.cached("Nobody", "Piste 1", 1.5, tmp_path) is None
    assert lyricscheck.cached("Gazo", "Piste 2", 1.5, tmp_path)["found"]  # found ones are kept 30 days
    lyricscheck.check("Nobody", "Piste 1", None, 1.5, tmp_path)
    assert asked == ["Nobody", "Nobody"]
    asked.clear()
    lyricscheck.check("Gazo", "Piste 2", None, 1.5, tmp_path, fresh=True)
    assert asked == ["Gazo"]
    assert json.loads(next(tmp_path.glob("lyr_*.json")).read_text(encoding="utf-8"))["v"]
