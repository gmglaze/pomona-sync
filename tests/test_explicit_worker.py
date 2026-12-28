"""The audio worker's boundary (pomona/plugins/explicit_content/explicit/worker.py): its setup from Settings, the
JSON-over-subprocess protocol run against a fake worker this test writes (no ML), every answer checked before it is
used, and the real worker script's own word handling, which must match Pomona's."""

import importlib.util
import json
import sys
import time

import pytest

from helpers_explicit import POL, install_fake_worker
from pomona import config
from pomona.plugins.explicit_content.explicit import policy, service, worker

ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent


def _worker(tmp_path, monkeypatch, **k):
    install_fake_worker(tmp_path, monkeypatch, **k)
    w, why = worker.setup(config.settings())
    assert w is not None, why
    return w


# ---- setup -------------------------------------------------------------------------------------------------------


def test_the_audio_scan_is_off_and_not_set_up_by_default():
    w, why = worker.setup(config.settings())
    assert w is None and "switched off" in why
    w, why = worker.setup({**config.settings(), "explicit_scan": True})
    assert w is None and why == worker.NOT_SET_UP


def test_paths_that_dont_exist_are_named(tmp_path):
    s = {"explicit_scan": True, "explicit_python": str(tmp_path / "python.exe")}
    s |= {"explicit_worker": str(tmp_path / "w.py"), "explicit_models": str(tmp_path / "m")}
    w, why = worker.setup(s)
    assert w is None and "Python, worker script, model folder can't be found" in why


def test_a_worker_script_older_than_pomona_is_refused_before_a_scan_starts(tmp_path, monkeypatch):
    """3 Dec 2026: a script copied before vocal_reverse existed listened to a whole song and stopped at S6. Its
    WORKER line says it is too old, so setup says so before any work, and Set up audio scan is the fix."""
    install_fake_worker(tmp_path, monkeypatch)
    script = __import__("pathlib").Path(config.settings()["explicit_worker"])
    body = script.read_text(encoding="utf-8")
    assert worker.setup(config.settings())[0] is not None  # no WORKER line: a script of the owner's own, trusted
    script.write_text('WORKER = "1.0"\n' + body, encoding="utf-8")
    w, why = worker.setup(config.settings())
    assert w is None and "worker script is version 1.0" in why and f"needs {worker.NEEDS_WORKER}" in why
    assert "Set up audio scan" in why and service.setup_view() == {"on": True, "ready": False, "note": why}
    time.sleep(0.01)
    script.write_text(f'WORKER = "{worker.NEEDS_WORKER}"\n' + body, encoding="utf-8")  # copied again: read afresh
    assert worker.setup(config.settings())[0] is not None
    script.write_text('WORKER = "9.12"\n' + body, encoding="utf-8")  # newer than needed is fine (numbers, not text)
    assert worker.setup(config.settings())[0] is not None


def test_pomona_ships_the_worker_version_it_needs():
    """The script the app ships and copies is never older than what the app asks of a worker, and tells a song's
    language (28 Dec 2026), which the app does not require of one."""
    have = worker.script_version(ROOT / "tools" / "explicit_worker.py")
    assert have == worker.TELLS_LANGUAGE == "1.2" and worker.NEEDS_WORKER == "1.1"
    assert not worker.older(have)


@pytest.mark.parametrize(
    "key, value",
    [
        ("explicit_python", "python.exe"),  # not a full path
        ("explicit_python", "/usr/bin/bash"),  # not a python
        ("explicit_worker", "/opt/w.txt"),
        ("explicit_models", "relative/models"),
        ("explicit_models", 5),
        ("explicit_python", "/x/python\x00.exe"),
        ("explicit_scan", "yes"),
    ],
)
def test_settings_refuse_a_worker_path_it_cannot_use(key, value):
    with pytest.raises(ValueError):
        config.save_settings({key: value})


def test_settings_keep_the_worker_paths(tmp_path):
    s = config.save_settings(
        {
            "explicit_python": str(tmp_path / "w" / "bin" / "python3.12"),  # absolute on Windows too
            "explicit_worker": str(tmp_path / "w" / "explicit_worker.py"),
            "explicit_models": "",
        }
    )
    assert s["explicit_python"].endswith("python3.12") and s["explicit_models"] == "" and s["explicit_scan"] is False


# ---- the protocol --------------------------------------------------------------------------------------------------


def test_ping_reports_the_workers_python_packages_and_models(tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch, on=False)
    got = service.ping()  # Test worker works before the scan is switched on
    assert got["ok"] and got["ready"] and got["python"] == "3.12.1"
    assert got["packages"] == {"numpy": "2.0", "torch": None} and got["models"] == {"faster-whisper-base": True}


def test_ping_without_a_worker_says_what_to_set():
    assert service.ping() == {"ok": False, "error": worker.NOT_SET_UP}


def test_an_asr_answer_comes_back_as_keys_with_progress_relayed(tmp_path, monkeypatch):
    reads = [
        {
            "pass": "base0",
            "model": "base",
            "win": [0, 20],
            "words": [
                {"t0": 1.0, "t1": 1.3, "p": 0.9, "k": "0123456789ab", "label": None, "m": None},
                {"t0": 2.0, "t1": 2.3, "p": 0.8, "k": "#f-word", "label": "f-word", "m": "f***"},
            ],
        }
    ]
    w = _worker(tmp_path, monkeypatch, data={"reads": reads})
    said = []
    ans = worker.call(w, "asr", {"passes": [{"name": "base0"}]}, cache=tmp_path / "c", progress=said.append)
    got = worker.reads(ans, [x["label"] for x in POL.worker_words()])
    assert got == reads and said == ["asr started"]  # the library's own lines are not relayed
    assert (tmp_path / "c").is_dir()


@pytest.mark.parametrize(
    "word, why",
    [
        ({"t0": 1.0, "t1": 1.3, "p": 0.9, "k": "hello", "label": None, "m": None}, "not a key"),
        ({"t0": 1.0, "t1": 1.3, "p": 0.9, "k": "#f-word", "label": "f-word", "m": "fork"}, "masked form"),
        ({"t0": 1.0, "t1": 1.3, "p": 0.9, "k": "#zz", "label": "zz", "m": "z*"}, "masked form"),
        ({"t0": 1.0, "t1": 1.3, "p": 0.9, "k": "0123456789ab", "label": "f-word", "m": "f***"}, "masked form"),
        ({"t0": "1", "t1": 1.3, "p": 0.9, "k": "0123456789ab", "label": None, "m": None}, "times"),
    ],
)
def test_an_answer_that_could_carry_text_is_refused(word, why):
    ans = {"reads": [{"pass": "base0", "model": "base", "win": [0, 20], "words": [word]}]}
    with pytest.raises(worker.WorkerError, match=why):
        worker.reads(ans, ["f-word"])


@pytest.mark.parametrize(
    "ans",
    [
        {},
        {"reads": [{"pass": 1, "model": "base", "win": [0, 1], "words": []}]},
        {"reads": [{"pass": "b", "model": "base", "win": [0], "words": []}]},
        {"reads": [{"pass": "b", "model": "base", "win": [0, 1], "words": "x"}]},
    ],
)
def test_a_malformed_asr_answer_is_refused(ans):
    with pytest.raises(worker.WorkerError, match="malformed"):
        worker.reads(ans, ["f-word"])


def test_the_fake_worker_saying_plain_words_is_refused(tmp_path, monkeypatch):
    w = _worker(tmp_path, monkeypatch, mode="text")
    with pytest.raises(worker.WorkerError, match="not a key"):
        worker.reads(worker.call(w, "asr", {"passes": []}), ["f-word"])


@pytest.mark.parametrize(
    "mode, message",
    [
        ("error", "no faster-whisper model"),
        ("crash", "stopped without an answer (exit code 3) (ImportError: no module named torch)"),
        ("wrong_op", "not protocol 1 for ping"),
    ],
)
def test_a_worker_that_fails_says_why(tmp_path, monkeypatch, mode, message):
    w = _worker(tmp_path, monkeypatch, mode=mode)
    with pytest.raises(worker.WorkerError) as e:
        worker.call(w, "ping", {})
    assert message in str(e.value)


def test_a_worker_that_takes_too_long_is_stopped(tmp_path, monkeypatch):
    w = _worker(tmp_path, monkeypatch, mode="slow")
    t = time.monotonic()
    with pytest.raises(worker.WorkerError, match="longer than"):
        worker.call(w, "ping", {}, timeout=0.5)
    assert time.monotonic() - t < 10


def test_a_cancelled_job_stops_its_worker(tmp_path, monkeypatch):
    w = _worker(tmp_path, monkeypatch, mode="slow")
    t0 = time.monotonic()
    with pytest.raises(worker.WorkerCancelled):
        worker.call(w, "ping", {}, cancelled=lambda: time.monotonic() - t0 > 0.3)
    assert time.monotonic() - t0 < 10


def test_a_worker_that_cannot_start_says_so(tmp_path):
    w = worker.Worker(str(tmp_path / "python3"), str(tmp_path / "w.py"), str(tmp_path))
    with pytest.raises(worker.WorkerError, match="could not be started"):
        worker.call(w, "ping", {})


def test_only_the_protocols_ops_are_asked(tmp_path):
    with pytest.raises(ValueError):
        worker.call(worker.Worker(sys.executable, "x.py", "."), "shell", {})  # type: ignore[arg-type]


def test_probes_must_be_plain_files_in_their_folder(tmp_path, monkeypatch):
    w = _worker(tmp_path, monkeypatch, mode="bad_probe")
    out = tmp_path / "probes"
    out.mkdir()
    ans = worker.call(w, "probes", {"out_dir": str(out), "items": [{"id": "c1", "renders": [{"name": "mute_0"}]}]})
    with pytest.raises(worker.WorkerError, match="plain file name"):
        worker.probes(ans, ["c1"], out)
    with pytest.raises(worker.WorkerError, match="was not written"):
        worker.probes({"items": [{"id": "c1", "probes": [{"name": "m", "file": "c1_m.mp3"}]}]}, ["c1"], out)
    with pytest.raises(worker.WorkerError, match="malformed"):
        worker.probes({"items": [{"id": "c9", "probes": []}]}, ["c1"], out)


def test_located_items_are_checked_and_filled_in():
    got = worker.located({"items": [{"id": "c1", "t0": 1.0, "t1": 1.4, "vocal_share": True, "shares": "x"}]}, ["c1"])
    assert got["c1"]["vocal_share"] is None and got["c1"]["shares"] == {} and got["c1"]["onset_found"] is False
    for bad in ({}, {"items": [{"id": "c2", "t0": 1, "t1": 2}]}, {"items": [{"id": "c1", "t0": None, "t1": 2}]}):
        with pytest.raises(worker.WorkerError):
            worker.located(bad, ["c1"])


@pytest.mark.parametrize(
    "verify, problem",
    [
        ({"identity": False}, "audio outside the edits changed"),
        ({"decode_ok": False}, "doesn't decode cleanly"),
        ({"lag": 1}, "shifted in time"),
        ({"duration_out": 31.0}, "length differs"),
    ],
)
def test_a_render_that_fails_a_check_is_refused(tmp_path, verify, problem):
    out = tmp_path / "clean.mp3"
    out.write_bytes(b"x")
    ok = {"identity": True, "decode_ok": True, "lag": 0, "duration_in": 30.0, "duration_out": 30.0}
    assert worker.rendered({"verify": ok}, out)["identity"] is True
    with pytest.raises(worker.WorkerError, match=problem):
        worker.rendered({"verify": {**ok, **verify}}, out)
    with pytest.raises(worker.WorkerError, match="no checks"):
        worker.rendered({"verify": ok}, tmp_path / "missing.mp3")


# ---- the real worker script's word handling matches Pomona's ------------------------------------------------------


@pytest.fixture(scope="module")
def real_worker():
    spec = importlib.util.spec_from_file_location("explicit_worker", ROOT / "tools" / "explicit_worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # its heavy imports are inside the ops, so this needs none of them
    return mod


@pytest.mark.parametrize("raw", ["Fable,", "'cause", "don't", "F**K!", "gl3am", "s***", "ÉCLAT", "a**", "--", "2", ""])
def test_the_worker_normalises_masks_and_keys_words_as_pomona_does(real_worker, raw):
    n = policy.norm(raw)
    assert real_worker.norm(raw) == n and real_worker.mask(n) == policy.mask(n)
    hit = POL.classify(n)
    label = hit[0] if hit else None
    assert real_worker.Words(POL.worker_words()).label(n) == label
    assert real_worker.token_key(n, label, "s") == policy.token_key(n, label, "s")


def test_the_real_worker_answers_a_request_it_cannot_take(real_worker, tmp_path):
    import subprocess

    r = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "explicit_worker.py")],
        input=json.dumps({"protocol": 2, "op": "ping"}).encode(),
        capture_output=True,
        check=False,
    )
    ans = json.loads(r.stdout.decode().splitlines()[-1])
    assert r.returncode == 1 and ans["ok"] is False and "not a protocol 1 request" in ans["error"]


def test_the_worker_does_not_inherit_the_apps_python_path(monkeypatch, tmp_path):
    """The installed app sets PYTHONPATH to its own folder; a worker on another Python that inherited it imported the
    app's 3.15 modules and stopped ("Module use of python315.dll conflicts with this version of Python")."""
    from pomona.plugins.explicit_content.explicit import worker as wk

    base = {
        "PATH": "C:\\bin",
        "PYTHONPATH": "C:\\Pomona\\_internal",
        "PYTHONHOME": "C:\\x",
        "pythonstartup": "s.py",
        "_PYI_APPLICATION_HOME_DIR": "C:\\Pomona\\_internal",
        "_MEIPASS2": "C:\\t",
        "FAKE_WORKER_MODE": "ok",
    }
    env = wk.child_env(base)
    assert env == {"PATH": "C:\\bin", "FAKE_WORKER_MODE": "ok", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}

    seen = {}

    def popen(args, **k):
        seen.update(k["env"])
        raise OSError("not started in this test")

    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "app"))
    monkeypatch.setattr(wk.subprocess, "Popen", popen)
    w = wk.Worker(str(tmp_path / "python.exe"), str(tmp_path / "worker.py"), str(tmp_path), 5.0)
    with pytest.raises(wk.WorkerError, match="could not be started"):
        wk.call(w, "ping", {})
    assert "PYTHONPATH" not in seen and seen["PYTHONIOENCODING"] == "utf-8"


def _ffmpeg_folder(tmp_path, names=("ffmpeg.exe", "ffprobe.exe")):
    d = tmp_path / "ffmpeg"
    d.mkdir()
    for n in names:
        (d / n).write_bytes(b"MZ")
    return d


def test_the_ffmpeg_folder_setting_sends_both_tools_by_full_path(tmp_path):
    from pomona.plugins.explicit_content.explicit import worker as wk

    d = _ffmpeg_folder(tmp_path)
    w = wk.Worker("py", "w.py", str(tmp_path), 5.0, str(d))
    req = wk.request(w, "ping", {"x": 1})
    assert req["ffmpeg"] == str(d / "ffmpeg.exe") and req["ffprobe"] == str(d / "ffprobe.exe")
    assert req["op"] == "ping" and req["models"] == str(tmp_path) and req["x"] == 1
    assert "ffmpeg" not in wk.request(wk.Worker("py", "w.py", str(tmp_path)), "ping", {})  # empty: the ones on PATH


def test_ffmpeg_tools_needs_both_and_takes_names_without_exe(tmp_path):
    from pomona.plugins.explicit_content.explicit import worker as wk

    assert wk.ffmpeg_tools(str(_ffmpeg_folder(tmp_path, ("ffmpeg.exe",)))) == {}
    other = tmp_path / "other"
    other.mkdir()
    for n in ("ffmpeg", "ffprobe"):
        (other / n).write_bytes(b"\x7fELF")
    assert wk.ffmpeg_tools(str(other)) == {"ffmpeg": str(other / "ffmpeg"), "ffprobe": str(other / "ffprobe")}


def test_setup_says_when_the_ffmpeg_folder_lacks_ffmpeg(tmp_path):
    from pomona.plugins.explicit_content.explicit import worker as wk

    py, script = tmp_path / "python.exe", tmp_path / "w.py"
    py.write_bytes(b"")
    script.write_text("")
    st = {
        "explicit_scan": True,
        "explicit_python": str(py),
        "explicit_worker": str(script),
        "explicit_models": str(tmp_path),
    }
    empty = tmp_path / "empty"
    empty.mkdir()
    w, why = wk.setup({**st, "explicit_ffmpeg": str(empty)})
    assert w is None and "ffmpeg and ffprobe in the ffmpeg folder" in why
    d = _ffmpeg_folder(tmp_path)
    w, why = wk.setup({**st, "explicit_ffmpeg": str(d)})
    assert w is not None and w.ffmpeg == str(d) and why == ""
    w, _ = wk.setup(st)
    assert w is not None and w.ffmpeg == ""


def test_the_ffmpeg_folder_setting_is_checked_like_the_other_paths(tmp_path):
    from pomona import config

    assert config.save_settings({"explicit_ffmpeg": ""})["explicit_ffmpeg"] == ""  # the plugin's, kept at the top
    assert config.save_settings({"explicit_ffmpeg": str(tmp_path)})["explicit_ffmpeg"] == str(tmp_path)
    with pytest.raises(ValueError, match="ffmpeg folder must be the full path"):
        config.save_settings({"explicit_ffmpeg": "relative\\ffmpeg"})


def test_the_worker_runs_below_normal_priority(tmp_path, monkeypatch):
    """5 Dec 2026: a Scan again of four songs held the laptop's CPU for 19 minutes. The worker now starts below normal
    priority (Windows: its priority class; elsewhere: its nice value), so the computer stays usable meanwhile."""
    import subprocess

    w = _worker(tmp_path, monkeypatch)
    started, lowered = [], []
    real = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(k) or real(*a, **k))
    monkeypatch.setattr(worker.os, "setpriority", lambda which, pid, n: lowered.append(n), raising=False)
    monkeypatch.setattr(worker.os, "PRIO_PROCESS", 0, raising=False)  # as on Linux, also when the tests run on Windows
    monkeypatch.setattr(worker.sys, "platform", "linux")
    worker.call(w, "ping", {})
    assert started[0]["creationflags"] == worker.CREATION_FLAGS and lowered == [worker.NICE]
    assert worker.CREATION_FLAGS & getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) == getattr(
        subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0
    )
    monkeypatch.setattr(worker.sys, "platform", "win32")  # Windows: the class does it, as the worker starts
    worker.call(w, "ping", {})
    assert lowered == [worker.NICE]
