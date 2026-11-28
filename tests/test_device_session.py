"""The sync session and the device connection under faults, against the simulated iPod: the iPod refusing a
session, its anchor moving during the handshake, another host staging files, requests for other tracks, an
unplugged iPod, a library changed on the iPod itself, and covers read straight off the iPod."""
import json, time

import pytest

from pomona import config, jobs, library
from sim import album_folder


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8")


def send(tmp_path, titles=("Other Song",)):
    src = album_folder(tmp_path / "Album Two", list(titles), album="Album Two", album_artist="Another Artist")
    return jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))


def staged_writes(dev):
    return [p for op, p in dev.tree.host_writes() if p.startswith("iTunes_Control/Sync/")]


@pytest.mark.parametrize("fault, value, words", [
    ("fail_at", "RequestingSync", "SyncFailed"),
    ("anchor_on_ready", "1500", "anchor changed under us"),
    ("fill_staging_on_request", True, "another host is syncing"),
])
def test_a_handshake_the_ipod_doesnt_complete_stops_before_any_write(sim_ipod, tmp_path, fault, value, words):
    sim_ipod.add_album(tracks=["First Song"])
    setattr(sim_ipod, fault, value)
    before = sim_ipod.database_files()
    j = send(tmp_path)
    assert j.state == "failed" and words in j.error, j.error
    assert staged_writes(sim_ipod) == [] and sim_ipod.database_files() == before
    assert "FinishedSyncingMetadata" not in sim_ipod.sessions[-1].commands("in")
    assert sim_ipod.sessions[-1].closed


def test_a_refusal_after_the_metadata_stops_the_job(sim_ipod, tmp_path):
    sim_ipod.add_album(tracks=["First Song"])
    sim_ipod.fail_at = "FinishedSyncingMetadata"
    j = send(tmp_path)
    assert j.state == "failed" and "SyncFailed" in j.error
    assert [t["title"] for t in sim_ipod.tracks()] == ["First Song"]       # the iPod applied nothing
    assert not list(config.REPORTS.glob("tag_backups/*"))                 # and nothing was written back


@pytest.mark.xfail(strict=True, reason="WP5 (plan item 5): AtcSession.run leaves its op file and .cig in the staging "
                                        "folder when the iPod stops a session, so every later sync refuses to start")
def test_a_send_after_a_failed_session_needs_no_manual_cleanup(sim_ipod, tmp_path):
    sim_ipod.add_album(tracks=["First Song"])
    sim_ipod.fail_at = "FinishedSyncingMetadata"
    assert send(tmp_path).state == "failed"
    sim_ipod.fail_at = None
    j = send(tmp_path)
    assert j.state == "done" and j.verdict == "PASS", j.error


def test_a_cable_pulled_during_the_upload_fails_the_send_and_writes_nothing_back(sim_ipod, tmp_path):
    sim_ipod.unplug_after = "AssetManifest"
    src = album_folder(tmp_path / "Album Two", ["Other Song"], album="Album Two", untidy=True)
    before = {f.name: f.read_bytes() for f in src.glob("*.mp3")}
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.state == "failed" and "unplugged" in j.error and j.verdict is None
    assert {f.name: f.read_bytes() for f in src.glob("*.mp3")} == before
    assert not (config.REPORTS / "tag_backups" / j.uid).exists() and not (config.WORK / f"send_{j.uid}").exists()
    assert sim_ipod.sessions[-1].completed == []


def test_requests_for_other_tracks_are_refused_with_code_16(sim_ipod, tmp_path):
    other = sim_ipod.add_album(tracks=["First Song"])[0]["sync_id"]
    sim_ipod.extra_requests, sim_ipod.genius_bit, sim_ipod.manifest_batch = [other], True, 1
    j = send(tmp_path, ["Other Song", "Another Song"])
    assert j.state == "done" and j.verdict == "PASS", j.error
    s = sim_ipod.sessions[-1]
    assert s.refused == [(other, 16)] and len(s.completed) == 2
    assert s.commands("out").count("AssetManifest") == 3                    # one request at a time
    assert j.result["session"]["refused"] == [{"id": str(other), "parts": 5}]
    assert sim_ipod.problems == []


def test_a_job_finds_the_ipod_unplugged(sim_ipod):
    sim_ipod.unplug()
    m = jobs.Manager()
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "failed" and "plugged in" in j.error
    assert m.poll_device()["connected"] is False
    sim_ipod.plug()
    assert m.poll_device()["connected"] is True and m.device["count"] == 1


def test_the_idle_check_rereads_only_when_the_ipod_changed(sim_ipod):
    t = sim_ipod.add_album(tracks=["First Song"])[0]
    m = jobs.Manager()
    queued = []
    m.submit = queued.append                                    # see what it would queue, without running it
    assert m.run_now(jobs.Job("refresh", "Read", {})).verdict == "PASS"
    assert m.light_check() is False and queued == []
    sim_ipod.play(t["sync_id"])                                 # a song played on the iPod changes its database
    assert m.light_check() is True and [j.kind for j in queued] == ["refresh"]
    assert sim_ipod.afc_opened == sim_ipod.afc_closed


def test_covers_are_read_off_the_ipod_into_the_cover_cache(sim_ipod):
    t = sim_ipod.add_album(tracks=["First Song"])[0]
    snap = library.build_snapshot(_pull(sim_ipod))
    token = snap["songs"][0]["art"]
    fetcher = library.ArtFetcher()
    try:
        out = fetcher.get(token, snap["art_paths"][token])
        assert out and out.read_bytes()[:2] == b"\xff\xd8" and fetcher.cached(token) == out
        assert fetcher.get("999", "no/such/cover") is None and "999" in fetcher.missing
    finally:
        fetcher.loop.call_soon_threadsafe(fetcher.loop.stop)
    assert sim_ipod.cover(t["sync_id"])


@pytest.mark.xfail(strict=True, reason="WP5 (plan item 5): library.ArtFetcher opens AFC by calling __aenter__ by hand "
                                        "(library.py:135) and reset() drops the connection without closing it")
def test_the_cover_reader_closes_its_connection_when_reset(sim_ipod):
    sim_ipod.add_album(tracks=["First Song"])
    snap = library.build_snapshot(_pull(sim_ipod))
    token = snap["songs"][0]["art"]
    opened = sim_ipod.afc_opened
    fetcher = library.ArtFetcher()
    try:
        assert fetcher.get(token, snap["art_paths"][token]) and sim_ipod.afc_opened == opened + 1
        fetcher.reset()                                         # what every device job does when it ends
        t0 = time.time()
        while sim_ipod.afc_closed < sim_ipod.afc_opened and time.time() - t0 < 0.5: time.sleep(0.02)
        assert sim_ipod.afc_closed == sim_ipod.afc_opened
    finally:
        fetcher.loop.call_soon_threadsafe(fetcher.loop.stop)


def _pull(dev):
    import asyncio
    from pomona.core import ipodsession
    d = config.DATA / "pulled"

    async def go():
        async with ipodsession.Ipod(d, log=lambda m: None):
            pass
    asyncio.run(go())
    return d


def test_the_device_files_are_backed_up_before_a_write(sim_ipod, tmp_path):
    sim_ipod.add_album(tracks=["First Song"])
    before = sim_ipod.database_files()
    j = send(tmp_path)
    assert j.verdict == "PASS"
    b = config.BACKUPS / f"ipod_backup_{j.uid}"
    assert (b / "MediaLibrary.sqlitedb").read_bytes() == before[""]
    assert (b / "MediaLibrary.sqlitedb-wal").read_bytes() == before["-wal"]
    for name in ("iTunesCDB", "iTunesPrefs", "iTunesPrefs.plist", "ArtworkDB", "MediaLibrary.sqlitedb-shm"):
        assert (b / name).exists(), name
    first_write = next(i for i, (op, _) in enumerate(sim_ipod.tree.log) if op == "set_file_contents")
    reads = [p for op, p in sim_ipod.tree.log[:first_write] if op == "get_file_contents"]
    assert "iTunes_Control/iTunes/MediaLibrary.sqlitedb-wal" in reads and "iTunes_Control/iTunes/iTunesCDB" in reads
