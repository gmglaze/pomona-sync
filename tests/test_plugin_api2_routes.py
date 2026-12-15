"""Plugin API 2, routes (base.Route): a plugin's own routes in the local API at /api/plugin/<id>/<name>, behind the
same ordered checks as every route (host, origin, token, size, JSON, paths), a plugin switched off answering 404 and
running nothing, and file routes that serve only from the plugin's own data folders. Through a real HTTP client against
the real server (fake device)."""

import http.client
import json
import os
from pathlib import Path

import pytest

from pomona import config
from pomona.plugins import REGISTRY, JobKind, Plugin, base
from pomona.plugins.base import Route
from pomona.plugins.runtime import Host

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

CALLS: list[tuple[str, dict]] = []
SHA = "0123abcd"


def _info(host, body):
    CALLS.append(("info", body))
    return {"hello": "there", "query": body}


def _echo(host, body):
    CALLS.append(("echo", body))
    job = host.queue("tidy", {"folder": body["folder"]})  # the owner pressed something: it may queue
    return {"folder": body["folder"], "job": job["kind"]}


def _clip(host, body):
    sha, name = body["parts"]
    return host.data("clips") / sha / name


def _elsewhere(host, body):
    return Path(body["to"])


def _boom(host, body):
    raise RuntimeError("a mistake")


def _cant(host, body):
    raise ValueError("no folder set")


def _not_an_object(host, body):
    return ["a", "list"]


class Routed(Plugin):
    id = "routed"
    name = "Routed"
    description = "Routes of its own (a plugin for tests)."
    jobs = (JobKind("tidy", "Tidy", lambda ctx: {}),)
    data_folders = ("clips",)
    routes = (
        Route("info", "GET", _info),
        Route("look", "GET", _info, paths=lambda b: [b.get("folder")]),  # a GET that names a path
        Route("echo", "POST", _echo, paths=lambda b: [b.get("folder")]),
        Route("clip", "GET", _clip, file=True, parts=(r"[0-9a-f]{8}", r"[a-z0-9_]+\.(mp3|txt|exe)")),
        Route("elsewhere", "GET", _elsewhere, file=True),
        Route("boom", "POST", _boom),
        Route("cant", "POST", _cant),
        Route("list", "POST", _not_an_object),
    )


@pytest.fixture
def routed(api, places):
    CALLS.clear()
    p = REGISTRY.register(Routed())
    config.save_settings({"plugins": {"routed": {"enabled": True}}})
    app, port, _req = api
    clips = config.DATA / "clips" / SHA
    clips.mkdir(parents=True)
    (clips / "a.mp3").write_bytes(b"ID3 not really")
    (clips / "a.txt").write_text("words", encoding="utf-8")
    (clips / "a.exe").write_bytes(b"MZ")
    yield app, port, places[0]
    REGISTRY.unregister(p.id)


def _raw(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    h = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if data is not None and "Content-Length" not in h:
        h["Content-Length"] = str(len(data))
    for k, v in h.items():
        c.putheader(k, v)
    c.endheaders(data)
    r = c.getresponse()
    raw = r.read()
    out = r.status, {k.lower(): v for k, v in r.getheaders()}, raw
    c.close()
    return out


def _json(raw):
    return json.loads(raw or b"{}")


def _tok(app, **more):
    return {"X-Token": app.token, "Content-Type": "application/json", **more}


# ---- JSON routes --------------------------------------------------------------------------------------------------
def test_a_get_route_answers_with_the_query(routed):
    app, port, _songs = routed
    code, h, raw = _raw(port, "GET", "/api/plugin/routed/info?x=1&x=2&y=", headers=_tok(app))
    assert code == 200 and _json(raw) == {"hello": "there", "query": {"x": "1", "parts": []}}
    assert h["content-security-policy"].startswith("default-src 'self'")


def test_a_post_route_has_its_paths_checked_and_may_queue_a_job(routed, tmp_path):
    app, port, music = routed
    code, _h, raw = _raw(port, "POST", "/api/plugin/routed/echo", {"folder": str(music / "new")}, _tok(app))
    assert code == 200 and _json(raw) == {"folder": str(music / "new"), "job": "routed.tidy"}
    assert [j.kind for j in app.jobs.list_jobs()] == ["routed.tidy"]
    code, _h, raw = _raw(port, "POST", "/api/plugin/routed/echo", {"folder": str(tmp_path)}, _tok(app))
    assert code == 403 and [c for c, _ in CALLS] == ["echo"]  # refused before the route ran


def test_a_get_route_has_its_paths_checked_too(routed, tmp_path):
    from urllib.parse import quote

    app, port, music = routed
    code, _h, raw = _raw(port, "GET", f"/api/plugin/routed/look?folder={quote(str(music))}", headers=_tok(app))
    assert code == 200 and _json(raw)["query"]["folder"] == str(music)
    code, _h, raw = _raw(port, "GET", f"/api/plugin/routed/look?folder={quote(str(tmp_path))}", headers=_tok(app))
    assert code == 403 and "outside your music folders" in _json(raw)["error"]
    assert _raw(port, "GET", "/api/plugin/routed/look", headers=_tok(app))[0] == 400  # no path: not a request
    assert [c for c, _ in CALLS] == ["info"]  # the route ran only for the path it may use


@pytest.mark.parametrize(
    "name, code, why",
    [("cant", 400, "ValueError: no folder set"), ("list", 400, "not an object"), ("nothing", 404, "not found")],
)
def test_a_route_that_cant_answers_400_and_an_unknown_one_404(routed, name, code, why):
    app, port, _songs = routed
    got, _h, raw = _raw(port, "POST", f"/api/plugin/routed/{name}", {}, _tok(app))
    assert got == code and why in _json(raw)["error"]
    assert REGISTRY.off("routed") == ""


def test_a_route_that_raises_is_a_mistake_in_the_plugin(routed):
    app, port, _songs = routed
    code, _h, raw = _raw(port, "POST", "/api/plugin/routed/boom", {}, _tok(app))
    assert code == 400 and "RuntimeError" in _json(raw)["error"]
    assert "its route boom" in REGISTRY.off("routed")  # off for the rest of this run
    code, _h, raw = _raw(port, "GET", "/api/plugin/routed/info", headers=_tok(app))
    assert code == 404 and _json(raw) == {"error": "Routed is switched off"}


def test_a_route_of_a_feature_of_the_app_that_raises_leaves_it_on(routed, monkeypatch):
    app, port, _songs = routed
    monkeypatch.setattr(Routed, "part_of_pomona", True)
    code, _h, _raw_body = _raw(port, "POST", "/api/plugin/routed/boom", {}, _tok(app))
    assert code == 400 and REGISTRY.off("routed") == ""


def test_a_plugin_switched_off_answers_404_and_runs_nothing(routed):
    app, port, music = routed
    config.save_settings({"plugins": {"routed": {"enabled": False}}})
    for method, path, body in (
        ("GET", "/api/plugin/routed/info", None),
        ("POST", "/api/plugin/routed/echo", {"folder": str(music / "new")}),
        ("GET", f"/api/plugin/routed/clip/{SHA}/a.mp3?t=", None),
    ):
        code, _h, raw = _raw(port, method, path.replace("?t=", f"?t={app.token}"), body, _tok(app))
        assert code == 404 and _json(raw) == {"error": "Routed is switched off"}, path
    assert CALLS == [] and app.jobs.list_jobs() == []


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/plugin/nobody/info"),
        ("GET", "/api/plugin/routed/echo"),  # a POST route
        ("POST", "/api/plugin/routed/info"),  # a GET route
        ("GET", "/api/plugin/routed/info/extra"),  # a segment it doesn't take
        ("GET", "/api/plugin/Routed/info"),
        ("GET", "/api/plugin/routed"),
    ],
)
def test_anything_else_under_the_prefix_is_404(routed, method, path):
    app, port, _songs = routed
    code, _h, raw = _raw(port, method, path, {} if method == "POST" else None, _tok(app))
    assert code == 404 and _json(raw) == {"error": "not found"} and CALLS == []


# ---- the checks every route has -----------------------------------------------------------------------------------
def test_the_host_origin_and_token_are_checked_first(routed):
    app, port, music = routed
    body = {"folder": str(music / "new")}
    assert _raw(port, "GET", "/api/plugin/routed/info", headers={**_tok(app), "Host": "evil.example"})[0] == 421
    assert _raw(port, "POST", "/api/plugin/routed/echo", body, {**_tok(app), "Host": "evil.example"})[0] == 421
    evil = {**_tok(app), "Origin": "http://evil.example"}
    assert _raw(port, "POST", "/api/plugin/routed/echo", body, evil)[0] == 403
    assert _raw(port, "GET", "/api/plugin/routed/info")[0] == 403
    assert _raw(port, "POST", "/api/plugin/routed/echo", body, {"Content-Type": "application/json"})[0] == 403
    assert _raw(port, "POST", f"/api/plugin/routed/echo?t={app.token}", body)[0] == 403  # never in the query
    assert _raw(port, "GET", f"/api/plugin/routed/info?t={app.token}")[0] == 403  # a JSON route: X-Token only
    assert CALLS == [] and app.jobs.list_jobs() == []


def test_the_body_is_checked_before_the_route(routed):
    app, port, _songs = routed
    h = _tok(app)
    assert _raw(port, "POST", "/api/plugin/routed/echo", headers={**h, "Content-Length": str(2 << 20)})[0] == 413
    assert _raw(port, "POST", "/api/plugin/routed/echo", b"[1]", h)[0] == 400
    assert _raw(port, "POST", "/api/plugin/routed/echo", b"not json", h)[0] == 400
    assert CALLS == []


# ---- file routes --------------------------------------------------------------------------------------------------
def test_a_file_route_serves_from_its_data_folder_with_the_token_in_the_query(routed):
    app, port, _songs = routed
    code, h, raw = _raw(port, "GET", f"/api/plugin/routed/clip/{SHA}/a.mp3?t={app.token}")
    assert code == 200 and raw == b"ID3 not really" and h["content-type"] == "audio/mpeg"
    code, h, raw = _raw(port, "GET", f"/api/plugin/routed/clip/{SHA}/a.txt", headers=_tok(app))
    assert code == 200 and raw == b"words" and h["content-type"].startswith("text/plain")


@pytest.mark.parametrize(
    "path",
    [
        f"/api/plugin/routed/clip/{SHA}/a.exe",  # a type it doesn't serve
        f"/api/plugin/routed/clip/{SHA}/b.mp3",  # not there
        "/api/plugin/routed/clip/zzzzzzzz/a.mp3",  # a segment its pattern refuses
        f"/api/plugin/routed/clip/{SHA}/..%2Fa.mp3",
        f"/api/plugin/routed/clip/{SHA}/%2E%2E",
        f"/api/plugin/routed/clip/{SHA}",
    ],
)
def test_a_file_route_serves_nothing_else(routed, path):
    app, port, _songs = routed
    code, _h, _raw_body = _raw(port, "GET", f"{path}?t={app.token}")
    assert code == 404


def test_a_file_route_cant_leave_its_data_folders(routed, tmp_path):
    app, port, _songs = routed
    outside = tmp_path / "secret.txt"
    outside.write_text("no", encoding="utf-8")
    other = config.DATA / "plugins" / "another" / "x.txt"
    other.parent.mkdir(parents=True)
    other.write_text("theirs", encoding="utf-8")
    own = config.DATA / "plugins" / "routed" / "x.txt"
    own.parent.mkdir(parents=True)
    own.write_text("mine", encoding="utf-8")
    link = config.DATA / "clips" / "link.txt"
    try:
        os.symlink(outside, link)
    except OSError, NotImplementedError:
        link = None
    tries = [outside, other, config.DATA / "clips" / ".." / "settings.txt", config.SETTINGS]
    for f in [*tries, *([link] if link else [])]:
        code, _h, _raw_body = _raw(port, "GET", f"/api/plugin/routed/elsewhere?to={f}&t={app.token}")
        assert code == 404, f
    code, _h, raw = _raw(port, "GET", f"/api/plugin/routed/elsewhere?to={own}&t={app.token}")
    assert code == 200 and raw == b"mine"  # its own state folder is its too


# ---- the declarations ---------------------------------------------------------------------------------------------
class _Bad(Plugin):
    id = "bad"
    name = "Bad"
    description = "For tests."


@pytest.mark.parametrize(
    "routes, why",
    [
        ((Route("Info", "GET", _info),), "short lower-case name"),
        ((Route("x", "PUT", _info),), "GET or POST"),  # type: ignore[arg-type]
        ((Route("x", "POST", _info, file=True),), "only a GET route"),
        ((Route("x", "GET", _info, parts=("a",) * 5),), "at most 4"),
        ((Route("x", "GET", _info, parts=("(",)),), "doesn't compile"),
        ((Route("x", "GET", _info), Route("x", "GET", _info)), "unique names"),
    ],
)
def test_a_route_that_doesnt_describe_itself_properly_is_refused(routes, why):
    with pytest.raises(ValueError, match=why):
        base.check_plugin(type("B", (_Bad,), {"routes": routes}))


def test_a_get_and_a_post_may_share_a_name():
    base.check_plugin(type("B", (_Bad,), {"routes": (Route("x", "GET", _info), Route("x", "POST", _info))}))


def test_data_folders_are_pomonas_own_plugins_and_never_another_folder(routed):
    with pytest.raises(ValueError, match="only Pomona's own plugins"):
        REGISTRY.register(type("B", (_Bad,), {"data_folders": ("bad",)})(), source="C:/plugins/bad")
    for name in ("clips", "work", "reports"):
        with pytest.raises(ValueError, match="another's"):
            REGISTRY.register(type("B", (_Bad,), {"data_folders": (name,)})())
    with pytest.raises(ValueError, match="data folders"):
        base.check_plugin(type("B", (_Bad,), {"data_folders": ("../up",)}))
    with pytest.raises(ValueError, match="no data folder"):
        Host(None, REGISTRY.get("routed")).data("work")  # type: ignore[arg-type]  # only its own folders
    assert Host(None, REGISTRY.get("routed")).data("clips") == config.DATA / "clips"  # type: ignore[arg-type]
