"""albumcheck.decide's steps one by one (WP13 split decide into them), on plain dicts: whether the catalogue is asked
and how, the explicit policy per track (the base app's marks, and explicit content's flags: explicit/albumchecks.py),
the lyrics findings, the genre choice and the cleaner's options. test_albumcheck.py checks the whole decision on real
folders; these pin each rule where it now lives."""

import pytest

from pomona import config
from pomona.core import albumcheck
from pomona.core.albumpolicy import GENERAL
from pomona.plugins.explicit_content.explicit import albumchecks

RULES = config.default_rules()


def local(*tracks):
    """tracks: (n, title[, file]); every one by Example Artist, with no cover."""
    return [
        {
            "n": t[0],
            "title": t[1],
            "file": t[2] if len(t) > 2 else f"{t[0]:02d} {t[1]}.mp3",
            "artist": "Example Artist",
            "duration": 1.5,
            "has_cover": False,
        }
        for t in tracks
    ]


def findings():
    return {"catalog": None, "titles": {}, "explicit": [], "flags": [], "notes": [], "extra": {}}


def album_data(f, tracks=(), cat_=None, per_track=False):
    """What explicit content's contributor is told, from findings so far."""
    return {
        "folder": None,
        "album_artist": "Example Artist",
        "tracks": list(tracks),
        "policy": GENERAL,
        "catalog": cat_,
        "per_track": per_track,
        "titles": f["titles"],
        "explicit": f["explicit"],
        "flags": f["flags"],
        "rules": RULES,
        "cache_dir": "cache",
        "log": print,
    }


def marks_and_flags(c, tracks, cr, per_track, f):
    """The base app's marks and titles, then explicit content's flags, into f (as decide does)."""
    korean = albumcheck._catalogue_titles_and_marks(c, tracks, cr, per_track, f)
    out = {"flags": [], "notes": []}
    albumchecks._apple_flags(album_data(f, tracks, c, per_track), out)
    f["flags"] += out["flags"]
    return korean


def strong_lyrics(t, title, r, f):
    out = {"flags": [], "notes": []}
    albumchecks._strong_lyrics(album_data(f), t, title, r, out)
    f["flags"] += out["flags"]
    f["notes"] += out["notes"]


PLAN = {"album": "Album One", "album_artist": "Example Artist", "year": "2024", "genre": None, "genres": {}}


# ---- 1. whether and how the catalogue is asked -------------------------------------------------------------------


@pytest.mark.parametrize(
    "cr, plan, tracks",
    [
        ({"enabled": False}, PLAN, local((1, "One"))),
        ({}, {**PLAN, "album_artist": None}, local((1, "One"))),
        ({}, PLAN, local((1, "One"), (None, "Loose", "Loose.mp3"))),
    ],
)
def test_the_catalogue_is_not_asked(monkeypatch, cr, plan, tracks):
    monkeypatch.setattr(albumcheck.catalog, "lookup_album", lambda *a, **k: pytest.fail("asked"))
    monkeypatch.setattr(albumcheck.catalog, "lookup_tracks", lambda *a, **k: pytest.fail("asked"))
    assert albumcheck._ask_catalogue(plan, tracks, cr, False, "cache", print) == (None, None)


def test_a_batch_is_asked_track_by_track_without_its_remixes(monkeypatch):
    lines = []
    monkeypatch.setattr(
        albumcheck.catalog, "lookup_tracks", lambda ts, cache, country: {"ok": True, "n": len(ts), "c": country}
    )
    tracks = local((1, "One"), (2, "Two (Club Mix)"), (3, "Three VIP Mix"))
    cat, lookups = albumcheck._ask_catalogue(PLAN, tracks, {"country": "gb"}, True, "cache", lines.append)
    assert cat == {"ok": True, "n": 1, "c": "gb"} and [t["n"] for t in lookups] == [1]
    assert lines == ["Apple catalogue: looking up 1 of 3 tracks (DJ remixes and edits aren't in Apple's catalogue)"]
    _cat, lookups = albumcheck._ask_catalogue(PLAN, tracks, {"skip_remixes_in_batches": False}, True, "c", print)
    assert len(lookups) == 3


def ask_album_stubs(monkeypatch, album_answer, tracks_answer=None):
    """lookup_album answers album_answer, lookup_album_tracks tracks_answer; -> the calls made, in order."""
    calls = []
    monkeypatch.setattr(
        albumcheck.catalog,
        "lookup_album",
        lambda aa, name, ts, cache, country: calls.append(("album", aa, name, len(ts), country)) or dict(album_answer),
    )
    monkeypatch.setattr(
        albumcheck.catalog,
        "lookup_album_tracks",
        lambda aa, name, ts, cache, country: calls.append(("album_tracks", aa, name, len(ts))) or dict(tracks_answer),
    )
    monkeypatch.setattr(
        albumcheck.catalog, "lookup_tracks", lambda ts, cache, country: calls.append(("tracks",)) or {"ok": True}
    )
    return calls


def test_an_album_is_asked_as_an_album_unless_it_has_no_name(monkeypatch):
    lines = []
    calls = ask_album_stubs(monkeypatch, {"ok": True, "reason": None})
    tracks = local((1, "One (Remix)"))
    cat, lookups = albumcheck._ask_catalogue(PLAN, tracks, {}, False, "cache", lines.append)
    assert calls == [("album", "Example Artist", "Album One", 1, "us")] and lookups == []  # the album: every track
    assert lines == [] and cat["ok"] is True
    albumcheck._ask_catalogue({**PLAN, "album": None}, tracks, {}, False, "cache", lines.append)
    assert calls[-1] == ("tracks",)


def test_an_album_not_found_is_asked_track_by_track(monkeypatch):
    lines = []
    one_by_one = {"ok": True, "reason": None, "mode": "album_tracks", "tracks": {}, "unmatched": []}
    calls = ask_album_stubs(monkeypatch, {"ok": False, "reason": "x"}, one_by_one)
    cat, _ = albumcheck._ask_catalogue(PLAN, local((1, "One"), (2, "Two")), {}, False, "cache", lines.append)
    assert calls == [
        ("album", "Example Artist", "Album One", 2, "us"),
        ("album_tracks", "Example Artist", "Album One", 2),
    ]
    assert lines == ["Apple catalogue: x; looking up its tracks one by one"]
    assert cat["mode"] == "album_tracks" and cat["album_reason"] == "x"


@pytest.mark.parametrize(
    "reason, cr",
    [
        ("catalogue lookup unavailable (URLError: offline)", {}),
        ("album not found in Apple's catalogue", {"track_fallback": False}),
    ],
)
def test_no_track_by_track_lookup_when_offline_or_switched_off(monkeypatch, reason, cr):
    lines = []
    calls = ask_album_stubs(monkeypatch, {"ok": False, "reason": reason})
    cat, _ = albumcheck._ask_catalogue(PLAN, local((1, "One")), cr, False, "cache", lines.append)
    assert [c[0] for c in calls] == ["album"] and cat == {"ok": False, "reason": reason}
    assert lines == [f"Apple catalogue: {reason}; carrying on with the local rules"]


# ---- the explicit policy, track by track -------------------------------------------------------------------------


def apple(title, explicit_original, **k):
    return {"title": title, "explicit_original": explicit_original, **k}


def cat(tracks, explicit=True, clean=False):
    return {"ok": True, "tracks": tracks, "editions": {"explicit": explicit, "clean": clean}}


def test_explicit_is_added_only_when_apple_sells_just_the_explicit_edition():
    f = findings()
    tracks = local((1, "One"), (2, "Two"), (3, "Three EXPLICIT"), (4, "Four", "04 Four CLEAN.mp3"))
    c = cat({t["n"]: apple(t["title"], True) for t in tracks})
    c["tracks"][2]["explicit_original"] = False
    assert marks_and_flags(c, tracks, {}, False, f) is False
    assert f["explicit"] == [1] and f["flags"] == [] and f["titles"] == {}  # marked ones keep their marker


def test_with_a_clean_edition_or_in_a_batch_the_track_is_flagged_instead():
    f = findings()
    marks_and_flags(cat({1: apple("One", True)}, clean=True), local((1, "One")), {}, False, f)
    assert f["explicit"] == [] and f["flags"] == [
        "01 One: explicit in Apple's original; Apple also sells a clean version, so run the explicit detector to "
        "tell which this copy is"
    ]
    f = findings()
    c = cat({1: apple("One", True), 2: apple("Two", True, both_editions=True)})
    marks_and_flags(c, local((1, "One"), (2, "Two")), {}, True, f)
    assert [x.split(";")[1].split(",")[0] for x in f["flags"]] == [
        " download batch",
        " Apple also sells a clean version",
    ]


def test_official_titles_are_taken_unless_they_differ_only_by_a_marker_or_titles_are_off():
    tracks = local((1, "One"), (2, "Two EXPLICIT"), (3, "Three"))
    c = cat({1: apple("One (feat. Guest Star)", False), 2: apple("Two", False), 3: apple("", False)})
    f = findings()
    marks_and_flags(c, tracks, {}, False, f)
    assert f["titles"] == {1: "One (feat. Guest Star)"}
    f = findings()
    marks_and_flags(c, tracks, {"apply_titles": False}, False, f)
    assert f["titles"] == {}


def test_a_batch_track_filed_under_k_pop_counts_as_korean():
    c = cat({1: apple("One", False, genre="K-Pop")})
    assert marks_and_flags(c, local((1, "One")), {}, True, findings()) is True
    assert marks_and_flags(c, local((1, "One")), {}, False, findings()) is False


def test_the_album_match_log_and_notes():
    lines, f = [], findings()
    c = {
        "ok": True,
        "tracks": {1: {}},
        "unmatched": [2],
        "missing": ["03. Bonus"],
        "collection": {"name": "Album One", "genre": "K-Pop", "year": "2023", "explicitness": None},
        "editions": {"explicit": False, "clean": False},
    }
    assert albumcheck._log_catalogue_match(c, PLAN, local((1, "One"), (2, "Two")), None, False, f, lines.append)
    assert lines == [
        "Apple catalogue: matched 1 of 2 tracks of 'Album One' (K-Pop, 2023, ?); not in this folder: 03. Bonus; "
        "no match for track(s) 02"
    ]
    assert f["notes"] == ["Apple's album also has: 03. Bonus", "year: the files say 2024, Apple says 2023 (left as is)"]
    lines = []
    b = {"ok": True, "tracks": {1: {}}, "unmatched": []}
    assert not albumcheck._log_catalogue_match(b, PLAN, [], local((1, "One")), True, findings(), lines.append)
    assert lines == ["Apple catalogue (track by track): matched 1 of 1 looked up"]


# ---- 2. lyrics ---------------------------------------------------------------------------------------------------


def test_strong_lyrics_flag_a_track_once_and_never_a_marked_one():
    r = {"strong": 2, "labels": ["s-word", "f-word"]}
    f = findings()
    strong_lyrics(local((1, "One"))[0], "One (feat. Guest Star)", r, f)
    assert f["flags"] == [
        "01 One (feat. Guest Star): published lyrics have 2 strong word(s) (s-word, f-word) but Apple doesn't flag "
        "it; run the explicit detector"
    ]
    strong_lyrics(local((1, "One"))[0], "One", r, f)
    assert len(f["flags"]) == 1  # flagged already
    f = findings()
    strong_lyrics(local((1, "One CLEAN"))[0], "One CLEAN", r, f)
    assert f["flags"] == [] and f["notes"] == [
        "01 One CLEAN: published lyrics have strong words; this copy is marked CLEAN, so not flagged"
    ]
    f = findings()
    f["explicit"].append(1)
    strong_lyrics(local((1, "One"))[0], "One", r, f)
    strong_lyrics(local((2, "Two EXPLICIT"))[0], "Two EXPLICIT", r, f)
    assert f["flags"] == [] and f["notes"] == []


# ---- 3. genre and the cleaner's options --------------------------------------------------------------------------

KP = {"from_genres": ["Asian Music"]}


def genre(plan, korean=False, cat_=None, per_track=False, genre_arg=None, library_genre=None, n=1):
    lines = []
    g = albumcheck._genre(plan, local(*[(i + 1, "x") for i in range(n)]), KP, korean, cat_, per_track, genre_arg,
                          library_genre, lines.append)  # fmt: skip
    return g, lines


def test_the_genre_asked_for_wins():
    assert genre({**PLAN, "genre": "Asian Music"}, korean=True, genre_arg="Rock") == ("Rock", [])


def test_asian_music_becomes_k_pop_only_for_a_korean_act_and_never_in_a_batch():
    plan = {**PLAN, "genre": "Asian Music"}
    assert genre(plan, korean=True) == ("K-Pop", ["genre Asian Music -> K-Pop (Korean act)"])
    assert genre(plan, korean=False) == (None, [])
    assert genre(plan, korean=True, per_track=True) == (None, [])


def test_mixed_genres_keep_their_own():
    plan = {**PLAN, "genre_fill": "Pop", "genres": {"Pop": 1, "Rock": 1}}
    assert genre(plan, n=2) == (None, ["genres vary across the album (2 kinds); each track keeps its own"])
    assert genre(plan, n=3)[1] == [
        "genres vary across the album (2 kinds); each track keeps its own, and tracks without one get 'Pop'"
    ]


def test_a_missing_genre_comes_from_the_library_then_korea_then_apple():
    apple = {"ok": True, "collection": {"genre": "Asian Music"}}
    assert genre(PLAN, library_genre=lambda aa: ("Dance", [])) == (
        "Dance",
        [
            "genre missing in the files -> Dance (your library's usual genre for this artist; "
            "library: Dance, Apple: None)"
        ],
    )
    assert genre(PLAN, korean=True)[0] == "K-Pop" and "(Korean act; " in genre(PLAN, korean=True)[1][0]
    assert genre(PLAN, korean=True, cat_=apple)[0] == "K-Pop"
    assert genre(PLAN, cat_=apple) == (
        "Asian Music",
        ["genre missing in the files -> Asian Music (Apple's genre; library: None, Apple: Asian Music)"],
    )
    assert genre(PLAN, cat_=apple, per_track=True)[0] is None  # a batch never takes an album genre from Apple
    assert genre(PLAN, cat_={"ok": False})[0] is None


def test_the_cleaners_options():
    f = {**findings(), "titles": {1: "One"}, "explicit": [2], "cover_jpeg": b"jpg"}
    opts = albumcheck._cleaner_options(RULES, PLAN, f, "Pop", False)
    assert opts == {
        "feat_in_title": True,
        "feat_separators": [";"],
        "guest_out_of_artist": True,
        "titles": {1: "One"},
        "explicit": [2],
        "genre": "Pop",
        "rename_marked": True,
        "cover_jpeg": b"jpg",
        "keep_optional": ["lyrics", "composer", "sort"],
        "share_cover": True,
    }
    rules = {"explicit_filename": {"skip_album_artist_prefixes": ["Example"]}, "tag_policy": None}
    opts = albumcheck._cleaner_options(rules, PLAN, findings(), None, True)
    assert "genre" not in opts and "cover_jpeg" not in opts and opts["rename_marked"] is False
    assert opts["keep_optional"] == ["lyrics", "composer", "sort"] and opts["share_cover"] is False
