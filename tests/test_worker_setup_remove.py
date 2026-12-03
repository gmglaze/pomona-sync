"""Remove (pomona/plugins/explicit_content/workersetup/remove.py and the explicit.remove_worker job): the worker folder
Set up audio scan made is deleted (only one with Pomona's mark, never anything else), its size shown first, the worker
settings that point into it cleared and the audio scan switched off, the ffmpeg folder left alone; refused while a scan,
a clean or a setup waits or runs; a cancel or a file in use leaves the mark so it can be finished later. Through the API
too."""

import contextlib
import json
import os
import stat
import time

import pytest

from pomona import config, inbox, jobs, server
from pomona.plugins.explicit_content.workersetup import Ctx, Seams, SetupError, layout, remove, request, settings


@pytest.fixture
def made():
    """A worker folder as setup leaves it, with the settings pointing at it and the audio scan on."""
    lay = layout.default()
    layout.claim(lay)
    for rel, n in (("venv/Scripts/python.exe", 3000), ("venv/Lib/x.py", 1000), ("models/demucs/m.safetensors", 5000)):
        (lay.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (lay.root / rel).write_bytes(b"x" * n)
    (lay.root / "explicit_worker.py").write_bytes(b"# worker")
    (lay.root / "worker-lock.txt").write_bytes(b"numpy==1")
    config.save_settings({**settings.ours(lay), "explicit_scan": True, "explicit_ffmpeg": str(lay.root.parent / "ff")})
    return lay


def _ctx(lay, said, **k):
    return Ctx(layout=lay, say=said.append, seams=Seams(which=lambda n: None, environ={}), **k)


def test_the_folder_is_removed_its_settings_cleared_and_the_scan_switched_off(made):
    said = []
    out = remove.run(_ctx(made, said))
    assert not made.root.exists() and made.root.parent.is_dir()
    assert said == [
        f"Removing the audio worker in {made.root}",
        "Removing explicit_worker.py (1 KB)",
        "Removing worker-lock.txt (1 KB)",
        "Removing models (5 KB)",
        "Removing venv (4 KB)",
        "Removed: 9 KB freed",
        "Settings: the worker's Python, script and model folder are cleared, and the audio scan is switched off",
    ]
    s = config.settings()
    assert (s["explicit_python"], s["explicit_worker"], s["explicit_models"], s["explicit_scan"]) == ("", "", "", False)
    assert s["explicit_ffmpeg"] == str(made.root.parent / "ff")  # left alone
    assert out.verdict == "PASS" and out.result["freed"] == 9000 + 8 + 8 and out.result["cancelled"] is False
    assert sorted(out.result["settings_cleared"]) == sorted(settings.KEYS)


def test_settings_that_name_the_users_own_worker_are_left(made, tmp_path):
    theirs = str(tmp_path / "mine" / "models")
    config.save_settings({"explicit_models": theirs})
    said = []
    out = remove.run(_ctx(made, said))
    s = config.settings()
    assert s["explicit_models"] == theirs and s["explicit_python"] == "" and s["explicit_scan"] is False
    assert out.result["settings_cleared"] == ["explicit_python", "explicit_worker"]
    assert said[-1] == "Settings: the worker settings that name your own worker are left as they are"


def test_a_folder_removed_while_settings_name_only_the_users_own_worker_leaves_them_all(made, tmp_path):
    theirs = {
        "explicit_python": str(tmp_path / "mine" / "python.exe"),
        "explicit_worker": str(tmp_path / "mine" / "explicit_worker.py"),
        "explicit_models": str(tmp_path / "mine" / "models"),
    }
    config.save_settings(theirs)
    said = []
    out = remove.run(_ctx(made, said))
    assert out.result["settings_cleared"] == [] and config.settings()["explicit_scan"] is True
    assert said[-2:] == [
        "Removed: 9 KB freed",
        "Settings: the worker settings that name your own worker are left as they are",
    ]


def test_only_settings_still_pointing_inside_the_folder_are_cleared(tmp_path):
    lay = layout.Layout(tmp_path / "worker")
    assert settings.points_inside(str(lay.root / "venv" / "bin" / "python"), lay)
    for v in ("", "venv/bin/python", str(lay.root), str(tmp_path / "worker2" / "python.exe"), str(tmp_path / "x.py")):
        assert not settings.points_inside(v, lay), v
    config.save_settings({"explicit_worker": str(tmp_path / "mine.py"), "explicit_scan": True})
    assert settings.clear(lay) == [] and config.settings()["explicit_scan"] is True  # nothing of Pomona's: untouched


def test_a_folder_without_the_mark_is_never_touched(tmp_path):
    lay = layout.default()
    (lay.root / "venv").mkdir(parents=True)
    (lay.root / "venv" / "python.exe").write_bytes(b"theirs")
    with pytest.raises(SetupError, match=r"isn't a folder Pomona made .*nothing in it was removed"):
        remove.run(_ctx(lay, []))
    assert (lay.root / "venv" / "python.exe").read_bytes() == b"theirs"
    with pytest.raises(ValueError, match="isn't a folder Pomona made"):
        remove.check(lay)
    lay.mark.write_text('{"made_by": "someone else"}', encoding="utf-8")
    with pytest.raises(SetupError):
        remove.run(_ctx(lay, []))
    assert (lay.root / "venv").is_dir()


def test_without_a_folder_there_is_nothing_to_remove_but_settings_into_it_are_cleared():
    lay = layout.default()
    with pytest.raises(ValueError, match="there is no audio worker in"):
        remove.check(lay)
    config.save_settings({"explicit_python": str(lay.venv_python), "explicit_scan": True})
    said = []
    out = remove.run(_ctx(lay, said))
    assert out.result["settings_cleared"] == ["explicit_python"] and config.settings()["explicit_scan"] is False
    assert said[1] == "Removed: 0 KB freed"


def test_a_cancel_stops_between_parts_and_leaves_the_mark_to_finish_later(made):
    said = []
    out = remove.run(_ctx(made, said, cancelled=lambda: not (made.root / "worker-lock.txt").exists()))
    assert out.verdict is None and out.result["cancelled"] is True
    assert said[-1] == "Cancelled. What's left is still marked as Pomona's, so Remove can finish it later"
    assert layout.owned(made) and (made.root / "venv").is_dir() and not (made.root / "explicit_worker.py").exists()
    assert config.settings()["explicit_python"] == str(made.venv_python)  # not cleared: the worker isn't gone
    assert remove.run(_ctx(made, [])).verdict == "PASS" and not made.root.exists()


def test_a_file_in_use_stops_it_and_says_to_try_again(made, monkeypatch):
    def in_use(lay, path):
        raise PermissionError(13, "in use", str(path / "python.exe"))

    monkeypatch.setattr(layout, "remove", in_use)
    with pytest.raises(SetupError, match=r"python\.exe is in use, so the worker isn't fully removed.*Remove again"):
        remove.run(_ctx(made, []))
    assert layout.owned(made) and config.settings()["explicit_scan"] is True


def test_something_put_in_the_folder_while_it_ran_is_left(made, monkeypatch):
    real = layout.remove

    def and_another(lay, path):
        real(lay, path)
        (lay.root / "new.txt").write_text("arrived", encoding="utf-8")

    monkeypatch.setattr(layout, "remove", and_another)
    said = []
    remove.run(_ctx(made, said))
    assert (made.root / "new.txt").exists() and not made.mark.exists()
    assert f"{made.root} isn't empty: something else was put there, so it was left" in said


def test_a_read_only_file_is_made_writable_and_removed(tmp_path):
    f = tmp_path / "ro.pyd"
    f.write_bytes(b"x")
    os.chmod(f, stat.S_IREAD)
    layout._writable(os.unlink, str(f), PermissionError("read-only"))
    assert not f.exists()
    g = tmp_path / "rw.txt"
    g.write_bytes(b"x")
    with pytest.raises(PermissionError):
        layout._writable(os.unlink, str(g), PermissionError("locked by another program"))
    with pytest.raises(FileNotFoundError):
        layout._writable(os.unlink, str(g), FileNotFoundError("gone"))


def test_sizes_are_counted_without_following_links(tmp_path):
    (tmp_path / "d" / "e").mkdir(parents=True)
    (tmp_path / "d" / "a").write_bytes(b"x" * 10)
    (tmp_path / "d" / "e" / "b").write_bytes(b"x" * 5)
    outside = tmp_path / "big"
    outside.write_bytes(b"x" * 1000)
    with contextlib.suppress(OSError, NotImplementedError):  # no symlinks here: the count is the same
        os.symlink(outside, tmp_path / "d" / "link")
    n = layout.size_of(tmp_path / "d")
    assert 15 <= n < 1000 and layout.size_of(tmp_path / "d" / "a") == 10 and layout.size_of(tmp_path / "none") == 0
    sizes = (0, 1, 20_000, 1 << 20, 5 << 20, 3 << 30)
    assert [layout.size_text(x) for x in sizes] == ["0 KB", "1 KB", "20 KB", "1 MB", "5 MB", "3.0 GB"]


def test_a_file_gone_while_it_is_counted_is_skipped(tmp_path, monkeypatch):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a").write_bytes(b"x" * 10)
    (tmp_path / "d" / "b").write_bytes(b"x" * 7)
    real = os.lstat
    monkeypatch.setattr(
        layout.os,
        "lstat",
        lambda p: real(p) if not str(p).endswith("a") else (_ for _ in ()).throw(FileNotFoundError(p)),
    )
    assert layout.size_of(tmp_path / "d") == 7


def test_a_remove_request_takes_no_fields_and_needs_pomonas_folder():
    with pytest.raises(ValueError, match="there is no audio worker"):
        request.remove_params({})
    layout.claim(layout.default())
    assert request.remove_params({}) == {}
    with pytest.raises(ValueError, match="unknown field 'folder': removing the worker takes no fields"):
        request.remove_params({"folder": "C:\\"})


# ---- through the app -------------------------------------------------------------------------------------------


def _post(req, app, path, body, **headers):
    code, _, text = req(
        f"/api/plugin/explicit/{path}",  # the Explicit content plugin's routes
        data=json.dumps(body).encode(),
        headers={"X-Token": app.token, "Content-Type": "application/json", **headers},
    )
    return code, json.loads(text) if text.startswith("{") else text


@pytest.fixture
def queued(api, monkeypatch):
    app, _port, req = api
    monkeypatch.setattr(app.jobs, "submit", lambda j: app.jobs._register(j) or j)
    return app, req


def _hold(app, kind, state="running"):
    j = jobs.Job(kind, kind, {}, device=False)
    j.state = state
    app.jobs._register(j)
    return j


def test_remove_is_a_local_job_for_pomonas_folder_only(queued, made):
    app, req = queued
    code, job = _post(req, app, "remove_worker", {})
    assert code == 200 and job["kind"] == "explicit.remove_worker" and job["title"] == "Remove the audio worker"
    assert app.jobs.get_job(job["id"]).device is False
    v = json.loads(req("/api/plugin/explicit/setup", headers={"X-Token": app.token})[2])
    assert v["job"]["kind"] == "explicit.remove_worker" and v["made"] is True and "size" not in v


def test_remove_is_refused_while_a_scan_a_clean_or_a_setup_waits_or_runs(queued, made):
    app, req = queued
    for kind, state in (("explicit_scan", "running"), ("explicit_clean", "queued"), ("explicit_setup", "running")):
        held = _hold(app, kind, state)
        code, got = _post(req, app, "remove_worker", {})
        assert code == 400 and "can't be removed while a scan, a clean or a setup" in got["error"], kind
        held.state = "done"
    held = _hold(app, "explicit_remove_worker")  # its old name, as a job queued before the update has
    assert _post(req, app, "remove_worker", {})[0] == 400
    code, got = _post(req, app, "setup", {})  # nor set up while it is being removed
    assert code == 400 and "already being removed" in got["error"]
    held.state = "done"
    assert _post(req, app, "remove_worker", {})[0] == 200


def test_remove_requests_it_cannot_take_are_a_400_or_403(queued, tmp_path):
    app, req = queued
    code, got = _post(req, app, "remove_worker", {})
    assert code == 400 and "there is no audio worker" in got["error"]
    lay = layout.default()
    lay.root.mkdir(parents=True)
    (lay.root / "notes.txt").write_text("theirs", encoding="utf-8")
    code, got = _post(req, app, "remove_worker", {})
    assert code == 400 and "isn't a folder Pomona made" in got["error"]
    lay.mark.write_text('{"made_by": "Pomona"}', encoding="utf-8")
    assert _post(req, app, "remove_worker", {"all": True})[0] == 400
    assert _post(req, app, "remove_worker", {}, Origin="https://evil.example")[0] == 403
    assert req("/api/plugin/explicit/remove_worker", data=b"{}", headers={"X-Token": "not it"})[0] == 403
    assert app.jobs.list_jobs() == [] and (lay.root / "notes.txt").exists()


def test_the_confirm_gets_the_folders_size(api, made):
    app, _port, req = api
    v = json.loads(req("/api/plugin/explicit/setup?size=1", headers={"X-Token": app.token})[2])
    assert (
        v["size"] == 9000 + 8 + 8 + made.mark.stat().st_size and v["size_text"] == "9 KB"
    )  # a 9 KB folder, not "1 MB"


def test_remove_is_not_an_inbox_kind_and_the_plugin_holds_it():
    from pomona.plugins import registry

    assert "explicit_remove_worker" not in server.POST_ROUTES  # the plugin's route now
    assert "explicit_remove_worker" not in server.API_JOB_KINDS and "explicit_remove_worker" not in inbox.JOB_KINDS
    assert {"explicit.setup", "explicit.remove_worker"} <= jobs.plugin_kinds()
    p = registry.REGISTRY.get("explicit")
    assert p is not None
    held = {k.name: k.blocks_update for k in p.jobs if k.blocks_update}  # what an update waits for
    assert held == {"setup": "the audio scan setup", "remove_worker": "the audio worker's removal"}
    assert not any(k.offered for k in p.jobs if k.blocks_update)


def test_the_remove_job_runs_on_the_manager(made):
    m = jobs.Manager(fake_device=True)
    j = m.submit(jobs.Job("explicit_remove_worker", "Remove the audio worker", {}, device=False))
    t0 = time.monotonic()
    while j.state not in ("done", "failed", "cancelled"):
        assert time.monotonic() - t0 < 20, j.log
        time.sleep(0.02)
    assert (j.state, j.verdict) == ("done", "PASS") and not made.root.exists()
    assert j.result["settings_cleared"] and "Removed: 9 KB freed" in j.log[-2]


def test_a_remove_job_on_a_folder_that_lost_its_mark_fails_with_the_reason(made):
    made.mark.unlink()
    m = jobs.Manager(fake_device=True)
    j = m.submit(jobs.Job("explicit_remove_worker", "Remove the audio worker", {}, device=False))
    t0 = time.monotonic()
    while j.state not in ("done", "failed", "cancelled"):
        assert time.monotonic() - t0 < 20, j.log
        time.sleep(0.02)
    assert j.state == "failed" and "isn't a folder Pomona made" in j.error and (made.root / "venv").is_dir()
