"""Set up audio scan as a whole (pomona/plugins/explicit_content/workersetup/job.py and the explicit.setup job): the six
steps in order with the lines Activity shows, a second run that skips everything done, ffmpeg missing, the user's own
worker settings left alone unless they agreed, a cancel that keeps what was done, a step that stops the job, and the job
on the manager's explicit thread with its verdict, its report and its cancel. Fake seams throughout: nothing is
installed or downloaded."""

import json
import os
import threading
import time

import pytest

from helpers_workersetup import READY, FakeNet, FakeRun, ffmpeg_folder, tiny_pins
from pomona import config, jobs
from pomona.plugins.explicit_content import workersetup
from pomona.plugins.explicit_content.explicit import worker
from pomona.plugins.explicit_content.workersetup import Ctx, Seams, SetupError, layout, lockfile, models


@pytest.fixture
def rig(monkeypatch):
    """The user's worker folder, a PC with the Python install manager and ffmpeg on PATH, two tiny models to
    download, and a worker that answers its ping as ready."""
    lay = layout.Layout(config.DATA / "worker", windows=os.name == "nt")
    pins, files = tiny_pins()
    monkeypatch.setattr(models, "PINS", pins)

    class Rig:
        def __init__(self):
            self.lay, self.run, self.net = lay, FakeRun(lay), FakeNet(files)
            self.which = {"pymanager": "C:\\WindowsApps\\pymanager.exe", "ffmpeg": "C:\\ff\\ffmpeg.exe"}
            self.which["ffprobe"] = "C:\\ff\\ffprobe.exe"
            self.environ, self.pinged, self.answer, self.said = {}, [], dict(READY), []

        def seams(self):
            def ping(w):
                self.pinged.append(w)
                if isinstance(self.answer, Exception):
                    raise self.answer
                return self.answer

            return Seams(self.run, self.net, self.which.get, self.environ, os.name == "nt", ping)

        def ctx(self, **k):
            return Ctx(layout=lay, say=self.said.append, seams=self.seams(), settings=config.settings(), **k)

    return Rig()


def test_a_first_setup_runs_every_step_says_each_one_and_fills_settings(rig):
    lay = rig.lay
    out = workersetup.run(rig.ctx())
    n = len(lockfile.parse(layout.LOCK.read_text(encoding="utf-8")))
    assert rig.said == [
        f"Setting up the audio scan in {lay.root}: 6 steps; a step already done is skipped",
        "Python: getting Python 3.14 with the Python install manager",
        "Python: installed with the Python install manager (3.14.10)",
        "Packages: making the worker's environment",
        f"Packages: installing {n} packages, each file checked against the hashes this version of Pomona lists",
        "Packages: downloading torch-2.15.0+cpu-cp314-cp314-win_amd64.whl (122.7 MB)",
        "Packages: installing them",
        "Packages: installed",
        "Worker script: copied",
        "ffmpeg: found on PATH",
        "Models: alpha, the test model alpha: downloading 1 MB",
        "Models: alpha: downloaded and checked",
        "Models: demucs, the test model demucs: downloading 1 MB",
        "Models: demucs: downloaded and checked",
        "Settings: the worker's Python, script and model folder now point at it",
        "Test worker: ready (Python 3.14.10; numpy 2.5.5, faster-whisper 1.2.1, torch 2.15.0+cpu, demucs 4.1.0)",
        "Settings: the audio scan is switched on",
    ]
    assert out.verdict == "PASS"
    s = config.settings()
    assert (s["explicit_python"], s["explicit_worker"], s["explicit_models"]) == (
        str(lay.venv_python),
        str(lay.script),
        str(lay.models),
    )
    assert s["explicit_scan"] is True and s["explicit_ffmpeg"] == ""
    [w] = rig.pinged
    assert w == worker.Worker(str(lay.venv_python), str(lay.script), str(lay.models), worker.PING_TIMEOUT, "")
    r = out.result
    assert r["folder"] == str(lay.root) and r["python"] == {"version": "3.14.10", "from": "manager"}
    assert (r["packages"], r["script"], r["models"]) == ("installed", "copied", {"downloaded": 3, "already": 0})
    assert r["ffmpeg"] == {"where": "path", "folder": ""} and r["settings"] == "pointed at it"
    assert r["scan_switched_on"] is True and r["test"]["ready"] is True and r["cancelled"] is False
    assert worker.setup(config.settings())[0] is not None  # the scan's own check finds every part


def test_setting_up_again_skips_every_step_already_done(rig):
    workersetup.run(rig.ctx())
    rig.said.clear()
    rig.run.calls.clear()
    rig.net.asked.clear()
    out = workersetup.run(rig.ctx())
    assert rig.said == [
        f"Setting up the audio scan in {rig.lay.root}: 6 steps; a step already done is skipped",
        "Python: the worker's environment already has it (3.14.10)",
        "Packages: already installed",
        "Worker script: up to date",
        "ffmpeg: found on PATH",
        "Models: alpha: already downloaded and checked",
        "Models: demucs: already downloaded and checked",
        "Settings: the worker's Python, script and model folder now point at it",
        "Test worker: ready (Python 3.14.10; numpy 2.5.5, faster-whisper 1.2.1, torch 2.15.0+cpu, demucs 4.1.0)",
    ]
    assert out.verdict == "PASS" and out.result["scan_switched_on"] is False
    assert rig.net.asked == [] and rig.run.ran("pip") == [] and rig.run.ran("manager") == []


def test_without_ffmpeg_the_rest_is_set_up_and_it_says_how_to_get_it(rig):
    del rig.which["ffmpeg"]
    rig.answer = {**READY, "ready": False, "ffmpeg": False, "missing": ["ffmpeg and ffprobe"]}
    out = workersetup.run(rig.ctx())
    assert (
        "ffmpeg: not found. Install it (in a terminal: winget install --id Gyan.FFmpeg -e --source winget)"
        in rig.said[9]
    )
    assert rig.said[-1] == "Test worker: not ready; missing ffmpeg and ffprobe"
    assert out.verdict == "CHECK" and out.result["ffmpeg"] is None
    s = config.settings()
    assert s["explicit_python"] == str(rig.lay.venv_python) and s["explicit_scan"] is False  # filled, not switched on


def test_ffmpeg_where_winget_put_it_fills_the_ffmpeg_folder(rig, tmp_path):
    del rig.which["ffmpeg"]
    links = ffmpeg_folder(tmp_path / "local" / "Microsoft" / "WinGet" / "Links")
    rig.environ = {"LOCALAPPDATA": str(tmp_path / "local")}
    workersetup.run(rig.ctx())
    assert config.settings()["explicit_ffmpeg"] == str(links) and rig.pinged[-1].ffmpeg == str(links)
    assert f"ffmpeg: found where winget put it ({links})" in rig.said


def _their_worker(tmp_path):
    for f in ("w/bin/python3", "w/explicit_worker.py", "models/x"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x", encoding="utf-8")
    return {
        "explicit_python": str(tmp_path / "w" / "bin" / "python3"),
        "explicit_worker": str(tmp_path / "w" / "explicit_worker.py"),
        "explicit_models": str(tmp_path / "models"),
    }


def test_the_users_own_worker_settings_are_left_unless_they_agreed(rig, tmp_path):
    theirs = _their_worker(tmp_path)
    config.save_settings(theirs)
    out = workersetup.run(rig.ctx())
    assert (
        rig.said[-2]
        == f"Settings: left as they are, since they name your own worker; Pomona's is ready in {rig.lay.root}"
    )
    assert out.verdict == "CHECK" and out.result["settings"] == "left as they were"
    assert {k: config.settings()[k] for k in theirs} == theirs and config.settings()["explicit_scan"] is False
    assert rig.pinged[-1].python == str(rig.lay.venv_python)  # Test worker ran on what setup made
    out = workersetup.run(rig.ctx(replace=True))
    assert out.verdict == "PASS" and config.settings()["explicit_worker"] == str(rig.lay.script)


def test_settings_changed_to_the_users_own_while_it_ran_are_left_too(rig, tmp_path):
    theirs = _their_worker(tmp_path)
    rig.run.on_call = lambda argv: config.save_settings(theirs) if argv[1:5] == ["-I", "-u", "-m", "pip"] else None
    out = workersetup.run(rig.ctx())  # started with empty settings
    assert (
        out.result["settings"] == "left as they were"
        and config.settings()["explicit_python"] == theirs["explicit_python"]
    )


def test_a_cancel_keeps_what_was_done_and_says_how_to_carry_on(rig):
    stop = []
    ctx = rig.ctx(cancelled=lambda: bool(stop))
    real = rig.net.__call__

    def net(url, headers, timeout):
        r = real(url, headers, timeout)
        stop.append(1)  # the user cancels as the first model file starts to come
        return r

    ctx.seams = Seams(rig.run, net, rig.which.get, {}, os.name == "nt", ctx.seams.ping)
    out = workersetup.run(ctx)
    assert out.verdict is None and out.result["cancelled"] is True and out.result["packages"] == "installed"
    assert rig.said[-1] == "Cancelled. What was done is kept, and setting up again carries on from there"
    assert config.settings()["explicit_python"] == "" and rig.pinged == []
    assert list((rig.lay.models / "alpha").glob("*.part"))  # the download carries on next time


def test_a_step_that_cant_be_done_stops_the_setup_with_its_reason(rig):
    del rig.which["pymanager"]
    with pytest.raises(SetupError, match=r"needs Python 3\.14, and none was found"):
        workersetup.run(rig.ctx())
    assert config.settings()["explicit_python"] == "" and not rig.lay.venv.exists()


def test_a_folder_of_someone_elses_files_stops_it_before_anything_runs(rig):
    rig.lay.root.mkdir(parents=True)
    (rig.lay.root / "theirs.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SetupError, match="didn't put there"):
        workersetup.run(rig.ctx())
    assert rig.run.calls == [] and rig.net.asked == []


@pytest.mark.parametrize(
    "answer, line",
    [
        (
            worker.WorkerError("the worker stopped without an answer (exit code 1)"),
            "Test worker: it didn't answer: the worker stopped without an answer (exit code 1)",
        ),
        ({"ok": True, "ready": False, "packages": [], "missing": None}, "Test worker: not ready; missing parts"),
    ],
)
def test_a_worker_that_fails_its_test_leaves_the_verdict_at_check(rig, answer, line):
    rig.answer = answer
    out = workersetup.run(rig.ctx())
    assert rig.said[-1] == line and out.verdict == "CHECK" and config.settings()["explicit_scan"] is False


def test_the_jobs_context_takes_its_params_and_the_settings_as_they_are(monkeypatch):
    config.save_settings({"explicit_ffmpeg": ""})
    ctx = workersetup.context({"python": "C:\\Py\\python.exe", "replace": True}, print, lambda: False)
    assert ctx.layout == layout.default() and ctx.python == "C:\\Py\\python.exe" and ctx.replace is True
    assert ctx.settings["explicit_ffmpeg"] == "" and isinstance(ctx.seams, Seams)
    assert workersetup.context({}, print, lambda: False).replace is False


# ---- the job on the manager ----------------------------------------------------------------------------------------


def _wait(job, states=("done", "failed", "cancelled"), timeout=20):
    t0 = time.monotonic()
    while job.state not in states:
        assert time.monotonic() - t0 < timeout, (job.state, job.log)
        time.sleep(0.02)


@pytest.fixture
def manager(rig, monkeypatch):
    monkeypatch.setattr(workersetup, "Seams", rig.seams)
    return jobs.Manager(fake_device=True)


def test_the_job_runs_on_the_plugins_lane_with_its_verdict_and_report(manager):
    seen = []
    j = jobs.Job("explicit_setup", "Set up the audio scan", {"python": "", "replace": False}, device=False)
    assert j.kind == "explicit.setup"  # its old name, as an older queue or script has it
    j.listener = lambda job, line: seen.append(threading.current_thread().name)
    manager.submit(j)
    _wait(j)
    assert (j.state, j.verdict, j.error) == ("done", "PASS", None) and seen[0].startswith("plugin-explicit.audio")
    assert j.result["settings"] == "pointed at it" and any("Test worker: ready" in ln for ln in j.log)
    report = config.REPORTS / f"explicit.setup_{j.uid}.json"
    t0 = time.monotonic()
    while not report.exists():  # the manager marks the job done just before it writes the report
        assert time.monotonic() - t0 < 5, "no report"
        time.sleep(0.02)
    rep = json.loads(report.read_text(encoding="utf-8"))
    assert rep["kind"] == "explicit.setup" and rep["verdict"] == "PASS"


def test_a_running_setup_job_can_be_cancelled(manager, rig):
    at_pip = threading.Event()

    def hold(argv):
        if argv[1:5] == ["-I", "-u", "-m", "pip"]:
            at_pip.set()
            t0 = time.monotonic()
            while not j.cancelled and time.monotonic() - t0 < 20:
                time.sleep(0.02)

    rig.run.on_call = hold
    j = jobs.Job("explicit_setup", "Set up the audio scan", {"python": "", "replace": False}, device=False)
    manager.submit(j)
    assert at_pip.wait(20)
    assert manager.cancel(j.id) is True
    _wait(j)
    assert j.state == "cancelled" and "cancelling" in j.log[-2] and j.log[-1].endswith("carries on from there")


def test_a_setup_that_stops_fails_the_job_with_its_reason_and_no_traceback(manager, rig):
    del rig.which["pymanager"]
    j = manager.submit(
        jobs.Job("explicit_setup", "Set up the audio scan", {"python": "", "replace": False}, device=False)
    )
    _wait(j)
    assert j.state == "failed" and j.error.startswith("SyncError: The audio scan needs Python 3.14")
    assert j.result is None and "STOPPED: SyncError: The audio scan needs Python 3.14" in j.log[-1]


def test_explicit_setup_is_a_plugin_kind_that_never_touches_the_ipod():
    assert "explicit.setup" in jobs.plugin_kinds() and jobs.canonical("explicit_setup") == "explicit.setup"
    assert "explicit.setup" not in jobs.DEVICE_KINDS and "explicit.setup" not in jobs.CARRY_KINDS
