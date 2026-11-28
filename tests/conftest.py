"""Shared test setup: the app's modules on the path, a private data folder, and tiny MP3 albums built from a
1.5 s silent fixture (no real music is ever used in tests)."""
import io, os, shutil, sys, urllib.error, urllib.request
from pathlib import Path

import pytest

# Before anything imports pomona.config (which creates its data folders at import): never the real
# %LOCALAPPDATA%\Pomona, even for a test module that imports the app at collection time.
os.environ.setdefault("POMONA_DATA", str(Path(__import__("tempfile").gettempdir()) / "pomona-tests-data"))

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "silence.mp3"


@pytest.fixture(autouse=True)
def private_data(tmp_path, monkeypatch):
    """Every test gets its own data, reports and settings folders, so nothing touches a real install or another test."""
    from pomona import config
    d = tmp_path / "data"
    paths = {"DATA": d, "BACKUPS": d / "backups", "WORK": d / "work", "CACHE": d / "cache", "ART": d / "art", "SNAP": d / "snapshot",
             "REPORTS": tmp_path / "reports", "STATE": tmp_path / "state.json", "SETTINGS": tmp_path / "settings.json",
             "RULES": tmp_path / "rules.json"}
    for k, v in paths.items():
        monkeypatch.setattr(config, k, v)
        if k not in ("STATE", "SETTINGS", "RULES"): v.mkdir(parents=True, exist_ok=True)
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
    yield


def jpeg(size=(1200, 1200), colour=(200, 40, 40)) -> bytes:
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", size, colour).save(b, "JPEG"); return b.getvalue()


def make_track(folder: Path, name: str, frames=(), v2_version=3, id3v1=False) -> Path:
    """Copy the silent fixture to folder/name and give it the given mutagen frames (none: an untagged file)."""
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    shutil.copy(FIXTURE, p)
    if frames:
        from mutagen.id3 import ID3
        t = ID3()
        for f in frames: t.add(f)
        t.save(str(p), v2_version=v2_version)
    if id3v1:
        with open(p, "ab") as fh: fh.write(b"TAG" + b"\0" * 125)
    return p


@pytest.fixture
def api():
    """A real local API on a random port (fake device, no watcher), and a small HTTP client for it."""
    from pomona import server
    app = server.App(fake=True, watch=False)
    httpd = server.serve(app, 0)
    port = httpd.server_address[1]

    def req(path, data=None, headers=None, method=None):
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers or {},
                                   method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")
    yield app, port, req
    httpd.shutdown(); httpd.server_close()
