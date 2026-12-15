"""Keep rules (decided 30 Nov 2026 for the iPod touch 6th generation: "part of the G7, by folder"): an iPod keeps the
albums in the folders its rules name. Once its library is read (when the rules say auto), or on Check now, a keep job
sends each album it doesn't have yet, one hands-off send per album that never removes anything. A finished keep send
is recorded, so an album isn't sent again until its songs change (pomona/devices/rules.py, pomona/jobs/kinds/keep.py).
"""

import json

import pytest

from pomona import config, jobs
from pomona.core import albumfolders
from pomona.devices import main, rules, store
from sim import album_folder, build_device, plug_in_many

A, B = "00008030-AAAAAAAAAAAAAAAA", "00008030-BBBBBBBBBBBBBBBB"  # A the main iPod, B the one with keep rules


@pytest.fixture
def music(tmp_path):
    """A music folder (the library root) with Gym holding two album folders, and Other with one."""
    root = tmp_path / "music"
    album_folder(root / "Gym" / "Release 1", ["Track One", "Track Two"], album="Release 1", album_artist="Club")
    album_folder(root / "Gym" / "Release 2", ["Track"], album="Release 2", album_artist="Club")
    album_folder(root / "Other" / "Elsewhere", ["Song"], album="Elsewhere", album_artist="Someone")
    offline = {"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}
    config.RULES.write_text(json.dumps({"library_roots": [str(root)], **offline}), encoding="utf-8")
    main.adopt(A, "Main iPod")
    return root


class Held(jobs.Manager):
    """A manager that holds what it is given instead of running it, so a test runs each step itself."""

    def __init__(self):
        super().__init__()
        self.held: list[jobs.Job] = []

    def submit(self, job):
        self._register(job)
        self.held.append(job)
        return job


# ---- the rules ----------------------------------------------------------------------------------------------------
def test_an_ipod_keeps_nothing_until_told_and_sends_when_it_connects_by_default(music):
    r = rules.load(B)
    assert r.keep == [] and r.auto is True and r.view() == {"keep": [], "auto": True}


def test_rules_are_saved_per_ipod_with_each_folder_once(music):
    gym = str(music / "Gym")
    r = rules.save(B, [gym, gym + "/", str(music / "Other")], auto=False)
    assert r.keep == [gym, str(music / "Other")] and r.auto is False
    assert rules.load(B) == r and rules.load(A).keep == []
    saved = json.loads((store.dirs(B).root / "rules.json").read_text(encoding="utf-8"))
    assert saved == {"version": 1, "keep": r.keep, "auto": False}
    assert rules.save(B, ["", gym]).keep == [gym]  # an empty entry is dropped


@pytest.mark.parametrize(
    ("keep", "auto", "why"),
    [
        ("not a list", True, "list"),
        (["x"] * (rules.MAX_FOLDERS + 1), True, "list"),
        ([], "yes", "true or false"),
        (["relative/folder"], True, "full path"),
        ([5], True, "full path"),
    ],
)
def test_rules_refuse_anything_else(music, keep, auto, why):
    with pytest.raises(ValueError, match=why):
        rules.save(B, keep, auto)


def test_a_folder_outside_the_music_folders_is_refused(music, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(ValueError, match="inside one of the music folders"):
        rules.save(B, [str(tmp_path / "elsewhere")])


def test_damaged_rules_are_taken_as_none(music):
    f = store.dirs(B).root / "rules.json"
    f.write_text("{not json", encoding="utf-8")
    assert rules.load(B).keep == []
    f.write_text(json.dumps({"keep": ["a", 5], "auto": "no"}), encoding="utf-8")
    assert rules.load(B) == rules.Rules(["a"], True)  # only false switches auto off


def test_keeps_tells_whether_a_folder_lies_under_a_kept_one(music):
    rules.save(B, [str(music / "Gym")])
    assert rules.keeps(B, str(music / "Gym")) and rules.keeps(B, str(music / "Gym" / "Release 1"))
    assert not rules.keeps(B, str(music / "Gymnastics")) and not rules.keeps(B, str(music / "Other"))


def test_due_is_what_the_ipod_lacks_until_a_keep_send_has_finished(music):
    rules.save(B, [str(music / "Gym")])
    snap = {"albums": [{"album": "Release 2", "album_artist": "Club"}]}
    due = rules.due(B, snap)
    assert [a.name for a in due] == ["Release 1"]
    rules.record(B, due[0])
    assert rules.due(B, None) == [a for a in rules.due(B, None) if a.name == "Release 2"]  # Release 1 was sent
    assert rules.due(A, None) == []  # A keeps nothing
    album_folder(music / "Gym" / "Release 1", ["Track One", "Track Two", "Bonus"], album="Release 1")
    assert [a.name for a in rules.due(B, snap)] == ["Release 1"]  # it changed: due again


def test_a_kept_folder_that_has_gone_is_skipped(music):
    rules.save(B, [str(music / "Gym")])
    (music / "Gym").rename(music / "Moved")
    assert rules.due(B, None) == []


# ---- the keep job -------------------------------------------------------------------------------------------------
def _keep(m, udid=B):
    return m.run_now(jobs.Job("keep", "Check", {}, device=False, udid=udid))


def test_the_keep_job_queues_one_hands_off_send_per_missing_album(music):
    m = Held()
    rules.save(B, [str(music / "Gym"), str(music / "Other")])
    m.set_library(B, {"albums": [{"album": "Elsewhere", "album_artist": "Someone"}], "songs": []})
    j = _keep(m)
    assert j.state == "done" and j.verdict == "PASS"
    sends = [s for s in m.held if s.kind == "send"]
    assert [s.params for s in sends] == [
        {"folder": str(music / "Gym" / f"Release {n}"), "auto": True, "remove_missing": False, "keep": True}
        for n in (1, 2)
    ]
    assert all(s.udid == B and s.device for s in sends)
    assert sends[0].title == "Keep Release 1 on " + main.label(B)
    assert j.result["queued"] == [s.params["folder"] for s in sends] and j.result["more"] == 0


def test_an_album_already_being_sent_isnt_queued_twice(music):
    m = Held()
    rules.save(B, [str(music / "Gym")])
    m.set_library(B, {"albums": [], "songs": []})
    _keep(m)
    first = [s for s in m.held if s.kind == "send"]
    _keep(m)
    assert [s for s in m.held if s.kind == "send"] == first  # both still waiting: nothing new
    first[0].state = "done"
    _keep(m)
    assert [s.params["folder"] for s in m.held if s.kind == "send"][-1] == first[0].params["folder"]


def test_the_keep_job_queues_at_most_max_at_a_time(music, monkeypatch):
    monkeypatch.setattr("pomona.jobs.kinds.keep.MAX", 1)
    m = Held()
    rules.save(B, [str(music / "Gym")])
    m.set_library(B, {"albums": [], "songs": []})
    j = _keep(m)
    assert len([s for s in m.held if s.kind == "send"]) == 1 and j.result["more"] == 1
    assert "1 more at the next check" in "\n".join(j.log)


def test_without_rules_or_a_read_library_the_keep_job_sends_nothing(music):
    m = Held()
    j = _keep(m)
    assert j.verdict == "PASS" and m.held == [] and "keeps no folders" in "\n".join(j.log)
    rules.save(B, [str(music / "Gym")])
    j = _keep(m)
    assert j.verdict == "CHECK" and "hasn't been read yet" in "\n".join(j.log)
    assert not [s for s in m.held if s.kind == "send"]


def test_the_keep_job_needs_an_ipod(music):
    j = _keep(Held(), udid="")
    assert j.state == "failed" and "needs an iPod" in j.error


# ---- end to end on two simulated iPods ----------------------------------------------------------------------------
def test_reading_an_ipod_with_rules_sends_it_what_it_lacks_and_records_it(music, tmp_path, monkeypatch):
    a = build_device(tmp_path / "a", albums=[{"album": "Album A", "tracks": ["First Song"]}], name="Main", serial=A)
    b = build_device(
        tmp_path / "b",
        albums=[{"album": "Release 2", "album_artist": "Club", "tracks": ["Track"]}],
        name="Gym iPod",
        serial=B,
    )
    plug_in_many(monkeypatch, a, b)
    monkeypatch.setattr(jobs, "itunes_running", lambda *x, **k: False)
    rules.save(B, [str(music / "Gym")])
    m = Held()

    read = m.run_now(jobs.Job("refresh", "Read", {}, udid=B))
    assert read.verdict == "PASS", read.error
    (keep,) = [j for j in m.held if j.kind == "keep"]
    assert keep.udid == B and not keep.device

    m.run_now(jobs.Job("refresh", "Read", {}, udid=B))
    assert len([j for j in m.held if j.kind == "keep"]) == 1  # one waiting already: not queued again

    m.held.remove(keep)
    m.run_now(keep)
    (send,) = [j for j in m.held if j.kind == "send"]
    m.held.remove(send)
    m.run_now(send)
    assert send.state == "done" and send.verdict == "PASS", (send.error, send.log[-5:])
    assert {t["title"] for t in b.tracks("Release 1")} == {"Track One", "Track Two"}
    assert {t["album"] for t in b.tracks()} == {"Release 1", "Release 2"}  # nothing removed
    assert {t["album"] for t in a.tracks()} == {"Album A"}  # the main iPod is untouched
    assert rules.due(B, None) == [x for x in rules.due(B, None) if x.name == "Release 2"]  # Release 1 recorded
    assert (music / "Gym" / "Release 1").is_dir()  # kept where it is: filing is for the main iPod's incoming folder


def test_an_ipod_whose_rules_dont_say_auto_isnt_checked_on_reading(music, tmp_path, monkeypatch):
    b = build_device(tmp_path / "b", name="Gym iPod", serial=B)
    plug_in_many(monkeypatch, b)
    monkeypatch.setattr(jobs, "itunes_running", lambda *x, **k: False)
    rules.save(B, [str(music / "Gym")], auto=False)
    m = Held()
    assert m.run_now(jobs.Job("refresh", "Read", {}, udid=B)).verdict == "PASS"
    assert not [j for j in m.held if j.kind == "keep"]


def test_a_keep_send_that_needed_a_look_isnt_recorded(music, monkeypatch):
    from pomona.jobs.kinds import send as send_mod

    rules.save(B, [str(music / "Gym")])
    calls = []
    monkeypatch.setattr(rules, "record", lambda *a: calls.append(a))
    step = send_mod.Send.__new__(send_mod.Send)
    step.job = jobs.Job("send", "Keep", {"folder": str(music / "Gym" / "Release 1"), "keep": True}, udid=B)
    step.manager, step.folder = Held(), music / "Gym" / "Release 1"
    step.job.verdict = "CHECK"
    monkeypatch.setattr(
        "pomona.plugins.auto_import.filing.file_album", lambda *a: type("O", (), {"moved_to": "", "why": ""})()
    )
    step.after()
    assert calls == []
    step.job.verdict = "PASS"
    step.after()
    assert [(u, x.name) for u, x in calls] == [(B, "Release 1")]


# ---- the API and the window ---------------------------------------------------------------------------------------
def test_the_api_lists_and_settles_each_ipods_rules(api, music):
    app, _port, req = api
    h = {"X-Token": app.token, "Content-Type": "application/json"}
    from pomona.devices import registry

    registry.seen(A, "Main iPod")
    registry.seen(B, "Gym iPod")
    out = json.loads(req("/api/rules", headers=h)[2])
    assert out[B] == {"name": "Gym iPod", "main": False, "keep": [], "auto": True}
    assert out[A]["main"] is True and store.FAKE not in out

    body = json.dumps({"device": B, "keep": [str(music / "Gym")], "auto": False}).encode()
    code, _h, text = req("/api/rules", data=body, headers=h)
    assert code == 200 and json.loads(text) == {"device": B, "keep": [str(music / "Gym")], "auto": False}
    assert rules.load(B).keep == [str(music / "Gym")]

    code, _h, text = req("/api/rules", data=json.dumps({"device": B, "keep": ["/nowhere"]}).encode(), headers=h)
    assert code == 400 and "full path" in text and rules.load(B).keep == [str(music / "Gym")]


def test_check_now_queues_a_keep_job_for_the_ipod_named(api, music, monkeypatch):
    app, _port, req = api
    h = {"X-Token": app.token, "Content-Type": "application/json"}
    from pomona.devices import registry

    registry.seen(B, "Gym iPod")
    got = []
    monkeypatch.setattr(app.jobs, "submit", lambda j: got.append(j) or j)
    code, _h, text = req("/api/keep", data=json.dumps({"device": B}).encode(), headers=h)
    assert code == 200, text
    (j,) = got
    assert j.kind == "keep" and not j.device and j.udid == B


def test_the_settings_have_an_ipods_section(api):
    req = api[2]
    js = req("/static/devices.js")[2]
    assert "const deviceSettings" in js and 'api("rules", {device: u, keep, auto})' in js
    assert 'api("keep", {device: u})' in js and 'pick("folder")' in js and "Send when it connects" in js
    assert "deviceSettings.html(st)" in req("/static/settings.js")[2]  # in Settings, iPods


def test_scripts_can_ask_for_a_keep_check():
    from pomona import inbox

    assert "keep" in inbox.JOB_KINDS


def test_incoming_and_rules_share_the_album_summary(music):
    a = albumfolders.summary(music / "Gym" / "Release 1")
    assert (a.album, a.album_artist, a.songs) == ("Release 1", "Club", 2)
