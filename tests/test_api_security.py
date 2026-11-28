"""The local API's guards (WP3): only its own Host, only its own Origin for POSTs, a capped body, checked settings,
security headers and a strict Content-Security-Policy on every response, and the token in no served page. Through
a real HTTP client against the real server (fake device), plus one check in a real browser when Chrome and
playwright are installed."""
import http.client, json, re, shutil
from pathlib import Path
from urllib.parse import urlparse

import pytest

from pomona import config, library


def _raw(port, method, path, body=b"", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in (headers or {}).items(): c.putheader(k, v)
    c.endheaders(body or None)
    r = c.getresponse(); out = r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(); c.close()
    return out


def test_its_own_names_are_accepted(api):
    app, port, req = api
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
        code, _, body = _raw(port, "GET", "/", headers={"Host": host})
        assert code == 200 and b'<script src="/static/app.js">' in body and app.token.encode() not in body, host


def test_a_missing_or_portless_host_is_refused(api):
    app, port, req = api
    assert _raw(port, "GET", "/api/status", headers={"X-Token": app.token})[0] == 421
    assert _raw(port, "GET", "/", headers={"Host": "127.0.0.1"})[0] == 421


def test_same_origin_and_scripts_can_post(api):
    app, port, req = api
    for extra in ({}, {"Origin": f"http://127.0.0.1:{port}"}):
        code, _, _ = req("/api/settings", data=json.dumps({"settings": {"theme": "forest"}}).encode(),
                         headers={"X-Token": app.token, "Content-Type": "application/json", **extra})
        assert code == 200, extra


def test_oversized_and_bad_lengths_are_refused(api):
    app, port, req = api
    h = {"Host": f"127.0.0.1:{port}", "X-Token": app.token, "Content-Type": "application/json"}
    assert _raw(port, "POST", "/api/settings", headers={**h, "Content-Length": str(2 << 20)})[0] == 413
    assert _raw(port, "POST", "/api/settings", headers={**h, "Content-Length": "-5"})[0] == 400
    assert _raw(port, "POST", "/api/settings", headers={**h, "Content-Length": "abc"})[0] == 400


def test_headers_on_static_files_and_errors(api):
    app, port, req = api
    for path in ("/static/app.js", "/nowhere", "/api/status"):
        _, h, _ = req(path)
        h = {k.lower(): v for k, v in h.items()}
        assert h.get("x-frame-options") == "DENY" and h.get("x-content-type-options") == "nosniff", path


@pytest.mark.parametrize("k,v", [("theme", "neon"), ("theme", 3), ("show_plays", "yes"), ("auto_refresh_minutes", -1),
                                 ("auto_refresh_minutes", True), ("update_minutes", 1e9), ("update_channel", "beta"),
                                 ("album_sort", "<b>"), ("song_sort", {"k": "album", "dir": 0}), ("song_sort", "album")])
def test_bad_settings_are_refused_and_nothing_is_saved(k, v):
    from pomona import config
    before = config.settings()
    with pytest.raises(ValueError):
        config.save_settings({"theme": "forest", k: v})
    assert config.settings() == before


def test_good_settings_are_saved():
    from pomona import config
    s = config.save_settings({"theme": "daylight", "show_plays": True, "auto_refresh_minutes": 15, "update_minutes": 60,
                              "update_channel": "staging", "album_sort": "added", "song_sort": {"k": "title", "dir": -1},
                              "not_a_setting": "ignored"})
    assert s["theme"] == "daylight" and s["song_sort"] == {"k": "title", "dir": -1} and "not_a_setting" not in s


def test_a_tampered_settings_file_cannot_put_markup_in_the_page(api):
    from pomona import config
    app, port, req = api
    config.SETTINGS.write_text(json.dumps({"theme": '"><script>alert(1)</script>'}), encoding="utf-8")
    _, _, html = req("/")
    assert "<script>alert(1)" not in html and 'data-theme="midnight"' in html


# ---- the token is never served (contract C6) ------------------------------------------------------------------

def test_the_token_is_in_no_served_page(api):
    """The window gets the token in its URL fragment, which no request carries: no page, file or error the server
    sends (to anyone, with or without the token) contains it."""
    app, port, req = api
    for path in ("/", "/index.html", "/static/index.html", "/static/app.js", "/static/app.css", "/nowhere", "/api/status"):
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
    seen = [req("/"), req("/static/app.js"), req("/nowhere"), req("/api/status"), req("/api/status", headers=tok),
            req("/api/settings", data=b'{"settings": {"theme": "forest"}}', headers=tok),
            req("/api/settings", data=b'{"settings": {"theme": "neon"}}', headers=tok),
            req("/api/reveal", data=json.dumps({"path": str(tmp_path / "Elsewhere" / "a.mp3")}).encode(), headers=tok)]
    seen.append(_raw(port, "GET", "/", headers={"Host": f"attacker.example:{port}"}))
    assert sorted({s[0] for s in seen}) == [200, 400, 403, 404, 421]
    for code, headers, _ in seen:
        p = _policy(headers)
        assert p.get("default-src") == ["'self'"], (code, p)
        assert "script-src" not in p and "script-src-elem" not in p, (code, p)     # falls back to 'self' only
        assert p.get("img-src") == ["'self'", "data:"] and p.get("object-src") == ["'none'"], (code, p)
        assert p.get("base-uri") == ["'self'"] and p.get("frame-ancestors") == ["'none'"], (code, p)
        assert p.get("style-src") == ["'self'", "'unsafe-inline'"], (code, p)
        h = {k.lower(): v for k, v in headers.items()}
        assert h.get("x-frame-options") == "DENY" and h.get("x-content-type-options") == "nosniff", code
        assert h.get("referrer-policy") == "no-referrer", code


def test_the_page_has_no_inline_script_or_event_handlers():
    """What the CSP forbids, the UI doesn't use: every script is a file, and no markup carries on...= handlers."""
    ui = Path(config.PKG_DIR) / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    assert re.findall(r"<script\b[^>]*>", html) == ['<script src="/static/app.js">']
    for name in ("index.html", "app.js"):
        text = (ui / name).read_text(encoding="utf-8")
        assert not re.findall(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", text), name
        assert "javascript:" not in text.lower(), name


# ---- the real page in a real browser (skipped where Chrome or playwright isn't installed) --------------------

def _chrome():
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if shutil.which(name): return shutil.which(name)
    return None


def test_the_window_works_under_the_csp_in_a_real_browser(api):
    """Open the page the way the desktop window does (#t=<token>) in headless Chrome: no CSP violation, the token
    leaves the address at once, the status, library and settings calls work, a cover that can't load is removed
    (that was an inline onerror before), and a page opened without the fragment gets nothing."""
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = _chrome()
    if not exe: pytest.skip("no Chrome or Chromium on this machine")
    app, port, req = api
    library.save_snapshot({"taken": "2026-11-28T10:00:00", "stats": {"songs": 1},
                           "albums": [{"id": "a1", "album": "Album One", "album_artist": "Example Artist", "art": "nocover",
                                       "genre": "Pop", "tracks": 1, "added": "2026-11-01", "plays": 0, "missing_art": 0}],
                           "songs": [{"id": "s1", "album_id": "a1", "album": "Album One", "title": "Intro", "artist": "Example Artist",
                                      "track": 1, "disc": 1, "ms": 1500, "art": "nocover", "genre": "Pop", "year": 2026}]})
    app.jobs.snapshot = library.load_snapshot()
    base = f"http://127.0.0.1:{port}/"
    watch_csp = "window.__csp = []; document.addEventListener('securitypolicyviolation', e => window.__csp.push(e.violatedDirective + ' ' + e.blockedURI));"
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=exe, headless=True)
        except Exception as e:
            pytest.skip(f"Chrome would not start here: {e}")
        try:
            page = browser.new_page(); page.set_default_timeout(15000); page.add_init_script(watch_csp)
            console, calls = [], []
            page.on("console", lambda m: console.append(m.text))
            page.on("pageerror", lambda e: console.append(f"page error: {e}"))
            page.on("response", lambda r: calls.append((r.request.method, urlparse(r.url).path, r.status)))
            page.goto(base + "#t=" + app.token)
            # functions, not bare expressions: playwright re-runs a bare expression with eval, which this CSP blocks
            page.wait_for_function("() => document.querySelector('#snapinfo').textContent.startsWith('Library read')")
            page.wait_for_function("() => document.querySelector('.alb') && !document.querySelector('.alb img')")
            assert page.evaluate("location.hash") == "" and app.token not in page.evaluate("location.href")
            assert page.evaluate("T") == app.token                    # kept in memory
            assert page.locator(".alb .ph").count() == 1              # the placeholder shows where the cover failed
            page.click("#btn-settings")
            with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "POST") as saved:
                page.click('.sw[data-k="forest"]')
            assert saved.value.status == 200 and config.settings()["theme"] == "forest"
            assert page.evaluate("document.documentElement.dataset.theme") == "forest"
            for call in (("GET", "/api/status", 200), ("GET", "/api/library", 200), ("GET", "/api/settings", 200)):
                assert call in calls, (call, calls)
            assert page.evaluate("window.__csp") == [] and not [m for m in console if "Content Security Policy" in m], console
            assert not [m for m in console if m.startswith("page error")], console

            bare = browser.new_page(); bare.set_default_timeout(15000)
            seen = []
            bare.on("response", lambda r: seen.append((urlparse(r.url).path, r.status, r.text() if r.status < 300 else "")))
            bare.goto(base)
            bare.wait_for_function("() => document.querySelector('#view').textContent.includes('Pomona')")
            assert app.token not in bare.content() and bare.evaluate("T") == ""
            assert all(app.token not in body for _, _, body in seen)
            assert not [s for s in seen if s[0].startswith("/api/") and s[1] == 200], seen
        finally:
            browser.close()
