"""Explicit status everywhere, and scans the owner asks for (5 Dec 2026: "for all existing and new found albums, I
should be able to see all tracks with their current status ... and request to scan individual tracks, or an entire
album"): POST /api/plugin/explicit/evidence for the song lists, POST ask and close for the albums asked about, and
their tiles in GET flagged. Offline: the lyrics screen answers from a stub, the scan from the fake worker."""

import json

import pytest

from helpers_explicit import install_fake_worker
from pomona import config, localcopies
from pomona.plugins.explicit_content import asked, evidence, lyricscheck
from sim import album_folder
from test_explicit_review import NOT_FOUND, STRONG, _send, incoming  # noqa: F401 - incoming is a fixture


@pytest.fixture
def library(incoming, monkeypatch):  # noqa: F811
    """Album One in new (as incoming makes it), and Album Two in done, which Pomona never sent; nothing found yet."""
    done = incoming.parent.parent / "done"
    album_folder(done / "Album Two", ["Quiet Song", "Other Song"], album="Album Two", album_artist="Other Artist")
    localcopies.forget()
    yield incoming
    localcopies.forget()


def _song(sid, title, album="Album Two", album_artist="Other Artist", track=1, artist=None):
    """A song as the window lists it (library.build_snapshot): the silent fixture's 1.5 s."""
    return {
        "id": sid,
        "title": title,
        "artist": artist or album_artist,
        "album": album,
        "album_artist": album_artist,
        "ms": 1500,
        "track": track,
        "disc": 0,
        "art": None,
    }


def _post(req, app, name, body):
    code, _h, text = req(f"/api/plugin/explicit/{name}", json.dumps(body).encode(), {"X-Token": app.token})
    return code, json.loads(text) if text.startswith("{") else text


def _tiles(req, app):
    code, _h, text = req("/api/plugin/explicit/flagged", headers={"X-Token": app.token})
    assert code == 200
    return json.loads(text)["albums"]


def test_what_the_lyrics_say_in_one_word_and_the_artist_they_are_looked_up_under():
    assert evidence.lyrics_state(None) == "unknown" and evidence.lyrics_state({**NOT_FOUND, "error": "x"}) == "unknown"
    assert evidence.lyrics_state(dict(STRONG)) == "strong" and evidence.lyrics_state(dict(NOT_FOUND)) == "not_found"
    assert evidence.lyrics_state({**NOT_FOUND, "found": True}) == "clean"
    assert evidence.lyrics_state({**NOT_FOUND, "found": True, "instrumental": True}) == "instrumental"
    assert evidence.lyrics_artist("Some Artist feat. Guest", "Some Artist") == "Some Artist"  # an album's own song
    assert evidence.lyrics_artist("Guest & Friend", "Batch 2026") == "Guest"  # a download batch: the song's own artist


def test_the_song_lists_get_each_songs_lyrics_and_scan_status_and_an_opened_album_looks_the_rest_up(
    library, api, monkeypatch
):
    app, _port, req = api
    hit = {**STRONG, "labels": ["f-word"], "v": lyricscheck.RESULT_VERSION}
    (config.CACHE).mkdir(parents=True, exist_ok=True)
    entry = lyricscheck._entry("Other Artist", "Quiet Song", 1.5, config.CACHE)
    entry.write_text(json.dumps(hit), encoding="utf-8")
    songs = [_song("1", "Quiet Song", track=1), _song("2", "Other Song", track=2), _song("3", "Nowhere", album="Lost")]
    code, d = _post(req, app, "evidence", {"songs": songs})
    assert code == 200, d
    one, two, three = d["songs"]["1"], d["songs"]["2"], d["songs"]["3"]
    assert (one["lyrics"], one["labels"], one["scan"], one["file"]) == (
        "strong",
        ["f-word"],
        "not_scanned",
        "01 Quiet Song.mp3",
    )
    assert two["lyrics"] == "unknown" and two["scan"] == "not_scanned"
    assert (three["scan"], three["folder"], three["file"]) == ("no_copy", None, None)
    asked_about = []
    monkeypatch.setattr(lyricscheck, "check", lambda a, t, *rest: asked_about.append((a, t)) or dict(NOT_FOUND))
    code, d = _post(req, app, "evidence", {"songs": songs[:2], "lookup": True})  # an album opened
    assert d["songs"]["2"]["lyrics"] == "checking" and d["songs"]["1"]["lyrics"] == "strong"
    evidence.LOOKUPS.wait()
    assert asked_about == [("Other Artist", "Other Song")]  # only the song not known yet, once
    assert _post(req, app, "evidence", {"songs": [{}] * (evidence.MAX_SONGS + 1)})[0] == 400


def test_asking_about_songs_from_the_ipods_views_gives_their_album_a_tile_and_close_takes_it_away(library, api):
    app, _port, req = api
    songs = [_song("1", "Quiet Song", track=1), _song("9", "Not On This PC", track=9)]
    code, d = _post(req, app, "ask", {"songs": songs, "scan": True})
    assert code == 200, d
    assert d["ready"] is False and d["jobs"] == []  # the audio scan isn't set up: the tile waits
    assert d["missing"] == ["Not On This PC"]
    [a] = d["albums"]
    assert a["uid"] == asked.uid(a["folder"]) and a["files"] == ["01 Quiet Song.mp3"]
    [tile] = [t for t in _tiles(req, app) if t["asked"]]
    assert (tile["album"], tile["album_artist"], tile["review"], tile["plan"]) == (
        "Album Two",
        "Other Artist",
        False,
        None,
    )
    assert [(s["file"], s["status"], s["why"]) for s in tile["songs"]] == [
        ("01 Quiet Song.mp3", "not_scanned", "asked by you")
    ]
    assert "lyrics" in tile["songs"][0]
    _post(req, app, "ask", {"songs": [_song("2", "Other Song", track=2)]})  # asked again: added to the same tile
    [tile] = [t for t in _tiles(req, app) if t["asked"]]
    assert [s["n"] for s in tile["songs"]] == [1, 2]
    assert _post(req, app, "close", {"uid": tile["uid"]}) == (200, {"closed": True})
    assert not [t for t in _tiles(req, app) if t["asked"]]
    assert _post(req, app, "close", {"uid": "../x"})[0] == 400
    code, d = _post(req, app, "ask", {"songs": [_song("9", "Not On This PC", album="Lost")]})
    assert code == 400 and "none of these songs has an MP3 that Pomona can find" in d["error"]


def test_a_scan_asked_for_starts_once_the_audio_scan_is_set_up_and_takes_scanned_songs_again(
    library, api, tmp_path, monkeypatch
):
    app, _port, req = api
    install_fake_worker(tmp_path, monkeypatch)
    code, d = _post(
        req, app, "ask", {"songs": [_song("1", "Quiet Song"), _song("2", "Other Song", track=2)], "scan": True}
    )
    assert code == 200 and d["ready"] is True
    [view] = d["jobs"]
    [j] = [x for x in app.jobs.list_jobs() if x.id == view["id"]]
    assert j.kind == "explicit.scan" and j.params["rescan"] is True
    assert j.params["files"] == ["01 Quiet Song.mp3", "02 Other Song.mp3"]
    assert j.title == "Scan 2 songs of Album Two for explicit words"


def test_an_album_in_new_asked_about_shows_all_its_songs_and_a_folder_outside_the_music_folders_is_refused(
    library, api, tmp_path
):
    app, _port, req = api
    code, d = _post(req, app, "ask", {"folder": str(library), "album": "Album One", "scan": False})
    assert code == 200 and d["jobs"] == []
    [tile] = [t for t in _tiles(req, app) if t["folder"] == str(library)]
    assert [s["file"] for s in tile["songs"]] == ["01 First Song.mp3", "02 Loud Song.mp3"]
    outside = album_folder(tmp_path / "elsewhere" / "Album X", ["One"])
    assert _post(req, app, "ask", {"folder": str(outside)})[0] == 403


def test_songs_asked_about_join_the_tile_an_import_has_for_their_folder(library, sim_ipod, api):
    app, _port, req = api
    j = _send(library, auto=True)  # stopped for review: Loud Song flagged
    _post(req, app, "ask", {"folder": str(library), "files": ["01 First Song.mp3"], "scan": False})
    [tile] = [t for t in _tiles(req, app) if t["folder"] == str(library)]
    assert tile["uid"] == j.uid and tile["asked"] is False and tile["review"] is True
    assert [(s["file"], s["why"] if s["file"].startswith("01") else "") for s in tile["songs"]] == [
        ("01 First Song.mp3", "asked by you"),
        ("02 Loud Song.mp3", ""),
    ]


def test_the_list_of_albums_asked_about_is_never_saved_over_while_it_cant_be_read(tmp_path, monkeypatch, caplog):
    from pathlib import Path

    from pomona.core import fsutil

    st = asked.AskedStore(tmp_path)
    st.add(tmp_path / "A", ["01 One.mp3"], "A", "X")
    before = st.file.read_text(encoding="utf-8")
    real = fsutil.read_text
    monkeypatch.setattr(
        fsutil,
        "read_text",
        lambda p, *a, **k: (_ for _ in ()).throw(PermissionError("held")) if Path(p) == st.file else real(p, *a, **k),
    )
    assert st.all() == []
    with pytest.raises(OSError, match="can't be opened now"):
        st.add(tmp_path / "B", ["01 Two.mp3"])
    assert st.file.read_text(encoding="utf-8") == before
    monkeypatch.setattr(fsutil, "read_text", real)
    st.file.write_text("{not json", encoding="utf-8")
    assert st.all() == [] and "can't be used" in caplog.text  # kept aside, and a new list started
    assert [a["files"] for a in [st.add(tmp_path / "B", ["01 Two.mp3"])]] == [["01 Two.mp3"]]


def test_a_song_in_the_archive_folder_is_scanned_there_but_never_cleaned_or_marked_there(library, api, tmp_path):
    """5 Dec 2026: the NAS is searched last, and a song found only there is scanned where it is; Clean and Keep
    explicit write to files, so they are left for a copy on this PC."""
    from pomona.plugins.explicit_content.explicit import service
    from test_explicit_review import cand, rec_for

    app, _port, req = api
    nas = tmp_path / "nas" / "Music"
    album_folder(nas / "Album Five", ["Echo"], album="Album Five", album_artist="Far Artist")
    config.save_settings({"archive_folder": str(nas), "plugins": {"archive": {"enabled": True}}})
    localcopies.forget()
    localcopies.ARCHIVE.find(("x", "y"))  # starts the list
    localcopies.ARCHIVE.wait()
    code, d = _post(req, app, "ask", {"songs": [_song("5", "Echo", album="Album Five", album_artist="Far Artist")]})
    assert code == 200, d
    [tile] = [t for t in _tiles(req, app) if t["asked"]]
    assert tile["folder"] == str(nas / "Album Five") and tile["archive"] is True
    song = nas / "Album Five" / "01 Echo.mp3"
    rec = rec_for(song, "approved", cands=[cand(decision="approve")])
    assert [t["archive"] for t in service.queue()["tracks"] if t["sha"] == rec["sha"]] == [True]
    assert rec["sha"] not in [r["sha"] for r in service.clean_targets({})]  # Make clean versions leaves it out
    with pytest.raises(ValueError, match="copy its album to this PC"):
        service.clean_targets({"tracks": [rec["sha"]]})
    code, d = _post(req, app, "decide", {"sha": rec["sha"], "action": "keep_explicit"})
    assert code == 400 and "can't be marked EXPLICIT" in d["error"]
    code, d = _post(
        req, app, "evidence", {"songs": [_song("5", "Echo", album="Album Five", album_artist="Far Artist")]}
    )
    assert d["songs"]["5"]["archive"] is True and d["archive"]["albums"] == 1
