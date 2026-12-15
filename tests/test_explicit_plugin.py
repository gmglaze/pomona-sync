"""Explicit content as one of Pomona's own plugins (docs/explicit-plugin-design.html): how an install is switched over
(on for one that used it before, off for a new one, decided once and then the owner's), and the base app with the
plugin switched off: no routes, no jobs, no filing gate, no Settings group or Cleanup tool, no album checks of its
own, while sends, filing, the EXPLICIT for an album Apple sells only as explicit, the tag rules and the iPod's explicit
flags work as for any album. Made-up songs only, offline."""

import json
import time

import pytest
from mutagen.id3 import ID3, TALB, TCON, TIT2, TPE1, TPE2, TRCK

from conftest import make_track
from helpers_explicit import install_fake_worker
from pomona import cleanup, config, inbox, jobs, plugins, server
from pomona.cleanup import Context
from pomona.core import albumcheck, tagclean
from pomona.jobs import album as album_job
from pomona.plugins import registry
from pomona.plugins.auto_import import filing
from pomona.plugins.explicit_content.explicit import gate, record, service
from pomona.plugins.explicit_content.workersetup import layout
from test_albumcheck import album, apple_album, run, stubs  # noqa: F401 - stubs is a fixture

# Most of these start as a new install does: nothing stored, so the plugin is off
pytestmark = pytest.mark.explicit_off

OWN = "/api/plugin/explicit"


def _stored() -> dict:
    return json.loads(config.SETTINGS.read_text(encoding="utf-8"))


def _switch(on: bool) -> None:
    config.save_settings({"plugins": {"explicit": {"enabled": on}}})


def _on() -> bool:
    return any(p.id == "explicit" for p, _c in registry.enabled())


def _first_start() -> list[str]:
    """What the first start decided for this plugin (Pomona's other own plugins decide for themselves)."""
    return [line for line in registry.first_start() if line.startswith("Explicit content")]


# ---- switching an existing install over ----------------------------------------------------------------------------


def test_a_new_install_starts_with_it_off_decided_once():
    assert _first_start() == ["Explicit content starts switched off"]
    assert _stored()["plugins"]["explicit"] == {"enabled": False} and not _on()
    assert _first_start() == []  # decided: the owner's switch from now on


def _sent_before():
    config.REPORTS.mkdir(parents=True, exist_ok=True)
    (config.REPORTS / "send_20261101_101500_a1b2c3.json").write_text("{}", encoding="utf-8")


def _tag_backup():
    (config.REPORTS / "tag_backups" / "20261101_101500").mkdir(parents=True)


def _scan_on():
    config.save_settings({"explicit_scan": True})


def _worker_made():
    layout.claim(layout.default())


def _records():
    service.store().save(record.new("ab" * 32, config.DATA / "x.mp3"))


@pytest.mark.parametrize(
    "sign, why",
    [
        (_sent_before, "it has imported albums before"),
        (_tag_backup, "it has imported albums before"),
        (_scan_on, "the audio scan is switched on"),
        (_worker_made, "Set up audio scan made a worker"),
        (_records, "the explicit-content pipeline has records"),
    ],
    ids=["a send", "a tag backup", "the scan switched on", "a worker set up", "pipeline records"],
)
def test_an_install_that_used_it_before_starts_with_it_on(sign, why):
    sign()
    assert _first_start() == [f"Explicit content starts switched on: {why}"]
    assert _stored()["plugins"]["explicit"] == {"enabled": True} and _on()


@pytest.mark.parametrize("owner", [False, True])
def test_the_owners_switch_stands_whatever_the_signs_say(owner):
    _switch(owner)
    _sent_before()
    _scan_on()
    assert _first_start() == [] and _on() is owner


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", "null"])
def test_nothing_is_decided_while_the_settings_cant_be_read(text):
    _sent_before()
    config.SETTINGS.write_text(text, encoding="utf-8")
    assert _first_start() == []
    assert config.SETTINGS.read_text(encoding="utf-8") == text  # never written over


def test_its_settings_are_kept_where_they_always_were():
    config.SETTINGS.write_text(json.dumps({"explicit_python": "C:\\Worker\\python.exe", "theme": "forest"}), "utf-8")
    registry.first_start()
    s = _stored()
    assert s["explicit_python"] == "C:\\Worker\\python.exe" and s["theme"] == "forest"
    assert "settings" not in s["plugins"]["explicit"]  # never copied under the plugin's own entry


@pytest.fixture
def used_before():
    """An install that has sent an album, as it is before the update that makes explicit content a plugin."""
    _sent_before()


def test_the_app_decides_at_start_up(used_before, api):
    app, _port, req = api
    assert _stored()["plugins"]["explicit"] == {"enabled": True} and _on()
    assert req(f"{OWN}/queue", headers={"X-Token": app.token})[0] == 200


def test_the_command_line_decides_too(used_before, monkeypatch):
    from pomona import cli

    monkeypatch.setattr(cli.jobs, "Manager", lambda **k: object())
    cli._mgr()
    assert _stored()["plugins"]["explicit"] == {"enabled": True}


# ---- switched off: nothing of its own runs --------------------------------------------------------------------------


def test_its_routes_say_it_is_switched_off(api):
    app, _port, req = api
    tok = {"X-Token": app.token, "Content-Type": "application/json"}
    for path in ("queue", "setup", f"probe/{'a' * 64}/c1_mute_0.mp3"):
        code, _h, text = req(f"{OWN}/{path}?t={app.token}")
        assert code == 404 and "Explicit content is switched off" in text, path
    for path in ("decide", "songs", "ping", "setup", "remove_worker"):
        code, _h, text = req(f"{OWN}/{path}", data=b"{}", headers=tok)
        assert code == 404 and "Explicit content is switched off" in text, path
    for old in ("/api/explicit", "/api/explicit_setup"):
        assert req(old, headers=tok)[0] == 404  # the routes before it was a plugin are gone, on or off
    assert req("/api/explicit_decide", data=b"{}", headers=tok)[0] == 404


def test_its_jobs_are_refused_by_their_names_old_and_new(api, tmp_path):
    app, _port, req = api
    hdr = {"X-Token": app.token, "Content-Type": "application/json"}
    for kind in ("explicit.scan", "explicit_scan", "explicit.clean", "explicit_clean"):
        body = json.dumps({"kind": kind, "folder": str(tmp_path)}).encode()
        code, _h, text = req("/api/plugin_job", data=body, headers=hdr)
        assert code == 400 and "Explicit content is switched off in Settings" in text, kind
    assert app.jobs.list_jobs() == []


def test_the_inbox_refuses_them_too(api, tmp_path):
    app, _port, _req = api
    config.save_settings({"automation_inbox": True})
    box, outbox = inbox.folders()
    box.mkdir(parents=True, exist_ok=True)
    r = {"token": app.token, "id": "x", "kind": "explicit_scan", "body": {"folder": str(tmp_path)}}
    (box / "x.json").write_text(json.dumps({**r, "created": time.time()}), encoding="utf-8")
    inbox.Inbox(app).poll_once()
    out = json.loads((outbox / "x.json").read_text(encoding="utf-8"))
    assert out["state"] == "refused" and app.jobs.list_jobs() == []


def test_a_job_queued_by_its_old_name_before_it_was_switched_off_fails_and_says_why():
    j = jobs.Job("explicit_scan", "Scan", {"folder": "x"}, device=False)
    assert j.kind == "explicit.scan"  # its name as the queue knows it now
    done = jobs.Manager().run_now(j)
    assert done.state == "failed" and "switched off" in (done.error or ""), done.log[-3:]


def test_the_window_gets_no_scripts_settings_group_or_cleanup_tool(api):
    app, _port, req = api
    assert all(p["id"] != "explicit" for p in app.status()["plugins"])  # so the window loads none of its files
    listed = json.loads(req("/api/plugins", headers={"X-Token": app.token})[2])["plugins"]
    [own] = [p for p in listed if p["id"] == "explicit"]
    assert own["enabled"] is False and "status" not in own  # listed in Settings, to be switched on
    assert req("/static/plugins/explicit/ui/explicit.js")[0] == 404
    tools = json.loads(req("/api/cleanup", headers={"X-Token": app.token})[2])
    assert [t["id"] for t in tools] == ["flags", "covers", "duplicates", "health"]  # the iPod's flags stay
    assert [t.id for t in cleanup.shown()] == ["flags", "covers", "duplicates", "health"]
    page = req("/")[2]
    assert "explicit.js" not in page and "flagged.js" not in page and '<script src="/static/flags.js">' in page
    # its Settings group comes only from its own script, and Settings shows a plugin's group only while it is on
    settings_js = req("/static/settings.js")[2]
    assert 'settingsGroup("explicit"' not in settings_js and "Explicit content" not in settings_js.split("*/", 1)[1]
    assert "return [...SET_GROUPS].filter(([, g]) => !g.plugin || on.has(g.plugin));" in settings_js
    _switch(True)
    assert 'settingsGroup("explicit", {' in req("/static/plugins/explicit/ui/explicit.js")[2]


def test_no_filing_gate_no_album_checks_and_no_ffmpeg_folder_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "holds", lambda folder, names: "it would hold the folder")
    assert filing.gates(tmp_path, ["01 Song.mp3"]) == ""
    assert plugins.album_contributors() == [] and album_job.contributors() == []
    config.save_settings({"explicit_ffmpeg": str(tmp_path)})
    assert plugins.program_folders("ffmpeg") == []
    _switch(True)  # and once it is on, each of them is asked
    assert filing.gates(tmp_path, ["01 Song.mp3"]) == "it would hold the folder"
    assert [c.id for c in album_job.contributors()] == ["explicit"]
    assert plugins.program_folders("ffmpeg") == [str(tmp_path)]


# ---- switched off: what stays in the base app -----------------------------------------------------------------------


def test_explicit_is_still_added_for_an_album_apple_sells_only_as_explicit(tmp_path, stubs):  # noqa: F811
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)])
    stubs(apple_album({1: ("First Song", "explicit"), 2: ("Second Song", "notExplicit")}))
    opts, s, log = run(src)
    assert opts["explicit"] == [1] and s["flags"] == []
    assert "EXPLICIT added to 1 track(s) (01)" in log


def test_an_album_apple_sells_both_ways_is_left_alone_without_it(tmp_path, stubs):  # noqa: F811
    src = album(tmp_path / "a", [(1, "First Song", None, None), (2, "Second Song", None, None)])
    stubs(apple_album({1: ("First Song", "explicit"), 2: ("Second Song", "notExplicit")}, explicit=True, clean=True))
    opts, s, _log = run(src)
    assert opts["explicit"] == [] and s["flags"] == []  # flags for these are the plugin's


@pytest.mark.parametrize(
    "title, marked, out_title, out_file, advisory",
    [
        ("Loud Song", True, "Loud Song EXPLICIT", "02 Some Artist - Loud Song EXPLICIT.mp3", "1"),
        ("Loud Song EXPLICIT", False, "Loud Song EXPLICIT", "02 Some Artist - Loud Song EXPLICIT.mp3", "1"),
        ("Loud Song CLEAN", False, "Loud Song CLEAN", "02 Some Artist - Loud Song CLEAN.mp3", "2"),
        ("Loud Song", False, "Loud Song", "02 Some Artist - Loud Song.mp3", None),
    ],
)
def test_the_tag_rules_hold_without_it(tmp_path, title, marked, out_title, out_file, advisory):
    src, out = tmp_path / "src", tmp_path / "out"
    name = "02 Some Artist - Loud Song.mp3" if "CLEAN" not in title else "02 Some Artist - Loud Song CLEAN.mp3"
    tags = [TIT2(text=title), TPE1(text="Some Artist"), TPE2(text="Some Artist"), TALB(text="Release 12")]
    make_track(src, name, [*tags, TRCK(text="02"), TCON(text="Pop")])
    checks = {"titles": {}, "explicit": [2] if marked else []}
    opts = albumcheck._cleaner_options({}, {"album_artist": "Some Artist"}, checks, None, False)
    rep = tagclean.clean_album(src, out, opts)
    (t,) = rep["tracks"]
    tags = ID3(out / t["out_file"])
    assert (t["out_file"], str(tags["TIT2"])) == (out_file, out_title)
    assert (str(tags["TXXX:ITUNESADVISORY"]) if "TXXX:ITUNESADVISORY" in tags else None) == advisory


def test_the_ipods_explicit_flags_are_set_without_it(sim_ipod):
    sim_ipod.add_album(tracks=["Loud Song EXPLICIT", "Loud Song CLEAN", "Quiet Song"])
    j = jobs.Manager().run_now(jobs.Job("flag_explicit", "Flag", {}))
    assert j.verdict == "PASS" and j.result == {"flagged": 2, "of": 2}, j.log[-3:]
    assert {t["title"]: t["content_rating"] for t in sim_ipod.tracks()} == {
        "Loud Song EXPLICIT": 1,
        "Loud Song CLEAN": 2,
        "Quiet Song": 0,
    }
    ctx = Context(library={"songs": [{"title": "Loud Song EXPLICIT", "flag": 1}]})
    assert cleanup.get("flags").state(ctx)["on"] is True


@pytest.fixture
def incoming(tmp_path, monkeypatch):
    """Filing on, the lyrics screen on in the rules (it would flag "Loud Song"), the catalogue off; the audio scan
    switched on and a worker set up: everything that would hold the album while the plugin is on."""
    from pomona.plugins.explicit_content import lyricscheck
    from sim import album_folder
    from test_explicit_review import NOT_FOUND, STRONG, roots

    root = tmp_path / "Music"
    (root / "new").mkdir(parents=True)
    (root / "done").mkdir()
    roots(tmp_path, catalog={"enabled": False}, lyrics_check={"enabled": True})
    config.save_settings({"file_done": True, "file_from": str(root / "new"), "file_to": str(root / "done")})
    asked = []

    def check(artist, title, *a):
        asked.append(title)
        return dict(STRONG if title == "Loud Song" else NOT_FOUND)

    monkeypatch.setattr(lyricscheck, "check", check)
    install_fake_worker(tmp_path, monkeypatch)
    _switch(False)
    src = album_folder(root / "new" / "Album One", ["First Song"])
    album_folder(src, ["Loud Song"], first=2, repeat=2)
    return src, asked


def test_a_send_is_filed_as_for_any_album(incoming, sim_ipod, tmp_path):
    src, asked = incoming
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.verdict == "PASS", j.log[-4:]
    assert j.result["filed"]["moved_to"] and (tmp_path / "Music" / "done" / "Album One" / "02 Loud Song.mp3").exists()
    assert asked == []  # the lyrics screen is the plugin's
    assert {t["title"] for t in sim_ipod.tracks("Album One")} == {"First Song", "Loud Song"}
    assert service.store().all() == []  # and nothing was scanned


def test_the_same_send_with_it_on_holds_the_album_for_a_decision(incoming, sim_ipod):
    src, asked = incoming
    _switch(True)
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.verdict == "PASS" and src.is_dir() and asked
    assert "flagged as maybe explicit" in j.result["filed"]["why"]


# ---- packaging -------------------------------------------------------------------------------------------------------


def test_its_window_files_ship_with_a_source_install_and_the_build():
    import tomllib

    from conftest import ROOT

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]
    assert "plugins/explicit_content/ui/*" in data["pomona"]
    p = registry.REGISTRY.get("explicit")
    assert p is not None
    shipped = dict(plugins.shipped())
    for f in (*p.ui_scripts, *p.ui_styles):
        assert f"pomona/plugins/explicit_content/{f}" in shipped
        assert (ROOT / "pomona" / "plugins" / "explicit_content" / f).is_file()
    assert "flag_explicit" in server.API_JOB_KINDS and "flag_explicit" in inbox.JOB_KINDS
