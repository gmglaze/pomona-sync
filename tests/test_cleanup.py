"""The Cleanup view's tools (pomona/cleanup): the registry and its contract; Explicit content, Covers and Duplicates,
in that order, with their state and badges (the words waiting for a listen and the iPod's flags to set, albums
without a cover, albums with duplicates); GET /api/cleanup with the API's usual guards; and the window's Cleanup view,
which took over Needs Attention: always in the sidebar, a tab per tool, each tool's own UI module. Made-up songs and
masked words only."""

import json
import logging
import re
from pathlib import Path

import pytest

from pomona import cleanup, config, inbox, jobs, plugins, server
from pomona.cleanup import covers, duplicates, flags
from pomona.cleanup.registry import CleanupTool, Context, Registry
from pomona.plugins import registry as plugin_registry
from pomona.plugins.explicit_content import cleanup as explicit_tool
from pomona.plugins.explicit_content import routes as explicit_routes
from pomona.plugins.explicit_content.explicit import record, service

UI = Path(server.UI)
OWN_UI = Path(plugins.__file__).parent / "explicit_content" / "ui"  # the Explicit content plugin's window files
SWITCHED_OFF = "audio scan not set up: it is switched off in Settings"


def _tool(tool_id="loudness", kinds=("loudness_scan",), badge=0, **over):
    fields = {
        "id": tool_id,
        "title": tool_id.title(),
        "summary": f"Does {tool_id} things.",
        "job_kinds": kinds,
        "settings_keys": (),
        "ui": tool_id,
        "state": lambda ctx: {"on": True, "ready": True, "note": None, "badge": badge},
    }
    return CleanupTool(**{**fields, **over})


def _candidate(cid, decision=None, action="clean", status="confirmed"):
    c = {
        "id": cid,
        "t0": 12.5,
        "t1": 12.8,
        "label": "f-word",
        "cls": "strong",
        "masked": "f***",
        "action": action,
        "status": status,
        "rule": "predicted",
        "reason": "heard where the lyrics have it",
        "evidence": {
            "reads_agreeing": 2,
            "reads_run": 6,
            "p_max": 0.69,
            "models": ["base"],
            "lyric": "predicted",
            "flags": {},
            "hits": [],
            "apple": None,
        },
        "window": [12.4, 12.9],
    }
    if decision:
        c["decision"] = {"by": "human", "action": decision, "technique": None, "offset_ms": 0, "at": 1.0}
    return c


def _record(sha, *candidates, state="review"):
    rec = record.new(sha, Path("/music/Glass Album") / f"{sha[:4]} Nova - Glass Heart EXPLICIT.mp3")
    rec["state"], rec["stage"], rec["candidates"] = state, "S7", list(candidates)
    service.store().save(rec)
    return rec


# ---- the registry -----------------------------------------------------------------------------------------------


def test_tools_come_back_in_the_order_they_were_registered():
    r = Registry()
    a, b, c = _tool("zeta", ("zeta_scan",)), _tool("alpha", ("alpha_scan", "alpha_apply")), _tool("mid", ())
    for t in (a, b, c):
        assert r.register(t) is t
    assert r.tools() == [a, b, c] and [e["id"] for e in r.view()] == ["zeta", "alpha", "mid"]
    assert r.get("alpha") is b and r.get("nothing") is None


def test_a_name_already_taken_is_refused_and_the_first_tool_stays():
    r = Registry()
    first = r.register(_tool("loudness"))
    with pytest.raises(ValueError, match="already registered"):
        r.register(_tool("loudness", ("other_scan",), summary="Another one."))
    assert r.tools() == [first]


def test_a_job_kind_belongs_to_one_tool():
    r = Registry()
    r.register(_tool("loudness", ("loudness_scan", "shared_apply")))
    with pytest.raises(ValueError, match=r"shared_apply \(loudness\)"):
        r.register(_tool("silence", ("silence_scan", "shared_apply")))
    assert [t.id for t in r.tools()] == ["loudness"]


@pytest.mark.parametrize(
    "over, error",
    [
        ({"id": "Loud Ness"}, "id must be"),
        ({"id": "../x"}, "id must be"),
        ({"id": ""}, "id must be"),
        ({"ui": "ui/loud.js"}, "ui must be"),
        ({"title": " "}, "title must be text"),
        ({"summary": ""}, "summary must be text"),
        ({"job_kinds": ["loudness_scan"]}, "job_kinds must be a tuple"),
        ({"job_kinds": ("Loudness Scan",)}, "job_kinds must be a tuple"),
        ({"settings_keys": ("bad key",)}, "settings_keys must be a tuple"),
        ({"state": "on"}, "state must be a function"),
    ],
)
def test_a_tool_that_describes_itself_badly_is_refused(over, error):
    with pytest.raises(ValueError, match=error):
        Registry().register(_tool(**over))


def test_the_view_gives_each_tool_its_state_and_badge():
    r = Registry()
    r.register(_tool("loudness", ("loudness_scan", "loudness_apply"), badge=3))
    assert r.view() == [
        {
            "id": "loudness",
            "title": "Loudness",
            "summary": "Does loudness things.",
            "ui": "loudness",
            "jobs": ["loudness_scan", "loudness_apply"],
            "state": {"on": True, "ready": True, "note": None},
            "badge": 3,
        }
    ]


def test_a_tool_whose_state_cannot_be_read_does_not_hide_the_others(caplog):
    def broken(ctx):
        raise OSError("disk gone")

    r = Registry()
    r.register(_tool("broken", ("broken_scan",), state=broken))
    r.register(_tool("fine", ("fine_scan",), badge=2))
    with caplog.at_level(logging.WARNING, logger="pomona.cleanup.registry"):
        got = {e["id"]: e for e in r.view()}
    assert got["broken"]["state"] == {"on": False, "ready": False, "note": "its state can't be read (OSError)"}
    assert got["broken"]["badge"] == 0 and got["fine"]["badge"] == 2
    assert "cleanup tool broken: state not read" in caplog.text and "disk gone" in caplog.text


def test_a_negative_badge_counts_as_none():
    r = Registry()
    r.register(_tool("odd", ("odd_scan",), badge=-4))
    assert r.view()[0]["badge"] == 0


# ---- the app's own tools ----------------------------------------------------------------------------------------

# A library as the window has it: covers missing in two albums, duplicates in two (one album has both), two songs
# whose title says EXPLICIT or CLEAN while the iPod's flag doesn't
LIBRARY = {
    "taken": "2026-11-29T10:00:00",
    "albums": [
        {"id": "a1", "album": "Glass Album", "missing_art": 2, "duplicate_numbers": [], "dupes": []},
        {"id": "a2", "album": "Second Album", "missing_art": 0, "duplicate_numbers": [3], "dupes": ["s9"]},
        {"id": "a3", "album": "Third Album", "missing_art": 1, "duplicate_numbers": [5], "dupes": []},
        {"id": "a4", "album": "Fine Album", "missing_art": 0, "duplicate_numbers": [], "dupes": []},
        {"id": "a5", "album": "Copies Album", "missing_art": 0, "duplicate_numbers": [], "dupes": ["s7", "s8"]},
    ],
    "songs": [{"id": "s1", "flag": 1}, {"id": "s2", "flag": 2}, {"id": "s3", "flag": 0}, {"id": "s4"}],
    "stats": {"empty_album_records": 4},
}


def test_the_tools_are_explicit_flags_covers_duplicates_and_cant_play_and_the_plugin_takes_the_flags_place():
    assert [t.id for t in cleanup.tools()] == ["flags", "covers", "duplicates", "health"]
    assert [t.title for t in cleanup.tools()] == ["Explicit flags", "Covers", "Duplicates", "Can't play"]
    assert cleanup.get("flags") is flags.TOOL and cleanup.get("covers") is covers.TOOL
    assert flags.TOOL.job_kinds == ("flag_explicit",)  # the iPod's flags are the base app's, plugin or not
    assert explicit_tool.TOOL.job_kinds == ("explicit.scan", "explicit.clean", "explicit.mark")
    assert covers.TOOL.job_kinds == ("fix_covers",)
    assert duplicates.TOOL.job_kinds == ()  # its fix is the ordinary remove job, which every view uses
    with pytest.raises(ValueError, match="already registered"):
        cleanup.register(flags.TOOL)  # importing the package again can't register a tool twice either
    assert len(cleanup.tools()) == 4
    # the plugin is on here: its tab takes the place of Explicit flags, first, as Explicit content was before it
    assert explicit_tool.TOOL.replaces == ("flags",)
    assert [t.id for t in cleanup.shown()] == ["explicit", "covers", "duplicates", "health"]
    assert cleanup.get("flags") is flags.TOOL  # still Pomona's, and the owner of its job


@pytest.mark.explicit_off
def test_the_explicit_content_tool_shows_only_while_its_plugin_is_on():
    assert [t.id for t in cleanup.shown()] == ["flags", "covers", "duplicates", "health"]


def test_every_tool_names_real_jobs_settings_and_a_ui_module_the_window_loads():
    html = (UI / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r'<script src="/static/([a-z_]+)\.js"></script>', html)
    for t in cleanup.tools():
        assert set(t.job_kinds) <= jobs.LOCAL_KINDS | jobs.DEVICE_KINDS, t.id
        assert set(t.job_kinds) <= set(server.API_JOB_KINDS) and set(t.job_kinds) <= set(inbox.JOB_KINDS), t.id
        assert set(t.settings_keys) <= set(config.DEFAULTS), t.id
        js = (UI / f"{t.ui}.js").read_text(encoding="utf-8")
        assert f'cleanupUI("{t.ui}", ' in js, t.ui  # it registers itself under its ui id
        assert scripts.index(t.ui) > scripts.index("cleanup") > scripts.index("app"), scripts  # after cleanup.js
    # the plugin's tool: its own kinds and settings, and a window script of its own (loaded after Pomona's)
    p = plugin_registry.REGISTRY.get("explicit")
    t = explicit_tool.TOOL
    assert p is not None and t in p.cleanup_tools
    assert set(t.job_kinds) <= jobs.plugin_kinds() and set(t.settings_keys) <= set(plugin_registry.stored_keys())
    assert f"ui/{t.ui}.js" in p.ui_scripts and f'cleanupUI("{t.ui}", ' in (OWN_UI / f"{t.ui}.js").read_text("utf-8")


def test_the_explicit_tool_counts_the_words_waiting_for_a_listen():
    def badge():
        return explicit_tool.state(Context())["badge"]

    assert badge() == 0
    _record("ab" * 32, _candidate("c1"), _candidate("c2"), _candidate("c3", decision="approve"))
    _record("cd" * 32, _candidate("c1", status="dropped"), _candidate("c2", action="keep"), state="clean")
    _record("ef" * 32, _candidate("c1"))
    assert badge() == 3  # decided, dropped and kept words wait for nobody
    service.decide({"sha": "ef" * 32, "id": "c1", "action": "not_explicit"})
    assert badge() == 2
    service.decide({"sha": "ef" * 32, "id": "c1", "action": "undo"})
    assert badge() == 3


def test_the_flags_tool_counts_the_songs_whose_flag_the_ipod_needs_and_the_explicit_tool_does_not():
    assert flags.state(Context(library=LIBRARY))["badge"] == 2  # s1 and s2, as the flags card lists them
    assert flags.state(Context()) == {"on": True, "ready": False, "note": flags.NOT_READ, "badge": 0}
    assert explicit_tool.state(Context(library=LIBRARY))["badge"] == 0
    _record("ab" * 32, _candidate("c1"))
    assert explicit_tool.state(Context(library=LIBRARY))["badge"] == 1
    assert flags.state(Context(library=LIBRARY))["badge"] == 2


def test_the_explicit_tool_reports_the_audio_scan_as_the_listening_queue_does(tmp_path):
    s = explicit_tool.state(Context())
    assert s == {"on": False, "ready": False, "note": SWITCHED_OFF, "badge": 0}
    assert s["note"] == service.queue()["setup"]["note"]
    config.save_settings({"explicit_scan": True})
    s = explicit_tool.state(Context())
    assert s["on"] is True and s["ready"] is False and s["note"] == service.queue()["setup"]["note"]
    py, script, models = tmp_path / "python.exe", tmp_path / "explicit_worker.py", tmp_path / "models"
    py.write_bytes(b"")
    script.write_text("", encoding="utf-8")
    models.mkdir()
    config.SETTINGS.write_text(
        json.dumps(
            {
                "explicit_scan": True,
                "explicit_python": str(py),
                "explicit_worker": str(script),
                "explicit_models": str(models),
            }
        ),
        encoding="utf-8",
    )
    assert explicit_tool.state(Context()) == {"on": True, "ready": True, "note": None, "badge": 0}


def test_covers_and_duplicates_count_albums_as_needs_attention_did():
    ctx = Context(library=LIBRARY)
    assert covers.state(ctx) == {"on": True, "ready": True, "note": None, "badge": 2}  # a1, a3
    assert duplicates.state(ctx) == {"on": True, "ready": True, "note": None, "badge": 3}  # a2, a3, a5
    # a3 counts in both: two different fixes (Needs Attention counted it once, for either)
    for tool in (covers, duplicates):  # before the iPod's library is read
        assert tool.state(Context()) == {"on": True, "ready": False, "note": covers.NOT_READ, "badge": 0}
    assert duplicates.state(Context(library={"taken": "x"}))["badge"] == 0  # an old snapshot without albums


# ---- GET /api/cleanup -------------------------------------------------------------------------------------------


def test_the_api_lists_the_tools_with_their_state_and_badge(api):
    app, _port, req = api
    _record("ab" * 32, _candidate("c1"), _candidate("c2"))
    app.jobs.snapshot = LIBRARY
    code, headers, text = req("/api/cleanup", headers={"X-Token": app.token})
    assert code == 200 and headers["Content-Type"] == "application/json"
    got = json.loads(text)
    # Explicit content first, in the place of Explicit flags: its words and the songs to flag in one badge, the flags'
    # job its own too, the flags' screen drawn under its own, and its plans (none waiting) counted as well
    assert got[0] == {
        "id": "explicit",
        "title": "Explicit content",
        "summary": explicit_tool.TOOL.summary,
        "ui": "explicit",
        "jobs": ["explicit.scan", "explicit.clean", "explicit.mark", "flag_explicit"],
        "state": {"on": False, "ready": False, "note": SWITCHED_OFF},
        "badge": 4,  # two words to listen to, and two songs to flag
        "with": [{"id": "flags", "ui": "flags", "title": "Explicit flags"}],
        "plugin": "explicit",
    }
    assert [(t["id"], t["ui"], t["jobs"], t["badge"]) for t in got[1:]] == [
        ("covers", "covers", ["fix_covers"], 2),
        ("duplicates", "duplicates", [], 3),
        ("health", "health", [], 0),  # every song of this library has its file
    ]
    assert sum(t["badge"] for t in got) == 9  # the sidebar's one badge
    assert "f***" not in text and "Glass Heart" not in text and "Glass Album" not in text  # counts only
    app.jobs.snapshot = None
    got = json.loads(req("/api/cleanup", headers={"X-Token": app.token})[2])
    assert [t["badge"] for t in got] == [2, 0, 0, 0] and got[1]["state"]["note"] == covers.NOT_READ


def test_the_api_needs_the_token_and_its_own_host(api):
    app, port, req = api
    assert req("/api/cleanup")[0] == 403
    assert req("/api/cleanup", headers={"X-Token": "not it"})[0] == 403
    assert req(f"/api/cleanup?t={app.token}")[0] == 200  # as every GET: X-Token, or ?t= (covers and probes use it)
    assert req("/api/cleanup", headers={"X-Token": app.token, "Host": f"attacker.example:{port}"})[0] == 421
    assert server._api_get(app, "/api/cleanup/explicit", {}) is None  # one route, no per-tool paths


def test_the_explicit_routes_are_the_plugins_now():
    assert not any(r.startswith("/api/explicit") for r in server.GET_ROUTES) and not hasattr(server, "PROBE")
    assert not any(k.startswith("explicit_") for k in (*server.API_JOB_KINDS, *server.POST_ROUTES, *inbox.JOB_KINDS))
    assert "flag_explicit" in server.API_JOB_KINDS and "flag_explicit" in inbox.JOB_KINDS  # the base app's
    assert [(r.name, r.method) for r in explicit_routes.ROUTES] == [
        ("queue", "GET"),
        ("flagged", "GET"),
        ("setup", "GET"),
        ("probe", "GET"),
        ("decide", "POST"),
        ("songs", "POST"),
        ("evidence", "POST"),
        ("ask", "POST"),
        ("close", "POST"),
        ("offers", "POST"),
        ("offer_open", "POST"),
        ("offer_hide", "POST"),
        ("offer_check", "POST"),
        ("unchecked", "GET"),
        ("unchecked_check", "POST"),
        ("ping", "POST"),
        ("server_token", "POST"),
        ("server_kit", "POST"),
        ("find_server", "POST"),
        ("setup", "POST"),
        ("remove_worker", "POST"),
    ]


# ---- the window -------------------------------------------------------------------------------------------------


def _nav(html: str) -> dict[str, str]:
    """The sidebar's items: view id -> its whole <a> element."""
    return {view: a for a, view in re.findall(r'(<a data-view="([a-z]+)"[^>]*>.*?</a>)', html)}


def _ui(*names: str) -> str:
    return "".join((UI / n).read_text(encoding="utf-8") for n in names)


def _own(*names: str) -> str:
    return "".join((OWN_UI / n).read_text(encoding="utf-8") for n in names)


TOOL_JS = ("cleanup.js", "flags.js", "covers.js", "duplicates.js", "health.js")


def test_the_sidebar_always_shows_cleanup_with_one_badge_for_every_tool():
    html = (UI / "index.html").read_text(encoding="utf-8")
    nav = _nav(html)
    assert list(nav) == [
        "albums",
        "songs",
        "recent",
        "activity",  # one place for everything Pomona is doing: New and History went into it (14 Dec 2026)
        "cleanup",
    ]  # no Explicit, no Needs Attention
    badge = '<span class="cnt warn" id="c-cleanup"></span>'
    assert nav["cleanup"] == f'<a data-view="cleanup"><i data-i="broom"></i>Cleanup{badge}</a>'
    assert "hidden" not in nav["cleanup"]  # shown whether or not the audio scan is switched on
    js = _ui("app.js", *TOOL_JS) + _own("explicit.js")
    assert "c-exp" not in js and "c-att" not in js and js.count("#c-cleanup") == 1  # only cleanup.js writes the sum
    assert not re.search(r"#c-cleanup.{0,80}(hidden|display)", js)
    assert "cleanupRefresh()" in _ui("app.js")  # a library read again refreshes the badges (covers, duplicates, flags)


def test_the_cleanup_view_has_its_title_a_tab_per_tool_and_mounts_their_modules():
    app_js, cl = _ui("app.js"), _ui("cleanup.js")
    assert 'cleanup: "Cleanup"' in app_js and 'explicit: "Explicit"' not in app_js
    assert 'if (v === "cleanup" && typeof renderCleanup === "function") return renderCleanup(el);' in app_js
    assert 'api("cleanup")' in cl and "function cleanupUI(id, mod)" in cl and "function cleanupBody(id)" in cl
    assert 'class="cl-tab' in cl and 'role="tab"' in cl and "if (mod) return mod.render(at);" in cl
    # a plugin placed in Cleanup: its plans above its tool's screen, the replaced tools' screens under it
    assert '<div id="cl-plans"></div>' in cl and '<div id="cl-tool"></div>' in cl and 'class="cl-with"' in cl
    assert 'pluginPlans($("#cl-plans", el), t.plugin, true)' in cl and "function cleanupOpen(id)" in cl
    # its album tiles are drawn where the view puts its plans (plugins.js pluginPlans)
    assert 'cleanupUI("explicit", {icon: "ear", render: renderExplicit, plans: xfPlans});' in _own("explicit.js")
    assert 'cleanupUI("flags", {icon: "check", render: renderFlags});' in _ui("flags.js")
    assert 'cleanupUI("covers", {icon: "album", render: renderCovers});' in _ui("covers.js")
    assert 'cleanupUI("duplicates", {icon: "copy", render: renderDuplicates});' in _ui("duplicates.js")
    xp = _own("explicit.js")
    assert 'S.view === "explicit"' not in xp and 'S.view !== "explicit"' not in xp


def test_needs_attention_is_gone_and_its_cards_live_in_the_cleanup_tools():
    js = _ui("app.js", *TOOL_JS) + _own("explicit.js")
    assert "renderAttention" not in js and '"attention"' not in js and "Needs Attention" not in js
    assert "Needs Attention" not in (UI / "index.html").read_text(encoding="utf-8")
    fl, cov, dup, cl = _ui("flags.js"), _ui("covers.js"), _ui("duplicates.js"), _ui("cleanup.js")
    # Explicit flags: the iPod's flags, with the same job (the base app's, with or without Explicit content)
    assert "Explicit flags on the iPod" in fl and 'api("flag_explicit", {})' in fl and "s.flag" in fl
    assert "flag_explicit" not in _own("explicit.js")
    # Covers: the same fix, and Activity opens on it as before
    assert "Songs without a cover" in cov and 'api("fix_covers", {})' in cov and 'setView("activity")' in cov
    # Duplicates: extra copies removed through the usual confirmation; track numbers are guidance only
    assert "Duplicate copies" in dup and "confirmRemove(copies.flatMap(a => a.dupes)" in dup
    numbers = dup[dup.index("<h3>Duplicate track numbers</h3>") :]
    assert "Update from folder" in numbers and "<button" not in numbers.split("</div>")[0]
    # Leftover album records: a line on the Cleanup page, not a tool
    assert "Leftover album records" in cl and "empty_album_records" in cl
    assert "leftover" not in [t.id for t in cleanup.tools()]


def test_cant_play_counts_the_shown_ipods_albums_with_songs_that_cant_play(tmp_path):
    """The iPod's health (devices/health.py) as a Cleanup tool: the line on the iPod card opens its tab."""
    from pomona.cleanup import health as health_tool

    songs = [
        {"id": "1", "album": "A", "album_artist": "X", "title": "one", "track": 1, "path": "/"},
        {
            "id": "2",
            "album": "A",
            "album_artist": "X",
            "title": "two",
            "track": 2,
            "path": "iTunes_Control/Music/F00/AB.mp3",
        },
        {"id": "3", "album": "B", "album_artist": "Y", "title": "three", "track": 1, "path": "/", "store": True},
    ]
    lib = {"albums": [], "songs": songs}
    assert health_tool.state(Context(library=lib, udid="00008030-0000000000000001"))["badge"] == 2
    assert health_tool.state(Context(library=lib))["badge"] == 0  # no iPod shown: nothing to count
    assert health_tool.state(Context())["ready"] is False
    assert "openHealth" in _ui("app.js") and 'CL.tool = "health"; setView("cleanup")' in _ui("health.js")
