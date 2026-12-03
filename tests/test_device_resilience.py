"""WP5, the sync session's loose ends, against the simulated iPod: a job tries once more when the iPod drops off USB
just as it starts; a database pull cut short never leaves a copy that looks whole and closes what it opened; a file
that changes while it is read is read again; a message claiming an impossible length is refused before it is read;
and the in-memory limit for uploads comes from the rules file (0 streams every upload)."""

import asyncio
import json
import struct

import pytest

from pomona import config, jobs
from pomona.core import atcsync, ipodsession
from pomona.jobs import manager as manager_mod
from sim import album_folder
from sim.afc import PieceReads


def test_a_job_tries_once_more_when_the_ipod_drops_off_as_it_starts(sim_ipod, monkeypatch):
    sim_ipod.add_album(tracks=["First Song"])
    m = jobs.Manager()
    monkeypatch.setattr(
        m, "_device_ready", lambda job, poll=True: (True, None)
    )  # it was there when the job's turn came...
    sim_ipod.unplug()  # ...and gone again as the session opened
    pauses = []
    monkeypatch.setattr(manager_mod.time, "sleep", lambda s: (pauses.append(s), sim_ipod.plug()))
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert pauses == [m.RETRY_PAUSE] and any("trying once more" in line for line in j.log)


def test_a_second_drop_fails_the_job_saying_why(sim_ipod, monkeypatch):
    m = jobs.Manager()
    monkeypatch.setattr(m, "_device_ready", lambda *a, **k: (True, None))
    monkeypatch.setattr(manager_mod.time, "sleep", lambda s: None)
    sim_ipod.unplug()
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "failed" and j.error == "DeviceGone: no iPod is connected"


def test_a_pull_cut_short_leaves_no_copy_that_looks_whole_and_closes_the_connection(sim_ipod, monkeypatch, tmp_path):
    sim_ipod.add_album(tracks=["First Song"])
    real = sim_ipod.tree.read

    def read(path):
        if path.endswith("iTunesCDB"):  # the cable pulled partway through the pull
            sim_ipod.unplug()
        return real(path)

    monkeypatch.setattr(sim_ipod.tree, "read", read)
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(album_folder(tmp_path / "A", ["Other"]))}))
    assert j.state == "failed"
    backup = sim_ipod.dirs.backups / f"ipod_backup_{j.uid}"
    assert not backup.exists() and jobs.latest_backup(sim_ipod.serial) is None
    assert jobs.latest_db(sim_ipod.serial) is None
    assert sim_ipod.afc_closed == sim_ipod.afc_opened


def test_a_session_that_stops_after_the_pull_still_closes_its_connection(monkeypatch, tmp_path):
    import sim

    dev = sim.plug_in(monkeypatch, sim.build_device(tmp_path, albums=[{"tracks": ["First Song"]}], itunes_anchor=1399))
    monkeypatch.setattr(jobs, "itunes_running", lambda *a, **k: False)
    j = jobs.Manager().run_now(jobs.Job("flag_explicit", "Flag", {}))
    assert j.state == "failed" and "disagree on the anchor" in j.error
    assert dev.afc_closed == dev.afc_opened  # it used to stay open when the checks after the pull stopped the job


@pytest.mark.parametrize("disagree_times, ok", [(1, True), (2, False)])
def test_pull_reads_a_changing_file_once_more_then_gives_up(tmp_path, disagree_times, ok):
    class Afc(PieceReads):
        def __init__(self):
            self.reads = 0

        async def get_file_contents(self, f):
            self.reads += 1
            return b"x" * 10

        async def stat(self, f):  # the database grows as it is read, disagree_times reads running
            wrong = f.endswith("MediaLibrary.sqlitedb") and self.reads <= disagree_times and self.reads > 0
            return {"st_size": "14" if wrong else "10"}

    afc, d = Afc(), tmp_path / "copy"
    if ok:
        asyncio.run(ipodsession.pull(afc, d))
        assert sorted(p.name for p in d.iterdir()) == sorted(f.split("/")[-1] for f in ipodsession.FILES)
        assert not d.with_name("copy.part").exists()
    else:
        with pytest.raises(atcsync.SyncError, match="iPod counts 14"):
            asyncio.run(ipodsession.pull(afc, d))
        assert not d.exists()


def test_a_pull_into_a_folder_holding_an_earlier_read_replaces_it_whole(tmp_path):
    class Afc(PieceReads):
        async def get_file_contents(self, f):
            return b"new"

        async def stat(self, f):
            return {"st_size": "3"}

    d = tmp_path / "db"
    d.mkdir()
    (d / "MediaLibrary.sqlitedb").write_bytes(b"old")
    (d / "stray").write_bytes(b"left from before")
    asyncio.run(ipodsession.pull(Afc(), d))
    assert (d / "MediaLibrary.sqlitedb").read_bytes() == b"new" and not (d / "stray").exists()
    assert not d.with_name("db.part").exists() and not d.with_name("db.old").exists()


def test_unfinished_copies_are_never_taken_for_the_newest_database():
    from pomona.devices import store

    backups = store.dirs("A1").backups
    for name in ("ipod_backup_2.part", "ipod_backup_3.old"):
        (backups / name).mkdir()
        (backups / name / "MediaLibrary.sqlitedb").write_bytes(b"half")
    assert jobs.latest_backup("A1") is None and jobs.latest_db("A1") is None
    (backups / "ipod_backup_1").mkdir()
    (backups / "ipod_backup_1" / "MediaLibrary.sqlitedb").write_bytes(b"whole")
    assert jobs.latest_backup("A1").name == jobs.latest_db("A1").name == "ipod_backup_1"
    assert jobs.latest_db("B2") is None and jobs.latest_db("") is None  # each iPod's own; none named, none


def test_a_message_claiming_an_impossible_length_is_refused_unread():
    class Svc:
        def __init__(self):
            self.asked = []

        async def recvall(self, n):
            self.asked.append(n)
            return struct.pack("<I", atcsync.MAX_MESSAGE + 1)

    s = atcsync.AtcSession(
        None, None, library_id="", anchor="", keep_anchor="", host_name="", host_version="", log=print
    )
    s.svc = svc = Svc()
    with pytest.raises(atcsync.SyncError, match="at most"):
        asyncio.run(s.recv(1))
    assert svc.asked == [4]  # the header only: the body was never read


@pytest.mark.parametrize(
    ("rules", "keep"),
    [
        ({}, None),
        ({"keep_in_memory_mb": 0}, 0),
        ({"keep_in_memory_mb": "x"}, None),
        ({"keep_in_memory_mb": 1}, 1 << 20),
    ],
)
def test_the_upload_memory_limit_comes_from_the_rules_file(rules, keep):
    config.RULES.write_text(json.dumps({"upload": rules}), encoding="utf-8")
    assert config.keep_bytes() == keep


def test_with_no_memory_kept_a_send_streams_every_upload(sim_ipod, tmp_path, monkeypatch):
    config.RULES.write_text(
        json.dumps(
            {"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}, "upload": {"keep_in_memory_mb": 0}}
        ),
        encoding="utf-8",
    )
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    writes = [op for op, p in sim_ipod.tree.log if p.startswith("Airlock/Media/") and p.endswith(".mp3")]
    assert writes.count("fopen") == 2 and "set_file_contents" not in writes


# ---- an iPod that stops answering (3 Dec 2026) --------------------------------------------------------------------
def test_a_call_to_the_ipods_file_service_has_a_time_limit():
    """On 3 Dec 2026 a send to an iPod on Wi-Fi hung after its last upload for over half an hour (the iPod asleep,
    its connection neither answering nor closed), holding every other job and the update behind it."""

    class Slow:
        name = "plain attribute"

        async def stat(self, path):
            await asyncio.Event().wait()  # never answers

        async def exists(self, path):
            return True

    afc = ipodsession.TimedAfc(Slow(), limit=0.05)
    assert afc.name == "plain attribute" and asyncio.run(afc.exists("x")) is True
    with pytest.raises(TimeoutError, match=r"didn't answer \(stat\) within 0.05 s"):
        asyncio.run(afc.stat("x"))


def test_a_send_to_an_ipod_that_stops_answering_fails_and_the_next_job_runs(sim_ipod, tmp_path, monkeypatch):
    from sim.afc import FakeAfc

    async def asleep(self, *a, **k):
        await asyncio.Event().wait()

    awake = FakeAfc.rename
    monkeypatch.setattr(ipodsession, "CALL_LIMIT", 0.3)
    monkeypatch.setattr(FakeAfc, "rename", asleep)  # the step after an upload: the iPod has gone to sleep
    m = jobs.Manager()
    j = m.run_now(jobs.Job("send", "Send", {"folder": str(album_folder(tmp_path / "Album", ["First Song"]))}))
    assert j.state == "failed" and "didn't answer (rename)" in str(j.error), (j.state, j.error, j.log[-5:])
    monkeypatch.setattr(FakeAfc, "rename", awake)  # awake again: the next job isn't held up
    again = m.run_now(jobs.Job("refresh", "Read", {}))
    assert again.state == "done" and again.verdict == "PASS", again.error
