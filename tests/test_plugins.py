"""The plugin framework (pomona/plugins), tested end to end with the built-in Example plugin: the contract and the
registry, the settings under "plugins" in settings.json, the hooks (claim, watch, jobs, album policy, send, status),
Plan then Go (a plan waits for the owner's Go unless the plugin is hands-off, or its drop setting says go), the
plans kept across a restart, and the API routes for them."""

import json
import logging
import time
import zipfile
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import config, jobs, server
from pomona.core.albumpolicy import GENERAL, AlbumPolicy
from pomona.devices import store
from pomona.plugins import REGISTRY, JobKind, Plugin, Proposal, Registry, Setting, Status, Step, registry
from pomona.plugins.base import MAX_ART, DropItem, check_folder
from pomona.plugins.example import Example
from pomona.plugins.runtime import FolderWatch, Runtime
from sim import album_folder
from sim.media import jpeg

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]


def _zip(path: Path, album: str = "EXAMPLE Release 1", artist: str = "EX TEST") -> Path:
    src = album_folder(path.parent / "_src" / album, ["Warm Up", "Squats"], album=album, album_artist=artist)
    with zipfile.ZipFile(path, "w") as z:
        for f in sorted(src.iterdir()):
            z.write(f, f.name)
    return path


def _app():
    return server.App(fake=True, watch=False)


# ---- the contract -------------------------------------------------------------------------------------------------
class Bare(Plugin):
    id = "bare"
    name = "Bare"
    description = "Does nothing."


def test_a_plugin_that_fills_in_no_hook_does_nothing():
    app = _app()
    r = Registry()
    p = r.register(Bare())
    host = app.plugins.host(p)
    assert p.claim(host, None) == [] and p.watch(host) == [] and p.status(host) == Status()
    assert p.album_policy(Path("x"), "A", {}) is None
    with pytest.raises(ValueError, match="already registered"):
        r.register(Bare())
    r.unregister("bare")
    assert r.plugins() == [] and r.get(5) is None


@pytest.mark.parametrize(
    ("attrs", "why"),
    [
        ({"id": "Bad Id"}, "short lower-case name"),
        ({"name": ""}, "name must be text"),
        ({"settings": (Setting("a", "A", "", "bool", False), Setting("a", "A", "", "bool", True))}, "unique"),
        ({"settings": (Setting("n", "N", "", "int", 99, lo=0, hi=10),)}, "whole number"),
        ({"jobs": (JobKind("Go Now", "x", lambda c: {}),)}, "job kinds"),
        ({"watch_every": 1.0}, "watch_every"),
    ],
)
def test_a_plugin_that_describes_itself_badly_is_refused(attrs, why):
    bad = type("Bad", (Bare,), attrs)
    with pytest.raises(ValueError, match=why):
        Registry().register(bad())


@pytest.mark.parametrize(
    ("setting", "good", "bad"),
    [
        (Setting("b", "B", "", "bool", False), True, "yes"),
        (Setting("n", "N", "", "int", 1, lo=1, hi=5), 5, 6),
        (Setting("n", "N", "", "int", 1, lo=1, hi=5), 2, True),
        (Setting("c", "C", "", "choice", "a", choices=(("a", "A"), ("b", "B"))), "b", "z"),
        (Setting("t", "T", "", "text", "", pattern=r"[A-Z ]*"), "AB CD", "ab"),
        (Setting("t", "T", "", "text", ""), "ok", "x" * 201),
        (Setting("t", "T", "", "text", ""), "ok", "a\x00b"),
        (Setting("t", "T", "", "text", ""), "ok", 5),
    ],
)
def test_each_kind_of_setting_takes_only_its_own_values(setting, good, bad):
    assert setting.check(good) == good
    with pytest.raises(ValueError):
        setting.check(bad)


def test_a_folder_setting_is_a_full_path_that_exists_and_a_music_folder_one_is_inside_the_music_folders(places):
    music, downloads = places
    assert check_folder("") == "" and check_folder(str(downloads)) == str(downloads)
    for bad in ("relative/path", str(downloads / "missing")):
        with pytest.raises(ValueError, match="full path"):
            check_folder(bad)
    s = Setting("m", "M", "", "music_folder", "")
    assert s.check(str(music / "own")) == str(music / "own")
    with pytest.raises(ValueError, match="inside one of the music folders"):
        s.check(str(downloads))
    assert Setting("c", "C", "", "choice", "a", choices=(("a", "A"),)).view()["choices"] == [["a", "A"]]
    assert Setting("n", "N", "", "int", 1, lo=1, hi=3).view() == {
        "key": "n",
        "label": "N",
        "help": "",
        "kind": "int",
        "lo": 1,
        "hi": 3,
    }


# ---- settings in settings.json ------------------------------------------------------------------------------------
def test_a_plugin_is_off_until_switched_on_and_its_settings_start_at_their_defaults(places):
    p = REGISTRY.register(Example())
    try:
        c = registry.config_of(p)
        assert (c.enabled, c.hands_off, c.drop_go) == (False, False, False)
        assert c.settings == {"watch": "", "music": "", "album_artist": "EX TEST"}
        assert registry.enabled() == []
        assert registry.album_policy(Path("x"), "EX TEST") == GENERAL  # off: its albums get the general rules
    finally:
        REGISTRY.unregister("example")


def test_a_change_names_only_what_changes_and_is_laid_over_what_is_stored(example, places):
    music, downloads = places
    s = config.save_settings({"plugins": {"example": {"hands_off": True}}})
    entry = s["plugins"]["example"]
    assert entry["enabled"] is True and entry["hands_off"] is True and entry["settings"]["watch"] == str(downloads)
    config.save_settings({"plugins": {"example": {"settings": {"album_artist": "EX OTHER"}}}})
    c = registry.config_of(example)
    assert c.settings == {"watch": str(downloads), "music": str(music / "own"), "album_artist": "EX OTHER"}
    assert c.hands_off is True and c.drop_go is False


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"nobody": {"enabled": True}}, "no plugin 'nobody'"),
        ({"example": {"enabled": "yes"}}, "enabled: must be true or false"),
        ({"example": {"colour": "red"}}, "unknown setting 'colour'"),
        ({"example": {"settings": {"colour": "red"}}}, "unknown setting 'colour'"),
        ({"example": {"settings": {"watch": "relative"}}}, "Folder to watch: must be the full path"),
        ({"example": {"settings": "watch"}}, "settings must be an object"),
        ({"example": "on"}, "must be an object"),
        (["example"], "must be an object of plugin ids"),
    ],
)
def test_a_bad_plugin_change_saves_nothing(example, changes, why):
    before = config.settings()
    with pytest.raises(ValueError, match=why):
        config.save_settings({"theme": "forest", "plugins": changes})
    assert config.settings() == before


def test_a_stored_value_that_no_longer_checks_reads_as_its_default(example, places, caplog):
    music, _ = places
    raw = json.loads(config.SETTINGS.read_text(encoding="utf-8"))
    raw["plugins"]["example"]["settings"]["watch"] = str(music / "gone")
    raw["plugins"]["example"]["drop_go"] = "sometimes"
    raw["plugins"]["retired"] = {"enabled": True}  # a plugin this version doesn't have: kept as it is
    config.SETTINGS.write_text(json.dumps(raw), encoding="utf-8")
    c = registry.config_of(example)
    assert c.settings["watch"] == "" and c.drop_go is False and "its default is used" in caplog.text
    s = config.save_settings({"plugins": {"example": {"hands_off": True}}})
    assert s["plugins"]["retired"] == {"enabled": True}
    config.SETTINGS.write_text(json.dumps({"plugins": "garbage"}), encoding="utf-8")
    assert registry.enabled() == []


def test_merge_keeps_other_plugins_and_other_keys():
    stored = {"a": {"enabled": True, "settings": {"x": 1, "y": 2}}, "b": {"enabled": False}}
    out = registry.merge(stored, {"a": {"settings": {"y": 3}}, "c": {"enabled": True}})
    assert out == {
        "a": {"enabled": True, "settings": {"x": 1, "y": 3}},
        "b": {"enabled": False},
        "c": {"enabled": True},
    }
    assert registry.merge(None, {"a": {"enabled": True}}) == {"a": {"enabled": True}}
    assert stored["a"]["settings"] == {"x": 1, "y": 2}  # the stored value isn't changed in place


# ---- (d) album policy ---------------------------------------------------------------------------------------------
def test_its_albums_get_its_policy_by_album_artist_or_folder_and_every_other_album_the_general_rules(example, places):
    music, downloads = places
    assert registry.album_policy(downloads / "anything", "EX TEST").owner == "example"
    assert registry.album_policy(music / "own" / "Release 2", "Someone").owner == "example"
    assert registry.album_policy(music / "own", None).keep_frames == (
        "TIT3",
        "COMM:iTunNORM",
        "COMM:iTunSMPB",
        "COMM:iTunPGAP",
    )
    assert registry.album_policy(music / "new" / "Album One", "Example Artist") == GENERAL
    assert registry.album_policy(music / "ownx" / "Album", "Example Artist") == GENERAL  # a prefix isn't inside


def test_a_failing_album_policy_hook_gives_the_general_rules_and_switches_it_off(example, monkeypatch, caplog):
    monkeypatch.setattr(type(example), "album_policy", lambda *a: 1 / 0)
    assert registry.album_policy(Path("x"), "EX TEST") == GENERAL and "album_policy for x failed" in caplog.text
    assert "ZeroDivisionError" in REGISTRY.off("example")  # a mistake in the plugin: off for the rest of this run
    assert registry.enabled() == [] and registry.config_of(example).enabled  # the owner's switch is left as it was


def test_a_policy_hook_that_says_it_cant_leaves_the_plugin_on(example, monkeypatch):
    def cant(*a):
        raise ValueError("no music folder set")

    monkeypatch.setattr(type(example), "album_policy", cant)
    assert registry.album_policy(Path("x"), "EX TEST") == GENERAL and REGISTRY.off("example") == ""
    monkeypatch.setattr(type(example), "album_policy", lambda *a: "not a policy")
    assert registry.album_policy(Path("x"), "EX TEST") == GENERAL and "not an AlbumPolicy" in REGISTRY.off("example")


def test_a_policy_without_an_owner_gets_its_plugins_id(example, monkeypatch):
    monkeypatch.setattr(type(example), "album_policy", lambda *a: AlbumPolicy(catalog=False))
    assert registry.album_policy(Path("x"), "EX TEST").owner == "example"


# ---- (a) drops, and Plan then Go ----------------------------------------------------------------------------------
def test_a_dropped_release_is_planned_and_waits_for_go(example, places):
    music, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    other = DropItem(str(music / "new"), "folder")
    claimed, rest = app.plugins.claim([DropItem(str(z), "zip"), other], "TEST-IPOD")
    assert rest == [other] and len(claimed) == 1
    c = claimed[0]
    assert (c["plugin"], c["plugin_name"], c["name"]) == ("example", "Example", z.name)
    plan = c["proposal"]
    assert plan["state"] == "waiting" and plan["origin"] == "drop" and plan["ipod"] == "TEST-IPOD"
    assert [s["action"] for s in plan["steps"]] == ["extract", "tag", "send"]
    assert plan["steps"][0]["src"] == str(z) and plan["steps"][0]["dest"] == str(music / "own" / "EXAMPLE Release 1")
    assert app.jobs.list_jobs() == []  # nothing runs before Go
    assert app.plugins.status() == [{"id": "example", "name": "Example", "waiting": 1, "busy": 0, "problem": False}]


def test_go_files_the_release_and_sends_it_to_the_ipod_the_drop_was_for(example, places):
    music, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    plan = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    prop = app.plugins.go("example", plan["id"])
    assert prop.state == "approved" and prop.by == "owner"
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.kind == "example.file" and job.state == "done" and job.verdict == "PASS", job.log
    assert job.title == "Example: EXAMPLE Release 1"
    dest = music / "own" / "EXAMPLE Release 1"
    assert sorted(p.name for p in dest.glob("*.mp3")) == ["01 Warm Up.mp3", "02 Squats.mp3"]
    assert z.exists()  # the zip is kept
    send = wait(app.jobs.get_job(job.result["send"]))
    assert send.kind == "send" and send.udid == store.FAKE and send.params["plugin"] == "example"
    assert send.params["auto"] is True and send.params["folder"] == str(dest)
    app.plugins.refresh("example")
    after = app.plugins.store("example").get(plan["id"])
    assert after.state == "done", (after.note, send.state, send.error)
    assert [j["kind"] for j in after.jobs] == ["example.file", "send"]
    with pytest.raises(ValueError, match="done already"):
        app.plugins.go("example", plan["id"])


def test_the_status_poll_settles_a_plan_whose_jobs_have_all_ended(example, places):
    # 3 Dec 2026: the sidebar's spinner kept spinning after a hands-off release was done, until the plugin's page was
    # opened: only the page (view, then refresh) moved a plan from approved to done; the status poll counted it busy
    _, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    plan = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    prop = app.plugins.go("example", plan["id"])
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    wait(app.jobs.get_job(job.result["send"]))
    assert app.plugins.status() == [{"id": "example", "name": "Example", "waiting": 0, "busy": 0, "problem": False}]
    assert app.plugins.store("example").get(plan["id"]).state == "done"  # settled, and saved, by the poll alone


def test_a_status_poll_during_go_never_finds_the_plans_job_gone(example, places, monkeypatch):
    # Go lists the job on the plan, then queues it; a poll from another thread in between would have found it on
    # neither the queue nor in a report, and stopped the plan ("Pomona closed before it finished")
    import threading

    _, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    plan = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    real, seen = app.jobs.submit, []

    def submit(job):
        t = threading.Thread(target=lambda: seen.append(app.plugins.status()))
        t.start()
        t.join(0.3)  # the poll waits for Go to finish queuing
        assert t.is_alive() and not seen
        out = real(job)
        poller.append(t)
        return out

    poller: list[threading.Thread] = []
    monkeypatch.setattr(app.jobs, "submit", submit)
    prop = app.plugins.go("example", plan["id"])
    monkeypatch.setattr(app.jobs, "submit", real)
    poller[0].join(5)
    assert seen and app.plugins.store("example").get(plan["id"]).state in ("approved", "done")
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.state == "done", job.log


def test_its_drop_setting_lets_a_drop_go_straight_through(example, places):
    _, downloads = places
    config.save_settings({"plugins": {"example": {"drop_go": True}}})
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    plan = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    assert plan["state"] == "approved" and plan["by"] == "drop" and plan["jobs"][0]["kind"] == "example.file"
    wait(app.jobs.get_job(plan["jobs"][0]["id"]))


def test_dropping_the_same_release_again_shows_the_plan_waiting_or_makes_a_new_one(example, places):
    _, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    first = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    again = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    assert again["id"] == first["id"]  # still waiting: the same plan
    app.plugins.skip("example", first["id"])
    third = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]
    assert third["id"] != first["id"] and third["state"] == "waiting"  # a drop is a decision: a new plan


def test_skip_sets_a_plan_aside_and_bring_back_puts_it_back(example, places):
    _, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    pid = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]["id"]
    assert app.plugins.skip("example", pid).state == "skipped"
    with pytest.raises(ValueError, match="only one waiting"):
        app.plugins.skip("example", pid)
    with pytest.raises(ValueError, match="skipped already"):
        app.plugins.go("example", pid)
    assert app.plugins.skip("example", pid, undo=True).state == "waiting"
    with pytest.raises(ValueError, match="only a skipped plan"):
        app.plugins.skip("example", pid, undo=True)


def test_go_and_skip_refuse_what_isnt_there(example):
    app = _app()
    for plugin, pid, why in (
        ("nobody", "p_20261201_101500_abcdef", "no plugin"),
        ("example", "../../x", "which plan"),
        ("example", 5, "which plan"),
        ("example", "p_20261201_101500_abcdef", "isn't there any more"),
    ):
        with pytest.raises(ValueError, match=why):
            app.plugins.go(plugin, pid)
    config.save_settings({"plugins": {"example": {"enabled": False}}})
    with pytest.raises(ValueError, match="switched off"):
        app.plugins.look("example")


class Picky(Plugin):
    """Claims .mp3 drops but makes a broken plan for one, and takes another without a plan."""

    id = "picky"
    name = "Picky"
    description = "For tests."
    claims_drops = True
    jobs = (JobKind("do", "Do", lambda ctx: {}),)

    def claim(self, host, drop):
        out = []
        for it in drop.items:
            if it.name.startswith("bad"):
                out.append((it, Proposal("k", "t", "s", [Step("explode", "no such action")], "do")))
            elif it.name.startswith("take"):
                out.append((it, None))
        out.append((DropItem("/never/offered.mp3", "mp3"), None))  # not offered: ignored
        return out


def test_a_plugin_takes_only_what_it_was_offered_and_a_broken_plan_is_its_own_problem(tmp_path):
    p = REGISTRY.register(Picky())
    try:
        config.save_settings({"plugins": {"picky": {"enabled": True}}})
        app = _app()
        items = [DropItem(str(tmp_path / n), "mp3") for n in ("bad.mp3", "take.mp3", "other.mp3")]
        claimed, rest = app.plugins.claim(items, "")
        assert [c["name"] for c in claimed] == ["bad.mp3", "take.mp3"] and rest == items[2:]
        assert "proposal" not in claimed[0] and "proposal" not in claimed[1]
        assert app.plugins.status()[0]["problem"] is True
        v = next(x for x in app.plugins.view() if x["id"] == "picky")
        assert any("a step needs an action" in n for n in v["status"]["needs"])
        assert p.id == "picky"
    finally:
        REGISTRY.unregister("picky")


def test_a_claim_hook_that_fails_leaves_the_drop_to_the_generic_import(example, monkeypatch, places):
    monkeypatch.setattr(type(example), "claim", lambda *a: 1 / 0)
    app = _app()
    items = [DropItem(str(places[0] / "new"), "folder")]
    assert app.plugins.claim(items, "") == ([], items)
    assert "claim: ZeroDivisionError" in app.plugins._problems["example"]


# ---- (b) the watcher's looks ------------------------------------------------------------------------------------
def test_a_folder_watch_reports_an_entry_once_it_has_settled(tmp_path):
    tmp_path = tmp_path / "watched"
    tmp_path.mkdir()
    w = FolderWatch(tmp_path, ("example*.zip",), settle=2.0)
    f = tmp_path / "EXAMPLE One.zip"
    f.write_bytes(b"x" * 10)
    (tmp_path / "other.zip").write_bytes(b"y")
    (tmp_path / "EXAMPLE Two.zip.part").write_bytes(b"z")
    assert w.look(now=100.0) == []  # first seen
    assert w.look(now=101.0) == []  # not settled yet
    f.write_bytes(b"x" * 20)  # still being written
    assert w.look(now=103.0) == []
    (seen,) = w.look(now=106.0)
    assert (seen.name, seen.size, seen.is_dir) == ("EXAMPLE One.zip", 20, False)
    assert seen.key.startswith("EXAMPLE One.zip|20|")
    assert w.look(now=110.0) == []  # told once
    f.unlink()
    assert w.look(now=111.0) == [] and w._last == {}
    assert FolderWatch(tmp_path / "missing").look() == []


def test_a_folder_watch_sees_a_folder_settle_by_its_files(tmp_path):
    w = FolderWatch(tmp_path / "watched", ("*",), settle=0)
    d = tmp_path / "watched" / "EXAMPLE Folder"
    d.mkdir(parents=True)
    (d / "01.mp3").write_bytes(b"1")
    w.look(now=1.0)
    (seen,) = w.look(now=2.0)
    assert seen.is_dir and seen.size == 1


def test_a_release_found_in_the_watched_folder_waits_for_go(example, places):
    _, downloads = places
    app = _app()
    _zip(downloads / "EXAMPLE Release 1.zip")
    _zip(downloads / "Something Else.zip", album="Other", artist="Someone")
    assert app.plugins.tick(now=1000.0) == 0  # first look: not settled yet
    assert app.plugins.tick(now=1010.0) == 0  # watch_every (30 s) hasn't passed
    w = next(iter(app.plugins._watches.values()))[1]
    for k, (sig, _t) in list(w._last.items()):
        w._last[k] = (sig, 0.0)  # seen long ago: settled
    assert app.plugins.tick(now=1031.0) == 1
    (prop,) = app.plugins.store("example").all()
    assert prop.origin == "found" and prop.state == "waiting" and prop.title == "EXAMPLE Release 1"
    assert app.plugins.look("example") == 0  # found again: not proposed twice
    assert app.jobs.list_jobs() == []


def test_hands_off_lets_what_it_finds_go_straight_through_to_the_main_ipod(example, places):
    _, downloads = places
    config.save_settings({"plugins": {"example": {"hands_off": True}}})
    app = _app()
    _zip(downloads / "EXAMPLE Release 1.zip")
    app.plugins.look("example")
    w = next(iter(app.plugins._watches.values()))[1]
    w.settle = 0
    assert app.plugins.look("example") == 1
    (prop,) = app.plugins.store("example").all()
    assert prop.state == "approved" and prop.by == "hands-off"
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    send = app.jobs.get_job(job.result["send"])
    assert send.udid == store.FAKE  # found on its own: the main iPod only (the simulated one in test mode)
    wait(send)


def test_switching_hands_off_on_starts_the_plans_it_found_before_but_not_owner_only_ones(example, places, caplog):
    """2 Dec 2026: the owner switched hands-off on expecting it to pick up the releases already waiting; it only acted
    on new finds. Now each look starts the found plans still waiting (once each), never an owner_only one or a drop."""
    _, downloads = places
    app = _app()
    _zip(downloads / "EXAMPLE Release 1.zip")
    app.plugins.look("example")
    w = next(iter(app.plugins._watches.values()))[1]
    w.settle = 0
    assert app.plugins.look("example") == 1
    (prop,) = app.plugins.store("example").all()
    assert prop.state == "waiting"  # hands-off off: it waits for Go
    kind = prop.kind
    owner = Proposal("own", "Owner's own", "waits for the owner", [Step("copy", "x")], kind, owner_only=True)
    dropped = Proposal("dropped", "Dropped", "a drop waiting for Go", [Step("copy", "y")], kind, origin="drop")
    made_owner, _ = app.plugins.propose(example, owner)
    made_drop, _ = app.plugins.propose(example, dropped, again=True)
    app.plugins.tick(now=2000.0)
    assert prop.state == "waiting"  # still off: nothing starts
    config.save_settings({"plugins": {"example": {"hands_off": True}}})
    app.plugins.tick(now=4000.0)
    assert prop.state == "approved" and prop.by == "hands-off"
    assert made_owner.state == "waiting" and made_drop.state == "waiting"
    wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert app.plugins._start_waiting(example) == 0  # tried once: not again


def test_a_plan_found_while_the_watchers_hands_off_pass_starts_it_goes_once_without_an_error(
    example, monkeypatch, caplog
):
    """6 Dec 2026: the Archive plugin's look (on the runtime's own thread) proposed a plan, and the watcher's hands-off
    pass started it before the look's own Go, which then raised "that plan is approved already" and lost the rest of
    the look's plans. The look's Go now lets it be, and Go checks and takes a plan in one step."""
    caplog.set_level(logging.INFO)
    config.save_settings({"plugins": {"example": {"hands_off": True}}})
    app = _app()
    rt = app.plugins
    real, raced = rt.refresh, []

    def racing(pid):  # Go's first step: the watcher's pass gets in here, before the look's Go goes on
        real(pid)
        if not raced:
            raced.append(1)
            assert rt._start_waiting(example) == 1

    monkeypatch.setattr(rt, "refresh", racing)
    found = Proposal("race", "Raced", "found by a look", [Step("copy", "x")], example.jobs[0].name)
    assert rt._found(example, found, "submit") is True
    (prop,) = rt.store("example").all()
    assert prop.state == "approved" and len(prop.jobs) == 1
    assert "went already" in caplog.text
    wait(app.jobs.get_job(prop.jobs[0]["id"]))


def test_the_manager_tells_its_watchers_and_a_failing_one_doesnt_stop_it(caplog):
    m = jobs.Manager(fake_device=True)
    seen = []
    m.watchers += [lambda: 1 / 0, lambda: seen.append(1)]
    m._tell_watchers()
    assert seen == [1] and "a watcher failed" in caplog.text


def test_a_watch_hook_that_says_it_cant_is_shown_and_the_next_look_clears_it(example, monkeypatch):
    app = _app()

    def offline(*a):
        raise OSError("the share is offline")

    monkeypatch.setattr(type(example), "watch", offline)
    assert app.plugins.look("example") == 0 and app.plugins.status()[0]["problem"]
    monkeypatch.setattr(type(example), "watch", lambda *a: [])
    app.plugins.look("example")
    assert not app.plugins.status()[0]["problem"]


def test_a_watch_hook_that_raises_switches_the_plugin_off_for_this_run(example, monkeypatch):
    app = _app()
    monkeypatch.setattr(type(example), "watch", lambda *a: 1 / 0)
    assert app.plugins.look("example") == 0
    assert app.plugins.status() == [] and "ZeroDivisionError" in REGISTRY.off("example")  # gone from the window
    with pytest.raises(ValueError, match="switched off for this run"):
        app.plugins.look("example")
    view = next(v for v in app.plugins.view() if v["id"] == "example")
    assert "watch: ZeroDivisionError" in view["off"] and "proposals" not in view
    assert app.plugins.tick(time.time() + 999) == 0  # the watcher passes it over


def test_a_tick_already_running_is_not_run_twice(example):
    app = _app()
    app.plugins._tick_lock.acquire()
    try:
        assert app.plugins.tick() == 0
    finally:
        app.plugins._tick_lock.release()


# ---- (c) its jobs -------------------------------------------------------------------------------------------------
def test_its_job_kinds_are_known_to_the_queue_only_while_it_is_registered(example):
    assert "example.file" in jobs.plugin_kinds()
    m = jobs.Manager(fake_device=True)
    j = m.run_now(jobs.Job("example.file", "x", {"src": "x"}, device=False))  # no runtime on this manager
    assert j.state == "failed" and "unknown job kind" in j.error
    REGISTRY.unregister("example")
    try:
        assert "example.file" not in jobs.plugin_kinds()
        with pytest.raises(ValueError, match="unknown local job kind"):
            m.submit(jobs.Job("example.file", "x", {}, device=False))
    finally:
        REGISTRY.register(example)


def test_a_job_of_a_plugin_switched_off_fails_and_says_why(example, places):
    app = _app()
    config.save_settings({"plugins": {"example": {"enabled": False}}})
    j = app.jobs.run_now(jobs.Job("example.file", "Example: x", {"src": str(places[1])}, device=False))
    assert j.state == "failed" and "switched off in Settings" in j.error


def test_a_failed_job_makes_its_plan_failed_and_go_again_starts_it_again(example, places):
    music, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    (music / "own").rmdir()  # the music folder is gone: the setting reads as unset
    app = _app()
    pid = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]["id"]
    prop = app.plugins.go("example", pid)
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.state == "failed" and "music folder" in job.error
    app.plugins.refresh("example")
    assert prop.state == "failed" and "music folder" in prop.note
    (music / "own").mkdir()
    again = app.plugins.go("example", pid)
    assert again.state == "approved" and again.jobs[0]["kind"] == "example.file" and again.jobs[0]["id"] != job.id
    assert [j["kind"] for j in again.jobs[1:]] in ([], ["send"])  # the send it queues may already be listed
    wait(app.jobs.get_job(again.jobs[0]["id"]))


def test_a_plan_lists_its_job_before_it_runs_and_not_at_all_if_the_queue_refuses_it(example, places, monkeypatch):
    _songs, downloads = places
    app = _app()
    pid = app.plugins.claim([DropItem(str(_zip(downloads / "EXAMPLE Release 1.zip")), "zip")], store.FAKE)[0][0][
        "proposal"
    ]["id"]
    seen = []

    def submit(job):
        seen.append([j["id"] for j in app.plugins.store("example").get(pid).jobs])
        raise ValueError("the queue is closed")

    monkeypatch.setattr(app.jobs, "submit", submit)
    with pytest.raises(ValueError, match="queue is closed"):
        app.plugins.go("example", pid)
    assert len(seen) == 1 and len(seen[0]) == 1  # already on the plan when it went to the queue
    assert app.plugins.store("example").get(pid).jobs == []  # and gone again once the queue refused it


class Slow(Plugin):
    id = "slow"
    name = "Slow"
    description = "For tests."

    @staticmethod
    def _run(ctx):
        ctx.say("started")
        for _ in range(200):
            ctx.check()
            time.sleep(0.02)
        return {"finished": True}

    jobs = (JobKind("wait", "Wait", _run),)


def test_a_running_plugin_job_can_be_cancelled_and_runs_on_its_own_thread():
    REGISTRY.register(Slow())
    try:
        config.save_settings({"plugins": {"slow": {"enabled": True}}})
        app = _app()
        j = app.jobs.submit(jobs.Job("slow.wait", "Slow: wait", {}, device=False))
        end = time.time() + 5
        while j.state != "running" and time.time() < end:
            time.sleep(0.02)
        assert app.jobs.cancel(j.id) is True
        wait(j)
        assert j.state == "cancelled" and j.result == {"cancelled": True}
    finally:
        REGISTRY.unregister("slow")


def test_a_plan_whose_job_vanished_with_a_restart_is_stopped(example, places):
    _, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    app = _app()
    pid = app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)[0][0]["proposal"]["id"]
    st = app.plugins.store("example")
    prop = st.get(pid)
    prop.state = "approved"
    prop.jobs = [{"id": 999999, "uid": "20261201_101500_abcdef", "kind": "example.file", "title": "x"}]
    st.save()
    later = Runtime(jobs.Manager(fake_device=True))  # a restart: the plans are read back
    later.refresh("example")
    back = later.store("example").get(pid)
    assert back.state == "stopped" and "Pomona closed" in back.note
    assert [s.action for s in back.steps] == ["extract", "tag", "send"]
    rep = {"state": "done", "error": None}
    (config.REPORTS / "example.file_20261201_101500_abcdef.json").write_text(json.dumps(rep), encoding="utf-8")
    back.state = "approved"
    later.refresh("example")
    assert later.store("example").get(pid).state == "done"  # the job's report says how it ended


def test_a_plans_file_that_isnt_json_is_kept_aside_and_starts_with_none(example, caplog):
    f = config.DATA / "plugins" / "example" / "proposals.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("{not json", encoding="utf-8")
    app = _app()
    assert app.plugins.store("example").all() == [] and "can't be used" in caplog.text
    assert [k.read_text(encoding="utf-8") for k in f.parent.glob("proposals.json.unreadable-*")] == ["{not json"]
    f.write_text(json.dumps([{"id": "bad id", "key": "k"}, {"nonsense": 1}, 5]), encoding="utf-8")
    assert Runtime(jobs.Manager(fake_device=True)).store("example").all() == []


def test_only_the_newest_finished_plans_are_kept(example, monkeypatch):
    from pomona.plugins import runtime

    monkeypatch.setattr(runtime, "KEEP", 3)
    app = _app()
    for i in range(6):
        p, _new = app.plugins.propose(
            example, example._plan(app.plugins.host(example), f"/x/EXAMPLE {i}.zip", False, f"k{i}")
        )
        p.state = "done" if i < 5 else "waiting"
        app.plugins.store("example").save()
    kept = app.plugins.store("example").all()
    assert [p.key for p in kept] == ["k2", "k3", "k4", "k5"]  # the waiting one always stays


# ---- (e) send -----------------------------------------------------------------------------------------------------
def test_send_needs_an_ipod_and_a_found_plan_goes_only_to_the_main_one(example, places, monkeypatch):
    from pomona.plugins.runtime import JobContext

    app = _app()
    app.jobs.fake = False  # as on a PC that has never seen an iPod
    job = jobs.Job("example.file", "x", {}, device=False)
    with pytest.raises(ValueError, match="doesn't know a main iPod yet"):
        JobContext(app.plugins, example, job).send(places[0] / "new")
    monkeypatch.setattr("pomona.devices.main.main", lambda: ("00008030-MAINIPOD", "Main"))
    monkeypatch.setattr(app.jobs, "submit", lambda j: j)
    sent = JobContext(app.plugins, example, job).send(places[0] / "new", files=["01 A.mp3"])
    assert sent["ipod"] == "00008030-MAINIPOD" and sent["title"] == "Example: send new"


def test_an_update_only_send_neither_adds_nor_removes(example, places, monkeypatch):
    from pomona.plugins.runtime import JobContext

    app = _app()
    app.jobs.fake = False
    monkeypatch.setattr("pomona.devices.main.main", lambda: ("00008030-MAINIPOD", "Main"))
    got = []
    monkeypatch.setattr(app.jobs, "submit", lambda j: got.append(j) or j)
    job = jobs.Job("example.file", "x", {}, device=False)
    sent = JobContext(app.plugins, example, job).send(places[0] / "new", update_only=True)
    assert got[0].params["update_only"] is True and got[0].params["remove_missing"] is False
    assert sent["ipod"] == "00008030-MAINIPOD"
    JobContext(app.plugins, example, job).send(places[0] / "new")
    assert "update_only" not in got[1].params and got[1].params["remove_missing"] is True
    assert any("queued an update of new to" in line for line in job.log)


def test_a_plugin_reads_the_albums_an_ipod_has_from_its_last_read_library(example, places, monkeypatch):
    from pomona import library
    from pomona.devices import store as dstore

    app = _app()
    host = app.plugins.host(example)
    udid = "00008030-MAINIPOD"
    monkeypatch.setattr("pomona.devices.main.main", lambda: (udid, "Main"))
    app.jobs.fake = False
    assert host.ipod_albums() == [] and not (dstore.root() / udid).exists()  # never read: nothing, nothing made
    snap = {"albums": [{"id": 7, "album": "Album One", "album_artist": "Example Artist", "tracks": 3, "plays": 9}]}
    snap["songs"] = [
        {"album_id": 7, "track": n, "title": f"Song {n}", "artist": "Example Artist", "plays": 3} for n in (3, 1, 2)
    ]
    library.save_snapshot(snap, dstore.dirs(udid))
    assert host.ipod_albums() == [{"album": "Album One", "album_artist": "Example Artist", "tracks": 3}]
    assert host.ipod_albums("not an id/..") == [] and host.ipod_albums(udid) == host.ipod_albums()
    [a] = host.ipod_albums(songs=True)  # with its songs, for a plugin to compare with its folder
    assert a["tracks"] == 3 and [s["track"] for s in a["songs"]] == [1, 2, 3]
    assert all(set(s) == {"track", "title", "artist"} and s["title"] and s["artist"] for s in a["songs"])


# ---- (f) the window ---------------------------------------------------------------------------------------------
def test_the_view_has_every_plugin_and_for_one_that_is_on_its_status_and_plans(example, places):
    _, downloads = places
    REGISTRY.register(Bare())
    try:
        app = _app()
        z = _zip(downloads / "EXAMPLE Release 1.zip")
        app.plugins.claim([DropItem(str(z), "zip")], store.FAKE)
        views = {v["id"]: v for v in app.plugins.view()}
        assert "status" not in views["bare"] and views["bare"]["enabled"] is False
        ex = views["example"]
        assert ex["status"] == {"line": f"Watching {downloads}", "doing": "", "needs": []}
        assert ex["watches"] and ex["claims_drops"] and len(ex["proposals"]) == 1
        assert [s["key"] for s in ex["settings"]] == ["watch", "music", "album_artist"]
        config.save_settings({"plugins": {"example": {"settings": {"music": ""}}}})
        views = {v["id"]: v for v in app.plugins.view()}
        assert views["example"]["status"]["needs"] == ["Set its music folder in Settings, Example."]
    finally:
        REGISTRY.unregister("bare")


def _post(req, app, path, body):
    code, _, out = req(
        path, data=json.dumps(body).encode(), headers={"X-Token": app.token, "Content-Type": "application/json"}
    )
    return code, json.loads(out)


def test_the_api_lists_the_plugins_and_takes_go_skip_and_look(example, places, api):
    app, _port, req = api
    _, downloads = places
    z = _zip(downloads / "EXAMPLE Release 1.zip")
    code, out = _post(req, app, "/api/drop", {"paths": [str(z)]})
    assert code == 403  # downloads is outside the music folders and wasn't dropped on the window this run
    app.allow([str(z)])
    code, out = _post(req, app, "/api/drop", {"paths": [str(z)]})
    assert code == 200 and out["jobs"] == [] and out["claimed"][0]["proposal"]["state"] == "waiting"
    pid = out["claimed"][0]["proposal"]["id"]
    got = json.loads(req("/api/plugins", headers={"X-Token": app.token})[2])
    got = {p["id"]: p for p in got["plugins"]}  # Pomona's own (Explicit content, off here) are listed too
    assert got["example"]["proposals"][0]["id"] == pid
    st = json.loads(req("/api/status", headers={"X-Token": app.token})[2])
    assert st["plugins"] == [{"id": "example", "name": "Example", "waiting": 1, "busy": 0, "problem": False}]
    code, out = _post(req, app, "/api/plugin_skip", {"plugin": "example", "id": pid})
    assert code == 200 and out["state"] == "skipped"
    code, out = _post(req, app, "/api/plugin_skip", {"plugin": "example", "id": pid, "undo": True})
    assert code == 200 and out["state"] == "waiting"
    code, out = _post(req, app, "/api/plugin_go", {"plugin": "example", "id": pid})
    assert code == 200 and out["state"] == "approved" and out["jobs"][0]["kind"] == "example.file"
    wait(app.jobs.get_job(out["jobs"][0]["id"]))
    code, out = _post(req, app, "/api/plugin_look", {"plugin": "example"})
    assert code == 200 and out == {"found": 0}
    code, out = _post(req, app, "/api/plugin_go", {"plugin": "example", "id": "<script>"})
    assert code == 400 and "which plan" in out["error"]
    settings = json.loads(req("/api/settings", headers={"X-Token": app.token})[2])
    on = {p["id"]: p["enabled"] for p in settings["plugins"]}
    assert on == {
        "explicit": False,
        "tags": False,
        "phones": False,
        "convert": False,
        "archive": False,
        "ai_matching": False,
        "auto_import": False,
        "purchases": False,
        "example": True,
    }


def test_a_plans_picture_comes_from_the_plugins_own_folder_and_nowhere_else(example, places, api, monkeypatch):
    import urllib.request

    app, port, req = api
    _, downloads = places
    app.allow([str(_zip(downloads / "EXAMPLE Release 1.zip"))])
    _, out = _post(req, app, "/api/drop", {"paths": [str(downloads / "EXAMPLE Release 1.zip")]})
    pid = out["claimed"][0]["proposal"]["id"]
    url = f"/api/plugin_art?plugin=example&id={pid}"
    got = json.loads(req("/api/plugins", headers={"X-Token": app.token})[2])
    [ex] = [p for p in got["plugins"] if p["id"] == "example"]  # Pomona's own plugins are listed too
    assert ex["proposals"][0]["art"] is False  # the Example plugin gives no pictures
    assert req(url, headers={"X-Token": app.token})[0] == 404
    host = app.plugins.host(example)
    jpg = host.state_dir / "covers" / "one.jpg"
    jpg.parent.mkdir(parents=True)
    jpg.write_bytes(jpeg((40, 40)))
    answer = {"f": jpg}
    monkeypatch.setattr(type(example), "art", lambda self, host, prop: answer["f"])
    got = json.loads(req("/api/plugins", headers={"X-Token": app.token})[2])
    assert next(p for p in got["plugins"] if p["id"] == "example")["proposals"][0]["art"] is True
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{url}&t={app.token}", timeout=10) as r:  # as an <img> asks
        assert r.status == 200 and r.headers["Content-Type"] == "image/jpeg" and r.read() == jpg.read_bytes()
    assert req(url)[0] == 403  # still not without the token
    outside = places[1] / "outside.jpg"
    outside.write_bytes(jpeg((40, 40)))
    not_a_jpeg = host.state_dir / "covers" / "fake.jpg"
    not_a_jpeg.write_bytes(b"GIF89a not a jpeg")
    big = host.state_dir / "covers" / "big.png"
    big.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(MAX_ART))
    gif = host.state_dir / "covers" / "a.gif"
    gif.write_bytes(b"GIF89a")
    for f in (outside, not_a_jpeg, big, gif, host.state_dir / "covers" / ".." / ".." / ".." / "app.port", "nope.png"):
        answer["f"] = f
        assert req(url, headers={"X-Token": app.token})[0] == 404, f
    monkeypatch.setattr(type(example), "art", lambda self, host, prop: 1 / 0)
    assert req(url, headers={"X-Token": app.token})[0] == 404  # a failing hook costs only its picture
    assert req("/api/plugin_art?plugin=example&id=../x", headers={"X-Token": app.token})[0] == 404
    assert req("/api/plugin_art?plugin=nope&id=" + pid, headers={"X-Token": app.token})[0] == 404


def test_the_example_plugin_is_registered_only_when_asked(monkeypatch):
    from pomona import plugins

    assert [c.id for c in plugins.BUILTIN] == [
        "explicit",
        "tags",
        "phones",
        "convert",
        "archive",
        "ai_matching",
        "auto_import",
        "purchases",
    ]
    assert REGISTRY.get("example") is None
    monkeypatch.setenv("POMONA_EXAMPLE_PLUGIN", "1")
    plugins.register_builtin()
    try:
        assert REGISTRY.get("example") is not None
        plugins.register_builtin()  # twice: still once
        assert [p.id for p in REGISTRY.plugins()].count("example") == 1
    finally:
        REGISTRY.unregister("example")


def test_a_plans_file_that_cant_be_opened_is_never_saved_over(example, monkeypatch, caplog):
    """5 Dec 2026 (code review): proposals.json that couldn't be opened for a moment counted as none, and the next
    save wrote over the waiting plans. Now they are read when the file opens again, and kept."""
    from pomona.core import fsutil
    from pomona.plugins import runtime

    f = config.DATA / "plugins" / "example" / "proposals.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    pid = "p_20261205_101500_abcdef"
    f.write_text(json.dumps([{"id": pid, "key": "k1", "title": "Waiting", "summary": "", "steps": [], "kind": "x"}]))
    before = f.read_text(encoding="utf-8")
    real = fsutil.read_text
    busy = {"on": True}

    def locked(path, *a, **k):
        if Path(path) == f and busy["on"]:
            raise PermissionError("in use by another program")
        return real(path, *a, **k)

    monkeypatch.setattr(fsutil, "read_text", locked)
    st = runtime.Store("example")
    assert st.all() == [] and "can't be read now" in caplog.text
    st.save()
    assert f.read_text(encoding="utf-8") == before and "were not saved" in caplog.text
    busy["on"] = False
    assert [p.id for p in st.all()] == [pid]  # read once it opens
    st.save()
    assert [d["id"] for d in json.loads(f.read_text(encoding="utf-8"))] == [pid]


def test_every_own_plugins_window_folder_ships_with_a_source_install():
    """Each of Pomona's own plugins with a ui folder has it in pyproject's package-data, so a source install (pip)
    carries its window files as the Windows build does (plugins.shipped). AI album matching's was missing
    (15 Dec 2026)."""
    import tomllib

    from conftest import ROOT

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]
    folders = sorted(p.parent.name for p in (ROOT / "pomona" / "plugins").glob("*/ui") if p.is_dir())
    assert folders
    for name in folders:
        assert f"plugins/{name}/ui/*" in data["pomona"], name
