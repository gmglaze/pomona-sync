"""The local API's guards (WP3): only its own Host, only its own Origin for POSTs, a capped body, checked settings,
security headers and a strict Content-Security-Policy on every response, the token in no served page, and paths
only inside the library roots or picked, dropped or handed over this run. Through a real HTTP client against the
real server (fake device), plus one check in a real browser when Chrome and playwright are installed."""

import http.client
import json
import os
import re
import shutil
import sys
import types
from pathlib import Path
from urllib.parse import urlparse

import pytest

from pomona import config, jobs, library


def _raw(port, method, path, body=b"", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in (headers or {}).items():
        c.putheader(k, v)
    c.endheaders(body or None)
    r = c.getresponse()
    out = r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    c.close()
    return out


def test_its_own_names_are_accepted(api):
    app, port, _req = api
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
        code, _, body = _raw(port, "GET", "/", headers={"Host": host})
        assert code == 200 and b'<script src="/static/app.js">' in body and app.token.encode() not in body, host


def test_a_missing_or_portless_host_is_refused(api):
    app, port, _req = api
    assert _raw(port, "GET", "/api/status", headers={"X-Token": app.token})[0] == 421
    assert _raw(port, "GET", "/", headers={"Host": "127.0.0.1"})[0] == 421


def test_same_origin_and_scripts_can_post(api):
    app, port, req = api
    for extra in ({}, {"Origin": f"http://127.0.0.1:{port}"}):
        code, _, _ = req(
            "/api/settings",
            data=json.dumps({"settings": {"theme": "forest"}}).encode(),
            headers={"X-Token": app.token, "Content-Type": "application/json", **extra},
        )
        assert code == 200, extra


def test_oversized_and_bad_lengths_are_refused(api):
    app, port, _req = api
    h = {"Host": f"127.0.0.1:{port}", "X-Token": app.token, "Content-Type": "application/json"}
    assert _raw(port, "POST", "/api/settings", headers={**h, "Content-Length": str(2 << 20)})[0] == 413
    assert _raw(port, "POST", "/api/settings", headers={**h, "Content-Length": "-5"})[0] == 400
    assert _raw(port, "POST", "/api/settings", headers={**h, "Content-Length": "abc"})[0] == 400


def test_headers_on_static_files_and_errors(api):
    _app, _port, req = api
    for path in ("/static/app.js", "/nowhere", "/api/status"):
        _, h, _ = req(path)
        h = {k.lower(): v for k, v in h.items()}
        assert h.get("x-frame-options") == "DENY" and h.get("x-content-type-options") == "nosniff", path


@pytest.mark.parametrize(
    "k,v",
    [
        ("theme", "neon"),
        ("theme", 3),
        ("show_plays", "yes"),
        ("auto_refresh_minutes", -1),
        ("auto_refresh_minutes", True),
        ("update_minutes", 1e9),
        ("update_channel", "beta"),
        ("album_sort", "<b>"),
        ("song_sort", {"k": "album", "dir": 0}),
        ("song_sort", "album"),
    ],
)
def test_bad_settings_are_refused_and_nothing_is_saved(k, v):
    from pomona import config

    before = config.settings()
    with pytest.raises(ValueError):
        config.save_settings({"theme": "forest", k: v})
    assert config.settings() == before


def test_good_settings_are_saved():
    from pomona import config

    s = config.save_settings(
        {
            "theme": "daylight",
            "show_plays": True,
            "auto_refresh_minutes": 15,
            "update_minutes": 60,
            "update_channel": "staging",
            "album_sort": "added",
            "song_sort": {"k": "title", "dir": -1},
            "not_a_setting": "ignored",
        }
    )
    assert s["theme"] == "daylight" and s["song_sort"] == {"k": "title", "dir": -1} and "not_a_setting" not in s


def test_a_tampered_settings_file_cannot_put_markup_in_the_page(api):
    from pomona import config

    _app, _port, req = api
    config.SETTINGS.write_text(json.dumps({"theme": '"><script>alert(1)</script>'}), encoding="utf-8")
    _, _, html = req("/")
    assert "<script>alert(1)" not in html and 'data-theme="midnight"' in html


# ---- the token is never served (contract C6) ------------------------------------------------------------------


def test_the_token_is_in_no_served_page(api):
    """The window gets the token in its URL fragment, which no request carries: no page, file or error the server
    sends (to anyone, with or without the token) contains it."""
    app, _port, req = api
    for path in (
        "/",
        "/index.html",
        "/static/index.html",
        "/static/app.js",
        "/static/app.css",
        "/nowhere",
        "/api/status",
    ):
        for hdr in ({}, {"X-Token": app.token}):
            code, _, body = req(path, headers=hdr)
            assert app.token not in body, (path, hdr, code)


# ---- a strict Content-Security-Policy on every response -------------------------------------------------------


def _policy(headers) -> dict:
    csp = {k.lower(): v for k, v in headers.items()}.get("content-security-policy", "")
    return {d.split()[0]: d.split()[1:] for d in (x.strip() for x in csp.split(";")) if d}


def test_a_strict_csp_on_every_response(api, tmp_path):
    """No inline script, no eval, no plug-ins, no framing, images only from the app or data: URLs. Inline style
    attributes stay allowed (the UI positions rows and draws bars with them); scripts can't."""
    app, port, req = api
    tok = {"X-Token": app.token, "Content-Type": "application/json"}
    seen = [
        req("/"),
        req("/static/app.js"),
        req("/nowhere"),
        req("/api/status"),
        req("/api/status", headers=tok),
        req("/api/settings", data=b'{"settings": {"theme": "forest"}}', headers=tok),
        req("/api/settings", data=b'{"settings": {"theme": "neon"}}', headers=tok),
        req("/api/reveal", data=json.dumps({"path": str(tmp_path / "Elsewhere" / "a.mp3")}).encode(), headers=tok),
    ]
    seen.append(_raw(port, "GET", "/", headers={"Host": f"attacker.example:{port}"}))
    assert sorted({s[0] for s in seen}) == [200, 400, 403, 404, 421]
    for code, headers, _ in seen:
        p = _policy(headers)
        assert p.get("default-src") == ["'self'"], (code, p)
        assert "script-src" not in p and "script-src-elem" not in p, (code, p)  # falls back to 'self' only
        assert p.get("img-src") == ["'self'", "data:"] and p.get("object-src") == ["'none'"], (code, p)
        assert p.get("base-uri") == ["'self'"] and p.get("frame-ancestors") == ["'none'"], (code, p)
        assert p.get("style-src") == ["'self'", "'unsafe-inline'"], (code, p)
        h = {k.lower(): v for k, v in headers.items()}
        assert h.get("x-frame-options") == "DENY" and h.get("x-content-type-options") == "nosniff", code
        assert h.get("referrer-policy") == "no-referrer", code


def test_the_page_has_no_inline_script_or_event_handlers():
    """What the CSP forbids, the UI doesn't use: every script is a file of the UI folder (app.js first, then
    activity.js, then cleanup.js, then the cleanup tools' modules), and no markup carries on...= handlers."""
    ui = Path(config.PKG_DIR) / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    tags = re.findall(r"<script\b[^>]*>", html, re.IGNORECASE)  # a <SCRIPT> would be caught too
    names = [m.group(1) for t in tags if (m := re.fullmatch(r'<script src="/static/([a-z_]+\.js)">', t))]
    assert len(names) == len(tags) and names[:3] == ["app.js", "activity.js", "cleanup.js"], tags
    assert sorted(names) == sorted(p.name for p in ui.glob("*.js")), "every script in the folder, each once"
    for name in ("index.html", *names):
        text = (ui / name).read_text(encoding="utf-8")
        assert not re.findall(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", text), name
        assert "javascript:" not in text.lower(), name


def test_the_window_scripts_of_pomonas_own_plugins_keep_the_same_rule():
    """A plugin's window scripts run in the same page under the same CSP (loaded from /static/plugins/<id>/), so
    they carry no on...= handlers or javascript: URLs either, though they live outside the UI folder."""
    from pomona.plugins import BUILTIN, REGISTRY, registry

    checked = []
    for cls in BUILTIN:
        pkg = registry.home(REGISTRY.get(cls.id) or cls())
        for name in (*cls.ui_scripts, *cls.ui_styles):
            text = (pkg / name).read_text(encoding="utf-8")
            assert not re.findall(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", text), name
            assert "javascript:" not in text.lower() and "eval(" not in text, name
            checked.append(name)
    assert "ui/explicit.js" in checked and "ui/flagged.js" in checked


# ---- paths: the library roots, or what was picked, dropped or handed over this run (decision P1) ---------------


@pytest.fixture
def places(tmp_path, monkeypatch):
    """A library root holding one album folder, and an album folder outside it; nothing runs on the fake device."""
    lib, outside = tmp_path / "Music", tmp_path / "Elsewhere" / "Album Two"
    (lib / "Album One").mkdir(parents=True)
    outside.mkdir(parents=True)
    config.RULES.write_text(json.dumps({"library_roots": [str(lib)]}), encoding="utf-8")
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    return lib, outside


def _post(req, app, path, body, **headers):
    return req(
        path,
        data=json.dumps(body).encode(),
        headers={"X-Token": app.token, "Content-Type": "application/json", **headers},
    )


def _path_requests(folder: Path):
    """Every API request that names a path on disk, all of them inside folder (the files needn't exist)."""
    song, image = folder / "01 Intro.mp3", folder / "cover.jpg"
    return [
        ("/api/preview", {"folder": str(folder)}),
        ("/api/preview", {"folder": str(folder), "files": [song.name]}),
        ("/api/send", {"folder": str(folder)}),
        ("/api/send", {"folder": str(folder), "files": [song.name]}),
        ("/api/replace", {"id": "5", "file": str(song)}),
        ("/api/fix_covers", {"images": {"5": str(image), "6": str(image)}}),
        ("/api/reveal", {"path": str(song)}),
        ("/api/plugin_job", {"kind": "explicit.scan", "folder": str(folder)}),  # a plugin's kind names its paths
        ("/api/plugin_job", {"kind": "explicit_scan", "folder": str(folder), "files": [song.name]}),  # its old name
        ("/api/plugin/explicit/songs", {"folder": str(folder), "files": [song.name]}),  # a plugin's route, too
        ("/api/plugin_folder", {"action": "look", "folder": str(folder)}),  # Settings, Add a plugin folder
    ]


def _quiet(app):
    app.jobs.previews.submit = lambda *a, **k: None  # checks are accepted but never run
    app.jobs._pool_for = lambda kind: types.SimpleNamespace(submit=lambda *a, **k: None)  # nor do plugin jobs


def test_paths_outside_the_library_roots_are_refused(api, places):
    app, _port, req = api
    _lib, outside = places
    _quiet(app)
    for path, body in _path_requests(outside):
        code, _, out = _post(req, app, path, body)
        assert code == 403, (path, body, code, out)
        assert str(outside) in json.loads(out)["error"], out  # names the folder, in plain words
    assert app.jobs.list_jobs() == [], "nothing may be queued for a refused path"


def test_paths_inside_the_library_roots_are_accepted(api, places):
    app, _port, req = api
    lib, _outside = places
    _quiet(app)
    for path, body in _path_requests(lib / "Album One"):
        code, _, out = _post(req, app, path, body)
        assert code == 200, (path, body, code, out)


@pytest.mark.parametrize("trick", ["dotdot", "relative", "symlink"])
def test_paths_that_only_look_inside_the_roots_are_refused(api, places, trick):
    app, _port, req = api
    lib, outside = places
    _quiet(app)
    if trick == "dotdot":
        folder = os.path.join(str(lib), "..", "Elsewhere", "Album Two")
    elif trick == "relative":
        folder = os.path.join("Music", "Album One")
    else:
        link = lib / "Linked"
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            pytest.skip(f"no symlinks here: {e}")
        folder = str(link)
    code, _, out = _post(req, app, "/api/preview", {"folder": folder})
    assert code == 403, out


def test_file_names_must_be_plain_names(api, places):
    app, _port, req = api
    lib, _outside = places
    _quiet(app)
    for bad in (
        ["../../Elsewhere/Album Two/01 Intro.mp3"],
        ["sub/01 Intro.mp3"],
        ["sub\\01 Intro.mp3"],
        [".."],
        [5],
        "01 Intro.mp3",
    ):
        code, _, out = _post(req, app, "/api/preview", {"folder": str(lib / "Album One"), "files": bad})
        assert code in (400, 403), (bad, code, out)
    for bad in ({"folder": 5}, {"folder": None}, {"folder": "C:\\x\x00"}, {}):
        assert _post(req, app, "/api/preview", bad)[0] == 400, bad
    assert _post(req, app, "/api/fix_covers", {"images": ["not", "a", "map"]})[0] == 400
    assert app.jobs.list_jobs() == []


@pytest.mark.skipif(os.name != "nt", reason="Windows paths ignore letter case")
def test_letter_case_does_not_matter_on_windows(api, places):
    app, _port, req = api
    lib, _outside = places
    _quiet(app)
    assert _post(req, app, "/api/preview", {"folder": str(lib / "Album One").upper()})[0] == 200


class _Dialogs:
    """The window's native file dialogs (pywebview), answering with what the user would pick."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def create_file_dialog(self, kind, **kw):
        self.asked.append(kind)
        return self.answer


def _fake_webview(monkeypatch):
    fake = types.ModuleType("webview")
    fake.FileDialog = types.SimpleNamespace(FOLDER="folder", OPEN="open")
    monkeypatch.setitem(sys.modules, "webview", fake)


def test_a_folder_picked_in_the_window_is_accepted_for_this_run(api, places, monkeypatch):
    app, _port, req = api
    _lib, outside = places
    _quiet(app)
    _fake_webview(monkeypatch)
    sibling = outside.parent / "Album Three"
    sibling.mkdir()
    app.window = _Dialogs((str(outside),))
    code, _, out = _post(req, app, "/api/pick", {"kind": "folder"})
    assert code == 200 and json.loads(out)["path"] == str(outside)
    for path, body in _path_requests(outside):
        assert _post(req, app, path, body)[0] == 200, (path, body)
    assert _post(req, app, "/api/preview", {"folder": str(sibling)})[0] == 403  # only what was picked


def test_songs_picked_in_the_window_are_accepted_but_not_their_whole_folder(api, places, monkeypatch):
    app, _port, req = api
    _lib, outside = places
    _quiet(app)
    _fake_webview(monkeypatch)
    songs = [str(outside / "01 Intro.mp3"), str(outside / "02 Outro.mp3")]
    app.window = _Dialogs(tuple(songs))
    code, _, out = _post(req, app, "/api/pick", {"kind": "files"})
    assert code == 200 and json.loads(out)["path"] == songs
    assert (
        _post(req, app, "/api/preview", {"folder": str(outside), "files": ["01 Intro.mp3", "02 Outro.mp3"]})[0] == 200
    )
    assert _post(req, app, "/api/replace", {"id": "5", "file": songs[1]})[0] == 200
    assert _post(req, app, "/api/preview", {"folder": str(outside), "files": ["03 Other.mp3"]})[0] == 403
    assert _post(req, app, "/api/preview", {"folder": str(outside)})[0] == 403


def test_an_image_picked_in_the_window_can_become_a_cover(api, places, monkeypatch):
    app, _port, req = api
    _lib, outside = places
    _fake_webview(monkeypatch)
    image = str(outside / "front.png")
    app.window = _Dialogs((image,))
    assert json.loads(_post(req, app, "/api/pick", {"kind": "image"})[2])["path"] == image
    assert _post(req, app, "/api/fix_covers", {"images": {"5": image}})[0] == 200
    assert _post(req, app, "/api/fix_covers", {"images": {"5": image, "6": str(outside / "back.png")}})[0] == 403


def test_a_cancelled_dialog_allows_nothing(api, places, monkeypatch):
    app, _port, req = api
    _lib, outside = places
    _quiet(app)
    _fake_webview(monkeypatch)
    app.window = _Dialogs(None)
    assert json.loads(_post(req, app, "/api/pick", {"kind": "folder"})[2])["path"] is None
    assert _post(req, app, "/api/preview", {"folder": str(outside)})[0] == 403


def test_paths_dropped_on_the_window_are_accepted_for_this_run(api, places):
    app, _port, req = api
    _lib, outside = places
    _quiet(app)
    app.allow([str(outside)])  # what the desktop shell's drop handler does
    for path, body in _path_requests(outside):
        assert _post(req, app, path, body)[0] == 200, (path, body)


def test_names_dropped_in_a_browser_resolve_only_under_the_roots(api, places):
    app, _port, req = api
    lib, outside = places
    _quiet(app)
    names = ["Album One", "../Elsewhere/Album Two", "..", "Not There", str(outside)]
    code, _, out = _post(req, app, "/api/resolve", {"names": names})
    got = {x["name"]: x["path"] for x in json.loads(out)}
    assert code == 200 and Path(got["Album One"]) == lib / "Album One"
    assert [got[n] for n in names[1:]] == [None, None, None, None]
    assert _post(req, app, "/api/preview", {"folder": got["Album One"]})[0] == 200


def test_a_second_launch_hands_over_its_paths(api, places):
    """A folder dropped on the shortcut while the window is open: the new launch posts it to /api/open (no Origin,
    like any program that isn't a web page). A page can't do that, even the window itself."""
    app, port, req = api
    _lib, outside = places
    _quiet(app)
    assert _post(req, app, "/api/open", {"paths": [str(outside)]}, Origin=f"http://127.0.0.1:{port}")[0] == 403
    assert _post(req, app, "/api/preview", {"folder": str(outside)})[0] == 403
    assert _post(req, app, "/api/open", {"paths": [str(outside), 7]})[0] == 200
    assert app.status()["pending_paths"] == [str(outside)]
    assert _post(req, app, "/api/preview", {"folder": str(outside)})[0] == 200


# ---- the real page in a real browser (skipped where Chrome or playwright isn't installed) --------------------


def _chrome():
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def test_the_window_works_under_the_csp_in_a_real_browser(api, ipod_dirs):
    """Open the page the way the desktop window does (#t=<token>) in headless Chrome: no CSP violation, the token
    leaves the address at once, the status, library and settings calls work, a cover that can't load is hidden until
    it is asked for again (that was an inline onerror before), and a page opened without the fragment gets nothing."""
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = _chrome()
    if not exe:
        pytest.skip("no Chrome or Chromium on this machine")
    app, port, _req = api
    library.save_snapshot(
        {
            "taken": "2026-11-28T10:00:00",
            "stats": {"songs": 1},
            "albums": [
                {
                    "id": "a1",
                    "album": "Album One",
                    "album_artist": "Example Artist",
                    "art": "nocover",
                    "genre": "Pop",
                    "tracks": 1,
                    "added": "2026-11-01",
                    "plays": 0,
                    "missing_art": 0,
                }
            ],
            "songs": [
                {
                    "id": "s1",
                    "album_id": "a1",
                    "album": "Album One",
                    "title": "Intro",
                    "artist": "Example Artist",
                    "track": 1,
                    "disc": 1,
                    "ms": 1500,
                    "art": "nocover",
                    "genre": "Pop",
                    "year": 2026,
                }
            ],
        },
        ipod_dirs,
    )
    app.jobs.snapshot = library.load_snapshot(ipod_dirs)
    base = f"http://127.0.0.1:{port}/"
    watch_csp = (
        "window.__csp = []; "
        "document.addEventListener('securitypolicyviolation', "
        "e => window.__csp.push(e.violatedDirective + ' ' + e.blockedURI));"
    )
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=exe, headless=True)
        except Exception as e:  # noqa: BLE001 - skip when Chrome won't start here, whatever Playwright raises
            pytest.skip(f"Chrome would not start here: {e}")
        try:
            page = browser.new_page()
            page.set_default_timeout(15000)
            page.add_init_script(watch_csp)
            console, calls = [], []
            page.on("console", lambda m: console.append(m.text))
            page.on("pageerror", lambda e: console.append(f"page error: {e}"))
            page.on("response", lambda r: calls.append((r.request.method, urlparse(r.url).path, r.status)))
            page.goto(base + "#t=" + app.token)
            # functions, not bare expressions: playwright re-runs a bare expression with eval, which this CSP blocks
            page.wait_for_function("() => document.querySelector('#snapinfo').textContent.startsWith('Library read')")
            shown = "!document.querySelector('.alb img:not(.art-wait)')"  # a failed cover waits, hidden
            page.wait_for_function(f"() => document.querySelector('.alb') && {shown}")
            assert page.evaluate("location.hash") == "" and app.token not in page.evaluate("location.href")
            assert page.evaluate("T") == app.token  # kept in memory
            assert page.locator(".alb .ph").count() == 1  # the placeholder shows where the cover failed
            page.click("#btn-settings")
            page.click('.setnav a[data-g="appearance"]')  # Settings opens on General; the theme is in Appearance
            with page.expect_response(
                lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"
            ) as saved:
                page.click('.sw[data-k="forest"]')
            assert saved.value.status == 200 and config.settings()["theme"] == "forest"
            assert page.evaluate("document.documentElement.dataset.theme") == "forest"
            for call in (("GET", "/api/status", 200), ("GET", "/api/library", 200), ("GET", "/api/settings", 200)):
                assert call in calls, (call, calls)
            assert page.evaluate("window.__csp") == [] and not [m for m in console if "Content Security Policy" in m], (
                console
            )
            assert not [m for m in console if m.startswith("page error")], console

            bare = browser.new_page()
            bare.set_default_timeout(15000)
            seen = []
            bare.on(
                "response", lambda r: seen.append((urlparse(r.url).path, r.status, r.text() if r.status < 300 else ""))
            )
            bare.goto(base)
            bare.wait_for_function("() => document.querySelector('#view').textContent.includes('Pomona')")
            assert app.token not in bare.content() and bare.evaluate("T") == ""
            assert all(app.token not in body for _, _, body in seen)
            assert not [s for s in seen if s[0].startswith("/api/") and s[1] == 200], seen
        finally:
            browser.close()


def test_a_post_outside_api_is_not_found_even_with_the_token(api):
    """Found by SA-9 (28 Nov): a POST's route was the path minus its first five characters, so /api_settings or
    /xxxxsettings acted as /api/settings. Host, Origin and token were still required; now the path must start with
    /api/ as well."""
    app, _, req = api
    before = config.settings()
    for path in ("/api_settings", "/xxxxsettings", "/apixsettings", "/api"):
        code, _, out = _post(req, app, path, {"settings": {"theme": "daylight"}})
        assert code == 404, (path, code, out)
    assert config.settings() == before
    assert _post(req, app, "/api/settings", {"settings": {"theme": "daylight"}})[0] == 200
