"""Albums whose songs sit below their folder (core/albumfolder.py, 14 Dec 2026): in disc folders ("CD1", "Disc 2"), in
the one album folder another wraps, or several albums in one folder (a two-part album, a discography, a weekly pack).
Each is listed in Ready to import, imported and filed as the owner sees it: an album of discs or a wrapper as its
outer folder, each album of a folder of several on its own. Only made-up albums."""

import json
import os
from pathlib import Path

import pytest
from mutagen.id3 import ID3

from pomona import config, drops, jobs, zips
from pomona.core import albumcheck, albumfolder, albumfolders
from pomona.plugins.auto_import import filing, listing
from pomona.plugins.auto_import import rows as ready_rows
from sim import album_folder


@pytest.fixture
def library(tmp_path):
    """A music folder with new (the incoming folder) and done in it, filing on, and Apple's catalogue off."""
    root = tmp_path / "music"
    (root / "new").mkdir(parents=True)
    (root / "done").mkdir()
    offline = {"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}
    config.RULES.write_text(json.dumps({"library_roots": [str(root)], **offline}), encoding="utf-8")
    config.save_settings({"file_done": True, "file_from": str(root / "new"), "file_to": str(root / "done")})
    return root


def _discs(folder: Path, names: list[str], titles=("Opening", "Closing"), album="Two Discs", **kw) -> Path:
    """An album in disc folders: each disc numbered from 01 again, as a second disc's songs usually are."""
    for i, name in enumerate(names):
        album_folder(folder / name, [f"{t} {i + 1}" for t in titles], album=album, **kw)
    return folder


def _send(folder: Path, **params) -> jobs.Job:
    return jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(folder), **params}))


def _track(path: Path) -> int:
    """A song's track number as its file's tag has it now."""
    return int(str(ID3(path).get("TRCK")).split("/")[0])


# ---- the shapes ---------------------------------------------------------------------------------------------------
def test_sixteen_discs_are_one_album_in_number_order(tmp_path):
    album = _discs(tmp_path / "Box Set", [f"CD{n}" for n in range(1, 17)], titles=["Song"])
    found = albumfolder.disc_folders(album)
    assert [d.name for d in found] == [f"CD{n}" for n in range(1, 17)]  # CD2 before CD10, not by name
    assert [s.disc for s in albumfolder.songs(album)] == list(range(1, 17))
    assert albumfolder.is_album(album) and albumfolder.spread(album)


@pytest.mark.parametrize(
    "names",
    [
        ["Disc 1", "Disc 2"],
        ["CD 01", "CD 02", "CD 03", "CD 04", "CD 05"],
        ["Disc 1 - Original Album - 2024 Remaster", "Disc 2 - Bonus Tracks"],
        ["CD1 - Night & Day", "CD2 - Funk & Soul"],
        ["disc_1", "DISK2"],
    ],
)
def test_disc_folders_go_by_the_number_their_names_give(tmp_path, names):
    album = _discs(tmp_path / "Album", names, titles=["Song"])
    assert [s.disc for s in albumfolder.songs(album)] == list(range(1, len(names) + 1))


def test_folders_beside_the_discs_and_inside_them_without_songs_are_passed_over(tmp_path):
    album = _discs(tmp_path / "Album", ["CD1", "CD2"])
    for extra in ("info", "Box covers", "Scans"):
        (album / extra).mkdir()
        (album / extra / "front.jpg").write_bytes(b"j")
    (album / "CD1" / "Artwork").mkdir()
    (album / "CD1" / "Artwork" / "back.jpg").write_bytes(b"j")
    assert [d.name for d, _n in albumfolder.parts(album)] == ["CD1", "CD2"]
    assert len(albumfolder.songs(album)) == 4


def test_a_folder_with_songs_of_its_own_is_that_album_as_ever(tmp_path):
    album = album_folder(tmp_path / "Album", ["One", "Two"])
    album_folder(album / "CD1", ["Hidden Extra"])  # a disc beside its own songs: not looked into
    assert albumfolder.parts(album) == [(album, 0)] and not albumfolder.spread(album)
    assert [s.path.name for s in albumfolder.songs(album)] == ["01 One.mp3", "02 Two.mp3"]


def test_songs_in_a_folder_that_isnt_a_disc_make_it_no_album_of_discs(tmp_path):
    album = _discs(tmp_path / "Album", ["CD1"])
    album_folder(album / "Bonus", ["Extra"])
    assert albumfolder.disc_folders(album) == []
    assert albumfolder.albums_in(album) == [album / "Bonus", album / "CD1"]  # two albums, as a folder of several


def test_a_wrapper_is_the_album_it_wraps(tmp_path):
    outer = tmp_path / "Download 2024"
    inner = album_folder(outer / "Example Artist - Album One (2024)", ["One", "Two"])
    (outer / "notes.txt").write_text("x", encoding="utf-8")
    assert albumfolder.parts(outer) == [(inner, 0)] and albumfolder.spread(outer)
    wrapped_discs = _discs(tmp_path / "Wrapped" / "Album", ["CD1", "CD2"])
    assert [n for _d, n in albumfolder.parts(wrapped_discs.parent)] == [1, 2]


def test_a_wrapper_whose_inner_folder_has_no_songs_is_no_album(tmp_path):
    outer = tmp_path / "Outer"
    (outer / "Inner").mkdir(parents=True)
    (outer / "Inner" / "cover.jpg").write_bytes(b"j")
    assert not albumfolder.is_album(outer) and albumfolder.songs(outer) == []
    assert albumfolders.summary(outer) is None


def test_pomonas_own_and_hidden_folders_are_never_albums_nor_discs(tmp_path):
    outer = tmp_path / "Outer"
    album_folder(outer / "_to_delete", ["Gone"])
    album_folder(outer / ".hidden", ["Hidden"])
    assert not albumfolder.is_album(outer)
    album = _discs(tmp_path / "Album", ["CD1"])
    album_folder(album / "_to_delete", ["Gone"])
    assert [d.name for d, _n in albumfolder.parts(album)] == ["CD1"]


def test_a_folder_of_several_albums_is_no_album(tmp_path):
    pack = tmp_path / "Use It Twice"
    one = album_folder(pack / "Use It Twice I", ["One"], album="Use It Twice I")
    two = _discs(pack / "Use It Twice II", ["CD1", "CD2"], album="Use It Twice II")
    assert not albumfolder.is_album(pack) and albumfolder.albums_in(pack) == [one, two]


def test_the_checks_read_songs_across_discs_each_with_its_disc_and_its_own_number(tmp_path):
    album = tmp_path / "Album"
    for n in (2, 1):  # made out of order: read in disc order all the same
        album_folder(album / f"CD{n}", [f"Opening {n}", f"Closing {n}"], album="Two Discs")
    local = albumcheck.local_tracks(album)
    assert [(t["file"], t["disc"], t["n"]) for t in local] == [
        ("CD1/01 Opening 1.mp3", 1, 1),
        ("CD1/02 Closing 1.mp3", 1, 2),
        ("CD2/01 Opening 2.mp3", 2, 1),
        ("CD2/02 Closing 2.mp3", 2, 2),
    ]


# ---- Ready to import ----------------------------------------------------------------------------------------------
def test_ready_to_import_lists_each_shape_as_the_owner_sees_it(library):
    new = library / "new"
    _discs(new / "Two Discs", ["CD1", "CD2"], album="Two Discs")
    album_folder(new / "Wrapper" / "Example Artist - Wrapped (2024)", ["One", "Two", "Three"], album="Wrapped")
    album_folder(new / "Use It Twice" / "Use It Twice I", ["One"], album="Use It Twice I")
    _discs(new / "Use It Twice" / "Use It Twice II", ["CD1", "CD2"], album="Use It Twice II", titles=["Song"])
    (new / "Use It Twice" / "Booklet").mkdir()
    rows = {a["name"]: a for a in listing.waiting(new, None)["albums"]}
    assert {n: (a["songs"], a["album"], a["within"]) for n, a in rows.items()} == {
        "Two Discs": (4, "Two Discs", ""),
        "Wrapper": (3, "Wrapped", ""),
        "Use It Twice I": (1, "Use It Twice I", "Use It Twice"),
        "Use It Twice II": (2, "Use It Twice II", "Use It Twice"),
    }
    assert rows["Two Discs"]["path"] == str(new / "Two Discs") and rows["Wrapper"]["path"] == str(new / "Wrapper")
    assert ready_rows._new_sub(rows["Use It Twice II"]).endswith("in Use It Twice")
    assert "in " not in ready_rows._new_sub(rows["Two Discs"])


def test_the_albums_in_a_working_folder_arent_listed(library):
    new = library / "new"
    album_folder(new / "_cleaning batch" / "First", ["One"], album="First")
    album_folder(new / "_cleaning batch" / "Second", ["Two"], album="Second")
    album_folder(new / "_download batch", ["Loose"], album="Loose")  # songs of its own: listed, as ever
    assert [a["name"] for a in listing.waiting(new, None)["albums"]] == ["_download batch"]


def test_a_song_added_to_a_disc_is_counted(library):
    album = _discs(library / "new" / "Two Discs", ["CD1", "CD2"])
    assert albumfolders.summary(album).songs == 4
    album_folder(album / "CD2", ["Late Arrival"], album="Two Discs", first=3)
    assert albumfolders.summary(album).songs == 5


def test_a_chart_line_naming_the_outer_folder_keeps_each_album_in_it_out(api, library):
    """A weekly pack's folder is what the Archive plugin's chart folders name; the weeks in it are kept out with it."""
    app, _port, req = api
    pack = library / "new" / "Billboard Hot 100 Singles Chart Pack"
    for week in ("Week 1", "Week 2"):
        album_folder(pack / week, ["Song"], album=f"Hot 100 {week}")
    album_folder(library / "new" / "Plain Album", ["Song"], album="Plain Album")
    config.save_settings({"plugins": {"archive": {"enabled": True}}})
    out = json.loads(req("/api/plugin/auto_import/incoming", headers={"X-Token": app.token})[2])
    kept = {a["name"]: a["kept_off"] for a in out["albums"]}
    assert kept == {"Week 1": "a chart pack", "Week 2": "a chart pack", "Plain Album": None}


# ---- the import ---------------------------------------------------------------------------------------------------
def test_an_album_in_disc_folders_is_imported_as_one_numbered_straight_through(library, sim_ipod):
    album = _discs(library / "elsewhere" / "Two Discs", ["CD1", "CD2"], untidy=True)
    j = _send(album)
    assert j.state == "done" and j.verdict == "PASS", j.error
    got = [(t["title"], t["track"]) for t in sim_ipod.tracks("Two Discs")]
    assert got == [("Opening 1", 1), ("Closing 1", 2), ("Opening 2", 3), ("Closing 2", 4)]
    # the tags go back to each song where it is, in its own disc folder; nothing lands in the outer folder
    assert [_track(album / "CD2" / n) for n in ("01 Opening 2.mp3", "02 Closing 2.mp3")] == [3, 4]
    assert sorted(p.name for p in album.iterdir()) == ["CD1", "CD2"]
    assert not list((config.WORK / "selection").glob("*/*.mp3"))  # the staging copy is gone


def test_songs_of_the_same_name_on_two_discs_go_back_to_their_own_disc(library, sim_ipod):
    album = library / "elsewhere" / "Same Names"
    for i in (1, 2):
        album_folder(album / f"Disc {i}", ["Intro", f"Song {i}"], album="Same Names", untidy=True)
    j = _send(album)
    assert j.verdict == "PASS", j.error
    assert [t["track"] for t in sim_ipod.tracks("Same Names")] == [1, 2, 3, 4]
    assert _track(album / "Disc 1" / "01 Intro.mp3") == 1 and _track(album / "Disc 2" / "01 Intro.mp3") == 3


def test_a_wrapper_is_imported_from_the_folder_it_wraps(library, sim_ipod):
    outer = library / "elsewhere" / "Wrapper"
    album_folder(outer / "Album One", ["One", "Two"], album="Wrapped One")
    j = _send(outer)
    assert j.verdict == "PASS", j.error
    assert [t["title"] for t in sim_ipod.tracks("Wrapped One")] == ["One", "Two"]


def test_a_drop_imports_the_outer_folder_and_each_album_of_a_folder_of_several(library):
    new = library / "new"
    discs = _discs(new / "Two Discs", ["CD1", "CD2"])
    wrapper = new / "Wrapper"
    album_folder(wrapper / "Inner", ["One"])
    pack = new / "Pack"
    a = album_folder(pack / "A", ["One"], album="A")
    b = _discs(pack / "B", ["CD1", "CD2"], album="B")
    items = [drops.classify(str(p)) for p in (discs, wrapper, pack)]
    assert drops.plan(items).imports == [{"folder": str(f)} for f in (discs, wrapper, a, b)]
    assert zips.album_dirs(discs) == [discs]


def test_an_artists_folder_in_a_dropped_collection_is_looked_into(tmp_path):
    """Below the folder dropped, one that wraps a single album is an artist's folder: its album is imported."""
    inner = album_folder(tmp_path / "Collection" / "Some Artist" / "Album B", ["One"])
    album_folder(tmp_path / "Collection" / "Album A", ["One"])
    assert inner in zips.album_dirs(tmp_path / "Collection")


# ---- filing -------------------------------------------------------------------------------------------------------
def test_an_album_in_disc_folders_is_filed_as_its_outer_folder(library, sim_ipod):
    album = _discs(library / "new" / "Two Discs", ["CD1", "CD2"])
    (album / "Scans").mkdir()
    (album / "Scans" / "front.jpg").write_bytes(b"j")
    j = _send(album)
    assert j.verdict == "PASS", j.error
    dest = library / "done" / "Two Discs"
    assert j.result["filed"]["moved_to"] == str(dest) and not album.exists()
    assert sorted(p.name for p in dest.iterdir()) == ["CD1", "CD2", "Scans"]


def test_a_wrapper_is_filed_whole_with_no_empty_shell_left(library, sim_ipod):
    outer = library / "new" / "Wrapper"
    album_folder(outer / "Album One", ["One"], album="Wrapped One")
    j = _send(outer)
    assert j.verdict == "PASS", j.error
    assert not outer.exists() and (library / "done" / "Wrapper" / "Album One" / "01 One.mp3").is_file()


def test_each_album_of_a_folder_of_several_is_filed_and_the_folder_follows_once_empty(library, sim_ipod):
    pack = library / "new" / "Use It Twice"
    one = album_folder(pack / "Use It Twice I", ["One"], album="Use It Twice I")
    two = _discs(pack / "Use It Twice II", ["CD1", "CD2"], album="Use It Twice II", titles=["Song"])
    (pack / "info.txt").write_text("notes", encoding="utf-8")
    (pack / "Booklet").mkdir()
    assert filing.applies(one) and filing.applies(two) and not filing.applies(pack / "Booklet")
    first = _send(one)
    assert first.result["filed"]["moved_to"] == str(library / "done" / "Use It Twice I")
    assert pack.is_dir() and two.is_dir()  # its other album still waits
    second = _send(two)
    assert second.result["filed"]["moved_to"] == str(library / "done" / "Use It Twice II")
    assert not pack.exists() and (library / "done" / "Use It Twice" / "info.txt").is_file()
    assert second.log[-1].endswith("filed: moved Use It Twice to done, as no album is left in it")


def test_a_folder_of_several_with_music_left_stays(library, sim_ipod):
    pack = library / "new" / "Pack"
    one = album_folder(pack / "A", ["One"], album="A")
    album_folder(pack / "B", ["One"], album="B")
    j = _send(one)
    assert j.verdict == "PASS" and not one.exists() and (pack / "B").is_dir()
    assert not any("Pack" in line and "filed" in line for line in j.log)


# ---- the Archive plugin -------------------------------------------------------------------------------------------
def test_the_archive_plugin_reads_the_same_discs(tmp_path):
    from pomona.plugins.archive import place

    album = _discs(tmp_path / "Album", ["CD10", "CD2", "CD1"], titles=["Song"])
    (album / "Scans").mkdir()
    assert [Path(d).name for d in place.discs(album)] == ["CD1", "CD2", "CD10"]
    assert [Path(s).parent.name for s in place.songs(album)] == ["CD1", "CD2", "CD10"]
    assert place.DISC is albumfolder.DISC
    assert os.path.samefile(place.album_root(album / "CD2"), album)
