"""The explicit pipeline through the local API and the automation inbox, as the Explicit content plugin's routes
(/api/plugin/explicit/<name>) and kinds of job: the listening queue (GET queue), the probe excerpts (a token-checked
GET, as covers are), a listener's decisions, the worker test, the two job kinds with every path they write checked
first (by their new names and their old ones), and the Settings keys. Made-up songs and masked tokens only."""

import json
import time

import pytest

from conftest import make_track
from pomona import config, inbox
from pomona.plugins.explicit_content.explicit import record, service

SHA = "cd" * 32
OWN = "/api/plugin/explicit"  # the plugin's routes


def _post(req, app, path, body):
    code, _, text = req(
        path, data=json.dumps(body).encode(), headers={"X-Token": app.token, "Content-Type": "application/json"}
    )
    return code, json.loads(text) if text.startswith(("{", "[")) else text


def _get(req, app, path):
    code, headers, text = req(path, headers={"X-Token": app.token})
    return code, headers, text


def _roots(tmp_path):
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")]}), encoding="utf-8")


def _record(tmp_path, state="review", located=True, file=None):
    """A track scanned to S7, with one candidate and its probe files."""
    st = service.store()
    f = file or tmp_path / "Music" / "Glass Album" / "03. Nova - Glass Heart EXPLICIT.mp3"
    rec = record.new(SHA, f)
    c = {
        "id": "c1",
        "t0": 12.5,
        "t1": 12.8,
        "label": "f-word",
        "cls": "strong",
        "masked": "f***",
        "action": "clean",
        "status": "confirmed",
        "rule": "predicted",
        "reason": "heard where the lyrics have it",
        "evidence": {
            "reads_agreeing": 2,
            "reads_run": 6,
            "p_max": 0.69,
            "models": ["base", "small"],
            "lyric": "predicted",
            "flags": {
                "loop": False,
                "tail": False,
                "lyric_predicted": True,
                "near_hook_word": False,
                "sub_gate": False,
            },
            "hits": [],
            "apple": "explicit",
        },
        "window": [12.455, 12.87],
    }
    if located:
        c["locate"] = {
            "seg": [2.5, 22.8],
            "vocal_share": 0.1,
            "shares": {"vocals": 0.1},
            "onset_found": True,
            "onset_shift_ms": -210,
            "t0": 12.245,
            "t1": 12.87,
            "d_prev": 0.42,
            "d_next": None,
            "local_peak": 0.8,
        }
        c["techniques"], c["technique"] = ["mute", "repeat_prev"], "mute"
        c["probes"] = [
            {"name": "mute_0", "file": "c1_mute_0.mp3", "tech": "mute", "offset_ms": 0, "over": False, "peak": 0.5}
        ]
        st.probes_dir(SHA).mkdir(parents=True, exist_ok=True)
        (st.probes_dir(SHA) / "c1_mute_0.mp3").write_bytes(b"ID3 an excerpt")
    rec["state"], rec["stage"], rec["candidates"] = state, "S7", [c]
    st.save(rec)
    return rec


def test_the_queue_lists_tracks_with_their_words_masked(api, tmp_path):
    app, _port, req = api
    _record(tmp_path)
    code, _, text = _get(req, app, f"{OWN}/queue")
    q = json.loads(text)
    assert code == 200 and q["setup"] == {
        "on": False,
        "ready": False,
        "note": "audio scan not set up: it is switched off in Settings",
    }
    [t] = q["tracks"]
    assert t["state"] == "review" and t["pending"] == 1 and q["counts"] == {"review": 1}
    c = t["candidates"][0]
    assert (c["masked"], c["reads"], c["start"], c["vocal_share"], c["needs"]) == ("f***", "2/6", 12.245, 0.1, True)
    assert c["probes"][0]["file"] == "c1_mute_0.mp3"


def test_a_probe_plays_only_with_the_token(api, tmp_path):
    app, _port, req = api
    _record(tmp_path)
    path = f"{OWN}/probe/{SHA}/c1_mute_0.mp3"
    assert req(path)[0] == 403
    code, headers, _ = req(f"{path}?t={app.token}")  # an <audio> element sends the token in the query, as for covers
    assert code == 200 and headers["Content-Type"] == "audio/mpeg"
    assert req(f"{OWN}/probe/{SHA}/c1_other.mp3?t={app.token}")[0] == 404
    assert req(f"{OWN}/probe/{SHA}/..%2Fx.mp3?t={app.token}")[0] == 404
    assert req(f"{OWN}/probe/{'x' * 64}/c1_mute_0.mp3?t={app.token}")[0] == 404


def test_a_listener_approves_picks_an_offset_or_says_not_explicit(api, tmp_path):
    app, _port, req = api
    _record(tmp_path)
    code, view = _post(
        req,
        app,
        f"{OWN}/decide",
        {"sha": SHA, "id": "c1", "action": "approve", "technique": "repeat_prev", "offset_ms": -20},
    )
    d = view["candidates"][0]["decision"]
    assert (
        code == 200
        and view["state"] == "approved"
        and (d["by"], d["technique"], d["offset_ms"]) == ("human", "repeat_prev", -20)
    )
    code, view = _post(req, app, f"{OWN}/decide", {"sha": SHA, "id": "c1", "action": "not_explicit"})
    assert view["state"] == "clean" and view["candidates"][0]["decision"]["action"] == "not_explicit"
    code, view = _post(req, app, f"{OWN}/decide", {"sha": SHA, "id": "c1", "action": "undo"})
    assert view["state"] == "review" and view["candidates"][0]["decision"] is None
    assert service.store().load(SHA)["state"] == "review"


@pytest.mark.parametrize(
    "body, error",
    [
        ({"sha": "../x", "id": "c1", "action": "approve"}, "SHA-256"),
        ({"sha": SHA, "id": "c9", "action": "approve"}, "no such word"),
        ({"sha": SHA, "id": "c1", "action": "delete"}, "action must be"),
        ({"sha": SHA, "id": "c1", "action": "approve", "technique": "louder"}, "technique must be"),
        ({"sha": SHA, "id": "c1", "action": "approve", "offset_ms": 900}, "offset_ms"),
        ({"sha": SHA, "id": "c1", "action": "approve", "offset_ms": True}, "offset_ms"),
        ({"sha": "ef" * 32, "id": "c1", "action": "approve"}, "no such track"),
    ],
)
def test_a_decision_it_cannot_take_is_a_400(api, tmp_path, body, error):
    app, _port, req = api
    _record(tmp_path)
    code, got = _post(req, app, f"{OWN}/decide", body)
    assert code == 400 and error in got["error"]


def test_a_word_not_located_yet_cannot_be_approved(api, tmp_path):
    app, _port, req = api
    _record(tmp_path, located=False)
    code, got = _post(req, app, f"{OWN}/decide", {"sha": SHA, "id": "c1", "action": "approve"})
    assert code == 400 and "not been located" in got["error"]
    assert _post(req, app, f"{OWN}/decide", {"sha": SHA, "id": "c1", "action": "not_explicit"})[0] == 200


def test_an_installed_track_takes_no_more_decisions(api, tmp_path):
    app, _port, req = api
    _record(tmp_path, state="installed")
    code, got = _post(req, app, f"{OWN}/decide", {"sha": SHA, "id": "c1", "action": "undo"})
    assert code == 400 and "already installed" in got["error"]


def test_test_worker_without_a_worker_says_what_to_set(api):
    app, _port, req = api
    code, got = _post(req, app, f"{OWN}/ping", {})
    assert code == 200 and got == {
        "ok": False,
        "error": "audio scan not set up: press Set up audio scan in Settings, or name your own worker's parts there",
    }


def test_a_scan_is_a_local_job_for_a_folder_in_the_music_folders(api, tmp_path, monkeypatch):
    app, _port, req = api
    monkeypatch.setattr(app.jobs, "submit", lambda j: j)  # queued, not run
    _roots(tmp_path)
    folder = tmp_path / "Music" / "Glass Album"
    make_track(folder, "03. Nova - Glass Heart.mp3")
    code, job = _post(req, app, "/api/plugin_job", {"kind": "explicit.scan", "folder": str(folder)})
    assert code == 200 and job["kind"] == "explicit.scan" and job["title"] == "Scan Glass Album for explicit words"
    assert job["tracks"] == 1
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    code, got = _post(req, app, "/api/plugin_job", {"kind": "explicit_scan", "folder": str(outside)})  # its old name
    assert code == 403 and "outside your music folders" in got["error"]
    bad = {"kind": "explicit.scan", "folder": str(folder), "files": ["../x.mp3"]}
    assert _post(req, app, "/api/plugin_job", bad)[0] == 400
    assert _post(req, app, "/api/explicit_scan", {"folder": str(folder)})[0] == 404  # the route before the plugin


def _clean(req, app, body):
    return _post(req, app, "/api/plugin_job", {"kind": "explicit.clean", **body})


def test_a_clean_job_has_every_path_it_writes_checked_first(api, tmp_path, monkeypatch):
    app, _port, req = api
    monkeypatch.setattr(app.jobs, "submit", lambda j: j)
    _roots(tmp_path)
    _record(tmp_path, state="approved")
    code, job = _clean(req, app, {"tracks": [SHA]})
    assert code == 200 and job["kind"] == "explicit.clean" and job["title"] == "Make clean versions of 1 song"
    code, job = _clean(req, app, {})
    assert code == 200 and job["title"] == "Make clean versions of the approved songs"
    # the album folder is a music folder itself: its _to_delete would go beside it, outside the music folders
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music" / "Glass Album")]}), encoding="utf-8")
    code, got = _clean(req, app, {"tracks": [SHA]})
    assert code == 403 and "_to_delete" in got["error"]
    config.RULES.write_text(
        json.dumps(
            {"library_roots": [str(tmp_path / "Music" / "Glass Album")], "explicit_pipeline": {"to_delete": "inside"}}
        ),
        encoding="utf-8",
    )
    assert _clean(req, app, {"tracks": [SHA]})[0] == 200
    for bad in ({"tracks": "all"}, {"tracks": ["nope"]}, {"tracks": ["ef" * 32]}):
        assert _clean(req, app, bad)[0] == 400


def test_the_inbox_offers_the_explicit_jobs_with_the_same_checks(api, tmp_path, monkeypatch):
    app, _port, _req = api
    monkeypatch.setattr(app.jobs, "submit", lambda j: j)
    _roots(tmp_path)
    folder = tmp_path / "Music" / "Glass Album"
    make_track(folder, "03. Nova - Glass Heart.mp3")
    config.save_settings({"automation_inbox": True})
    box, outbox = inbox.folders()
    box.mkdir(parents=True, exist_ok=True)
    asks = (("ok", "explicit_scan", {"folder": str(folder)}), ("far", "explicit_scan", {"folder": str(tmp_path)}))
    for rid, kind, body in (*asks, ("new", "explicit.scan", {"folder": str(folder)})):  # its old name and its new one
        r = {"token": app.token, "id": rid, "kind": kind, "body": body, "created": time.time()}
        (box / f"{rid}.json").write_text(json.dumps(r), encoding="utf-8")
    inbox.Inbox(app).poll_once()
    assert (
        json.loads((outbox / "ok.json").read_text())["job"]["title"]
        == "Scan Glass Album for explicit words (automation)"
    )
    assert json.loads((outbox / "far.json").read_text())["state"] == "refused"
    assert json.loads((outbox / "new.json").read_text())["job"]["kind"] == "explicit.scan"


def test_settings_keep_the_audio_scan_switch_and_paths(api, tmp_path):
    app, _port, req = api
    py = str(tmp_path / "worker" / "bin" / "python3")  # absolute on every platform (Windows needs a drive)
    code, got = _post(req, app, "/api/settings", {"settings": {"explicit_scan": True, "explicit_python": py}})
    assert code == 200 and got["settings"]["explicit_scan"] is True and got["settings"]["explicit_python"] == py
    code, got = _post(req, app, "/api/settings", {"settings": {"explicit_worker": "worker.txt"}})
    assert code == 400 and "explicit_worker" in got["error"]
