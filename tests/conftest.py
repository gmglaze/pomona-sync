"""Shared test setup: the app's modules on the path, a private data folder, tiny MP3 albums built from a
1.5 s silent fixture (no real music is ever used in tests), and a simulated iPod (sim_ipod, from tests/sim)."""

import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

# Before anything imports pomona.config (which creates its data folders at import): never the real
# %LOCALAPPDATA%\Pomona, even for a test module that imports the app at collection time.
os.environ.setdefault("POMONA_DATA", str(Path(__import__("tempfile").gettempdir()) / "pomona-tests-data"))

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# make_track and jpeg live with the simulator (tests/sim/media.py), which seeds the iPod with the same tracks;
# they stay importable from here (from conftest import make_track).
from sim.media import FIXTURE, jpeg, make_track  # noqa: E402

__all__ = ["FIXTURE", "jpeg", "make_track"]


@pytest.fixture(autouse=True)
def private_data(tmp_path, monkeypatch, request):
    """Every test gets its own data, reports and settings folders, so nothing touches a real install or another test.
    The Explicit content and Auto-import plugins start switched on, as on an install that used them before, so the tests
    of what they do run as they always did; a test marked explicit_off or auto_import_off starts without that one (a
    new install: off)."""
    import json

    from pomona import config

    d = tmp_path / "data"
    paths = {
        "DATA": d,
        "BACKUPS": d / "backups",
        "WORK": d / "work",
        "CACHE": d / "cache",
        "ART": d / "art",
        "SNAP": d / "snapshot",
        "REPORTS": tmp_path / "reports",
        "STATE": tmp_path / "state.json",
        "SETTINGS": tmp_path / "settings.json",
        "RULES": tmp_path / "rules.json",
        "UNZIPPED": d / "unzipped",
    }
    for k, v in paths.items():
        monkeypatch.setattr(config, k, v)
        if k not in ("STATE", "SETTINGS", "RULES"):
            v.mkdir(parents=True, exist_ok=True)
    on = {}
    if request.node.get_closest_marker("explicit_off") is None:
        on["explicit"] = {"enabled": True}
    if request.node.get_closest_marker("auto_import_off") is None:
        on["auto_import"] = {"enabled": True}
    if on:
        paths["SETTINGS"].write_text(json.dumps({"plugins": on}), encoding="utf-8")
    yield


@pytest.fixture(autouse=True)
def archive_index_done(private_data):
    """The Archive plugin's index thread is let finish when a test ends, so it never runs on into the next test (seen
    in CI on 26 Dec 2026: the next test's run answered "busy", and on Windows a file it was still reading couldn't be
    renamed over)."""
    yield
    from pomona.plugins.archive import worker

    worker.wait()


@pytest.fixture(autouse=True)
def no_background_watch(monkeypatch):
    """Manager.watch() starts a thread that never stops. Left behind by one test (the window start-up test starts the
    full app), it would go on queuing iPod reads into whichever test runs next, writing into that test's data folder
    or reading its simulated iPod. So no test starts it; the watcher's own logic is not under test here."""
    from pomona import jobs

    monkeypatch.setattr(jobs.Manager, "watch", lambda self, *a, **k: None)
    yield


@pytest.fixture(autouse=True)
def no_leftover_device_jobs(monkeypatch):
    """Every job a test queues is cancelled when the test ends. Tests hold device jobs in the queue by faking an
    unplugged iPod; once that stand-in is undone, a fake-mode app always has its iPod, so a held job would run
    later, inside another test and its data folder (seen in CI on 28 Nov: a queued job made a simulated iPod for
    the next test's data folder)."""
    from pomona import jobs

    queued = []
    real_submit = jobs.Manager.submit

    def submit(self, job):
        queued.append(job)
        return real_submit(self, job)

    monkeypatch.setattr(jobs.Manager, "submit", submit)
    yield
    for job in queued:
        job.cancelled = True
    # A job already running when the test ends (a plugin's send, say) is let finish here, so its reads and writes
    # never land in the next test (seen in CI on 1 Dec: a send left by a plugin test was counted by test_read_once)
    end = time.time() + 20
    for job in queued:
        while job.state == "running" and time.time() < end:
            time.sleep(0.02)


@pytest.fixture(autouse=True)
def no_apple_driver(monkeypatch):
    """No test reads this computer's Apple driver: on a PC with iTunes a test's first good send would otherwise copy
    the real driver into its data folder. A test that needs versions sets appledriver.versions itself."""
    from pomona.devices import appledriver

    monkeypatch.setattr(appledriver, "versions", lambda refresh=False: {})
    yield


@pytest.fixture(autouse=True)
def no_background_housekeeping(monkeypatch):
    """The window start-up test starts the full app; its daily housekeeping thread would outlive it."""
    import threading

    from pomona import housekeeping

    monkeypatch.setattr(housekeeping, "start", threading.Event)
    yield


@pytest.fixture(autouse=True)
def no_background_inbox(monkeypatch):
    """Like the watcher: the window start-up test starts the full app, and a real inbox thread left running would
    read later tests' requests. Tests drive the inbox with poll_once(); test_inbox.py starts the loop itself."""
    from pomona import inbox

    monkeypatch.setattr(inbox.Inbox, "start", lambda self: self)
    yield


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    """Tests never reach the internet (Apple's catalogue, the lyrics screen, GitHub): those checks see a network
    error and fall back, as they do offline. Requests to this machine (the local API under test) still work."""
    import urllib.request
    from urllib.parse import urlparse

    real = urllib.request.urlopen

    def local_only(url, *a, **k):
        host = urlparse(url.full_url if hasattr(url, "full_url") else url).hostname
        if host not in ("127.0.0.1", "localhost"):
            raise urllib.error.URLError(f"tests don't use the internet ({host})")
        return real(url, *a, **k)

    monkeypatch.setattr(urllib.request, "urlopen", local_only)
    # an opener of one's own (AI album matching's, which refuses redirects) goes round urlopen: shut that way too
    real_open = urllib.request.OpenerDirector.open

    def open_local_only(self, fullurl, *a, **k):
        host = urlparse(fullurl.full_url if hasattr(fullurl, "full_url") else fullurl).hostname
        if host not in ("127.0.0.1", "localhost"):
            raise urllib.error.URLError(f"tests don't use the internet ({host})")
        return real_open(self, fullurl, *a, **k)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_local_only)
    yield


@pytest.fixture(autouse=True)
def no_pacing(request, monkeypatch):
    """No waiting between requests to the online services: tests never reach them (no_internet), so the gaps kept
    for Apple's catalogue (3.1 s) and lrclib (1 s) only slowed the suite down, by about a minute (code review, 5 Dec
    2026). A test marked real_pacing keeps the real ones."""
    if request.node.get_closest_marker("real_pacing") is None:
        from pomona.core import catalog, pacing
        from pomona.plugins.explicit_content import lyricscheck

        monkeypatch.setattr(catalog, "_spacing", pacing.Spacing(0))
        monkeypatch.setattr(lyricscheck, "_spacing", pacing.Spacing(0))
    yield


@pytest.fixture
def api():
    """A real local API on a random port (fake device, no watcher), and a small HTTP client for it."""
    from pomona import server

    app = server.App(fake=True, watch=False)
    httpd = server.serve(app, 0)
    port = httpd.server_address[1]

    def req(path, data=None, headers=None, method=None):
        r = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=data,
            headers=headers or {},
            method=method or ("POST" if data is not None else "GET"),
        )
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    yield app, port, req
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def sim_ipod(monkeypatch, tmp_path):
    """A simulated iPod touch on USB, with an empty library (contract C7; see tests/sim). pomona.core.ipodsession.Ipod
    finds it through pymobiledevice3's usual entry points, so jobs.Manager() runs the real device jobs against it.
    Seed it first with sim_ipod.add_album(...); read it back with sim_ipod.tracks(). iTunes is never reported open,
    so a test on a computer that has it running behaves the same."""
    import sim
    from pomona import jobs

    monkeypatch.setattr(jobs, "itunes_running", lambda *a, **k: False)
    return sim.plug_in(monkeypatch, sim.build_device(tmp_path))


TEST_UDID = "00008030-000000000000TEST"  # a made-up UDID, in the shape newer iPods have


@pytest.fixture
def ipod_dirs():
    """A main iPod Pomona knows (a made-up UDID) and its own folders (devices/store.py), for tests that put a library
    snapshot or backups in place before the window or the command line reads them."""
    from pomona.devices import main, store

    main.adopt(TEST_UDID, "Test iPod")
    return store.dirs(TEST_UDID)


# ---- the plugin framework's tests (test_plugins, test_album_policy, test_drops, test_external_plugins) ----
@pytest.fixture
def places(tmp_path):
    """music (the library root) with own (the plugin's music folder) and new (the incoming folder), and downloads
    outside it; Apple's catalogue and the lyrics screen off, as the tests are offline anyway."""
    import json

    from pomona import config

    music, downloads = tmp_path / "music", tmp_path / "downloads"
    for d in (music / "own", music / "new", downloads):
        d.mkdir(parents=True)
    config.RULES.write_text(
        json.dumps({"library_roots": [str(music)], "catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}),
        encoding="utf-8",
    )
    return music, downloads


@pytest.fixture
def example(places):
    """The Example plugin, registered and switched on, watching downloads and filing into music/own."""
    from pomona import config
    from pomona.plugins import REGISTRY
    from pomona.plugins.example import Example

    music, downloads = places
    plugin = REGISTRY.register(Example())
    config.save_settings(
        {"plugins": {"example": {"enabled": True, "settings": {"watch": str(downloads), "music": str(music / "own")}}}}
    )
    yield plugin
    REGISTRY.unregister("example")
