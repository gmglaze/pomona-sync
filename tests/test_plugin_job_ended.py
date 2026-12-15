"""Plugin API 3 (1.12.0): the job_ended hook (base.Plugin.job_ended, runtime.Runtime.job_ended, Manager._ended) and
the "lines" setting. Every job that ends (done, failed, cancelled; the app's own kinds and the plugins') is handed,
once, to each plugin switched on that listens, on the runtime's own thread, as a frozen copy (JobEnded). A hook's
failure is its plugin's problem and never touches the job; the plans it returns are kept as its watch's. A plugin
folder that uses API 3 says "api": 3. Offline, with small plugins of the tests' own."""

import threading
import time
from types import MappingProxyType

import pytest

from helpers_plugins import wait
from pomona import config, jobs, server
from pomona.plugins import REGISTRY, JobEnded, JobKind, Plugin, Proposal, Setting, Step, base
from test_plugin_api2_window import _folder, _trust, clean_imports  # noqa: F401 - clean_imports is a fixture

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

HEARD: list[tuple[str, JobEnded, str]] = []


def _tidy(ctx):
    if ctx.params.get("fail"):
        raise ValueError("it can't")
    if ctx.params.get("slow"):
        time.sleep(0.3)
    return {"done": ["one", {"two": 2}]}


class Listener(Plugin):
    id = "listener"
    name = "Listener"
    description = "Hears of every job that ends (a plugin for tests)."
    jobs = (JobKind("tidy", "Tidy", _tidy), JobKind("noted", "Noted", lambda ctx: {}))
    answer: object = None  # what the hook does: None (nothing), an exception (raised), a list (returned for a tidy)

    def job_ended(self, host, job):
        HEARD.append((self.id, job, threading.current_thread().name))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return list(self.answer) if isinstance(self.answer, list) and job.kind == "listener.tidy" else []


class Other(Listener):
    id = "other"
    name = "Other"
    description = "Hears of every job too (a plugin for tests)."
    jobs = (JobKind("tidy", "Tidy", _tidy),)


@pytest.fixture
def listening():
    HEARD.clear()
    ps = [REGISTRY.register(Listener()), REGISTRY.register(Other())]
    config.save_settings({"plugins": {"listener": {"enabled": True}, "other": {"enabled": True}}})
    yield ps
    for p in ps:
        REGISTRY.unregister(p.id)
        if "answer" in vars(p):
            del p.answer


def _app():
    return server.App(fake=True, watch=False)


def _run(app, kind="listener.tidy", **params):
    job = wait(app.jobs.submit(jobs.Job(kind, "Tidy", params, device=False)))
    assert app.plugins.settle()
    return job


def _heard(pid="listener"):
    return [j for p, j, _t in HEARD if p == pid]


def test_each_job_that_ends_is_heard_once_by_each_plugin_on_as_a_frozen_copy_off_its_thread(listening):
    app = _app()
    job = _run(app, folder="x")
    [got] = _heard()
    assert (got.kind, got.state, got.verdict, got.uid, got.title) == ("listener.tidy", "done", "PASS", job.uid, "Tidy")
    assert got.params == {"folder": "x"} and isinstance(got.params, MappingProxyType)
    assert got.result == {"done": ("one", {"two": 2})} and isinstance(got.result["done"][1], MappingProxyType)
    with pytest.raises(TypeError):
        got.result["done"] = 1
    assert job.result == {"done": ["one", {"two": 2}]}  # the job's own result is its own
    assert [p for p, _j, _t in HEARD] == ["listener", "other"]
    assert {t for _p, _j, t in HEARD} == {"plugin-ended"}  # never on the job's thread
    app.jobs._ended(job, "done")  # told again: still once
    assert app.plugins.settle() and len(_heard()) == 1


def test_failed_cancelled_and_the_apps_own_jobs_are_heard_too(listening):
    app = _app()
    _run(app, fail=True)
    assert _heard()[-1].state == "failed" and _heard()[-1].verdict is None
    slow = app.jobs.submit(jobs.Job("listener.tidy", "Slow", {"slow": True}, device=False))
    held = app.jobs.submit(jobs.Job("listener.tidy", "Held", {}, device=False))
    assert app.jobs.cancel(held.id)  # cancelled while it waited for the plugins' thread
    wait(slow)
    assert app.plugins.settle()
    states = [(j.title, j.state) for j in _heard()]
    assert ("Held", "cancelled") in states and ("Slow", "done") in states and len(states) == 3
    preview = app.jobs.submit(jobs.Job("preview", "Look", {"folder": "/not/there"}, device=False))
    wait(preview)
    assert app.plugins.settle()
    assert _heard()[-1].kind == "preview" and _heard()[-1].state == "failed"


def test_a_plugin_switched_off_hears_nothing(listening):
    app = _app()
    config.save_settings({"plugins": {"listener": {"enabled": False}}})
    _run(app)
    assert _heard() == [] and len(_heard("other")) == 1
    config.save_settings({"plugins": {"other": {"enabled": False}}})
    _run(app, "other.tidy")
    assert len(_heard("other")) == 1


def test_a_hooks_failure_is_its_plugins_problem_and_never_the_jobs(listening):
    listener = listening[0]
    app = _app()
    listener.answer = ValueError("not now")
    job = _run(app)
    assert job.state == "done" and job.verdict == "PASS"  # the job ended as it did
    assert "job_ended: ValueError: not now" in app.plugins._problems["listener"]
    assert len(_heard("other")) == 1  # the next plugin still hears of it
    assert not REGISTRY.off("listener")  # a ValueError is the plugin saying it can't: it stays on
    listener.answer = RuntimeError("a mistake")
    _run(app)
    assert "job_ended" in REGISTRY.off("listener")  # a mistake in it: switched off for this run
    listener.answer = None
    _run(app)
    assert len(_heard()) == 2 and len(_heard("other")) == 3  # switched off: not told any more


def test_the_plans_it_returns_are_kept_and_hands_off_starts_them(listening):
    listener = listening[0]
    app = _app()
    listener.answer = [Proposal("k1", "Noted it", "", [Step("note", "Noted")], "noted")]
    _run(app)
    [plan] = app.plugins.store("listener").all()
    assert (plan.key, plan.state, plan.origin) == ("k1", "waiting", "found")
    _run(app)
    assert len(app.plugins.store("listener").all()) == 1  # the same key: not proposed twice
    listener.answer = [Proposal("k2", "Noted again", "", [Step("note", "Noted")], "noted")]
    config.save_settings({"plugins": {"listener": {"hands_off": True}}})
    _run(app)
    went = app.plugins.store("listener").by_key("k2")
    assert went is not None and went.state == "approved" and went.by == "hands-off"
    wait(app.jobs.get_job(went.jobs[0]["id"]))
    listener.answer = ["not a plan"]
    _run(app)
    assert app.plugins._problems["listener"] == "job_ended: it handed back str, not a Proposal"


def test_jobended_freezes_what_it_is_given():
    e = JobEnded.of("send", "done", "PASS", {"files": ["a"], "n": {"x": 1}}, None, "u1")
    assert e.params == {"files": ("a",), "n": {"x": 1}} and e.result == {} and e.uid == "u1"
    assert base.frozen([1, (2, {"a": [3]})]) == (1, (2, {"a": (3,)}))


# ---- API 3: what a plugin folder must say, and the lines setting --------------------------------------------------
def test_the_parts_of_api_3_a_plugin_uses_are_named():
    assert base.api3_parts(Listener()) == ["job_ended"]
    lines = type("L", (Plugin,), {"id": "l", "settings": (Setting("map", "Map", "Lines.", "lines", "a = b"),)})
    assert base.api3_parts(lines()) == ['a setting of kind "lines"']
    assert base.api3_parts(Plugin()) == [] and "job_ended" not in base.api2_parts(Listener())


def test_a_folder_written_for_api_2_that_uses_api_3_is_refused_plainly(clean_imports, tmp_path):  # noqa: F811
    body = "    def job_ended(self, host, job):\n        return []\n"
    rec = _trust(_folder(tmp_path, 2, body))
    assert rec.state == "refused" and REGISTRY.get("fromfolder") is None
    assert rec.why == 'it uses plugin API 3 (job_ended), so its pomona_plugin.json must say "api": 3'


def test_a_folder_written_for_api_3_loads(clean_imports, tmp_path):  # noqa: F811
    rec = _trust(_folder(tmp_path, 3, "    def job_ended(self, host, job):\n        return []\n"))
    try:
        assert rec.state == "loaded" and REGISTRY.api("fromfolder") == 3
    finally:
        REGISTRY.unregister("fromfolder")


def test_a_lines_setting_takes_text_of_several_lines():
    s = Setting("map", "Map", "Lines.", "lines", "")
    assert s.check("a = b\r\nc = d\n") == "a = b\nc = d\n"
    for bad in (3, "tab\there", "x" * (base.MAX_LINES_TEXT + 1)):
        with pytest.raises(ValueError, match="must be text"):
            s.check(bad)
    assert s.view()["kind"] == "lines"
