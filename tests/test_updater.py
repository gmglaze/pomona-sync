"""Updates: which release each channel takes, the checksum gate, and never installing during a sync."""
import hashlib, io, json

import pytest

from pomona import config, updater


@pytest.fixture(autouse=True)
def updates_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "DIR", tmp_path / "updates")
    monkeypatch.setattr(updater, "current_version", lambda: "1.0.0-rc.3")
    monkeypatch.setenv("POMONA_UPDATE_TEST", "1")


def rel(tag, pre=False, sha=True):
    assets = [{"name": "Pomona-Setup.exe", "size": 9, "browser_download_url": f"https://x/{tag}/Pomona-Setup.exe"}]
    if sha: assets.append({"name": "Pomona-Setup.exe.sha256", "browser_download_url": f"https://x/{tag}/Pomona-Setup.exe.sha256"})
    return {"tag_name": tag, "prerelease": pre, "draft": False, "assets": assets, "html_url": f"https://x/{tag}"}


def test_versions_sort_release_candidates_before_their_release():
    p = updater.parse
    assert p("v1.0.0-rc.3") < p("v1.0.0-rc.10") < p("v1.0.0") < p("v1.0.1-rc.1") < p("v1.1.0")
    assert p("not a version") is None


def test_production_takes_only_full_releases_and_staging_takes_test_builds():
    rs = [rel("v1.0.0"), rel("v1.0.1-rc.1", pre=True), rel("v0.9.0")]
    assert updater.pick(rs, "production")["tag_name"] == "v1.0.0"
    assert updater.pick(rs, "staging")["tag_name"] == "v1.0.1-rc.1"


def test_a_release_without_a_checksum_is_never_offered():
    assert updater.pick([rel("v2.0.0", sha=False)], "production") is None


def serve(monkeypatch, releases, payload=b"installer", published=None):
    digest = published or hashlib.sha256(payload).hexdigest()
    def urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        if "api.github.com" in url: body = json.dumps(releases).encode()
        elif url.endswith(".sha256"): body = f"{digest}  Pomona-Setup.exe".encode()
        else: body = payload
        r = Resp(body); r.headers = {"ETag": '"e1"'}
        return r
    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)


class Resp(io.BytesIO):
    pass


def test_newer_release_is_downloaded_and_verified(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)])
    config.save_settings({"update_channel": "staging"})
    u = updater.Updater(); u.check()
    assert u.state == "ready" and u.ready_installer().parent.name == "v1.0.0-rc.4"


def test_a_download_that_does_not_match_its_checksum_is_thrown_away(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)], published="0" * 64)
    config.save_settings({"update_channel": "staging"})
    u = updater.Updater(); u.check()
    assert u.state == "error" and "checksum" in u.error and u.ready_installer() is None


def test_production_ignores_a_test_build(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)])
    config.save_settings({"update_channel": "production"})
    u = updater.Updater(); u.check()
    assert u.state == "idle" and u.ready_installer() is None


def test_never_installs_during_a_sync_and_installs_once_it_is_done(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)])
    config.save_settings({"update_channel": "staging"})
    busy = {"on": True}; launched, exited = [], []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **k: launched.append(args))
    u = updater.Updater(busy=lambda: busy["on"], exit_app=lambda: exited.append(1)); u.check()
    assert u.apply() == "after the current sync" and not launched and u.apply_when_idle
    busy["on"] = False
    assert u.apply() == "installing" and exited == [1]
    assert "/VERYSILENT" in launched[0] and "/RELAUNCH=1" in launched[0]
