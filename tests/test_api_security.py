"""The local API's guards (WP3): only its own Host, only its own Origin for POSTs, a capped body, checked settings,
and security headers on every response. Through a real HTTP client against the real server (fake device)."""
import http.client, json

import pytest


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
        assert code == 200 and app.token.encode() in body, host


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
