"""Plugin API 2, the window and the installed app (base.Plugin): window scripts and styles a plugin names (ui_scripts,
ui_styles), served at /static/plugins/<id>/<file> only while it is on and only the files it names in its package; the
status poll that tells app.js which to load; what a release carries for Pomona's own plugins (shipped, selfcheck,
tools/build_exe.py); and the API version: 2, with a plugin folder written for API 1 loading as it did and one that
uses a part of API 2 without saying "api": 2 refused. Offline, with small plugins of the tests' own."""

import importlib.util
import itertools
import json
import shutil
import sys
from pathlib import Path

import pytest

from pomona import cli, config, plugins
from pomona.core.albumpolicy import GENERAL
from pomona.plugins import BUILTIN, REGISTRY, JobKind, Plugin, Setting, base, external, registry
from pomona.plugins.base import Route
from pomona.plugins.runtime import Host

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "plugin_folders" / "sample"

WINDOWED = """
from pomona.plugins import Plugin


class Windowed(Plugin):
    id = "windowed"
    name = "Windowed"
    description = "Window files of its own (a plugin for tests)."
    ui_scripts = ("windowed.js", "parts/more.js")
    ui_styles = ("windowed.css",)
    problems = []

    def selfcheck(self):
        if isinstance(self.problems, Exception):
            raise self.problems
        return self.problems
"""


@pytest.fixture
def windowed(tmp_path, monkeypatch):
    """One of Pomona's own plugins (registered as BUILTIN ones are) whose package holds its window files."""
    pkg = tmp_path / "windowed_pkg"
    (pkg / "parts").mkdir(parents=True)
    (pkg / "__init__.py").write_text(WINDOWED, encoding="utf-8")
    (pkg / "windowed.js").write_text('reviewBlock("windowed", {html: r => ""});\n', encoding="utf-8")
    (pkg / "parts" / "more.js").write_text("// more\n", encoding="utf-8")
    (pkg / "windowed.css").write_text(".w { color: red }\n", encoding="utf-8")
    (pkg / "secret.txt").write_text("not named", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("windowed_pkg", pkg / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "windowed_pkg", mod)
    spec.loader.exec_module(mod)
    p = REGISTRY.register(mod.Windowed())
    yield p, pkg
    REGISTRY.unregister(p.id)


def _on(pid, on=True):
    config.save_settings({"plugins": {pid: {"enabled": on}}})


# ---- describing window files and shipped files --------------------------------------------------------------------
@pytest.mark.parametrize(
    "attrs, why",
    [
        ({"ui_scripts": ("a.css",)}, "ui_scripts must be file names in its package ending in .js"),
        ({"ui_scripts": ("../up.js",)}, "ui_scripts must be"),
        ({"ui_scripts": ("/abs.js",)}, "ui_scripts must be"),
        ({"ui_scripts": ("a/b/c/d.js",)}, "ui_scripts must be"),  # at most two folders down
        ({"ui_scripts": ("A.js",)}, "ui_scripts must be"),
        ({"ui_scripts": "a.js"}, "ui_scripts must be"),
        ({"ui_scripts": ("a.js", "a.js")}, "names a file twice"),
        ({"ui_styles": ("a.js",)}, "ui_styles must be file names in its package ending in .css"),
        ({"shipped": (("tools/x.py",),)}, "shipped must be"),
        ({"shipped": (("../x.py", "tools"),)}, "shipped must be"),
        ({"shipped": (("C:/x.py", "tools"),)}, "shipped must be"),
        ({"shipped": (("tools/x.py", "/abs"),)}, "shipped must be"),
        ({"shipped": ["tools/x.py", "tools"]}, "shipped must be"),
    ],
)
def test_window_files_and_shipped_files_must_be_named_properly(attrs, why):
    with pytest.raises(ValueError, match=why):
        base.check_plugin(type("W", (Plugin,), {"id": "w", "name": "W", "description": "A test plugin.", **attrs}))


def test_well_named_window_files_and_shipped_files_pass():
    base.check_plugin(
        type(
            "W",
            (Plugin,),
            {
                "id": "w",
                "name": "W",
                "description": "A test plugin.",
                "ui_scripts": ("w.js", "ui/w-2.js", "ui/a/b.min.js"),
                "ui_styles": ("w.css",),
                "shipped": (("tools/explicit_worker.py", "pomona/plugins/explicit_content/workersetup"),),
            },
        )
    )


# ---- serving them --------------------------------------------------------------------------------------------------
def test_its_window_files_are_served_only_while_it_is_on(windowed, api):
    app, _port, req = api
    p, _pkg = windowed
    assert req("/static/plugins/windowed/windowed.js")[0] == 404  # off: nothing to load
    assert "scripts" not in json.dumps(app.status()["plugins"])
    _on("windowed")
    st, h, body = req("/static/plugins/windowed/windowed.js")
    assert st == 200 and h["Content-Type"] == "text/javascript; charset=utf-8" and "reviewBlock" in body
    assert h["Content-Security-Policy"].startswith("default-src 'self';")  # scripts from Pomona's own address only
    st, h, _body = req("/static/plugins/windowed/windowed.css")
    assert st == 200 and h["Content-Type"] == "text/css; charset=utf-8"
    assert req("/static/plugins/windowed/parts/more.js")[0] == 200
    assert app.status()["plugins"] == [
        {
            "id": "windowed",
            "name": "Windowed",
            "waiting": 0,
            "busy": 0,
            "problem": False,
            "scripts": ["/static/plugins/windowed/windowed.js", "/static/plugins/windowed/parts/more.js"],
            "styles": ["/static/plugins/windowed/windowed.css"],
        }
    ]
    REGISTRY.switch_off(p.id, "a test")
    assert req("/static/plugins/windowed/windowed.js")[0] == 404  # switched off for the run


@pytest.mark.parametrize(
    "path",
    [
        "/static/plugins/windowed/secret.txt",  # in its package, but not one it names
        "/static/plugins/windowed/__init__.py",
        "/static/plugins/windowed/../windowed/windowed.js",
        "/static/plugins/windowed/%2e%2e/windowed_pkg/windowed.js",
        "/static/plugins/windowed/parts%2fmore.js",  # an encoded slash is never a folder separator
        "/static/plugins/windowed/parts%5cmore.js",  # nor an encoded backslash
        "/static/plugins/windowed%2fwindowed.js",
        "/static/plugins/nobody/windowed.js",
        "/static/plugins/windowed",
        "/static/plugins/",
    ],
)
def test_nothing_else_is_served_from_under_static_plugins(windowed, api, path):
    _app, _port, req = api
    _on("windowed")
    assert req(path)[0] == 404, path


def test_a_window_file_named_but_missing_or_a_link_out_of_its_package_isnt_served(windowed, api, tmp_path):
    _app, _port, req = api
    _p, pkg = windowed
    _on("windowed")
    (pkg / "windowed.css").unlink()
    assert req("/static/plugins/windowed/windowed.css")[0] == 404
    (tmp_path / "outside.js").write_text("// not its own", encoding="utf-8")
    (pkg / "windowed.js").unlink()
    try:
        (pkg / "windowed.js").symlink_to(tmp_path / "outside.js")
    except OSError:
        pytest.skip("links can't be made here")
    assert req("/static/plugins/windowed/windowed.js")[0] == 404


def test_a_window_file_needs_the_right_host_like_every_static_file(windowed, api):
    _app, port, _req = api
    _on("windowed")
    import http.client

    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/static/plugins/windowed/windowed.js", headers={"Host": "evil.example:80"})
    assert c.getresponse().status == 421


def test_the_window_loads_a_plugins_files_and_offers_review_blocks_and_job_ends():
    js = (ROOT / "pomona" / "ui" / "app.js").read_text(encoding="utf-8")
    assert "pluginFiles(st.plugins);" in js  # every status poll: a plugin switched on gets its files
    assert "sc.src = src; sc.dataset.plugin = p.id; sc.async = false;" in js
    assert 'l.rel = "stylesheet"; l.href = src; l.dataset.plugin = p.id;' in js
    assert "function reviewBlock(id, b)" in js and "function jobFinished(kinds, fn)" in js
    assert "const pluginOn = id => !id ||" in js  # a block from a plugin switched off isn't drawn
    assert "fxBlock" not in js and "fxMount" not in js and "xsFinished" not in js  # no special cases left
    ui, own = ROOT / "pomona" / "ui", ROOT / "pomona" / "plugins" / "explicit_content" / "ui"
    for f in (ui / "app.js", ui / "flags.js", own / "flagged.js", own / "explicit.js", own / "explicit.css"):
        text = f.read_text(encoding="utf-8")
        assert chr(0x2014) not in text and chr(0x2013) not in text, f


# ---- what the installed app carries --------------------------------------------------------------------------------
def test_selfcheck_finds_a_missing_window_file_and_what_the_plugin_says(windowed):
    p, pkg = windowed
    assert registry.selfcheck([p]) == []
    (pkg / "parts" / "more.js").unlink()
    type(p).problems = ["worker-lock.txt is missing"]
    assert registry.selfcheck([p]) == ["windowed: parts/more.js", "windowed: worker-lock.txt is missing"]
    type(p).problems = OSError("can't read it")
    assert registry.selfcheck([p]) == [
        "windowed: parts/more.js",
        "windowed: its selfcheck failed (OSError: can't read it)",
    ]
    type(p).problems = "one problem"
    assert (
        registry.selfcheck([p])[-1]
        == "windowed: its selfcheck failed (TypeError: selfcheck returned str, not a list of text)"
    )


def test_pomona_selfcheck_asks_the_plugins_every_pomona_has_on_or_off(windowed, monkeypatch, capsys):
    p, _pkg = windowed
    monkeypatch.setattr(plugins, "BUILTIN", (type(p),))
    type(p).problems = ["worker-lock.txt is missing"]
    assert plugins.selfcheck() == ["windowed: worker-lock.txt is missing"]  # off, and still asked
    assert cli.main(["selfcheck"]) == 1
    assert "FAIL missing from the build: windowed: worker-lock.txt is missing" in capsys.readouterr().out


def test_the_build_bundles_the_window_files_and_shipped_files_of_pomonas_own_plugins(monkeypatch):
    class Bundled(Plugin):
        id = "bundled_test"
        name = "Bundled"
        description = "Ships files (a plugin for tests)."
        ui_scripts = ("app.js",)
        ui_styles = ("app.css",)
        shipped = (("tools/explicit_worker.py", "pomona/somewhere"),)

    monkeypatch.setattr(plugins, "BUILTIN", (Bundled,))
    monkeypatch.setattr(plugins, "_home", lambda p: ROOT / "pomona" / "ui")  # a package folder inside the repository
    assert plugins.shipped() == [
        ("pomona/ui/app.js", "pomona/ui"),
        ("pomona/ui/app.css", "pomona/ui"),
        ("tools/explicit_worker.py", "pomona/somewhere"),
    ]
    spec = importlib.util.spec_from_file_location("build_exe", ROOT / "tools" / "build_exe.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    monkeypatch.setattr(b, "abi3t_dll", lambda base=None: None)
    a = b.args()
    sep = ";" if sys.platform == "win32" else ":"
    pairs = set(itertools.pairwise(a))
    assert ("--add-data", f"tools/explicit_worker.py{sep}pomona/somewhere") in pairs
    assert ("--add-data", f"pomona/ui/app.js{sep}pomona/ui") in pairs
    for pkg in (ROOT / "pomona" / "plugins").glob("*/__init__.py"):
        assert ("--collect-submodules", f"pomona.plugins.{pkg.parent.name}") in pairs


def test_shipped_is_for_pomonas_own_plugins_only():
    class Shipping(Plugin):
        id = "shipping"
        name = "Shipping"
        description = "Ships a file (a plugin for tests)."
        shipped = (("tools/x.py", "tools"),)

    with pytest.raises(ValueError, match="only Pomona's own plugins may use"):
        REGISTRY.register(Shipping(), source="/somewhere")
    assert REGISTRY.get("shipping") is None


# ---- API 2, and plugins written for API 1 --------------------------------------------------------------------------
def test_this_pomona_has_plugin_api_3_and_loads_plugins_written_for_1_2_or_3():
    assert base.API == 3 and external.API_VERSIONS == (1, 2, 3)


class Plain(Plugin):
    id = "plain"
    name = "Plain"
    description = "Uses nothing new (a plugin for tests)."
    jobs = (JobKind("go", "Go", lambda ctx: {}),)
    settings = (Setting("where", "Where", "A folder.", "path", ""),)


@pytest.mark.parametrize(
    "attrs, part",
    [
        ({"routes": (Route("info", "GET", lambda h, b: {}),)}, "routes"),
        ({"ui_scripts": ("a.js",)}, "ui_scripts"),
        ({"ui_styles": ("a.css",)}, "ui_styles"),
        ({"jobs": (JobKind("go", "Go", lambda ctx: {}, lane="audio"),)}, "a job kind's lane"),
        (
            {"jobs": (JobKind("go", "Go", lambda ctx: {}, offered=True, paths=lambda p: []),)},
            ("a job kind's offered", "a job kind's paths"),
        ),
        ({"jobs": (JobKind("go", "Go", lambda ctx: {}, blocks_update="x"),)}, "a job kind's blocks_update"),
        ({"jobs": (JobKind("go", "Go", lambda ctx: {}, songs=lambda p: 1),)}, "a job kind's songs"),
        ({"settings": (Setting("n", "N", "A number.", "int", 1, hi=5, validate=lambda v: v),)}, "a setting's validate"),
        ({"album_checks": lambda self, a, s: None}, "album_checks"),
        ({"holds_folder": lambda self, f, fl, s: ""}, "holds_folder"),
        ({"folder_moved": lambda self, o, n, s: None}, "folder_moved"),
        ({"program_folder": lambda self, p, s: ""}, "program_folder"),
        ({"selfcheck": lambda self: []}, "selfcheck"),
    ],
)
def test_the_parts_of_api_2_a_plugin_uses_are_named(attrs, part):
    assert base.api2_parts(Plain()) == []
    parts = [part] if isinstance(part, str) else list(part)
    assert base.api2_parts(type("P", (Plain,), attrs)()) == parts


def _folder(tmp_path, api, body, files=()):
    """A plugin folder of the tests' own: the sample's manifest with this api, and a package whose plugin is body."""
    dest = tmp_path / "plugins" / "windowed"
    shutil.copytree(SAMPLE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    m = json.loads((dest / "pomona_plugin.json").read_text(encoding="utf-8"))
    m |= {"api": api, "id": "fromfolder", "name": "From a folder"}
    (dest / "pomona_plugin.json").write_text(json.dumps(m), encoding="utf-8")
    (dest / "sample_plugin" / "plugin.py").write_text(
        "from pomona.plugins import JobKind, Plugin\nfrom pomona.plugins.base import Route\n\n\n"
        f"class FromFolder(Plugin):\n    id = 'fromfolder'\n    name = 'From a folder'\n"
        f"    description = 'A plugin folder for tests.'\n{body}\n\nPLUGIN = FromFolder()\n",
        encoding="utf-8",
    )
    for name, text in files:
        f = dest / "sample_plugin" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return dest


@pytest.fixture
def clean_imports(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "pycache_prefix", None)
    external.reset()
    yield
    external.reset()
    for name in [n for n in sys.modules if n == "tinylib" or n.split(".")[0] == "sample_plugin"]:
        sys.modules.pop(name, None)


def _trust(folder):
    lk = external.look(folder)
    assert lk.problem == "", lk.problem
    return external.trust(folder, lk.sha256)


WINDOW = "    ui_scripts = ('ui/w.js',)\n"
ROUTES = "    routes = (Route('info', 'GET', lambda h, b: {'ok': True}),)\n"


def test_a_folder_written_for_api_1_that_uses_api_2_is_refused_plainly(clean_imports, tmp_path):
    rec = _trust(_folder(tmp_path, 1, ROUTES + WINDOW, [("ui/w.js", "// w")]))
    assert rec.state == "refused" and REGISTRY.get("fromfolder") is None
    assert rec.why == 'it uses plugin API 2 (routes, ui_scripts), so its pomona_plugin.json must say "api": 2'


def test_a_folder_written_for_api_2_loads_and_its_window_files_are_served(clean_imports, tmp_path, api):
    _app, _port, req = api
    folder = _folder(tmp_path, 2, ROUTES + WINDOW, [("ui/w.js", "// w")])
    rec = _trust(folder)
    assert rec.state == "loaded", rec.why
    assert REGISTRY.api("fromfolder") == 2
    _on("fromfolder")
    st, _h, body = req("/static/plugins/fromfolder/ui/w.js")
    assert st == 200 and body == "// w"
    (folder / "sample_plugin" / "ui" / "w.js").write_text("// changed since it was trusted", encoding="utf-8")
    assert req("/static/plugins/fromfolder/ui/w.js")[0] == 404  # not the files the owner trusted: not served
    assert "changed since you trusted it" in REGISTRY.off("fromfolder")


def test_a_folders_window_file_must_be_in_its_package(clean_imports, tmp_path):
    rec = _trust(_folder(tmp_path, 2, WINDOW))
    assert rec.state == "refused" and rec.why == "its window files must be in its package sample_plugin/: ui/w.js isn't"


def test_a_folder_written_for_api_1_loads_as_it_did(clean_imports, tmp_path):
    rec = _trust(_folder(tmp_path, 1, "    jobs = (JobKind('go', 'Go', lambda ctx: {}),)\n"))
    assert rec.state == "loaded" and REGISTRY.api("fromfolder") == 1


# ---- Host.queue is API 2; Host.album_policy -----------------------------------------------------------------------
def test_a_plugin_written_for_api_1_may_not_queue_jobs(api):
    app, _port, _req = api
    p = REGISTRY.register(Plain(), api=1)
    try:
        _on("plain")
        with pytest.raises(ValueError, match='plugin API 2: its manifest must say "api": 2'):
            Host(app.plugins, p, owner=True).queue("go", {})
        REGISTRY.unregister("plain")
        REGISTRY.register(Plain())
        assert Host(app.plugins, p, owner=True).queue("go", {})["kind"] == "plain.go"
    finally:
        REGISTRY.unregister("plain")


def test_host_gives_an_albums_policy_as_a_send_sees_it(api, tmp_path):
    app, _port, _req = api
    p = REGISTRY.register(Plain())
    try:
        assert Host(app.plugins, p).album_policy(tmp_path, "Some Artist") == GENERAL
    finally:
        REGISTRY.unregister("plain")


def test_no_plugin_every_pomona_has_is_left_unchecked():
    for cls in BUILTIN:
        base.check_plugin(cls)
