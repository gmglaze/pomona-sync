"""The local API's routes through a real HTTP client (fake device): status, library, settings, jobs, cancel,
resolve, static files and the errors a client gets for bad input."""

import json

from pomona import config, jobs, library


def _post(req, app, path, body):
    return req(path, data=json.dumps(body).encode(), headers={"X-Token": app.token, "Content-Type": "application/json"})


def test_status_and_library(api, ipod_dirs):
    app, _port, req = api
    library.save_snapshot({"taken": "t", "songs": [{"id": "1"}], "albums": [], "stats": {"songs": 1}}, ipod_dirs)
    app.jobs.snapshot = library.load_snapshot(ipod_dirs)
    code, _, body = req("/api/status", headers={"X-Token": app.token})
    s = json.loads(body)
    assert code == 200 and s["fake"] is True and s["snapshot"]["stats"] == {"songs": 1} and s["active"] == []
    code, _, body = req("/api/library", headers={"X-Token": app.token})
    assert code == 200 and json.loads(body)["songs"] == [{"id": "1"}]


def test_every_api_route_needs_the_token(api):
    _app, _port, req = api
    for path in ("/api/status", "/api/library", "/api/settings", "/api/jobs", "/api/jobs/1"):
        assert req(path)[0] == 403, path
    assert req("/api/refresh", data=b"{}")[0] == 403


def test_settings_round_trip(api):
    app, _port, req = api
    code, _, body = _post(req, app, "/api/settings", {"settings": {"theme": "aurora"}, "rules": {"lyrics": False}})
    assert (
        code == 200
        and json.loads(body)["settings"]["theme"] == "aurora"
        and json.loads(body)["rules"]["lyrics"] is False
    )
    code, _, body = req("/api/settings", headers={"X-Token": app.token})
    assert json.loads(body)["settings"]["theme"] == "aurora"
    assert 'data-theme="aurora"' in req("/")[2]


def test_jobs_list_detail_and_cancel(api, monkeypatch):
    app, _port, req = api
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    code, _, body = _post(req, app, "/api/remove", {"ids": ["5", "6"]})
    j = json.loads(body)
    assert code == 200 and j["kind"] == "remove" and j["title"] == "Remove 2 tracks"
    code, _, body = req("/api/jobs", headers={"X-Token": app.token})
    assert next(x["id"] for x in json.loads(body)) == j["id"]
    code, _, body = req(f"/api/jobs/{j['id']}", headers={"X-Token": app.token})
    assert code == 200 and json.loads(body)["params"] == {"ids": ["5", "6"]}
    assert req("/api/jobs/999999", headers={"X-Token": app.token})[0] == 404
    import time

    t0 = time.time()
    while app.jobs.get_job(j["id"]).state != "waiting" and time.time() - t0 < 5:
        time.sleep(0.05)
    code, _, body = _post(req, app, "/api/cancel", {"id": j["id"]})
    assert code == 200 and json.loads(body)["ok"] is True


def test_bad_requests_get_clear_errors(api):
    app, _port, req = api
    assert _post(req, app, "/api/bogus", {})[0] == 404
    code, _, body = _post(req, app, "/api/remove", {})
    assert code == 400 and "error" in json.loads(body)
    code, _, body = req(
        "/api/settings", data=b"{not json", headers={"X-Token": app.token, "Content-Type": "application/json"}
    )
    assert code == 400


def test_resolve_finds_dropped_names_under_the_library_roots(api, tmp_path):
    app, _port, req = api
    (tmp_path / "Music" / "Album A").mkdir(parents=True)
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")]}), encoding="utf-8")
    _code, _, body = _post(req, app, "/api/resolve", {"names": ["Album A", "Not There"]})
    got = {x["name"]: x["path"] for x in json.loads(body)}
    assert got["Album A"].endswith("Album A") and got["Not There"] is None


def test_static_files_and_traversal(api):
    _app, _port, req = api
    code, h, _body = req("/static/app.js")
    assert code == 200 and "javascript" in {k.lower(): v for k, v in h.items()}["content-type"]
    assert req("/static/../server.py")[0] == 404
    assert req("/static/%2e%2e/server.py")[0] == 404
    assert req("/nowhere")[0] == 404


def test_update_route_without_an_updater(api):
    app, _port, req = api
    code, _, body = _post(req, app, "/api/update", {"action": "check"})
    assert code == 200 and "off" in json.loads(body)["result"]
