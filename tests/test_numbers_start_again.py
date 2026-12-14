"""Track numbers that start again partway (13 Dec 2026), from a real album: Fever XXV Anniversary Edition, 23 songs
named "01 - More More More.mp3" to "23 - Come Into My World (Fischerspooner Mix).mp3", every one tagged disc 1, the
first 12 numbered 01 to 12 and the other 11 numbered 01 to 11 again. The import stopped with "2 songs are numbered
01" for each of 01 to 11, and Apple's album wasn't found: its name, "Fever (XXV Edition)", lost its edition as the
folder's "Fever XXV Anniversary Edition" didn't (0.29 alike, 0.6 needed), and with repeated numbers only 12 songs
were found one by one. Now the album is numbered straight through (by disc where the songs' disc numbers differ,
else by the numbers their file names start with), and an edition named without brackets is left out when an album
is matched to Apple's."""

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from mutagen.id3 import ID3, TALB, TCON, TIT2, TPE1, TPE2, TPOS, TRCK, TYER

from conftest import make_track
from pomona.core import albumcheck, catalog, tagclean
from pomona.jobs import concerns

FEVER_1 = ["More More More", "Love At First Sight", "Can't Get You Out Of My Head", "Fever", "Give It To Me"]
FEVER_2 = ["Can't Get Blue Monday Out Of My Head", "Boy", "Rendezvous At Sunset"]


def song(folder: Path, name: str, title: str, trck: str, tpos: str | None = "1") -> None:
    frames = [
        TIT2(encoding=3, text=title),
        TPE1(encoding=3, text="Kylie Minogue"),
        TPE2(encoding=3, text="Kylie Minogue"),
        TALB(encoding=3, text="Fever XXV Anniversary Edition"),
        TRCK(encoding=3, text=trck),
        TCON(encoding=3, text="Pop"),
        TYER(encoding=3, text="2026"),
    ]
    if tpos:
        frames.append(TPOS(encoding=3, text=tpos))
    make_track(folder, name, frames)


def fever(tmp_path: Path, by_disc: bool = False) -> Path:
    """The album's shape, 5 + 3 songs: file names numbered straight through, the tags starting again at 01 (on disc
    1 throughout, as the real one; or by_disc: on discs 1 and 2, with names that don't number them)."""
    src = tmp_path / "Kylie Minogue - Fever XXV Anniversary Edition (2026) 320kbps"
    for i, title in enumerate(FEVER_1, 1):
        song(src, f"{'1-' if by_disc else ''}{i:02d} - {title}.mp3", title, f"{i:02d}")
    for i, title in enumerate(FEVER_2, 1):
        n = i if by_disc else len(FEVER_1) + i
        song(src, f"{'2-' if by_disc else ''}{n:02d} - {title}.mp3", title, f"{i:02d}", "2" if by_disc else "1")
    return src


def numbers(rep, out: Path) -> dict[str, str]:
    return {t["file"]: str(ID3(out / t["out_file"], translate=False)["TRCK"]) for t in rep["tracks"]}


# ---- numbering ----------------------------------------------------------------------------------------------------


def test_the_file_names_number_an_album_whose_numbers_start_again(tmp_path):
    src = fever(tmp_path)
    p = tagclean.plan_album(src)
    assert p["issues"] == [] and p["numbers"]["06 - Can't Get Blue Monday Out Of My Head.mp3"] == 6
    assert p["conformed"] == [
        "track numbers 1 to 8 as the file names number them: the songs' own numbers start again at 01 from the "
        "song named 06"
    ]
    out = tmp_path / "out"
    rep = tagclean.clean_album(src, out)
    got = numbers(rep, out)
    assert sorted(got.values()) == [f"{i:02d}" for i in range(1, 9)]
    assert got["06 - Can't Get Blue Monday Out Of My Head.mp3"] == "06" and got["08 - Rendezvous At Sunset.mp3"] == "08"
    track = next(t for t in rep["tracks"] if t["file"].startswith("07 "))
    assert "TRCK: '02' -> '07'" in track["changes"]
    assert all("TPOS" not in ID3(out / t["out_file"]) for t in rep["tracks"])  # the disc number goes, as ever


def test_the_disc_numbers_number_it_when_they_differ(tmp_path):
    src = fever(tmp_path, by_disc=True)
    p = tagclean.plan_album(src)
    assert p["issues"] == []
    assert p["conformed"] == ["track numbers 1 to 8 straight through, by disc (disc 2 from 6); the disc numbers go"]
    out = tmp_path / "out"
    got = numbers(tagclean.clean_album(src, out), out)
    assert got["2-01 - Can't Get Blue Monday Out Of My Head.mp3"] == "06" and got["1-05 - Give It To Me.mp3"] == "05"
    assert sorted(got.values()) == [f"{i:02d}" for i in range(1, 9)]


def test_a_shorter_first_disc_counts_by_its_highest_number(tmp_path):
    src = tmp_path / "Album"
    song(src, "a.mp3", "One", "01", "1")
    song(src, "b.mp3", "Three", "03", "1")  # disc 1's 02 isn't here: disc 2 still follows its 03
    song(src, "c.mp3", "Again", "01", "2")
    p = tagclean.plan_album(src)
    assert p["numbers"] == {"a.mp3": 1, "b.mp3": 3, "c.mp3": 4}


@pytest.mark.parametrize(
    "names, trcks",
    [
        (["01 A.mp3", "02 B.mp3", "03 C.mp3"], ["01", "02", "02"]),  # a number repeated next to itself, not a restart
        (["A.mp3", "02 B.mp3", "03 C.mp3"], ["01", "02", "01"]),  # a file name without a number
        (["01 A.mp3", "01 B.mp3", "03 C.mp3"], ["01", "02", "01"]),  # file names numbering two songs alike
    ],
)
def test_numbers_that_repeat_any_other_way_still_stop_the_album(tmp_path, names, trcks):
    src = tmp_path / "Album"
    for name, trck in zip(names, trcks, strict=True):
        song(src, name, name[:-4], trck)
    p = tagclean.plan_album(src)
    assert p["conformed"] == [] and not set(p["numbers"]) & set(names)
    out = tmp_path / "out"
    rep = tagclean.clean_album(src, out)
    sent = [{"n": int(numbers(rep, out)[n]), "path": n, "action": "add"} for n in names]
    assert [c["code"] for c in concerns.concerns({"actions": sent}, None)] == ["duplicate_numbers"]


def test_unique_numbers_stay_as_they_are_on_any_disc(tmp_path):
    src = tmp_path / "Album"
    song(src, "01 A.mp3", "A", "01", "1")
    song(src, "13 B.mp3", "B", "13", "2")  # disc 2 numbered on from disc 1 already: nothing to add
    p = tagclean.plan_album(src)
    assert p["numbers"] == {} and p["conformed"] == []


def test_a_selection_is_numbered_within_its_whole_album(tmp_path):
    src = fever(tmp_path)
    picked = tmp_path / "picked"
    for name in ("07 - Boy.mp3", "08 - Rendezvous At Sunset.mp3"):
        (picked / name).parent.mkdir(exist_ok=True)
        (picked / name).write_bytes((src / name).read_bytes())
    p = tagclean.plan_album(picked, {"source_folder": str(src)})
    assert p["numbers"] == {
        "07 - Boy.mp3": 7,
        "08 - Rendezvous At Sunset.mp3": 8,
    }  # the album's other songs repeat 01, 02


def test_the_checks_number_the_songs_as_the_cleaner_will(tmp_path):
    src = fever(tmp_path)
    lines: list[str] = []
    _opts, summary = albumcheck.decide(
        src, {"catalog": {"enabled": False}}, cache_dir=tmp_path / "cache", log=lines.append, source=src
    )
    assert any("as the file names number them" in x for x in summary["notes"])
    local = albumcheck.local_tracks(src)
    assert sorted(t["n"] for t in local) == [1, 1, 2, 2, 3, 3, 4, 5]  # as tagged; decide renumbers its own copy


# ---- the Apple catalogue ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, key",
    [
        ("Fever XXV Anniversary Edition", "fever"),
        ("Fever (XXV Edition)", "fever"),
        ("Lover Deluxe Edition", "lover"),
        ("Midnights - Special Edition", "midnights"),
        ("Purple Rain Deluxe - Expanded Edition", "purple rain"),
        ("Back To Black 10th Anniversary Edition", "back to black"),
        ("Mix Edition", "mix"),  # a lower-case "mix" is no Roman numeral
        ("Edition", "edition"),  # only an edition word: the name stays
        ("Revival", "revival"),
    ],
)
def test_an_edition_named_without_brackets_is_left_out_when_matching_apple(name, key):
    assert catalog.match_key(name) == key


def test_but_not_when_telling_albums_apart():
    assert catalog.album_key("Fever XXV Anniversary Edition") != catalog.album_key("Fever")


def test_the_album_is_found_on_apple_by_its_edition_free_name(monkeypatch, tmp_path):
    """Apple's answers as they came on 13 Dec 2026, cut down: the album search, the artist's album list and the
    album's songs (one disc, numbered 1 to 23 as the file names are)."""
    xxv = {
        "wrapperType": "collection",
        "collectionId": 6842595644,
        "collectionName": "Fever (XXV Edition)",
        "artistName": "Kylie Minogue",
        "artistId": 1,
        "collectionExplicitness": "notExplicit",
        "trackCount": 8,
    }
    fever01 = {**xxv, "collectionId": 697404588, "collectionName": "Fever", "trackCount": 14}
    titles = FEVER_1 + FEVER_2

    def get_json(url, cache_dir):
        q = parse_qs(urlparse(url).query)
        if "id" in q and q.get("entity") == ["song"]:
            if q["id"] == ["6842595644"]:
                return {
                    "results": [
                        xxv,
                        *(
                            {"wrapperType": "track", "kind": "song", "trackNumber": i, "discNumber": 1, "trackName": t}
                            for i, t in enumerate(titles, 1)
                        ),
                    ]
                }
            return {"results": [fever01]}
        return {"results": [xxv, fever01]}

    monkeypatch.setattr(catalog, "get_json", get_json)
    local = [{"n": i, "title": t, "artist": "Kylie Minogue", "duration": None} for i, t in enumerate(titles, 1)]
    res = catalog.lookup_album("Kylie Minogue", "Fever XXV Anniversary Edition", local, tmp_path, "us")
    assert res["ok"], res["reason"]
    assert res["collection"]["name"] == "Fever (XXV Edition)" and res["unmatched"] == []
    assert res["tracks"][6]["apple_number"] == 6 and res["tracks"][6]["apple_title"] == FEVER_2[0]
