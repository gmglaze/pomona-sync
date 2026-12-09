"""Scans on the home server (explicit/remote.py; worker.call with Settings' "The home server"): each worker request
goes to the scan service (tools/scan_service.py, run here against the fake worker) and comes back as this PC's worker
would answer it: the probe excerpts in the folder asked, the clean copy at its path, progress relayed, Cancel and the
time limit kept. A server that can't be reached hands the step to this PC's worker (when one is set up); an error the
server reports doesn't. The token is never in a log, a view, a message or a repr. Made-up songs and tokens only."""

import dataclasses
import json
import logging
import os
import shutil
import socket
import time
from pathlib import Path

import pytest

from conftest import make_track
from helpers_explicit import install_fake_worker
from helpers_scanservice import requests_seen, start
from pomona import config
from pomona.plugins.explicit_content.explicit import pipeline, remote, service, worker
from test_explicit_pipeline import DUR, LINES, ctx_for, original, reads_for, service_decide

TECH = {"muffle_hz": 340.0, "duck_db": -24.0, "max_gain_db": 18.0}
ITEMS = [{"id": "c1", "seg": [1, 3], "ctx": [0, 4], "t0": 2, "t1": 2.3, "renders": [{"name": "original"}]}]
EDITS = [{"t0": 1.0, "t1": 1.3, "tech": "mute", "seg": [0, 3]}]


@pytest.fixture
def svc(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch)
    yield s
    s.stop()


def _remote(svc, shared=None, token=None, local=None):
    srv = worker.Server(svc.address, token or svc.token, str(svc.laptop) if shared is None else shared)
    base = local or worker.Worker("", "", "", 60.0)
    return worker.Worker(base.python, base.script, base.models, 60.0, base.ffmpeg, srv)


def _closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _server_settings(address, token, local=True, **k):
    """Settings that send scans to the home server, with this PC's fake worker set up beside it or not."""
    config.save_settings({"explicit_where": "server", "explicit_server": address, **k})
    if not local:
        config.save_settings({"explicit_python": "", "explicit_worker": "", "explicit_models": ""})
    service.save_server_token(token)


# ---- the round trip --------------------------------------------------------------------------------------------------


def test_a_probes_request_on_the_server_writes_its_excerpts_where_it_was_asked(svc, tmp_path):
    song = make_track(tmp_path / "pc", "01 Song.mp3", [])  # outside the shared folder: uploaded
    out_dir = tmp_path / "probes"
    out_dir.mkdir()
    said = []
    payload = {"file": str(song), "out_dir": str(out_dir), "technique": TECH, "items": ITEMS}
    ans = worker.call(_remote(svc), "probes", payload, cache=tmp_path / "work" / "a1", progress=said.append)
    got = worker.probes(ans, ["c1"], out_dir)
    assert got["c1"][0]["file"] == "c1_original.mp3" and (out_dir / "c1_original.mp3").read_bytes() == b"ID3 probe"
    assert said == ["probes started"] and not (tmp_path / "work" / "a1").exists()  # no working folder here
    [asked] = requests_seen(svc)
    assert asked["out_dir"] != str(out_dir) and "a1" not in asked["cache"]
    assert [p.name for p in svc.service.uploads.dir.iterdir()] == [Path(asked["file"]).name]
    assert not list((svc.work / "jobs").iterdir())  # released once its files came back


def test_a_render_on_the_server_lands_at_its_out_path(svc, tmp_path):
    song = make_track(svc.laptop / "Album", "01 Song.mp3", [])
    on_nas = svc.nas / "Album" / song.name
    on_nas.parent.mkdir()
    shutil.copyfile(song, on_nas)
    out = tmp_path / "work" / "sha" / "clean.mp3"  # its folder isn't there yet, as for a scan on the server
    ans = worker.call(_remote(svc), "render", {"file": str(song), "out": str(out), "technique": TECH, "edits": EDITS})
    assert ans["out"] == str(out) and out.read_bytes() == song.read_bytes()
    assert worker.rendered(ans, out, {"mute"})["identity"] is True
    assert requests_seen(svc)[-1]["file"] == os.path.realpath(on_nas)  # read where it is: by its mapped path
    assert not list(svc.service.uploads.dir.iterdir()) and not list(out.parent.glob(".*part"))


def test_a_song_the_server_cant_read_where_it_is_is_uploaded_after_all(svc, tmp_path):
    song = make_track(svc.laptop / "Only Here", "01 Song.mp3", [])  # in the shared folder, but not on the NAS
    ans = worker.call(_remote(svc), "asr", {"file": str(song), "passes": [], "words": [], "salt": "s"})
    assert ans["ok"] and len(list(svc.service.uploads.dir.iterdir())) == 1


def test_a_song_already_uploaded_isnt_sent_again(svc, tmp_path, monkeypatch):
    song = make_track(tmp_path / "pc", "01 Song.mp3", [])
    w = _remote(svc)
    worker.call(w, "asr", {"file": str(song), "passes": [], "words": [], "salt": "s"})
    puts = []
    real = remote.Client.call
    monkeypatch.setattr(remote.Client, "call", lambda self, m, p, *a, **k: puts.append(m) or real(self, m, p, *a, **k))
    worker.call(w, "asr", {"file": str(song), "passes": [], "words": [], "salt": "s"})
    assert "PUT" not in puts and len(requests_seen(svc)) == 2


def test_a_whole_scan_and_clean_run_on_the_server(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch, data={"reads": reads_for(LINES), "duration": DUR})
    try:
        album = original(s.laptop / "Nova Bright - Glass Album")  # in the shared folder, as this PC names it
        shutil.copytree(album.parent, s.nas / album.parent.name)  # and on the server, where it reads it
        ctx = ctx_for(tmp_path, _remote(s))
        rec = pipeline.scan_track(ctx, album)
        assert rec["state"] == "review" and rec["stage"] == "S7"
        assert all(ctx.store.probe_file(rec["sha"], p["file"]) for p in rec["candidates"][0]["probes"])
        asked = requests_seen(s)
        assert [r["op"] for r in asked] == ["asr", "asr", "locate", "probes"]
        assert {r["file"] for r in asked} == {os.path.realpath(s.nas / album.parent.name / album.name)}
        assert len({r["cache"] for r in asked}) == 1  # the song's steps share one working folder there
        service_decide(ctx, rec, "approve")
        done = pipeline.clean_track(ctx, rec, tmp_path / "backups")
        assert done["state"] == "installed" and Path(done["output"]["file"]).is_file()
        assert requests_seen(s)[-1]["op"] == "render" and not list(s.service.uploads.dir.iterdir())
    finally:
        s.stop()


# ---- when the server can't be reached ----------------------------------------------------------------------------


def test_a_server_that_cant_be_reached_hands_the_step_to_this_pc(tmp_path, monkeypatch, caplog):
    log = install_fake_worker(tmp_path, monkeypatch)
    _server_settings(f"127.0.0.1:{_closed_port()}", "t" * 40)
    w, why = service.worker_setup()
    assert w is not None and w.local and w.server is not None, why
    said = []
    ans = worker.call(w, "ping", {}, progress=said.append)
    assert ans["worker"] == "fake" and said[0] == remote.ON_THIS_PC and said[1] == "ping started"
    assert json.loads(log.read_text().splitlines()[-1])["op"] == "ping"  # this PC's worker answered
    assert "can't be reached" in caplog.text and "t" * 40 not in caplog.text


def test_with_no_worker_on_this_pc_an_unreachable_server_fails_the_step(tmp_path):
    w = worker.Worker("", "", "", 5.0, server=worker.Server(f"127.0.0.1:{_closed_port()}", "t" * 40))
    with pytest.raises(worker.WorkerError, match=r"can't be reached.*no audio worker set up"):
        worker.call(w, "ping", {})


def test_a_connection_lost_while_a_step_runs_there_is_tried_again_then_handed_over(svc, monkeypatch):
    monkeypatch.setattr(remote, "GRACE_S", 0.3)
    monkeypatch.setattr(remote, "POLL_S", 0.1)
    calls = []
    real = remote.Client.call

    def flaky(self, method, path, *a, **k):
        if method == "GET" and path.startswith("/v1/jobs/"):
            calls.append(path)
            raise remote.Unreachable("the connection to the home server was lost (test)")
        return real(self, method, path, *a, **k)

    monkeypatch.setattr(remote.Client, "call", flaky)
    with pytest.raises(worker.WorkerError, match=r"lost.*no audio worker"):
        worker.call(_remote(svc), "ping", {})
    assert len(calls) >= 2  # tried again before it gave up


# ---- what the server says ------------------------------------------------------------------------------------------


def test_an_error_the_server_reports_is_the_steps_error_with_no_fallback(svc, tmp_path, monkeypatch):
    log = install_fake_worker(tmp_path, monkeypatch, mode="error")  # this PC's worker: never asked
    monkeypatch.setenv("FAKE_WORKER_LOG", str(svc.folder / "worker" / "requests.jsonl"))
    local, _ = worker.setup(config.settings())
    with pytest.raises(worker.WorkerError, match="no faster-whisper model"):
        worker.call(_remote(svc, local=local), "ping", {})
    assert [r["models"] for r in requests_seen(svc)] == [str(svc.folder / "models")] and not log.exists()


def test_a_wrong_token_is_said_plainly_and_not_handed_to_this_pc(svc, tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch)
    local, _ = worker.setup(config.settings())
    with pytest.raises(worker.WorkerError, match="refused Pomona's token"):
        worker.call(_remote(svc, token="w" * 40, local=local), "ping", {})
    assert requests_seen(svc) == []


def test_a_request_the_server_refuses_is_the_steps_error(svc, tmp_path):
    song = make_track(tmp_path / "pc", "01 Song.mp3", [])
    w = _remote(svc)
    with pytest.raises(worker.WorkerError, match="the home server: a step must be"):
        remote.Client(w.server).submit({"protocol": 1, "op": "nothing"}, 10, song, 1 << 20)


def test_a_server_with_an_older_worker_script_says_to_set_it_up_again(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch, worker_line='WORKER = "1.0"\n')
    try:
        with pytest.raises(worker.WorkerError, match=r"version 1\.0, this Pomona needs.*setup_scan_service"):
            worker.call(_remote(s), "ping", {})
    finally:
        s.stop()


def test_a_step_the_server_stopped_or_failed_is_the_steps_error(svc):
    c = remote.Client(_remote(svc).server)
    with pytest.raises(worker.WorkerError, match="took longer"):
        c.finish("0" * 16, {"state": "failed", "error": "the worker took longer than 5 s and was stopped"}, "ping", {})
    with pytest.raises(worker.WorkerError, match="stopped this step"):
        c.finish("0" * 16, {"state": "cancelled"}, "ping", {})
    out, code, tail = c.finish("0" * 16, {"state": "done", "answer": None, "code": 3, "tail": ["boom", 5]}, "ping", {})
    assert (out, code, tail) == (b"", 3, ["boom"])


def test_files_a_status_lists_are_taken_only_as_plain_names_with_their_checks():
    good = {"name": "c1_original.mp3", "size": 9, "sha256": "a" * 64}
    bad = [
        {"name": "../x.mp3", "size": 9, "sha256": "a" * 64},
        {"name": "c1.mp3", "size": -1, "sha256": "a" * 64},
        {"name": "c2.mp3", "size": 9, "sha256": "zz"},
        {"name": "c3.mp3", "size": True, "sha256": "a" * 64},
        "c4.mp3",
    ]
    assert remote._listed([good, *bad]) == {"c1_original.mp3": (9, "a" * 64)}
    assert remote._listed("nope") == {}


def test_a_file_that_comes_back_damaged_is_refused(svc, tmp_path, monkeypatch):
    real = remote._listed
    monkeypatch.setattr(remote, "_listed", lambda files: {k: (v[0], "f" * 64) for k, v in real(files).items()})
    song = make_track(tmp_path / "pc", "01 Song.mp3", [])
    payload = {"file": str(song), "out_dir": str(tmp_path), "technique": TECH, "items": ITEMS}
    with pytest.raises(worker.WorkerError, match="came back from the home server damaged"):
        worker.call(_remote(svc), "probes", payload)
    assert not list(tmp_path.glob("*.mp3")) and not list(tmp_path.glob(".*part"))


# ---- Cancel and the time limit --------------------------------------------------------------------------------------


def test_cancel_stops_the_step_on_the_server(svc, monkeypatch):
    monkeypatch.setenv("FAKE_WORKER_MODE", "slow")
    t0 = time.monotonic()
    with pytest.raises(worker.WorkerCancelled):
        worker.call(_remote(svc), "ping", {}, cancelled=lambda: time.monotonic() - t0 > 0.5)
    assert time.monotonic() - t0 < 10
    end = time.monotonic() + 10
    while svc.service.jobs and time.monotonic() < end:
        time.sleep(0.05)
    assert not svc.service.jobs and svc.service.running is None  # stopped there, and its folder gone


def test_the_time_limit_holds_for_a_step_on_the_server(svc, monkeypatch):
    monkeypatch.setenv("FAKE_WORKER_MODE", "slow")
    with pytest.raises(worker.WorkerError, match="took longer than"):
        worker.call(_remote(svc), "ping", {}, timeout=0.5)


def test_a_step_waiting_its_turn_says_so(svc, monkeypatch):
    said = []
    remote._waiting(2, 0, said.append)
    remote._waiting(2, 2, said.append)
    remote._waiting(1, 2, said.append)
    assert said == ["waiting for the home server: 2 steps ahead", "waiting for the home server: 1 step ahead"]


# ---- Test worker and Settings -------------------------------------------------------------------------------------


def test_test_worker_asks_the_servers_worker(svc):
    _server_settings(svc.address, svc.token, local=False)
    got = service.ping()
    assert got["ok"] and got["ready"] and got["where"] == "server" and got["service"] == "1.0"
    assert got["packages"] == {"numpy": "2.0", "torch": None}


def test_test_worker_says_when_this_pcs_worker_answered_instead(tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch)
    _server_settings(f"127.0.0.1:{_closed_port()}", "t" * 40)
    got = service.ping()
    assert got["ok"] and got["where"] == "pc" and "can't be reached" in got["note"]
    config.save_settings({"explicit_python": ""})
    got = service.ping()
    assert got["ok"] is False and "can't be reached" in got["error"]


def test_the_server_needs_its_address_and_token(tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch)
    config.save_settings({"explicit_where": "server"})
    assert service.worker_setup() == (None, worker.NO_SERVER)
    _server_settings("192.168.1.20", "t" * 40, local=False)
    w, _ = service.worker_setup()
    assert w is not None and not w.local and w.server.address == "192.168.1.20"
    assert w.server.shared == "M:\\Music"  # the default
    config.save_settings({"explicit_where": "pc"})
    w, _ = service.worker_setup()
    assert w is None  # this PC, with no worker set up here


@pytest.mark.parametrize(
    "value, host, port",
    [
        ("192.168.1.20", "192.168.1.20", 47811),
        ("your-server:8000", "your-server", 8000),
        ("http://192.168.1.20:47811/", "192.168.1.20", 47811),
        ("[::1]:5000", "::1", 5000),
        (" server.local ", "server.local", 47811),
    ],
)
def test_a_servers_address_is_a_host_and_a_port(value, host, port):
    assert worker.server_address(value) == (host, port)
    assert worker.check_server(value) == value.strip()


@pytest.mark.parametrize(
    "value",
    [
        *("host:99999", "host:0", "ftp://host", "host/path", "user@host", "-host", "http://", 5, "x" * 301),
        *(" , ", "a b c d e", "192.168.1.20, host:99999"),  # several: none, too many, one that isn't one
    ],
)
def test_a_server_address_that_isnt_one_is_refused(value):
    with pytest.raises(ValueError):
        worker.check_server(value)


def test_several_addresses_are_kept_in_order():
    """8 Dec 2026: the home network's address first, then one that reaches the server from away."""
    assert (
        worker.check_server(" 192.168.1.20,100.64.0.20:47811  [::1]:5000 ")
        == "192.168.1.20, 100.64.0.20:47811, [::1]:5000"
    )
    assert worker.server_addresses("192.168.1.20, 100.64.0.20") == [("192.168.1.20", 47811), ("100.64.0.20", 47811)]


def _two(svc, monkeypatch, first_closed=True):
    """The server's Settings with a dead address first (the home network's, when away) and the service second."""
    monkeypatch.setattr(remote, "_ANSWERED", {})
    monkeypatch.setattr(remote, "_SAID", {})
    dead = f"127.0.0.1:{_closed_port()}"
    return f"{dead}, {svc.address}" if first_closed else f"{svc.address}, {dead}"


def test_the_next_address_is_tried_when_the_first_cant_be_reached(svc, monkeypatch):
    address = _two(svc, monkeypatch)
    w = _remote(svc)
    w = dataclasses.replace(w, server=dataclasses.replace(w.server, address=address))
    said = []
    assert worker.call(w, "ping", {}, progress=said.append)["worker"]
    assert said[0] == f"the home server answers at {svc.address}" and remote.ON_THIS_PC not in said
    # the next step starts at the one that answered, and Activity isn't told again
    tried = []
    real = remote.http.client.HTTPConnection

    def seen(host, port, **k):
        tried.append(f"{host}:{port}")
        return real(host, port, **k)

    monkeypatch.setattr(remote.http.client, "HTTPConnection", seen)
    said.clear()
    worker.call(w, "ping", {}, progress=said.append)
    assert set(tried) == {svc.address} and not any("answers at" in m for m in said)
    # after a while (back home, say) they are tried in order again
    monkeypatch.setattr(remote, "PREFER_S", 0.0)
    tried.clear()
    worker.call(w, "ping", {}, progress=said.append)
    assert tried[0] != svc.address and tried[1] == svc.address


def test_the_first_address_that_answers_is_used_and_nothing_is_said(svc, monkeypatch):
    address = _two(svc, monkeypatch, first_closed=False)
    w = _remote(svc)
    w = dataclasses.replace(w, server=dataclasses.replace(w.server, address=address))
    said = []
    worker.call(w, "ping", {}, progress=said.append)
    assert not any("answers at" in m for m in said)


def test_when_no_address_answers_the_step_runs_here_and_says_why_for_each(tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch)
    a, b = _closed_port(), _closed_port()
    _server_settings(f"127.0.0.1:{a}, 127.0.0.1:{b}", "t" * 40)
    w, _ = service.worker_setup()
    said = []
    assert worker.call(w, "ping", {}, progress=said.append)["worker"] == "fake" and said[0] == remote.ON_THIS_PC
    got = service.ping()
    assert got["where"] == "pc" and "127.0.0.1: " in got["note"] and got["note"].count("127.0.0.1") == 2


def test_test_worker_names_the_address_that_answered(svc, monkeypatch):
    _server_settings(_two(svc, monkeypatch), svc.token, local=False)
    got = service.ping()
    assert got["ok"] and got["where"] == "server" and got["at"] == svc.address
    _server_settings(svc.address, svc.token, local=False)
    assert service.ping()["at"] == ""  # one address: nothing to say


@pytest.mark.parametrize("value", ["M:\\Music", "\\\\your-nas\\Music", "Z:/Songs", ""])
def test_the_shared_folder_is_a_full_path_in_windows_form(value):
    assert worker.check_shared(value) == value


@pytest.mark.parametrize("value", ["Music", "M:Music", 5, "M:\\Mu\x01sic"])
def test_a_shared_folder_that_isnt_a_full_path_is_refused(value):
    with pytest.raises(ValueError):
        worker.check_shared(value)


@pytest.mark.parametrize("value", ["short", "x" * 40 + "!", "y" * 300, 7, None])
def test_a_token_that_isnt_one_is_refused(value):
    with pytest.raises(ValueError):
        worker.check_token(value)


def test_where_scans_run_is_this_pc_or_the_server():
    assert worker.check_where("pc") == "pc" and worker.check_where("server") == "server"
    with pytest.raises(ValueError):
        worker.check_where("cloud")
    with pytest.raises(ValueError):
        config.save_settings({"explicit_where": "cloud"})


# ---- the token stays secret ----------------------------------------------------------------------------------------


def test_the_token_is_kept_in_its_own_file_and_never_shown(api, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    app, _port, req = api
    token = "k" * 20 + "-secret-token-" + "q" * 20
    headers = {"X-Token": app.token, "Content-Type": "application/json"}

    def post(path, body):
        code, _, text = req(path, data=json.dumps(body).encode(), headers=headers)
        return code, json.loads(text)

    assert post("/api/plugin/explicit/server_token", {"token": token}) == (200, {"server_token": True})
    assert service.server_token() == token and token not in config.SETTINGS.read_text(encoding="utf-8")
    code, got = post("/api/settings", {"settings": {"explicit_where": "server", "explicit_server": "192.168.1.20"}})
    assert code == 200 and got["settings"]["explicit_where"] == "server"
    for path in ("/api/settings", "/api/plugins", "/api/plugin/explicit/setup"):
        code, _, text = req(path, headers={"X-Token": app.token})
        assert code == 200 and token not in text
    assert json.loads(req("/api/plugin/explicit/setup", headers={"X-Token": app.token})[2])["server_token"] is True
    code, got = post("/api/plugin/explicit/server_token", {"token": "too short"})
    assert code == 400 and "token" in got["error"] and service.server_token() == token
    assert post("/api/plugin/explicit/server_token", {"token": ""}) == (200, {"server_token": False})
    assert service.server_token() == "" and token not in caplog.text


def test_the_token_is_in_no_log_line_message_or_repr(svc, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    install_fake_worker(tmp_path, monkeypatch)
    local, _ = worker.setup(config.settings())
    w = _remote(svc, local=local)
    worker.call(w, "ping", {})
    errors = []
    gone = worker.Server(f"127.0.0.1:{_closed_port()}", svc.token)
    for bad in (_remote(svc, token="w" * 40), dataclasses.replace(w, server=gone, python="")):
        try:
            worker.call(bad, "ping", {})
        except worker.WorkerError as e:
            errors.append(str(e))
    assert svc.token not in caplog.text and svc.token not in repr(w) and not any(svc.token in e for e in errors)
    assert "w" * 40 not in caplog.text


def test_a_saved_token_that_isnt_one_reads_as_none(tmp_path):
    f = config.DATA / "explicit" / "server_token"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("not a token\n", encoding="utf-8")
    assert service.server_token() == ""
    f.write_text("a" * 40 + "\n", encoding="utf-8")
    assert service.server_token() == "a" * 40
