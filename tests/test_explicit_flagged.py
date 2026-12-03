"""Explicit content in Cleanup, on its own (3 Dec 2026): the songs an import flagged as maybe explicit and left in its
folder unscanned become a plan in the plugin's Cleanup tab, one per import, to scan just those songs; with the
plugin's hands-off on the scan starts as soon as the plan is found. imports.flagged finds them: from an import stopped
for review (its review), and from one sent but kept in its folder by filing (its checks and tag report). Offline,
with the fake worker and a stubbed lyrics screen."""

import time
from pathlib import Path

import pytest

from helpers_explicit import install_fake_worker
from pomona import cleanup, config, imports, jobs, server
from pomona.plugins.explicit_content import ExplicitContent
from pomona.plugins.explicit_content.explicit import service
from test_explicit_review import _send, incoming, rec_for  # noqa: F401 - incoming is a fixture

LOUD = "02 Loud Song.mp3"


def _app():
    return server.App(fake=True, watch=False)


def _plans(app):
    return list(app.plugins.store("explicit").all())


def test_the_plugin_lives_in_cleanup_and_looks_for_flagged_songs():
    assert ExplicitContent.place == "cleanup" and ExplicitContent.watch_every >= 5
    assert ExplicitContent.cleanup_tools[0].replaces == ("flags",)


def test_a_send_kept_in_its_folder_names_its_flagged_songs_and_their_reasons(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    j = _send(incoming)
    assert j.verdict == "PASS" and incoming.is_dir()  # sent, and kept in new: its flagged song isn't settled
    [got] = imports.flagged(jobs.Manager())
    assert got["uid"] == j.uid and got["folder"] == str(incoming) and got["files"] == [LOUD]
    assert got["album"] == "Album One" and any("Loud Song" in r for r in got["reasons"])


def test_an_import_stopped_for_review_names_its_flagged_songs_from_its_review(incoming, sim_ipod):  # noqa: F811
    j = _send(incoming, auto=True)
    assert j.verdict == "REVIEW"
    [got] = imports.flagged(jobs.Manager())
    assert got["uid"] == j.uid and got["files"] == [LOUD] and any("Loud Song" in r for r in got["reasons"])


def test_a_dismissed_import_a_folder_gone_and_a_later_import_of_the_folder_count_as_settled(incoming, sim_ipod):  # noqa: F811
    first = _send(incoming, auto=True)
    m = jobs.Manager()
    assert [x["uid"] for x in imports.flagged(m)] == [first.uid]
    assert imports.dismiss(m, first.uid)
    assert imports.flagged(m) == []  # dismissed
    second = _send(incoming, auto=True)
    assert [x["uid"] for x in imports.flagged(m)] == [second.uid]  # the latest import of the folder counts
    incoming.rename(incoming.with_name("Moved Away"))
    assert imports.flagged(m) == []  # its folder is gone


def test_a_flagged_song_not_scanned_becomes_one_plan_that_waits_for_go(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    app = _app()
    assert app.plugins.look("explicit") == 1
    [plan] = _plans(app)
    assert plan.state == "waiting" and plan.kind == "scan" and plan.origin == "found"
    assert plan.params == {"folder": str(incoming), "files": [LOUD]}
    assert plan.title.startswith("Scan 1 flagged song of ") and plan.title.endswith("Album One")
    assert "Loud Song" in plan.summary and app.jobs.list_jobs() == []
    assert app.plugins.look("explicit") == 0  # the same songs are never proposed twice
    [st] = [p for p in app.plugins.status() if p["id"] == "explicit"]
    assert st["waiting"] == 1 and st["place"] == "cleanup"
    tool = cleanup.view(server._cleanup_context(app))[0]
    assert tool["id"] == "explicit" and tool["plugin"] == "explicit"
    assert tool["badge"] == 1  # the plan waiting for Go, in the tab's badge (no word to listen to, no song to flag)


def test_with_hands_off_the_scan_starts_on_its_own_and_its_results_wait_in_the_queue(
    incoming,  # noqa: F811
    sim_ipod,
    tmp_path,
    monkeypatch,
):
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    config.save_settings({"plugins": {"explicit": {"enabled": True, "hands_off": True}}})
    app = _app()
    assert app.plugins.look("explicit") == 1
    [plan] = _plans(app)
    assert plan.state == "approved" and plan.by == "hands-off"
    job = app.jobs.get_job(plan.jobs[0]["id"])
    end = time.time() + 30
    while job.state in jobs.ACTIVE and time.time() < end:
        time.sleep(0.05)
    assert job.kind == "explicit.scan" and job.state == "done", job.log[-5:]
    assert job.params["files"] == [LOUD]
    status = service.songs(incoming, [LOUD])["songs"][0]["status"]
    assert status != "not_scanned"  # scanned: what the scan found is in the listening queue
    assert app.plugins.look("explicit") == 0  # and nothing more to propose


def test_no_plan_while_the_audio_scan_is_off_or_not_set_up(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch, on=False)
    _send(incoming, auto=True)
    app = _app()
    assert app.plugins.look("explicit") == 0  # off: a scan would check Apple's flag and the lyrics again only
    config.save_settings({"explicit_scan": True, "explicit_worker": str(tmp_path / "nowhere.py")})
    assert app.plugins.look("explicit") == 0  # on, but no worker


def test_a_song_scanned_already_or_being_scanned_is_not_proposed(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    rec_for(incoming / LOUD, "clean")
    assert _app().plugins.look("explicit") == 0


def test_with_the_plugin_off_nothing_looks(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    config.save_settings({"plugins": {"explicit": {"enabled": False}}})
    app = _app()
    with pytest.raises(ValueError):
        app.plugins.look("explicit")
    assert all(p["id"] != "explicit" for p in app.plugins.status())


def test_the_settings_group_has_the_switch_that_starts_scans_on_their_own():
    ui = Path(__file__).resolve().parent.parent / "pomona" / "plugins" / "explicit_content" / "ui"
    js = (ui / "explicit.js").read_text(encoding="utf-8")
    assert 'id="xp-auto"' in js and "Scan flagged songs on their own" in js
    assert "setSave({plugins: {explicit: {hands_off: e.target.checked}}})" in js
    assert "Songs an import flags as maybe explicit show up here to scan." in js
