"""The scan service (tools/scan_service.py), driven over HTTP in this process against the fake audio worker: the token
on every request, the size caps, only the five ops, every path checked (traversal, outside the roots, the path map),
an upload's SHA-256, progress, Cancel, the time limit, only the files an answer names, the cleanup, and a log without
the token or a request's body. Made-up songs, paths and tokens only."""

import hashlib
import http.client
import json
import logging
import os
import sys
import time

import pytest

from conftest import make_track
from helpers_scanservice import module, requests_seen, start

ss = module()
TECH = {"muffle_hz": 340.0, "duck_db": -24.0, "max_gain_db": 18.0}


@pytest.fixture
def svc(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch)
    yield s
    s.stop()


def _song(folder, name="01 Song.mp3"):
    return make_track(folder, name, [])


def _upload(svc, data):
    sha = hashlib.sha256(data).hexdigest()
    code, got = svc.call("PUT", f"/v1/uploads/{sha}", raw=data, headers={"Content-Type": "audio/mpeg"})
    assert code == 201, got
    return got["id"]


def _job(svc, request, timeout=30):
    return svc.call("POST", "/v1/jobs", {"request": {"protocol": 1, **request}, "timeout": timeout})


def _wait(svc, jid, until=("done", "failed", "cancelled"), limit=20.0):
    end, since, lines = time.monotonic() + limit, 0, []
    while time.monotonic() < end:
        code, st = svc.call("GET", f"/v1/jobs/{jid}?since={since}&wait=0.5")
        assert code == 200, st
        lines += st["progress"]
        since = st["next"]
        if st["state"] in until:
            return st, lines
    raise AssertionError(f"step {jid} didn't reach {until}")


# ---- the token -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "wrong-token-0123456789abcdef0123456789", ""])
def test_every_request_needs_the_token(svc, token):
    code, got = svc.call("GET", "/v1/health", token=token)
    if token == "":
        assert code == 200 and got["service"] == ss.VERSION and got["protocol"] == 1 and got["queued"] == 0
    else:
        assert code == 401 and got["code"] == "unauthorized"


def test_health_lists_this_computers_addresses_for_find_the_server(svc, monkeypatch):
    """8 Dec 2026: Pomona's Find the server keeps the home network's address and a Meshnet one beside it."""
    infos = [
        (2, 1, 6, "", (ip, 0)) for ip in ("192.168.1.20", "127.0.0.1", "100.90.1.2", "169.254.3.4", "192.168.1.20")
    ]
    with monkeypatch.context() as m:
        m.setattr(ss.socket, "getaddrinfo", lambda *a, **k: infos)
        assert ss.own_addresses() == ["192.168.1.20", "100.90.1.2"]
        m.setattr(ss.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError("no name")))
        assert ss.own_addresses() == []
    monkeypatch.setattr(ss, "own_addresses", lambda: ["192.168.1.20", "100.90.1.2"])
    assert svc.call("GET", "/v1/health")[1]["addresses"] == ["192.168.1.20", "100.90.1.2"]


def test_a_request_without_the_token_is_refused_before_its_body_is_read(svc):
    code, got = svc.call("POST", "/v1/jobs", {"request": {"protocol": 1, "op": "ping"}}, token=None)
    assert code == 401 and got["code"] == "unauthorized" and not svc.service.jobs
    code, _ = svc.call("GET", "/v1/health", headers={"Authorization": f"Basic {svc.token}"}, token=None)
    assert code == 401  # only Bearer


def test_unknown_endpoints_and_methods_are_not_found(svc):
    assert svc.call("GET", "/v2/health")[0] == 404
    assert svc.call("DELETE", "/v1/health")[0] == 404
    assert svc.call("GET", "/v1/jobs/../../etc")[0] == 404


# ---- size caps -------------------------------------------------------------------------------------------------------


def _headers_only(svc, method, path, headers):
    """A request whose body is never sent: the service must answer from its headers."""
    c = http.client.HTTPConnection("127.0.0.1", svc.port, timeout=10)
    c.putrequest(method, path)
    for k, v in {"Authorization": f"Bearer {svc.token}", **headers}.items():
        c.putheader(k, v)
    c.endheaders()
    r = c.getresponse()
    out = json.loads(r.read())
    c.close()
    return r.status, out


def test_a_body_over_its_cap_is_refused_unread(svc):
    code, got = _headers_only(svc, "POST", "/v1/jobs", {"Content-Length": str(2 << 20)})
    assert code == 413 and got["code"] == "too_large"
    sha = "0" * 64
    code, got = _headers_only(svc, "PUT", f"/v1/uploads/{sha}", {"Content-Length": str(300 << 20)})
    assert code == 413 and not svc.service.uploads.path(sha).exists()
    code, got = _headers_only(svc, "POST", "/v1/jobs", {"Transfer-Encoding": "chunked"})
    assert code == 411 and got["code"] == "length_required"


def test_a_body_that_is_not_one_json_object_is_refused(svc):
    assert svc.call("POST", "/v1/jobs", raw=b"not json")[1]["code"] == "bad_request"
    assert svc.call("POST", "/v1/jobs", [1, 2])[1]["code"] == "bad_request"


# ---- the ops ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "request_",
    [
        {"op": "shell", "cmd": "dir"},
        {"op": "__import__"},
        {"protocol": 2, "op": "ping"},
        {"op": None},
    ],
)
def test_only_the_five_protocol_ops_are_taken(svc, request_):
    code, got = svc.call("POST", "/v1/jobs", {"request": {"protocol": 1, **request_}})
    assert code == 400 and got["code"] == "bad_request" and not svc.service.jobs


@pytest.mark.parametrize("timeout", [0, -1, "60", True])
def test_a_time_limit_must_be_a_number_of_seconds(svc, timeout):
    code, got = svc.call("POST", "/v1/jobs", {"request": {"protocol": 1, "op": "ping"}, "timeout": timeout})
    assert code == 400 and "timeout" in got["error"]


def test_a_ping_step_runs_the_worker_with_the_services_own_paths(svc):
    code, st = _job(svc, {"op": "ping", "models": "/elsewhere", "ffmpeg": "/bin/sh", "cache": "x", "threads": 99})
    assert code == 202 and st["state"] in ("queued", "running", "done")
    st, lines = _wait(svc, st["id"])
    assert st["state"] == "done" and st["answer"]["ok"] and st["answer"]["worker"] == "fake" and st["code"] == 0
    assert lines == ["ping started"] and st["tail"][-1] == "a warning a library printed"
    [asked] = requests_seen(svc)
    assert asked["models"] == str(svc.folder / "models") and "ffmpeg" not in asked and "threads" not in asked
    assert asked["cache"].startswith(str(svc.work / "cache"))


def test_the_ping_endpoint_answers_the_workers_own_ping(svc):
    code, got = svc.call("GET", "/v1/ping")
    assert code == 200 and got["service"] == ss.VERSION and got["state"] == "done"
    assert got["answer"]["packages"] == {"numpy": "2.0", "torch": None} and got["code"] == 0
    assert not list((svc.work / "jobs").iterdir())  # its folder is gone at once


# ---- songs: uploads and paths ----------------------------------------------------------------------------------------


def test_an_upload_is_kept_only_when_its_sha256_matches(svc, tmp_path):
    data = _song(tmp_path / "pc").read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    wrong = hashlib.sha256(b"something else").hexdigest()
    code, got = svc.call("PUT", f"/v1/uploads/{wrong}", raw=data)
    assert code == 400 and got["code"] == "sha_mismatch"
    assert svc.call("GET", f"/v1/uploads/{wrong}")[0] == 404
    assert not [p for p in svc.service.uploads.dir.iterdir()]  # nothing kept, not even a part
    assert svc.call("GET", f"/v1/uploads/{sha}")[1]["code"] == "song_unavailable"
    assert _upload(svc, data) == f"upload:{sha}" and _upload(svc, data) == f"upload:{sha}"  # again: the same
    assert svc.call("GET", f"/v1/uploads/{sha}") == (200, {"id": f"upload:{sha}", "size": len(data)})


def test_an_upload_shorter_than_it_said_is_refused(svc):
    c = http.client.HTTPConnection("127.0.0.1", svc.port, timeout=10)
    c.putrequest("PUT", f"/v1/uploads/{'a' * 64}")
    c.putheader("Authorization", f"Bearer {svc.token}")
    c.putheader("Content-Length", "1000")
    c.endheaders()
    c.send(b"only a few bytes")
    c.sock.shutdown(__import__("socket").SHUT_WR)
    r = c.getresponse()
    assert r.status == 400 and json.loads(r.read())["code"] == "short_upload"
    c.close()


def test_a_step_reads_an_uploaded_song(svc, tmp_path):
    up = _upload(svc, _song(tmp_path / "pc").read_bytes())
    code, st = _job(svc, {"op": "asr", "file": up, "passes": [], "words": [], "salt": "s"})
    assert code == 202
    st, _ = _wait(svc, st["id"])
    assert st["answer"]["ok"] and requests_seen(svc)[-1]["file"] == str(svc.service.uploads.path(up[7:]))


def test_an_upload_that_isnt_there_is_unavailable(svc):
    code, got = _job(svc, {"op": "asr", "file": f"upload:{'b' * 64}"})
    assert code == 404 and got["code"] == "song_unavailable"


def test_a_song_in_the_shared_folder_is_read_where_it_is_by_its_mapped_path(svc):
    song = _song(svc.nas / "Artist - Album")
    given = os.path.join(str(svc.laptop), "Artist - Album", song.name)
    code, st = _job(svc, {"op": "asr", "file": given, "passes": [], "words": [], "salt": "s"})
    assert code == 202, st
    _wait(svc, st["id"])
    assert requests_seen(svc)[-1]["file"] == os.path.realpath(song)
    assert not list(svc.service.uploads.dir.iterdir())  # nothing uploaded, nothing written beside the share


def test_a_song_named_by_the_servers_own_path_inside_a_root_is_read_there(svc):
    song = _song(svc.nas)
    code, st = _job(svc, {"op": "asr", "file": str(song), "passes": [], "words": [], "salt": "s"})
    assert code == 202, st


@pytest.mark.parametrize(
    "given, code, why",
    [
        ("{laptop}/../outside.mp3", 400, "path_refused"),  # .. after the mapped prefix
        ("{nas}/../outside.mp3", 400, "path_refused"),
        ("{nas}/./x.mp3", 400, "path_refused"),
        ("{nas}/x.mp3:stream", 400, "path_refused"),
        ("\\\\?\\C:\\outside.mp3", 400, "path_refused"),  # a device path
        ("\\\\.\\pipe\\x", 400, "path_refused"),
        ("relative/song.mp3", 400, "path_refused"),
        ("{outside}", 404, "song_unavailable"),  # there, but outside every root
        ("\\\\elsewhere\\share\\song.mp3", 404, "song_unavailable"),  # a share the server never opens
        ("{nas}/missing.mp3", 404, "song_unavailable"),
        ("{nas}/notes.txt", 404, "song_unavailable"),  # in a root, but not an .mp3
        ("", 400, "bad_request"),
        ("upload:../../x", 400, "path_refused"),
    ],
)
def test_paths_that_could_lead_elsewhere_are_refused(svc, tmp_path, given, code, why):
    outside = _song(tmp_path / "private", "Secret.mp3")
    (svc.nas / "notes.txt").write_text("hello", encoding="utf-8")
    path = given.format(laptop=svc.laptop, nas=svc.nas, outside=outside)
    got_code, got = _job(svc, {"op": "asr", "file": path})
    assert (got_code, got["code"]) == (code, why) and not svc.service.jobs


def test_a_link_inside_a_root_that_leads_outside_it_is_refused(svc, tmp_path):
    outside = _song(tmp_path / "private", "Secret.mp3")
    link = svc.nas / "Link.mp3"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("this system doesn't let a test make links")
    code, got = _job(svc, {"op": "asr", "file": str(link)})
    assert code == 404 and got["code"] == "song_unavailable"


def test_the_path_map_takes_a_prefix_whatever_its_case_and_separators():
    pm = (("M:\\Music", "/srv/nas"),)
    assert ss.map_path(pm, "M:\\Music\\A\\b.mp3") == os.path.join("/srv/nas", "A", "b.mp3")
    assert ss.map_path(pm, "m:/music/A/b.mp3") == os.path.join("/srv/nas", "A", "b.mp3")
    assert ss.map_path(pm, "M:\\Musical\\b.mp3") is None and ss.map_path(pm, "M:\\Music") is None
    assert ss.map_path((("\\\\nas\\Music", "/srv/nas"),), "\\\\nas\\Music\\b.mp3") == os.path.join("/srv/nas", "b.mp3")
    assert ss.map_path((("\\\\nas\\Music", "/srv/nas"),), "C:\\nas\\Music\\b.mp3") is None  # UNC only as UNC
    for bad in ("M:\\Music\\..\\x.mp3", "M:\\Music\\a.\\x.mp3", "M:\\Music\\C:\\x.mp3", "M:\\Music\\a\x01\\x.mp3"):
        with pytest.raises(ss.Refused):
            ss.map_path(pm, bad)


# ---- steps: what they write, their progress, Cancel and the time limit -----------------------------------------------


def test_a_probes_step_writes_only_in_its_own_folder_and_names_its_files(svc, tmp_path):
    up = _upload(svc, _song(tmp_path / "pc").read_bytes())
    items = [{"id": "c1", "seg": [1, 3], "ctx": [0, 4], "t0": 2, "t1": 2.3, "renders": [{"name": "original"}]}]
    evil = str(tmp_path / "evil")
    _, st = _job(svc, {"op": "probes", "file": up, "out_dir": evil, "technique": TECH, "items": items})
    st, lines = _wait(svc, st["id"])
    assert st["state"] == "done" and lines == ["probes started"] and not os.path.exists(evil)
    asked = requests_seen(svc)[-1]
    assert asked["out_dir"] == str(svc.work / "jobs" / st["id"] / "out")
    [f] = st["files"]
    assert f["name"] == "c1_original.mp3" and f["size"] == len(b"ID3 probe")
    assert f["sha256"] == hashlib.sha256(b"ID3 probe").hexdigest()
    assert st["answer"]["items"][0]["probes"][0]["file"] == "c1_original.mp3"
    assert svc.call("GET", f"/v1/jobs/{st['id']}/files/c1_original.mp3") == (200, b"ID3 probe")
    assert svc.call("GET", f"/v1/jobs/{st['id']}/files/other.mp3")[1]["code"] == "no_file"  # not in its answer
    assert svc.call("GET", f"/v1/jobs/{st['id']}/files/..%2Fconfig.json")[0] == 404


def test_a_render_comes_back_as_a_file_and_its_answer_names_no_server_path(svc, tmp_path):
    data = _song(tmp_path / "pc").read_bytes()
    up = _upload(svc, data)
    edits = [{"t0": 1.0, "t1": 1.3, "tech": "mute", "seg": [0, 3]}]
    _, st = _job(svc, {"op": "render", "file": up, "out": str(tmp_path / "x.mp3"), "technique": TECH, "edits": edits})
    st, _ = _wait(svc, st["id"])
    assert st["answer"]["out"] == "clean.mp3" and [f["name"] for f in st["files"]] == ["clean.mp3"]
    assert str(svc.folder) not in json.dumps(st)  # no path of the server's goes back
    assert svc.call("GET", f"/v1/jobs/{st['id']}/files/clean.mp3") == (200, data)
    assert not (tmp_path / "x.mp3").exists()


def test_a_bad_probe_name_is_not_offered_for_download(svc, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_WORKER_MODE", "bad_probe")
    up = _upload(svc, _song(tmp_path / "pc").read_bytes())
    items = [{"id": "c1", "seg": [1, 3], "ctx": [0, 4], "t0": 2, "t1": 2.3, "renders": [{"name": "original"}]}]
    _, st = _job(svc, {"op": "probes", "file": up, "technique": TECH, "items": items})
    st, _ = _wait(svc, st["id"])
    assert st["state"] == "done" and st["files"] == []


@pytest.mark.parametrize("mode, code", [("crash", 3), ("error", 1)])
def test_a_worker_that_fails_comes_back_as_it_failed(svc, monkeypatch, mode, code):
    monkeypatch.setenv("FAKE_WORKER_MODE", mode)
    st, _ = _wait(svc, _job(svc, {"op": "ping"})[1]["id"])
    assert st["state"] == "done" and st["code"] == code
    if mode == "crash":
        assert st["answer"] is None and "ImportError" in st["tail"][-1]
    else:
        assert st["answer"]["ok"] is False and "faster-whisper" in st["answer"]["error"]


def test_steps_run_one_at_a_time_and_a_waiting_one_can_be_cancelled(svc, monkeypatch):
    monkeypatch.setenv("FAKE_WORKER_MODE", "slow")
    first = _job(svc, {"op": "ping"})[1]["id"]
    second = _job(svc, {"op": "ping"})[1]["id"]
    _wait(svc, first, until=("running",))
    _, st = svc.call("GET", f"/v1/jobs/{second}")
    assert st["state"] == "queued" and st["ahead"] == 1
    assert svc.call("GET", "/v1/health")[1]["queued"] == 1 and svc.call("GET", "/v1/health")[1]["running"]
    assert svc.call("POST", f"/v1/jobs/{second}/cancel")[1]["state"] == "cancelled"
    t0 = time.monotonic()
    assert svc.call("POST", f"/v1/jobs/{first}/cancel")[0] == 200
    st, _ = _wait(svc, first)
    assert st["state"] == "cancelled" and time.monotonic() - t0 < 10  # the worker was killed, not waited for


def test_a_step_past_its_time_limit_is_stopped(svc, monkeypatch):
    monkeypatch.setenv("FAKE_WORKER_MODE", "slow")
    st, _ = _wait(svc, _job(svc, {"op": "ping"}, timeout=0.5)[1]["id"])
    assert st["state"] == "failed" and "longer than 0 s" in st["error"]


def test_a_worker_that_cant_start_fails_its_step(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch, python=str(tmp_path / "no-python.exe"))
    try:
        st, _ = _wait(s, _job(s, {"op": "ping"})[1]["id"])
        assert st["state"] == "failed" and "could not be started" in st["error"]
    finally:
        s.stop()


def test_a_step_that_doesnt_exist_is_not_found(svc):
    for method, path in (("GET", "/v1/jobs/0123456789abcdef"), ("POST", "/v1/jobs/0123456789abcdef/cancel")):
        assert svc.call(method, path)[1]["code"] == "no_step"


# ---- cleanup ---------------------------------------------------------------------------------------------------------


def test_a_step_released_takes_its_folder_with_it(svc, tmp_path):
    st, _ = _wait(svc, _job(svc, {"op": "ping"})[1]["id"])
    folder = svc.work / "jobs" / st["id"]
    assert folder.is_dir()
    assert svc.call("DELETE", f"/v1/jobs/{st['id']}") == (200, {"released": st["id"]})
    assert not folder.exists() and svc.call("GET", f"/v1/jobs/{st['id']}")[0] == 404


def test_a_running_step_released_is_stopped_and_its_folder_goes_once_it_ends(svc, monkeypatch):
    monkeypatch.setenv("FAKE_WORKER_MODE", "slow")
    jid = _job(svc, {"op": "ping"})[1]["id"]
    _wait(svc, jid, until=("running",))
    assert svc.call("DELETE", f"/v1/jobs/{jid}")[0] == 200
    end = time.monotonic() + 10
    while (svc.work / "jobs" / jid).exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert not (svc.work / "jobs" / jid).exists() and jid not in svc.service.jobs


def test_the_sweep_takes_what_nobody_used_for_keep_minutes(svc, tmp_path):
    up = _upload(svc, _song(tmp_path / "pc").read_bytes())
    st, _ = _wait(
        svc, _job(svc, {"op": "asr", "file": up, "cache": "abc", "passes": [], "words": [], "salt": "s"})[1]["id"]
    )
    caches = list((svc.work / "cache").iterdir())
    assert len(caches) == 1 and svc.service.sweep() == 0  # all of it fresh
    later = time.time() + svc.service.cfg.keep_s + 60
    assert svc.service.sweep(later) == 3  # the step, the upload, the working folder
    assert not (svc.work / "jobs" / st["id"]).exists() and not caches[0].exists()
    assert not list(svc.service.uploads.dir.iterdir()) and svc.call("GET", f"/v1/jobs/{st['id']}")[0] == 404


def test_a_steps_working_folder_is_shared_by_the_steps_of_its_song(svc):
    for _ in range(2):
        _wait(svc, _job(svc, {"op": "ping", "cache": "track-sha"})[1]["id"])
    a, b = requests_seen(svc)
    assert a["cache"] == b["cache"] and a["cache"].startswith(str(svc.work / "cache"))


def test_what_an_earlier_run_left_in_jobs_is_cleared_at_start(tmp_path, monkeypatch):
    left = tmp_path / "server" / "work" / "jobs" / "0123456789abcdef"
    left.mkdir(parents=True)
    s = start(tmp_path, monkeypatch)
    try:
        assert not left.exists()
    finally:
        s.stop()


# ---- the log ---------------------------------------------------------------------------------------------------------


def test_the_log_has_neither_the_token_nor_a_requests_body(svc, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="scan_service")
    up = _upload(svc, _song(tmp_path / "pc").read_bytes())
    _wait(svc, _job(svc, {"op": "asr", "file": up, "passes": [], "words": [], "salt": "salt-not-for-logs"})[1]["id"])
    svc.call("GET", "/v1/health", token="a-wrong-token-that-must-not-be-logged-anywhere")
    text = caplog.text
    assert "/v1/jobs" in text and "401" in text
    assert svc.token not in text and "salt-not-for-logs" not in text and "must-not-be-logged" not in text


# ---- the config ------------------------------------------------------------------------------------------------------


def _config(tmp_path, **k):
    (tmp_path / "token.txt").write_text("x" * 40, encoding="utf-8")
    f = tmp_path / "config.json"
    f.write_text(json.dumps({"token_file": "token.txt", **k}), encoding="utf-8")
    return f


def test_a_config_takes_its_paths_from_its_own_folder(tmp_path):
    cfg = ss.load_config(
        _config(tmp_path, roots=["\\\\your-nas\\Music"], path_map={"M:\\Music": "\\\\your-nas\\Music"})
    )
    assert cfg.work == tmp_path / "work" and cfg.script == str(tmp_path / "explicit_worker.py")
    assert cfg.python == sys.executable and cfg.port == ss.PORT and cfg.bind == "127.0.0.1"
    assert cfg.max_upload == 200 << 20 and cfg.keep_s == 7200 and "x" * 40 not in repr(cfg)


@pytest.mark.parametrize(
    "k, why",
    [
        ({"prot": 1}, "unknown key"),
        ({"port": 70000}, "port"),
        ({"port": "80"}, "port"),
        ({"keep_minutes": 0}, "keep_minutes"),
        ({"roots": "C:\\Music"}, "roots"),
        ({"roots": ["relative"]}, "roots"),
        ({"path_map": {"M:\\Music": "relative"}}, "path_map"),
        ({"bind": 5}, "bind"),
    ],
)
def test_a_config_that_cant_be_used_says_why(tmp_path, k, why):
    with pytest.raises(ss.ConfigError, match=why):
        ss.load_config(_config(tmp_path, **k))


@pytest.mark.parametrize("token", ["short", "x" * 20 + " " + "y" * 20, ""])
def test_a_token_file_must_hold_one_long_token(tmp_path, token):
    f = _config(tmp_path)
    (tmp_path / "token.txt").write_text(token, encoding="utf-8")
    with pytest.raises(ss.ConfigError, match="token"):
        ss.load_config(f)


def test_the_token_file_may_carry_a_byte_order_mark_and_a_new_line(tmp_path):
    f = _config(tmp_path)
    (tmp_path / "token.txt").write_bytes(b"\xef\xbb\xbf" + b"z" * 40 + b"\r\n")
    assert ss.load_config(f).token == "z" * 40


def test_check_says_whether_the_config_can_be_used(tmp_path, capsys):
    assert ss.main(["--config", str(_config(tmp_path)), "--check"]) == 0
    assert "the config is fine" in capsys.readouterr().out
    assert ss.main(["--config", str(_config(tmp_path, port=-1)), "--check"]) == 2
    assert "can't be used" in capsys.readouterr().err


def test_the_worker_runs_below_normal_priority_and_without_a_window():
    if sys.platform == "win32":
        import subprocess

        assert (
            ss.CREATION_FLAGS & subprocess.CREATE_NO_WINDOW
            and ss.CREATION_FLAGS & subprocess.BELOW_NORMAL_PRIORITY_CLASS
        )
    else:
        assert ss.CREATION_FLAGS == 0 and ss.NICE > 0


def test_the_health_says_which_worker_script_it_runs(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch, worker_line='WORKER = "1.1"\n')
    try:
        got = s.call("GET", "/v1/health")[1]
        assert got["worker"] == "1.1" and got["max_upload"] == 200 << 20
    finally:
        s.stop()


def test_the_worker_does_not_inherit_python_variables():
    env = ss.child_env({"PYTHONPATH": "x", "PYTHONHOME": "y", "_MEIPASS2": "z", "PATH": "p"})
    assert env == {"PATH": "p", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


def test_an_answer_is_the_last_json_line_of_stdout():
    assert ss.last_answer(b'noise\n{"a": 1}\n{"b": 2}\n') == {"b": 2}
    assert ss.last_answer(b"noise only\n") is None and ss.last_answer(b"{broken\n") is None


# ---- the server's setup (tools/server) -------------------------------------------------------------------------------


def _fetch_models():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fetch_models", ss.Path(__file__).parent.parent / "tools/server/fetch_models.py"
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_the_server_fetches_the_models_set_up_audio_scan_pins():
    from pomona.plugins.explicit_content.workersetup import models

    fm = _fetch_models()
    got = fm.pins(fm.MODELS_PY.read_text(encoding="utf-8"))
    want = [
        (m.folder, m.repo, m.revision, f.name, f.size, f.sha256, m.pin(f).url) for m in models.PINS for f in m.files
    ]
    assert [(p.folder, p.repo, p.revision, p.name, p.size, p.sha256, p.url) for p in got] == want


def test_a_models_table_that_isnt_only_literal_pins_is_refused():
    fm = _fetch_models()
    with pytest.raises(ValueError):
        fm.pins("PINS = (Model('a', 'b', 'c', 'd', (File('x', 1, open('/etc/passwd').read()),)),)")
    with pytest.raises(ValueError):
        fm.pins("PINS = (Model('a', 'b', 'c', 'd', (File('x', 1, 'short'),)),)")


class _Response:
    def __init__(self, body, status=200, headers=None):
        self.body, self.status, self.headers = body, status, headers or {}

    def read(self, n):
        out, self.body = self.body[:n], self.body[n:]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_a_model_file_is_kept_only_whole_and_matching_its_pin(tmp_path):
    fm = _fetch_models()
    body = b"model weights " * 100
    pin = fm.Pin("demucs", "author/repo", "rev", "w.safetensors", len(body), hashlib.sha256(body).hexdigest())
    dest = tmp_path / "models" / "demucs" / "w.safetensors"
    asked = []

    def opener(req, timeout):
        asked.append(req.headers.get("Range"))
        have = int(req.headers["Range"][6:-1]) if req.headers.get("Range") else 0
        status = 206 if have else 200
        return _Response(body[have:], status, {"Content-Range": f"bytes {have}-{len(body) - 1}/{len(body)}"})

    part = dest.with_name(dest.name + ".part")
    part.parent.mkdir(parents=True)
    part.write_bytes(body[:500])  # a download cut short: resumed
    assert fm.fetch(pin, dest, opener) is True and dest.read_bytes() == body and asked == ["bytes=500-"]
    assert fm.fetch(pin, dest, opener) is False and len(asked) == 1  # there and right: left alone
    wrong = fm.Pin("demucs", "author/repo", "rev", "x.bin", len(body), "0" * 64)
    with pytest.raises(ValueError, match="SHA-256"):
        fm.fetch(wrong, tmp_path / "x.bin", opener)
    assert not (tmp_path / "x.bin.part").exists() and not (tmp_path / "x.bin").exists()
    small = fm.Pin("demucs", "author/repo", "rev", "y.bin", 10, "0" * 64)
    with pytest.raises(ValueError, match="pinned size"):
        fm.fetch(small, tmp_path / "y.bin", opener)


def test_fetch_models_says_what_it_did(tmp_path, monkeypatch, capsys):
    fm = _fetch_models()
    body = b"tokens"
    pin = f"File('t.json', {len(body)}, '{hashlib.sha256(body).hexdigest()}')"
    source = f"PINS = (Model('m', 'model', 'a/b', 'r', ({pin},)),)"
    (tmp_path / "models.py").write_text(source, encoding="utf-8")
    monkeypatch.setattr(fm, "_open", lambda req, timeout: _Response(body))
    assert fm.main([str(tmp_path / "out"), str(tmp_path / "models.py")]) == 0
    assert (tmp_path / "out" / "m" / "t.json").read_bytes() == body
    assert "m/t.json: downloaded and checked" in capsys.readouterr().out
    assert fm.main([]) == 2 and fm.main([str(tmp_path), str(tmp_path / "none.py")]) == 2


def test_the_setup_script_installs_the_lock_as_set_up_audio_scan_does():
    from pomona.plugins.explicit_content.workersetup import layout, packages

    ps1 = (ss.Path(__file__).parent.parent / "tools" / "server" / "setup_scan_service.ps1").read_text(encoding="utf-8")
    flags = [a for a in packages.pip_args(layout.Layout(ss.Path("w")))[1:] if a.startswith(("-", "http"))]
    for a in flags:
        assert a in ps1, a
    assert "fetch_models.py" in ps1 and "worker-lock.txt" in ps1 and "#Requires -RunAsAdministrator" in ps1
    assert 'Write-Host ("   New-NetFirewallRule' in ps1  # the firewall rule is printed for the owner, never run
    # it adds the rule only when asked (-AddFirewallRule, which the setup folder's -Kit passes: 8 Dec 2026)
    lines = ps1.splitlines()
    runs = [
        i for i, ln in enumerate(lines) if ln.lstrip().startswith(("New-NetFirewallRule", "$rules | Select-Object"))
    ]
    assert runs and all(
        lines[i - 1].lstrip().startswith(("if ($AddFirewallRule", "} elseif ($AddFirewallRule")) for i in runs
    )
    assert chr(0x2014) not in ps1 and chr(0x2013) not in ps1
