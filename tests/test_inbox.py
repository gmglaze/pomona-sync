"""The automation inbox (pomona/inbox.py): requests as files, off until switched on, checked as the API checks a
request, run once, and answered in the outbox. Ends with a real send through the inbox to the simulated iPod."""

import json
import time
from pathlib import Path

import pytest

from pomona import config, inbox, jobs, server
from sim import album_folder

REAL_START = inbox.Inbox.start  # conftest keeps the background thread out of every other test


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "Music"
    (root / "Album One").mkdir(parents=True)
    config.RULES.write_text(
        json.dumps({"library_roots": [str(root)], "catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}),
        encoding="utf-8",
    )
    return root


@pytest.fixture
def box(lib, monkeypatch):
    """An app with the inbox switched on; nothing runs on a device or in the preview pool unless a test says so."""
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    app = server.App(fake=True, watch=False)
    app.jobs.previews.submit = lambda *a, **k: None
    config.save_settings({"automation_inbox": True})
    return app, inbox.Inbox(app)


def drop(app, rid="r1", kind="status", body=None, name=None, **over):
    req = {
        "token": app.token,
        "id": rid,
        "kind": kind,
        "body": {} if body is None else body,
        "created": time.time(),
        **over,
    }
    folder, _ = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{name or rid}.json"
    f.write_text(json.dumps(req), encoding="utf-8")
    return f


def answer(rid):
    return json.loads((inbox.folders()[1] / f"{rid}.json").read_text(encoding="utf-8"))


# ---- the switch --------------------------------------------------------------------------------------------------


def test_it_is_off_until_switched_on(lib):
    app = server.App(fake=True, watch=False)
    assert config.settings()["automation_inbox"] is False
    f = drop(app)
    assert inbox.Inbox(app).poll_once() == 0
    assert f.exists() and not inbox.folders()[1].exists()  # not read, nothing answered, no outbox made


def test_the_switch_takes_only_true_or_false():
    with pytest.raises(ValueError, match="automation_inbox"):
        config.save_settings({"automation_inbox": "yes"})
    assert config.save_settings({"automation_inbox": True})["automation_inbox"] is True


def test_the_settings_panel_has_the_switch():
    js = (Path(server.UI) / "settings.js").read_text(encoding="utf-8")  # Settings, Automation
    assert 'id="s-auto"' in js and "automation_inbox: e.target.checked" in js


# ---- what it answers -----------------------------------------------------------------------------------------------


def test_status_is_answered_and_leaves_dropped_paths_for_the_window(box, lib):
    app, ib = box
    app.hand_in([str(lib / "Album One")])
    f = drop(app)
    assert ib.poll_once() == 1
    a = answer("r1")
    assert a["state"] == "done" and a["status"]["version"] and a["id"] == "r1"
    assert not f.exists()  # read once, then gone
    assert app.status()["pending_paths"] == [str(lib / "Album One")]


def test_a_job_is_accepted_shown_as_automation_and_reported_when_it_ends(box, lib):
    app, ib = box
    drop(app, kind="preview", body={"folder": str(lib / "Album One")})
    ib.poll_once()
    a = answer("r1")
    assert a["state"] == "accepted" and a["job"]["title"].endswith("(automation)")
    j = app.jobs.get_job(a["job"]["id"])
    j.state, j.verdict = "done", "PASS"
    j.say("all good")
    ib.poll_once()
    b = answer("r1")
    assert b["state"] == "done" and b["job"]["verdict"] == "PASS" and b["job"]["log"][-1].endswith("all good")
    assert ib.open == {}


def test_a_request_runs_once(box, lib):
    app, ib = box
    drop(app, kind="preview", body={"folder": str(lib / "Album One")})
    ib.poll_once()
    ib.poll_once()
    assert len([j for j in app.jobs.list_jobs() if j.kind == "preview"]) == 1


def test_an_unreadable_file_name_still_gets_an_answer(box):
    _app, ib = box
    folder, _ = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "..odd name!.json").write_text("not json", encoding="utf-8")
    ib.poll_once()
    assert answer("odd_name_")["state"] == "refused"


# ---- what it refuses -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over, why",
    [
        ({"token": "guessed"}, "wrong or old token"),
        ({"token": None}, "wrong or old token"),
        ({"created": 1}, "at most 10 minutes ago"),
        ({"created": True}, "at most 10 minutes ago"),
        ({"created": "now"}, "at most 10 minutes ago"),
        ({"kind": "settings"}, "kind must be one of"),
        ({"kind": "update"}, "kind must be one of"),
        ({"kind": "open"}, "kind must be one of"),
        ({"body": []}, "body must be a JSON object"),
    ],
)
def test_requests_the_api_would_refuse_are_refused(box, over, why):
    app, ib = box
    drop(app, **over)
    ib.poll_once()
    a = answer("r1")
    assert a["state"] == "refused" and why in a["error"], a
    assert app.jobs.list_jobs() == []


def test_a_far_future_request_is_refused(box):
    app, ib = box
    drop(app, created=time.time() + 3600)
    ib.poll_once()
    assert "10 minutes" in answer("r1")["error"]


@pytest.mark.parametrize("rid", ["", "../up", "a/b", "x" * 65, 7, None])
def test_the_id_must_be_a_plain_name(box, rid):
    app, ib = box
    drop(app, rid=rid, name="bad")
    ib.poll_once()
    a = answer("bad")  # answered under the file's own (safe) name
    assert a["state"] == "refused" and "plain name" in a["error"]


def test_a_path_outside_the_music_folders_is_refused(box, tmp_path):
    app, ib = box
    outside = tmp_path / "Elsewhere" / "Album Two"
    outside.mkdir(parents=True)
    drop(app, kind="send", body={"folder": str(outside)})
    ib.poll_once()
    a = answer("r1")
    assert a["state"] == "refused" and str(outside) in a["error"]
    assert app.jobs.list_jobs() == []


def test_files_must_be_plain_names(box, lib):
    app, ib = box
    drop(app, kind="send", body={"folder": str(lib / "Album One"), "files": ["../../x.mp3"]})
    ib.poll_once()
    assert "names of songs" in answer("r1")["error"]


def test_not_json_and_not_an_object_are_refused(box):
    _app, ib = box
    folder, _ = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.json").write_text("{", encoding="utf-8")
    (folder / "b.json").write_text("[1, 2]", encoding="utf-8")
    ib.poll_once()
    assert "not JSON" in answer("a")["error"] and "JSON object" in answer("b")["error"]


def test_a_byte_order_mark_is_fine(box):
    app, ib = box
    f = drop(app)
    f.write_bytes(b"\xef\xbb\xbf" + f.read_bytes())  # what Windows PowerShell 5 writes
    ib.poll_once()
    assert answer("r1")["state"] == "done"


def test_a_request_over_1_mb_is_refused(box):
    app, ib = box
    drop(app, body={"pad": "x" * (server.MAX_BODY + 1)})
    ib.poll_once()
    assert "larger than 1 MB" in answer("r1")["error"]


def test_at_most_20_inbox_jobs_wait_at_once(box, lib, monkeypatch):
    app, ib = box
    monkeypatch.setattr(inbox, "MAX_OPEN", 2)
    for i in range(3):
        drop(app, rid=f"r{i}", kind="preview", body={"folder": str(lib / "Album One")})
    ib.poll_once()
    assert [answer(f"r{i}")["state"] for i in range(3)] == ["accepted", "accepted", "refused"]
    assert "already waiting" in answer("r2")["error"]


def test_cancel_works_only_on_inbox_jobs(box, lib):
    app, ib = box
    own = app.submit("refresh", {})  # a job from the window
    drop(app, rid="c1", kind="cancel", body={"job": own["id"]})
    drop(app, rid="r1", kind="refresh")
    ib.poll_once()
    assert "only a job started from the inbox" in answer("c1")["error"]
    mine = answer("r1")["job"]["id"]
    drop(app, rid="c2", kind="cancel", body={"job": mine})
    ib.poll_once()
    assert answer("c2")["cancelled"] is True and app.jobs.get_job(own["id"]).state != "cancelled"
    ib.poll_once()
    assert answer("r1")["state"] == "cancelled"


def test_a_job_that_is_gone_is_reported_as_unknown(box, lib):
    app, ib = box
    drop(app, kind="refresh")
    ib.poll_once()
    jid = answer("r1")["job"]["id"]
    with app.jobs._jobs_lock:
        del app.jobs._jobs[jid]
    ib.poll_once()
    assert answer("r1")["state"] == "unknown"


def test_the_loop_starts_reads_and_stops(box):
    app, ib = box
    ib.poll = 0.05
    drop(app)
    assert REAL_START(ib) is ib and REAL_START(ib)._thread is ib._thread  # starting twice keeps one thread
    try:
        for _ in range(100):
            if (inbox.folders()[1] / "r1.json").exists():
                break
            time.sleep(0.05)
        assert answer("r1")["state"] == "done"
    finally:
        ib.stop()
    assert not ib._thread.is_alive()


# ---- end to end ----------------------------------------------------------------------------------------------------


def test_a_send_through_the_inbox_reaches_the_simulated_ipod(sim_ipod, lib):
    src = album_folder(lib / "Album One", ["First Song", "Second Song"])
    app = server.App(fake=False, watch=False)
    config.save_settings({"automation_inbox": True})
    ib = inbox.Inbox(app)
    drop(app, rid="send1", kind="send", body={"folder": str(src)})
    ib.poll_once()
    assert answer("send1")["state"] == "accepted"
    for _ in range(300):
        ib.poll_once()
        if answer("send1")["state"] != "accepted":
            break
        time.sleep(0.05)
    a = answer("send1")
    assert a["state"] == "done" and a["job"]["verdict"] == "PASS", a["job"]["log"][-8:]
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Second Song"]


# ---- the client (tools/pomona_inbox.py) ----------------------------------------------------------------------------


def _client():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "pomona_inbox", Path(server.__file__).resolve().parent.parent / "tools" / "pomona_inbox.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def served(box):
    """The inbox polling in the background and app.port written, as in the running app."""
    from pomona.core import fsutil

    app, ib = box
    fsutil.atomic_write_json(config.DATA / "app.port", {"port": 1, "token": app.token, "pid": 1})
    ib.poll = 0.02
    REAL_START(ib)
    yield app, ib
    ib.stop()


def test_the_client_gets_an_answer_and_says_ok(served, capsys):
    cli = _client()
    assert cli.main(["--data", str(config.DATA), "status", "--wait", "10"]) == 0
    assert json.loads(capsys.readouterr().out)["status"]["version"]


def test_the_client_reports_a_refusal(served, tmp_path, capsys):
    cli = _client()
    code = cli.main(
        ["--data", str(config.DATA), "send", json.dumps({"folder": str(tmp_path / "Elsewhere")}), "--wait", "10"]
    )
    assert code == 1 and json.loads(capsys.readouterr().out)["state"] == "refused"


def test_the_client_waits_for_the_job_to_end(served, lib):
    app, ib = served
    cli = _client()
    import threading

    got = {}
    t = threading.Thread(
        target=lambda: got.update(
            cli.request(config.DATA, "preview", {"folder": str(lib / "Album One")}, wait=10, poll=0.02, rid="w1")
        )
    )
    t.start()
    for _ in range(200):
        if ib.open:
            break
        time.sleep(0.02)
    j = app.jobs.get_job(next(iter(ib.open)))
    j.state, j.verdict = "done", "CHECK"
    t.join(10)
    assert got["state"] == "done" and not cli.ok(got)


def test_the_client_times_out_when_nobody_reads(lib, capsys):
    from pomona.core import fsutil

    fsutil.atomic_write_json(config.DATA / "app.port", {"port": 1, "token": "t", "pid": 1})
    cli = _client()
    assert cli.main(["--data", str(config.DATA), "status", "--wait", "0.2"]) == 2
    assert "switched on" in json.loads(capsys.readouterr().out)["error"]


def test_the_inbox_offers_exactly_the_job_kinds_the_api_does():
    """Two hand-kept lists (found by SA-12, 28 Nov): a kind added to one and not the other would be refused there."""
    assert set(inbox.JOB_KINDS) == set(server.API_JOB_KINDS)
