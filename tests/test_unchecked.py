"""Songs nothing could check for explicit words (26 Dec 2026, explicit_content/unchecked.py): what counts as checked,
the record an import makes, the later looks, what one finds, the plan to send the album again, and the routes. Offline:
Apple's answers and the lyrics are made up."""

import json
from pathlib import Path
from types import MappingProxyType

import pytest

from helpers_plugins import wait
from pomona import activity, config, jobs, server
from pomona.core import albumcheck, catalog
from pomona.core.albumpolicy import AlbumPolicy
from pomona.plugins import REGISTRY, JobEnded
from pomona.plugins.explicit_content import lyricscheck, offers, unchecked
from pomona.plugins.explicit_content.explicit import albumchecks, record, service
from sim import album_folder

ALBUM, ARTIST = "Album One", "Example Artist"
TITLES = ["First Song", "Second Song", "Third Song"]
DAY = unchecked.DAY


class World:
    """What Apple and the lyrics know: apple {song title: trackExplicitness}, lyrics {title: strong words}."""

    def __init__(self):
        self.apple: dict[str, str] = {}
        self.lyrics: dict[str, int] = {}
        self.down = False
        self.asked: list[bool] = []

    def lookup(self, album_artist, album, local, cache_dir, country="us", hints=None, fresh=False):
        self.asked.append(fresh)
        if self.down:
            return {"ok": False, "reason": "catalogue lookup unavailable (URLError: down)"}
        tracks = {
            q["n"]: {
                "title": q["title"],
                "explicit": self.apple[q["title"]],
                "explicit_original": self.apple[q["title"]] in ("explicit", "cleaned"),
            }
            for q in local
            if q["title"] in self.apple
        }
        if not tracks:
            return {"ok": False, "reason": "album not found in Apple's catalogue"}
        return {
            "ok": True,
            "reason": None,
            "collection": {"name": album, "genre": "Pop", "year": "2024", "explicitness": "explicit"},
            "editions": {"explicit": True, "clean": False},
            "tracks": tracks,
            "unmatched": [],
            "missing": [],
        }

    def check(self, artist, title, album, duration, cache_dir, fresh=False):
        out = {"found": title in self.lyrics, "instrumental": False, "strong": self.lyrics.get(title, 0)}
        out.update(mild=0, labels=[], match=None)
        if self.down:
            out["error"] = "URLError: down"
        return out


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(catalog, "lookup_album", w.lookup)
    monkeypatch.setattr(lyricscheck, "check", w.check)
    return w


@pytest.fixture
def app():
    return server.App(fake=True, watch=False)


def _folder(tmp_path, titles=TITLES, name="Album One"):
    return album_folder(tmp_path / "Music" / name, list(titles), album=ALBUM, album_artist=ARTIST)


def _songs(*ns):
    return [{"n": n, "title": TITLES[n - 1], "file": f"{n:02d} {TITLES[n - 1]}.mp3"} for n in ns]


def _note(folder, ns=(1, 2, 3), now=1000.0, sent=(), uid="20261226_000000_abcdef", udid="IPOD"):
    unchecked.note_import(folder, ALBUM, ARTIST, _songs(*ns), 3, set(sent), uid, udid, now)


def _rec():
    [rec] = unchecked.load().values()
    return rec


def _rid():
    return offers.record_id(ALBUM, ARTIST)


# ---- what counts as checked ----------------------------------------------------------------------------------------
def _checks(folder, cat=None, lyrics=None, policy=None):
    said: list[str] = []
    local = albumcheck.local_tracks(folder)
    album = {
        "folder": folder,
        "tracks": local,
        "policy": policy or AlbumPolicy(),
        "catalog": cat,
        "log": said.append,
    }
    out = {"flags": [], "notes": [], "extra": {"lyrics": lyrics or {}}}
    return albumchecks._unchecked(album, out), out["notes"], said


def test_a_song_nothing_knows_is_not_checked_and_said_once(tmp_path):
    songs, notes, said = _checks(_folder(tmp_path), {"ok": False, "reason": "not found"})
    assert songs == _songs(1, 2, 3)
    assert notes == said == ["explicit: 3 of 3 songs not checked (not at Apple, no published lyrics)"]


def test_apples_match_the_lyrics_or_an_instrumental_check_a_song(tmp_path):
    cat = {"ok": True, "tracks": {1: {}}}
    lyrics = {2: {"found": True}, 3: {"found": False, "error": "URLError"}}
    songs, notes, _ = _checks(_folder(tmp_path), cat, lyrics)
    assert [s["n"] for s in songs] == [3] and notes[0].startswith("explicit: 1 of 3 songs")
    assert _checks(_folder(tmp_path), cat, {2: {"found": True}, 3: {"found": True}})[:2] == ([], [])


def test_a_marker_or_itunesadvisory_checks_a_song(tmp_path):
    from mutagen.id3 import ID3, TXXX

    folder = _folder(tmp_path, ["Loud EXPLICIT", "Calm CLEAN", "Tagged"])
    f = next(folder.glob("03 *.mp3"))
    tags = ID3(str(f))
    tags.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="2"))
    tags.save(str(f))
    assert _checks(folder)[0] == []


def test_a_scan_that_settled_a_word_checks_a_song_and_one_that_heard_nothing_doesnt(tmp_path):
    from pomona.core import tagwriteback

    folder = tmp_path / "Music" / "Album One"
    for n, title in enumerate(TITLES, 1):  # each its own audio: a scan's record is kept by the song's sound
        album_folder(folder, [title], album=ALBUM, album_artist=ARTIST, first=n, repeat=n)
    st = service.store()
    for path, state in zip(sorted(folder.glob("*.mp3")), ("kept", "clean"), strict=False):
        sha = tagwriteback.audio_sha(path.read_bytes())
        st.save(
            {
                "version": record.VERSION,
                "sha": sha,
                "file": str(path),
                "name": path.name,
                "state": state,
                "candidates": [],
                "updated": 0,
            }
        )
    assert [s["n"] for s in _checks(folder)[0]] == [2, 3]  # the kept one is checked; "nothing heard" isn't


def test_an_album_whose_lyrics_check_is_off_is_never_listed(tmp_path, world):
    folder = _folder(tmp_path)
    album = {
        "folder": folder,
        "tracks": albumcheck.local_tracks(folder),
        "policy": AlbumPolicy(owner="x", lyrics=False),
        "catalog": None,
        "per_track": False,
        "rules": {},
        "log": str,
        "explicit": [],
        "flags": [],
    }
    assert "unchecked" not in albumchecks.check(album).get("extra", {})


# ---- the record ----------------------------------------------------------------------------------------------------
def test_an_import_makes_the_record_and_a_send_of_some_files_keeps_the_others(tmp_path):
    folder = _folder(tmp_path)
    _note(folder)
    rec = _rec()
    assert rec["imported"] == 1000 and rec["next_check"] == 1000 + DAY and rec["total"] == 3
    _note(folder, ns=(), sent={"02 Second Song.mp3"}, now=2000, udid="OTHER")
    assert [s["n"] for s in _rec()["songs"]] == [1, 3] and _rec()["udid"] == "IPOD" and _rec()["total"] == 3
    _note(folder, ns=(1,), sent={"01 First Song.mp3"}, now=3000)
    assert [s["n"] for s in _rec()["songs"]] == [1, 3] and _rec()["imported"] == 1000


def test_a_send_of_the_whole_album_all_checked_removes_the_record(tmp_path):
    folder = _folder(tmp_path)
    _note(folder)
    _note(folder, ns=())
    assert unchecked.load() == {}


def test_the_record_follows_a_folder_filing_moved(tmp_path):
    folder = _folder(tmp_path)
    _note(folder)
    REGISTRY.get("explicit").folder_moved(folder, tmp_path / "Filed", {})
    assert _rec()["folder"] == str(tmp_path / "Filed")


def test_an_unreadable_file_is_never_written_over(tmp_path):
    unchecked.file().parent.mkdir(parents=True, exist_ok=True)
    unchecked.file().write_text("not json", encoding="utf-8")
    assert unchecked.load() == {}
    _note(_folder(tmp_path))
    assert unchecked.file().read_text(encoding="utf-8") == "not json"


def test_the_oldest_records_are_let_go(tmp_path, monkeypatch):
    monkeypatch.setattr(unchecked, "MAX_ALBUMS", 2)
    for i in range(3):
        unchecked.note_import(tmp_path, f"Album {i}", ARTIST, _songs(1), 1, set(), "u", "", float(i))
    assert sorted(r["album"] for r in unchecked.load().values()) == ["Album 1", "Album 2"]


def _ended(folder, got, **over):
    result = {
        "checks": {"extra": {"explicit": {"unchecked": got}}},
        "tag_report": {"album": ALBUM, "album_artist": ARTIST, "tracks": [{}, {}, {}]},
    }
    args = {"kind": "send", "state": "done", "verdict": "PASS", **over}
    return JobEnded.of(
        args["kind"], args["state"], args["verdict"], {"folder": str(folder)}, result, "20261226_000000_abcdef", "Send"
    )


@pytest.mark.parametrize(
    "over", [{"verdict": "REVIEW"}, {"verdict": "CHECK"}, {"state": "failed"}, {"kind": "preview"}]
)
def test_only_a_send_that_ended_well_makes_a_record(app, tmp_path, over):
    unchecked.job_ended(app.plugins.host(REGISTRY.get("explicit")), _ended(_folder(tmp_path), _songs(1), **over))
    assert unchecked.load() == {}


def test_a_send_with_no_checks_leaves_the_record_as_it_is(app, tmp_path):
    folder = _folder(tmp_path)
    _note(folder)
    ended = JobEnded("send", "done", "PASS", MappingProxyType({"folder": str(folder)}), MappingProxyType({}), "u")
    unchecked.job_ended(app.plugins.host(REGISTRY.get("explicit")), ended)
    assert _rec()["songs"]


# ---- the looks -----------------------------------------------------------------------------------------------------
def test_the_looks_are_1_3_7_14_21_28_42_and_56_days_after_the_import(tmp_path, world):
    _note(_folder(tmp_path))
    when, seen = 1000 + DAY, []
    while when is not None:
        seen.append(round((when - 1000) / DAY))
        assert unchecked.due(unchecked.load(), when - 1) == [] and unchecked.due(unchecked.load(), when) == [_rid()]
        unchecked.look(_rid(), now=when)
        when = _rec()["next_check"]
    assert seen == [1, 3, 7, 14, 21, 28, 42, 56] and set(world.asked) == {True}
    assert len(_rec()["songs"]) == 3  # the record stays
    assert unchecked.next_look(0, 100 * DAY) is None and unchecked.next_look(0, 10 * DAY) == 14 * DAY


def test_no_look_while_the_catalogue_is_off_or_the_folder_is_gone(tmp_path, world):
    folder = _folder(tmp_path)
    _note(folder)
    config.RULES.write_text(json.dumps({"catalog": {"enabled": False}}), encoding="utf-8")
    unchecked.look(_rid(), now=1000 + DAY)
    assert world.asked == [] and unchecked.views()[0]["next_check"] is None
    config.RULES.unlink()
    folder.rename(tmp_path / "away")
    unchecked.look(_rid(), now=1000 + DAY)
    assert world.asked == [] and _rec()["next_check"] == 1000 + 2 * DAY and _rec()["checked"] is None


def test_with_no_network_the_look_is_tried_again_in_a_day(tmp_path, world):
    _note(_folder(tmp_path))
    world.down = True
    unchecked.look(_rid(), now=1000 + 3 * DAY)
    rec = _rec()
    assert rec["next_check"] == 1000 + 4 * DAY and rec["checked"] is None and rec["error"] and len(rec["songs"]) == 3


def test_songs_apple_or_the_lyrics_now_clear_leave_and_the_last_takes_the_record(tmp_path, world):
    _note(_folder(tmp_path))
    world.apple = {"First Song": "notExplicit"}
    world.lyrics = {"Second Song": 0}
    unchecked.look(_rid(), now=1000 + DAY)
    assert [s["n"] for s in _rec()["songs"]] == [3] and _rec()["found"] == []
    world.lyrics["Third Song"] = 0
    unchecked.look(_rid(), now=1000 + 3 * DAY)
    assert unchecked.load() == {}


def test_a_song_marked_since_is_checked_by_its_new_name(tmp_path, world):
    folder = _folder(tmp_path)
    _note(folder)
    for f in sorted(folder.glob("*.mp3")):
        f.rename(f.with_name(f"{f.stem} CLEAN.mp3"))
    unchecked.look(_rid(), now=1000 + DAY)
    assert unchecked.load() == {} and world.asked == []


@pytest.mark.parametrize(
    "apple, lyrics, by, title",
    [
        ({"First Song": "explicit"}, {}, "Apple", "Check Album One again: Apple marks 1 song explicit"),
        ({}, {"First Song": 3}, "lyrics", "Check Album One again: 1 song may be explicit"),
        ({"First Song": "notExplicit"}, {"First Song": 2}, "lyrics", "Check Album One again: 1 song may be explicit"),
    ],
)
def test_what_a_look_finds_becomes_one_plan(app, tmp_path, world, apple, lyrics, by, title):
    _note(_folder(tmp_path))
    world.apple, world.lyrics = apple, lyrics
    unchecked.look(_rid(), now=1000 + DAY)
    assert [(f["n"], f["by"]) for f in _rec()["found"]] == [(1, by)]
    config.RULES.write_text(json.dumps({"catalog": {"enabled": False}}), encoding="utf-8")  # no look of its own
    assert app.plugins.look("explicit") == 1 and app.plugins.look("explicit") == 0
    [plan] = app.plugins.store("explicit").all()
    assert plan.title == title and plan.kind == "recheck" and plan.udid == "IPOD" and plan.state == "waiting"
    app.plugins.skip("explicit", plan.id)
    assert app.plugins.look("explicit") == 0


def test_a_look_that_is_due_is_run_from_the_watch(app, tmp_path, world):
    _note(_folder(tmp_path), now=0.0)
    world.lyrics = {t: 0 for t in TITLES}
    app.plugins.look("explicit")
    assert app.plugins.settle() and unchecked.load() == {}


# ---- an import, end to end ------------------------------------------------------------------------------------------
@pytest.fixture
def live(sim_ipod):
    """The app on the simulated iPod (its own job manager and plugin runtime)."""
    return server.App(fake=False, watch=False)


def _send(app, folder):
    j = jobs.Job("send", "Send", {"folder": str(folder), "auto": True, "remove_missing": True})
    wait(app.plugins.manager.submit(j))
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-8:])
    assert app.plugins.settle()
    return j


def test_an_unchecked_import_goes_through_says_so_and_the_plan_sends_it_again(live, sim_ipod, tmp_path, world):
    folder = _folder(tmp_path)
    j = _send(live, folder)
    rec = _rec()
    assert [s["n"] for s in rec["songs"]] == [1, 2, 3] and rec["udid"] == j.udid and rec["uid"] == j.uid
    assert len(sim_ipod.tracks(ALBUM)) == 3
    [row] = [
        r for r in activity.rows(live.plugins.manager, live.plugins, notes_age=0) if r["links"].get("import") == j.uid
    ]
    assert row["group"] == "done"
    assert row["line"] == "Not checked for explicit words: Apple doesn't list it and no lyrics are published yet"

    world.apple = {t: "explicit" for t in TITLES}
    unchecked.look(_rid(), now=rec["imported"] + DAY)
    assert live.plugins.look("explicit") == 1
    [plan] = live.plugins.store("explicit").all()
    live.plugins.go("explicit", plan.id)
    for job in list(live.plugins.manager.list_jobs()):
        wait(job)
    for job in list(live.plugins.manager.list_jobs()):
        wait(job)
    assert live.plugins.settle()
    assert [t["title"] for t in sim_ipod.tracks(ALBUM)] == [f"{t} EXPLICIT" for t in TITLES]
    assert unchecked.load() == {}


def test_hands_off_sends_it_without_a_go(live, sim_ipod, tmp_path, world):
    config.save_settings({"plugins": {"explicit": {"enabled": True, "hands_off": True}}})
    _send(live, _folder(tmp_path))
    world.apple = {t: "explicit" for t in TITLES}
    unchecked.look(_rid(), now=_rec()["imported"] + DAY)
    live.plugins.look("explicit")
    [plan] = live.plugins.store("explicit").all()
    assert plan.by == "hands-off"
    for _ in range(2):
        for job in list(live.plugins.manager.list_jobs()):
            wait(job)
    assert live.plugins.settle() and unchecked.load() == {}


def test_a_song_count_says_how_many_on_the_row(app, tmp_path):
    _note(_folder(tmp_path), ns=(2,))
    [note] = unchecked.activity(app.plugins.host(REGISTRY.get("explicit")))
    assert note.need is False and note.line == (
        "Not checked for explicit words: 1 song, Apple doesn't list it and no lyrics are published yet"
    )


# ---- routes -------------------------------------------------------------------------------------------------------
def _call(req, app, name, body=None):
    data = None if body is None else json.dumps(body).encode()
    code, _h, text = req(f"/api/plugin/explicit/{name}", data, {"X-Token": app.token})
    return code, json.loads(text)


def test_the_routes_list_the_albums_and_check_one_now(api, tmp_path, world):
    app, _port, req = api
    folder = _folder(tmp_path)
    _note(folder)
    code, got = _call(req, app, "unchecked")
    [view] = got["albums"]
    assert code == 200 and view["album"] == ALBUM and view["total"] == 3
    assert view["scan"] == [{"folder": str(folder), "files": [s["file"] for s in _songs(1, 2, 3)]}]
    world.lyrics = {t: 0 for t in TITLES}
    assert _call(req, app, "unchecked_check", {"id": view["id"]}) == (200, {"queued": True})
    assert app.plugins.settle() and unchecked.load() == {}
    assert _call(req, app, "unchecked_check", {"id": "nope"})[0] == 400


def test_the_scan_is_asked_by_the_folder_each_song_is_in(tmp_path):
    folder = tmp_path / "Two Discs"
    for disc, n in (("CD1", 1), ("CD2", 2)):
        album_folder(folder / disc, [TITLES[n - 1]], album=ALBUM, album_artist=ARTIST, first=n)
    _note(folder, ns=(1, 2))
    assert [Path(g["folder"]).name for g in unchecked.views()[0]["scan"]] == ["CD1", "CD2"]
