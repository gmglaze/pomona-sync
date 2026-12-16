"""Album folders (pomona/core/albumfolders.py): the album folders under a folder, an album's summary read from its first
song's tags and kept until the folder changes, and the quick match against an iPod's library. The incoming folder's list
that Auto-import shows is tests/test_auto_import_listing.py; an iPod's keep rules use the same scanner."""

import json
import os
import time

import pytest

from pomona import config
from pomona.core import albumfolders
from sim import album_folder


def _touch(folder, when):
    for p in [*folder.iterdir(), folder]:
        os.utime(p, (when, when))


@pytest.fixture
def new(tmp_path):
    """music/new with three album folders (Old, Middle, Newest by when they were added), a loose song, a folder of
    Pomona's own, a hidden one and an empty one; music is the library root and new the incoming folder."""
    root = tmp_path / "music"
    n = root / "new"
    for i, name in enumerate(("Old", "Middle", "Newest")):
        f = album_folder(n / f"{name} Folder", ["Song"], album=f"{name} Album", album_artist="Some Artist")
        _touch(f, time.time() - 3600 * (3 - i))
        # apart in when they were made too: Windows sorts by that (st_birthtime, which _touch can't set), and two made
        # within one tick of its clock tie and swap (seen 9 Dec 2026 on CI's Windows runner)
        time.sleep(0.05)
    album_folder(n / "_to_delete", ["Song"], album="Gone")
    album_folder(n / ".hidden", ["Song"], album="Hidden")
    (n / "Empty").mkdir()
    (n / "01. Some Artist - Loose.mp3").write_bytes((n / "Old Folder" / "01 Song.mp3").read_bytes())
    # Apple's catalogue off: every album is offered, so these tests are about the listing (test_ready_check.py checks
    # the albums against the catalogue)
    config.RULES.write_text(json.dumps({"library_roots": [str(root)], "catalog": {"enabled": False}}), encoding="utf-8")
    config.save_settings({"file_from": str(n)})
    return n


def test_album_folders_are_the_ones_with_songs(new):
    names = [p.name for p in albumfolders.album_folders(new)]
    assert names == ["Middle Folder", "Newest Folder", "Old Folder"]


def test_a_summary_comes_from_the_first_songs_tags_and_is_kept_until_the_folder_changes(new, monkeypatch):
    a = albumfolders.summary(new / "Old Folder")
    assert (a.album, a.album_artist, a.songs, a.name) == ("Old Album", "Some Artist", 1, "Old Folder") and a.size > 0
    reads = []
    real = albumfolders.first_tags
    monkeypatch.setattr(albumfolders, "first_tags", lambda p: reads.append(p) or real(p))
    assert albumfolders.summary(new / "Old Folder") == a and reads == []  # unchanged: not read again
    album_folder(new / "Old Folder", ["Song", "Another"], album="Old Album", album_artist="Some Artist")
    assert albumfolders.summary(new / "Old Folder").songs == 2 and len(reads) == 1
    assert albumfolders.summary(new / "Empty") is None and albumfolders.summary(new / "nowhere") is None


def test_added_is_the_folders_creation_time_where_the_system_keeps_one():
    from types import SimpleNamespace

    assert albumfolders.added_time(SimpleNamespace(st_birthtime=100.0, st_mtime=500.0)) == 100.0  # Windows, macOS
    assert albumfolders.added_time(SimpleNamespace(st_mtime=500.0)) == 500.0  # Linux: the folder's own last change


def test_an_album_without_tags_is_never_taken_for_one_on_the_ipod(new):
    f = new / "Untagged"
    f.mkdir()
    (f / "x.mp3").write_bytes(b"\xff\xfb" + b"\x00" * 400)
    a = albumfolders.summary(f)
    assert a.album == "" and not albumfolders.on_ipod(a, {("", "")})


def test_missing_looks_deep_and_skips_what_the_ipod_has(tmp_path):
    gym = tmp_path / "Gym"
    album_folder(gym / "Workout" / "Release 1", ["Track"], album="Release 1", album_artist="Club")
    album_folder(gym / "Workout" / "Release 2", ["Track"], album="Release 2", album_artist="Club")
    album_folder(gym / "a" / "b" / "c" / "d" / "Too Deep", ["Track"], album="Too Deep")
    snap = {"albums": [{"album": "Release 1", "album_artist": "Club"}]}
    assert [a.name for a in albumfolders.missing([gym, gym / "Workout"], snap)] == ["Release 2"]  # each once
