"""Hands-off imports end to end against the simulated iPod (tests/sim): an import (a send with params auto, which a
drop or Import makes with "Import without review" on) goes straight onto the iPod through the same pipeline as any
send, unless something needs the owner (jobs/concerns.py); then nothing is sent and it waits for them, with what the
review sheet shows. And the history of imports (pomona/imports.py) read from the job reports, with its API routes,
the Settings switch and the inbox's import."""

import hashlib
import json
import os
import re
import time
from pathlib import Path

import pytest

from pomona import config, imports, inbox, jobs, server
from pomona.jobs import album
from sim import album_folder
from test_device_jobs import clean_session, passed, run

NOT_FOUND = {"found": False, "instrumental": False, "strong": 0, "mild": 0, "labels": [], "match": None}
STRONG = {"found": True, "instrumental": False, "strong": 2, "mild": 0, "labels": ["s-word"], "match": {"id": 1}}
LOUD = "02 Loud Song: may be explicit: its published lyrics have strong words"
GENRE_ASK = "No song has a genre, and neither your library nor Apple has one for this artist: choose one"


@pytest.fixture(autouse=True)
def lyrics(monkeypatch):
    """The catalogue off and the lyrics screen on, answering from a stub: strong words in the songs whose titles are
    added to the set this returns, none found for any other (no network)."""
    from pomona.plugins.explicit_content import lyricscheck

    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": True}}), encoding="utf-8"
    )
    loud: set[str] = set()
    monkeypatch.setattr(lyricscheck, "check", lambda artist, title, *a: dict(STRONG if title in loud else NOT_FOUND))
    return loud


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def hashes(folder: Path) -> dict[str, str]:
    return {f.name: sha(f) for f in folder.glob("*.mp3")}


def preview(src: Path) -> jobs.Job:
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done" and j.verdict == "READY", j.error
    return j


def codes(found) -> list[str]:
    return [c["code"] for c in found]


# ---- straight onto the iPod -----------------------------------------------------------------------------------------


def test_an_import_with_nothing_to_look_at_goes_straight_onto_the_ipod(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"], untidy=True)
    j, m = run("send", {"folder": str(src), "auto": True})
    passed(j)
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Second Song"]
    assert all(t["has_file"] and t["art"] for t in sim_ipod.tracks("Album One"))
    clean_session(sim_ipod)  # the same signed session, read-back and anchor as any send
    assert (sim_ipod.dirs.backups / f"ipod_backup_{j.uid}" / "MediaLibrary.sqlitedb").exists()
    assert [w["changed"] for w in j.result["write_back"]] == [True, True]  # and the same write-back
    assert "concerns" not in j.result
    (e,) = imports.entries(m)
    assert (e["uid"], e["outcome"], e["counts"], e["auto"], e["attention"]) == (j.uid, "added", {"add": 2}, True, False)
    assert (e["album"], e["album_artist"], e["folder"], e["files"]) == ("Album One", "Example Artist", str(src), None)
    assert imports.attention(m) == 0


def test_replacing_a_played_song_and_removing_songs_need_no_review(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song", "Third Song"])
    before = {t["track"]: t for t in sim_ipod.add_album(folder=src)}
    sim_ipod.play(before[2]["sync_id"], 5)
    (src / "02 Second Song.mp3").unlink()
    (src / "03 Third Song.mp3").unlink()
    album_folder(src, ["Second Song"], first=2, repeat=2)  # the same song, new (longer) audio
    j, m = run("send", {"folder": str(src), "remove_missing": True, "auto": True})
    passed(j)
    assert {a["n"]: a["action"] for a in j.result["plan"]["actions"]} == {1: "same", 2: "replace", 3: "remove"}
    after = {t["track"]: t for t in sim_ipod.tracks("Album One")}
    assert sorted(after) == [1, 2] and after[2]["plays"] == 5 and after[2]["sync_id"] != before[2]["sync_id"]
    clean_session(sim_ipod)
    (e,) = imports.entries(m)
    assert e["outcome"] == "updated" and e["counts"] == {"same": 1, "replace": 1, "remove": 1}


def test_a_flagged_song_already_on_the_ipod_does_not_stop_a_later_import(sim_ipod, tmp_path, lyrics):
    src = album_folder(tmp_path / "Album One", ["First Song", "Loud Song"])
    sim_ipod.add_album(folder=src)
    album_folder(src, ["Third Song"], first=3)
    lyrics.add("Loud Song")
    j, _ = run("send", {"folder": str(src), "auto": True})
    passed(j)
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Loud Song", "Third Song"]
    assert j.result["checks"]["flags"] and j.result["checks"]["flags"][0].startswith("02 Loud Song")  # still noted


def test_an_import_of_an_album_already_matching_the_ipod_changes_nothing(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song"])
    sim_ipod.add_album(folder=src)
    j, m = run("send", {"folder": str(src), "auto": True})
    passed(j)
    assert j.result["ops"] == 0 and sim_ipod.sessions == []
    (e,) = imports.entries(m)
    assert (e["outcome"], e["album"], e["counts"], e["attention"]) == ("same", "Album One", {"same": 1}, False)


# ---- stopped for the owner ------------------------------------------------------------------------------------------


def test_an_import_that_needs_a_look_stops_before_anything_is_sent(sim_ipod, tmp_path, lyrics):
    lyrics.add("Loud Song")
    src = album_folder(tmp_path / "Album One", ["First Song", "Loud Song"], untidy=True)
    files, db_before = hashes(src), sim_ipod.database_files()
    j, m = run("send", {"folder": str(src), "auto": True})
    assert (j.state, j.verdict) == ("done", "REVIEW"), (j.error, j.log[-6:])
    assert sim_ipod.sessions == [] and sim_ipod.tree.host_writes() == [] and sim_ipod.database_files() == db_before
    assert sim_ipod.tracks() == []
    assert (
        sim_ipod.dirs.backups / f"ipod_backup_{j.uid}" / "MediaLibrary.sqlitedb"
    ).exists()  # planned on a fresh backup
    assert hashes(src) == files and not (config.REPORTS / "tag_backups" / j.uid).exists()  # nothing written back
    assert not (config.WORK / f"send_{j.uid}").exists()  # its working copies are gone as usual
    assert j.result["concerns"] == [{"code": "lyrics", "reason": LOUD, "song": 2}]
    assert any(f"not sent: this import needs you ({LOUD})" in line for line in j.log)
    review = j.result["review"]
    assert (review["album"], review["folder"], review["plan"]["mode"]) == ("Album One", str(src), "new")
    assert review["cover"].startswith("data:image/jpeg") and [t["title"] for t in review["tracks"]] == [
        "First Song",
        "Loud Song",
    ]
    assert review["concerns"] == j.result["concerns"] and review["snapshot_from"] == f"ipod_backup_{j.uid}"
    same = preview(src).result  # the review sheet gets what a preview gives it
    assert set(review) == set(same) and same["concerns"] == review["concerns"]
    (e,) = imports.entries(m)
    assert (e["outcome"], e["attention"], e["reasons"], e["counts"]) == ("review", True, [LOUD], {"add": 2})
    assert imports.attention(m) == 1


def test_sending_it_from_the_review_sheet_puts_it_on_and_it_no_longer_needs_the_owner(sim_ipod, tmp_path, lyrics):
    lyrics.add("Loud Song")
    src = album_folder(tmp_path / "Album One", ["First Song", "Loud Song"])
    stopped, m = run("send", {"folder": str(src), "auto": True})
    assert stopped.verdict == "REVIEW" and imports.attention(m) == 1
    sent, _ = run("send", {"folder": str(src)})  # what the sheet's Send posts: a reviewed send, never stopped
    passed(sent)
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Loud Song"]
    got = imports.entries(m)
    assert [(e["uid"], e["outcome"], e["attention"]) for e in got] == [
        (sent.uid, "added", False),
        (stopped.uid, "review", False),
    ]
    assert imports.attention(m) == 0


def test_an_album_split_on_the_ipod_waits_for_the_owner_then_the_sheet_rebuilds_it(sim_ipod, tmp_path):
    a = sim_ipod.add_album(tracks=[{"title": "First Song", "plays": 2}])
    sim_ipod.add_album(tracks=[{"title": "Second Song", "track": 2}])
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    j, _ = run("send", {"folder": str(src), "auto": True})
    assert j.verdict == "REVIEW" and codes(j.result["concerns"]) == ["split"] and sim_ipod.sessions == []
    assert j.result["review"]["plan"]["split_on_ipod"] is True
    sent, _ = run("send", {"folder": str(src), "rebuild": True})
    passed(sent)
    after = sim_ipod.tracks("Album One")
    assert (
        len({t["album_pid"] for t in after}) == 1 and after[0]["plays"] == 2 and after[0]["sync_id"] != a[0]["sync_id"]
    )


def test_two_songs_with_one_track_number_wait_for_the_owner(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    album_folder(src, ["Second Song Edit"], first=2)
    j, _ = run("send", {"folder": str(src), "auto": True})
    assert j.verdict == "REVIEW" and j.result["concerns"] == [
        {
            "code": "duplicate_numbers",
            "reason": "2 songs are numbered 02: fix the track numbers in the folder",
            "song": 2,
        }
    ]
    assert sim_ipod.sessions == []


@pytest.mark.parametrize("extra", [{}, {"auto": False}, {"auto": "yes"}, {"auto": 1}])
def test_a_send_nobody_asked_to_check_is_never_stopped(sim_ipod, tmp_path, lyrics, extra):
    """Only an import (auto exactly true) stops for a concern: a send from the review sheet, the command line or a
    script goes ahead as it always has."""
    lyrics.add("Loud Song")
    src = album_folder(tmp_path / "Album One", ["First Song", "Loud Song"])
    j, _ = run("send", {"folder": str(src), **extra})
    passed(j)
    assert j.result["checks"]["flags"] and len(sim_ipod.sessions) == 1
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Loud Song"]


def test_an_import_the_cleaner_cannot_settle_fails_before_any_connection_and_needs_the_owner(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Mixed", ["First Song"])
    album_folder(src, ["Other Song"], first=2, album="Album Two", album_artist="Another Artist")
    j, m = run("send", {"folder": str(src), "auto": True})
    assert j.state == "failed" and "album artist not identical" in j.error
    assert sim_ipod.sessions == [] and not (sim_ipod.dirs.backups / f"ipod_backup_{j.uid}").exists()
    (e,) = imports.entries(m)
    assert (e["outcome"], e["attention"], e["album"]) == ("failed", True, None)
    assert e["reasons"] == [
        "The songs don't share one album artist",
        "The songs don't share one album name: is this more than one album?",
    ]


# ---- the history ---------------------------------------------------------------------------------------------------


def test_the_history_shows_per_song_what_an_import_changed(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Loud Song EXPLICIT"], untidy=True)
    (src / "02 Loud Song EXPLICIT.mp3").rename(src / "02 Loud Song.mp3")  # its title says EXPLICIT, its name doesn't
    j, m = run("send", {"folder": str(src), "auto": True})
    passed(j)
    assert (src / "02 Loud Song EXPLICIT.mp3").exists() and not (src / "02 Loud Song.mp3").exists()
    d = imports.detail(m, j.uid)
    assert (d["uid"], d["outcome"], d["counts"], d["attention"], d["job"]) == (j.uid, "added", {"add": 2}, False, j.id)
    first, loud = d["songs"]
    assert (first["n"], first["action"], first["file"], first["tags_written"]) == (1, "add", "01 First Song.mp3", True)
    assert "removed TPOS" in " ".join(first["tag_changes"]) and first["renamed_to"] is None
    assert (loud["title"], loud["file"], loud["renamed_to"]) == (
        "Loud Song EXPLICIT",
        "02 Loud Song.mp3",
        "02 Loud Song EXPLICIT.mp3",
    )
    backups = config.REPORTS / "tag_backups" / j.uid
    assert loud["old_tags"] == str(backups / "01_Album One" / "02 Loud Song.mp3.tagbak")
    assert Path(loud["old_tags"]).is_file() and Path(first["old_tags"]).is_file()
    assert not any(c.startswith(album.QUIET_CHANGES) for s in d["songs"] for c in s["tag_changes"])
    assert (d["tag_backup"], d["restore"]) == (str(backups), f"pomona restore-tags {j.uid}")
    assert d["problems"] == [] and d["review"] is None and d["concerns"] == [] and d["log"] and d["app_version"]


def test_the_history_of_a_stopped_import_has_its_plan_and_review_but_no_tag_changes(sim_ipod, tmp_path, lyrics):
    lyrics.add("Loud Song")
    src = album_folder(tmp_path / "Album One", ["First Song", "Loud Song"], untidy=True)
    j, m = run("send", {"folder": str(src), "auto": True})
    d = imports.detail(m, j.uid)
    assert d["outcome"] == "review" and d["review"]["album"] == "Album One" and d["concerns"][0]["code"] == "lyrics"
    assert [(s["n"], s["action"], s["tags_written"], s["tag_changes"]) for s in d["songs"]] == [
        (1, "add", False, []),
        (2, "add", False, []),
    ]
    assert d["tag_backup"] is None and d["restore"] is None


def test_dismissing_an_import_keeps_it_in_the_history_and_its_report_keeps_its_age(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Mixed", ["First Song"])
    album_folder(src, ["Other Song"], first=2, album_artist="Another Artist")
    j, m = run("send", {"folder": str(src), "auto": True})
    report = imports.report_path(j.uid)
    month_ago = time.time() - 30 * 86400
    os.utime(report, (month_ago, month_ago))
    assert imports.attention(m) == 1
    assert imports.dismiss(m, j.uid) is True
    (e,) = imports.entries(m)
    assert e["attention"] is False and e["dismissed"] and e["outcome"] == "failed"
    assert abs(report.stat().st_mtime - month_ago) < 1  # housekeeping still sees a month-old report
    assert json.loads(report.read_text(encoding="utf-8"))["dismissed"] == e["dismissed"]
    assert imports.attention(m) == 0
    assert imports.dismiss(m, "20261129_101500_a1b2c3") is False  # no report: nothing to dismiss
    for bad in ("../x", "", None, 3):
        with pytest.raises(ValueError):
            imports.dismiss(m, bad)


def test_an_import_still_waiting_for_the_ipod_shows_from_memory(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    m = jobs.Manager(wait_for_device=True)
    src = album_folder(tmp_path / "Album One", ["First Song"])
    j = m.submit(jobs.Job("send", "Import Album One", {"folder": str(src), "auto": True}))
    for _ in range(200):
        if j.state == "waiting":
            break
        time.sleep(0.02)
    (e,) = imports.entries(m)
    assert (e["uid"], e["job"], e["outcome"], e["attention"]) == (j.uid, j.id, "waiting", False)
    assert imports.detail(m, j.uid)["outcome"] == "waiting" and not imports.report_path(j.uid).exists()
    assert imports.dismiss(m, j.uid) is False


def _report(folder, outcome="review", files=None, auto=True, created=None, **result):
    """A send job's report on disk, as Job.report writes it."""
    params = {"folder": str(folder), "auto": auto, **({"files": files} if files else {})}
    j = jobs.Job("send", "Import", params)
    if created is not None:
        j.created = created
    j.state, j.verdict = {
        "review": ("done", "REVIEW"),
        "failed": ("failed", None),
        "check": ("done", "CHECK"),
        "added": ("done", "PASS"),
        "cancelled": ("cancelled", None),
    }[outcome]
    j.error = "ValueError: genre missing on every track; give a default" if outcome == "failed" else None
    j.result = {"plan": {"mode": "new", "counts": {"add": 2}, "actions": []}, "ops": {"insert_track": 2}, **result}
    j.report()
    return j


@pytest.mark.parametrize(
    "older, newer, needs",
    [
        (None, None, False),  # the whole folder again: what happened to it is what counts now
        (["01 a.mp3"], None, False),  # the whole folder takes a selection's place
        (["01 a.mp3"], ["01 a.mp3", "02 b.mp3"], False),  # and so do more of its songs
        (None, ["01 a.mp3"], True),  # but some songs don't take the whole folder's
        (["01 a.mp3"], ["02 b.mp3"], True),  # nor other songs
    ],
)
def test_a_later_import_of_the_same_songs_takes_the_place_of_one_that_needed_the_owner(tmp_path, older, newer, needs):
    m = jobs.Manager()
    _report(tmp_path / "Album One", "review", files=older, created=100.0)
    _report(tmp_path / "Album One", "added", files=newer, created=200.0)
    assert [e["outcome"] for e in imports.entries(m)] == ["added", "review"]
    assert imports.attention(m) == int(needs)


def test_what_needs_the_owner_and_what_does_not(tmp_path):
    m = jobs.Manager()
    _report(tmp_path / "A", "review", created=1.0, concerns=[{"code": "split", "reason": "split on the iPod"}])
    _report(tmp_path / "B", "failed", created=2.0)
    _report(tmp_path / "C", "check", created=3.0, problems=["#2: no cover"])
    _report(tmp_path / "D", "added", created=4.0)
    _report(tmp_path / "E", "failed", auto=False, created=5.0)  # a send someone was watching, not an import
    _report(tmp_path / "F", "review", created=6.0)
    _report(tmp_path / "F", "cancelled", created=7.0)  # a cancelled one takes no one's place
    got = {Path(e["folder"]).name + e["outcome"]: (e["attention"], e["reasons"]) for e in imports.entries(m)}
    assert got == {
        "Areview": (True, ["split on the iPod"]),
        "Bfailed": (True, [GENRE_ASK]),
        "Ccheck": (True, ["The iPod didn't show what was sent: #2: no cover"]),
        "Dadded": (False, []),
        "Efailed": (False, [GENRE_ASK]),
        "Freview": (True, []),
        "Fcancelled": (False, []),
    }
    assert imports.attention(m) == 4


def test_the_history_is_newest_first_and_reads_each_report_once_until_it_changes(tmp_path, monkeypatch):
    m = jobs.Manager()
    a = _report(tmp_path / "A", "added", created=300.0)
    b = _report(tmp_path / "B", "added", created=100.0)
    c = _report(tmp_path / "C", "added", created=200.0)
    assert [e["uid"] for e in imports.entries(m)] == [a.uid, c.uid, b.uid]
    reads = []
    real = imports._read
    monkeypatch.setattr(imports, "_read", lambda p: reads.append(p.name) or real(p))
    imports.entries(m)
    assert reads == []  # unchanged reports come from the cache
    imports.report_path(b.uid).write_text(json.dumps({"created": 400.0, "state": "done"}), encoding="utf-8")
    assert imports.entries(m)[0]["uid"] == b.uid and reads == [f"send_{b.uid}.json"]
    imports.report_path(c.uid).unlink()  # housekeeping took it: it goes from the list and the cache
    assert [e["uid"] for e in imports.entries(m)] == [b.uid, a.uid]
    assert imports.report_path(c.uid) not in imports._cache and imports.report_path(a.uid) in imports._cache


def test_a_damaged_or_foreign_report_is_left_out(tmp_path):
    m = jobs.Manager()
    good = _report(tmp_path / "A", "added")
    imports.report_path("20261129_101500_a1b2c3").write_text("{not json", encoding="utf-8")
    (config.REPORTS / "send_notauid.json").write_text("{}", encoding="utf-8")
    imports.report_path("20261129_101501_a1b2c3").write_text("[1, 2]", encoding="utf-8")
    (config.REPORTS / "replace_20261129_101502_a1b2c3.json").write_text("{}", encoding="utf-8")
    assert [e["uid"] for e in imports.entries(m)] == [good.uid]
    assert imports.detail(m, "20261129_101500_a1b2c3") is None and imports.detail(m, "../../x") is None


def test_the_history_is_at_most_its_limit(tmp_path):
    m = jobs.Manager()
    made = [_report(tmp_path / f"A{i}", "added", created=float(i)) for i in range(4)]
    assert [e["uid"] for e in imports.entries(m, limit=2)] == [made[3].uid, made[2].uid]


# ---- the API, the inbox and the switch ------------------------------------------------------------------------------


def _post(req, app, path, body):
    return req(path, data=json.dumps(body).encode(), headers={"X-Token": app.token, "Content-Type": "application/json"})


def _get(req, app, path):
    code, _, body = req(path, headers={"X-Token": app.token})
    return code, json.loads(body)


@pytest.fixture
def music(tmp_path, monkeypatch):
    """A music folder the API may use, holding Album One; the iPod is unplugged, so a send waits."""
    root = tmp_path / "Music"
    src = album_folder(root / "Album One", ["First Song"])
    rules = json.loads(config.RULES.read_text(encoding="utf-8"))
    config.RULES.write_text(json.dumps({**rules, "library_roots": [str(root)]}), encoding="utf-8")
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    return src


def test_an_import_from_the_window_is_sent_unless_reviews_come_first(api, music, tmp_path):
    app, _port, req = api
    code, _, body = _post(req, app, "/api/import", {"folder": str(music), "files": ["01 First Song.mp3"]})
    j = json.loads(body)
    assert code == 200 and (j["kind"], j["title"]) == ("send", "Import 1 song from Album One")
    params = app.jobs.get_job(j["id"]).params  # a selection of files never removes anything from the album
    assert params == {"folder": str(music), "files": ["01 First Song.mp3"], "auto": True, "remove_missing": False}
    code, _, body = _post(req, app, "/api/import", {"folder": str(music)})  # a whole folder is the album: mirrored
    assert app.jobs.get_job(json.loads(body)["id"]).params == {
        "folder": str(music),
        "auto": True,
        "remove_missing": True,
    }
    config.save_settings({"import_without_review": False})
    code, _, body = _post(req, app, "/api/import", {"folder": str(music)})
    j = json.loads(body)
    assert code == 200 and (j["kind"], j["title"]) == ("preview", "Check Album One")
    assert "auto" not in app.jobs.get_job(j["id"]).params
    outside = album_folder(tmp_path / "Elsewhere" / "Album Two", ["Other Song"], album="Album Two")
    assert _post(req, app, "/api/import", {"folder": str(outside)})[0] == 403  # the paths are checked as for a send


def test_the_history_routes_and_dismiss(api, tmp_path):
    app, _port, req = api
    stopped = _report(tmp_path / "A", "review", concerns=[{"code": "split", "reason": "split on the iPod"}])
    stopped_view = json.loads(imports.report_path(stopped.uid).read_text(encoding="utf-8"))
    assert stopped_view["result"]["concerns"]
    code, got = _get(req, app, "/api/imports")
    assert code == 200 and [(e["uid"], e["outcome"], e["attention"]) for e in got] == [(stopped.uid, "review", True)]
    status = _get(req, app, "/api/status")[1]
    assert "attention" not in status and status["activity"] == {"need": 1, "running": 0}  # Activity's badge
    code, d = _get(req, app, f"/api/imports/{stopped.uid}")
    assert code == 200 and d["reasons"] == ["split on the iPod"] and d["songs"] == [] and "log" in d
    assert _get(req, app, "/api/imports/20261129_101500_a1b2c3")[0] == 404
    assert _get(req, app, "/api/imports/nothing")[0] == 404
    code, _, body = _post(req, app, "/api/dismiss", {"uid": stopped.uid})
    assert code == 200 and json.loads(body) == {"ok": True}
    assert _get(req, app, "/api/status")[1]["activity"] == {"need": 0, "running": 0}
    assert _post(req, app, "/api/dismiss", {"uid": "../reports"})[0] == 400
    assert json.loads(_post(req, app, "/api/dismiss", {"uid": "20261129_101500_a1b2c3"})[2]) == {"ok": False}


def test_the_inbox_takes_an_import(music, monkeypatch):
    app = server.App(fake=True, watch=False)
    config.save_settings({"automation_inbox": True})
    box = inbox.Inbox(app)
    folder, _ = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    req = {"token": app.token, "id": "imp1", "kind": "import", "body": {"folder": str(music)}, "created": time.time()}
    (folder / "imp1.json").write_text(json.dumps(req), encoding="utf-8")
    assert box.poll_once() == 1
    out = json.loads((inbox.folders()[1] / "imp1.json").read_text(encoding="utf-8"))
    assert out["state"] == "accepted" and out["job"]["kind"] == "send"
    assert out["job"]["title"] == "Import Album One (automation)"
    assert app.jobs.get_job(out["job"]["id"]).params["auto"] is True
    assert "import" in inbox.JOB_KINDS and "import" in server.API_JOB_KINDS


def test_import_without_review_is_on_until_switched_off_and_takes_only_true_or_false():
    assert config.settings()["import_without_review"] is True and config.import_without_review() is True
    with pytest.raises(ValueError, match="import_without_review"):
        config.save_settings({"import_without_review": "no"})
    assert config.save_settings({"import_without_review": False})["import_without_review"] is False
    assert config.import_without_review() is False
    config.SETTINGS.write_text(json.dumps({"import_without_review": None}), encoding="utf-8")
    assert config.import_without_review() is True  # only a saved false switches it off


def test_the_window_has_the_switch_activity_and_imports_by_drop():
    """14 Dec 2026: History went into Activity (the owner's decision, 13 Dec: one place). Every import is a row there,
    the finished ones under Done; the line under the sidebar says only what is importing now."""
    ui = Path(server.UI)
    html, js = (ui / "index.html").read_text(encoding="utf-8"), (ui / "app.js").read_text(encoding="utf-8")
    act = (ui / "activity.js").read_text(encoding="utf-8")
    assert 'data-view="imports"' not in html and 'id="c-imp"' not in html and 'id="impline"' in html
    assert '<a data-view="activity"><i data-i="pulse"></i>Activity<span class="cnt" id="c-act"></span></a>' in html
    assert 'imports: "History"' not in js and not re.search(r"""["'`>][^"'`<\n]*\bHistory\b""", js + act + html)
    assert not re.search(r"""["'`>][^"'`<]*\bImports\b""", js + act + html)  # no text that sends the user to "Imports"
    settings = (ui / "settings.js").read_text(encoding="utf-8")  # Settings, Import and filing
    assert 'id="s-imp"' in settings and "import_without_review: e.target.checked" in settings
    assert 'api("import", {folder, ...opts})' in js  # Update from folder: the server decides how it goes
    assert 'api("drop", {paths, row: !!target' in js  # a drop or Import: the server says what each path is
    assert 'api("activity")' in act and 'api("imports/" + d.changes)' in act and 'api("dismiss", {uid: a.uid})' in act


def test_activitys_badge_counts_what_needs_you_and_spins_only_when_nothing_does():
    """One badge (decided 13 Dec 2026): the count of rows needing the owner, from every source; a small spinner while
    work runs and nothing needs the owner."""
    act = (Path(server.UI) / "activity.js").read_text(encoding="utf-8")
    body = act[act.index("function actStatus(st)") : act.index("function actLine(st)")]
    assert 'el.className = "cnt" + (need ? " warn" : running ? " run" : "");' in body
    assert 'el.innerHTML = need ? String(need) : running ? \'<span class="spin sm"></span>\' : "";' in body


def test_activity_says_when_the_search_box_is_filtering_it_and_how_to_clear_it():
    """18 Dec 2026: "christmas" left in the window's one search box showed 2 of dozens of albums ready to import, with
    nothing saying why. Activity says what it is showing, and clears the box in one click."""
    act = (Path(server.UI) / "activity.js").read_text(encoding="utf-8")
    css = (Path(server.UI) / "app.css").read_text(encoding="utf-8")
    body = act[act.index("function renderActivity()") :]
    assert 'Showing only what has "${esc(S.q)}" in it' in body and 'Nothing here has "${esc(S.q)}" in it.' in body
    assert body.count("${clear}") == 2 and ">Clear search</button>" in body  # on the line, and on "Nothing matches"
    assert body.index("act-filter") < body.index("ACT_GROUPS.map")  # before the groups
    assert '$("#q").value = ""; S.q = ""; render();' in body  # the same as deleting the text
    assert ".act-filter" in css and not re.search(r"\.act-(filter|clear)[^{]*\{[^}]*#[0-9a-fA-F]{3,6}", css)  # themed


def test_the_import_messages_say_it_compares_and_what_it_did():
    """A drop of an album already on the iPod is compared song by song; "is already on the iPod" read like a skip."""
    js = (Path(server.UI) / "app.js").read_text(encoding="utf-8")
    act = (Path(server.UI) / "activity.js").read_text(encoding="utf-8")
    assert "`Importing ${what}: comparing it with the iPod…`" in js
    assert "is already on the iPod" not in js + act
    body = act[act.index("function importOutcome(what, r)") : act.index("/* While Activity shows")]
    assert "checked against the iPod and already match the folder. Nothing to change." in body
    assert 'IMP_COUNTS.filter(([k]) => k !== "same" && c[k])' in body  # "1 added, 1 replaced"
    assert "is updated on the iPod" in body and "unchanged" in body


def test_an_import_that_needs_the_owner_is_listed_however_many_came_after(tmp_path):
    """3 Dec 2026: an import from 30 Nov that needed the owner was left out of History once a night's renames made
    over 150 newer imports, so the badge pointed at nothing to be found."""
    m = jobs.Manager()
    _report(tmp_path / "Old One", "review", created=1.0)
    for i in range(5):
        _report(tmp_path / f"Album {i}", "added", created=10.0 + i)
    got = imports.entries(m, limit=3)
    assert [Path(e["folder"]).name for e in got] == ["Album 4", "Album 3", "Album 2", "Old One"]
    assert got[-1]["attention"] and imports.attention(m) == 1
