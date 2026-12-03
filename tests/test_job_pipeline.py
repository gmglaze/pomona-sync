"""The device pipeline (WP11) that every device job runs through, against the simulated iPod: its steps and their
order, what happens when a job has nothing to send or stops on a check, and the verdict, which needs both the job's
own check and an anchor that did not move."""

import types

import pytest

from pomona import jobs
from pomona.core import plan
from pomona.core.atcsync import SyncError
from pomona.jobs import kinds, pipeline


class Renumber(pipeline.DeviceJob):
    """A small kind for these tests: the first song becomes track 9, and the read-back must show it. Each step
    records itself, with whether the backup or the read-back copy exists at that point."""

    def prepare(self):
        self.steps = [("prepare", self.backed_up())]

    def backed_up(self):
        from pomona.devices import store

        return (store.dirs(self.job.udid).backups / f"ipod_backup_{self.job.uid}").exists()

    async def plan(self, ip):
        self.steps.append(("plan", self.backed_up()))
        how = self.job.params.get("how")
        if how == "stop":
            raise SyncError("that song is no longer on the iPod")
        if how == "nothing":
            return {"nothing": "to send"}
        self.song = plan.find_items(ip.bdir)[0]
        op = {"operation": "update_track", "pid": int(self.song["sync_id"]), "item": {"track_number": 9}}
        return pipeline.Ops([plan.db_info_op(ip.db), op])

    def read_back(self, d):
        self.copy = d
        self.steps.append(("read_back", d.exists()))
        return {t["sync_id"]: t["track"] for t in plan.find_items(d)}

    async def verify(self, ip, back):
        self.steps.append(("verify", self.copy.exists()))
        if self.job.params.get("how") == "list":
            return pipeline.Check("track 9 set", problems=[])
        return pipeline.Check("track 9 set", back[self.song["sync_id"]] == 9)

    async def finish(self, ip):
        self.steps.append(("finish", self.job.verdict))

    def result(self):
        return {"steps": self.steps}


@pytest.fixture
def toy(monkeypatch, sim_ipod):
    """Run the toy kind in place of renumber, and count the backup prunes."""
    monkeypatch.setitem(kinds.DEVICE, "renumber", Renumber)
    pruned = []
    monkeypatch.setattr(pipeline.store, "prune_backups", lambda d: pruned.append(1))
    sim_ipod.add_album(tracks=["First Song", "Second Song"])

    def run(how=None):
        return jobs.Manager().run_now(jobs.Job("renumber", "Pipeline", {"how": how})), pruned

    return run


def test_the_steps_run_in_order_around_one_session(toy, sim_ipod):
    j, pruned = toy()
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-4:])
    assert j.result["steps"] == [
        ("prepare", False),  # before the session opens: no backup yet
        ("plan", True),  # in the session, from its backup
        ("read_back", True),
        ("verify", False),  # the read-back copy is gone by then
        ("finish", "PASS"),  # after the verdict
    ]
    assert j.log[-1].endswith(f"track 9 set; anchor {sim_ipod.anchor} -> PASS")
    assert len(sim_ipod.sessions) == 1 and pruned == [1]
    assert 9 in {t["track"] for t in sim_ipod.tracks()}
    assert 9 in {s["track"] for s in jobs.Manager().snapshot["songs"]}  # the snapshot is read back too


def test_a_job_with_nothing_to_send_opens_no_sync_session(toy, sim_ipod):
    j, pruned = toy("nothing")
    assert j.state == "done" and j.result == {"nothing": "to send"}
    assert sim_ipod.sessions == [] and sim_ipod.tree.host_writes() == [] and pruned == []


def test_a_check_that_fails_in_the_plan_stops_before_anything_is_sent(toy, sim_ipod):
    j, pruned = toy("stop")
    assert j.state == "failed" and j.error == "SyncError: that song is no longer on the iPod"
    assert sim_ipod.sessions == [] and sim_ipod.tree.host_writes() == [] and pruned == []


@pytest.fixture
def anchor_moves(monkeypatch, sim_ipod):
    """The iPod ends the session on another anchor than the one Pomona asked it to keep."""
    real = sim_ipod.finish
    monkeypatch.setattr(sim_ipod, "finish", lambda anchor, revision: real(int(anchor) + 5, revision))
    return str(int(sim_ipod.anchor) + 5)


def test_a_moved_anchor_is_a_check_even_when_the_job_check_passed(toy, anchor_moves):
    j, _ = toy()
    assert j.state == "done" and j.verdict == "CHECK"
    assert j.log[-1].endswith(f"track 9 set; anchor {anchor_moves} -> CHECK")
    assert j.result["steps"][-1] == ("finish", "CHECK")


def test_a_job_that_lists_its_problems_gets_the_moved_anchor_listed(toy, anchor_moves):
    j, _ = toy("list")
    assert j.verdict == "CHECK"
    assert j.log[-1].endswith(f"track 9 set; anchor {anchor_moves} -> CHECK (anchor moved to {anchor_moves})")


@pytest.mark.parametrize(
    ("check", "anchor", "verdict", "said"),
    [
        (pipeline.Check("3 of 3"), "7", "PASS", "3 of 3; anchor 7 -> PASS"),
        (pipeline.Check("2 of 3", ok=False), "7", "CHECK", "2 of 3; anchor 7 -> CHECK"),
        (pipeline.Check("3 of 3"), "8", "CHECK", "3 of 3; anchor 8 -> CHECK"),
        (pipeline.Check("on it", problems=[]), "7", "PASS", "on it; anchor 7 -> PASS"),
        (pipeline.Check("on it", problems=["#2: no cover"]), "7", "CHECK", "on it; anchor 7 -> CHECK (#2: no cover)"),
        (
            pipeline.Check("on it", problems=[f"#{n}: no cover" for n in range(1, 9)]),
            "7",
            "CHECK",
            "on it; anchor 7 -> CHECK (" + "; ".join(f"#{n}: no cover" for n in range(1, 7)) + ")",  # six at most
        ),
    ],
)
def test_the_verdict_needs_the_jobs_own_check_and_the_anchor(check, anchor, verdict, said):
    job = jobs.Job("renumber", "x", {})
    pipeline._verdict(job, types.SimpleNamespace(anchor="7"), anchor, check)
    assert job.verdict == verdict and job.log[-1].endswith(" " + said)


def test_every_kind_of_job_has_its_module():
    assert set(kinds.DEVICE) == jobs.DEVICE_KINDS and set(kinds.LOCAL) == jobs.LOCAL_KINDS
    assert all(issubclass(k, pipeline.DeviceJob) for k in kinds.DEVICE.values())
    assert all(callable(f) for f in kinds.LOCAL.values())


def test_a_kind_without_a_module_fails_its_job_and_nothing_else(monkeypatch):
    monkeypatch.delitem(kinds.LOCAL, "audit")
    j = jobs.Manager(fake_device=True).run_now(jobs.Job("audit", "x", {}, device=False))
    assert j.state == "failed" and j.error == "ValueError: unknown job kind: 'audit'"
