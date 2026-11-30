"""Pomona's main iPod (pomona/devices/main.py): until Pomona keeps each iPod apart, it reads and writes one iPod only.
The first iPod a session opens becomes the main one; any other iPod plugged in is never opened (so it never asks
"Trust this computer?"), never read and never written, and the window says why nothing happens. Settings can forget
the main iPod, and the next one plugged in on its own takes its place."""

import asyncio

import pytest

from pomona import config, jobs, library
from pomona.core.atcsync import DeviceGone, SyncError
from pomona.devices import main
from pomona.devices.session import Ipod
from pomona.jobs import manager as manager_mod
from sim.device import MuxDevice

OTHER = "00008030-0011AABB22CC33DD"  # an iPod's UDID shape, made up


def _usb(*serials):
    return [MuxDevice(s) for s in serials]


# ---- choosing ----------------------------------------------------------------------------------------------------
def test_without_a_main_ipod_the_only_one_plugged_in_is_chosen():
    c = main.choose(_usb("A"))
    assert c.device.serial == "A" and c.others == 0 and c.why == ""


def test_without_a_main_ipod_two_plugged_in_are_both_left_alone():
    c = main.choose(_usb("A", "B"))
    assert c.device is None and c.others == 2 and "More than one iPod" in c.why


def test_the_main_ipod_is_chosen_from_among_others():
    c = main.choose(_usb("B", "A", "C"), "A", "G7")
    assert c.device.serial == "A" and c.others == 2 and c.why == ""


@pytest.mark.parametrize(("plugged", "what"), [(("B",), "Another iPod is"), (("B", "C"), "2 other iPods are")])
def test_another_ipod_alone_is_not_used_and_the_window_says_so(plugged, what):
    c = main.choose(_usb(*plugged), "A", "Blue iPod")
    assert c.device is None and c.others == len(plugged)
    assert c.why == f"{what} plugged in. Pomona works only with Blue iPod for now."


def test_nothing_plugged_in_is_no_choice_and_no_message():
    assert main.choose([], "A", "G7") == main.Choice(None, 0, "") and main.choose([]) == main.Choice(None, 0, "")


# ---- adopting and forgetting -----------------------------------------------------------------------------------
def test_the_first_ipod_is_adopted_and_a_second_is_not():
    assert main.main() == ("", "")
    assert main.adopt("A", "Blue iPod touch") is True
    assert main.adopt(OTHER, "Another") is False
    assert main.main() == ("A", "Blue iPod touch")


def test_the_main_ipods_new_name_is_kept_and_a_blank_name_reads_ipod():
    assert main.adopt("A", "") is True and main.main() == ("A", "iPod")
    assert main.adopt("A", "Renamed\x07 on the iPod") is False  # not a new main iPod, only its name
    assert main.main() == ("A", "Renamed on the iPod")


def test_forget_lets_the_next_ipod_become_the_main_one():
    main.adopt("A", "G7")
    main.forget()
    assert main.main() == ("", "")
    assert main.adopt("B", "G6") is True and main.main() == ("B", "G6")


@pytest.mark.parametrize("bad", ["../x", "<b>", "A B", "x" * 65, 7])
def test_settings_refuse_anything_but_a_udid(bad):
    with pytest.raises(ValueError, match="main_device"):
        config.save_settings({"main_device": bad})


@pytest.mark.parametrize("bad", ["a\nb", "x" * 101, None])
def test_settings_refuse_a_name_with_control_characters_or_too_long(bad):
    with pytest.raises(ValueError, match="main_device_name"):
        config.save_settings({"main_device_name": bad})


# ---- the session opens only the main iPod -----------------------------------------------------------------------
async def _open(bdir):
    async with Ipod(bdir, lambda *_: None) as ipod:
        return dict(ipod.device)


def test_the_first_session_adopts_the_ipod_it_opens(sim_ipod, tmp_path):
    assert asyncio.run(_open(tmp_path / "b"))["DeviceName"] == sim_ipod.name
    assert main.main() == (sim_ipod.serial, sim_ipod.name) and sim_ipod.opened == [sim_ipod.serial]


def test_a_session_opens_the_main_ipod_and_never_the_other_one(sim_ipod, tmp_path):
    main.adopt(sim_ipod.serial, sim_ipod.name)
    sim_ipod.others = [OTHER]
    asyncio.run(_open(tmp_path / "b"))
    assert sim_ipod.opened == [sim_ipod.serial]


def test_a_session_waits_for_the_main_ipod_while_only_another_is_plugged_in(sim_ipod, tmp_path):
    main.adopt(OTHER, "Blue iPod touch")
    with pytest.raises(DeviceGone, match="Another iPod is plugged in"):
        asyncio.run(_open(tmp_path / "b"))
    assert sim_ipod.opened == [] and main.main() == (OTHER, "Blue iPod touch")


def test_with_no_main_ipod_and_two_plugged_in_a_session_opens_neither(sim_ipod, tmp_path):
    sim_ipod.others = [OTHER]
    with pytest.raises(SyncError, match="More than one iPod"):
        asyncio.run(_open(tmp_path / "b"))
    assert sim_ipod.opened == [] and main.main() == ("", "")


def test_a_session_goes_on_when_settings_cant_keep_the_main_ipod(sim_ipod, tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(config, "save_settings", refuse)
    assert asyncio.run(_open(tmp_path / "b"))["DeviceName"] == sim_ipod.name


# ---- the window, the light check, covers and jobs ---------------------------------------------------------------
def test_the_window_shows_the_main_ipod_connected_and_counts_the_other(sim_ipod):
    main.adopt(sim_ipod.serial, "Blue iPod touch")
    sim_ipod.others = [OTHER]
    d = jobs.Manager().poll_device()
    assert d["connected"] is True and d["others"] == 1 and d["error"] is None and d["name"] == "Blue iPod touch"


def test_the_window_says_why_when_only_another_ipod_is_plugged_in(sim_ipod):
    main.adopt(OTHER, "Blue iPod touch")
    d = jobs.Manager().poll_device()
    assert d["connected"] is False and d["others"] == 1
    assert d["error"] == "Another iPod is plugged in. Pomona works only with Blue iPod touch for now."
    assert sim_ipod.opened == []


def test_the_light_check_leaves_another_ipod_alone(sim_ipod):
    main.adopt(OTHER, "G7")
    m = jobs.Manager()
    assert m.light_check() is False and sim_ipod.opened == [] and sim_ipod.afc_opened == 0


def test_covers_come_only_from_the_main_ipod(sim_ipod):
    main.adopt(OTHER, "G7")
    fetcher = library.ArtFetcher()
    try:
        with pytest.raises(RuntimeError, match="Another iPod is plugged in"):
            asyncio.run_coroutine_threadsafe(fetcher._connect(), fetcher.loop).result(5)
    finally:
        fetcher.loop.call_soon_threadsafe(fetcher.loop.stop)
    assert sim_ipod.opened == []


def test_a_job_waits_for_the_main_ipod_naming_it(sim_ipod, monkeypatch):
    main.adopt(OTHER, "Blue iPod touch")
    m = jobs.Manager()
    m.wait_for_device = True  # as in the app
    job = jobs.Job("refresh", "Read", {})
    m._register(job)
    calls = []

    def sleep(s):  # the main iPod comes back after one wait
        calls.append(s)
        main.forget()

    monkeypatch.setattr(manager_mod.time, "sleep", sleep)
    assert m._await_device(job) is True
    assert any("waiting: Blue iPod touch isn't plugged in" in line for line in job.log) and calls == [2]


def test_with_no_waiting_a_job_fails_saying_which_ipod(sim_ipod):
    main.adopt(OTHER, "Blue iPod touch")
    m = jobs.Manager()
    m.wait_for_device = False
    job = jobs.Job("refresh", "Read", {})
    m._register(job)
    with pytest.raises(SyncError, match=r"^Blue iPod touch isn't plugged in\.$"):
        m._await_device(job)


def test_two_ipods_and_no_main_one_hold_a_job_saying_so(sim_ipod):
    sim_ipod.others = [OTHER]
    m = jobs.Manager()
    assert m._device_ready() == (False, "more than one iPod is plugged in")
    m.wait_for_device = False
    job = jobs.Job("refresh", "Read", {})
    m._register(job)
    with pytest.raises(SyncError, match=r"^More than one iPod is plugged in\.$"):
        m._await_device(job)


def test_a_refresh_reads_the_main_ipod_with_another_plugged_in(sim_ipod):
    sim_ipod.add_album(tracks=["First Song"])
    main.adopt(sim_ipod.serial, sim_ipod.name)
    sim_ipod.others = [OTHER]
    j = jobs.Manager().run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "done", j.error
    assert set(sim_ipod.opened) == {sim_ipod.serial}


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
    js = req("/static/app.js")[2]
    assert "function mainLine" in js and 'main_device: "", main_device_name: ""' in js
