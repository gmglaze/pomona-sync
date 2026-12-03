"""Pomona's main iPod and which iPod a job uses (pomona/devices/main.py): a job names its iPod and waits for it; one
that names none takes the main iPod, or before there is one the only iPod connected, which becomes the main one.
Settings can forget the main iPod or make another one main."""

import asyncio

import pytest

from pomona import config, jobs, library
from pomona.core.atcsync import DeviceGone, SyncError
from pomona.devices import main, registry
from pomona.devices.session import Ipod
from pomona.jobs import manager as manager_mod
from sim.device import MuxDevice

OTHER = "00008030-0011AABB22CC33DD"  # an iPod's UDID shape, made up


def _usb(*serials):
    return [MuxDevice(s) for s in serials]


# ---- the default iPod -------------------------------------------------------------------------------------------
def test_with_a_main_ipod_the_default_is_it_connected_or_not():
    main.adopt("A", "G7")
    assert main.default_target(_usb("B", "A")) == ("A", "")
    assert main.default_target(_usb("B")) == ("A", "")  # the job waits for it


def test_without_a_main_ipod_the_default_is_the_only_one_connected():
    assert main.default_target(_usb("B")) == ("B", "")
    assert main.default_target([]) == ("", "no iPod is connected")
    assert main.default_target(_usb("A", "B")) == ("", "more than one iPod is connected: choose one in the window")


def test_pick_finds_an_ipod_by_its_udid():
    found = _usb("A", "B")
    assert main.pick(found, "B") is found[1] and main.pick(found, "C") is None


def test_an_ipods_label_is_the_name_it_had_when_last_opened():
    assert main.label("A") == "iPod"
    main.adopt("A", "Blue iPod")
    assert main.label("A") == "Blue iPod"  # the main iPod's name from Settings
    registry.seen("A", "Renamed iPod")
    registry.seen("B", "Second iPod")
    assert (main.label("A"), main.label("B")) == ("Renamed iPod", "Second iPod")


# ---- adopting, forgetting, making another main ------------------------------------------------------------------
def test_the_first_ipod_is_adopted_and_a_second_is_not():
    assert main.main() == ("", "")
    assert main.adopt("A", "Blue iPod touch") is True
    assert main.adopt(OTHER, "Another") is False
    assert main.main() == ("A", "Blue iPod touch")


def test_the_main_ipods_new_name_is_kept_and_a_blank_name_reads_ipod():
    assert main.adopt("A", "") is True and main.main() == ("A", "iPod")
    assert main.adopt("A", "Renamed\x07 on the iPod") is False  # not a new main iPod, only its name
    assert main.main() == ("A", "Renamed on the iPod")


def test_forget_and_make_main():
    main.adopt("A", "G7")
    main.forget()
    assert main.main() == ("", "")
    assert main.adopt("B", "G6") is True and main.main() == ("B", "G6")
    registry.seen("A", "G7")
    main.make_main("A")
    assert main.main() == ("A", "G7")


@pytest.mark.parametrize("bad", ["../x", "<b>", "A B", "x" * 65, 7])
def test_settings_refuse_anything_but_a_udid(bad):
    with pytest.raises(ValueError, match="main_device"):
        config.save_settings({"main_device": bad})


@pytest.mark.parametrize("bad", ["a\nb", "x" * 101, None])
def test_settings_refuse_a_name_with_control_characters_or_too_long(bad):
    with pytest.raises(ValueError, match="main_device_name"):
        config.save_settings({"main_device_name": bad})


# ---- the session opens the iPod it was asked for ------------------------------------------------------------------
async def _open(bdir, want=""):
    async with Ipod(bdir, lambda *_: None, want=want) as ipod:
        return dict(ipod.device)


def test_the_first_session_adopts_the_ipod_and_records_it(sim_ipod, tmp_path):
    assert asyncio.run(_open(tmp_path / "b"))["DeviceName"] == sim_ipod.name
    assert main.main() == (sim_ipod.serial, sim_ipod.name) and sim_ipod.opened == [sim_ipod.serial]
    rec = registry.get(sim_ipod.serial)
    assert rec["name"] == sim_ipod.name and rec["via"] == "USB" and rec["ios"] == sim_ipod.product_version


def test_a_session_for_an_ipod_that_isnt_connected_waits(sim_ipod, tmp_path):
    registry.seen(OTHER, "Blue iPod touch")
    with pytest.raises(DeviceGone, match="Blue iPod touch isn't connected"):
        asyncio.run(_open(tmp_path / "b", want=OTHER))
    assert sim_ipod.opened == []


def test_with_no_main_ipod_and_two_connected_a_session_opens_neither(sim_ipod, tmp_path):
    sim_ipod.others = [OTHER]
    with pytest.raises(SyncError, match="more than one iPod is connected"):
        asyncio.run(_open(tmp_path / "b"))
    assert sim_ipod.opened == [] and main.main() == ("", "")


def test_a_session_goes_on_when_the_ipod_cant_be_recorded(sim_ipod, tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(config, "save_settings", refuse)
    monkeypatch.setattr(registry.fsutil, "atomic_write_json", refuse)
    assert asyncio.run(_open(tmp_path / "b"))["DeviceName"] == sim_ipod.name


# ---- jobs name their iPod -----------------------------------------------------------------------------------------
def test_a_job_waits_for_its_ipod_naming_it(sim_ipod, monkeypatch):
    registry.seen(OTHER, "Blue iPod touch")
    m = jobs.Manager()
    m.wait_for_device = True  # as in the app
    job = jobs.Job("refresh", "Read", {}, udid=OTHER)
    m._register(job)
    calls = []

    def sleep(s):  # the job is pointed at the connected iPod after one wait
        calls.append(s)
        job.udid = sim_ipod.serial

    monkeypatch.setattr(manager_mod.time, "sleep", sleep)
    assert m._await_device(job) is True
    assert any("waiting: Blue iPod touch isn't connected" in line for line in job.log) and calls == [2]


def test_with_no_waiting_a_job_fails_saying_which_ipod(sim_ipod):
    registry.seen(OTHER, "Blue iPod touch")
    m = jobs.Manager()
    job = jobs.Job("refresh", "Read", {}, udid=OTHER)
    m._register(job)
    with pytest.raises(SyncError, match=r"^Blue iPod touch isn't connected\.$"):
        m._await_device(job)


def test_a_job_naming_no_ipod_takes_the_only_one_connected(sim_ipod):
    j = jobs.Manager().run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "done" and j.udid == sim_ipod.serial and main.main()[0] == sim_ipod.serial
    assert j.view()["ipod"] == sim_ipod.serial and j.view()["ipod_name"] == sim_ipod.name


def test_two_ipods_and_no_main_one_hold_a_job_naming_none(sim_ipod):
    sim_ipod.others = [OTHER]
    m = jobs.Manager()
    job = jobs.Job("refresh", "Read", {})
    m._register(job)
    assert m._device_ready(job) == (False, "more than one iPod is connected: choose one in the window")
    with pytest.raises(SyncError, match=r"^More than one iPod is connected: choose one in the window\.$"):
        m._await_device(job)


def test_the_light_check_and_covers_reach_only_the_ipod_asked_for(sim_ipod):
    registry.seen(OTHER, "Blue iPod touch")
    m = jobs.Manager()
    assert m.light_check(OTHER) is False and sim_ipod.opened == []
    fetcher = library.ArtFetcher()
    try:
        assert fetcher.get("1", "F01/x.jpg", OTHER, timeout=5) is None
    finally:
        fetcher.loop.call_soon_threadsafe(fetcher.loop.stop)
    assert sim_ipod.opened == []


def test_settings_show_the_main_ipod_and_forget_it(api):
    import json

    app, _port, req = api
    main.adopt(OTHER, "Blue iPod touch")
    headers = {"X-Token": app.token, "Content-Type": "application/json"}
    s = json.loads(req("/api/settings", headers=headers)[2])["settings"]
    assert (s["main_device"], s["main_device_name"]) == (OTHER, "Blue iPod touch")
    body = json.dumps({"settings": {"main_device": "", "main_device_name": ""}}).encode()  # the Forget button
    code, _, out = req("/api/settings", data=body, headers=headers)
    assert code == 200 and json.loads(out)["settings"]["main_device"] == "" and main.main() == ("", "")
    js = req("/static/settings.js")[2]  # Settings, iPods
    assert "function mainLine" in js and 'main_device: "", main_device_name: ""' in js
