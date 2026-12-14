"""The local API's routing tables (WP13 moved the routes into GET_ROUTES and POST_ROUTES, with every check made in
one place, Handler._get and Handler._post, before a route is called). Every route in the tables gets the same
guards, so one added later is covered here without a new test; and the small helpers the handler uses."""

import http.client
import json

import pytest

from pomona import server
from pomona.plugins import BUILTIN


def _raw(port, method, path, body=b"", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in (headers or {}).items():
        c.putheader(k, v)
    c.endheaders(body or None)
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


# every POST route: the app's own, and Pomona's own plugins' (/api/plugin/<id>/<name>, switched on in these tests)
POST_KINDS = sorted(server.POST_ROUTES) + sorted(
    f"plugin/{cls.id}/{r.name}" for cls in BUILTIN for r in cls.routes if r.method == "POST"
)
GET_PATHS = [
    *sorted(server.GET_ROUTES),
    "/api/art/tok",
    "/api/jobs/1",
    "/api/imports/20261129_101500_a1b2c3",
    f"/api/plugin/explicit/probe/{'a' * 64}/c1_mute_0.mp3",  # the Explicit content plugin's
    "/api/plugin/explicit/queue",
    "/api/plugin/explicit/setup",
]


def test_the_explicit_content_plugins_routes_are_in_the_guard_tests():
    assert {"plugin/explicit/decide", "plugin/explicit/songs", "plugin/explicit/setup"} <= set(POST_KINDS)
    assert {"/api/plugin/explicit/queue", "/api/plugin/explicit/setup"} <= set(GET_PATHS)


def test_the_tables_hold_the_routes_the_window_uses():
    assert set(server.API_JOB_KINDS) <= set(server.POST_ROUTES)
    assert {"settings", "cancel", "update", "resolve", "pick", "open", "reveal", "dismiss"} <= set(server.POST_ROUTES)
    assert not any(r.startswith("explicit_") for r in server.POST_ROUTES)  # the Explicit content plugin's routes now
    assert set(server.GET_ROUTES) == {
        "/api/status",
        "/api/library",
        "/api/settings",
        "/api/jobs",
        "/api/imports",
        "/api/cleanup",
        "/api/incoming",  # the New view (1.6.0)
        "/api/rules",  # what each iPod keeps (1.6.0)
        "/api/plugins",  # the plugins, their settings and their plans
        "/api/plugin_art",  # a plan's picture, from its plugin (1.8.0)
        "/api/activity",  # everything Pomona is doing, one row each (14 Dec 2026)
        "/api/health",  # the shown iPod's songs that can't play (1.8.0)
    }
    assert "health" in server.POST_ROUTES  # put right, remove, keep, or check again
    assert {"show", "rules", "keep"} <= set(server.POST_ROUTES)
    assert {"drop", "plugin_go", "plugin_skip", "plugin_look", "plugin_folder"} <= set(server.POST_ROUTES)
    assert set(server.PROGRAMS_ONLY) == {"open"}


def test_every_get_route_needs_its_own_host_and_the_token(api):
    app, port, _req = api
    host = f"127.0.0.1:{port}"
    for path in GET_PATHS:
        assert _raw(port, "GET", path, headers={"Host": host})[0] == 403, path
        assert _raw(port, "GET", path, headers={"Host": host, "X-Token": "not it"})[0] == 403, path
        assert _raw(port, "GET", path, headers={"Host": f"attacker.example:{port}", "X-Token": app.token})[0] == 421


def test_every_post_route_needs_its_host_its_origin_the_token_and_a_sane_length(api):
    app, port, _req = api
    ok = {"Host": f"127.0.0.1:{port}", "X-Token": app.token, "Content-Type": "application/json"}
    sized = {**ok, "Content-Length": "2"}
    no_token = {k: v for k, v in sized.items() if k != "X-Token"}
    for kind in POST_KINDS:
        path, body = f"/api/{kind}", b"{}"
        assert _raw(port, "POST", path, body, {**sized, "Host": f"attacker.example:{port}"})[0] == 421, kind
        assert _raw(port, "POST", path, body, {**sized, "Origin": "http://attacker.example"})[0] == 403, kind
        assert _raw(port, "POST", path, body, no_token)[0] == 403, kind
        assert _raw(port, "POST", f"{path}?t={app.token}", body, no_token)[0] == 403, kind  # never from the query
        assert _raw(port, "POST", path, headers={**ok, "Content-Length": str(server.MAX_BODY + 1)})[0] == 413, kind
        assert _raw(port, "POST", path, headers={**ok, "Content-Length": "-1"})[0] == 400, kind
    assert app.jobs.list_jobs() == []  # nothing was queued


def test_a_programs_only_route_refuses_any_origin_after_reading_the_body(api):
    """The no-Origin rule for /api/open comes after the body is read, as before: a bad body is a 400 first."""
    app, port, _req = api
    h = {"Host": f"127.0.0.1:{port}", "X-Token": app.token, "Origin": f"http://127.0.0.1:{port}"}
    assert _raw(port, "POST", "/api/open", b"{}", {**h, "Content-Length": "2"})[0] == 403
    assert _raw(port, "POST", "/api/open", b"{x", {**h, "Content-Length": "2"})[0] == 400
    del h["Origin"]
    assert _raw(port, "POST", "/api/open", b"{}", {**h, "Content-Length": "2"})[0] == 200


def test_api_get_answers_none_for_a_path_it_does_not_have(api):
    app, _port, _req = api
    for path in ("/api/nothing", "/api/jobs/x", "/api/jobs/1/", "/api/status/", "/api/", "/api/imports/../x"):
        assert server._api_get(app, path, {}) is None, path
    for path in ("/api/imports/1", "/api/imports/20261129_101500_a1b2c3/", "/api/imports/20261129_101500_A1B2C3"):
        assert server._api_get(app, path, {}) is None, path  # an import is named by its job's uid alone
    assert server._api_get(app, "/api/jobs/424242", {}) == server.Reply(404, {"error": "no such job"})
    assert server._api_get(app, "/api/imports/20261129_101500_a1b2c3", {}) == server.Reply(
        404, {"error": "no such import"}
    )
    assert server._api_get(app, "/api/art/none", {"s": ["50"]}) == server.Reply(404, {"error": "no cover"})
    with pytest.raises(ValueError):
        server._api_get(app, "/api/art/none", {"s": ["big"]})  # the handler answers 500


@pytest.mark.parametrize(
    "value, n", [(None, 0), ("", 0), ("0", 0), ("12", 12), (" 7 ", 7), ("-3", -3), ("abc", -1), ("1.5", -1)]
)
def test_content_length(value, n):
    assert server._content_length(value) == n


def test_the_body_must_be_a_json_object():
    assert server._json_object(b"") == {} and server._json_object(b'{"a": 1}') == {"a": 1}
    for bad in (b"[1]", b'"x"', b"null", b"3"):
        with pytest.raises(ValueError, match="JSON object"):
            server._json_object(bad)
    with pytest.raises(json.JSONDecodeError):
        server._json_object(b"{not json")


def test_job_titles():
    assert server._count(1, "song") == "1 song" and server._count(0, "track") == "0 tracks"
    assert server._what({"folder": "/x/Album One"}) == "Album One"
    assert server._what({"folder": "/x/Album One", "files": ["a", "b"]}) == "2 songs from Album One"
    assert server._what({}) == ""
    assert server._fix_covers_title({"images": {"1": "/x/front.jpg"}}) == "Set the cover of 1 song from front.jpg"
    assert server._fix_covers_title({"ids": ["1", "2"]}) == "Find covers for 2 songs without one"
    assert server._fix_covers_title({"ids": ["1"]}) == "Find covers for 1 song without one"
    assert server._fix_covers_title({}) == "Find covers for all songs without one"


def test_each_handler_class_serves_its_own_app():
    a, b = object(), object()
    ha, hb = server.make_handler(a), server.make_handler(b)
    assert ha.app is a and hb.app is b and issubclass(ha, server.Handler) and ha is not hb


class _FakeRefused:
    """Just enough of a handler for Handler._refuse: headers, a body to read, a socket, and a recorded answer."""

    def __init__(self, length, body):
        import io

        self.headers = {"Content-Length": length}
        self.rfile = io.BytesIO(body)
        self.timeouts, self.sent, self.close_connection = [], [], False
        self.connection = type("Conn", (), {"settimeout": lambda _s, t: self.timeouts.append(t)})()

    def _send(self, code, body):
        self.sent.append((code, body))


def test_a_refused_post_reads_its_small_body_before_answering_and_closes():
    """Closing with the body unread lets Windows reset the connection; the reset can beat the answer (seen in CI)."""
    f = _FakeRefused("2", b"{}next")
    server.Handler._refuse(f, 421, "wrong host")
    assert f.rfile.tell() == 2 and f.timeouts == [server.DRAIN_TIMEOUT]
    assert f.sent == [(421, {"error": "wrong host"})] and f.close_connection is True


@pytest.mark.parametrize("length", [str(server.DRAIN_MAX + 1), "0", "-5", "abc"])
def test_a_refused_post_with_a_large_empty_or_odd_length_is_answered_without_reading(length):
    f = _FakeRefused(length, b"x" * 10)
    server.Handler._refuse(f, 403, "forbidden")
    assert f.rfile.tell() == 0 and f.timeouts == [] and f.sent == [(403, {"error": "forbidden"})] and f.close_connection


def _post_raw(port, head, body, wait=5.0):
    """A POST over a bare socket; returns everything the server sent before it closed."""
    import socket

    s = socket.create_connection(("127.0.0.1", port), timeout=wait)
    try:
        s.sendall(head + body)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
        return got
    finally:
        s.close()


def test_a_refused_caller_gets_the_whole_answer_before_the_connection_closes(api):
    _app, port, _req = api
    head = f"POST /api/send HTTP/1.1\r\nHost: attacker.example:{port}\r\nContent-Length: 2\r\n\r\n".encode()
    got = _post_raw(port, head, b"{}")
    assert got.startswith(b"HTTP/1.0 421") and got.endswith(b'{"error": "wrong host"}')


def test_a_caller_that_never_sends_its_body_cant_hold_the_server(api, monkeypatch):
    import time

    _app, port, _req = api
    monkeypatch.setattr(server, "DRAIN_TIMEOUT", 0.3)
    head = f"POST /api/send HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 50\r\n\r\n".encode()
    t0 = time.monotonic()
    got = _post_raw(port, head, b"{}")  # 2 of the 50 bytes it declared, then nothing; no token either
    assert got.startswith(b"HTTP/1.0 403") and time.monotonic() - t0 < 3
