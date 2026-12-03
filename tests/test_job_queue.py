"""The job queue: waiting for the iPod, cancelling, and surviving an app restart."""

import json
import time

from pomona import config, jobs


def manager(monkeypatch, ready):
    monkeypatch.setattr(
        jobs.Manager,
        "_device_ready",
        lambda self, job, poll=True: (ready["ok"], None if ready["ok"] else "the iPod isn't plugged in"),
    )
    return jobs.Manager(wait_for_device=True, keep_queue=True)


def wait_for(cond, secs=6):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def test_job_waits_for_the_ipod_and_is_saved(monkeypatch):
    m = manager(monkeypatch, {"ok": False})
    j = m.submit(jobs.Job("renumber", "Fix track numbers", {"numbers": {"1": 2}}))
    assert wait_for(lambda: j.state == "waiting")
    saved = json.loads((config.DATA / "queue.json").read_text())
    assert [x["kind"] for x in saved] == ["renumber"]


def test_cancel_a_waiting_job(monkeypatch):
    m = manager(monkeypatch, {"ok": False})
    j = m.submit(jobs.Job("renumber", "Fix", {"numbers": {"1": 2}}))
    assert wait_for(lambda: j.state == "waiting")
    assert m.cancel(j.id)
    assert wait_for(lambda: j.state == "cancelled")
    assert json.loads((config.DATA / "queue.json").read_text()) == []


def test_queue_comes_back_after_a_restart(monkeypatch):
    m = manager(monkeypatch, {"ok": False})
    m.submit(jobs.Job("remove", "Remove 1 track", {"ids": ["5"]}))
    assert wait_for(
        lambda: (config.DATA / "queue.json").exists() and json.loads((config.DATA / "queue.json").read_text())
    )
    m2 = manager(monkeypatch, {"ok": False})
    assert wait_for(lambda: any(j.kind == "remove" and j.state in ("queued", "waiting") for j in m2.jobs.values()))


def test_command_line_does_not_wait(monkeypatch):
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    m = jobs.Manager()
    j = jobs.Job("renumber", "x", {"numbers": {"1": 2}})
    m.run_now(j)
    assert j.state == "failed" and "plugged in" in j.error


def test_songs_counted_for_the_activity_badge(tmp_path):
    from conftest import make_track

    for i in range(3):
        make_track(tmp_path / "alb", f"0{i}. A - S{i}.mp3")
    assert jobs.Job("preview", "x", {"folder": str(tmp_path / "alb")}, device=False).tracks == 3
    assert (
        jobs.Job("preview", "x", {"folder": str(tmp_path / "alb"), "files": ["00. A - S0.mp3"]}, device=False).tracks
        == 1
    )
    assert jobs.Job("remove", "x", {"ids": [1, 2]}).tracks == 2


def test_a_job_shows_it_ended_only_once_its_report_is_written(monkeypatch):
    # 3 Dec 2026: the state went to done before the report was written, so whoever saw a job end (History, a plugin's
    # plan, a test) could look for its report too early; in tests it landed in the next test's data folder
    seen = []
    real = jobs.Job.report

    def report(self, state=None):
        seen.append((self.state, state))
        real(self, state)

    def boom():
        raise ValueError("no")

    monkeypatch.setattr(jobs.Job, "report", report)
    m = jobs.Manager(wait_for_device=False, keep_queue=False)
    monkeypatch.setattr(m, "_job_runner", lambda job: lambda: {"ok": True})
    ok = m.run_now(jobs.Job("keep", "Check what the iPod keeps", {}, device=False))
    monkeypatch.setattr(m, "_job_runner", lambda job: boom)
    bad = m.run_now(jobs.Job("keep", "Check what the iPod keeps", {}, device=False))
    assert seen == [("running", "done"), ("running", "failed")]  # written while it still showed running
    for j, state in ((ok, "done"), (bad, "failed")):
        rep = json.loads((config.REPORTS / f"keep_{j.uid}.json").read_text(encoding="utf-8"))
        assert j.state == state and rep["state"] == state
    assert bad.error == "ValueError: no" and rep["error"] == "ValueError: no"
