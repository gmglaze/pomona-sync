"""tools/privacy_scan.py: what it refuses to publish, and the two kinds of file it lets through (compressed media,
whose bytes aren't read as text, and the download page's video tour, allowed past 2 MB by its path)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
USER = "\\".join(("C:", "Users", "somebody")).encode()  # built here, so this file has none in its text


@pytest.fixture
def scan(monkeypatch):
    spec = importlib.util.spec_from_file_location("privacy_scan", ROOT / "tools" / "privacy_scan.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.delenv("POMONA_PRIVATE_PATTERNS", raising=False)
    return mod


def _put(root: Path, rel: str, data: bytes) -> None:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)


def test_a_user_folder_in_text_is_refused_but_not_the_placeholder(scan, tmp_path):
    _put(tmp_path, "docs/a.html", b"see " + USER + b"\\Music for it\n")
    _put(tmp_path, "docs/b.html", b"see C:\\Users\\you\\Music for it\n")
    assert scan.scan(tmp_path) == ["docs/a.html:1: a Windows user folder path"]


def test_compressed_media_is_not_read_as_text(scan, tmp_path):
    _put(tmp_path, "site/img/a.webp", b"RIFF....WEBP " + USER + b" by chance")
    _put(tmp_path, "site/media/a.mp4", b"....ftyp " + USER + b" by chance")
    _put(tmp_path, "site/img/a.svg", b"<svg>" + USER + b"</svg>")  # text: read
    assert scan.scan(tmp_path) == ["site/img/a.svg:1: a Windows user folder path"]


def test_only_the_tour_video_may_pass_2_mb_and_only_up_to_its_limit(scan, tmp_path):
    big = b"\0" * (scan.MAX_BYTES + 1)
    _put(tmp_path, "site/media/pomona-tour.mp4", big)
    _put(tmp_path, "site/media/other.mp4", big)
    assert scan.scan(tmp_path) == ["site/media/other.mp4: larger than 2 MB"]
    _put(tmp_path, "site/media/pomona-tour.mp4", b"\0" * (scan.LARGE["site/media/pomona-tour.mp4"] + 1))
    assert "site/media/pomona-tour.mp4: larger than 20 MB" in scan.scan(tmp_path)


def test_music_files_are_refused_whatever_their_size(scan, tmp_path):
    _put(tmp_path, "site/media/song.mp3", b"ID3")
    _put(tmp_path, "tests/fixtures/silence.mp3", b"ID3")
    assert scan.scan(tmp_path) == ["site/media/song.mp3: device, library or music file"]
