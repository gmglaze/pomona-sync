"""Updates: which release each channel takes, the checksum and signature gates, the download cap, and never
installing during a sync.

Every test gets its own release key pair (made with tools/gen_signing_key.py) in place of the owner's, and signs
with tools/sign_release.py. A key pair, file and signature made by the reference minisign tool are checked too, so
the format stays compatible with `minisign -V` even where that tool isn't installed (CI).
"""

import base64
import hashlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pomona import config, updater

TOOLS = Path(__file__).resolve().parent.parent / "tools"
SHIPPED_KEY = updater.PUBLIC_KEY  # what the code holds before any test swaps in its own key


def _tool(name):
    """tools/<name>.py as a module (tools/ is not a package)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


sign_release, gen_signing_key = _tool("sign_release"), _tool("gen_signing_key")
SECRET, PUBLIC = gen_signing_key.new_key()  # this test run's release key
OTHER_SECRET, OTHER_PUBLIC = gen_signing_key.new_key()  # anybody else's key
STAGING_SECRET, STAGING_PUBLIC = gen_signing_key.new_key()  # this test run's staging key (release candidates only)
SHIPPED_STAGING_KEY = updater.STAGING_KEY

# Made by minisign 0.11 for these tests only (`minisign -G -W`, then `minisign -S -t ...`); it signs nothing real.
KAT_PUBLIC = "RWSfBFzpZLnh03D4VYvDFnq5UBrLhNOwuUkcOiKehpPlhGyF2VRYtQjv"
KAT_SECRET = (
    "untrusted comment: minisign encrypted secret key\n"
    "RWQAAEIyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAnwRc6WS54dOCowiWLSdoAqaMfwMFSI9OU7/G0VkTZYey"
    "B5/7V594nnD4VYvDFnq5UBrLhNOwuUkcOiKehpPlhGyF2VRYtQjvAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n"
)
KAT_FILE = b"Example installer bytes for the known-answer test\n"
KAT_COMMENT = "timestamp:1795900000\tfile:Pomona-Setup.exe\ttag:v9.9.9\thashed"
KAT_SIG = (
    "untrusted comment: signature from minisign secret key\n"
    "RUSfBFzpZLnh07l6LgwEKpXaA1roDZS+bbpFwzs2MizQi19mgCdTr1zvCjBtnfaKFvX7Z9fmu0DSUTgj3p4UI2cUCv6u/DgLrQ8=\n"
    f"trusted comment: {KAT_COMMENT}\n"
    "yImnPkAJDAd7+if942X3GGJ4ynOZ0JM7S7qKrYhstfK27veonubBwkJRE4p9X4DA4jbTRA/qcfHTzJ9+Eq10CQ==\n"
)

needs_minisign = pytest.mark.skipif(not shutil.which("minisign"), reason="the minisign tool isn't installed here")


@pytest.fixture(autouse=True)
def updates_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "DIR", tmp_path / "updates")
    monkeypatch.setattr(updater, "current_version", lambda: "1.0.0-rc.3")
    monkeypatch.setattr(updater, "PUBLIC_KEY", PUBLIC)
    monkeypatch.setattr(updater, "STAGING_KEY", STAGING_PUBLIC)
    monkeypatch.setenv("POMONA_UPDATE_TEST", "1")
    monkeypatch.delenv("POMONA_UPDATE_REPO", raising=False)
    monkeypatch.delenv("MINISIGN_SECRET_KEY", raising=False)
    return tmp_path / "updates"


def signature(data: bytes, tag: str, secret=SECRET, file="Pomona-Setup.exe") -> str:
    return sign_release.sign_bytes(data, secret, sign_release.trusted_comment(file, tag, when=1795900000))


def rel(tag, pre=False, sha=True, sig=True, size=9):
    exe = {"name": "Pomona-Setup.exe", "browser_download_url": f"https://x/{tag}/Pomona-Setup.exe"}
    if size is not None:
        exe["size"] = size
    assets = [exe]
    if sha:
        assets.append(
            {"name": "Pomona-Setup.exe.sha256", "browser_download_url": f"https://x/{tag}/Pomona-Setup.exe.sha256"}
        )
    if sig:
        assets.append(
            {"name": "Pomona-Setup.exe.minisig", "browser_download_url": f"https://x/{tag}/Pomona-Setup.exe.minisig"}
        )
    return {"tag_name": tag, "prerelease": pre, "draft": False, "assets": assets, "html_url": f"https://x/{tag}"}


class Resp(io.BytesIO):
    pass


def serve(monkeypatch, releases, payload=b"installer", published=None, sig=None, headers=None, seen=None):
    """Stand in for GitHub: the release list, the checksum, the signature (by default a valid one for payload) and
    the installer itself."""
    digest = published or hashlib.sha256(payload).hexdigest()

    def urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        if seen is not None:
            seen.append(url)
        if "api.github.com" in url:
            body = json.dumps(releases).encode()
        elif url.endswith(".sha256"):
            body = f"{digest}  Pomona-Setup.exe".encode()
        elif url.endswith(".minisig"):
            body = (sig if sig is not None else signature(payload, url.split("/")[-2])).encode()
        else:
            body = payload
        r = Resp(body)
        r.headers = {"ETag": '"e1"', **((headers or {}) if url.endswith(".exe") else {})}
        return r

    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)


def staged(monkeypatch, **kw):
    """A staging-channel updater that has checked against a stand-in GitHub serving one test build."""
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True, size=kw.pop("size", 9))], **kw)
    config.save_settings({"update_channel": "staging"})
    u = updater.Updater()
    u.check()
    return u


def launches(monkeypatch):
    launched = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **k: launched.append(args))
    return launched


# ---- which release ----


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


def test_a_release_with_a_checksum_but_no_signature_is_never_offered_or_installed(monkeypatch):
    assert updater.pick([rel("v2.0.0", sig=False)], "production") is None
    launched = launches(monkeypatch)
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True, sig=False)])
    config.save_settings({"update_channel": "staging"})
    u = updater.Updater()
    u.check()
    assert u.state == "idle" and u.ready_installer() is None and u.apply() == "nothing to install" and not launched


def test_production_ignores_a_test_build(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)])
    config.save_settings({"update_channel": "production"})
    u = updater.Updater()
    u.check()
    assert u.state == "idle" and u.ready_installer() is None


# ---- download, checksum and signature ----


def test_a_newer_release_with_a_valid_signature_is_downloaded_and_accepted(monkeypatch, updates_dir):
    u = staged(monkeypatch)
    assert u.state == "ready" and u.error is None
    exe = u.ready_installer()
    assert exe.parent.name == "v1.0.0-rc.4" and exe.read_bytes() == b"installer"
    assert (exe.parent / "Pomona-Setup.exe.minisig").exists()
    assert not (exe.parent / "verified").exists()  # no marker file to trust: the signature is checked each time
    assert u.view()["can_install"]


def test_a_download_that_does_not_match_its_checksum_is_thrown_away(monkeypatch):
    u = staged(monkeypatch, published="0" * 64)
    assert u.state == "error" and "checksum" in u.error and u.ready_installer() is None


def refused(u, updates_dir, words="signature"):
    assert u.state == "error" and words in u.error, u.error
    assert u.ready_installer() is None
    assert not (updates_dir / "v1.0.0-rc.4" / "Pomona-Setup.exe").exists()
    return True


def test_a_signature_from_another_key_is_refused(monkeypatch, updates_dir):
    assert refused(
        staged(monkeypatch, sig=signature(b"installer", "v1.0.0-rc.4", secret=OTHER_SECRET)), updates_dir, "another key"
    )


def test_a_signature_from_another_key_claiming_the_release_key_id_is_refused(monkeypatch, updates_dir):
    lines = signature(b"installer", "v1.0.0-rc.4", secret=OTHER_SECRET).splitlines()
    ours = base64.b64decode(PUBLIC)[2:10]
    raw = base64.b64decode(lines[1])
    lines[1] = base64.b64encode(raw[:2] + ours + raw[10:]).decode()
    assert refused(staged(monkeypatch, sig="\n".join(lines) + "\n"), updates_dir)


def test_a_tampered_installer_with_a_matching_checksum_is_refused(monkeypatch, updates_dir):
    # whoever swapped the installer on the release also published its checksum; only the signature catches it
    assert refused(staged(monkeypatch, payload=b"tampered!", sig=signature(b"installer", "v1.0.0-rc.4")), updates_dir)


def test_a_tampered_trusted_comment_is_refused(monkeypatch, updates_dir):
    text = signature(b"installer", "v1.0.0-rc.4").replace("timestamp:1795900000", "timestamp:1795900001")
    assert refused(staged(monkeypatch, sig=text), updates_dir, "trusted comment")


def test_a_signature_made_for_another_release_is_refused(monkeypatch, updates_dir):
    # a genuine signature of an older installer, re-published under a newer tag, would be a silent downgrade
    assert refused(staged(monkeypatch, sig=signature(b"installer", "v1.0.0-rc.2")), updates_dir, "v1.0.0-rc.2")


def test_a_signature_that_is_not_minisign_format_is_refused(monkeypatch, updates_dir):
    assert refused(staged(monkeypatch, sig="<html>not found</html>"), updates_dir)


def test_a_missing_signature_file_on_the_release_is_refused(monkeypatch, updates_dir):
    def urlopen(req, timeout=None):
        url = req.full_url
        if url.endswith(".minisig"):
            raise updater.urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if "api.github.com" in url:
            r = Resp(json.dumps([rel("v1.0.0-rc.4", pre=True)]).encode())
        elif url.endswith(".sha256"):
            r = Resp(f"{hashlib.sha256(b'installer').hexdigest()}  Pomona-Setup.exe".encode())
        else:
            r = Resp(b"installer")
        r.headers = {}
        return r

    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)
    config.save_settings({"update_channel": "staging"})
    u = updater.Updater()
    u.check()
    assert u.state == "error" and u.ready_installer() is None


@pytest.mark.parametrize(
    "change",
    ["legacy algorithm", "not base64", "too short", "no trusted comment", "two lines", "signature for another file"],
)
def test_a_malformed_signature_is_refused(tmp_path, change):
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    lines = signature(b"installer", "v1.0.0").splitlines()
    if change == "legacy algorithm":
        raw = base64.b64decode(lines[1])
        lines[1] = base64.b64encode(b"Ed" + raw[2:]).decode()
    elif change == "not base64":
        lines[1] = lines[1][:-4] + "!!!!"
    elif change == "too short":
        lines[3] = base64.b64encode(b"x" * 10).decode()
    elif change == "no trusted comment":
        lines[2] = "comment: " + lines[2].split(": ", 1)[1]
    elif change == "two lines":
        lines = lines[:2]
    elif change == "signature for another file":
        lines = signature(b"installer", "v1.0.0", file="Other.exe").splitlines()
    with pytest.raises(updater.SignatureError):
        updater.verify_file(f, "\n".join(lines) + "\n", "v1.0.0")


def test_a_signature_with_windows_line_endings_is_accepted(tmp_path):
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    assert "tag:v1.0.0" in updater.verify_file(f, signature(b"installer", "v1.0.0").replace("\n", "\r\n"), "v1.0.0")


# ---- download size ----


def test_an_installer_listed_over_the_size_cap_is_not_downloaded(monkeypatch, updates_dir):
    seen = []
    u = staged(monkeypatch, size=updater.MAX_DOWNLOAD + 1, seen=seen)
    assert u.state == "error" and "MB" in u.error and not any(s.endswith(".exe") for s in seen)


def test_a_download_whose_length_header_is_over_the_cap_is_refused(monkeypatch, updates_dir):
    u = staged(monkeypatch, size=None, headers={"Content-Length": str(updater.MAX_DOWNLOAD + 1)})
    assert refused(u, updates_dir, "MB")


def test_a_download_that_runs_past_the_cap_is_refused_and_removed(monkeypatch, updates_dir):
    monkeypatch.setattr(updater, "MAX_DOWNLOAD", 8)
    u = staged(monkeypatch, size=None)  # 9 bytes, no listed size, no length header
    assert refused(u, updates_dir, "MB")
    assert not list(updates_dir.rglob("*.part"))


def test_a_download_longer_than_its_listed_size_is_refused(monkeypatch, updates_dir):
    assert refused(staged(monkeypatch, size=5), updates_dir, "size")


# ---- installing ----


def test_never_installs_during_a_sync_and_installs_once_it_is_done(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)])
    config.save_settings({"update_channel": "staging"})
    busy = {"on": True}
    launched, exited = launches(monkeypatch), []
    u = updater.Updater(busy=lambda: busy["on"], exit_app=lambda: exited.append(1))
    u.check()
    assert u.apply() == "after the current sync" and not launched and u.apply_when_idle
    busy["on"] = False
    assert u.apply() == "installing" and exited == [1]
    assert "/VERYSILENT" in launched[0] and "/RELAUNCH=1" in launched[0]


def test_never_installs_while_the_audio_worker_is_set_up_and_says_what_it_waits_for(monkeypatch):
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)])
    config.save_settings({"update_channel": "staging"})
    busy = {"why": "the audio scan setup"}
    launched, exited = launches(monkeypatch), []
    u = updater.Updater(busy=lambda: busy["why"], exit_app=lambda: exited.append(1))
    u.check()
    assert u.view()["waiting"] is None  # nothing asked to install yet
    assert u.apply() == "waiting for the audio scan setup to finish" and not launched and u.apply_when_idle
    v = u.view()
    assert v["after_sync"] is True and v["waiting"] == "waiting for the audio scan setup to finish"
    busy["why"] = "the audio worker's removal"
    assert u.view()["waiting"] == "waiting for the audio worker's removal to finish"
    busy["why"] = ""
    assert u.view()["waiting"] is None
    assert u.apply() == "installing" and exited == [1]


def test_a_busy_check_that_fails_leaves_the_status_without_a_reason():
    u = updater.Updater(busy=lambda: 1 / 0)
    u.apply_when_idle = True
    assert u.view()["waiting"] is None


@pytest.mark.parametrize("swap", ["installer", "installer and signature", "signature removed"])
def test_an_installer_swapped_in_the_updates_folder_is_refused_at_start_up_and_removed(monkeypatch, swap):
    u = staged(monkeypatch)
    exe = u.ready_installer()
    sig = exe.parent / "Pomona-Setup.exe.minisig"
    if swap == "signature removed":
        sig.unlink()
    else:
        exe.write_bytes(b"something else")
    if swap == "installer and signature":
        sig.write_text(signature(b"something else", "v1.0.0-rc.4", secret=OTHER_SECRET))
    launched = launches(monkeypatch)
    pre = updater.Updater()  # what app.py makes at the next start-up
    assert pre.ready_installer() is None and not exe.parent.exists()
    assert pre.apply("start-up") == "nothing to install" and not launched


def test_an_installer_swapped_just_before_it_runs_is_refused(monkeypatch):
    u = staged(monkeypatch)
    exe = u.ready_installer()
    launched, exited = launches(monkeypatch), []

    def busy():  # runs after the first check and before the launch
        exe.write_bytes(b"swapped!!")
        return False

    u.busy, u.exit_app = busy, lambda: exited.append(1)
    result = u.apply()
    assert "refused" in result and u.state == "error" and not launched and not exited and not exe.parent.exists()


def test_a_verified_download_is_kept_and_a_bad_one_on_disk_is_fetched_again(monkeypatch):
    u = staged(monkeypatch)
    exe = u.ready_installer()
    seen = []
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)], seen=seen)
    u.check()  # the next check: already here and still signed, nothing fetched
    assert u.state == "ready" and not any(s.endswith(".exe") for s in seen)
    exe.write_bytes(b"damaged!!")
    u.check()  # damaged on disk: thrown away and downloaded again
    assert u.state == "ready" and any(s.endswith(".exe") for s in seen) and exe.read_bytes() == b"installer"


def test_an_unchanged_release_list_comes_from_the_cache(monkeypatch):
    u = staged(monkeypatch)

    def not_modified(req, timeout=None):
        assert req.headers.get("If-none-match") == '"e1"'
        raise updater.urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)

    monkeypatch.setattr(updater.urllib.request, "urlopen", not_modified)
    u.check()
    assert u.state == "ready" and u.latest["tag_name"] == "v1.0.0-rc.4"


def test_an_installer_that_fails_twice_is_not_tried_again(monkeypatch):
    u = staged(monkeypatch)
    launched = launches(monkeypatch)
    u.exit_app = lambda: None
    assert u.apply() == u.apply() == "installing"
    assert "didn't install after 2 tries" in u.apply() and len(launched) == 2


def test_downloads_for_this_version_or_older_are_removed_after_an_update(monkeypatch, updates_dir):
    u = staged(monkeypatch)
    monkeypatch.setattr(updater, "current_version", lambda: "1.0.0-rc.4")
    u.cleanup()
    assert not (updates_dir / "v1.0.0-rc.4").exists()


def test_a_build_without_the_release_key_refuses_every_update(monkeypatch, tmp_path):
    u = staged(monkeypatch)
    exe = u.ready_installer()  # downloaded and signed while a key was in place
    monkeypatch.setattr(updater, "PUBLIC_KEY", updater.NO_KEY)
    launched = launches(monkeypatch)
    u2 = updater.Updater()
    u2.check()
    assert u2.state == "available" and not u2.view()["can_install"]  # shown, with "install it from the Releases page"
    assert u2.ready_installer() is None and not exe.parent.exists()
    assert u2.apply() == "nothing to install" and not launched
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    with pytest.raises(updater.SignatureError, match="no release signing key"):
        updater.verify_file(f, signature(b"installer", "v1.0.0"), "v1.0.0")


def test_the_key_in_the_code_is_the_maintainers_release_key():
    """The real key (28 Nov 2026), never the placeholder: a build without it refuses every update. Changing the key
    locks out every installed copy, so this test changes only with a deliberate new key."""
    assert SHIPPED_KEY != updater.NO_KEY
    key_id, _ = updater.public_key(SHIPPED_KEY)
    assert key_id[::-1].hex().upper() == "77AD8E94AB442B5A"
    for bad in ("", "RWQ", OTHER_SECRET.splitlines()[1]):
        with pytest.raises(updater.SignatureError):
            updater.public_key(bad)


def test_an_installed_build_ignores_the_test_environment_variables(monkeypatch):
    monkeypatch.setenv("POMONA_UPDATE_REPO", "someone/else")
    assert updater.repo() == "someone/else"  # from source, tests may point it elsewhere
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert updater.repo() == "gmglaze/pomona-sync" and "someone" not in updater.api_url()
    assert (
        updater.source_only_env("POMONA_UPDATE_REPO") is None and updater.source_only_env("POMONA_UPDATE_TEST") is None
    )
    seen = []
    serve(monkeypatch, [], seen=seen)
    updater.Updater().check()
    assert seen == ["https://api.github.com/repos/gmglaze/pomona-sync/releases?per_page=15"]


def test_a_source_run_installs_only_with_the_test_variable(monkeypatch):
    monkeypatch.delenv("POMONA_UPDATE_TEST")
    assert not updater.installed()
    monkeypatch.setenv("POMONA_UPDATE_TEST", "1")
    assert updater.installed()


def test_an_error_in_the_busy_check_does_not_stop_the_updater(monkeypatch):
    class Stop(BaseException):
        pass

    calls, applied = {"busy": 0, "wait": 0}, []

    def busy():
        calls["busy"] += 1
        if calls["busy"] == 1:
            raise RuntimeError("dictionary changed size during iteration")
        return False

    def wait(timeout=None):
        calls["wait"] += 1
        if calls["wait"] >= 2:
            raise Stop
        return False

    u = updater.Updater(busy=busy)
    u.apply_when_idle = True
    monkeypatch.setattr(u, "check", lambda: None)
    monkeypatch.setattr(u, "apply", lambda reason="": applied.append(reason) or "installing")
    monkeypatch.setattr(u._wake, "wait", wait)
    monkeypatch.setattr(updater.time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        u._loop()
    assert calls["busy"] == 2 and applied == ["the sync finished"]


# ---- the minisign format, against the reference tool ----


def test_a_signature_made_by_the_minisign_tool_is_accepted(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "PUBLIC_KEY", KAT_PUBLIC)
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(KAT_FILE)
    assert updater.verify_file(f, KAT_SIG, "v9.9.9") == KAT_COMMENT
    f.write_bytes(KAT_FILE + b"!")
    with pytest.raises(updater.SignatureError):
        updater.verify_file(f, KAT_SIG, "v9.9.9")


def test_sign_release_makes_exactly_the_signature_the_minisign_tool_made():
    assert sign_release.trusted_comment("Pomona-Setup.exe", "v9.9.9", when=1795900000) == KAT_COMMENT
    ours = sign_release.sign_bytes(KAT_FILE, KAT_SECRET, KAT_COMMENT)  # Ed25519 signatures are deterministic
    assert ours.splitlines()[1:] == KAT_SIG.splitlines()[1:]
    assert sign_release.public_key_of(KAT_SECRET) == KAT_PUBLIC


@needs_minisign
def test_the_minisign_tool_verifies_our_signature(tmp_path):
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    (tmp_path / "Pomona-Setup.exe.minisig").write_text(signature(b"installer", "v1.0.0"))
    r = subprocess.run(
        ["minisign", "-V", "-H", "-m", str(f), "-P", PUBLIC],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0 and "tag:v1.0.0" in r.stdout, r.stdout + r.stderr
    f.write_bytes(b"installe!")
    r = subprocess.run(
        ["minisign", "-V", "-m", str(f), "-P", PUBLIC],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode != 0


@needs_minisign
def test_the_minisign_tool_signs_with_a_key_from_gen_signing_key(tmp_path, monkeypatch, capsys):
    key = tmp_path / "release.key"
    assert gen_signing_key.main([str(key)]) == 0
    pub = re.search(r'PUBLIC_KEY = "(RW[A-Za-z0-9+/=]+)"', capsys.readouterr().out).group(1)
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    r = subprocess.run(
        ["minisign", "-S", "-s", str(key), "-m", str(f), "-t", "file:Pomona-Setup.exe tag:v1.0.0"],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    monkeypatch.setattr(updater, "PUBLIC_KEY", pub)
    assert updater.verify_file(f, (tmp_path / "Pomona-Setup.exe.minisig").read_text(), "v1.0.0")


# ---- the release tools ----


def test_gen_signing_key_writes_a_key_once_and_prints_the_public_key(tmp_path, capsys, monkeypatch):
    key = tmp_path / "keys" / "release.key"
    assert gen_signing_key.main([str(key)]) == 0
    out = capsys.readouterr().out
    pub = re.search(r'PUBLIC_KEY = "(RW[A-Za-z0-9+/=]+)"', out).group(1)
    first = key.read_bytes()
    lines = first.decode().splitlines()
    assert (
        len(lines) == 2
        and lines[0].startswith("untrusted comment: ")
        and sign_release.public_key_of(first.decode()) == pub
    )
    assert gen_signing_key.main([str(key)]) == 1 and key.read_bytes() == first  # never overwrites a key
    assert "already exists" in capsys.readouterr().err
    exe = tmp_path / "Pomona-Setup.exe"
    exe.write_bytes(b"installer")
    monkeypatch.setattr(updater, "PUBLIC_KEY", pub)
    assert sign_release.main([str(exe), "--key", str(key), "--tag", "v1.0.0"]) == 0
    assert updater.verify_file(exe, (tmp_path / "Pomona-Setup.exe.minisig").read_text(), "v1.0.0")


def test_sign_release_takes_the_key_from_the_environment(tmp_path, monkeypatch):
    exe = tmp_path / "Pomona-Setup.exe"
    exe.write_bytes(b"installer")
    monkeypatch.setenv("MINISIGN_SECRET_KEY", SECRET.splitlines()[1])  # the bare key line works too
    assert sign_release.main([str(exe), "--tag", "v1.0.0", "--check-app-key"]) == 0
    text = (tmp_path / "Pomona-Setup.exe.minisig").read_text()
    assert text.startswith("untrusted comment: ") and updater.verify_file(exe, text, "v1.0.0")


@pytest.mark.parametrize(
    "problem", ["no key", "encrypted key", "not a key", "key the app doesn't hold", "app has no key"]
)
def test_sign_release_refuses_and_leaves_no_signature(tmp_path, monkeypatch, capsys, problem):
    exe = tmp_path / "Pomona-Setup.exe"
    exe.write_bytes(b"installer")
    secret = {
        "no key": None,
        "encrypted key": SECRET.replace("RWQAAEIy", "RWRTY0Iy"),
        "not a key": "hello",
        "key the app doesn't hold": OTHER_SECRET,
        "app has no key": SECRET,
    }[problem]
    if secret is not None:
        monkeypatch.setenv("MINISIGN_SECRET_KEY", secret)
    if problem == "app has no key":
        monkeypatch.setattr(updater, "PUBLIC_KEY", updater.NO_KEY)
    assert sign_release.main([str(exe), "--tag", "v1.0.0", "--check-app-key"]) == 1
    assert not (tmp_path / "Pomona-Setup.exe.minisig").exists() and capsys.readouterr().err


def test_a_secret_key_with_a_wrong_checksum_is_refused():
    raw = bytearray(base64.b64decode(SECRET.splitlines()[1]))
    raw[-1] ^= 1
    with pytest.raises(ValueError, match="checksum"):
        sign_release.load_secret_key(base64.b64encode(bytes(raw)).decode())


# ---- the staging key: release candidates signed with no approval, trusted only where they belong ----


def test_a_release_candidate_signed_with_the_staging_key_installs_on_the_staging_channel(monkeypatch, updates_dir):
    u = staged(monkeypatch, sig=signature(b"installer", "v1.0.0-rc.4", secret=STAGING_SECRET))
    assert u.state == "ready" and u.ready_installer().parent.name == "v1.0.0-rc.4"


def test_the_release_key_still_signs_release_candidates(monkeypatch, updates_dir):
    assert staged(monkeypatch).state == "ready"  # signed with the release key


@pytest.mark.parametrize(
    "tag, channel", [("v1.0.0", "staging"), ("v1.0.0", "production"), ("v1.0.0-rc.4", "production")]
)
def test_the_staging_key_counts_only_for_a_release_candidate_on_the_staging_channel(tmp_path, tag, channel):
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    with pytest.raises(updater.SignatureError, match="staging key, which counts only"):
        updater.verify_file(f, signature(b"installer", tag, secret=STAGING_SECRET), tag, channel=channel)
    assert updater.verify_file(f, signature(b"installer", tag), tag, channel=channel)  # the release key: always


def test_a_switch_to_production_refuses_a_downloaded_staging_build_at_start_up(monkeypatch, updates_dir):
    u = staged(monkeypatch, sig=signature(b"installer", "v1.0.0-rc.4", secret=STAGING_SECRET))
    assert u.state == "ready"
    config.save_settings({"update_channel": "production"})
    assert updater.Updater().ready_installer() is None


def test_without_a_staging_key_a_staging_signature_is_just_another_key(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "STAGING_KEY", updater.NO_KEY)
    f = tmp_path / "Pomona-Setup.exe"
    f.write_bytes(b"installer")
    with pytest.raises(updater.SignatureError, match="another key"):
        updater.verify_file(
            f, signature(b"installer", "v1.0.0-rc.4", secret=STAGING_SECRET), "v1.0.0-rc.4", channel="staging"
        )


@pytest.mark.parametrize(
    "tag, secret, ok",
    [
        ("v1.0.0-rc.4", STAGING_SECRET, True),
        ("v1.0.0", SECRET, True),
        ("v1.0.0-rc.4", SECRET, False),  # the release key in the staging environment: refused, never used
        ("v1.0.0", STAGING_SECRET, False),  # the staging key can't sign a release
    ],
)
def test_sign_release_uses_only_the_key_that_fits_the_tag(tmp_path, monkeypatch, capsys, tag, secret, ok):
    exe = tmp_path / "Pomona-Setup.exe"
    exe.write_bytes(b"installer")
    monkeypatch.setenv("MINISIGN_SECRET_KEY", secret)
    assert sign_release.main([str(exe), "--tag", tag, "--check-app-key"]) == (0 if ok else 1)
    assert (tmp_path / "Pomona-Setup.exe.minisig").exists() == ok
    if not ok:
        assert "check which key each environment holds" in capsys.readouterr().err


def test_sign_release_refuses_a_candidate_when_the_app_has_no_staging_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(updater, "STAGING_KEY", updater.NO_KEY)
    exe = tmp_path / "Pomona-Setup.exe"
    exe.write_bytes(b"installer")
    monkeypatch.setenv("MINISIGN_SECRET_KEY", STAGING_SECRET)
    assert sign_release.main([str(exe), "--tag", "v1.0.0-rc.4", "--check-app-key"]) == 1
    assert "no staging key" in capsys.readouterr().err


def test_the_release_workflow_signs_candidates_and_releases_in_separate_environments():
    wf = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "environment: ${{ contains(github.ref_name, '-') && 'staging-signing' || 'release-signing' }}" in wf
    assert "secrets.MINISIGN_STAGING_KEY || secrets.MINISIGN_SECRET_KEY" in wf and "--check-app-key" in wf


def test_the_staging_key_in_the_code_is_the_maintainers_and_not_the_release_key():
    assert SHIPPED_STAGING_KEY != updater.NO_KEY and SHIPPED_STAGING_KEY != SHIPPED_KEY
    key_id, _ = updater.public_key(SHIPPED_STAGING_KEY)
    assert key_id[::-1].hex().upper() == "EC17266BC29BB81C"


# ---- refusing without downloading, and not downloading the same bad files twice ----------------------------------


def _exe_fetches(seen):
    return [u for u in seen if u.endswith("/Pomona-Setup.exe")]


@pytest.mark.parametrize(
    "sig, words",
    [
        (lambda: signature(b"installer", "v1.0.0-rc.4", secret=OTHER_SECRET), "another key"),
        (lambda: signature(b"installer", "v1.0.0-rc.3"), "is for v1.0.0-rc.3"),
        (lambda: signature(b"installer", "v1.0.0-rc.4", file="Other.exe"), "is for Other.exe"),
    ],
)
def test_a_signature_that_fails_on_its_own_is_refused_before_the_installer_is_downloaded(
    monkeypatch, updates_dir, sig, words
):
    """Seen 28 Nov: a copy that didn't trust a release's key downloaded the 40 MB installer every 5 minutes, only to
    refuse it. The key, the trusted comment and its signature need no file, so they are checked first."""
    seen = []
    u = staged(monkeypatch, sig=sig(), seen=seen)
    assert refused(u, updates_dir, words) and "wasn't downloaded" in u.error
    assert _exe_fetches(seen) == []


def test_a_download_that_failed_is_not_fetched_again_until_its_files_change(monkeypatch, updates_dir):
    seen = []
    u = staged(monkeypatch, published="0" * 64, seen=seen)
    assert u.state == "error" and "checksum" in u.error and len(_exe_fetches(seen)) == 1
    u.check()
    assert u.state == "error" and "checksum" in u.error and len(_exe_fetches(seen)) == 1  # not fetched again
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)], seen=seen)  # the release's checksum file is fixed
    u.check()
    assert u.state == "ready" and len(_exe_fetches(seen)) == 2


def test_a_network_error_mid_download_is_tried_again(monkeypatch, updates_dir):
    seen, calls = [], {"n": 0}
    serve(monkeypatch, [rel("v1.0.0-rc.4", pre=True)], seen=seen)
    real = updater.urllib.request.urlopen

    def flaky(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        if url.endswith(".exe") and calls["n"] == 0:
            calls["n"] += 1
            raise OSError("connection reset")
        return real(req, timeout)

    monkeypatch.setattr(updater.urllib.request, "urlopen", flaky)
    config.save_settings({"update_channel": "staging"})
    u = updater.Updater()
    u.check()
    assert u.state == "error" and "connection reset" in u.error
    u.check()
    assert u.state == "ready"


def test_only_the_newest_installer_logs_are_kept_after_an_update(monkeypatch, updates_dir):
    import os

    u = staged(monkeypatch)
    monkeypatch.setattr(updater, "current_version", lambda: "1.0.0-rc.4")
    for i in range(8):
        f = updates_dir / f"install_v1.0.{i}.log"
        f.write_text("log")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
    (updates_dir / "releases.json").write_text("{}")
    u.cleanup()
    left = sorted(f.name for f in updates_dir.glob("install_*.log"))
    assert left == [f"install_v1.0.{i}.log" for i in range(3, 8)] and (updates_dir / "releases.json").exists()
