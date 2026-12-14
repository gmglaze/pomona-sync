"""Set up audio scan through the app: the Explicit content plugin's GET setup (what Settings shows) and POST setup (the
job, its checks, the user's own worker never switched without replace, one setup at a time), the API's guards on both,
the automation inbox (which never offers it), the worker script refreshed before use, the build and the selfcheck,
and the Settings section's button and its states (the UI's own text, as the other UI tests read it)."""

import importlib.util
import json
import re
import time
from pathlib import Path

import pytest

from conftest import ROOT
from helpers_workersetup import ffmpeg_folder
from pomona import activity, cli, config, inbox, server
from pomona.plugins.explicit_content import workersetup
from pomona.plugins.explicit_content.explicit import service
from pomona.plugins.explicit_content.workersetup import Seams, layout, request, status

UI = Path(server.UI)
OWN_UI = ROOT / "pomona" / "plugins" / "explicit_content" / "ui"  # the plugin's window files
SETUP = "/api/plugin/explicit/setup"


def _post(req, app, body, **headers):
    code, _, text = req(
        SETUP,
        data=json.dumps(body).encode(),
        headers={"X-Token": app.token, "Content-Type": "application/json", **headers},
    )
    return code, json.loads(text) if text.startswith("{") else text


def _theirs(tmp_path):
    py = tmp_path / "mine" / "bin" / "python3"
    py.parent.mkdir(parents=True)
    py.write_text("x", encoding="utf-8")
    config.save_settings({"explicit_python": str(py)})


@pytest.fixture
def queued(api, monkeypatch):
    """The API, with setup jobs registered but never run."""
    app, _port, req = api
    monkeypatch.setattr(app.jobs, "submit", lambda j: app.jobs._register(j) or j)
    return app, req


# ---- GET setup ---------------------------------------------------------------------------------------------------


def test_settings_sees_where_setup_goes_and_what_is_there(api):
    app, _port, req = api
    assert req(SETUP)[0] == 403  # the token, as for every API call
    code, _, text = req(SETUP, headers={"X-Token": app.token})
    v = json.loads(text)
    assert code == 200 and v["folder"] == str(config.DATA / "worker") and v["settings"] == "empty"
    assert v["job"] is None and v["made"] is False and v["packages_current"] is None and v["script_current"] is None
    assert v["ffmpeg_command"] == "winget install --id Gyan.FFmpeg -e --source winget"
    assert v["python_url"] == "https://www.python.org/downloads/windows/" and 900 < v["download_mb"] < 1100


def test_the_view_tells_pomonas_own_worker_from_the_users(tmp_path):
    lay = layout.Layout(tmp_path / "worker")
    none = Seams(which=lambda n: None, environ={})
    assert status.view({}, none, lay)["settings"] == "empty"
    ours = {"explicit_python": str(lay.venv_python), "explicit_worker": str(lay.script), "explicit_models": ""}
    v = status.view(ours, none, lay)
    assert v["settings"] == "ours" and v["theirs_ok"] is None and v["python_manager"] is False and v["ffmpeg"] is None
    v = status.view({**ours, "explicit_models": str(tmp_path / "models")}, none, lay)
    assert v["settings"] == "theirs" and v["theirs_ok"] is False
    folder = ffmpeg_folder(tmp_path / "ff")
    v = status.view({"explicit_ffmpeg": str(folder)}, Seams(which={"pymanager": "pm"}.get, environ={}), lay)
    assert v["ffmpeg"] == "folder" and v["python_manager"] is True


def test_the_view_shows_the_last_setup_job(queued):
    app, req = queued
    _post(req, app, {})
    v = json.loads(req(SETUP, headers={"X-Token": app.token})[2])
    assert v["job"]["kind"] == "explicit.setup" and v["job"]["title"] == "Set up the audio scan"


# ---- POST setup --------------------------------------------------------------------------------------------------


def test_a_setup_is_a_local_job_with_the_checked_params(queued, tmp_path):
    app, req = queued
    py = str(tmp_path / "Py314" / "python.exe")
    code, job = _post(req, app, {"python": py})
    assert code == 200 and job["kind"] == "explicit.setup" and job["state"] == "queued"
    j = app.jobs.get_job(job["id"])
    assert j.device is False and j.params == {"python": py, "replace": False}


def test_only_one_setup_waits_or_runs_at_a_time(queued):
    app, req = queued
    assert _post(req, app, {})[0] == 200
    code, got = _post(req, app, {})
    assert code == 400 and "already being set up" in got["error"]
    for j in app.jobs.list_jobs():
        j.state = "done"
    assert _post(req, app, {})[0] == 200


@pytest.mark.parametrize(
    "body, error",
    [
        ({"python": "python.exe"}, "python: the worker's Python must be the full path of a python executable"),
        ({"python": "C:\\tools\\node.exe"}, "python: "),
        ({"python": None}, "python: "),
        ({"replace": "yes"}, "replace must be true or false"),
        ({"folder": "C:\\elsewhere"}, "unknown field 'folder'"),
    ],
)
def test_a_request_it_cannot_take_is_a_400_and_queues_nothing(queued, body, error):
    app, req = queued
    code, got = _post(req, app, body)
    assert code == 400 and error in got["error"] and app.jobs.list_jobs() == []


def test_the_users_own_worker_is_switched_only_when_they_said_so(queued, tmp_path):
    app, req = queued
    _theirs(tmp_path)
    code, got = _post(req, app, {})
    assert code == 400 and "Settings name your own audio worker" in got["error"] and app.jobs.list_jobs() == []
    code, job = _post(req, app, {"replace": True})
    assert code == 200 and app.jobs.get_job(job["id"]).params["replace"] is True
    assert request.params({}, {"explicit_python": str(layout.default().venv_python)}) == {
        "python": "",
        "replace": False,
    }


def test_a_page_from_elsewhere_or_a_wrong_token_gets_nothing(queued):
    app, req = queued
    code, _ = _post(req, app, {}, Origin="https://evil.example")
    assert code == 403
    code, _, _ = req(SETUP, data=b"{}", headers={"X-Token": "not it"})
    assert code == 403 and app.jobs.list_jobs() == []


def test_the_routes_are_the_plugins_and_not_an_inbox_job_kind():
    from pomona.plugins.explicit_content import routes

    assert {(r.name, r.method) for r in routes.ROUTES} >= {("setup", "GET"), ("setup", "POST")}
    assert "/api/explicit_setup" not in server.GET_ROUTES and "explicit_setup" not in server.POST_ROUTES
    assert "explicit_setup" not in server.API_JOB_KINDS and "explicit_setup" not in inbox.JOB_KINDS


def test_the_inbox_refuses_a_setup_request(api, monkeypatch):
    app, _port, _req = api
    config.save_settings({"automation_inbox": True})
    box, outbox = inbox.folders()
    box.mkdir(parents=True, exist_ok=True)
    r = {"token": app.token, "id": "su", "kind": "explicit_setup", "body": {}, "created": time.time()}
    (box / "su.json").write_text(json.dumps(r), encoding="utf-8")
    inbox.Inbox(app).poll_once()
    out = json.loads((outbox / "su.json").read_text(encoding="utf-8"))
    assert out["state"] == "refused" and "can be started this way" in out["error"] and app.jobs.list_jobs() == []


# ---- the worker script follows the app --------------------------------------------------------------------------


def test_pomonas_own_worker_script_is_refreshed_before_test_worker_and_scans():
    lay = layout.default()
    layout.claim(lay)
    lay.script.write_text("# the script an older Pomona shipped\n", encoding="utf-8")
    config.save_settings({"explicit_worker": str(lay.script)})
    service.ping()  # Test worker: no Python yet, but the script is refreshed first
    assert lay.script.read_bytes() == layout.shipped_script().read_bytes()
    lay.script.write_text("# older again\n", encoding="utf-8")
    service.context(lambda m: None, lambda: False)  # a scan's or a clean's context
    assert lay.script.read_bytes() == layout.shipped_script().read_bytes()


# ---- the build ---------------------------------------------------------------------------------------------------


def _build():
    spec = importlib.util.spec_from_file_location("build_exe", ROOT / "tools" / "build_exe.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_the_build_ships_the_workers_lock_and_script_beside_workersetup(monkeypatch):
    b = _build()
    monkeypatch.setattr(b, "abi3t_dll", lambda base=None: None)
    a = b.args()
    data = [a[i + 1] for i, x in enumerate(a) if x == "--add-data"]
    sep = ";" if b.sys.platform == "win32" else ":"
    assert (
        f"pomona/plugins/explicit_content/workersetup/worker-lock.txt{sep}pomona/plugins/explicit_content/workersetup"
        in data
    )
    assert f"tools/explicit_worker.py{sep}pomona/plugins/explicit_content/workersetup" in data
    assert f"pomona/default_rules.json{sep}pomona" in data and f"pomona/ui{sep}pomona/ui" in data
    for src in (d.split(sep)[0] for d in data):
        assert (ROOT / src).exists(), src
    # the frozen app finds them where the build puts them: beside pomona/plugins/explicit_content/workersetup's modules
    assert layout.LOCK.parent == layout.SCRIPTS[0].parent == Path(workersetup.__file__).parent


def test_the_package_data_ships_the_lock_for_a_source_install():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert (
        '"plugins/explicit_content/workersetup/worker-lock.txt"' in text
        and '"pomona.plugins", "pomona.plugins.*"' in text
    )


def test_the_selfcheck_fails_a_build_without_the_workers_files(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(layout, "LOCK", tmp_path / "none.txt")
    out = tmp_path / "selfcheck.txt"
    assert cli.main(["selfcheck", "--out", str(out)]) == 1
    assert "FAIL missing from the build: explicit: the worker's lock (none.txt)" in out.read_text(encoding="utf-8")


# ---- the Settings section ------------------------------------------------------------------------------------------


def _ui(*names):
    return "".join((UI / n).read_text(encoding="utf-8") for n in names)


def _own(*names):
    return "".join((OWN_UI / n).read_text(encoding="utf-8") for n in names)


def test_settings_has_the_set_up_button_and_its_states():
    xp = _own("explicit.js")
    assert '<button class="primary" id="xs-go">Set up audio scan</button>' in xp
    assert (
        'xsRemoving(s) ? "Removing…" : xsBusy(s) ? "Setting up…" : s.settings === "ours" ? "Set up again" '
        ': "Set up audio scan"'
    ) in xp
    assert "go.disabled = xsBusy(s);" in xp  # one setup at a time from the window too
    assert (
        'XS.s = await api("plugin/explicit/setup");' in xp and 'return xsSubmit(m, "plugin/explicit/setup", body,' in xp
    )
    assert "const j = await api(path, body);" in xp and "S.watching.add(j.id)" in xp  # Activity follows it
    # the four path fields and Test worker stay, for anyone who sets the worker up themselves
    for field in ("xp-py", "xp-script", "xp-models", "xp-ffmpeg", "xp-test"):
        assert f'"{field}"' in xp, field


def test_the_users_own_worker_is_switched_only_from_the_confirm_button():
    xp = _own("explicit.js")
    assert xp.count("body.replace = true") == 1 and "if (replace) body.replace = true;" in xp
    assert xp.count("xsStart(m, ") == 3  # its definition aside: the confirm's button and Set up again
    assert 'on("xs-yes", () => xsStart(m, s.settings === "theirs"));' in xp
    assert (
        'if (XS.s && XS.s.settings !== "ours") { XS.confirm = "setup"; xsRender(m); } else xsStart(m, false);'
    ) in xp
    assert "Settings switch to Pomona's own worker once it is ready; your own install stays as it is." in xp
    assert '"Keep mine" : "Not now"' in xp


def test_ffmpeg_and_python_help_come_from_the_server():
    xp = _own("explicit.js")
    assert (
        "winget install" not in xp and "s.ffmpeg_command" in xp and "python.org" not in xp.replace("s.python_url", "")
    )
    assert "navigator.clipboard.writeText(s.ffmpeg_command)" in xp
    assert 'id="xs-py"' in xp and "body.python = py.value.trim();" in xp


def test_the_window_follows_a_setup_job_and_says_how_it_ended():
    app_js, xp = _ui("app.js"), _own("explicit.js")
    assert "const fin = PLUGIN_UI.finished.find(f => f.kinds.has(full.kind));" in app_js  # jobFinished
    assert "jobFinished([XS_SETUP, XS_REMOVE], xsFinished);" in xp
    assert "The audio scan is set up and ready." in xp and "${what} stopped: ${xsPlain(j.error)}" in xp
    assert 'const what = j.kind === XS_REMOVE ? "Removing" : "Setup";' in xp
    # Activity's Cancel works on it as on the scans (pomona/activity.py offers it on every running plugin job), and it
    # never says "keep the iPod plugged in"
    assert 'j.state == "running" and "." in j.kind' in (Path(activity.__file__)).read_text(encoding="utf-8")
    assert 'const local = k => ["preview", "audit", "keep", "unzip"].includes(k) || String(k).includes(".")' in app_js
    assert "!local(j.kind)" in app_js


def test_the_not_set_up_note_points_at_the_button():
    from pomona.plugins.explicit_content.explicit import worker

    assert "press Set up audio scan in Settings" in worker.NOT_SET_UP


NEW = [
    *sorted(Path(workersetup.__file__).parent.glob("*")),
    ROOT / "pomona" / "plugins" / "explicit_content" / "setup.py",
    ROOT / "tools" / "lock_worker.py",
    OWN_UI / "explicit.js",
    *sorted(Path(__file__).parent.glob("*worker_setup*.py")),
    Path(__file__).parent / "helpers_workersetup.py",
]


@pytest.mark.parametrize("path", [p for p in NEW if p.suffix in (".py", ".txt", ".in", ".js")], ids=lambda p: p.name)
def test_no_em_or_en_dash_in_set_up_audio_scans_files(path):
    assert not re.search("[\u2013\u2014]", path.read_text(encoding="utf-8"))


def test_remove_is_offered_only_for_pomonas_folder_and_confirmed_with_its_size():
    xp = _own("explicit.js")
    assert '<button class="hidden" id="xs-rm">Remove</button>' in xp
    assert 'rm.classList.toggle("hidden", !s.made || xsBusy(s));' in xp  # never while a setup or removal runs
    assert 'XS.size = (await api("plugin/explicit/setup?size=1")).size_text; XS.confirm = "remove";' in xp
    assert "Remove the audio worker in <code>${esc(s.folder)}</code> (${esc(XS.size)})?" in xp
    assert ">Remove it</button>" in xp and ">Keep it</button>" in xp
    assert 'on("xs-rm-yes", () => xsRemove(m));' in xp and xp.count("xsRemove(m)") == 1
    assert 'xsSubmit(m, "plugin/explicit/remove_worker", {}, ' in xp
    assert 'const XS_SETUP = "explicit.setup", XS_REMOVE = "explicit.remove_worker";' in xp
    assert "The audio worker is removed." in xp


def test_the_models_terms_line_links_their_pages_in_the_browser():
    xp = _own("explicit.js")
    assert "are downloaded from their authors' Hugging Face pages and are covered by their authors' terms" in xp
    assert '<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">' in xp  # pywebview opens these outside
    assert '<p class="xs-own" id="xs-models"></p>' in xp and '$("#xs-models", m).innerHTML = xsModels(s);' in xp
    assert "${xsModels(s)}" in xp[xp.index("function xsConfirm") : xp.index("function xsMore")]  # in the confirm too
    assert "huggingface.co" not in xp and "s.models" in xp  # the pages come from the pins, by the server
    links = [a for a in re.findall(r"<a [^>]*>", xp) if 'href="#"' not in a]  # "#": the window's own links
    assert links and all('target="_blank" rel="noopener noreferrer"' in a for a in links), links


def test_the_view_lists_the_models_with_their_pages():
    from pomona.plugins.explicit_content.workersetup import models

    v = status.view({}, Seams(which=lambda n: None, environ={}))
    assert [m["repo"] for m in v["models"]] == [m.repo for m in models.PINS]
    assert all(m["url"] == f"https://huggingface.co/{m['repo']}" for m in v["models"])


def test_the_update_button_says_what_an_install_waits_for():
    app_js = _ui("app.js")
    assert '${u.waiting ? esc(u.waiting) : "as soon as the current sync is done"}' in app_js
    assert 'r.result.startsWith("waiting for") ? `Update ready: Pomona is ${r.result}, then it installs.`' in app_js
