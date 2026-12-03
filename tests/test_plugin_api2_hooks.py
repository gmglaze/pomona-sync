"""Plugin API 2, the hooks the app's own jobs ask (base.Plugin): album check contributors (album_checks, asked inside
core/albumcheck.decide), the filing gate (holds_folder, folder_moved), Cleanup tools of a plugin's own and the folder
a plugin names for ffmpeg (program_folder). Each asked only while the plugin is on; one that raises never stops the
album, holds the folder (fails closed) or is passed over. Offline, with small plugins of the tests' own."""

import copy
import logging
from pathlib import Path

import pytest

from pomona import cleanup, config, filing, programs
from pomona.cleanup import CleanupTool
from pomona.core import albumcheck
from pomona.jobs import album as album_job
from pomona.plugins import REGISTRY, JobKind, Plugin, base, registry
from test_albumcheck import album

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = pytest.mark.explicit_off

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
