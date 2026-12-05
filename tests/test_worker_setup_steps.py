"""Set up audio scan, step by step (pomona/plugins/explicit_content/workersetup): the worker folder and its mark, a
Python 3.14 found or got from the install manager, the environment and the hash-pinned lock, the worker script, ffmpeg,
the models downloaded and checked against their pins. Every step's success, skip when done, failure and cancel. The
seams are fakes (helpers_workersetup): nothing is installed, run from the network or downloaded."""

import json
import os
from pathlib import Path

import pytest

from helpers_workersetup import PY314, FakeNet, FakeRun, ffmpeg_folder, tiny_pins
from pomona import config
from pomona.plugins.explicit_content.workersetup import (
    Ctx,
    Seams,
    SetupError,
    ffmpeg,
    layout,
    lockfile,
    packages,
    pythons,
    script,
)
from pomona.plugins.explicit_content.workersetup.errors import Cancelled
from pomona.plugins.explicit_content.workersetup.seams import Ran


@pytest.fixture
def lay(tmp_path):
    lay = layout.Layout(config.DATA / "worker", windows=os.name == "nt")
    layout.claim(lay)
    return lay


def _ctx(lay, run=None, said=None, which=None, environ=None, windows=False, **k):
    s = Seams(
        run=run or FakeRun(lay),
        open_url=k.pop("net", FakeNet({})),
        which=(which or {}).get,
        environ=environ or {},
        windows=windows,
        ping=lambda w: {"ok": False, "error": "not used here"},
    )
    return Ctx(layout=lay, say=(said if said is not None else []).append, seams=s, **k)


# ---- the worker folder ---------------------------------------------------------------------------------------------


def test_the_folder_is_made_with_its_mark_and_can_be_claimed_again(tmp_path):
    lay = layout.Layout(tmp_path / "w")
    layout.claim(lay)
    assert layout.owned(lay) and json.loads(lay.mark.read_text())["made_by"] == "Pomona"
    layout.claim(lay)  # its own folder: nothing to refuse
    empty = layout.Layout(tmp_path / "empty")
    empty.root.mkdir()
    layout.claim(empty)  # an empty folder is taken
    assert layout.owned(empty)


def test_a_folder_of_someone_elses_files_is_refused_and_left_alone(tmp_path):
    lay = layout.Layout(tmp_path / "w")
    lay.root.mkdir()
    (lay.root / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(SetupError, match="didn't put there"):
        layout.claim(lay)
    assert sorted(p.name for p in lay.root.iterdir()) == ["notes.txt"]
    lay.mark.write_text("{not json", encoding="utf-8")
    assert not layout.owned(lay)


def test_only_what_is_inside_pomonas_own_folder_is_ever_removed(tmp_path):
    lay = layout.Layout(tmp_path / "w")
    layout.claim(lay)
    (lay.root / "venv" / "x").mkdir(parents=True)
    (lay.root / "old.part").write_bytes(b"x")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    for bad in (outside, lay.root, lay.root / ".." / "elsewhere"):
        with pytest.raises(SetupError, match="isn't in Pomona's own worker folder"):
            layout.remove(lay, bad)
    assert outside.is_dir()
    layout.remove(lay, lay.root / "venv")
    layout.remove(lay, lay.root / "old.part")
    assert not (lay.root / "venv").exists() and not (lay.root / "old.part").exists()
    lay.mark.unlink()  # without the mark nothing in it is Pomona's to remove
    (lay.root / "keep").mkdir()
    with pytest.raises(SetupError):
        layout.remove(lay, lay.root / "keep")


def test_a_link_out_of_the_folder_is_not_followed(tmp_path):
    lay = layout.Layout(tmp_path / "w")
    layout.claim(lay)
    target = tmp_path / "precious"
    target.mkdir()
    (target / "a.txt").write_text("keep", encoding="utf-8")
    try:
        os.symlink(target, lay.root / "venv", target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"no symlinks here: {e}")
    with pytest.raises(SetupError):
        layout.remove(lay, lay.root / "venv")
    assert (target / "a.txt").read_text() == "keep"


def test_the_layout_is_the_data_folders_worker_folder():
    lay = layout.default()
    assert lay.root == config.DATA / "worker" and lay.models == lay.root / "models"
    win, other = layout.Layout(lay.root, windows=True), layout.Layout(lay.root, windows=False)
    assert win.venv_python == lay.root / "venv" / "Scripts" / "python.exe"
    assert other.venv_python == lay.root / "venv" / "bin" / "python"
    assert win.runtime_python == lay.root / "python" / "python.exe" and win.cache == lay.root / "cache"


def test_the_app_ships_the_lock_and_the_worker_script(monkeypatch, tmp_path):
    assert layout.shipped_problems() == [] and layout.shipped_script() == layout.SCRIPTS[1]  # from source: tools/
    monkeypatch.setattr(layout, "LOCK", tmp_path / "none.txt")
    monkeypatch.setattr(layout, "SCRIPTS", (tmp_path / "a.py",))
    assert layout.shipped_problems() == ["the worker's lock (none.txt)", "the worker script (explicit_worker.py)"]


# ---- step 1: Python 3.14 -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "info, why",
    [
        (None, "it can't be run"),
        ({"version": "3.14"}, "it didn't say its version"),
        ({**PY314, "version": [3, 15, 2]}, "it is Python 3.15.2, not 3.14"),
        ({**PY314, "version": [3, 12, 1]}, "it is Python 3.12.1, not 3.14"),
        ({**PY314, "bits": 32}, "it isn't 64-bit Python for x64"),
        ({**PY314, "machine": "ARM64"}, "it isn't 64-bit Python for x64"),
        ({**PY314, "free_threaded": True}, "it is the free-threaded build"),
        ({**PY314, "machine": "x86_64"}, None),
        (PY314, None),
    ],
)
def test_only_a_64_bit_python_3_14_with_the_gil_will_do(info, why):
    assert pythons.unsuitable(info) == why


def test_a_working_environment_needs_no_python_found(lay):
    run = FakeRun(lay)
    run.add_python(lay.venv_python)
    said = []
    got = pythons.step(_ctx(lay, run, said))
    assert (got.source, got.exe, got.version) == ("venv", lay.venv_python, "3.14.10")
    assert said == ["Python: the worker's environment already has it (3.14.10)"] and len(run.ran("probe")) == 1


def test_the_python_the_user_names_is_used_by_its_base(lay, tmp_path):
    run = FakeRun(lay)
    base = run.add_python(tmp_path / "base" / "python.exe")
    named = run.add_python(tmp_path / "env" / "Scripts" / "python.exe", {"base": str(base)})  # a venv's python
    got = pythons.step(_ctx(lay, run, python=str(named)))
    assert (got.source, got.exe) == ("named", base)


@pytest.mark.parametrize(
    "path, info, error",
    [
        ("python.exe", None, "full path of a python executable"),
        ("{tmp}/tools/node.exe", None, "full path of a python executable"),
        ("{tmp}/py312/python.exe", {"version": [3, 12, 1]}, "it is Python 3.12.1, not 3.14"),
        ("{tmp}/missing/python.exe", "absent", "it can't be run"),
    ],
)
def test_a_named_python_that_wont_do_stops_the_setup(lay, tmp_path, path, info, error):
    run = FakeRun(lay)
    path = path.format(tmp=tmp_path)
    if info and info != "absent":
        run.add_python(Path(path), info)
    with pytest.raises(SetupError, match=error):
        pythons.step(_ctx(lay, run, python=path))


def test_the_settings_python_is_used_when_it_is_3_14_and_skipped_when_not(lay, tmp_path):
    run = FakeRun(lay)
    base = run.add_python(tmp_path / "py314" / "python.exe")
    theirs = run.add_python(tmp_path / "theirs" / "python.exe", {"base": str(base)})
    got = pythons.step(_ctx(lay, run, settings={"explicit_python": str(theirs)}))
    assert (got.source, got.exe) == ("settings", base)
    old = run.add_python(tmp_path / "py312" / "python.exe", {"version": [3, 12, 1]})
    own = run.add_python(lay.runtime_python)
    said = []
    got = pythons.step(_ctx(lay, run, said, settings={"explicit_python": str(old)}))
    assert got.source == "own" and got.exe == own
    assert said[0] == "Python: the worker's Python in Settings isn't used: it is Python 3.12.1, not 3.14"
    said.clear()
    pythons.step(_ctx(lay, run, said, settings={"explicit_python": str(tmp_path / "gone" / "python.exe")}))
    assert said[0] == "Python: the worker's Python in Settings isn't used: it can't be run"


def test_the_install_manager_unpacks_a_copy_into_the_worker_folder(lay):
    run = FakeRun(lay)
    (lay.root / "python.part").mkdir()  # an earlier try that didn't finish
    (lay.root / "python.part" / "half").write_bytes(b"x")
    said = []
    env = {"PYTHONPATH": "C:\\app", "PYTHON_MANAGER_SOURCE_URL": "https://mirror.example/index.json", "PATH": "C:\\x"}
    got = pythons.step(_ctx(lay, run, said, which={"pymanager": "C:\\WindowsApps\\pymanager.exe"}, environ=env))
    [call] = run.ran("manager")
    assert call == ["C:\\WindowsApps\\pymanager.exe", "install", f"--target={lay.root / 'python.part'}", "3.14-64"]
    menv = run.envs[run.calls.index(call)]
    assert "PYTHONPATH" not in menv and menv["PYTHON_MANAGER_SOURCE_URL"].startswith("https://mirror")
    assert menv["PYTHON_MANAGER_CONFIRM"] == "false" and menv["PATH"] == "C:\\x"
    assert (got.source, got.exe) == ("manager", lay.runtime_python) and lay.runtime_python.is_file()
    assert not (lay.root / "python.part").exists()
    assert said == [
        "Python: getting Python 3.14 with the Python install manager",
        "Python: installed with the Python install manager (3.14.10)",
    ]
    run.calls.clear()
    assert pythons.step(_ctx(lay, run, which={"pymanager": "x"})).source == "own" and not run.ran("manager")


def test_a_stale_copy_is_replaced_by_the_install_managers(lay):
    run = FakeRun(lay)
    lay.runtime.mkdir()
    (lay.runtime / "python.exe").write_bytes(b"broken")  # not answering: replaced
    got = pythons.step(_ctx(lay, run, which={"pymanager": "pm"}))
    assert got.source == "manager" and str(lay.runtime_python) in run.pythons


@pytest.mark.parametrize(
    "code, unpacks, error",
    [
        (1, None, r"couldn't get Python 3.14 \(Could not reach the index\)"),
        (0, {"version": [3, 15, 2]}, "can't be used: it is Python 3.15.2"),
    ],
)
def test_an_install_manager_that_fails_stops_the_setup(lay, code, unpacks, error):
    run = FakeRun(lay)
    run.manager_code = code
    run.manager_unpacks = {**PY314, **(unpacks or {})}
    with pytest.raises(SetupError, match=error):
        pythons.step(_ctx(lay, run, which={"pymanager": "pm"}))
    assert not lay.runtime.exists()


def test_python_orgs_install_folders_are_tried_last_on_windows(lay, tmp_path):
    run = FakeRun(lay)
    run.add_python(tmp_path / "pf" / "Python314" / "python.exe")
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "ProgramFiles": str(tmp_path / "pf")}
    got = pythons.step(_ctx(lay, run, environ=env, windows=True))
    assert (got.source, got.exe) == ("installed", tmp_path / "pf" / "Python314" / "python.exe")


def test_without_any_python_it_stops_and_says_where_to_get_one(lay, tmp_path):
    run = FakeRun(lay)
    run.add_python(tmp_path / "pf" / "Python314" / "python.exe")
    with pytest.raises(SetupError) as e:
        pythons.step(_ctx(lay, run, environ={"ProgramFiles": str(tmp_path / "pf")}, windows=False))  # not Windows
    assert "Python install manager from python.org (https://www.python.org/downloads/windows/)" in str(e.value)
    assert "name a Python 3.14 you already have" in str(e.value)


def test_a_probe_that_answers_nonsense_counts_as_no_python(lay, tmp_path):
    exe = tmp_path / "odd" / "python.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"x")
    for lines in (["{not json"], ["[1, 2]"], ['{"version": [3, 14, 10]', "warning after"], []):
        assert pythons.probe(_ctx(lay, lambda argv, lines=lines, **k: Ran(0, lines)), exe) is None, lines
    answer = ['{"version": [3, 14, 10], "bits": 64}', "Warning: a site module printed this"]
    assert pythons.probe(_ctx(lay, lambda argv, **k: Ran(0, answer)), exe) == {"version": [3, 14, 10], "bits": 64}
    assert pythons.probe(_ctx(lay, lambda argv, **k: Ran(1, answer)), exe) is None


# ---- step 2: the environment and the lock --------------------------------------------------------------------------


def _base(run, tmp_path):
    return pythons.Found(run.add_python(tmp_path / "base" / "python.exe"), "3.14.10", "own")


def test_the_environment_is_made_and_the_lock_installed_with_every_check_on(lay, tmp_path):
    run = FakeRun(lay)
    said = []
    assert (
        packages.step(
            _ctx(lay, run, said, environ={"PIP_INDEX_URL": "https://elsewhere.example"}), _base(run, tmp_path)
        )
        == "installed"
    )
    [venv] = run.ran("venv")
    assert venv == [str(tmp_path / "base" / "python.exe"), "-I", "-m", "venv", str(lay.venv)]
    [pip] = run.ran("pip")
    assert pip[0] == str(lay.venv_python) and pip[1:6] == ["-I", "-u", "-m", "pip", "install"]
    for flag in ("--isolated", "--require-hashes", "--no-input", "--disable-pip-version-check"):
        assert flag in pip, flag
    opt = {
        pip[i]: pip[i + 1] for i in range(len(pip) - 1) if pip[i].startswith("--") and not pip[i + 1].startswith("--")
    }
    assert opt["--only-binary"] == ":all:" and opt["--index-url"] == "https://pypi.org/simple"
    assert opt["--extra-index-url"] == "https://download.pytorch.org/whl/cpu" and opt["--cache-dir"] == str(
        lay.cache / "pip"
    )
    assert pip[-2:] == ["-r", str(lay.lock)] and lay.lock.read_bytes() == layout.LOCK.read_bytes()
    assert json.loads(lay.packages_mark.read_text())["lock_sha256"] == layout.sha256(layout.LOCK)
    assert packages.current(lay) is True and not lay.cache.exists()  # pip's downloads are gone once it is done
    assert said == [
        "Packages: making the worker's environment",
        f"Packages: installing {len(lockfile.parse(layout.LOCK.read_text()))} packages, each file checked against the "
        "hashes this version of Pomona lists",
        "Packages: downloading torch-2.15.0+cpu-cp314-cp314-win_amd64.whl (122.7 MB)",
        "Packages: installing them",
        "Packages: installed",
    ]


def test_installed_packages_are_skipped_until_the_lock_changes(lay, tmp_path, monkeypatch):
    run = FakeRun(lay)
    packages.step(_ctx(lay, run), _base(run, tmp_path))
    venv = pythons.Found(lay.venv_python, "3.14.10", "venv")
    run.calls.clear()
    said = []
    assert packages.step(_ctx(lay, run, said), venv) == "up to date" and run.calls == []
    assert said == ["Packages: already installed"]
    newer = tmp_path / "newer-lock.txt"
    newer.write_text(layout.LOCK.read_text() + "\n# refreshed\n", encoding="utf-8")
    monkeypatch.setattr(layout, "LOCK", newer)
    assert packages.current(lay) is False
    run.pip_cache = False  # everything came from pip's cache... of nothing: there is none to remove
    assert packages.step(_ctx(lay, run), venv) == "installed" and len(run.ran("pip")) == 1 and not run.ran("venv")


def test_a_broken_environment_is_made_again(lay, tmp_path):
    run = FakeRun(lay)
    lay.venv_python.parent.mkdir(parents=True)
    lay.venv_python.write_bytes(b"left over")
    (lay.venv / "junk").write_bytes(b"x")
    packages.step(_ctx(lay, run), _base(run, tmp_path))
    assert not (lay.venv / "junk").exists() and len(run.ran("venv")) == 1


def test_an_environment_that_cant_be_made_says_so(lay, tmp_path):
    run = FakeRun(lay)
    run.venv_code = 1
    with pytest.raises(SetupError, match=r"couldn't be made from .*Error: venv said no"):
        packages.step(_ctx(lay, run), _base(run, tmp_path))


def test_a_failed_pip_install_says_pips_error_and_records_nothing(lay, tmp_path):
    run = FakeRun(lay)
    run.pip_code = 1
    run.pip_lines = [
        "Collecting torch==2.15.0+cpu",
        "ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE.",
        "    torch",
    ]
    with pytest.raises(SetupError, match="didn't install: ERROR: THESE PACKAGES DO NOT MATCH THE HASHES"):
        packages.step(_ctx(lay, run), _base(run, tmp_path))
    assert not lay.packages_mark.exists() and packages.current(lay) is None
    run.pip_lines = []
    with pytest.raises(SetupError, match="pip stopped without saying why"):
        packages.step(_ctx(lay, run), pythons.Found(lay.venv_python, "3.14.10", "venv"))


def test_a_lock_that_is_missing_or_loosened_is_never_installed(lay, tmp_path, monkeypatch):
    run = FakeRun(lay)
    venv = pythons.Found(run.add_python(lay.venv_python), "3.14.10", "venv")
    bad = tmp_path / "lock.txt"
    bad.write_text("--index-url https://elsewhere.example/simple\nnumpy==2.5.5 --hash=sha256:" + "a" * 64 + "\n")
    monkeypatch.setattr(layout, "LOCK", bad)
    with pytest.raises(SetupError, match="no usable list of the worker's packages"):
        packages.step(_ctx(lay, run), venv)
    monkeypatch.setattr(layout, "LOCK", tmp_path / "gone.txt")
    with pytest.raises(SetupError, match="no usable list"):
        packages.step(_ctx(lay, run), venv)
    assert not run.ran("pip")


def test_a_cancel_while_the_environment_is_made_stops_before_pip(lay, tmp_path):
    run = FakeRun(lay)
    with pytest.raises(Cancelled):
        packages.step(_ctx(lay, run, cancelled=lay.venv_python.is_file), _base(run, tmp_path))
    assert run.ran("venv") and not run.ran("pip")


def test_a_marker_that_cant_be_read_counts_as_not_installed(lay, tmp_path, monkeypatch):
    lay.venv.mkdir()
    lay.packages_mark.write_text("[1]", encoding="utf-8")
    assert packages.installed_lock(lay) is None
    lay.packages_mark.write_text("{bad", encoding="utf-8")
    assert packages.current(lay) is None
    lay.packages_mark.write_text('{"lock_sha256": "ab"}', encoding="utf-8")
    monkeypatch.setattr(layout, "LOCK", tmp_path / "gone.txt")  # this copy of the app has no lock
    assert packages.current(lay) is None


# ---- step 3: the worker script -------------------------------------------------------------------------------------


def test_the_worker_script_is_copied_and_then_left_until_the_apps_changes(lay, tmp_path, monkeypatch):
    said = []
    assert script.step(_ctx(lay, said=said)) == "copied" and lay.script.read_bytes() == layout.SCRIPTS[1].read_bytes()
    assert script.current(lay) is True
    assert script.step(_ctx(lay, said=said)) == "up to date"
    newer = tmp_path / "explicit_worker.py"
    newer.write_text("# a newer worker\n", encoding="utf-8")
    monkeypatch.setattr(layout, "SCRIPTS", (newer,))
    assert script.current(lay) is False
    assert script.step(_ctx(lay, said=said)) == "copied" and lay.script.read_text() == "# a newer worker\n"
    assert said == ["Worker script: copied", "Worker script: up to date", "Worker script: copied"]
    monkeypatch.setattr(layout, "SCRIPTS", (tmp_path / "none.py",))
    with pytest.raises(SetupError, match="doesn't include the worker script"):
        script.step(_ctx(lay))
    assert script.current(lay) is None


def test_pomonas_own_script_is_refreshed_before_use_and_no_one_elses(lay, tmp_path, monkeypatch, caplog):
    ours = {"explicit_worker": str(lay.script)}
    lay.script.write_text("# old worker\n", encoding="utf-8")  # an update brought a newer one
    assert script.refresh(ours, lay) is True and lay.script.read_bytes() == layout.SCRIPTS[1].read_bytes()
    assert script.refresh(ours, lay) is False
    theirs = tmp_path / "mine" / "explicit_worker.py"
    theirs.parent.mkdir()
    theirs.write_text("# my own worker\n", encoding="utf-8")
    assert script.refresh({"explicit_worker": str(theirs)}, lay) is False and theirs.read_text() == "# my own worker\n"
    lay.script.write_text("# old worker\n", encoding="utf-8")
    lay.mark.unlink()
    assert script.refresh(ours, lay) is False  # not Pomona's folder any more
    lay.mark.write_text('{"made_by": "Pomona"}', encoding="utf-8")

    def locked(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(script.fsutil, "atomic_copy", locked)
    assert script.refresh(ours, lay) is False and "not refreshed" in caplog.text
    monkeypatch.setattr(config, "DATA", lay.root.parent)
    assert script.refresh(ours) is False  # the default folder is the same one


# ---- step 4: ffmpeg ------------------------------------------------------------------------------------------------


def test_ffmpeg_from_the_settings_folder_path_or_wingets_links(lay, tmp_path):
    folder = ffmpeg_folder(tmp_path / "ff")
    s = Seams(which=lambda n: None, environ={})
    assert ffmpeg.find({"explicit_ffmpeg": str(folder)}, s) == ffmpeg.Found("folder", str(folder))
    assert ffmpeg.find({"explicit_ffmpeg": str(tmp_path / "empty")}, s) is None
    on_path = Seams(which=lambda n: f"/usr/bin/{n}", environ={})
    assert ffmpeg.find({}, on_path) == ffmpeg.Found("path", "")
    links = ffmpeg_folder(tmp_path / "local" / "Microsoft" / "WinGet" / "Links")
    winget = Seams(
        which=lambda n: "/usr/bin/ffmpeg" if n == "ffmpeg" else None, environ={"LOCALAPPDATA": str(tmp_path / "local")}
    )
    assert ffmpeg.find({}, winget) == ffmpeg.Found("winget", str(links))
    assert ffmpeg.find({}, Seams(which=lambda n: None, environ={"ProgramFiles": str(tmp_path / "pf")})) is None


def test_the_ffmpeg_step_says_what_it_found_or_how_to_get_it(lay, tmp_path):
    said = []
    assert ffmpeg.step(_ctx(lay, said=said)) is None
    assert ffmpeg.step(_ctx(lay, said=said, settings={"explicit_ffmpeg": str(tmp_path)})) is None
    assert ffmpeg.step(_ctx(lay, said=said, which={"ffmpeg": "f", "ffprobe": "p"})).where == "path"
    assert said == [
        "ffmpeg: not found. Install it (in a terminal: winget install --id Gyan.FFmpeg -e --source winget) or name "
        "the folder that holds ffmpeg.exe and ffprobe.exe in Settings, then press Test worker",
        "ffmpeg: the ffmpeg folder in Settings doesn't hold ffmpeg and ffprobe",
        "ffmpeg: found on PATH",
    ]
    assert ffmpeg.WINGET == "winget install --id Gyan.FFmpeg -e --source winget"


# ---- step 5: the models --------------------------------------------------------------------------------------------


def test_the_models_table_pins_every_file_the_worker_loads():
    from pomona.plugins.explicit_content.workersetup import models

    assert [m.folder for m in models.PINS] == ["faster-whisper-base", "faster-whisper-small", "demucs"]
    for m in models.PINS:
        assert len(m.revision) == 40 and all(c in "0123456789abcdef" for c in m.revision), m.folder
        for f in m.files:
            assert f.size > 0 and len(f.sha256) == 64, (m.folder, f.name)
            assert m.pin(f).url == f"https://huggingface.co/{m.repo}/resolve/{m.revision}/{f.name}"
    whisper = {f.name for f in models.PINS[1].files}
    assert whisper == {"model.bin", "config.json", "tokenizer.json", "vocabulary.txt"}  # what WhisperModel loads
    assert [f.name for f in models.PINS[2].files] == ["955717e8.safetensors"]  # the one the worker prefers
    assert 650 < models.total() / 1048576 < 720  # about 685 MB


def test_models_download_then_are_skipped_and_a_damaged_one_comes_again(lay, monkeypatch):
    from pomona.plugins.explicit_content.workersetup import models

    pins, files = tiny_pins()
    monkeypatch.setattr(models, "PINS", pins)
    net = FakeNet(files)
    said = []
    assert models.step(_ctx(lay, said=said, net=net)) == {"downloaded": 3, "already": 0}
    assert (lay.models / "alpha" / "model.bin").read_bytes() == files[pins[0].pin(pins[0].files[0]).url]
    assert all(h["User-Agent"].startswith("Pomona/") for _, h in net.asked)
    assert said == [
        "Models: alpha, the test model alpha: downloading 1 MB",
        "Models: alpha: downloaded and checked",
        "Models: demucs, the test model demucs: downloading 1 MB",
        "Models: demucs: downloaded and checked",
    ]
    said.clear()
    net.asked.clear()
    assert models.step(_ctx(lay, said=said, net=net)) == {"downloaded": 0, "already": 3} and net.asked == []
    assert said == ["Models: alpha: already downloaded and checked", "Models: demucs: already downloaded and checked"]
    (lay.models / "demucs" / "abc.safetensors").write_bytes(b"\x00" * 900)  # the same size, other bytes
    assert models.step(_ctx(lay, net=net)) == {"downloaded": 1, "already": 2}


def test_a_large_model_file_says_how_far_it_has_come(lay, monkeypatch):
    from pomona.plugins.explicit_content.workersetup import download, models

    pins, files = tiny_pins((("big", (("model.bin", 8 << 20),)),))
    monkeypatch.setattr(models, "PINS", pins)
    monkeypatch.setattr(models, "BIG", 1 << 20)
    monkeypatch.setattr(download, "CHUNK", 1 << 20)
    said = []
    models.step(_ctx(lay, said=said, net=FakeNet(files)))
    assert said[1:-1] == [
        "Models: big: model.bin 2 MB of 8 MB",
        "Models: big: model.bin 4 MB of 8 MB",
        "Models: big: model.bin 6 MB of 8 MB",
    ]


def test_a_cancel_between_models_stops_before_the_next(lay, monkeypatch):
    from pomona.plugins.explicit_content.workersetup import models

    pins, files = tiny_pins()
    monkeypatch.setattr(models, "PINS", pins)
    net = FakeNet(files)
    with pytest.raises(Cancelled):
        models.step(_ctx(lay, net=net, cancelled=(lay.models / "alpha" / "config.json").is_file))
    assert (lay.models / "alpha" / "model.bin").is_file() and not (lay.models / "demucs").exists()
