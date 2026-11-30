"""The Wi-Fi check (pomona/devices/wifi.py, jobs/kinds/wifi.py): read iTunes' "Sync with this iPod over Wi-Fi" on the
main iPod, switch it when asked, and with it on, find the iPod over the network, open it there and time one read
against the same read over USB. Pomona's own sessions keep to USB whatever the setting is."""

import asyncio

import pytest

from pomona import inbox, jobs, server
from pomona.devices import wifi
from sim.device import MuxDevice


def _run(params):
    return jobs.Manager().run_now(jobs.Job("wifi", "Check Wi-Fi sync", params))


# ---- params -----------------------------------------------------------------------------------------------------
def test_params_default_to_looking_and_a_minute():
    assert wifi.params({}) == (None, 60)
    assert wifi.params({"turn": "on", "wait": 0}) == ("on", 0)
    assert wifi.params({"turn": "off", "wait": wifi.MAX_WAIT}) == ("off", wifi.MAX_WAIT)


@pytest.mark.parametrize(
    "body", [{"turn": "yes"}, {"turn": True}, {"wait": -1}, {"wait": 121}, {"wait": "5"}, {"wait": True}]
)
def test_params_refuse_anything_else(body):
    with pytest.raises(ValueError):
        wifi.params(body)


def test_a_bad_request_fails_the_job_before_the_ipod_is_opened(sim_ipod):
    j = _run({"turn": "maybe"})
    assert j.state == "failed" and "turn must be on, off or left out" in j.error and sim_ipod.opened == []


# ---- waiting for the iPod to show up over Wi-Fi ----------------------------------------------------------------
def _points(lists):
    async def list_devices():
        return lists.pop(0) if lists else []

    return wifi.Points(list_devices, None, None)


def test_wait_listed_says_how_long_the_ipod_took_to_show_up():
    now = [0.0]

    async def sleep(s):
        now[0] += s

    lists = [[MuxDevice("A")], [MuxDevice("A"), MuxDevice("B", "Network")], [MuxDevice("A", "Network")]]
    got = asyncio.run(wifi.wait_listed("A", 30, _points(lists), sleep, lambda: now[0]))
    assert got == 4.0  # two waits of 2 s; another iPod on the network doesn't count


def test_wait_listed_gives_up_after_the_wait():
    now = [0.0]

    async def sleep(s):
        now[0] += s

    assert asyncio.run(wifi.wait_listed("A", 5, _points([]), sleep, lambda: now[0])) is None
    assert now[0] == 6.0


# ---- the job on the simulated iPod ------------------------------------------------------------------------------
def test_looking_only_reads_the_setting_and_touches_nothing(sim_ipod):
    j = _run({})
    assert j.state == "done" and j.verdict == "PASS", j.error
    found = j.result["wifi"]
    assert (found["before"], found["now"]) == (False, False) and sim_ipod.wifi_sync is False
    assert found["session_read"]["bytes"] > 0 and "Network" not in sim_ipod.via
    assert "Wi-Fi sync is off on the iPod" in j.log[-1]


def test_turning_it_on_reaches_the_ipod_over_wifi_and_times_a_read(sim_ipod, monkeypatch):
    opened = []
    real = sim_ipod.create_using_usbmux

    async def create(*a, **k):
        ld = await real(*a, **k)
        opened.append((k.get("connection_type"), ld))
        return ld

    monkeypatch.setattr("pymobiledevice3.lockdown.create_using_usbmux", create)
    j = _run({"turn": "on", "wait": 0})
    assert j.state == "done" and j.verdict == "PASS", j.error
    found = j.result["wifi"]
    assert (found["before"], found["now"], found["waited"]) == (False, True, 0.0) and sim_ipod.wifi_sync is True
    assert found["wifi"]["name"] == sim_ipod.name and found["wifi"]["read"]["bytes"] == found["session_read"]["bytes"]
    assert [via for via, _ in opened] == ["USB", "Network"] and all(ld.closed for _, ld in opened[1:])
    assert any("Wi-Fi sync turned on on the iPod" in line for line in j.log)
    assert "Wi-Fi sync is on (turned on now); reached over Wi-Fi in" in j.log[-1] and "MB/s over USB" in j.log[-1]


def test_on_but_not_on_the_same_network_is_a_check(sim_ipod):
    sim_ipod.wifi_sync, sim_ipod.on_wifi = True, False
    j = _run({"wait": 0})
    assert j.state == "done" and j.verdict == "CHECK", j.error
    assert j.result["wifi"]["waited"] is None and "wifi" not in j.result["wifi"]
    assert any("must be on the same network" in line for line in j.log)
    assert j.log[-1].endswith("Wi-Fi sync is on, but the iPod wasn't reached over Wi-Fi")


def test_listed_but_refused_over_wifi_says_why(sim_ipod):
    sim_ipod.wifi_sync, sim_ipod.wifi_fails = True, ConnectionRefusedError("the pairing was refused")
    j = _run({"wait": 0})
    assert j.verdict == "CHECK" and j.result["wifi"]["error"] == "ConnectionRefusedError: the pairing was refused"
    assert "listed over Wi-Fi but couldn't be opened" in j.log[-1]


def test_turning_it_off(sim_ipod):
    sim_ipod.wifi_sync = True
    j = _run({"turn": "off"})
    assert j.verdict == "PASS" and sim_ipod.wifi_sync is False and "Network" not in sim_ipod.via
    assert j.log[-1].endswith("Wi-Fi sync is off on the iPod (turned off now)")


def test_asking_for_what_it_already_is_changes_nothing(sim_ipod):
    sim_ipod.wifi_sync = True
    j = _run({"turn": "on", "wait": 0})
    assert j.verdict == "PASS" and not any("turned" in line for line in j.log)


def test_the_demo_mode_checks_its_simulated_ipod():
    m = jobs.Manager(fake_device=True)
    j = m.run_now(jobs.Job("wifi", "Check Wi-Fi sync", {"turn": "on", "wait": 0}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert j.result["wifi"]["wifi"]["read"]["bytes"] > 0


# ---- Pomona's sessions stay on USB ------------------------------------------------------------------------------
def test_with_wifi_sync_on_every_session_and_check_uses_usb(sim_ipod):
    sim_ipod.wifi_sync = True
    m = jobs.Manager()
    assert m.poll_device()["connected"] is True
    assert m.run_now(jobs.Job("refresh", "Read", {})).state == "done"
    m.light_check()
    assert sim_ipod.via and set(sim_ipod.via) == {"USB"}


def test_unplugged_but_on_wifi_is_not_connected_yet(sim_ipod):
    sim_ipod.wifi_sync, sim_ipod.plugged = True, False
    assert jobs.Manager().poll_device()["connected"] is False


# ---- where it can be asked for ----------------------------------------------------------------------------------
def test_the_api_and_the_inbox_offer_it_with_a_title_saying_what_it_does(api):
    app = api[0]
    assert "wifi" in server.API_JOB_KINDS and "wifi" in inbox.JOB_KINDS and "wifi" in jobs.DEVICE_KINDS
    assert (
        app.submit("wifi", {"turn": "on"}, source="automation")["title"] == "Turn Wi-Fi sync on and try it (automation)"
    )
    assert app.submit("wifi", {})["title"] == "Check Wi-Fi sync"
