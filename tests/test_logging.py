"""Logging (WP14): one logger per module under "pomona", every swallowed exception logged or caught by its type,
the app version in each job's report, and no token in any log line."""

import ast
import asyncio
import http.client
import importlib
import io
import json
import logging
import pkgutil
import re
import sys
import threading
import time
import tomllib
import types
import urllib.error
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TXXX

import pomona
from conftest import make_track
from helpers_logic import ape
from pomona import app as appmod
from pomona import cli, config, inbox, jobs, library, server, updater
from pomona.core import albumcheck, atcsync, cover, tagclean
from pomona.jobs import kinds, pipeline
from sim.media import song_frames

ROOT = Path(__file__).resolve().parent.parent
# Importing pomona.__main__ would run the command line.
MODULES = sorted(m.name for m in pkgutil.walk_packages(pomona.__path__, "pomona.") if m.name != "pomona.__main__")


def test_each_module_logs_to_its_own_logger_under_pomona():
    """app.log keeps everything: a module's logger has no handler or level of its own, so its records go up through
    "pomona" to the root logger's file handler, with the module's name in the line."""
    seen = []
    for name in MODULES:
        mod = importlib.import_module(name)
        for attr in ("log", "logger"):
            lg = getattr(mod, attr, None)
            if isinstance(lg, logging.Logger):
                seen.append(name)
                assert lg.name == name, f"{name}.{attr} is {lg.name!r}; use logging.getLogger(__name__)"
                assert lg.handlers == [] and lg.level == logging.NOTSET and lg.propagate, name
    assert {"pomona.server", "pomona.jobs.manager", "pomona.updater"} <= set(seen)
    top = logging.getLogger("pomona")
    assert top.handlers == [] and top.propagate


def test_app_log_starts_with_the_version_and_takes_every_module(monkeypatch, caplog):
    from logging.handlers import RotatingFileHandler

    root = logging.getLogger()
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # _setup_logging replaces both; put them back after
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(root, "handlers", [h for h in root.handlers if not isinstance(h, RotatingFileHandler)])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(logging.getLogger("pywebview"), "handlers", [])
    with caplog.at_level(logging.INFO):
        appmod._setup_logging()
        logging.getLogger("pomona.jobs.manager").warning("a line from a module")
    [h] = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
    h.close()
    lines = (config.DATA / "app.log").read_text(encoding="utf-8").splitlines()
    assert f" INFO pomona.app Pomona {updater.current_version()}, from source, Python " in lines[0]
    assert lines[1].endswith(" WARNING pomona.jobs.manager a line from a module")


# ---- swallowed errors in the engine: each caught by its type or for a stated reason, logged, and the work goes on ----


def test_an_advisory_without_a_value_is_no_advisory(caplog):
    t = ID3()
    t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text=[]))
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert tagclean.advisory(t) is None
    assert "ITUNESADVISORY ignored: IndexError" in caplog.text


def test_a_damaged_ape_block_is_logged_and_the_copy_still_made(tmp_path, caplog):
    src = tmp_path / "Album One"
    p = make_track(
        src, "01 First Song.mp3", song_frames("First Song", "Example Artist", "Album One", "Example Artist", 1)
    )
    with open(p, "ab") as f:
        f.write(ape(items=b"\xff\x00\x00\x00\x00\x00\x00\x00Title\x00Hello"))  # an item longer than the block
    with caplog.at_level(logging.WARNING, logger="pomona"):
        rep = tagclean.clean_album(src, tmp_path / "out")
    assert [t["out_file"] for t in rep["tracks"]] == ["01 First Song.mp3"] and (
        tmp_path / "out" / "01 First Song.mp3"
    ).exists()
    assert "01 First Song.mp3: the APEv2 block could not be removed: APEBadItemError" in caplog.text


def test_no_ape_block_is_the_usual_case_and_says_nothing(tmp_path, caplog):
    src = tmp_path / "Album One"
    make_track(src, "01 First Song.mp3", song_frames("First Song", "Example Artist", "Album One", "Example Artist", 1))
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        tagclean.clean_album(src, tmp_path / "out")
    assert "APEv2" not in caplog.text


def test_bytes_without_a_tag_have_no_cover(caplog):
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert cover.front_cover(b"not an mp3 at all") is None
    assert "no readable ID3 tag, so no cover" in caplog.text


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("no network"), http.client.IncompleteRead(b"half"), ValueError("unknown url type")],
)
def test_a_cover_that_cannot_be_fetched_is_a_note_whatever_the_fetch_raised(error, caplog):
    def urlopen(req, timeout=None):
        raise error

    f = {"notes": []}
    cat = {"collection": {"name": "Album One", "artwork600": "https://example.com/art/1/600x600bb.jpg"}}
    with caplog.at_level(logging.DEBUG, logger="pomona"), pytest.MonkeyPatch.context() as mp:
        mp.setattr(albumcheck.urllib.request, "urlopen", urlopen)
        albumcheck._fetch_missing_cover(cat, [{"has_cover": False}], {}, f, log=lambda m: None)
    assert "cover_jpeg" not in f and f["notes"][0].startswith("no cover in the files, and Apple's cover could not be")
    assert "Apple's cover for 'Album One' could not be fetched" in caplog.text


def test_a_staging_folder_that_cannot_be_listed_counts_as_not_empty(caplog):
    class Afc:
        async def listdir(self, path):
            raise ConnectionError("the iPod was unplugged")

    s = atcsync.AtcSession(
        None, Afc(), library_id="L", anchor="1", keep_anchor="1", host_name="h", host_version="v", log=lambda m: None
    )
    with caplog.at_level(logging.WARNING, logger="pomona"):
        assert asyncio.run(s.staging_empty()) is False
    assert "could not list the iPod's staging folder: ConnectionError: the iPod was unplugged" in caplog.text


def test_closing_the_sync_service_on_the_way_out_never_raises(caplog):
    class Svc:
        async def close(self):
            raise ConnectionResetError("gone")

    s = atcsync.AtcSession(
        None, None, library_id="L", anchor="1", keep_anchor="1", host_name="h", host_version="v", log=lambda m: None
    )
    s.svc = Svc()
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        asyncio.run(s.__aexit__(None, None, None))
    assert "closing the iPod's sync service: ConnectionResetError: gone" in caplog.text


# ---- the jobs ------------------------------------------------------------------------------------------------------


def _report(job):
    return json.loads((config.REPORTS / f"{job.kind}_{job.uid}.json").read_text(encoding="utf-8"))


def test_a_job_report_records_the_version_that_ran_it(tmp_path):
    (tmp_path / "Album One").mkdir()
    j = jobs.Manager().run_now(jobs.Job("audit", "Check", {"folder": str(tmp_path / "Album One")}, device=False))
    rep = _report(j)
    assert rep["app_version"] == updater.current_version() and rep["app_version"].startswith(pomona.__version__)
    assert {k: v for k, v in rep.items() if k != "app_version"} == json.loads(json.dumps(j.view(full=True)))
    assert "app_version" not in j.view(full=True)  # the API's view of the job doesn't change


def test_a_failed_job_report_records_the_version_too(monkeypatch, caplog):
    monkeypatch.setattr(updater, "current_version", lambda: "9.9.9-rc.1")
    j = jobs.Job("audit", "Check", {"folder": "/no/such/folder"}, device=False)
    with caplog.at_level(logging.INFO, logger="pomona"):
        jobs.Manager().run_now(j)
    assert j.state == "failed" and _report(j)["app_version"] == "9.9.9-rc.1"
    assert f"job {j.uid} (audit) stopped: SyncError: not a folder" in caplog.text  # app.log has it too
    assert "Traceback" not in caplog.text  # a SyncError is a stop the job explains, not a crash


def test_an_unexpected_job_error_goes_to_the_log_with_its_traceback(monkeypatch, caplog):
    def boom(manager, job):
        raise KeyError("folder")

    monkeypatch.setitem(kinds.LOCAL, "audit", boom)
    j = jobs.Job("audit", "Check", {}, device=False)
    with caplog.at_level(logging.INFO, logger="pomona"):
        jobs.Manager().run_now(j)
    assert j.state == "failed" and j.error == "KeyError: 'folder'" and j.log[-1].endswith("STOPPED: KeyError: 'folder'")
    assert "Traceback" in caplog.text and "boom" in caplog.text


def test_no_tasklist_means_itunes_is_not_open(monkeypatch, caplog):
    def run(*a, **k):
        raise FileNotFoundError("tasklist")

    monkeypatch.setattr(jobs, "IS_WINDOWS", True)
    monkeypatch.setattr(jobs.subprocess, "run", run)
    monkeypatch.setitem(jobs._itunes, "at", 0.0)
    with caplog.at_level(logging.WARNING, logger="pomona"):
        assert jobs.itunes_running() is False
    assert "could not ask Windows whether iTunes is open: tasklist" in caplog.text


@pytest.mark.parametrize(
    "kind, params",
    [("send", {}), ("send", {"files": 3}), ("remove", ["not", "a", "dict"]), ("preview", {"folder": None})],
)
def test_params_of_another_shape_get_no_first_song_count(kind, params, caplog):
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert jobs._songs_in(kind, params) == 0
    assert f"no first song count for a {kind} job" in caplog.text


def test_a_single_whose_cover_cannot_be_fetched_keeps_none_and_says_why(monkeypatch, caplog):
    from pomona.jobs.kinds import fix_covers

    def fetch(url):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(fix_covers, "_fetch", fetch)
    hit = {"artwork600": "https://example.com/600x600bb.jpg", "album": "First Song - Single"}
    monkeypatch.setattr(fix_covers.catalog, "lookup_tracks", lambda one, cache: {"tracks": {1: hit}})
    fc = fix_covers.FixCovers(None, jobs.Job("fix_covers", "Covers", {}))
    fc.found, fc.why = {}, {}
    with caplog.at_level(logging.WARNING, logger="pomona"):
        asyncio.run(
            fc._single_cover({"sync_id": "7", "title": "First Song", "artist": "Example Artist", "total_time_ms": 1500})
        )
    assert fc.found == {} and fc.why == {}
    assert "could not fetch Apple's cover for 'First Song': URLError" in caplog.text


# ---- the app around the engine -------------------------------------------------------------------------------------


@pytest.fixture
def settings_problem(monkeypatch):
    monkeypatch.setitem(config._settings_problem, "msg", None)


def _defaults():
    """DEFAULTS and the settings Pomona's own plugins keep at the top of settings.json (Explicit content's five)."""
    from pomona.plugins import registry

    return {**config.DEFAULTS, **registry.stored_defaults()}


@pytest.mark.explicit_off  # nothing stored at all
@pytest.mark.auto_import_off
def test_no_settings_file_is_the_defaults_and_no_problem(settings_problem, caplog):
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert config.settings() == _defaults()
    assert caplog.text == ""


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", "null", "\udcff"])
def test_an_unreadable_settings_file_is_the_defaults_and_logged_once(text, settings_problem, caplog):
    config.SETTINGS.write_text(text, encoding="utf-8", errors="surrogateescape")
    with caplog.at_level(logging.WARNING, logger="pomona"):
        assert config.settings() == _defaults() and config.settings() == _defaults()
    assert [r.getMessage().split(" (")[0] for r in caplog.records] == ["settings.json can't be read"]
    config.SETTINGS.write_text('{"theme": "forest"}', encoding="utf-8")
    assert config.settings()["theme"] == "forest" and config._settings_problem["msg"] is None


@pytest.mark.parametrize("port_file", [None, "{not json", "[1]", '{"port": 1}', '{"port": "x", "token": "t"}'])
def test_a_launch_with_no_window_to_hand_over_to_opens_its_own(port_file, caplog):
    if port_file is not None:
        (config.DATA / "app.port").write_text(port_file, encoding="utf-8")
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert appmod._running_instance() is None
    assert "no running window to hand over to" in caplog.text


def test_the_exit_goes_ahead_whatever_saving_the_queue_raised(monkeypatch, caplog):
    exits = []
    monkeypatch.setattr(appmod.os, "_exit", exits.append)
    monkeypatch.setattr(appmod.logging, "shutdown", lambda: None)

    def save():
        raise TypeError("a job's params can't be written")

    app = types.SimpleNamespace(jobs=types.SimpleNamespace(_save_queue=save))
    with caplog.at_level(logging.WARNING, logger="pomona"):
        appmod._save_and_exit(app, "closing for a test")
    assert exits == [0] and "could not save the job queue on the way out: a job's params" in caplog.text


@pytest.mark.parametrize("value", ["soon", 10**30, [1]])
def test_a_date_the_ipod_stores_oddly_is_none(value, caplog):
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert library._iso(value) is None
    assert "unreadable date" in caplog.text


def test_an_inbox_request_whose_file_cannot_be_removed_still_runs_once(api, monkeypatch, caplog):
    app, _port, _req = api
    config.save_settings({"automation_inbox": True})
    box = inbox.Inbox(app)
    folder, outbox = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    req = {"token": app.token, "id": "r1", "kind": "status", "body": {}, "created": time.time()}
    (folder / "r1.json").write_text(json.dumps(req), encoding="utf-8")
    real_unlink = Path.unlink

    def unlink(self, *a, **k):
        if self.name.endswith(".reading"):
            raise PermissionError("in use by another program")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level(logging.WARNING, logger="pomona"):
        assert box.poll_once() == 1 and box.poll_once() == 0  # the leftover .reading file is never read again
    assert json.loads((outbox / "r1.json").read_text(encoding="utf-8"))["state"] == "done"
    assert "automation inbox: could not remove r1.json.reading: in use by another program" in caplog.text


def test_an_unreachable_device_service_is_shown_and_logged(monkeypatch, caplog):
    from pymobiledevice3 import usbmux

    async def refuse(*a, **k):
        raise ConnectionRefusedError("no device service")

    monkeypatch.setattr(usbmux, "list_devices", refuse)
    m = jobs.Manager()
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        d = m.poll_device()
        assert m.light_check("00008030-000000000000TEST") is False
    assert d["connected"] is False and d["error"] == "Apple's device service isn't reachable (ConnectionRefusedError)"
    assert "device poll: ConnectionRefusedError: no device service" in caplog.text
    assert "light check skipped: ConnectionRefusedError" in caplog.text


def test_an_ipod_that_cannot_say_its_free_space_shows_none(caplog):
    class Afc:
        async def get_device_info(self):
            raise ConnectionAbortedError("gone")

    with caplog.at_level(logging.INFO, logger="pomona"):
        assert asyncio.run(pipeline.space(types.SimpleNamespace(afc=Afc()))) == {}
    assert "the iPod's free space is unknown: ConnectionAbortedError: gone" in caplog.text


def test_a_title_bar_that_cannot_be_recoloured_still_saves_the_theme(api, caplog):
    app, _port, req = api

    def recolour(theme):
        raise OSError("no window")

    app.on_theme = recolour
    body = json.dumps({"settings": {"theme": "forest"}}).encode()
    with caplog.at_level(logging.WARNING, logger="pomona"):
        code = req("/api/settings", data=body, headers={"X-Token": app.token, "Content-Type": "application/json"})[0]
    assert code == 200 and config.settings()["theme"] == "forest"
    assert "title bar not recoloured: OSError: no window" in caplog.text


class _Answer(io.BytesIO):
    def __init__(self, body):
        super().__init__(body)
        self.headers = {"ETag": '"e1"'}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_a_saved_release_list_that_cannot_be_read_is_fetched_whole(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(updater, "DIR", tmp_path / "updates")
    (tmp_path / "updates").mkdir()
    (tmp_path / "updates" / "releases.json").write_text('{"etag": "half', encoding="utf-8")
    sent = []

    def urlopen(req, timeout=None):
        sent.append(dict(req.header_items()))
        return _Answer(b'[{"tag_name": "v1.0.0"}]')

    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert updater.Updater()._releases() == [{"tag_name": "v1.0.0"}]
    assert "If-none-match" not in sent[0] and "the saved release list can't be read" in caplog.text


def test_the_selfcheck_lists_a_module_that_fails_to_import_whatever_it_raises(monkeypatch, capsys):
    real = importlib.import_module

    def import_module(name, *a):
        if name == "PIL.Image":
            raise OSError("a library it needs is missing")
        return real(name, *a)

    monkeypatch.setattr(importlib, "import_module", import_module)
    assert cli.main(["selfcheck"]) == 1
    assert "FAIL PIL.Image: OSError: a library it needs is missing" in capsys.readouterr().out


# ---- no token in any log line ----------------------------------------------------------------------------------------

LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log"}
SECRET = re.compile(r"token|secret|password|passphrase|private|signing", re.I)


def secrets_logged(source: str) -> list:
    """(line, name) for every name in a log call's arguments that could hold a secret: the API token, a GitHub token,
    a signing key. Literal text is left alone ("wrong or old token" names no token)."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LOG_METHODS
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in ("log", "logger", "logging")
        ):
            continue
        for arg in [*node.args, *(k.value for k in node.keywords)]:
            for n in ast.walk(arg):
                name = (
                    n.id
                    if isinstance(n, ast.Name)
                    else n.attr
                    if isinstance(n, ast.Attribute)
                    else n.slice.value
                    if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
                    else None
                )
                if isinstance(name, str) and SECRET.search(name):
                    found.append((node.lineno, name))
    return found


def test_the_secret_check_finds_a_token_in_a_log_call():
    src = 'log.info("serving %s", url)\nlog.info("t=%s", app.token)\nlogger.debug(f"{info[\'token\']}")\n'
    assert secrets_logged(src) == [(2, "token"), (3, "token")]
    assert secrets_logged('log.warning("wrong or old token: %s", rid)') == []


def test_no_log_call_in_pomona_formats_a_token_or_a_key():
    root = Path(pomona.__file__).parent
    found = {
        f"{p.relative_to(root.parent).as_posix()}:{line} {name}"
        for p in root.rglob("*.py")
        for line, name in secrets_logged(p.read_text(encoding="utf-8"))
    }
    assert found == set()


class _SlowClock:
    """time.time() two seconds on at every call, so every request counts as slow and logs its path."""

    def __init__(self):
        self.now = time.time()

    def time(self):
        self.now += 2
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def test_the_api_and_the_inbox_never_log_the_token(api, monkeypatch, caplog):
    app, _port, req = api
    known, wrong = "known-test-token-5f1e0c9a7b3d", "wrong-test-token-0a9b8c7d6e5f"
    app.token = known
    monkeypatch.setattr(server, "time", _SlowClock())
    caplog.set_level(logging.DEBUG)
    ok = {"X-Token": known, "Content-Type": "application/json"}
    assert req("/api/status", headers=ok)[0] == 200
    assert req("/api/status", headers={"X-Token": wrong})[0] == 403
    assert req(f"/api/art/none?t={known}&s=big")[0] == 500  # a route that fails, with the token in the query
    assert req("/api/settings", data=json.dumps({"settings": {"theme": 5}}).encode(), headers=ok)[0] == 400
    config.save_settings({"automation_inbox": True})
    folder, outbox = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    for rid, token in (("right", known), ("wrong", wrong)):
        r = {"token": token, "id": rid, "kind": "status", "body": {}, "created": time.time()}
        (folder / f"{rid}.json").write_text(json.dumps(r), encoding="utf-8")
    assert inbox.Inbox(app).poll_once() == 2
    assert json.loads((outbox / "wrong.json").read_text(encoding="utf-8"))["state"] == "refused"
    text = caplog.text
    assert "slow request GET /api/art/none" in text and "GET /api/art/none failed" in text  # the lines are there
    assert "POST /api/settings answered 400" in text and "request wrong refused" in text
    assert known not in text and wrong not in text


# ---- the rules stay on, and every catch-all left says why ---------------------------------------------------------

BROAD = {"Exception", "BaseException"}
REASON = re.compile(r"#\s*(noqa: BLE001 - |broad on purpose: )\w")


def _app_sources():
    root = Path(pomona.__file__).parent
    return [(p.relative_to(root.parent).as_posix(), p.read_text(encoding="utf-8")) for p in sorted(root.rglob("*.py"))]


def _catches_everything(handler) -> bool:
    t = handler.type
    names = t.elts if isinstance(t, ast.Tuple) else [t]
    return t is None or any(isinstance(n, ast.Name) and n.id in BROAD for n in names)


def test_the_exception_rules_are_on_and_excuse_no_file():
    lint = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]["lint"]
    assert {"BLE001", "S110", "SIM"} <= set(lint["select"])
    assert not {"BLE", "BLE001", "S110", "SIM", "SIM105"} & set(lint.get("ignore", []) + lint.get("external", []))
    excused = {
        f: rules for f, rules in lint.get("per-file-ignores", {}).items() if {"BLE001", "S110", "SIM105"} & set(rules)
    }
    assert excused == {}, excused  # a catch-all that must stay says why on its own line instead


def test_every_catch_all_left_in_the_app_says_why():
    """A handler that catches everything and doesn't raise again carries its reason on the except line."""
    unexplained = []
    for name, src in _app_sources():
        lines = src.splitlines()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.ExceptHandler) and _catches_everything(node):
                raises = any(isinstance(n, ast.Raise) for stmt in node.body for n in ast.walk(stmt))
                if not raises and not REASON.search(lines[node.lineno - 1]):
                    unexplained.append(f"{name}:{node.lineno}")
    assert unexplained == []


def test_nothing_in_the_app_suppresses_every_exception():
    """contextlib.suppress(Exception) would get past both BLE001 and S110."""
    found = [
        f"{name}:{node.lineno}"
        for name, src in _app_sources()
        for node in ast.walk(ast.parse(src))
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) == "suppress"
        and any(isinstance(a, ast.Name) and a.id in BROAD for a in node.args)
    ]
    assert found == []
