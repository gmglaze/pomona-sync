"""The job worker and registry (WP4): it can't be killed, the registry is safe to read from any thread, finished
jobs don't pile up in memory, working copies go when a job ends, and the iTunes check isn't run on every poll."""

import threading
import time

import pytest


def test_unknown_kinds_are_refused():
    from pomona import jobs

    m = jobs.Manager(fake_device=True)
    with pytest.raises(ValueError):
        m.submit(jobs.Job("bogus", "x", {}))
    with pytest.raises(ValueError):
        m.submit(jobs.Job("send", "a device kind marked local", {}, device=False))
    assert m.list_jobs() == []


def test_the_worker_survives_a_job_that_blows_up(monkeypatch):
    from pomona import jobs

    m = jobs.Manager(fake_device=True)
    seen = []

    def flaky(job):
        seen.append(job.id)
        if len(seen) == 1:
            raise RuntimeError("boom outside the job's own try")
        job.state = "done"

    monkeypatch.setattr(m, "_run", flaky)
    a = m.submit(jobs.Job("refresh", "first", {}))
    b = m.submit(jobs.Job("refresh", "second", {}))
    t0 = time.time()
    while b.state != "done" and time.time() - t0 < 5:
        time.sleep(0.02)
    assert seen == [a.id, b.id] and b.state == "done"
    assert any(t.name == "jobs" and t.is_alive() for t in threading.enumerate())


def test_registry_reads_are_copies():
    from pomona import jobs

    m = jobs.Manager(fake_device=True)
    m.previews.submit = lambda *a, **k: None
    j = m.submit(jobs.Job("preview", "x", {}, device=False))
    snap = m.jobs
    snap.clear()  # changing the copy changes nothing
    assert m.get_job(j.id) is j and [x.id for x in m.list_jobs()] == [j.id]


def test_finished_jobs_are_capped_but_active_ones_kept(monkeypatch):
    from pomona import jobs

    monkeypatch.setattr(jobs, "KEEP_FINISHED", 3)
    m = jobs.Manager(fake_device=True)
    m.previews.submit = lambda *a, **k: None
    active = m.submit(jobs.Job("preview", "still running", {}, device=False))
    for i in range(6):
        j = m.submit(jobs.Job("preview", f"done {i}", {}, device=False))
        j.state = "done"
    m.submit(jobs.Job("preview", "last", {}, device=False))
    ids = [x.id for x in m.list_jobs()]
    assert active.id in ids
    assert len([x for x in m.list_jobs() if x.state == "done"]) <= 3


def test_working_copies_are_removed_when_a_job_ends(tmp_path):
    from pomona import config, jobs

    m = jobs.Manager(fake_device=True)
    j = jobs.Job("send", "x", {})
    extra = tmp_path / "pomona_new_x"
    dirs = [
        config.WORK / f"send_{j.uid}",
        config.WORK / "selection" / str(j.id),
        config.WORK / "preview" / str(j.id),
        extra,
    ]
    for d in dirs:
        d.mkdir(parents=True)
        (d / "a.mp3").write_bytes(b"x")
    j.temp_paths.append(extra)
    m._clean_up(j)
    assert not any(d.exists() for d in dirs)


def test_working_copies_stay_when_write_back_failed():
    from pomona import config, jobs

    m = jobs.Manager(fake_device=True)
    j = jobs.Job("send", "x", {})
    j.keep_work = True
    w = config.WORK / f"send_{j.uid}"
    w.mkdir(parents=True)
    m._clean_up(j)
    assert w.exists()


def test_itunes_check_is_cached(monkeypatch):
    from pomona import jobs

    calls = []

    class R:
        stdout = "iTunes.exe   1234 Console"

    monkeypatch.setattr(jobs, "IS_WINDOWS", True)
    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: calls.append(1) or R())
    monkeypatch.setitem(jobs._itunes, "at", 0.0)
    assert jobs.itunes_running() and jobs.itunes_running() and jobs.itunes_running()
    assert len(calls) == 1
    monkeypatch.setitem(jobs._itunes, "at", 0.0)  # once the answer is old, it asks again
    jobs.itunes_running()
    assert len(calls) == 2
