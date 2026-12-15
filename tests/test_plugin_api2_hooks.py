"""Plugin API 2, the hooks the app's own jobs ask (base.Plugin): album check contributors (album_checks, asked inside
core/albumcheck.decide), the filing gate (holds_folder, folder_moved), Cleanup tools of a plugin's own and the folder
a plugin names for ffmpeg (program_folder). Each asked only while the plugin is on; one that raises never stops the
album, holds the folder (fails closed) or is passed over. Offline, with small plugins of the tests' own."""

import copy
import logging
from pathlib import Path

import pytest

from pomona import cleanup, config, programs
from pomona.cleanup import CleanupTool
from pomona.core import albumcheck
from pomona.jobs import album as album_job
from pomona.plugins import REGISTRY, JobKind, Plugin, base, registry
from pomona.plugins.auto_import import filing
from test_albumcheck import album

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

RULES = copy.deepcopy(config.default_rules())
RULES["catalog"]["enabled"] = False
RULES.setdefault("lyrics_check", {})["enabled"] = False
SEEN: list[tuple] = []


class Hooked(Plugin):
    id = "hooked"
    name = "Hooked"
    description = "Hooks into the app's own jobs (a plugin for tests)."
    jobs = (JobKind("tidy", "Tidy", lambda ctx: {}, aliases=()),)
    answer: object = None  # what album_checks answers (an exception is raised)
    gate: object = ""  # what holds_folder answers (an exception is raised)
    folder: object = ""  # what program_folder answers

    def album_checks(self, album, settings):
        SEEN.append(("album_checks", album["album_artist"], [t["n"] for t in album["tracks"]], dict(settings)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return copy.deepcopy(self.answer)

    def holds_folder(self, folder, flagged, settings):
        SEEN.append(("holds_folder", folder.name, flagged))
        if isinstance(self.gate, Exception):
            raise self.gate
        return self.gate

    def folder_moved(self, old, new, settings):
        SEEN.append(("folder_moved", old.name, new.parent.name))
        if isinstance(self.gate, Exception):
            raise self.gate

    def program_folder(self, program, settings):
        SEEN.append(("program_folder", program))
        if isinstance(self.folder, Exception):
            raise self.folder
        return self.folder


@pytest.fixture
def hooked():
    SEEN.clear()
    p = REGISTRY.register(Hooked())
    config.save_settings({"plugins": {"hooked": {"enabled": True}}})
    yield p
    REGISTRY.unregister(p.id)
    for k in ("answer", "gate", "folder"):
        if k in vars(p):
            delattr(p, k)
    for k in ("part_of_pomona", "cleanup_tools"):
        if k in vars(Hooked):
            delattr(Hooked, k)


def _decide(src):
    lines = []
    opts, checks = albumcheck.decide(
        src, RULES, cache_dir=src.parent / "cache", log=lines.append, contributors=registry.album_contributors()
    )
    return opts, checks, lines


def _two(tmp_path):
    return album(tmp_path / "Album", [(1, "First Song", None, None), (2, "Second Song", None, None)])


# ---- album check contributors -------------------------------------------------------------------------------------
def test_a_contributors_findings_join_the_albums(hooked, tmp_path):
    hooked.answer = {
        "mark": [2],
        "flags": ["01 First Song: check it"],
        "notes": ["a note"],
        "extra": {"counted": 2},
    }
    opts, checks, lines = _decide(_two(tmp_path))
    assert SEEN == [("album_checks", "Example Artist", [1, 2], {})]
    assert checks["explicit"] == [2] and opts["explicit"] == [2]  # the cleaner adds EXPLICIT to it
    assert checks["flags"] == ["01 First Song: check it"] and checks["notes"] == ["a note"]
    assert checks["extra"] == {"hooked": {"counted": 2}}
    assert "explicit: EXPLICIT added to 1 track(s) (02); 1 flagged for the explicit detector" in lines
    assert "  check: 01 First Song: check it" in lines


def test_none_adds_nothing_and_a_plugin_switched_off_isnt_asked(hooked, tmp_path):
    src = _two(tmp_path)
    _opts, checks, _lines = _decide(src)
    assert checks["flags"] == [] and checks["extra"] == {} and len(SEEN) == 1
    config.save_settings({"plugins": {"hooked": {"enabled": False}}})
    _opts, _checks, lines = _decide(src)
    assert len(SEEN) == 1 and "explicit: EXPLICIT added to 0 track(s)" in lines  # no contributor: no flag count


@pytest.mark.parametrize(
    "answer, why",
    [
        ({"mark": [7]}, "TypeError"),  # not one of its track numbers
        ({"flags": "one"}, "TypeError"),
        ({"notes": [3]}, "TypeError"),
        ({"extra": []}, "TypeError"),
        ({"other": 1}, "TypeError"),
        ("flags", "TypeError"),
        (ValueError("no lyrics service"), "ValueError"),
    ],
)
def test_a_contributor_that_fails_leaves_the_album_without_its_findings(hooked, tmp_path, answer, why):
    hooked.answer = {"flags": ["02 x: y"], **answer} if isinstance(answer, dict) else answer  # a flag left out too
    opts, checks, lines = _decide(_two(tmp_path))
    assert checks["flags"] == [] and checks["explicit"] == [] and opts["explicit"] == []
    assert checks["notes"] == [f"Hooked couldn't check this album ({why})"]
    assert any(line.startswith(f"Hooked: couldn't check this album ({why}") for line in lines)
    assert REGISTRY.off("hooked") == ""  # a ValueError, or a shape the engine refused: the plugin stays on


def test_a_contributor_that_raises_a_mistake_is_switched_off_unless_its_part_of_pomona(hooked, tmp_path):
    src = _two(tmp_path)
    Hooked.part_of_pomona = True
    hooked.answer = RuntimeError("a mistake")
    _opts, checks, _lines = _decide(src)
    assert checks["notes"] == ["Hooked couldn't check this album (RuntimeError)"] and REGISTRY.off("hooked") == ""
    Hooked.part_of_pomona = False
    _decide(src)
    assert "album_checks for Album" in REGISTRY.off("hooked")
    _opts, checks, _lines = _decide(src)  # off for the rest of this run: not asked
    assert checks["notes"] == [] and len(SEEN) == 2


def test_a_send_asks_the_plugins_switched_on_in_order(hooked):
    names = [c.id for c in album_job.contributors()]
    assert names == ["hooked"]  # Explicit content is off here; switched on, it is one of them (test_explicit_plugin)
    config.save_settings({"plugins": {"explicit": {"enabled": True}}})
    assert [c.id for c in album_job.contributors()] == ["explicit", "hooked"]


# ---- the filing gate ----------------------------------------------------------------------------------------------
def test_the_first_plugin_that_holds_the_folder_says_why(hooked, tmp_path):
    assert registry.holds_folder(tmp_path, ("a.mp3",)) == ""
    hooked.gate = "1 song waits for a look (Hooked)"
    assert registry.holds_folder(tmp_path, ("a.mp3",)) == "1 song waits for a look (Hooked)"
    assert SEEN[-1] == ("holds_folder", tmp_path.name, ("a.mp3",))
    assert filing.gates(tmp_path, ["a.mp3"]) == "1 song waits for a look (Hooked)"
    config.save_settings({"plugins": {"hooked": {"enabled": False}}})
    assert registry.holds_folder(tmp_path, ()) == ""


@pytest.mark.parametrize("gate, why", [(OSError("gone"), "OSError"), (7, "TypeError")])
def test_a_gate_that_fails_holds_the_folder(hooked, tmp_path, gate, why):
    hooked.gate = gate
    assert registry.holds_folder(tmp_path, ()) == f"Hooked couldn't check it ({why})"


def test_after_a_move_each_plugin_is_told_and_a_failure_is_only_logged(hooked, tmp_path, caplog):
    registry.folder_moved(tmp_path / "new" / "A", tmp_path / "done" / "A")
    assert SEEN == [("folder_moved", "A", "done")]
    hooked.gate = OSError("records gone")
    with caplog.at_level(logging.WARNING):
        registry.folder_moved(tmp_path / "new" / "A", tmp_path / "done" / "A")
    assert "folder_moved for A failed" in caplog.text


# ---- the folder a plugin names for a program ----------------------------------------------------------------------
def _ffmpeg_folder(folder: Path) -> Path:
    folder.mkdir(parents=True)
    for n in ("ffmpeg", "ffprobe"):
        (folder / n).write_text("")
    return folder


def test_ffmpeg_is_looked_for_where_a_plugin_says(hooked, tmp_path, monkeypatch):
    monkeypatch.setattr(programs.shutil, "which", lambda n: None)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("ProgramFiles", raising=False)
    assert album_job.ffmpeg_path() is None and SEEN == [("program_folder", "ffmpeg")]
    hooked.folder = str(_ffmpeg_folder(tmp_path / "ff"))
    assert album_job.ffmpeg_path() == str(tmp_path / "ff" / "ffmpeg")
    hooked.folder = str(tmp_path / "none")  # a folder named by mistake is never passed over silently
    assert album_job.ffmpeg_path() is None
    hooked.folder = 3
    assert registry.program_folders("ffmpeg") == [] and "program_folder for ffmpeg" in REGISTRY.off("hooked")


def test_without_a_folder_named_ffmpeg_is_on_path_or_where_winget_put_it(tmp_path, monkeypatch):
    monkeypatch.setattr(programs.shutil, "which", lambda n: f"/usr/bin/{n}")
    assert programs.find_ffmpeg() == programs.Found("path", "") and programs.ffmpeg() == "/usr/bin/ffmpeg"
    links = _ffmpeg_folder(tmp_path / "local" / "Microsoft" / "WinGet" / "Links")
    found = programs.find_ffmpeg(which=lambda n: None, environ={"LOCALAPPDATA": str(tmp_path / "local")})
    assert found == programs.Found("winget", str(links))
    assert programs.find_ffmpeg(which=lambda n: None, environ={}) is None


# ---- Cleanup tools ------------------------------------------------------------------------------------------------
def _tool(**k):
    base_tool = {
        "id": "tidier",
        "title": "Tidier",
        "summary": "Tidies things.",
        "job_kinds": ("hooked.tidy",),
        "settings_keys": (),
        "ui": "tidier",
        "state": lambda ctx: {"on": True, "ready": True, "note": None, "badge": 3},
    }
    return CleanupTool(**{**base_tool, **k})


def test_its_cleanup_tools_show_after_pomonas_own_while_it_is_on(tmp_path):
    Hooked.cleanup_tools = (_tool(),)
    try:
        REGISTRY.register(Hooked())
        ids = [t["id"] for t in cleanup.view()]
        assert "tidier" not in ids  # switched off
        config.save_settings({"plugins": {"hooked": {"enabled": True}}})
        view = cleanup.view()
        assert [t["id"] for t in view] == [*ids, "tidier"] and view[-1]["badge"] == 3
        assert view[-1]["jobs"] == ["hooked.tidy"] and cleanup.get("tidier").title == "Tidier"
    finally:
        REGISTRY.unregister("hooked")
        del Hooked.cleanup_tools


@pytest.mark.parametrize(
    "tools, why",
    [
        ((_tool(job_kinds=("send",)),), "only the plugin's own kinds"),
        ((_tool(job_kinds=("other.tidy",)),), "only the plugin's own kinds"),
        ((_tool(), _tool()), "unique ids"),
        ((_tool(id="Bad Id"),), "short lower-case name"),
        (("not a tool",), "a tuple of CleanupTool"),
    ],
)
def test_a_cleanup_tool_that_doesnt_describe_itself_properly_is_refused(tools, why):
    with pytest.raises(ValueError, match=why):
        base.check_plugin(type("H", (Hooked,), {"cleanup_tools": tools}))


def test_a_cleanup_tool_may_not_take_another_tools_id():
    first = cleanup.tools()[0].id
    with pytest.raises(ValueError, match="another's id"):
        REGISTRY.register(type("H", (Hooked,), {"cleanup_tools": (_tool(id=first),)})())
    assert REGISTRY.get("hooked") is None


# ---- a plugin placed in Cleanup (Plugin.place) and a tool that takes the place of Pomona's own (replaces) ----------
# 3 Dec 2026: Explicit content belongs in Cleanup, not beside it; a plugin says so, and its tool can take back a tool of
# Pomona's own (Explicit flags) into its tab


@pytest.mark.parametrize(
    "attrs, why",
    [
        ({"place": "menu"}, 'place must be "sidebar" or "cleanup"'),
        ({"place": "cleanup"}, "needs a Cleanup tool to show itself in"),
        ({"place": "cleanup", "cleanup_tools": (_tool(replaces="covers"),)}, "replaces must be a tuple of tool ids"),
        ({"cleanup_tools": (_tool(replaces=("Bad Id",)),)}, "replaces must be a tuple of tool ids"),
    ],
)
def test_a_place_or_a_replaces_that_doesnt_say_it_properly_is_refused(attrs, why):
    with pytest.raises(ValueError, match=why):
        base.check_plugin(type("H", (Hooked,), attrs))


def test_a_place_in_cleanup_is_part_of_api_2():
    assert "place" in base.api2_parts(type("H", (Hooked,), {"place": "cleanup", "cleanup_tools": (_tool(),)})())
    assert "place" not in base.api2_parts(Hooked())


def _with_tool(tool, place="sidebar"):
    cls = type("Placed", (Hooked,), {"cleanup_tools": (tool,), "place": place})
    REGISTRY.register(cls())
    config.save_settings({"plugins": {"hooked": {"enabled": True}}})


def test_a_tool_that_replaces_pomonas_own_stands_in_its_place_with_its_badge_jobs_and_screen():
    own = [t.id for t in cleanup.tools()]
    assert own[:2] == ["flags", "covers"]
    try:
        _with_tool(_tool(replaces=("covers", "nothing_such")), place="cleanup")
        view = cleanup.view(cleanup.Context(waiting={"hooked": 2}))
        ids = [t["id"] for t in view]
        assert ids == ["flags", "tidier", *own[2:]]  # where Covers stood; Covers gone from the tabs
        t = view[1]
        assert t["with"] == [{"id": "covers", "ui": "covers", "title": "Covers"}]
        assert t["jobs"] == ["hooked.tidy", "fix_covers"]  # Covers' job is watched with its own
        covers_badge = cleanup.registry._entry(cleanup.get("covers"), cleanup.Context())["badge"]
        assert t["badge"] == 3 + covers_badge + 2  # its own, Covers', and its plugin's 2 plans waiting for Go
        assert t["plugin"] == "hooked" and cleanup.get("covers").id == "covers"  # still found, for its job
        assert [x.id for x in cleanup.shown()] == ids
    finally:
        REGISTRY.unregister("hooked")


def test_a_tool_of_a_plugin_with_a_sidebar_page_comes_after_and_counts_no_plans():
    try:
        _with_tool(_tool())
        view = cleanup.view(cleanup.Context(waiting={"hooked": 5}))
        assert view[-1]["id"] == "tidier" and view[-1]["badge"] == 3 and "plugin" not in view[-1]
        assert "with" not in view[-1]
    finally:
        REGISTRY.unregister("hooked")


def test_the_status_poll_says_where_a_plugin_placed_in_cleanup_lives(tmp_path):
    from pomona import server

    try:
        _with_tool(_tool(), place="cleanup")
        app = server.App(fake=True, watch=False)
        [st] = [p for p in app.plugins.status() if p["id"] == "hooked"]
        assert st["place"] == "cleanup"
        [listed] = [p for p in app.plugins.view() if p["id"] == "hooked"]
        assert listed["place"] == "cleanup"
    finally:
        REGISTRY.unregister("hooked")


def test_the_window_gives_no_plugin_a_sidebar_entry_and_shows_its_plans_in_activity():
    """14 Dec 2026: the plugins' pages and sidebar entries went (the owner's decision, 13 Dec: one place). Their plans
    are Activity's rows; openPlugin shows Activity for one plugin, and a plugin placed in Cleanup keeps a line in its
    tab that points there."""
    ui = Path(__file__).resolve().parent.parent / "pomona" / "ui"
    pl, cl, st, act = (
        (ui / n).read_text(encoding="utf-8") for n in ("plugins.js", "cleanup.js", "settings.js", "activity.js")
    )
    assert "renderPluginNav" not in pl and "function renderPlugin(" not in pl and '"plugin:" + p.id' not in pl
    assert (
        "async function pluginPlans(el, id, force)" in pl
        and "function openPlugin(pid) { openActivity({plugin: pid}); }" in pl
    )
    assert "openActivity({plugin: id})" in pl and '<button class="lnk plc-show">Show them in Activity</button>' in pl
    assert (
        'api("plugin_go", {plugin: a.plugin, id: a.plan})' in act
        and 'api("plugin_skip", {plugin: a.plugin, id: a.plan})' in act
    )
    assert "function cleanupOpen(id)" in cl and "CL.tools.find(t => t.plugin === id)" in pl
    assert (
        "openPlugin(p.id)" in st
        and "Off: each plan waits in Activity for your Go." in st
        and "Show it in Activity" in st
    )
    app_js = (ui / "app.js").read_text(encoding="utf-8")
    assert (
        "openActivity(one ? {id: `plan:${pid}:${one.id}`} : {plugin: pid})" in app_js
        and 'setView("plugin:' not in app_js
    )
