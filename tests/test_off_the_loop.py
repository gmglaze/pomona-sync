"""Long file work in a device job runs off the event loop (WP15), so the iPod's connection is served meanwhile: the
database files a session pulls, your own cover images, the replace job's checks and cleaning, and the write-back of
an album's tags. A job runs its session in the thread that started it (Manager.run_now here), so work done off the
loop is work done in another thread. The sync session's timer asks for the running loop, never get_event_loop
(deprecated inside a coroutine)."""

import asyncio
import json
import pathlib
import threading

import pytest

from pomona import config, jobs
from pomona.core import tagwriteback
from sim import album_folder


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def run(kind, params):
    j = jobs.Manager().run_now(jobs.Job(kind, kind, params))
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    return j


def on_the_loop():
    return threading.current_thread() is threading.main_thread()


@pytest.fixture
def where(monkeypatch):
    """Where each call of the wrapped function ran: on the loop's thread (True) or off it (False)."""
    seen = {}

    def watch(owner, name, key=None):
        real = getattr(owner, name)

        def call(*a, **k):
            seen.setdefault(key or name, []).append(on_the_loop())
            return real(*a, **k)

        monkeypatch.setattr(owner, name, call)

    watch.seen = seen
    return watch


def test_the_session_timer_never_asks_for_get_event_loop(sim_ipod, tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "get_event_loop", lambda: pytest.fail("get_event_loop inside a coroutine"))
    run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"]))})


def test_the_database_files_are_written_off_the_loop(sim_ipod, tmp_path, monkeypatch):
    real, seen = pathlib.Path.write_bytes, []

    def write_bytes(self, data):
        if self.parent.name.startswith(("ipod_backup_", "pomona_")):
            seen.append((self.name, on_the_loop()))
        return real(self, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", write_bytes)
    run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"]))})
    assert {n for n, _ in seen} >= {"MediaLibrary.sqlitedb", "iTunesCDB", "ArtworkDB"}  # the backup and the reread
    assert not any(loop for _, loop in seen)


def test_a_sends_write_back_runs_off_the_loop(sim_ipod, tmp_path, where):
    where(tagwriteback, "write_back")
    j = run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"], untidy=True))})
    assert j.result["write_back"][0]["changed"] and where.seen == {"write_back": [False]}


def test_a_replaces_checks_cleaning_and_write_back_run_off_the_loop(sim_ipod, tmp_path, where):
    from pomona.core import albumcheck, tagclean

    seeded = sim_ipod.add_album(tracks=["First Song", "Second Song"])
    new = album_folder(tmp_path / "new", ["Better Song"], first=2, untidy=True) / "02 Better Song.mp3"
    where(albumcheck, "decide")
    where(tagclean, "clean_album")
    where(tagwriteback, "write_back")
    run("replace", {"file": str(new), "id": str(seeded[1]["sync_id"])})
    assert where.seen == {"decide": [False], "clean_album": [False], "write_back": [False]}


def test_your_own_cover_image_is_read_off_the_loop(sim_ipod, tmp_path, monkeypatch):
    from PIL import Image

    seeded = sim_ipod.add_album(tracks=["First Song"])
    img = tmp_path / "cover.png"
    Image.new("RGB", (900, 900), (90, 20, 140)).save(img)
    real, seen = pathlib.Path.read_bytes, []

    def read_bytes(self):
        if self == img:
            seen.append(on_the_loop())
        return real(self)

    monkeypatch.setattr(pathlib.Path, "read_bytes", read_bytes)
    run("fix_covers", {"images": {str(seeded[0]["sync_id"]): str(img)}})
    assert seen == [False]
