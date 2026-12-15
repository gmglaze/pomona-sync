"""Plugin API 2, jobs (base.JobKind, runtime.Host.queue, jobs.Manager): a lane of a plugin's own, kinds the window
and the inbox may start (offered, with their paths checked), older names (aliases), Activity's title and first song
count, an update that waits, queueing from a route or a job but never from an unattended hook, and a feature of the app
made a plugin (part_of_pomona). Offline, with small plugins of the tests' own."""

import json
import threading
import time
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import app as app_module
from pomona import config, inbox, jobs, server
from pomona.plugins import REGISTRY, JobKind, Plugin, Proposal, Step, base, registry

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

GATES: dict[str, threading.Event] = {}
SEEN: list[tuple[str, str, float, float]] = []  # (kind, thread, started, ended)


def _held(name):
    def run(ctx):
        start = time.time()
        GATES.setdefault(name, threading.Event()).wait(5)
        SEEN.append((name, threading.current_thread().name, start, time.time()))
        return {"ran": name}

    return run


def _queue_quick(ctx):
    return {"queued": ctx.queue("quick", {"from": "long"})["id"]}


def _folder(p):
    return [p.get("folder")]


class Lanes(Plugin):
    id = "lanes"
    name = "Lanes"
    description = "Jobs with a lane of their own (a plugin for tests)."
    jobs = (
        JobKind(
            "long",
            "Long look",
            _held("long"),
            lane="audio",
            offered=True,
            paths=_folder,
            describe=lambda p: f"Look at {Path(str(p['folder'])).name}",
            songs=lambda p: len(p.get("files") or []),
            blocks_update="the long look",
            aliases=("lanes_long",),
        ),
        JobKind("quick", "Quick", _held("quick"), lane="audio"),
        JobKind("chain", "Chain", _queue_quick),
        JobKind("plain", "Plain", _held("plain")),
    )
    watch_every = 30.0

    def watch(self, host):
        host.queue("quick", {})  # refused: what it finds on its own waits for Go
        return []


class Other(Plugin):
    id = "other"
    name = "Other"
    description = "Another plugin's jobs (for tests)."
    jobs = (JobKind("do", "Do", _held("other")),)


def _boom(ctx):
    raise RuntimeError("a mistake in the feature")


class Feature(Plugin):
    id = "feature"
    name = "Feature"
    description = "A feature of the app made a plugin (for tests)."
    jobs = (JobKind("boom", "Boom", _boom), JobKind("fine", "Fine", lambda ctx: {"ok": True}))
    part_of_pomona = True


@pytest.fixture
def lanes(places):
    GATES.clear()
    SEEN.clear()
    plugins = [REGISTRY.register(Lanes()), REGISTRY.register(Other()), REGISTRY.register(Feature())]
    config.save_settings({"plugins": {p.id: {"enabled": True} for p in plugins}})
    yield places
    for g in GATES.values():
        g.set()
    for p in plugins:
        REGISTRY.unregister(p.id)


def _app():
    return server.App(fake=True, watch=False)


def _until(cond, timeout=5.0):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.02)
    assert cond()


def _job(kind, params=None):
    return jobs.Job(kind, kind, params or {}, device=False)


# ---- lanes --------------------------------------------------------------------------------------------------------
def test_a_lane_runs_its_jobs_one_at_a_time_on_a_thread_of_its_own_beside_other_plugins_jobs(lanes):
    app = _app()
    long = app.jobs.submit(_job("lanes.long", {"folder": "x"}))
    quick = app.jobs.submit(_job("lanes.quick"))
    other = app.jobs.submit(_job("other.do"))
    _until(lambda: long.state == "running")
    GATES.setdefault("other", threading.Event()).set()
    wait(other)  # another plugin's job didn't wait for the lane
    assert other.state == "done" and long.state == "running" and quick.state == "queued"  # the lane: one at a time
    GATES.setdefault("long", threading.Event()).set()
    GATES.setdefault("quick", threading.Event()).set()
    wait(long), wait(quick)
    threads = {k: t for k, t, *_ in SEEN}
    assert threads["long"] == threads["quick"] and threads["long"].startswith("plugin-lanes.audio")
    assert threads["other"].startswith("plugin_")  # the plugins' shared thread
    started = {k: s for k, _t, s, _e in SEEN}
    ended = {k: e for k, _t, _s, e in SEEN}
    assert started["quick"] >= ended["long"]


def test_a_kind_without_a_lane_keeps_the_plugins_shared_thread(lanes):
    app = _app()
    GATES.setdefault("plain", threading.Event()).set()
    wait(app.jobs.submit(_job("lanes.plain")))
    assert not SEEN[0][1].startswith("plugin-lanes")


def test_a_running_job_in_a_lane_can_be_cancelled(lanes):
    app = _app()
    long = app.jobs.submit(_job("lanes.long", {"folder": "x"}))
    _until(lambda: long.state == "running")
    assert app.jobs.cancel(long.id) is True and long.cancelled


# ---- aliases ------------------------------------------------------------------------------------------------------
def test_an_older_name_is_the_kind_wherever_a_job_is_made(lanes):
    assert jobs.Job("lanes_long", "x", {}, device=False).kind == "lanes.long"
    assert jobs.canonical("lanes_long") == "lanes.long" and jobs.canonical("send") == "send"
    assert jobs.canonical("nobody_knows") == "nobody_knows"
    assert jobs.plugin_kind("lanes_long")[1].name == "long" and jobs.plugin_kind("lanes.nothing") is None


class _Clash(Plugin):
    id = "clash"
    name = "Clash"
    description = "Names another kind (for tests)."


@pytest.mark.parametrize("alias", ["send", "preview", "lanes_long"])
def test_an_alias_may_not_name_another_kind(lanes, alias):
    cls = type("C", (_Clash,), {"jobs": (JobKind("x", "X", _boom, aliases=(alias,)),)})
    with pytest.raises(ValueError, match="names another kind"):
        REGISTRY.register(cls())
    assert REGISTRY.get("clash") is None


def test_a_plugin_from_a_folder_may_not_use_aliases_or_be_part_of_pomona(lanes):
    with_alias = type("C", (_Clash,), {"jobs": (JobKind("x", "X", _boom, aliases=("clash_x",)),)})
    with pytest.raises(ValueError, match="only Pomona's own plugins"):
        REGISTRY.register(with_alias(), source="C:/plugins/clash")
    part = type("C", (_Clash,), {"part_of_pomona": True})
    with pytest.raises(ValueError, match="only Pomona's own plugins"):
        REGISTRY.register(part(), source="C:/plugins/clash")
    assert REGISTRY.get("clash") is None


@pytest.mark.parametrize(
    "kind, why",
    [
        (JobKind("x", "X", _boom, lane="Not A Lane"), "lane"),
        (JobKind("x", "X", _boom, offered=True), "name the paths"),
        (JobKind("x", "X", _boom, aliases=("Bad Name",)), "aliases"),
        (JobKind("x", "X", _boom, songs=3), "songs must be a function"),  # type: ignore[arg-type]
        (JobKind("x", "X", _boom, blocks_update="x" * 400), "blocks_update"),
    ],
)
def test_a_kind_that_doesnt_describe_itself_properly_is_refused(kind, why):
    cls = type("C", (_Clash,), {"jobs": (kind,)})
    with pytest.raises(ValueError, match=why):
        base.check_plugin(cls)


# ---- Activity: the title and the first count ---------------------------------------------------------------------
def test_the_kind_gives_the_title_and_the_first_song_count(lanes, tmp_path):
    music, _ = lanes
    app = _app()
    view = app.plugins.start("lanes_long", {"kind": "lanes_long", "folder": str(music / "new"), "files": ["a", "b"]})
    assert view["kind"] == "lanes.long" and view["title"] == "Look at new" and view["tracks"] == 2
    j = app.jobs.get_job(view["id"])
    assert j.params == {"folder": str(music / "new"), "files": ["a", "b"]}  # "kind" is the request's, not a param


def test_a_count_that_fails_is_no_count():
    assert jobs.model._plugin_songs(lambda p: 1 / 0, {}) == 0
    assert jobs.model._plugin_songs(lambda p: "3", {}) == 0 and jobs.model._plugin_songs(lambda p: -1, {}) == 0


# ---- offered: the window and the inbox ---------------------------------------------------------------------------
def _post(port, token, path, body):
    import urllib.error
    import urllib.request

    r = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        headers={"X-Token": token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture
def served(lanes):
    app = _app()
    httpd = server.serve(app, 0)
    yield app, httpd.server_address[1], lanes[0]
    httpd.shutdown()
    httpd.server_close()


def test_the_window_starts_an_offered_kind_with_its_paths_checked(served, tmp_path):
    app, port, music = served
    code, view = _post(port, app.token, "/api/plugin_job", {"kind": "lanes.long", "folder": str(music / "new")})
    assert code == 200 and view["kind"] == "lanes.long" and view["title"] == "Look at new"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    code, _ = _post(port, app.token, "/api/plugin_job", {"kind": "lanes.long", "folder": str(outside)})
    assert code == 403 and "elsewhere" not in str(app.jobs.list_jobs()[-1].params)


@pytest.mark.parametrize(
    "kind, why",
    [("lanes.quick", "can be started this way"), ("send", "can be started this way"), (None, "this way")],
)
def test_the_window_may_start_only_an_offered_kind(served, kind, why):
    app, port, music = served
    code, body = _post(port, app.token, "/api/plugin_job", {"kind": kind, "folder": str(music / "new")})
    assert code == 400 and why in body["error"]
    assert app.jobs.list_jobs() == []


def test_an_offered_kind_of_a_plugin_switched_off_is_refused(served):
    app, port, music = served
    config.save_settings({"plugins": {"lanes": {"enabled": False}}})
    code, body = _post(port, app.token, "/api/plugin_job", {"kind": "lanes_long", "folder": str(music / "new")})
    assert code == 400 and "switched off" in body["error"] and app.jobs.list_jobs() == []


def test_the_window_needs_the_token_for_a_plugin_job(served):
    app, port, music = served
    code, _ = _post(port, "wrong", "/api/plugin_job", {"kind": "lanes.long", "folder": str(music / "new")})
    assert code == 403 and app.jobs.list_jobs() == []


@pytest.fixture
def box(lanes, monkeypatch):
    app = _app()
    config.save_settings({"automation_inbox": True})
    return app, inbox.Inbox(app), lanes[0]


def _drop(app, kind, body, rid="r1"):
    folder, _ = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    req = {"token": app.token, "id": rid, "kind": kind, "body": body, "created": time.time()}
    (folder / f"{rid}.json").write_text(json.dumps(req), encoding="utf-8")


def _answer(rid="r1"):
    return json.loads((inbox.folders()[1] / f"{rid}.json").read_text(encoding="utf-8"))


def test_the_inbox_starts_an_offered_kind_by_its_older_name(box):
    app, ib, music = box
    _drop(app, "lanes_long", {"folder": str(music / "new")})
    ib.poll_once()
    a = _answer()
    assert a["state"] == "accepted" and a["job"]["kind"] == "lanes.long" and a["job"]["title"].endswith("(automation)")


@pytest.mark.parametrize("kind", ["lanes.quick", "lanes_long"])
def test_the_inbox_refuses_a_kind_not_offered_or_of_a_plugin_switched_off(box, kind, tmp_path):
    app, ib, music = box
    config.save_settings({"plugins": {"lanes": {"enabled": kind == "lanes.quick"}}})
    _drop(app, kind, {"folder": str(music / "new")})
    ib.poll_once()
    a = _answer()
    assert a["state"] == "refused" and app.jobs.list_jobs() == []


def test_the_inbox_checks_an_offered_kinds_paths(box, tmp_path):
    app, ib, _songs = box
    _drop(app, "lanes.long", {"folder": str(tmp_path)})
    ib.poll_once()
    assert _answer()["state"] == "refused" and app.jobs.list_jobs() == []


# ---- Host.queue ---------------------------------------------------------------------------------------------------
def test_a_plugin_queues_its_own_job_for_the_owner_and_from_its_job_but_never_on_its_own(lanes):
    app = _app()
    p = REGISTRY.get("lanes")
    assert app.plugins.look("lanes") == 0
    assert "waits for Go" in app.plugins._problems["lanes"]  # watch's queue was refused, and shown
    with pytest.raises(ValueError, match="waits for Go"):
        app.plugins.host(p).queue("quick", {})
    view = app.plugins.host(p, owner=True).queue("plain", {"n": 1}, title="Plain for the owner")
    assert view["kind"] == "lanes.plain" and view["title"] == "Plain for the owner"
    GATES.setdefault("plain", threading.Event()).set()
    GATES.setdefault("quick", threading.Event()).set()
    chain = wait(app.jobs.submit(_job("lanes.chain")))
    assert chain.state == "done"
    queued = app.jobs.get_job(chain.result["queued"])
    assert queued.kind == "lanes.quick" and queued.title == "Lanes: Quick" and queued.params == {"from": "long"}


@pytest.mark.parametrize(
    "kind, params, why",
    [("nothing", {}, "no kind of job"), ("plain", {"x": object()}, "must be JSON"), ("plain", [1], "an object")],
)
def test_a_queue_that_cant_be_made_is_refused(lanes, kind, params, why):
    app = _app()
    with pytest.raises(ValueError, match=why):
        app.plugins.host(REGISTRY.get("lanes"), owner=True).queue(kind, params)


def test_a_plugin_switched_off_queues_nothing(lanes):
    app = _app()
    config.save_settings({"plugins": {"lanes": {"enabled": False}}})
    with pytest.raises(ValueError, match="switched off"):
        app.plugins.host(REGISTRY.get("lanes"), owner=True).queue("plain", {})


# ---- an update waits ----------------------------------------------------------------------------------------------
def test_an_update_waits_while_a_kind_that_says_so_is_queued_or_running(lanes):
    app = _app()
    assert app_module._update_waits_for(app) == ""
    long = app.jobs.submit(_job("lanes.long", {"folder": "x"}))
    assert app_module._update_waits_for(app) == "the long look"
    GATES.setdefault("long", threading.Event()).set()
    wait(long)
    assert app_module._update_waits_for(app) == ""


# ---- a feature of the app made a plugin ---------------------------------------------------------------------------
def test_a_feature_of_the_app_fails_its_job_only_and_stays_on(lanes):
    app = _app()
    j = wait(app.jobs.submit(_job("feature.boom")))
    assert j.state == "failed" and "a mistake in the feature" in j.error
    assert REGISTRY.off("feature") == "" and [p.id for p, _c in registry.enabled()] == ["lanes", "other", "feature"]


def test_a_feature_of_the_app_runs_its_jobs_on_a_manager_made_without_the_app(lanes):
    m = jobs.Manager(fake_device=True)
    assert m.run_now(_job("feature.fine")).result == {"ok": True} and m.plugins is not None


def test_another_plugins_job_still_needs_the_app(lanes):
    j = jobs.Manager(fake_device=True).run_now(_job("other.do"))
    assert j.state == "failed" and "unknown job kind" in j.error


def test_a_proposal_of_a_kind_with_a_lane_runs_in_the_lane(lanes):
    app = _app()
    p = REGISTRY.get("lanes")
    prop = Proposal(key="k", title="t", summary="s", steps=[Step("note", "x")], kind="quick", params={})
    stored, _new = app.plugins.propose(p, prop)
    GATES.setdefault("quick", threading.Event()).set()
    app.plugins.go("lanes", stored.id)
    wait(app.jobs.get_job(stored.jobs[0]["id"]))
    assert SEEN[-1][1].startswith("plugin-lanes.audio")
