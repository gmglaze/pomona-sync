"""The Auto-import plugin (pomona/plugins/auto_import, 15 Dec 2026): the incoming folder as a plugin.
Off for a new install and on, once, for an install that used the incoming folder before. Off, Pomona has no incoming
folder: nothing reads it, no ready check asks Apple, Activity has no Ready to import, nothing is filed, a dropped zip
is extracted into Pomona's own folder, and drag and drop, Import, the command line and the inbox import as ever. On
again, everything is back and the kept answers are reused."""

import json
import threading
import time
from pathlib import Path

import pytest

from pomona import activity, config, jobs, server, zips
from pomona.plugins import REGISTRY, registry
from pomona.plugins.auto_import import AutoImport, readycheck, routes
from pomona.plugins.base import Plugin, SentAlbum
from sim import album_folder


@pytest.fixture
def music(tmp_path):
    """music with new (the incoming folder, one album waiting) and done; Apple's catalogue and lyrics off (offline)."""
    root = tmp_path / "music"
    (root / "done").mkdir(parents=True)
    album_folder(root / "new" / "Waiting", ["First Song"], album="Waiting", album_artist="Some Artist")
    offline = {"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}
    config.RULES.write_text(json.dumps({"library_roots": [str(root)], **offline}), encoding="utf-8")
    return root


def folders(music, on=True):
    """The incoming and done folders and filing, as an install that used them has them."""
    config.save_settings({"file_from": str(music / "new"), "file_to": str(music / "done"), "file_done": on})


def switch(on):
    config.save_settings({"plugins": {"auto_import": {"enabled": on}}})


def ready(rows):
    return [r for r in rows if r["group"] == "ready"]


# ---- off for a new install ----------------------------------------------------------------------------------------
@pytest.mark.auto_import_off
def test_a_new_install_has_it_off_and_no_incoming_folder(api, music):
    app, _port, req = api
    assert (
        REGISTRY.get("auto_import").name == "Auto-import"
        and not registry.config_of(REGISTRY.get("auto_import")).enabled
    )
    h = {"X-Token": app.token}
    assert req("/api/plugin/auto_import/incoming", headers=h)[0] == 404  # no New view route
    assert req(f"/api/plugin/auto_import/art/{'0' * 16}?t={app.token}")[0] == 404
    assert req("/static/plugins/auto_import/ui/ready.js")[0] == 404  # nothing of it in the window
    assert "auto_import" not in [p["id"] for p in app.status()["plugins"]]
    assert ready(json.loads(req("/api/activity", headers=h)[2])) == []
    assert registry.after_send is not None and registry.zip_folder() is None


def test_switched_off_nothing_reads_the_incoming_folder_and_no_ready_check_runs(api, music, monkeypatch):
    app, _port, req = api
    folders(music)
    switch(False)
    read = []
    monkeypatch.setattr(routes.listing, "waiting", lambda *a, **k: read.append(a) or {})
    monkeypatch.setattr(readycheck, "checker", lambda *a, **k: read.append("check"))
    rows = json.loads(req("/api/activity", headers={"X-Token": app.token})[2])
    assert ready(rows) == [] and read == []
    assert not any(t.name == "ready-check" for t in threading.enumerate())
    assert app.plugins.ready_rows() == [] and Path(config.DATA / "ready_check.json").exists() is False


def test_switched_off_a_finished_album_is_not_filed(music, sim_ipod):
    folders(music)
    switch(False)
    src = album_folder(music / "new" / "Album One", ["First Song"])
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert src.is_dir() and not (music / "done" / "Album One").exists()
    assert "filed" not in j.result


def test_switched_on_it_is_filed_as_before(music, sim_ipod):
    folders(music)
    src = album_folder(music / "new" / "Album One", ["First Song"])
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.result["filed"] == {"moved_to": str(music / "done" / "Album One"), "why": None}
    assert not src.exists()


@pytest.mark.auto_import_off
def test_with_it_off_a_drop_and_import_still_import_an_album(music, sim_ipod):
    src = album_folder(music / "elsewhere" / "Dropped", ["First Song"], album="Dropped", album_artist="Some Artist")
    app = server.App(fake=False, watch=False)
    out = app.drop({"paths": [str(src)]})  # what dragging the album in, and Import, do
    end = time.time() + 30
    j = app.jobs.get_job(out["jobs"][0]["id"])
    while j.state not in ("done", "failed", "cancelled") and time.time() < end:
        time.sleep(0.05)
    assert j.kind == "send" and j.state == "done" and j.verdict == "PASS", j.error
    assert src.is_dir()  # imported where it is: nothing filed, nothing moved


def test_a_dropped_zip_goes_to_the_incoming_folder_only_while_the_plugin_is_on(music):
    folders(music)
    assert zips.destination() == (music / "new", "the incoming folder")
    switch(False)
    assert zips.destination()[0] == config.UNZIPPED and "set an incoming folder" in zips.destination()[1]
    switch(True)
    config.save_settings({"file_from": ""})
    assert zips.destination()[0] == config.UNZIPPED  # on, but no folder set: as before


def test_the_incoming_and_done_folders_are_still_looked_in_for_local_copies_when_it_is_off(music):
    from pomona import localcopies

    folders(music)
    switch(False)
    assert {str(music / "new"), str(music / "done")} <= {str(p) for p in localcopies.music_roots()}


def test_convert_to_mp3_uses_the_incoming_folder_only_while_auto_import_is_on(music):
    from pomona.plugins.convert_mp3 import plan

    folders(music)
    assert plan.destination({}) == music / "new"
    switch(False)
    assert plan.destination({}) is None
    assert plan.destination({"folder": str(music / "done")}) == music / "done"  # its own folder, as ever


# ---- on for an install that used the incoming folder -------------------------------------------------------------
def test_it_starts_on_for_an_install_with_an_incoming_folder_or_filing_on_and_off_for_one_without(music):
    p = AutoImport()
    assert p.starts_on() == ""  # a new install
    config.save_settings({"file_done": True})
    assert "filing" in p.starts_on()
    config.save_settings({"file_done": False, "file_from": str(music / "new")})
    assert "incoming folder" in p.starts_on()


def _first_start(stored):
    config.SETTINGS.write_text(json.dumps(stored), encoding="utf-8")
    registry.first_start()
    return registry.config_of(REGISTRY.get("auto_import")).enabled


@pytest.mark.auto_import_off
def test_the_first_start_switches_it_on_once_for_an_install_that_used_it(music):
    assert _first_start({"file_from": str(music / "new"), "file_to": str(music / "done"), "file_done": True}) is True
    stored = json.loads(config.SETTINGS.read_text(encoding="utf-8"))
    assert stored["plugins"]["auto_import"]["enabled"] is True and stored["file_from"] == str(music / "new")  # kept
    switch(False)  # the owner switches it off: the next start leaves it so
    registry.first_start()
    assert registry.config_of(REGISTRY.get("auto_import")).enabled is False


@pytest.mark.auto_import_off
def test_the_first_start_leaves_it_off_for_a_new_install_and_for_one_that_never_used_it(music):
    assert _first_start({}) is False
    assert _first_start({"theme": "midnight", "file_from": "", "file_done": False}) is False
    assert json.loads(config.SETTINGS.read_text(encoding="utf-8"))["plugins"]["auto_import"]["enabled"] is False


def test_its_settings_stay_at_the_top_of_settings_json_where_they_were(music):
    folders(music)
    saved = json.loads(config.SETTINGS.read_text(encoding="utf-8"))
    assert (
        saved["file_from"] == str(music / "new")
        and saved["file_done"] is True
        and "settings" not in saved["plugins"].get("auto_import", {})
    )
    c = registry.config_of(REGISTRY.get("auto_import"))
    assert c.settings == {"file_from": str(music / "new"), "file_to": str(music / "done"), "file_done": True}
    with pytest.raises(ValueError, match=r"file_to.*inside one of the music folders"):
        config.save_settings({"file_to": str(music.parent)})


# ---- switching off and on again -----------------------------------------------------------------------------------
def test_switched_off_the_check_stops_asking_apple_and_on_again_its_kept_answers_are_reused(api, music, monkeypatch):
    app, _port, req = api
    folders(music, on=False)
    config.RULES.write_text(json.dumps({"library_roots": [str(music)]}), encoding="utf-8")  # the catalogue on
    h = {"X-Token": app.token}
    asked = []
    release = threading.Event()

    def lookup(folder):
        asked.append(folder.name)
        release.wait(5)
        return {"state": readycheck.FOUND, "name": folder.name}

    check = readycheck.checker(app.plugins)
    check._lookup = lookup
    album_folder(music / "new" / "Second", ["Song"], album="Second", album_artist="Some Artist")
    req("/api/activity", headers=h)  # two albums to check: the first is being asked about
    end = time.time() + 5
    while not asked and time.time() < end:
        time.sleep(0.02)
    assert len(asked) == 1
    switch(False)  # off while it waits: the second is never asked, and the thread ends
    release.set()
    assert check.settle(10) and len(asked) == 1
    assert readycheck.checker(app.plugins) is check  # the same check, with what it kept
    first = check.known_of(music / "new" / asked[0])
    assert first and first["state"] == readycheck.FOUND
    switch(True)
    assert check.known_of(music / "new" / asked[0]) == first  # reused, not asked about again
    check._lookup = lambda f: {"state": readycheck.FOUND, "name": f.name}
    rows = json.loads(req("/api/activity", headers=h)[2])
    assert check.settle(10)
    rows = json.loads(req("/api/activity", headers=h)[2])
    assert sorted(r["title"] for r in ready(rows) if r["state"] == "new") == ["Second", "Waiting"]
    assert len(asked) == 1 or asked.count(asked[0]) == 1


def test_switched_on_again_the_new_view_and_ready_to_import_are_back(api, music):
    app, _port, req = api
    folders(music, on=False)
    h = {"X-Token": app.token}
    switch(False)
    assert (
        req("/api/plugin/auto_import/incoming", headers=h)[0] == 404
        and ready(json.loads(req("/api/activity", headers=h)[2])) == []
    )
    switch(True)
    out = json.loads(req("/api/plugin/auto_import/incoming", headers=h)[2])
    assert [a["name"] for a in out["albums"]] == ["Waiting"] and out["set"] is True
    rows = json.loads(req("/api/activity", headers=h)[2])
    assert [r["title"] for r in ready(rows)] == ["Waiting"]
    assert ready(rows)[0]["plugin"] == "auto_import" and ready(rows)[0]["cover"].startswith(
        "/api/plugin/auto_import/art/"
    )
    assert req("/static/plugins/auto_import/ui/ready.js")[0] == 200
    assert activity.summary(app.jobs, app.plugins) == {"need": 0, "running": 0}  # the badge never reads the folder


# ---- the generic hooks it uses ---------------------------------------------------------------------------------
def test_only_pomonas_own_plugins_may_use_the_hooks_it_made_for_the_app():
    for hook in ("after_send", "zip_folder", "activity_rows"):

        class Outside(Plugin):
            id, name, description = "outside", "Outside", "Uses a hook of Pomona's own"

        setattr(Outside, hook, lambda self, *a: None)
        with pytest.raises(ValueError, match=f"{hook}"):
            REGISTRY.register(Outside(), source="C:/plugins/outside")
        assert "outside" not in {p.id for p in REGISTRY.plugins()}


def test_after_send_gives_each_key_to_the_first_plugin_and_a_failure_adds_nothing(music, monkeypatch):
    class Sent(Plugin):
        id, name, description = "sent", "Sent", "Adds to a send's result"
        part_of_pomona = True

        def after_send(self, sent, settings):
            return {"filed": {"moved_to": "x"}, "more": 1}

    folders(music)
    REGISTRY.register(Sent())
    try:
        switch(True)
        config.save_settings({"plugins": {"sent": {"enabled": True}}})
        job = jobs.Job("send", "Send", {"folder": str(music / "new" / "Waiting")})
        sent = SentAlbum(job, jobs.Manager(), music / "new" / "nothing", None, (), main=True)
        got = registry.after_send(sent)
        assert (
            got == {"filed": {"moved_to": "x"}, "more": 1} or got["more"] == 1
        )  # Auto-import (first) has nothing to file
        monkeypatch.setattr(Sent, "after_send", lambda self, sent, settings: 1 / 0)
        assert "more" not in registry.after_send(sent)
    finally:
        REGISTRY.unregister("sent")


def test_activity_rows_are_made_whole_and_only_for_the_ready_group(api, music, monkeypatch):
    app, _port, _req = api

    def rows(self, host):
        return [
            {"id": "a:1", "group": "ready", "title": "One", "state": "x"},
            {"id": "a:1", "group": "ready", "title": "Twice"},
            {"id": "b:2", "group": "need", "title": "Wrong group"},
            {"title": "No id"},
            "no",
        ]

    monkeypatch.setattr(AutoImport, "activity_rows", rows)
    got = app.plugins.ready_rows()
    assert [(r["id"], r["title"], r["plugin"], r["group"]) for r in got] == [("a:1", "One", "auto_import", "ready")]
    assert (
        got[0]["source"] == {"id": "auto_import", "name": "Auto-import"}
        and got[0]["actions"] == []
        and got[0]["when"] == 0.0
    )

    monkeypatch.setattr(AutoImport, "activity_rows", lambda self, host: 1 / 0)
    try:
        assert app.plugins.ready_rows() == []  # the plugin's problem, not Activity's
    finally:
        REGISTRY._off.pop("auto_import", None)  # a failing hook switches the plugin off for the run: undo it
