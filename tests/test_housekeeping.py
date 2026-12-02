"""Housekeeping (decided 28 Nov 2026): reports and inbox answers older than 90 days and cache entries older than
30 days are deleted at start-up and daily; tag backups, database backups and cover thumbnails are never touched."""

import inspect
import os
import threading
import time

from pomona import config, housekeeping
from pomona.core import catalog
from pomona.plugins.explicit_content import lyricscheck

DAY = 86400


def _file(path, age_days, now):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    os.utime(path, (now - age_days * DAY, now - age_days * DAY))
    return path


def test_old_reports_inbox_answers_and_cache_entries_go_and_the_rest_stays():
    now = time.time()
    old_report = _file(config.REPORTS / "send_20260801_101010_abc123.json", 91, now)
    new_report = _file(config.REPORTS / "send_20261101_101010_def456.json", 89, now)
    tagbak = _file(config.REPORTS / "tag_backups" / "20260101_000000_aaa111" / "manifest.json", 400, now)
    old_answer = _file(config.DATA / "automation" / "outbox" / "r1.json", 120, now)
    old_cache = _file(config.CACHE / "0123456789abcdef0123.json", 31, now)
    old_lyrics = _file(config.CACHE / "lyr_0123456789abcdef0123.json", 45, now)
    fresh_cache = _file(config.CACHE / "fedcba9876543210fedc.json", 29, now)
    backup = _file(config.BACKUPS / "ipod_backup_20250101_000000" / "MediaLibrary.sqlitedb.json", 500, now)
    art = _file(config.ART / "123.json", 500, now)
    done = housekeeping.prune(now)
    assert done == {"reports": 1, "inbox_answers": 1, "cache": 2}
    assert not old_report.exists() and not old_answer.exists() and not old_cache.exists() and not old_lyrics.exists()
    for kept in (new_report, tagbak, fresh_cache, backup, art):
        assert kept.exists(), kept
    assert housekeeping.prune(now) == {"reports": 0, "inbox_answers": 0, "cache": 0}


def test_missing_folders_are_fine():
    assert housekeeping.prune(time.time() + 1000 * DAY)["inbox_answers"] == 0


def test_a_file_that_cant_be_deleted_is_logged_and_the_rest_carry_on(monkeypatch, caplog):
    now = time.time()
    a = _file(config.REPORTS / "a_1.json", 100, now)
    b = _file(config.REPORTS / "b_2.json", 100, now)
    real = type(a).unlink

    def unlink(self, *args, **kwargs):
        if self.name == "a_1.json":
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(a), "unlink", unlink)
    assert housekeeping.prune(now)["reports"] == 1
    assert a.exists() and not b.exists() and "couldn't delete a_1.json" in caplog.text


def test_the_cache_age_matches_the_age_the_lookups_stop_using_an_entry():
    assert inspect.signature(catalog.get_json).parameters["max_age_days"].default == housekeeping.CACHE_DAYS
    assert lyricscheck.CACHE_DAYS == housekeeping.CACHE_DAYS


def test_the_daily_loop_prunes_then_waits_and_stops(monkeypatch):
    calls = []
    monkeypatch.setattr(housekeeping, "prune", lambda: calls.append(1) or {})
    monkeypatch.setattr(housekeeping, "EVERY", 0.01)
    stop = threading.Event()
    t = threading.Thread(target=housekeeping._loop, args=(stop,), daemon=True)
    t.start()
    for _ in range(200):
        if len(calls) >= 2:
            break
        time.sleep(0.01)
    stop.set()
    t.join(2)
    assert len(calls) >= 2 and not t.is_alive()


def test_a_failure_in_the_loop_is_logged_and_the_loop_carries_on(monkeypatch, caplog):
    calls = []

    def boom():
        calls.append(1)
        raise OSError("disk gone")

    monkeypatch.setattr(housekeeping, "prune", boom)
    monkeypatch.setattr(housekeeping, "EVERY", 0.01)
    stop = threading.Event()
    t = threading.Thread(target=housekeeping._loop, args=(stop,), daemon=True)
    t.start()
    for _ in range(200):
        if len(calls) >= 2:
            break
        time.sleep(0.01)
    stop.set()
    t.join(2)
    assert len(calls) >= 2 and "housekeeping failed" in caplog.text
