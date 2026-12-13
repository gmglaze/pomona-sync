"""Songs that disagree only in ways the album can settle (13 Dec 2026), from a real album: DIRTY BLONDE: CHEMICAL
CUT had "Bebe Rexha" as album artist on 13 songs and "Bebe Rexha & <guest>" on 4, and the genre "Dance,Musique"
(the download store's catch-all category, Music in French, after the real genre) on all 17. The import stopped on
the album artist, and the iPod would have shown "Dance,Musique". The album artist most songs have wins when every
other one is it with a guest credited; a store's category is dropped from the genre. Songs by different album
artists still stop the album, as before."""

from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TCON, TIT2, TPE1, TPE2, TRCK, TYER

from conftest import make_track
from pomona.core import albumcheck, tagclean

RULES = {"catalog": {"enabled": False}}


def song(folder: Path, n: int, title: str, album_artist: str, genre: str = "Dance,Musique", year: str = "") -> None:
    frames = [
        TIT2(encoding=3, text=title),
        TPE1(encoding=3, text=album_artist),
        TPE2(encoding=3, text=album_artist),
        TALB(encoding=3, text="Album One: Extended Cut"),
        TRCK(encoding=3, text=str(n)),
        TCON(encoding=3, text=genre),
    ]
    if year:
        frames.append(TYER(encoding=3, text=year))
    make_track(folder, f"1 {n:02d} {title}.mp3", frames)


def album(tmp_path: Path) -> Path:
    src = tmp_path / "Nova - Album One"
    song(src, 1, "Intro", "Nova")
    song(src, 2, "Together", "Nova & Guest Star", year="2026")
    song(src, 3, "Alone", "Nova", year="2026")
    song(src, 4, "Duet", "Nova feat. Another Guest", year="2026")
    song(src, 5, "Finale", "Nova", year="2026")
    return src


# ---- the lead album artist --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "counts, want",
    [
        (  # the album this came from
            {
                "Bebe Rexha": 13,
                "Bebe Rexha & Faithless": 1,
                "Bebe Rexha & Punctual": 1,
                "Bebe Rexha & Dhurata Dora": 1,
                "Bebe Rexha & David Guetta": 1,
            },
            "Bebe Rexha",
        ),
        (
            {
                "Nova": 2,
                "Nova feat. Guest": 1,
                "Nova ft. Guest": 1,
                "Nova (with Guest)": 1,
                "Nova, Guest": 1,
                "Nova x Guest": 1,
                "Nova and Guest": 1,
                "Nova; Guest": 1,
            },
            "Nova",
        ),
        ({"Nova": 1, "NOVA & Guest": 1}, "Nova"),  # as common as the guest credit, and case aside the same name
        ({"Nova": 1}, None),  # one value: nothing to settle
        ({"Nova": 2, "Other": 1}, None),  # different artists
        ({"Nova": 3, "Novak": 1}, None),  # a name that merely starts the same
        ({"Nova": 3, "Novax Band": 1}, None),  # "x" with no space before it is part of a name
        ({"Nova": 1, "Nova & Guest": 3}, None),  # most songs credit the pair: not the lead's album to settle
        ({"Nova": 2, "Nova & Guest": 1, "Other": 1}, None),
        ({"Simon & Garfunkel": 3, "Simon & Garfunkel feat. Guest": 1}, "Simon & Garfunkel"),  # a duo stays a duo
    ],
)
def test_the_lead_album_artist(counts, want):
    assert tagclean.lead_album_artist(counts) == want


# ---- the genre --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, want",
    [
        ("Dance,Musique", "Dance"),
        ("Dance, Music", "Dance"),
        ("Pop; Musik; Rock", "Pop, Rock"),
        ("Música", None),  # only the store's category: no genre at all
        ("Musique", None),
        ("Pop, Rock", "Pop, Rock"),  # nothing to drop: as it is
        ("Dance/Electronic", "Dance/Electronic"),
        ("Hip-Hop/Rap", "Hip-Hop/Rap"),
        ("  Pop  ", "Pop"),
        ("", None),
        (None, None),
    ],
)
def test_a_stores_category_is_no_genre(text, want):
    assert tagclean.real_genre(text) == want


# ---- the plan and the cleaned songs -----------------------------------------------------------------------------


def test_the_album_gets_the_lead_artist_and_the_real_genre(tmp_path):
    src = album(tmp_path)
    p = tagclean.plan_album(src)
    assert (p["album_artist"], p["genre"], p["year"], p["issues"]) == ("Nova", "Dance", "2026", [])
    assert p["conformed"] == [
        'album artist "Nova", which 3 of the songs have; the other 2 credit a guest too '
        "(Nova & Guest Star, Nova feat. Another Guest), and keep them as their artist"
    ]
    assert p["filled"] == []
    rep = tagclean.clean_album(src, tmp_path / "out")
    got = {t["file"]: (t, ID3(tmp_path / "out" / t["out_file"], translate=False)) for t in rep["tracks"]}
    for _, t in got.values():
        assert (str(t["TPE2"]), str(t["TCON"]), str(t["TYER"])) == ("Nova", "Dance", "2026")
        assert "TPOS" not in t
    track, t = got["1 02 Together.mp3"]
    assert str(t["TPE1"]) == "Nova & Guest Star"  # the song keeps its guest as its artist
    assert "TPE2: 'Nova & Guest Star' -> 'Nova'" in track["changes"]
    assert "TCON: 'Dance,Musique' -> 'Dance'" in track["changes"]
    track, t = got["1 01 Intro.mp3"]
    assert "year: None -> '2026'" in track["changes"]  # the one song without a year gets the album's


def test_songs_by_different_album_artists_still_stop_the_album(tmp_path):
    src = tmp_path / "Mixed"
    song(src, 1, "One", "Nova")
    song(src, 2, "Two", "Nova")
    song(src, 3, "Three", "Other Artist")
    p = tagclean.plan_album(src)
    assert p["album_artist"] is None and p["conformed"] == []
    assert any("album artist not identical" in x for x in p["issues"])
    with pytest.raises(ValueError, match="album artist not identical"):
        tagclean.clean_album(src, tmp_path / "out")


def test_a_genre_that_is_only_a_stores_category_is_a_missing_one(tmp_path):
    src = tmp_path / "Nova - Album One"
    song(src, 1, "One", "Nova", genre="Musique")
    song(src, 2, "Two", "Nova", genre="Musique")
    p = tagclean.plan_album(src)
    assert (p["genre"], p["genre_fill"]) == (None, None)
    assert "genre missing on every track; give a default" in p["issues"]  # then the library's or Apple's, as ever


def test_a_mixed_album_keeps_each_songs_genre_without_the_category(tmp_path):
    src = tmp_path / "_batch"
    song(src, 1, "One", "Nova", genre="Dance,Musique")
    song(src, 2, "Two", "Nova", genre="Pop, Musique")
    p = tagclean.plan_album(src)
    assert p["mixed_genres"] and p["genres"] == {"Dance": 1, "Pop": 1}
    rep = tagclean.clean_album(src, tmp_path / "out")
    got = {t["file"]: str(ID3(tmp_path / "out" / t["out_file"])["TCON"]) for t in rep["tracks"]}
    assert got == {"1 01 One.mp3": "Dance", "1 02 Two.mp3": "Pop"}


def test_the_checks_note_the_lead_artist(tmp_path):
    src = album(tmp_path)
    lines: list[str] = []
    _opts, summary = albumcheck.decide(src, RULES, cache_dir=tmp_path / "cache", log=lines.append, source=src)
    assert any(
        x.startswith('The songs differed only by a guest, so the album gets: album artist "Nova"')
        for x in summary["notes"]
    )
    assert any(x.startswith('songs differed only by a guest: album artist "Nova"') for x in lines)
