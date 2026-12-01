"""Wi-Fi as a second way to reach the main iPod (devices/main.reachable): with Settings' wifi_sync on and the cable
out, the main iPod is used over Wi-Fi (Apple's device service lists it with the connection type "Network"); with the
cable in, USB, always. Another iPod on the network is never reached. The watcher reads the library when the iPod
connects, and when it comes back after this run has read it, only if it changed."""

import asyncio

import pytest

from pomona import config, jobs
from pomona.devices import main
from pomona.devices.session import Ipod
from sim import album_folder
from sim.device import MuxDevice

OTHER = "00008030-0011AABB22CC33DD"


@pytest.fixture
def on_wifi(sim_ipod):
    """The simulated iPod as the main iPod, allowing Wi-Fi sync, on the PC's network, with Settings' wifi_sync on."""
    main.adopt(sim_ipod.serial, sim_ipod.name)
    sim_ipod.wifi_sync = True
    config.save_settings({"wifi_sync": True})
    return sim_ipod


def _listed(*pairs):
    return [MuxDevice(s, kind) for s, kind in pairs]


# ---- which listed devices may be used ---------------------------------------------------------------------------
def test_only_usb_when_wifi_sync_is_off():
    main.adopt("A", "G7")
    devs = _listed(("A", "Network"), ("B", "USB"))
    assert [d.serial for d in main.reachable(devs, wifi=False)] == ["B"]
    assert [d.serial for d in main.reachable(devs)] == ["B"]  # Settings' default: off


def test_the_main_ipod_over_wifi_when_it_isnt_plugged_in():
    main.adopt("A", "G7")
    got = main.reachable(_listed(("A", "Network"), ("B", "USB")), wifi=True)
    assert [(d.serial, main.via(d)) for d in got] == [("B", "USB"), ("A", "Wi-Fi")]


def test_usb_wins_when_the_cable_is_in_too():
    main.adopt("A", "G7")
    got = main.reachable(_listed(("A", "Network"), ("A", "USB")), wifi=True)
    assert [(d.serial, main.via(d)) for d in got] == [("A", "USB")]


def test_another_ipod_on_the_network_is_never_reached():
    main.adopt("A", "G7")
    assert main.reachable(_listed(("B", "Network")), wifi=True) == []


def test_without_a_main_ipod_wifi_reaches_nothing():
    assert main.reachable(_listed(("A", "Network")), wifi=True) == []  # a new main iPod is one plugged in


def test_settings_keep_wifi_sync_a_switch():
    with pytest.raises(ValueError, match="wifi_sync"):
        config.save_settings({"wifi_sync": "yes"})


# ---- sessions and jobs over Wi-Fi -------------------------------------------------------------------------------
def test_with_the_cable_out_a_refresh_reads_the_ipod_over_wifi(on_wifi):
    on_wifi.add_album(tracks=["First Song"])
    on_wifi.unplug()
    m = jobs.Manager()
    d = m.poll_device()
    assert (d["connected"], d["via"]) == (True, "Wi-Fi")
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert set(on_wifi.via) == {"Network"} and any("over Wi-Fi: anchor" in line for line in j.log)
    assert m.stamps[on_wifi.serial]


def test_a_send_over_wifi_lands_like_one_over_usb(on_wifi, tmp_path):
    on_wifi.unplug()
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert [t["title"] for t in on_wifi.tracks("Album One")] == ["First Song", "Second Song"]
    assert set(on_wifi.via) == {"Network"}


def test_with_the_cable_in_everything_uses_usb(on_wifi):
    m = jobs.Manager()
    assert m.poll_device()["via"] == "USB"
    assert m.run_now(jobs.Job("refresh", "Read", {})).state == "done"
    assert set(on_wifi.via) == {"USB"}


def test_with_wifi_sync_off_in_settings_the_ipod_on_wifi_isnt_connected(on_wifi):
    config.save_settings({"wifi_sync": False})
    on_wifi.unplug()
    d = jobs.Manager().poll_device()
    assert (d["connected"], d["via"]) == (False, None) and on_wifi.opened == []


def test_off_the_network_and_unplugged_is_not_connected(on_wifi):
    on_wifi.unplug()
    on_wifi.on_wifi = False
    assert jobs.Manager().poll_device()["connected"] is False


def test_another_ipod_plugged_in_while_the_main_one_is_on_wifi_is_left_alone(on_wifi):
    on_wifi.unplug()
    on_wifi.others = [OTHER]
    m = jobs.Manager()
    d = m.poll_device()
    assert (d["connected"], d["via"], d["count"]) == (True, "Wi-Fi", 2)
    assert m.run_now(jobs.Job("refresh", "Read", {})).state == "done"
    assert OTHER not in on_wifi.opened


def test_the_session_says_how_it_is_connected(on_wifi, tmp_path):
    async def open_():
        async with Ipod(tmp_path / "b", lambda *_: None) as ip:
            return ip.via, ip.serial

    assert asyncio.run(open_()) == ("USB", on_wifi.serial)
    on_wifi.unplug()
    assert asyncio.run(open_()) == ("Wi-Fi", on_wifi.serial)


def test_the_wifi_check_over_a_wifi_session(on_wifi):
    on_wifi.unplug()
    j = jobs.Manager().run_now(jobs.Job("wifi", "Check Wi-Fi sync", {}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert j.result["wifi"]["via"] == "Wi-Fi" and "this session is over Wi-Fi" in j.log[-1]
    assert on_wifi.via == ["Network"]  # no second connection


def test_the_wifi_check_wont_turn_wifi_sync_off_over_wifi(on_wifi):
    on_wifi.unplug()
    j = jobs.Manager().run_now(jobs.Job("wifi", "Check Wi-Fi sync", {"turn": "off"}))
    assert j.state == "failed" and "plug the iPod in to turn Wi-Fi sync off" in j.error and on_wifi.wifi_sync


def test_the_light_check_over_wifi_uses_the_network(on_wifi):
    on_wifi.unplug()
    m = jobs.Manager()
    m.run_now(jobs.Job("refresh", "Read", {}))
    on_wifi.via.clear()
    assert m.light_check() is False and on_wifi.via == ["Network"]


# ---- the watcher ------------------------------------------------------------------------------------------------
def _watch(m, state=None):
    state = state or {"was": set(), "last_check": {}}
    m.watch_step(state)
    return state


def test_the_first_connection_reads_the_library(on_wifi, monkeypatch):
    m = jobs.Manager()
    queued = []
    monkeypatch.setattr(m, "submit", lambda j: queued.append(j.kind))
    st = _watch(m)
    assert queued == ["refresh"] and st["was"] == {on_wifi.serial}


def test_coming_back_unchanged_reads_nothing_and_changed_reads_again(on_wifi, monkeypatch):
    on_wifi.add_album(tracks=["First Song"])
    m = jobs.Manager()
    assert m.run_now(jobs.Job("refresh", "Read", {})).state == "done"
    queued = []
    monkeypatch.setattr(m, "submit", lambda j: queued.append(j.title))
    on_wifi.plugged, on_wifi.on_wifi = False, False  # gone: asleep, off the network
    st = _watch(m, {"was": {on_wifi.serial}, "last_check": {}})
    assert st["was"] == set()
    on_wifi.on_wifi = True  # back over Wi-Fi, nothing changed
    _watch(m, st)
    assert queued == [] and st["was"] == {on_wifi.serial}
    on_wifi.on_wifi = False
    _watch(m, st)
    on_wifi.play(on_wifi.tracks()[0]["sync_id"])  # played on the iPod while away
    on_wifi.on_wifi = True
    _watch(m, st)
    assert queued == [f"Read {on_wifi.name}'s library (it changed)"]


def test_a_new_main_ipod_is_read_even_if_its_stamp_matched(on_wifi, monkeypatch):
    m = jobs.Manager()
    m.run_now(jobs.Job("refresh", "Read", {}))
    m.stamps = {"SOME-OTHER-IPOD": m.stamps.pop(on_wifi.serial)}  # only another iPod's stamp is known
    queued = []
    monkeypatch.setattr(m, "submit", lambda j: queued.append((j.kind, j.udid)))
    assert m.light_check() is True and queued == [("refresh", on_wifi.serial)]


def test_the_watcher_waits_while_a_job_holds_the_ipod(on_wifi, monkeypatch):
    m = jobs.Manager()
    polled = []
    monkeypatch.setattr(m, "poll_devices", lambda: polled.append(1))
    with m.busy:
        st = _watch(m)
    assert polled == [] and st["was"] == set()


def test_the_light_check_runs_every_few_minutes_while_connected(on_wifi, monkeypatch):
    m = jobs.Manager()
    checks = []
    monkeypatch.setattr(m, "light_check", lambda udid=None: checks.append(1))
    config.save_settings({"auto_refresh_minutes": 1})
    st = _watch(m, {"was": {on_wifi.serial}, "last_check": {}})
    assert checks == [1] and st["last_check"][on_wifi.serial] > 0
    _watch(m, st)
    assert checks == [1]  # not again within the minute


# ---- the window -------------------------------------------------------------------------------------------------
def test_the_window_says_how_the_ipod_is_connected_and_settings_offer_the_switch(api):
    js, settings = api[2]("/static/app.js")[2], api[2]("/static/settings.js")[2]
    assert "Connected over Wi-Fi" in js and 'id="s-wifi"' in settings and "wifi_sync: e.target.checked" in settings


# ---- short answers (seen 30 Nov 2026 over Wi-Fi on iOS 12: a 4 MB database file read back as 3.3 MB) -------------
def test_reads_that_come_back_short_are_asked_again_until_whole(tmp_path):
    from pomona.core import afcread
    from sim.afc import PieceReads

    data = bytes(range(256)) * 40_000  # about 10 MB: several pieces

    class Short(PieceReads):
        async def get_file_contents(self, p):
            return data

        async def stat(self, p):
            return {"st_size": str(len(data))}

        async def fread(self, handle, sz):  # never more than 300 kB an answer
            return await super().fread(handle, min(sz, 300_000))

    assert asyncio.run(afcread.read_file(Short(), "x")) == data


def test_a_send_over_wifi_with_short_answers_lands_whole(on_wifi, tmp_path):
    on_wifi.add_album(tracks=["First Song"])
    on_wifi.unplug()
    on_wifi.short_reads = 4096  # every read answered a piece at a time
    m = jobs.Manager()
    assert m.run_now(jobs.Job("refresh", "Read", {})).verdict == "PASS"
    src = album_folder(tmp_path / "Album Two", ["Other Song", "Last Song"], album="Album Two")
    j = m.run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert [t["title"] for t in on_wifi.tracks("Album Two")] == ["Other Song", "Last Song"]


def test_the_window_says_syncing_over_wifi(api):
    js = api[2]("/static/app.js")[2]
    assert "Syncing over Wi-Fi: keep the iPod on this network" in js and "Nothing syncing" in js


# ---- an iPod on Wi-Fi dropping off as a session opens ---------------------------------------------------------------
def test_a_connection_lost_while_the_session_reads_waits_for_the_ipod(on_wifi, monkeypatch):
    from pymobiledevice3.exceptions import ConnectionTerminatedError

    from pomona.core import ipodsession

    on_wifi.unplug()
    real, calls = ipodsession.pull, []

    async def flaky(afc, d):  # the first read is cut off, as the iPod goes to sleep
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionTerminatedError()
        return await real(afc, d)

    monkeypatch.setattr(ipodsession, "pull", flaky)
    m = jobs.Manager()
    m.RETRY_PAUSE = 0
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert any("could not be reached as the job started" in line for line in j.log) and len(calls) == 2


def test_an_error_of_this_pcs_own_disk_still_stops_the_job(on_wifi, monkeypatch):
    from pomona.core import ipodsession

    async def full(afc, d):
        raise PermissionError("the backup folder is read-only")

    monkeypatch.setattr(ipodsession, "pull", full)
    j = jobs.Manager().run_now(jobs.Job("refresh", "Read", {}))
    assert j.state == "failed" and "PermissionError" in j.error


def test_the_window_leaves_an_ipod_that_went_away_for_one_connected(on_wifi):
    from pomona.devices import registry

    other = "00008030-0011AABB22CC33DD"
    registry.seen(other, "Second iPod")
    m = jobs.Manager()
    m.show(other, by_owner=False)  # shown, not connected, not chosen just now
    st = {"was": {on_wifi.serial}, "last_check": {}}
    m.watch_step(st)
    assert m.shown == on_wifi.serial
    m.show(other)  # the owner picks it on purpose to look at its library: it stays
    m.watch_step(st)
    assert m.shown == other
