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
