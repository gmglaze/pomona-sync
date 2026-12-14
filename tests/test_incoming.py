"""The New view (pomona/incoming.py, GET /api/incoming): the album folders waiting in the incoming folder, the most
recently added first, each marked when the main iPod has it already; Send puts one on the main iPod (decided 30 Nov
2026: "list them, I click"). The same scanner gives an iPod's keep rules the albums it doesn't have yet."""

import json
import os
import time

import pytest

from pomona import config, incoming, jobs
from pomona.devices import main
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
    names = [p.name for p in incoming.album_folders(new)]
    assert names == ["Middle Folder", "Newest Folder", "Old Folder"]
    assert incoming.loose_songs(new) == 1


def test_a_summary_comes_from_the_first_songs_tags_and_is_kept_until_the_folder_changes(new, monkeypatch):
    a = incoming.summary(new / "Old Folder")
    assert (a.album, a.album_artist, a.songs, a.name) == ("Old Album", "Some Artist", 1, "Old Folder") and a.size > 0
    reads = []
    real = incoming.first_tags
    monkeypatch.setattr(incoming, "first_tags", lambda p: reads.append(p) or real(p))
    assert incoming.summary(new / "Old Folder") == a and reads == []  # unchanged: not read again
    album_folder(new / "Old Folder", ["Song", "Another"], album="Old Album", album_artist="Some Artist")
    assert incoming.summary(new / "Old Folder").songs == 2 and len(reads) == 1
    assert incoming.summary(new / "Empty") is None and incoming.summary(new / "nowhere") is None


def test_waiting_lists_newest_first_and_marks_what_the_ipod_has(new):
    snap = {"albums": [{"album": "middle album (Deluxe Edition)", "album_artist": "SOME ARTIST"}]}
    w = incoming.waiting(new, snap)
    assert [(a["name"], a["on_ipod"]) for a in w["albums"]] == [
        ("Newest Folder", False),
        ("Middle Folder", True),  # case and an edition note don't matter (catalog.album_key)
        ("Old Folder", False),
    ]
    assert w["loose"] == 1 and w["folder"] == str(new)
    assert [a["on_ipod"] for a in incoming.waiting(new, None)["albums"]] == [False, False, False]


def test_new_goes_by_when_a_folder_was_added_not_when_its_songs_were_retagged(new):
    for song in (new / "Old Folder").iterdir():
        os.utime(song, (time.time(), time.time()))  # tagged again just now: the folder itself is as old as it was
    names = [a["name"] for a in incoming.waiting(new, None)["albums"]]
    assert names == ["Newest Folder", "Middle Folder", "Old Folder"]
    old = incoming.summary(new / "Old Folder")
    assert old.changed > old.added


def test_added_is_the_folders_creation_time_where_the_system_keeps_one():
    from types import SimpleNamespace

    assert incoming.added_time(SimpleNamespace(st_birthtime=100.0, st_mtime=500.0)) == 100.0  # Windows, macOS
    assert incoming.added_time(SimpleNamespace(st_mtime=500.0)) == 500.0  # Linux: the folder's own last change


def test_an_album_without_tags_is_never_taken_for_one_on_the_ipod(new):
    f = new / "Untagged"
    f.mkdir()
    (f / "x.mp3").write_bytes(b"\xff\xfb" + b"\x00" * 400)
    a = incoming.summary(f)
    assert a.album == "" and not incoming.on_ipod(a, {("", "")})


def test_missing_looks_deep_and_skips_what_the_ipod_has(tmp_path):
    gym = tmp_path / "Gym"
    album_folder(gym / "Workout" / "Release 1", ["Track"], album="Release 1", album_artist="Club")
    album_folder(gym / "Workout" / "Release 2", ["Track"], album="Release 2", album_artist="Club")
    album_folder(gym / "a" / "b" / "c" / "d" / "Too Deep", ["Track"], album="Too Deep")
    snap = {"albums": [{"album": "Release 1", "album_artist": "Club"}]}
    assert [a.name for a in incoming.missing([gym, gym / "Workout"], snap)] == ["Release 2"]  # each once


# ---- the API ------------------------------------------------------------------------------------------------------
def test_the_new_view_lists_the_incoming_folder_for_the_main_ipod(api, new, ipod_dirs):
    app, _port, req = api
    from pomona import library

    library.save_snapshot({"albums": [{"album": "Old Album", "album_artist": "Some Artist"}], "songs": []}, ipod_dirs)
    app.jobs.libraries.clear()
    headers = {"X-Token": app.token}
    out = json.loads(req("/api/incoming", headers=headers)[2])
    assert out["set"] is True and out["ipod_name"] == "Test iPod" and out["loose"] == 1
    assert [(a["name"], a["on_ipod"], a["sending"]) for a in out["albums"]] == [
        ("Newest Folder", False, None),
        ("Middle Folder", False, None),
        ("Old Folder", True, None),
    ]
    held = jobs.Job("send", "Send", {"folder": str(new / "Newest Folder")}, udid=main.main()[0])
    app.jobs._register(held)
    held.state = "waiting"
    out = json.loads(req("/api/incoming", headers=headers)[2])
    assert out["albums"][0]["sending"] == "waiting"


def test_without_an_incoming_folder_the_view_says_so(api):
    app, _port, req = api
    out = json.loads(req("/api/incoming", headers={"X-Token": app.token})[2])
    # no main iPod chosen: the one shown (the fake iPod here), where Send puts an album then
    nothing = {"checking": 0, "not_offered": 0, "offline": False}  # nothing to check against Apple's catalogue
    assert out == {
        "folder": "",
        "albums": [],
        "loose": 0,
        "ipod": app.jobs.shown,
        "ipod_name": "iPod",
        "set": False,
        "apple": nothing,
    }


def test_with_no_main_ipod_the_new_albums_are_checked_against_the_one_shown(api, new):
    """14 Dec 2026: with no main iPod chosen, an album just sent stayed in Activity's Ready to import with its Send
    button, checked against no iPod at all. Send then puts it on the iPod shown, so that is the one it is checked
    against."""
    app, _port, req = api
    from pomona import library
    from pomona.devices import store

    assert main.main()[0] == ""
    library.save_snapshot(
        {"albums": [{"album": "Old Album", "album_artist": "Some Artist"}], "songs": []}, store.dirs(app.jobs.shown)
    )
    app.jobs.libraries.clear()
    out = json.loads(req("/api/incoming", headers={"X-Token": app.token})[2])
    assert [(a["name"], a["on_ipod"]) for a in out["albums"]][-1] == ("Old Folder", True)
    rows = json.loads(req("/api/activity", headers={"X-Token": app.token})[2])
    assert "Old Album" not in [r["title"] for r in rows if r["group"] == "ready"]


def test_chart_packs_arent_ready_to_send_while_the_archive_plugin_is_on(api, new):
    """14 Dec 2026, the owner: leave the chart packs out of Ready to import (kept in the incoming folder for remixes,
    and archived as they are). Which folders are charts is the Archive plugin's Chart folders setting."""
    app, _port, req = api
    album_folder(new / "Billboard Hot 100 Singles Chart (13-December-2026)", ["Song"], album="Hot 100")

    def ready():
        rows = json.loads(req("/api/activity", headers={"X-Token": app.token})[2])
        return [r["title"] for r in rows if r["group"] == "ready"]

    assert "Hot 100" in ready()  # the plugin is off: nothing says it is a chart
    config.save_settings({"plugins": {"archive": {"enabled": True}}})
    assert "Hot 100" not in ready() and "Newest Album" in ready()
    out = json.loads(req("/api/incoming", headers={"X-Token": app.token})[2])
    assert [a["kept_off"] for a in out["albums"] if a["name"].startswith("Billboard")] == ["a chart pack"]


def test_the_window_shows_the_new_albums_in_activity(api):
    """14 Dec 2026: the New view went into Activity (the owner's decision, 13 Dec: one place). The albums waiting in
    the incoming folder that the main iPod doesn't have are its Ready to import rows, each with Import to the main
    iPod."""
    req = api[2]
    page = req("/")[2]
    assert 'data-view="incoming"' not in page and "incoming.js" not in page
    js = req("/static/activity.js")[2]
    assert '["ready", "Ready to import"]' in js
    # Import first; the plugins' buttons for a new album under one Actions menu (14 Dec 2026)
    assert 'own.push(`<span class="act-actions"><button class="act-acts"' in js and "own.unshift" not in js
    # Import is a drop of the folder, the way a dragged album goes (14 Dec 2026)
    assert 'a.id === "import") await handlePaths([(r.detail.album || {}).path]' in js
