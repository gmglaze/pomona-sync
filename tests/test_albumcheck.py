"""Album decisions before any tag is written (albumcheck.decide): the explicit policy's outcomes (EXPLICIT added,
flagged for the detector, left alone), titles from the catalogue, the K-Pop and missing-genre rules, a missing
cover, and carrying on when the catalogue or the lyrics screen is unreachable.

The catalogue and lyrics lookups are replaced by stubs returning what catalog.py and lyricscheck.py return (their
own tests cover how those results are made), except in the network-down tests, which run the real lookups against
the test suite's offline urlopen."""

import copy

import pytest
from mutagen.id3 import APIC, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK

from conftest import jpeg, make_track
from helpers_logic import FakeClock
from pomona import config
from pomona.core import albumcheck, catalog, pacing
from pomona.jobs import album as album_job
from pomona.plugins.explicit_content import lyricscheck

RULES = config.default_rules()


def rules(**over):
    r = copy.deepcopy(RULES)
    for path, v in over.items():
        sect, _, key = path.partition("__")
        if key:
            r.setdefault(sect, {})[key] = v
        else:
            r[sect] = v
    return r


def album(folder, tracks, name="Album One", aa="Example Artist", genre="Pop", year="2024", cover=False):
    """tracks: [(n, title, artist or None, genre override or None)]; a None n leaves the track number out."""
    for n, title, artist, g in tracks:
        fr = [
            TIT2(encoding=3, text=title),
            TPE1(encoding=3, text=artist or aa or "Example Artist"),
            TDRC(encoding=3, text=year),
        ]
        if aa is not None:
            fr.append(TPE2(encoding=3, text=aa))
        if name is not None:
            fr.append(TALB(encoding=3, text=name))
        if n is not None:
            fr.append(TRCK(encoding=3, text=f"{n}/9"))
        if g or genre:
            fr.append(TCON(encoding=3, text=g or genre))
        if cover:
            fr.append(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpeg((60, 60))))
        make_track(folder, f"{n:02d} {title}.mp3" if n is not None else f"{title}.mp3", fr)
    return folder


def apple_album(
    tracks,
    explicit=True,
    clean=False,
    name="Album One",
    genre="Pop",
    year="2024",
    missing=(),
    unmatched=(),
    artwork=None,
    explicitness="explicit",
):
    """A lookup_album() result. tracks: {n: (official title, trackExplicitness)}."""
    return {
        "ok": True,
        "reason": None,
        "collection": {
            "id": 1001,
            "name": name,
            "artist": "Example Artist",
            "genre": genre,
            "year": year,
            "explicitness": explicitness,
            "songs": len(tracks) + len(missing),
            "url": None,
            "artwork600": artwork,
        },
        "editions": {"explicit": explicit, "clean": clean},
        "tracks": {
            n: {
                "apple_number": n,
                "apple_title": t,
                "title": t,
                "explicit": e,
                "explicit_original": e in ("explicit", "cleaned"),
                "duration": 1.6,
            }
            for n, (t, e) in tracks.items()
        },
        "unmatched": list(unmatched),
        "missing": list(missing),
    }


def apple_tracks(tracks, unmatched=()):
    """A lookup_tracks() result. tracks: {n: (official title, trackExplicitness, both_editions, genre)}."""
    return {
        "ok": True,
        "reason": None,
        "mode": "tracks",
        "unmatched": list(unmatched),
        "tracks": {
            n: {
                "apple_title": t,
                "title": t,
                "explicit": e,
                "explicit_original": e in ("explicit", "cleaned"),
                "both_editions": both,
                "genre": g,
                "album": "Single",
                "artwork600": None,
            }
            for n, (t, e, both, g) in tracks.items()
        },
    }


NOT_FOUND = {"found": False, "instrumental": False, "strong": 0, "mild": 0, "labels": [], "match": None}


def lyrics_by_title(table=None, default=NOT_FOUND):
    """A lyricscheck.check stub answering by the title it is asked about; records the calls."""
    calls = []

    def check(artist, title, album_name, duration, cache_dir):
        calls.append((artist, title, album_name))
        return dict((table or {}).get(title, default))

    check.calls = calls
    return check


def strong(n=2, labels=("s-word",)):
    return {"found": True, "instrumental": False, "strong": n, "mild": 0, "labels": list(labels), "match": {"id": 1}}


def songs_not_found(numbers):
    """A lookup_album_tracks() result that found none of the tracks."""
    reason = "none of its tracks found in Apple's catalogue either"
    return {"ok": False, "reason": reason, "mode": "album_tracks", "tracks": {}, "unmatched": list(numbers)}


@pytest.fixture
def stubs(monkeypatch):
    """stubs(album=..., tracks=..., lyrics=..., album_tracks=...): set what the catalogue and lyrics lookups answer.
    An album not found is looked up track by track: that finds nothing unless album_tracks says otherwise."""
    calls = {"album": [], "tracks": [], "album_tracks": []}

    def use(album_result=None, tracks_result=None, lyrics=None, album_tracks=None):
        def la(aa, name, local, cache_dir, country="us"):
            calls["album"].append((aa, name, [t["n"] for t in local], country))
            return album_result

        def lt(local, cache_dir, country="us"):
            calls["tracks"].append(([t["n"] for t in local], country))
            return tracks_result

        def lat(aa, name, local, cache_dir, country="us"):
            calls["album_tracks"].append((aa, name, [t["n"] for t in local], country))
            return copy.deepcopy(album_tracks) if album_tracks else songs_not_found(t["n"] for t in local)

        monkeypatch.setattr(albumcheck.catalog, "lookup_album", la)
        monkeypatch.setattr(albumcheck.catalog, "lookup_tracks", lt)
        monkeypatch.setattr(albumcheck.catalog, "lookup_album_tracks", lat)
        monkeypatch.setattr(lyricscheck, "check", lyrics or lyrics_by_title())
        return calls

    return use


def run(src, r=None, **k):
    """decide with explicit content's contributor, as a send has it (contributors=() for the base app alone)."""
    lines = []
    k.setdefault("contributors", album_job.contributors())
    opts, summary = albumcheck.decide(src, r or RULES, cache_dir=src.parent / "cache", log=lines.append, **k)
    return opts, summary, "\n".join(lines)


# ---- the explicit policy ---------------------------------------------------------------------------------------


def test_only_an_explicit_edition_and_apple_flags_the_track_adds_explicit(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", "Example Artist; Guest Star", None)])
    calls = stubs(apple_album({1: ("First Song", "explicit"), 2: ("Second Song (feat. Guest Star)", "notExplicit")}))
    opts, s, log = run(src)
    assert opts["explicit"] == [1] and s["flags"] == []
    assert opts["titles"] == {2: "Second Song (feat. Guest Star)"}
    assert calls["album"] == [("Example Artist", "Album One", [1, 2], "us")]
    assert "matched 2 of 2 tracks of 'Album One' (Pop, 2024, explicit)" in log
    assert "EXPLICIT added to 1 track(s) (01); 0 flagged" in log


def test_explicit_and_clean_editions_flag_for_the_detector_instead(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)])
    stubs(apple_album({1: ("First Song", "explicit"), 2: ("Second Song", "notExplicit")}, explicit=True, clean=True))
    opts, s, log = run(src)
    assert opts["explicit"] == []
    assert s["flags"] == [
        "01 First Song: explicit in Apple's original; Apple also sells a clean version, so run the explicit detector "
        "to tell which this copy is"
    ]
    assert "explicit and clean editions" in log and "check: 01 First Song" in log


@pytest.mark.parametrize(
    "title, file_marker", [("First Song EXPLICIT", False), ("First Song CLEAN", False), ("First Song", True)]
)
def test_a_track_already_marked_keeps_its_marker(tmp_path, stubs, title, file_marker):
    src = tmp_path / "a"
    album(src, [(1, title, None, None)])
    if file_marker:
        (src / f"01 {title}.mp3").rename(src / f"01 {title} CLEAN.mp3")
    stubs(apple_album({1: ("First Song", "explicit")}, clean=True))
    opts, s, _ = run(src)
    assert opts["explicit"] == [] and s["flags"] == []


def test_strong_lyrics_apple_does_not_flag_are_flagged(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)])
    check = lyrics_by_title({"Second Song": strong(3, ["f-word", "s-word"])})
    stubs(
        apple_album(
            {1: ("First Song", "notExplicit"), 2: ("Second Song", "notExplicit")},
            explicit=False,
            explicitness="notExplicit",
        ),
        lyrics=check,
    )
    opts, s, log = run(src)
    assert opts["explicit"] == []
    assert s["flags"] == [
        "02 Second Song: published lyrics have 3 strong word(s) (f-word, s-word) but Apple doesn't flag it; "
        "run the explicit detector"
    ]
    assert s["extra"]["explicit"]["lyrics"][2] == {
        "found": True,
        "instrumental": False,
        "strong": 3,
        "mild": 0,
        "labels": ["f-word", "s-word"],
        "error": None,
    }
    assert check.calls == [
        ("Example Artist", "First Song", "Album One"),
        ("Example Artist", "Second Song", "Album One"),
    ]
    assert "lyrics: found for 1 of 2 tracks; strong words in 1" in log


def test_strong_lyrics_on_a_track_already_handled_add_no_second_flag(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)])
    stubs(
        apple_album(
            {1: ("First Song", "explicit"), 2: ("Second Song", "explicit")}, clean=True, missing=["03. Third Song"]
        ),
        lyrics=lyrics_by_title(default=strong()),
    )
    _opts, s, _ = run(src)
    assert [f[:3] for f in s["flags"]] == ["01 ", "02 "]  # one flag each: Apple's
    assert all("Apple also sells" in f for f in s["flags"])


def test_strong_lyrics_on_a_clean_copy_are_only_a_note(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song CLEAN", None, None)])
    stubs(apple_album({1: ("First Song", "notExplicit")}), lyrics=lyrics_by_title(default=strong()))
    _, s, log = run(src)
    assert s["flags"] == [] and s["notes"] == [
        "01 First Song CLEAN: published lyrics have strong words; this copy is marked CLEAN, so not flagged"
    ]
    assert "note: 01 First Song CLEAN" in log


def test_an_unknown_album_carries_on_with_local_rules(tmp_path, stubs):
    """Neither the album nor any of its tracks: the local rules, and the log and the review say so."""
    src = album(tmp_path / "a", [(1, "First Song", None, None)])
    calls = stubs({"ok": False, "reason": "album not found in Apple's catalogue"})
    opts, s, log = run(src)
    assert opts["explicit"] == [] and opts["titles"] == {} and s["flags"] == []
    assert calls["album_tracks"] == [("Example Artist", "Album One", [1], "us")]
    assert s["catalog"]["ok"] is False and s["catalog"]["mode"] == "album_tracks"
    assert s["catalog"]["album_reason"] == "album not found in Apple's catalogue"
    assert log.splitlines()[:2] == [
        "Apple catalogue: album not found in Apple's catalogue; looking up its tracks one by one",
        "Apple catalogue: none of its tracks found in Apple's catalogue either; carrying on with the local rules",
    ]
    assert s["notes"] == [
        "Apple's catalogue: neither the album nor its songs were found; titles and explicit flags follow the local "
        "rules",
        "explicit: 1 of 1 song not checked (not at Apple, no published lyrics)",
    ]
    assert "genre" not in opts  # the files' own genre stays
    assert "cover_jpeg" not in opts and opts["share_cover"] is True


# ---- an album Apple's search can't find: its tracks one by one --------------------------------------------------


def apple_album_tracks(tracks, unmatched=()):
    """A lookup_album_tracks() result. tracks: {n: (official title, trackExplicitness, both_editions)}."""
    return {
        "ok": True,
        "reason": None,
        "mode": "album_tracks",
        "unmatched": list(unmatched),
        "tracks": {
            n: {
                "apple_title": t,
                "title": t,
                "explicit": e,
                "explicit_original": e in ("explicit", "cleaned"),
                "both_editions": both,
                "album": "Album One",
                "duration": 1.6,
            }
            for n, (t, e, both) in tracks.items()
        },
    }


def test_an_album_not_found_takes_titles_and_flags_from_its_tracks_one_by_one(tmp_path, stubs):
    src = album(
        tmp_path / "a",
        [(1, "We_ll Go", None, None), (2, "Light Caf (Some Remix)", None, None), (3, "Third Song", None, None)],
    )
    one_by_one = apple_album_tracks(
        {1: ("We'll Go (feat. Guest Star)", "explicit", False), 2: ("Light Café (Some Remix)", "explicit", True)},
        unmatched=[3],
    )
    calls = stubs({"ok": False, "reason": "album not found in Apple's catalogue"}, album_tracks=one_by_one)
    opts, s, log = run(src)
    assert calls["album_tracks"] == [("Example Artist", "Album One", [1, 2, 3], "us")]
    assert opts["titles"] == {1: "We'll Go (feat. Guest Star)", 2: "Light Café (Some Remix)"}
    assert opts["explicit"] == []  # no album, so no editions: the detector decides, as for a download batch
    assert s["flags"] == [
        "01 We'll Go (feat. Guest Star): explicit in Apple's original; matched track by track, so run the explicit "
        "detector to tell which this copy is",
        "02 Light Café (Some Remix): explicit in Apple's original; Apple also sells a clean version, so run the "
        "explicit detector to tell which this copy is",
    ]
    assert s["notes"] == [
        "Apple's catalogue: album not found; 2 of 3 songs found one by one (their official titles and explicit flags "
        "are used)",
        "explicit: 1 of 3 songs not checked (not at Apple, no published lyrics)",
    ]
    assert s["catalog"]["album_reason"] == "album not found in Apple's catalogue"
    assert log.splitlines()[:2] == [
        "Apple catalogue: album not found in Apple's catalogue; looking up its tracks one by one",
        "Apple catalogue (track by track): matched 2 of 3 looked up; not found: 03",
    ]


def test_the_track_by_track_flag_reads_as_an_explicit_concern():
    """jobs.concerns reads albumcheck's flags by their wording: the new one is an explicit concern too."""
    from pomona.jobs import concerns

    flag = (
        "01 We'll Go: explicit in Apple's original; matched track by track, so run the explicit detector to tell "
        "which this copy is"
    )
    assert concerns.flag_concern(flag) == {
        "code": "explicit",
        "reason": "01 We'll Go: may be explicit: Apple's original is",
        "song": 1,
    }


def test_tracks_matched_one_by_one_give_no_cover_album_name_or_genre(tmp_path, stubs, monkeypatch):
    """Without an album match there is no album cover to fetch, no album name for the lyrics and no album genre."""
    src = album(tmp_path / "a", [(1, "First Song", None, None)], genre=None)
    check = lyrics_by_title()
    stubs(
        {"ok": False, "reason": "album not found in Apple's catalogue"},
        lyrics=check,
        album_tracks=apple_album_tracks({1: ("First Song", "notExplicit", False)}),
    )
    monkeypatch.setattr(albumcheck.urllib.request, "urlopen", lambda *a, **k: pytest.fail("fetched a cover"))
    opts, _s, log = run(src)
    assert "cover_jpeg" not in opts and check.calls == [("Example Artist", "First Song", "")]
    assert "genre" not in opts and "Apple: None" in log


def test_an_album_found_another_way_says_how(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)])
    stubs({**apple_album({1: ("First Song", "notExplicit")}), "found_by": "song search"})
    _, s, log = run(src)
    assert "(Pop, 2024, explicit); found through a song search (Apple's album search missed it)" in log
    assert s["notes"] == []  # an album match shows as the album itself in the review
    stubs({**apple_album({1: ("First Song", "notExplicit")}), "found_by": "album search"})
    _, _, log = run(src)
    assert "explicit); found" not in log


def test_with_the_fallback_off_an_album_not_found_says_so(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)])
    calls = stubs({"ok": False, "reason": "no catalogue album close enough to the album name"})
    _, s, log = run(src, rules(catalog__track_fallback=False))
    assert calls["album_tracks"] == [] and s["catalog"]["ok"] is False
    assert s["notes"] == [
        "Apple's catalogue: album not found; titles and explicit flags follow the local rules",
        "explicit: 1 of 1 song not checked (not at Apple, no published lyrics)",
    ]
    assert "no catalogue album close enough to the album name; carrying on with the local rules" in log


# ---- network down: the real lookups, offline --------------------------------------------------------------------


@pytest.fixture
def offline_clocks(monkeypatch):
    """The real lookups (the suite's urlopen refuses the internet), with fake clocks so nothing sleeps."""
    c, lc = FakeClock(), FakeClock()
    monkeypatch.setattr(catalog, "time", c)
    monkeypatch.setattr(catalog, "_spacing", pacing.Spacing(catalog.MIN_GAP, clock=c.time, sleep=c.sleep))
    monkeypatch.setattr(lyricscheck, "time", lc)
    monkeypatch.setattr(lyricscheck, "_spacing", pacing.Spacing(1.0, clock=lc.time, sleep=lc.sleep))


def test_network_down_leaves_every_decision_to_the_local_rules(tmp_path, offline_clocks):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song EXPLICIT", None, None)])
    opts, s, log = run(src)
    assert s["catalog"]["ok"] is False and s["catalog"]["reason"].startswith("catalogue lookup unavailable (URLError")
    assert all(v["error"] for v in s["extra"]["explicit"]["lyrics"].values())
    assert "lyrics screen unavailable (no connection to lrclib.net); carrying on" in log
    assert opts["explicit"] == [] and s["flags"] == [] and opts["titles"] == {}
    assert not list((tmp_path / "cache").glob("lyr_*.json"))  # failures are not cached
    assert "looking up its tracks one by one" not in log  # no track-by-track lookup when Apple can't be reached
    assert s["notes"] == [  # the second is marked EXPLICIT, so it says for itself
        "Apple's catalogue: unavailable; titles and explicit flags follow the local rules",
        "explicit: 1 of 2 songs not checked (not at Apple, no published lyrics)",
    ]


def test_some_lyrics_lookups_failing_is_counted(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)])
    stubs(
        {"ok": False, "reason": "x"}, lyrics=lyrics_by_title({"First Song": dict(NOT_FOUND, error="URLError: offline")})
    )
    _, _, log = run(src)
    assert "lyrics: found for 0 of 2 tracks; strong words in 0; 1 lookup(s) failed" in log


# ---- what is looked up, and how ---------------------------------------------------------------------------------


def test_a_download_batch_is_looked_up_track_by_track_without_remixes(tmp_path, stubs):
    src = album(
        tmp_path / "a",
        [
            (1, "First Song", "Example Artist; Guest", None),
            (2, "Second Song (Club Mix)", "Second Act", None),
            (3, "Third Song", "Third Act x Other", None),
        ],
        name="Download Batch",
        aa="Various Artists",
    )
    check = lyrics_by_title()
    calls = stubs(
        tracks_result=apple_tracks(
            {1: ("First Song", "explicit", False, "Pop"), 3: ("Third Song", "explicit", True, "K-Pop")}
        ),
        lyrics=check,
    )
    opts, s, log = run(src)
    assert calls["tracks"] == [([1, 3], "us")] and calls["album"] == []
    assert "looking up 2 of 3 tracks (DJ remixes and edits aren't in Apple's catalogue)" in log
    assert "Apple catalogue (track by track): matched 2 of 2 looked up" in log
    assert s["flags"] == [
        "01 First Song: explicit in Apple's original; download batch, so run the explicit detector "
        "to tell which this copy is",
        "03 Third Song: explicit in Apple's original; Apple also sells a clean version, so run the explicit detector "
        "to tell which this copy is",
    ]
    assert opts["explicit"] == [] and opts["share_cover"] is False
    assert [c[0] for c in check.calls] == ["Example Artist", "Second Act", "Third Act"]  # each track's own first artist
    assert all(c[2] == "" for c in check.calls)  # no album name for lyrics


def test_a_batch_with_unmatched_tracks_lists_them(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)], aa="Various Artists")
    stubs(tracks_result=apple_tracks({1: ("First Song", "notExplicit", False, "Pop")}, unmatched=[2]))
    _, _, log = run(src, rules(catalog__skip_remixes_in_batches=False))
    assert "matched 1 of 2 looked up; not found: 02" in log


def test_no_album_name_means_track_by_track(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], name=None)
    calls = stubs(
        tracks_result={
            "ok": False,
            "reason": "no tracks found in Apple's catalogue",
            "mode": "tracks",
            "tracks": {},
            "unmatched": [1],
        }
    )
    run(src)
    assert calls["tracks"] == [([1], "us")]


@pytest.mark.parametrize("why", ["no track number", "catalogue off", "album artists differ"])
def test_when_the_catalogue_is_not_asked(tmp_path, stubs, why):
    if why == "no track number":
        src = album(tmp_path / "a", [(1, "First Song", None, None), (None, "Loose Song", None, None)])
        r = RULES
    elif why == "catalogue off":
        src = album(tmp_path / "a", [(1, "First Song", None, None)])
        r = rules(catalog__enabled=False)
    else:  # songs without any album artist get the one they share (7 Dec 2026): differing ones stay unsettled
        src = album(tmp_path / "a", [(1, "First Song", None, None)])
        album(src, [(2, "Second Song", None, None)], aa="Other Artist")
        r = RULES
    calls = stubs()
    _opts, s, _ = run(src, r)
    assert calls == {"album": [], "tracks": [], "album_tracks": []} and s["catalog"] is None
    assert not any(n.startswith("Apple's catalogue") for n in s["notes"])


def test_country_and_switches_come_from_the_rules(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)])
    check = lyrics_by_title()
    calls = stubs(apple_album({1: ("First Song!", "notExplicit")}), lyrics=check)
    opts, _, _ = run(src, rules(catalog__country="gb", catalog__apply_titles=False))
    assert calls["album"][0][3] == "gb" and opts["titles"] == {}
    check = lyrics_by_title()
    stubs(apple_album({1: ("First Song!", "notExplicit")}), lyrics=check)
    _, s, log = run(src, rules(lyrics_check__enabled=False))
    assert (
        s["extra"]["explicit"] == {"unchecked": []}  # Apple covers it
        and check.calls == []
        and not any(line.startswith("lyrics") for line in log.splitlines())
    )


def test_titles_differing_only_by_a_marker_are_not_changed(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song EXPLICIT", None, None)])
    stubs(apple_album({1: ("First Song", "explicit")}))
    opts, _, _ = run(src)
    assert opts["titles"] == {}


# ---- notes: year, missing tracks, cover -------------------------------------------------------------------------


def test_year_and_missing_tracks_are_noted_not_changed(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], year="2019")
    stubs(apple_album({1: ("First Song", "notExplicit")}, year="2021", missing=["02. Second Song"], unmatched=[]))
    _, s, log = run(src)
    assert s["notes"] == [
        "Apple's album also has: 02. Second Song",
        "year: the files say 2019, Apple says 2021 (left as is)",
    ]
    assert "not in this folder: 02. Second Song" in log


def test_unmatched_tracks_are_logged(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Odd One", None, None)])
    stubs(apple_album({1: ("First Song", "notExplicit")}, unmatched=[2]))
    _, _, log = run(src)
    assert "no match for track(s) 02" in log


def test_a_missing_cover_is_fetched_from_apple(tmp_path, stubs, monkeypatch):
    src = album(tmp_path / "a", [(1, "First Song", None, None)])
    stubs(apple_album({1: ("First Song", "notExplicit")}, artwork="https://example.com/art/1001/600x600bb.jpg"))
    img = jpeg((600, 600))
    from helpers_logic import FakeHTTP

    http = FakeHTTP(lambda url: img)
    monkeypatch.setattr(albumcheck.urllib.request, "urlopen", http)
    opts, s, log = run(src)
    assert opts["cover_jpeg"] == img and "cover_jpeg" not in s
    assert http.calls == ["https://example.com/art/1001/600x600bb.jpg"] and "using Apple's 600x600 cover" in log


def test_a_cover_that_cannot_be_fetched_is_a_note(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)])
    stubs(apple_album({1: ("First Song", "notExplicit")}, artwork="https://example.com/art/1001/600x600bb.jpg"))
    opts, s, _ = run(src)  # the suite's urlopen refuses the internet
    assert "cover_jpeg" not in opts and s["notes"][0].startswith(
        "no cover in the files, and Apple's cover could not be fetched"
    )


def test_files_with_a_cover_keep_it(tmp_path, stubs, monkeypatch):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], cover=True)
    stubs(apple_album({1: ("First Song", "notExplicit")}, artwork="https://example.com/x.jpg"))
    monkeypatch.setattr(albumcheck.urllib.request, "urlopen", lambda *a, **k: pytest.fail("no fetch expected"))
    opts, _, _ = run(src)
    assert "cover_jpeg" not in opts


# ---- genre ------------------------------------------------------------------------------------------------------


def test_asian_music_becomes_kpop_for_a_korean_act(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], aa="aespa", genre="Asian Music")
    stubs({"ok": False, "reason": "x"})
    opts, _, log = run(src)
    assert opts["genre"] == "K-Pop" and "genre Asian Music -> K-Pop (Korean act)" in log


def test_apple_saying_kpop_makes_the_act_korean(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], aa="Example Group", genre="Asian Music")
    stubs(apple_album({1: ("First Song", "notExplicit")}, genre="K-Pop"))
    assert run(src)[0]["genre"] == "K-Pop"


def test_asian_music_stays_for_other_acts_and_in_batches(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], aa="Example Group", genre="Asian Music")
    stubs({"ok": False, "reason": "x"})
    assert "genre" not in run(src)[0]
    src2 = album(tmp_path / "b", [(1, "첫 노래", "Example Group", None)], aa="Various Artists", genre="Asian Music")
    stubs(tracks_result=apple_tracks({1: ("첫 노래", "notExplicit", False, "K-Pop")}))
    assert "genre" not in run(src2)[0]  # a batch mixes acts: no album-wide K-Pop


@pytest.mark.parametrize(
    "library, apple, korean, want, why",
    [
        ("Rock", "Pop", False, "Rock", "your library's usual genre for this artist"),
        (None, "Pop", False, "Pop", "Apple's genre"),
        (None, None, True, "K-Pop", "Korean act"),
        (None, None, False, None, "Apple's genre"),
        ("Asian Music", None, True, "K-Pop", "your library's usual genre"),
    ],
)
def test_a_missing_genre_is_filled(tmp_path, stubs, library, apple, korean, want, why):
    aa = "에이 그룹" if korean else "Example Artist"
    src = album(tmp_path / "a", [(1, "First Song", None, None)], aa=aa, genre=None)
    stubs(apple_album({1: ("First Song", "notExplicit")}, genre=apple) if apple else {"ok": False, "reason": "x"})
    asked = []
    lg = (lambda a: asked.append(a) or (library, [library])) if library else None
    opts, _, log = run(src, library_genre=lg)
    assert opts.get("genre") == want and f"genre missing in the files -> {want} ({why}" in log
    assert asked == ([aa] if library else [])


def test_a_genre_given_by_the_caller_wins(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], genre=None)
    stubs({"ok": False, "reason": "x"})
    assert run(src, genre_arg="Jazz")[0]["genre"] == "Jazz"


def test_mixed_genres_keep_each_tracks_own(tmp_path, stubs):
    src = album(
        tmp_path / "a",
        [(1, "First Song", None, "Pop"), (2, "Second Song", None, "Rock"), (3, "Third Song", None, "Pop")],
    )
    stubs({"ok": False, "reason": "x"})
    opts, _, log = run(src)
    assert "genre" not in opts and "genres vary across the album (2 kinds); each track keeps its own" in log
    album(tmp_path / "b", [(1, "First Song", None, "Pop"), (2, "Second Song", None, "Rock")])
    make_track(
        tmp_path / "b",
        "03 No Genre.mp3",
        [
            TIT2(encoding=3, text="No Genre"),
            TPE1(encoding=3, text="Example Artist"),
            TPE2(encoding=3, text="Example Artist"),
            TALB(encoding=3, text="Album One"),
            TRCK(encoding=3, text="3"),
        ],
    )
    _, _, log = run(tmp_path / "b")
    assert "and tracks without one get 'Pop'" in log


# ---- the cleaner's options --------------------------------------------------------------------------------------


def test_options_carry_the_rules(tmp_path, stubs):
    src = album(tmp_path / "a", [(1, "First Song", None, None)], aa="DJ Example")
    stubs({"ok": False, "reason": "x"})
    r = rules(
        feat_in_title=False,
        feat_separators=[";", "/"],
        guest_out_of_artist=False,
        explicit_filename={"skip_album_artist_prefixes": ["DJ "]},
        tag_policy={"keep_when_present": ["lyrics"]},
    )
    opts, _, _ = run(src, r)
    assert opts == {
        "feat_in_title": False,
        "feat_separators": [";", "/"],
        "guest_out_of_artist": False,
        "titles": {},
        "explicit": [],
        "rename_marked": False,
        "keep_optional": ["lyrics"],
        "share_cover": True,
    }
    opts, _, _ = run(src, rules(tag_policy={}))
    assert opts["rename_marked"] is True and opts["keep_optional"] == ["lyrics", "composer", "sort"]


def test_local_tracks_reads_numbers_titles_and_lengths(tmp_path):
    src = album(
        tmp_path / "a", [(3, "Third Song", "Example Artist; Guest", None), (None, "Loose Song", None, None)], cover=True
    )
    got = albumcheck.local_tracks(src)
    assert [(t["file"], t["n"], t["title"], t["artist"], t["has_cover"]) for t in got] == [
        ("03 Third Song.mp3", 3, "Third Song", "Example Artist; Guest", True),
        ("Loose Song.mp3", None, "Loose Song", "Example Artist", True),
    ]
    assert all(abs(t["duration"] - 1.567) < 0.01 for t in got)


def test_local_tracks_read_titles_as_the_cleaner_writes_them(tmp_path):
    """An underscore for an apostrophe is fixed before the lookups, so Apple and the lyrics are asked "We'll Go"."""
    src = album(tmp_path / "a", [(1, "We_ll Go", None, None), (2, "Some_Name", None, None)])
    assert [t["title"] for t in albumcheck.local_tracks(src)] == ["We'll Go", "Some_Name"]


@pytest.mark.parametrize(
    "artist, first",
    [
        ("A; B", "A"),
        ("A & B", "A"),
        ("A, B", "A"),
        ("A x B", "A"),
        ("A feat. B", "A"),
        ("A Feat B", "A"),
        ("Axe", "Axe"),
        ("", ""),
        (None, ""),
    ],
)
def test_first_artist(artist, first):
    assert albumcheck.first_artist(artist) == first


# ---- folders the cleaner will refuse: decide must still finish, so the cleaner's own message is what you see ----


def test_a_folder_with_two_album_names_is_looked_up_and_read_track_by_track(tmp_path, stubs):
    """Found by SA-9 (28 Nov): such a folder was looked up track by track but the answer read as an album's, which
    raised KeyError 'collection' whenever Apple found a track. The cleaner then refuses the folder by name."""
    src = album(tmp_path / "a", [(1, "First Song", None, None)], name="Album One")
    album(src, [(2, "Second Song", None, None)], name="Another Album")
    calls = stubs(tracks_result=apple_tracks({1: ("First Song", "notExplicit", False, "Pop")}))
    _, s, log = run(src)
    assert calls["album"] == [] and calls["tracks"] == [([1, 2], "us")]
    assert "track by track" in log and s["catalog"]["ok"]


def test_an_unnumbered_track_with_strong_lyrics_does_not_crash_the_check(tmp_path, stubs):
    """Found by SA-9 (28 Nov): formatting the missing number raised TypeError, hiding the cleaner's clear
    "no track number" message."""
    src = album(tmp_path / "a", [(1, "First Song", None, None), (None, "Loose Song", None, None)])
    stubs(lyrics=lyrics_by_title({"Loose Song": strong()}))
    _, _, log = run(src)
    assert "Loose Song" in log and "--" in log
