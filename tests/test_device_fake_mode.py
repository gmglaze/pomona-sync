"""The app's fake mode (POMONA_FAKE=1, pomona/fakeipod.py): with no backup in the data folder it falls back to the
simulated iPod, so the window, the API and the command line can be tried, and tested in CI, without a device;
with a real backup it still imitates that iPod and changes nothing."""

import json
import sys
import time

import pytest

import sim
from pomona import config, fakeipod, jobs
from pomona.devices import main, store


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def demo_songs():
    return sum(len(a["tracks"]) for a in sim.demo_albums())


def test_without_a_backup_the_fake_mode_uses_the_simulated_ipod():
    m = jobs.Manager(fake_device=True)
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert j.result["stats"]["songs"] == demo_songs() and j.result["stats"]["flag_needed"] == 1
    flag = m.run_now(jobs.Job("flag_explicit", "Flag", {}))
    assert flag.verdict == "PASS" and flag.result == {"flagged": 1, "of": 1}
    backup = store.dirs(store.FAKE).backups / f"ipod_backup_{flag.uid}"
    assert (backup / fakeipod.SIM_MARK).exists()  # never mistaken for a real iPod's backup
    gone = next(s for s in m.snapshot["songs"] if s["title"] == "Opening Number")
    rm = m.run_now(
        jobs.Job("remove", "Remove", {"ids": [gone["id"]]})
    )  # a marked backup exists now: still the simulator
    assert rm.verdict == "PASS", rm.log[-4:]
    assert m.snapshot["stats"]["songs"] == demo_songs() - 1 and m.snapshot["stats"]["flag_needed"] == 0
    dev = fakeipod.simulated_device()
    assert dev.track(gone["id"]) is None and dev.problems == []


def test_with_a_real_backup_the_fake_mode_imitates_it_and_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(fakeipod, "RUN_DELAY", 0)
    dev = sim.build_device(tmp_path, albums=[{"tracks": ["First Song", "Second Song"]}])
    main.adopt("00008030-REALMAINIPOD", "Real iPod")  # the real main iPod's newest backup is imitated
    real = store.dirs("00008030-REALMAINIPOD").backups / "ipod_backup_20261101_120000_abcdef"
    real.mkdir(parents=True)
    for n, b in dev.database_files().items():
        (real / f"MediaLibrary.sqlitedb{n}").write_bytes(b)
    m = jobs.Manager(fake_device=True)
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.verdict == "PASS" and j.result["stats"]["songs"] == 2
    t = dev.tracks()[0]
    r = m.run_now(jobs.Job("renumber", "Renumber", {"numbers": {str(t["sync_id"]): 5}}))
    assert r.state == "done" and r.verdict == "CHECK" and any("session recorded" in x for x in r.log)
    assert str(config.DATA) not in fakeipod._devices


def test_an_installed_build_without_the_simulator_still_needs_a_backup(monkeypatch):
    monkeypatch.setattr(fakeipod, "simulator", lambda: None)
    j = jobs.Manager(fake_device=True).run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "failed" and "no backup to imitate" in j.error


def test_the_simulator_loads_by_path_when_tests_are_not_on_the_path(monkeypatch):
    """The app (pomona serve --fake, the window) doesn't have tests/ on its path: the simulator is loaded from the
    checkout by file location instead."""
    monkeypatch.delitem(sys.modules, "sim")
    try:
        mod = fakeipod.simulator()
        assert mod.__name__ == "pomona_device_simulator" and mod.build_device and fakeipod.simulator() is mod
    finally:
        for k in [k for k in sys.modules if k.split(".")[0] == "pomona_device_simulator"]:
            del sys.modules[k]


def test_the_api_in_fake_mode_reads_and_changes_the_simulated_ipod(api):
    app, _port, req = api
    hdr = {"X-Token": app.token, "Content-Type": "application/json"}

    def wait(job_id):
        t0 = time.time()
        while time.time() - t0 < 15:
            v = json.loads(req(f"/api/jobs/{job_id}", headers=hdr)[2])
            if v["state"] not in jobs.ACTIVE:
                return v
            time.sleep(0.05)
        raise AssertionError("the job did not finish")

    v = wait(json.loads(req("/api/refresh", data=b"{}", headers=hdr)[2])["id"])
    assert v["state"] == "done" and v["verdict"] == "PASS", v["log"]
    lib = json.loads(req("/api/library", headers=hdr)[2])
    assert len(lib["songs"]) == demo_songs() and {a["album"] for a in lib["albums"]} >= {"Album One", "Album Two"}
    v = wait(json.loads(req("/api/flag_explicit", data=b"{}", headers=hdr)[2])["id"])
    assert v["verdict"] == "PASS", v["log"]
