"""Untagged albums (7 Dec 2026): an album whose songs carry no album, album artist or track numbers at all (an
album converted from WAVs without tags, say) gets them from its folder instead of stopping the import: the album
from the folder's name, the album artist every song has (else the folder's, else Various Artists), the track
numbers in the order of the file names, and a song without an artist the album artist. Only a genre nobody can
find stops it, and History then asks the owner for one."""

from pathlib import Path

import pytest
from mutagen.id3 import ID3, TCON, TIT2, TPE2, TRCK

from conftest import make_track
from pomona import imports, server
from pomona.core import albumcheck, tagclean
from pomona.jobs import concerns
from pomona.plugins.archive import place

RULES = {"catalog": {"enabled": False}}


def untagged(folder: Path, names, frames=None) -> Path:
    for n in names:
        make_track(folder, n, (frames or {}).get(n, ()))
    return folder


def tags(p: Path) -> dict[str, str]:
    t = ID3(p)
    return {k: str(t[k]) for k in ("TALB", "TPE2", "TPE1", "TIT2", "TRCK", "TCON") if k in t}


# ---- names -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stem, want",
    [
        (
            "Thriller (Example Remix - Breakdown Version) [Heavy]",
            {"title": "Thriller (Example Remix - Breakdown Version) [Heavy]"},
        ),
        ("Example Artist - Song (Live - 2020)", {"artist": "Example Artist", "title": "Song (Live - 2020)"}),
        (
            "03 - Example Artist - Song [Edit - Short]",
            {"track": 3, "artist": "Example Artist", "title": "Song [Edit - Short]"},
        ),
    ],
)
def test_a_dash_inside_brackets_is_part_of_the_title(stem, want):
    assert tagclean.from_filename(stem) == want


@pytest.mark.parametrize(
    "name, want",
    [
        ("_Example Remixes 20221129", (None, "Example Remixes 20221129")),
        ("Example Artist - First Album (2024) Mp3 320kbps", ("Example Artist", "First Album")),
        (
            "VA - New Music Releases Week 16 of 2025 (Mp3 320kbps Songs)",
            ("Various Artists", "New Music Releases Week 16 of 2025"),
        ),
        (
            "Example Artist - Second Album (Deluxe Edition) [24Bit-44.1kHz FLAC]",
            ("Example Artist", "Second Album (Deluxe Edition)"),
        ),
        ("Orbit (2024)", (None, "Orbit")),
        ("Example Artist - Third Album FLAC", ("Example Artist", "Third Album")),
        ("Song (Remix - Short) Mp3", (None, "Song (Remix - Short)")),
        ("Mp3", (None, "Mp3")),
    ],
)
def test_the_album_a_folder_name_gives(name, want):
    assert tagclean.folder_album(name) == want


# ---- the plan --------------------------------------------------------------------------------------------------


def test_an_untagged_album_is_named_and_numbered_from_its_folder(tmp_path):
    src = untagged(tmp_path / "Example Artist - First Album (2024)", ["b song.mp3", "A song.mp3", "c song.mp3"])
    p = tagclean.plan_album(src)
    assert (p["album"], p["album_artist"]) == ("First Album", "Example Artist")
    assert p["numbers"] == {"A song.mp3": 1, "b song.mp3": 2, "c song.mp3": 3}
    assert p["filled"] == [
        'album "First Album", from the folder\'s name',
        'album artist "Example Artist", from the folder\'s name',
        "track numbers 1 to 3, in the order of the file names",
    ]
    assert p["issues"] == ["genre missing on every track; give a default"]  # the one gap nobody can fill
    rep = tagclean.clean_album(src, tmp_path / "out", {"genre": "Electronic"})
    got = {t["file"]: tags(tmp_path / "out" / t["out_file"]) for t in rep["tracks"]}
    assert got["b song.mp3"] == {
        "TALB": "First Album",
        "TPE2": "Example Artist",
        "TPE1": "Example Artist",
        "TIT2": "b song",
        "TRCK": "02",
        "TCON": "Electronic",
    }
    assert "TPE1: None -> 'Example Artist' (the album artist)" in rep["tracks"][0]["changes"]


def test_the_album_artist_is_the_one_every_song_has(tmp_path):
    src = untagged(tmp_path / "_batch", ["Nova - One.mp3", "Nova; Guest Star - Two.mp3"])
    p = tagclean.plan_album(src)
    assert (p["album"], p["album_artist"]) == ("batch", "Nova")
    assert 'album artist "Nova", the artist every song has' in p["filled"]


def test_songs_by_different_artists_are_various_artists_and_keep_their_own(tmp_path):
    src = untagged(tmp_path / "_Example Remixes 20221129", ["Nova - One.mp3", "Two (Remix).mp3"])
    p = tagclean.plan_album(src, {"genre": "Electronic"})
    assert (p["album"], p["album_artist"]) == ("Example Remixes 20221129", "Various Artists")
    rep = tagclean.clean_album(src, tmp_path / "out", {"genre": "Electronic"})
    got = {t["file"]: tags(tmp_path / "out" / t["out_file"]) for t in rep["tracks"]}
    assert got["Nova - One.mp3"]["TPE1"] == "Nova" and "TPE1" not in got["Two (Remix).mp3"]  # VA names nobody


def test_a_value_some_songs_have_is_not_a_missing_one(tmp_path):
    """Only an album none of whose songs has a value gets one: songs that disagree still stop it, and one song with
    a number makes another's missing number a real gap."""
    src = tmp_path / "Mixed"
    make_track(src, "a.mp3", [TIT2(encoding=3, text="A"), TRCK(encoding=3, text="1"), TPE2(encoding=3, text="X")])
    make_track(src, "b.mp3", [TIT2(encoding=3, text="B"), TPE2(encoding=3, text="Y"), TCON(encoding=3, text="Pop")])
    p = tagclean.plan_album(src)
    assert p["numbers"] == {} and p["album_artist"] is None
    assert any("album artist not identical" in x for x in p["issues"])
    assert p["album"] == "Mixed"  # no song had an album name at all
    with pytest.raises(ValueError, match=r"b\.mp3: no track number"):
        tagclean.clean_album(src, tmp_path / "out", {"album_artist": "X"})


def test_a_selection_is_named_and_numbered_from_its_own_album_folder(tmp_path):
    whole = untagged(tmp_path / "Example Artist - First Album", ["a.mp3", "b.mp3", "c.mp3"])
    staged = tmp_path / "work" / "selection" / "17"
    make_track(staged, "c.mp3")
    p = tagclean.plan_album(staged, {"source_folder": str(whole), "genre": "Pop"})
    assert (p["album"], p["album_artist"], p["numbers"]) == ("First Album", "Example Artist", {"c.mp3": 3})
    make_track(whole, "d.mp3", [TRCK(encoding=3, text="4")])  # another song of the album has a number
    assert tagclean.plan_album(staged, {"source_folder": str(whole), "genre": "Pop"})["numbers"] == {}


def test_the_checks_note_what_was_filled_and_number_the_songs_for_the_catalogue(tmp_path):
    src = untagged(tmp_path / "Example Artist - First Album", ["b.mp3", "a.mp3"])
    lines: list[str] = []
    opts, summary = albumcheck.decide(
        src,
        RULES,
        genre_arg="Pop",
        cache_dir=tmp_path / "cache",
        log=lines.append,
        source=src,
    )
    assert opts["source_folder"] == str(src)
    assert 'No song had it, so the album gets: album "First Album", from the folder\'s name' in summary["notes"]
    assert "no song had it: track numbers 1 to 2, in the order of the file names" in lines
    numbered = albumcheck.local_tracks(src)
    assert [t["n"] for t in numbered] == [None, None]  # the files themselves are untouched until the write-back


# ---- the import, and the owner's genre -------------------------------------------------------------------------


def test_a_missing_genre_asks_the_owner_for_one():
    (c,) = concerns.from_error("ValueError: genre missing on every track; give a default")
    assert c["ask"] == "genre" and c["reason"].endswith("choose one")
    view = {"kind": "send", "state": "failed", "error": "ValueError: genre missing on every track", "params": {}}
    e = imports.summary("u1", view, 1)
    assert (e["outcome"], e["asks"]) == ("failed", ["genre"])
    done = imports.summary("u2", {"kind": "send", "state": "failed", "error": "ValueError: not a folder"}, 2)
    assert done["asks"] == []


@pytest.mark.parametrize(
    "genre, ok",
    [(None, True), ("Electronic", True), ("", False), ("  ", False), ("x" * 61, False), ("a\nb", False), (5, False)],
)
def test_a_genre_the_window_sends_is_a_short_name(genre, ok):
    assert server._genre_ok(genre) is ok
    body = {"folder": "C:\\Music\\Album", "genre": genre}
    if ok:
        assert server._paths_in("import", body) == ["C:\\Music\\Album"]
    else:
        with pytest.raises(ValueError, match="genre must be a short name"):
            server._paths_in("import", body)


def test_new_music_releases_weeks_go_with_the_charts():
    charts = place.chart_map(place.DEFAULT_CHARTS)
    hit = place.chart_for("VA - New Music Releases Week 16 of 2025 (Mp3 320kbps Songs)", charts)
    assert hit is not None and hit[1] == ["Charts", "New Music Releases"]
