"""Shared test setup: the app's modules on the path, a private data folder, and tiny MP3 albums built from a
1.5 s silent fixture (no real music is ever used in tests)."""
import io, os, shutil, sys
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
