"""S1 Identify: reading "Artist - Title (Name Remix) EXPLICIT" from a track, and finding its original in Apple's
catalogue (catalog.lookup_song) without taking a karaoke, cover or tribute version. Made-up artists and songs;
Apple's answers are faked (no request leaves the machine)."""

import pytest
from mutagen.id3 import TIT2, TPE1

from conftest import make_track
from helpers_logic import FakeClock, FakeHTTP
from pomona.core import catalog, pacing
from pomona.plugins.explicit_content.explicit import identify


@pytest.mark.parametrize(
    "title, want_title, version, remix, marker",
    [
        ("Glass Heart", "Glass Heart", None, False, None),
        ("Glass Heart EXPLICIT", "Glass Heart", None, False, "EXPLICIT"),
        ("Glass Heart (Clean)", "Glass Heart", None, False, "CLEAN"),
        ("Glass Heart [EXPLICIT]", "Glass Heart", None, False, "EXPLICIT"),
        ("Glass Heart (Kilo Remix) EXPLICIT", "Glass Heart", "Kilo Remix", True, "EXPLICIT"),
        ("Glass Heart (Kilo Dubstep Remix)", "Glass Heart", "Kilo Dubstep Remix", True, None),
        ("Glass Heart (Kilo-M House Flip)", "Glass Heart", "Kilo-M House Flip", True, None),
        ("Glass Heart (KLO Remix Intro)", "Glass Heart", "KLO Remix Intro", True, None),
        ("Glass Heart [Kilo Bootleg]", "Glass Heart", "Kilo Bootleg", True, None),
        ("Glass Heart (Kilo Rework)", "Glass Heart", "Kilo Rework", True, None),
        ("Glass Heart (Kilo VIP)", "Glass Heart", "Kilo VIP", True, None),
        ("Glass Heart (Kilo Edit)", "Glass Heart", "Kilo Edit", True, None),
        ("Glass Heart (Kilo Mix)", "Glass Heart", "Kilo Mix", True, None),
        ("Glass Heart (Radio Edit)", "Glass Heart", "Radio Edit", False, None),
        ("Glass Heart (Extended Mix)", "Glass Heart", "Extended Mix", False, None),
        ("Glass Heart (Original Mix)", "Glass Heart", "Original Mix", False, None),
        ("Glass Heart (Remix)", "Glass Heart", "Remix", True, None),
        ("Glass Heart (feat. Guest Star) (Kilo Remix)", "Glass Heart (feat. Guest Star)", "Kilo Remix", True, None),
        (
            "Glass Heart featuring Guest (Kilo Remix) EXPLICIT",
            "Glass Heart featuring Guest",
            "Kilo Remix",
            True,
            "EXPLICIT",
        ),
        ("Mixed Feelings", "Mixed Feelings", None, False, None),  # a kind word only inside brackets counts
    ],
)
def test_the_title_is_read_as_the_original_a_version_and_a_marker(title, want_title, version, remix, marker):
    p = identify.parse("Nova Bright", title)
    assert (p["title"], p["version"], p["is_remix"], p["marker"]) == (want_title, version, remix, marker)


@pytest.mark.parametrize(
    "artist, lead",
    [
        ("Nova Bright", "Nova Bright"),
        ("Nova Bright, Kilo, Juno J", "Nova Bright"),
        ("NOVA x KILO x JUNO", "NOVA"),
        ("Nova Bright & Kilo", "Nova Bright"),
        ("Nova Bright feat. Kilo", "Nova Bright"),
        ("Nova Bright; Kilo", "Nova Bright"),
        ("Xander", "Xander"),
        ("", ""),
    ],
)
def test_the_lead_artist_is_the_first_named(artist, lead):
    assert identify.lead_artist(artist) == lead


def test_the_file_name_gives_the_marker_when_the_title_has_none():
    assert identify.parse("Nova", "Glass Heart", "05. Nova - Glass Heart CLEAN")["marker"] == "CLEAN"


@pytest.fixture
def apple(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(catalog, "time", c)
    monkeypatch.setattr(catalog, "_spacing", pacing.Spacing(catalog.MIN_GAP, clock=c.time, sleep=c.sleep))

    def use(results):
        fake = FakeHTTP(lambda url: {"resultCount": len(results), "results": results})
        monkeypatch.setattr(catalog.urllib.request, "urlopen", fake)
        return fake

    return use


def song(name, artist="Nova Bright", explicit="explicit", album="Glass Album", ms=200000, tid=1):
    return {
        "wrapperType": "track",
        "kind": "song",
        "trackId": tid,
        "collectionId": 100 + tid,
        "trackName": name,
        "artistName": artist,
        "collectionName": album,
        "trackExplicitness": explicit,
        "trackTimeMillis": ms,
        "artworkUrl100": "https://is1.example.org/a/100x100bb.jpg",
    }


def test_karaoke_cover_and_tribute_versions_are_never_the_original(apple, tmp_path):
    fake = apple(
        [
            song("Glass Heart", artist="Nova Bright Karaoke Band", tid=2),
            song("Glass Heart", album="Piano Tribute to Nova Bright", tid=3),
            song("Glass Heart (Originally Performed by Nova Bright)", artist="Nova Bright", tid=4),
            song("Glass Heart", explicit="notExplicit", tid=5),
            song("Glass Heart", explicit="explicit", tid=6),
            song("Glass Heart", explicit="cleaned", tid=7),
        ]
    )
    r = catalog.lookup_song("Nova Bright", "Glass Heart", tmp_path)
    assert r["ok"] and r["song"]["track_id"] == 6 and r["song"]["explicitness"] == "explicit"
    assert r["song"]["clean_edition"] and r["song"]["artwork600"].endswith("600x600bb.jpg")
    assert fake.queries()[0]["entity"] == "song" and fake.queries()[0]["term"] == "Nova Bright glass heart"
    catalog.lookup_song("Nova Bright", "Glass Heart", tmp_path)
    assert len(fake.calls) == 1  # the second lookup came from the cache


def test_the_closest_length_wins_among_equal_editions(apple, tmp_path):
    apple([song("Glass Heart", ms=180000, tid=1), song("Glass Heart", ms=201000, tid=2)])
    assert catalog.lookup_song("Nova Bright", "Glass Heart", tmp_path, duration=200.0)["song"]["track_id"] == 2


def test_only_karaoke_answers_mean_no_match(apple, tmp_path):
    apple([song("Glass Heart", artist="Karaoke Nova Bright Hits")])
    r = catalog.lookup_song("Nova Bright", "Glass Heart", tmp_path)
    assert not r["ok"] and "no song" in r["reason"]


def test_a_network_failure_is_a_reason_not_an_error(tmp_path):
    r = catalog.lookup_song("Nova Bright", "Glass Heart", tmp_path)  # conftest: no internet
    assert not r["ok"] and r["reason"].startswith("catalogue lookup unavailable")


def test_identify_finds_the_original_of_a_remix_without_its_length(apple, tmp_path):
    fake = apple([song("Glass Heart", explicit="explicit")])
    f = make_track(
        tmp_path / "a", "x.mp3", [TIT2(text="Glass Heart (Kilo Remix) EXPLICIT"), TPE1(text="Nova Bright, Kilo")]
    )
    s = identify.identify(f, f.read_bytes(), tmp_path / "cache", catalog_on=True)
    assert s["apple"]["explicitness"] == "explicit" and s["is_remix"] and s["source"] == "tags"
    assert s["lead_artist"] == "Nova Bright" and s["duration"] > 1 and len(fake.calls) == 1


def test_identify_tries_the_full_title_of_an_edit_first(apple, tmp_path):
    fake = apple([song("Glass Heart (Radio Edit)", explicit="notExplicit")])
    f = make_track(tmp_path / "a", "x.mp3", [TIT2(text="Glass Heart (Radio Edit)"), TPE1(text="Nova Bright")])
    s = identify.identify(f, f.read_bytes(), tmp_path / "cache", catalog_on=True)
    assert s["apple"]["explicitness"] == "notExplicit" and not s["is_remix"]
    assert fake.queries()[0]["term"] == "Nova Bright glass heart radio edit"


def test_identify_asks_nothing_with_the_catalogue_switched_off(apple, tmp_path):
    fake = apple([song("Glass Heart")])
    f = make_track(tmp_path / "a", "05. Nova Bright - Glass Heart EXPLICIT.mp3")
    s = identify.identify(f, f.read_bytes(), tmp_path / "cache", catalog_on=False)
    assert s["apple"] is None and "switched off" in s["apple_note"] and fake.calls == []
    assert (s["artist"], s["title"], s["marker"], s["source"]) == ("Nova Bright", "Glass Heart", "EXPLICIT", "filename")


def test_identify_says_why_there_is_no_match(apple, tmp_path):
    apple([])
    f = make_track(tmp_path / "a", "x.mp3", [TIT2(text="Glass Heart"), TPE1(text="Nova Bright")])
    s = identify.identify(f, f.read_bytes(), tmp_path / "cache", catalog_on=True)
    assert s["apple"] is None and "no song" in s["apple_note"]


def test_a_track_with_no_artist_is_not_looked_up(apple, tmp_path):
    fake = apple([song("Glass Heart")])
    f = make_track(tmp_path / "a", "untitled.mp3")  # no tags, and no "Artist - Title" in the name
    s = identify.identify(f, f.read_bytes(), tmp_path / "cache", catalog_on=True)
    assert fake.calls == [] and s["apple_note"] == "no artist or title to look up" and s["title"] == "untitled"
