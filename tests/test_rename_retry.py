"""A rename that Windows refuses for a moment (something else is reading the file) is tried again, and never lands on
an existing file (26 Dec 2026: the archive's copy and its _to_delete moves)."""

import os

import pytest

from pomona.core import fsutil
from pomona.plugins.archive import mirror


@pytest.fixture
def busy(monkeypatch):
    """os.rename refusing the first two tries of each call to busy(n)."""
    left = {"n": 2}
    real = os.rename

    def rename(src, dst):
        if left["n"]:
            left["n"] -= 1
            raise PermissionError(13, "in use")
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(fsutil.time, "sleep", lambda s: None)
    return left


def test_a_copy_into_the_archive_waits_for_the_file_to_be_free(tmp_path, busy):
    src = tmp_path / "song.mp3"
    src.write_bytes(b"new")
    mirror.copy_in(src, tmp_path / "archive" / "song.mp3")
    assert busy["n"] == 0 and (tmp_path / "archive" / "song.mp3").read_bytes() == b"new"
    assert [p.name for p in (tmp_path / "archive").iterdir()] == ["song.mp3"]


def test_moving_a_file_aside_waits_too(tmp_path, busy):
    album = tmp_path / "Artist" / "Album"
    album.mkdir(parents=True)
    (album / "song.mp3").write_bytes(b"old")
    moved = mirror.aside(album, "song.mp3")
    assert busy["n"] == 0 and moved.read_bytes() == b"old" and not (album / "song.mp3").exists()


def test_it_gives_up_in_the_end_and_never_renames_onto_a_file(tmp_path, busy, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"a")
    busy["n"] = 99
    with pytest.raises(PermissionError):
        fsutil.rename_free(a, b)
    assert a.exists() and busy["n"] == 99 - fsutil.RETRIES

    def appears(seconds):
        b.write_bytes(b"b")

    busy["n"] = 1
    monkeypatch.setattr(fsutil.time, "sleep", appears)
    with pytest.raises(FileExistsError):
        fsutil.rename_free(a, b)
    assert b.read_bytes() == b"b" and a.read_bytes() == b"a"
