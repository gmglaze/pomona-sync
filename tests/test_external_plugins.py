"""Plugins from a folder (pomona/plugins/external.py), tested with the sample plugin in tests/plugin_folders/sample:
a manifest, a package and a vendor folder, written only against Pomona's plugin contract. Each test works on its own
copy of the folder. Trust: look first (nothing is imported), Trust exactly the SHA-256 shown, loaded only while the
files are the ones trusted ("changed since you trusted it" otherwise); manifests Pomona refuses, with a plain reason;
a plugin that raises while loading, in a hook or in its job is switched off for the run and Pomona carries on; every
hook end to end; and the window's route for it."""

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import config, jobs, server
from pomona.core import fsutil
from pomona.core.albumpolicy import GENERAL
from pomona.devices import store
from pomona.plugins import API, REGISTRY, external, registry
from pomona.plugins.base import DropItem
from sim import album_folder

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

SAMPLE = Path(__file__).resolve().parent / "plugin_folders" / "sample"


@pytest.fixture(autouse=True)
def clean_imports(monkeypatch):
    """Each test starts with nothing loaded from a folder, and leaves sys.path, sys.modules and the registry as it
    found them."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "pycache_prefix", None)
    external.reset()
    yield
    external.reset()
    for name in [n for n in sys.modules if n == "tinylib" or n.split(".")[0] in ("sample_plugin", "other_plugin")]:
        sys.modules.pop(name, None)


@pytest.fixture
def folder(tmp_path):
    """The sample plugin folder, copied (the tests change its files)."""
    dest = tmp_path / "plugins" / "sample"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    return dest


def _trusted(folder):
    lk = external.look(folder)
    assert lk.problem == "", lk.problem
    return external.trust(folder, lk.sha256)


def _restart():
    """What a new run of Pomona sees: nothing loaded yet, then the trusted folders loaded at start-up."""
    external.reset()
    for name in [n for n in sys.modules if n.split(".")[0] == "sample_plugin"]:
        sys.modules.pop(name, None)
    return server.App(fake=True, watch=False)


def _on(**settings):
    config.save_settings({"plugins": {"sample": {"enabled": True, "settings": settings}}})


# ---- look, then Trust ---------------------------------------------------------------------------------------------
def test_look_shows_the_manifest_every_file_it_would_load_and_their_sha256_and_imports_nothing(folder):
    (folder / "sample_plugin" / "__pycache__").mkdir()
    (folder / "sample_plugin" / "__pycache__" / "plugin.cpython-315.pyc").write_bytes(b"never read")
    (folder / "README.txt").write_text("not loaded", encoding="utf-8")
    lk = external.look(folder)
    assert lk.problem == "" and lk.manifest.view() == {
        "id": "sample",
        "name": "Sample",
        "version": "0.1.0",
        "api": 1,  # the sample is written for API 1, and loads as it did
        "entry": "sample_plugin.plugin:PLUGIN",
    }
    assert [f.path for f in lk.files] == [
        "pomona_plugin.json",
        "sample_plugin/__init__.py",
        "sample_plugin/plugin.py",
        "vendor/tinylib.py",
    ]
    assert len(lk.sha256) == 64 and lk.view()["size"] == sum(f.size for f in lk.files)
    assert "sample_plugin" not in sys.modules and REGISTRY.get("sample") is None
    assert external.look(folder).sha256 == lk.sha256  # the same files, the same SHA-256


def test_trust_loads_exactly_what_was_shown_and_the_plugin_stays_off_until_switched_on(folder):
    lk = external.look(folder)
    with pytest.raises(external.Refused, match="changed while you were looking"):
        external.trust(folder, "0" * 64)
    assert REGISTRY.get("sample") is None
    rec = external.trust(folder, lk.sha256)
    assert rec.state == "loaded" and rec.why == "" and (rec.name, rec.version) == ("Sample", "0.1.0")
    p = REGISTRY.get("sample")
    assert p is not None and REGISTRY.source("sample") == str(folder)
    assert registry.enabled() == [] and not registry.config_of(p).enabled  # off by default, like every plugin
    saved = json.loads((config.DATA / "plugins" / "folders.json").read_text(encoding="utf-8"))
    assert [(r["folder"], r["id"], r["sha256"]) for r in saved] == [(str(folder), "sample", lk.sha256)]
    assert sys.path[-1] == str(folder / "vendor")  # vendor after Pomona's own: it never replaces one Pomona has
    assert str(folder) not in sys.path  # the folder itself is never importable
    assert not (folder / "sample_plugin" / "__pycache__").exists()  # compiled files go to Pomona's own data folder


def test_a_trusted_folder_is_loaded_at_the_next_start(folder):
    _trusted(folder)
    app = _restart()
    assert REGISTRY.get("sample") is not None
    assert [(f["id"], f["state"]) for f in external.folders()] == [("sample", "loaded")]
    assert any(p["id"] == "sample" and p["source"] == str(folder) for p in server._settings_view()["plugins"])
    assert app.plugins.view()[-1]["id"] == "sample"


@pytest.mark.parametrize("change", ["edit", "add", "vendor", "manifest"])
def test_a_folder_whose_files_changed_waits_until_it_is_trusted_again(folder, change):
    _trusted(folder)
    if change == "edit":
        (folder / "sample_plugin" / "plugin.py").write_text("raise SystemExit('replaced')\n", encoding="utf-8")
    elif change == "add":
        (folder / "sample_plugin" / "extra.py").write_text("X = 1\n", encoding="utf-8")
    elif change == "vendor":
        (folder / "vendor" / "tinylib.py").write_text("def shout(t):\n    return t\n", encoding="utf-8")
    else:
        m = json.loads((folder / "pomona_plugin.json").read_text(encoding="utf-8"))
        (folder / "pomona_plugin.json").write_text(json.dumps({**m, "version": "0.2.0"}), encoding="utf-8")
    _restart()
    assert REGISTRY.get("sample") is None
    (f,) = external.folders()
    assert f["state"] == "changed" and "changed since you trusted it" in f["why"]
    if change == "edit":
        return  # its new code would raise: it is never imported
    again = external.look(folder)
    assert external.trust(folder, again.sha256).state == "loaded" and REGISTRY.get("sample") is not None


def test_files_that_change_while_it_runs_switch_it_off_for_the_run(folder, places):
    music, _ = places
    _trusted(folder)
    _on(music=str(music / "own"))
    app = server.App(fake=True, watch=False)
    assert external.verify("sample") and external.verify("anything built in")
    (folder / "sample_plugin" / "extra.py").write_text("X = 1\n", encoding="utf-8")
    app.plugins._last_check.clear()
    assert app.plugins.tick(time.time()) == 0
    assert "changed since you trusted it" in REGISTRY.off("sample") and registry.enabled() == []
    assert external.folders()[0]["state"] == "changed"
    job = jobs.Job("sample.file", "Sample: file", {"src": str(music)}, device=False)
    with pytest.raises(ValueError, match="switched off for this run"):
        app.plugins.run_job(job)


# ---- what Pomona refuses ------------------------------------------------------------------------------------------
def _manifest(folder, **changes):
    m = json.loads((folder / "pomona_plugin.json").read_text(encoding="utf-8"))
    m.update(changes)
    m = {k: v for k, v in m.items() if v is not None}
    (folder / "pomona_plugin.json").write_text(json.dumps(m), encoding="utf-8")


def test_a_manifest_for_another_plugin_api_is_refused_with_a_plain_message(folder):
    _manifest(folder, api=API + 1)
    lk = external.look(folder)
    assert lk.problem == f"it was written for plugin API {API + 1}; this Pomona supports API 1, 2 or {API}"
    with pytest.raises(external.Refused, match="written for plugin API"):
        external.trust(folder, lk.sha256)
    assert REGISTRY.get("sample") is None and not (config.DATA / "plugins" / "folders.json").exists()


@pytest.mark.parametrize(
    ("make", "why"),
    [
        (lambda f: (f / "pomona_plugin.json").unlink(), "there is no pomona_plugin.json"),
        (lambda f: (f / "pomona_plugin.json").write_text("{nope", encoding="utf-8"), "isn't valid JSON"),
        (lambda f: (f / "pomona_plugin.json").write_text("[1]", encoding="utf-8"), "must be a JSON object"),
        (lambda f: _manifest(f, api=None), 'needs "api"'),
        (lambda f: _manifest(f, api="1"), 'needs "api"'),
        (lambda f: _manifest(f, id="Not Ok"), "short lower-case name"),
        (lambda f: _manifest(f, name=""), '"name" must be text'),
        (lambda f: _manifest(f, version="one point oh"), '"version"'),
        (lambda f: _manifest(f, entry="sample_plugin.plugin"), '"entry"'),
        (lambda f: _manifest(f, entry="other_plugin.plugin:PLUGIN"), "no package other_plugin"),
        (lambda f: (f / "sample_plugin" / "__init__.py").unlink(), "has no __init__.py"),
        (lambda f: (f / "vendor" / "fast.pyd").write_bytes(b"MZ"), "compiled code"),
        (lambda f: (f / "sample_plugin" / "speedups.so").write_bytes(b"x"), "compiled code"),
    ],
)
def test_a_folder_pomona_wont_load_says_why(folder, make, why):
    make(folder)
    lk = external.look(folder)
    assert why in lk.problem and REGISTRY.get("sample") is None


def test_a_link_inside_a_plugin_folder_is_refused(folder, tmp_path):
    outside = tmp_path / "elsewhere.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    try:
        os.symlink(outside, folder / "sample_plugin" / "linked.py")
    except OSError, NotImplementedError:
        pytest.skip("this system can't make links")
    assert "is a link" in external.look(folder).problem


def test_a_package_name_pomona_or_python_has_already_is_refused(folder):
    shutil.move(folder / "sample_plugin", folder / "json")
    _manifest(folder, entry="json.plugin:PLUGIN")
    rec = _trusted(folder)
    assert rec.state == "refused" and "package name json is taken" in rec.why and REGISTRY.get("sample") is None


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("PLUGIN = 'just text'\n", "is a str, not a Pomona plugin"),
        (
            "from pomona.plugins import Plugin\nclass P(Plugin):\n    id = 'other'\n    name = 'O'\n"
            "    description = 'D.'\nPLUGIN = P()\n",
            "its plugin's id is 'other', not 'sample'",
        ),
    ],
)
def test_an_entry_that_isnt_the_manifests_plugin_is_refused(folder, code, why):
    (folder / "sample_plugin" / "plugin.py").write_text(code, encoding="utf-8")
    rec = _trusted(folder)
    assert rec.state == "refused" and why in rec.why and REGISTRY.get("sample") is None
    assert "sample_plugin" not in sys.modules  # nothing of it is left behind


def test_a_plugin_that_describes_itself_badly_gets_the_same_checks_as_a_built_in_one(folder):
    p = folder / "sample_plugin" / "plugin.py"
    p.write_text(p.read_text(encoding="utf-8").replace("watch_every = 30.0", "watch_every = 1.0"), encoding="utf-8")
    rec = _trusted(folder)
    assert rec.state == "refused" and "watch_every" in rec.why


def test_a_plugin_that_raises_while_loading_is_not_loaded_and_pomona_carries_on(folder, caplog):
    (folder / "sample_plugin" / "__init__.py").write_text("raise RuntimeError('broken on purpose')\n", encoding="utf-8")
    rec = _trusted(folder)
    assert rec.state == "failed" and "RuntimeError: broken on purpose" in rec.why
    assert REGISTRY.get("sample") is None and "sample_plugin" not in sys.modules
    assert "failed while loading" in caplog.text
    app = _restart()  # the next start says the same and starts all the same
    assert external.folders()[0]["state"] == "failed" and app.status()["plugins"] == []


def test_a_second_folder_with_the_same_id_or_a_built_in_ones_is_refused(folder, tmp_path, example):
    _trusted(folder)
    twin = tmp_path / "twin"
    shutil.copytree(folder, twin)
    assert "has the id sample already" in external.look(twin).problem
    _manifest(twin, id="example")
    assert "a plugin named example of its own" in external.look(twin).problem


def test_forget_unloads_it_and_it_can_be_trusted_again(folder):
    _trusted(folder)
    external.forget(str(folder))
    assert REGISTRY.get("sample") is None and external.folders() == []
    assert json.loads((config.DATA / "plugins" / "folders.json").read_text(encoding="utf-8")) == []
    with pytest.raises(external.Refused, match="isn't one Pomona trusts"):
        external.forget(str(folder))
    assert _trusted(folder).state == "loaded"  # imported afresh


def test_a_trust_file_that_isnt_json_is_kept_aside_and_loads_nothing(caplog):
    (config.DATA / "plugins").mkdir(parents=True, exist_ok=True)
    (config.DATA / "plugins" / "folders.json").write_text("{broken", encoding="utf-8")
    assert external.load_all() == [] and "can't be used" in caplog.text
    kept = list((config.DATA / "plugins").glob("folders.json.unreadable-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{broken"


def test_a_trust_file_that_cant_be_opened_is_never_saved_over(folder, monkeypatch, caplog):
    """5 Dec 2026 (code review): folders.json that couldn't be opened for a moment counted as empty, and the next
    trust saved the one new folder over the others. Now a change waits until the file can be read, and keeps it."""
    _trusted(folder)
    f = config.DATA / "plugins" / "folders.json"
    before = f.read_text(encoding="utf-8")
    real = fsutil.read_text
    busy = {"on": True}

    def locked(path, *a, **k):
        if Path(path) == f and busy["on"]:
            raise PermissionError("in use by another program")
        return real(path, *a, **k)

    monkeypatch.setattr(fsutil, "read_text", locked)
    _restart()  # starts while the file is held: nothing loaded, nothing written
    assert external.folders() == [] and "can't be read" in caplog.text
    with pytest.raises(external.Refused, match="can't be opened now"):
        external.forget(str(folder))
    assert f.read_text(encoding="utf-8") == before
    busy["on"] = False
    external.forget(str(folder))  # read now: the folder it holds is known again, and forgotten as asked
    assert json.loads(f.read_text(encoding="utf-8")) == []


def test_a_trusted_folder_that_is_gone_says_so(folder):
    _trusted(folder)
    shutil.rmtree(folder)
    _restart()
    assert external.folders()[0]["state"] == "missing"


# ---- every hook, end to end ---------------------------------------------------------------------------------------
@pytest.fixture
def sample(folder, places):
    music, downloads = places
    _trusted(folder)
    _on(music=str(music / "own"), watch=str(downloads))
    return REGISTRY.get("sample")


def test_a_drop_is_claimed_planned_and_on_go_copied_and_sent_with_its_album_policy(sample, places):
    music, _ = places
    src = album_folder(
        music / "new" / "SAMPLE Release 3", ["One", "Two"], album="Release 3", album_artist="Sample Artist"
    )
    other = album_folder(music / "new" / "Plain Album", ["One"])
    app = server.App(fake=True, watch=False)
    out = app.drop({"paths": [str(src), str(other)]})
    (c,) = out["claimed"]
    assert c["plugin"] == "sample" and c["proposal"]["title"] == "SAMPLE RELEASE 3"  # vendor's shout() at work
    assert c["proposal"]["state"] == "waiting" and [s["action"] for s in c["proposal"]["steps"]] == [
        "copy",
        "tag",
        "send",
    ]
    assert [j["kind"] for j in out["jobs"]] == ["send"]  # the other album: the generic import
    prop = app.plugins.go("sample", c["proposal"]["id"])
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.state == "done" and job.verdict == "PASS", job.log
    send = wait(app.jobs.get_job(job.result["send"]))
    assert send.udid == store.FAKE and send.params["plugin"] == "sample"
    assert any("sample album policy" in line and "(Explicit)" in line for line in send.log), send.log
    assert registry.album_policy(music / "own" / src.name, "Sample Artist").owner == "sample"
    assert registry.album_policy(other, "Example Artist") == GENERAL  # every other album: Pomona's general rules
    wait(app.jobs.get_job(out["jobs"][0]["id"]))


def test_what_it_finds_in_its_watched_folder_waits_for_go_and_its_status_shows(sample, places):
    _, downloads = places
    album_folder(downloads / "sample pack", ["One"], album_artist="Sample Artist")
    app = server.App(fake=True, watch=False)
    assert app.plugins.look("sample") == 0  # first look: not settled yet
    next(iter(app.plugins._watches.values()))[1].settle = 0
    assert app.plugins.look("sample") == 1
    (prop,) = app.plugins.store("sample").all()
    assert prop.state == "waiting" and prop.origin == "found" and app.jobs.list_jobs() == []
    view = next(v for v in app.plugins.view() if v["id"] == "sample")
    assert view["status"]["line"] == f"Watching {downloads}" and view["proposals"][0]["title"] == "SAMPLE PACK"
    assert app.status()["plugins"] == [{"id": "sample", "name": "Sample", "waiting": 1, "busy": 0, "problem": False}]


@pytest.mark.parametrize("where", ["claim", "watch", "job", "policy"])
def test_a_hook_or_job_that_raises_switches_it_off_for_the_run_and_pomona_carries_on(sample, places, where):
    music, _downloads = places
    _on(fail_in=where)
    src = album_folder(music / "new" / "SAMPLE Release 4", ["One"], album_artist="Sample Artist")
    app = server.App(fake=True, watch=False)
    if where == "claim":
        out = app.drop({"paths": [str(src)]})
        assert out["claimed"] == [] and [j["kind"] for j in out["jobs"]] == ["send"]  # the generic import took it
        wait(app.jobs.get_job(out["jobs"][0]["id"]))
    elif where == "watch":
        assert app.plugins.look("sample") == 0
    elif where == "job":
        claimed, _ = app.plugins.claim([DropItem(str(src), "folder")], store.FAKE)
        prop = app.plugins.go("sample", claimed[0]["proposal"]["id"])
        job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
        assert job.state == "failed" and "the sample fails in job" in job.error
    else:
        assert registry.album_policy(src, "Sample Artist") == GENERAL
    assert f"the sample fails in {where}" in REGISTRY.off("sample")
    assert registry.enabled() == [] and app.status()["plugins"] == []
    assert REGISTRY.off("sample") in next(p["off"] for p in server._settings_view()["plugins"] if p["id"] == "sample")
    _restart()
    assert REGISTRY.off("sample") == ""  # the next run tries it again


def test_a_job_that_says_it_cant_fails_alone_and_the_plugin_stays_on(sample, places):
    music, _ = places
    src = album_folder(music / "new" / "SAMPLE Release 5", ["One"])
    shutil.copytree(src, music / "own" / src.name)  # there already: the job refuses
    app = server.App(fake=True, watch=False)
    claimed, _ = app.plugins.claim([DropItem(str(src), "folder")], store.FAKE)
    prop = app.plugins.go("sample", claimed[0]["proposal"]["id"])
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.state == "failed" and "there already" in job.error and REGISTRY.off("sample") == ""


# ---- the window's route -------------------------------------------------------------------------------------------
def _post(req, app, body):
    code, _, out = req(
        "/api/plugin_folder",
        data=json.dumps(body).encode(),
        headers={"X-Token": app.token, "Content-Type": "application/json"},
    )
    return code, json.loads(out)


def test_the_window_looks_trusts_and_removes_a_plugin_folder_it_picked(api, folder):
    app, _port, req = api
    code, out = _post(req, app, {"action": "look", "folder": str(folder)})
    assert code == 403  # not picked this run, and not inside the music folders
    app.allow([str(folder)])  # what Browse does
    code, lk = _post(req, app, {"action": "look", "folder": str(folder)})
    assert code == 200 and lk["manifest"]["id"] == "sample" and lk["problem"] == "" and len(lk["files"]) == 4
    code, out = _post(req, app, {"action": "trust", "folder": str(folder), "sha256": "f" * 64})
    assert code == 400 and "changed while you were looking" in out["error"]
    code, out = _post(req, app, {"action": "trust", "folder": str(folder), "sha256": lk["sha256"]})
    assert code == 200 and out["folder"]["state"] == "loaded"
    view = json.loads(req("/api/settings", headers={"X-Token": app.token})[2])
    assert view["plugin_api"] == API and view["plugin_folders"][0]["id"] == "sample"
    assert any(p["id"] == "sample" for p in view["plugins"])
    code, out = _post(req, app, {"action": "forget", "folder": str(folder)})
    assert code == 200 and out["folders"] == [] and REGISTRY.get("sample") is None


def test_a_trusted_folder_can_be_looked_at_again_after_a_restart(api, folder):
    app, _port, req = api
    _trusted(folder)
    (folder / "sample_plugin" / "extra.py").write_text("X = 1\n", encoding="utf-8")
    code, lk = _post(req, app, {"action": "look", "folder": str(folder)})  # trusted already: no need to pick it
    assert code == 200 and lk["problem"] == ""


@pytest.mark.parametrize(
    "body",
    [{"action": "run", "folder": "/x"}, {"action": "look"}, {"action": "look", "folder": 5}, {"action": "forget"}],
)
def test_the_route_refuses_what_it_doesnt_take(api, body):
    app, _port, req = api
    code, out = _post(req, app, body)
    assert code == 400 and out["error"]


def test_the_route_needs_the_token(api, folder):
    _app, _port, req = api
    code, _, _ = req("/api/plugin_folder", data=json.dumps({"action": "look", "folder": str(folder)}).encode())
    assert code == 403


def test_settings_has_add_a_plugin_folder_and_trust():
    js = (Path(server.UI) / "settings.js").read_text(encoding="utf-8")
    assert (
        "Add a plugin folder" in js
        and 'api("plugin_folder", {action: "trust", folder: lk.folder, sha256: lk.sha256})' in js
    )
    assert "Changed since you trusted it" in js and "Switched off for this run" in js
