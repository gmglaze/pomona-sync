"""Where an album on the iPod is on this PC (pomona/localcopies.py, 5 Dec 2026): its folder in the music folders, and
which file each song is, so a scan can be asked for from any album or song in the window."""

import json
from pathlib import Path

import pytest

from pomona import config, jobs, localcopies
from pomona.plugins import registry
from sim import album_folder


@pytest.fixture
def music(tmp_path):
    """Filing's incoming and done folders, with albums in them (one a level deeper), and nothing found before."""
    new, done = tmp_path / "Music" / "new", tmp_path / "Music" / "done"
    new.mkdir(parents=True)
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")]}), encoding="utf-8")
    album_folder(done / "Example Artist" / "Album One (2024)", titles=("First Song", "Second Song (feat. Guest)"))
    album_folder(done / "Album Two", album="Album Two", album_artist="Other Artist", titles=("Alpha", "Beta"))
    album_folder(new / "Album Three", album="Album Three", titles=("Gamma",))
    config.save_settings({"file_from": str(new), "file_to": str(done)})
    localcopies.forget()
    yield tmp_path / "Music"
    localcopies.forget()


def test_an_album_is_found_by_its_tags_in_the_music_folders(music):
    m = jobs.Manager(fake_device=True)
    one = music / "done" / "Example Artist" / "Album One (2024)"
    assert localcopies.find_folder(m, "Album One", "Example Artist") == one
    assert localcopies.find_folder(m, "album two", "OTHER ARTIST") == music / "done" / "Album Two"  # case aside
    assert localcopies.find_folder(m, "Album Three", "Example Artist") == music / "new" / "Album Three"
    assert localcopies.find_folder(m, "Album One", "Someone Else") is None  # the album artist counts too
    assert localcopies.find_folder(m, "", "") is None


def test_what_was_found_is_kept_a_while_and_a_folder_gone_is_looked_for_again(music, monkeypatch):
    m = jobs.Manager(fake_device=True)
    looks = []
    real = localcopies._search
    monkeypatch.setattr(localcopies, "_search", lambda *a: looks.append(a) or real(*a))
    first = localcopies.find_folder(m, "Album Two", "Other Artist")
    assert localcopies.find_folder(m, "Album Two", "Other Artist") == first and len(looks) == 1
    first.rename(first.with_name("Album Two (moved)"))
    assert localcopies.find_folder(m, "Album Two", "Other Artist") == music / "done" / "Album Two (moved)"
    assert len(looks) == 2


def test_the_folder_an_album_was_last_sent_from_comes_first(music, tmp_path, monkeypatch):
    sent = album_folder(tmp_path / "elsewhere" / "Album One", titles=("First Song",))
    monkeypatch.setattr(localcopies.imports, "folders", lambda m: {"album one\x1fexample artist": str(sent)})
    assert localcopies.find_folder(jobs.Manager(fake_device=True), "Album One", "Example Artist") == sent


def test_each_song_is_matched_to_its_file_by_number_and_title(music):
    folder = music / "done" / "Example Artist" / "Album One (2024)"
    songs = [
        {"id": "1", "title": "First Song", "track": 1, "disc": 0},
        {"id": "2", "title": "Second Song EXPLICIT", "track": 2},  # marked on the iPod: still the same song
        {"id": "3", "title": "First Song", "track": 7},  # numbered differently: its title is still one file's
        {"id": "4", "title": "Not Here", "track": 1},
    ]
    got = localcopies.match_files(folder, songs)
    first, second = "01 First Song.mp3", "02 Second Song (feat. Guest).mp3"
    assert got == {"1": first, "2": second, "3": first, "4": None}
    assert localcopies.match_files(music / "nowhere", songs[:1]) == {"1": None}


def test_the_music_folders_are_filing_s_and_the_library_roots_each_once(music, monkeypatch):
    monkeypatch.setattr(config, "library_roots", lambda: [music / "done", music / "gone", music])
    assert localcopies.music_roots() == [music / "new", music / "done", music]


# ---- the archive folder: the NAS, read for scans only (5 Dec 2026) -----------------------------------------------
@pytest.fixture
def archive(music, tmp_path):
    """An archive folder outside the music folders (the NAS), with an album four levels down."""
    nas = tmp_path / "nas" / "Music"
    album_folder(
        nas / "Pop" / "Other Artist" / "2020" / "Album Four", ["Delta"], album="Album Four", album_artist="Other Artist"
    )
    config.save_settings({"archive_folder": str(nas), "plugins": {"archive": {"enabled": True}}})
    localcopies.forget()
    return nas


def test_the_archive_folder_is_a_full_path_and_read_only(music, archive, tmp_path):
    assert localcopies.archive_root() == archive
    assert registry.kept(archive / "Pop" / "x.mp3") and not registry.kept(music / "done" / "x.mp3")
    for bad in ("relative\\path", 5, "x" * 2000):
        with pytest.raises(ValueError, match="setting archive_folder"):
            config.save_settings({"archive_folder": bad})
    config.save_settings({"archive_folder": str(tmp_path / "offline")})  # a network drive may be offline when set
    config.save_settings({"archive_folder": ""})
    assert localcopies.archive_root() is None and not registry.kept(archive / "Pop")


def test_an_album_only_in_the_archive_is_found_from_its_saved_list_made_in_the_background(music, archive, monkeypatch):
    m = jobs.Manager(fake_device=True)
    want = archive / "Pop" / "Other Artist" / "2020" / "Album Four"
    first = localcopies.find_folder(m, "Album Four", "Other Artist")  # the list is being made now
    localcopies.ARCHIVE.wait()
    localcopies._folders.clear()
    assert first in (None, want) and localcopies.find_folder(m, "Album Four", "Other Artist") == want
    state = localcopies.ARCHIVE.state()
    assert (state["folder"], state["albums"], state["making"]) == (str(archive), 1, False) and state["made"]
    saved = json.loads((config.CACHE / "archive_albums.json").read_text(encoding="utf-8"))
    assert saved["root"] == str(archive) and saved["albums"][0][0] == str(want)
    walks = []
    monkeypatch.setattr(localcopies.albumfolders, "album_folders", lambda *a: walks.append(a) or [])
    localcopies.ARCHIVE = localcopies.ArchiveIndex()  # a new start: the saved list is used, the share not walked
    localcopies._folders.clear()
    assert localcopies.ARCHIVE.find(("album four", "other artist")) == want
    assert not [w for w in walks if Path(w[0]) == archive]


def test_an_archive_folder_that_is_offline_lists_nothing_and_breaks_nothing(music, tmp_path):
    config.save_settings({"archive_folder": str(tmp_path / "offline"), "plugins": {"archive": {"enabled": True}}})
    localcopies.forget()
    assert localcopies.find_folder(jobs.Manager(fake_device=True), "Album Nine", "Nobody") is None
    localcopies.ARCHIVE.wait()
    assert localcopies.ARCHIVE.state()["albums"] == 0 and not (config.CACHE / "archive_albums.json").exists()
