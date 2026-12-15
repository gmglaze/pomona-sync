"""The plugin framework's additions (base.py, runtime.py): Host.submit (slow work off the watcher's look, handing back
a plan), Proposal.owner_only (a plan only the owner's Go starts), the "path" setting (checked for its form, not that
it exists) and the limits a plugin keeps. Offline, with a small plugin of the tests' own."""

import os
import threading
from typing import ClassVar

import pytest

from helpers_plugins import wait
from pomona import config, server
from pomona.devices import store
from pomona.plugins import REGISTRY, JobKind, Plugin, Proposal, Setting, Step, base, registry
from pomona.plugins.base import DropItem, check_path

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

RAN: list[str] = []


def _do(ctx):
    RAN.append(str(ctx.params.get("what")))
    return {"did": ctx.params.get("what")}


def plan(key, owner_only=False, **kw):
    return Proposal(
        key=key,
        title=key,
        summary=f"{key}: checked",
        steps=[Step("note", "Do it")],
        kind="do",
        params={"what": key},
        owner_only=owner_only,
        **kw,
    )


class Slow(Plugin):
    """Watches nothing itself: each look hands its work to submit, as a plugin checking big downloads would."""

    id = "slow"
    name = "Slow"
    description = "Checks things slowly (a plugin for tests)."
    settings = (Setting("share", "Share", "A folder that may be offline.", "path", ""),)
    jobs = (JobKind("do", "Do", _do),)
    watch_every = 30.0
    claims_drops = True
    work: ClassVar[list] = []  # (key, fn) to submit at the next look

    def watch(self, host):
        for key, fn in self.work:
            host.submit(fn, key)
        return []

    def claim(self, host, drop):
        return [(it, plan(f"drop|{it.name}", owner_only=it.name.startswith("bulk"))) for it in drop.items]


@pytest.fixture
def slow(places):
    RAN.clear()
    p = REGISTRY.register(Slow())
    Slow.work = []
    config.save_settings({"plugins": {"slow": {"enabled": True}}})
    yield p
    REGISTRY.unregister("slow")


def _app():
    return server.App(fake=True, watch=False)


# ---- Host.submit ----------------------------------------------------------------------------------------------
def test_submitted_work_runs_off_the_look_and_its_plan_waits_for_go(slow):
    app = _app()
    gate, ran_on = threading.Event(), []

    def check():
        ran_on.append(threading.current_thread().name)
        gate.wait(5)
        return plan("big.zip|1|2")

    Slow.work = [("big.zip|1|2", check)]
    assert app.plugins.look("slow") == 0  # the look returns at once: the check is still running
    host = app.plugins.host(slow)
    assert host.pending == ["big.zip|1|2"]
    view = next(v for v in app.plugins.view() if v["id"] == "slow")
    assert view["checking"] == 1
    assert app.plugins.look("slow") == 0 and host.pending == ["big.zip|1|2"]  # not submitted twice
    gate.set()
    assert app.plugins.settle()
    (prop,) = app.plugins.store("slow").all()
    assert prop.state == "waiting" and prop.origin == "found" and ran_on == ["plugin-later"]
    assert host.pending == [] and host.submit(check, "big.zip|1|2") is False  # proposed already: not again
    assert app.jobs.list_jobs() == []


def test_submitted_work_goes_straight_through_when_hands_off_and_may_hand_back_several_or_none(slow):
    config.save_settings({"plugins": {"slow": {"hands_off": True}}})
    app = _app()
    host = app.plugins.host(slow)
    assert host.submit(lambda: [plan("a"), plan("b")], "two")
    assert host.submit(lambda: None, "nothing")
    assert app.plugins.settle()
    props = {p.key: p for p in app.plugins.store("slow").all()}
    assert set(props) == {"a", "b"} and all(
        p.state in ("approved", "done") and p.by == "hands-off" for p in props.values()
    )
    for p in props.values():
        wait(app.jobs.get_job(p.jobs[0]["id"]))
    assert sorted(RAN) == ["a", "b"]


def test_submitted_work_that_fails_is_the_plugins_problem(slow):
    app = _app()
    host = app.plugins.host(slow)

    def offline():
        raise OSError("the share is offline")

    host.submit(offline, "x")
    assert app.plugins.settle()
    assert app.plugins.status()[0]["problem"] and app.plugins.store("slow").all() == []
    host.submit(lambda: "not a plan", "y")
    assert app.plugins.settle() and "not a Proposal" in app.plugins._problems["slow"]


def test_submitted_work_isnt_run_once_the_plugin_is_off(slow):
    app = _app()
    host = app.plugins.host(slow)
    gate = threading.Event()
    host.submit(lambda: gate.wait(5) and None, "first")
    host.submit(lambda: plan("second"), "second")
    config.save_settings({"plugins": {"slow": {"enabled": False}}})
    gate.set()
    assert app.plugins.settle() and app.plugins.store("slow").all() == []


def test_submit_wants_work_and_a_key_and_keeps_to_its_limit(slow, monkeypatch):
    app = _app()
    host = app.plugins.host(slow)
    for bad, why in (
        (("not callable", "k"), "the work"),
        ((lambda: None, ""), "key"),
        ((lambda: None, "x" * 301), "key"),
    ):
        with pytest.raises(ValueError, match=why):
            host.submit(*bad)
    gate = threading.Event()
    monkeypatch.setattr("pomona.plugins.runtime.MAX_PENDING", 2)
    host.submit(lambda: gate.wait(5) and None, "one")
    host.submit(lambda: None, "two")
    with pytest.raises(ValueError, match="2 pieces of work are waiting"):
        host.submit(lambda: None, "three")
    gate.set()
    assert app.plugins.settle()
    assert app.plugins.settle(timeout=0)


# ---- Proposal.owner_only --------------------------------------------------------------------------------------
def test_an_owner_only_plan_found_while_hands_off_waits_for_the_owners_go(slow):
    config.save_settings({"plugins": {"slow": {"hands_off": True}}})
    app = _app()
    app.plugins.host(slow).submit(lambda: plan("clean up the library", owner_only=True), "clean up the library")
    assert app.plugins.settle()
    (prop,) = app.plugins.store("slow").all()
    assert prop.state == "waiting" and prop.owner_only
    assert app.plugins.proposal_view(prop)["owner_only"] is True
    with pytest.raises(ValueError, match="waits for the owner's Go"):
        app.plugins.go("slow", prop.id, by="hands-off")
    done = app.plugins.go("slow", prop.id)
    assert done.state == "approved" and done.by == "owner"
    wait(app.jobs.get_job(done.jobs[0]["id"]))
    assert RAN == ["clean up the library"]


def test_an_owner_only_drop_waits_even_when_drops_go_straight_through(slow, places):
    _, downloads = places
    config.save_settings({"plugins": {"slow": {"drop_go": True}}})
    app = _app()
    items = [DropItem(str(downloads / n), "folder") for n in ("bulk backfill", "one album")]
    claimed, rest = app.plugins.claim(items, store.FAKE)
    states = {c["name"]: c["proposal"]["state"] for c in claimed}
    assert rest == [] and states == {"bulk backfill": "waiting", "one album": "approved"}


def test_owner_only_must_be_true_or_false_and_is_kept_across_a_restart(slow):
    app = _app()
    with pytest.raises(ValueError, match="owner_only"):
        app.plugins.propose(slow, plan("k", owner_only="yes"))
    app.plugins.propose(slow, plan("k", owner_only=True))
    again = _app()
    again.plugins._stores.clear()
    (prop,) = again.plugins.store("slow").all()
    assert prop.owner_only is True


# ---- the "path" setting ---------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "good",
    [
        "",
        "C:\\Downloads\\New",
        "\\\\nas\\share\\Downloads",
        pytest.param(
            "/mnt/share/downloads", marks=pytest.mark.skipif(os.name == "nt", reason="no drive: relative on Windows")
        ),
        "D:/Music",
    ],
)
def test_a_path_setting_takes_a_full_path_whether_or_not_it_is_there(good):
    assert check_path(good) == good
    assert Setting("p", "P", "", "path", "").check(f"  {good}  ") == good


@pytest.mark.parametrize("bad", ["relative\\path", "C:Downloads", "/mnt/share/../etc", "C:\\a\\..\\b", "x" * 1025])
def test_a_path_setting_refuses_one_that_isnt_a_full_path(bad):
    with pytest.raises(ValueError, match="full path"):
        Setting("p", "P", "", "path", "").check("/" + bad if bad.startswith("x") else bad)


def test_a_path_on_a_share_that_is_offline_doesnt_stop_the_plugin_or_its_setting(slow, tmp_path):
    offline = str(tmp_path / "share that is offline" / "downloads")
    config.save_settings({"plugins": {"slow": {"settings": {"share": offline}}}})
    assert registry.config_of(slow).settings == {"share": offline}  # read back as it was saved

    class Defaulted(Slow):
        id = "defaulted"
        settings = (Setting("share", "Share", "", "path", offline),)

    p = REGISTRY.register(Defaulted())  # a default that isn't there now still loads
    try:
        assert p.settings[0].view()["kind"] == "path"
    finally:
        REGISTRY.unregister("defaulted")
    with pytest.raises(ValueError, match="full path of a folder"):
        Setting("f", "F", "", "folder", "").check(offline)  # a folder setting still wants it there


# ---- the limits ---------------------------------------------------------------------------------------------------
def test_the_limits_are_named_in_the_contract_and_kept(slow):
    assert (base.MAX_TEXT, base.MAX_STEPS, base.MAX_SETTING_TEXT, base.MAX_PATH) == (300, 200, 200, 1024)
    for name in ("MAX_TEXT", "MAX_STEPS", "MAX_SETTING_TEXT", "MAX_PENDING", "JSON"):
        assert name in base.__doc__
    app = _app()
    too_many = plan("k")
    too_many.steps = [Step("note", "x")] * 201
    with pytest.raises(ValueError, match="1 to 200 steps"):
        app.plugins.propose(slow, too_many)
    with pytest.raises(ValueError, match="title must be text"):
        app.plugins.propose(slow, _titled("t" * 301))
    with pytest.raises(TypeError):
        app.plugins.propose(slow, _with_params({"when": object()}))
    with pytest.raises(ValueError, match="form this setting takes"):
        Setting("t", "T", "", "text", "").check("x" * 201)


def _titled(title):
    p = plan("k")
    p.title = title
    return p


def _with_params(params):
    p = plan("k")
    p.params = params
    return p
