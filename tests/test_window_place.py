"""Where the window reopens (pomona/winplace.py): fitted wholly into a monitor's work area, read back from the data
folder only when it makes sense, and the Win32 calls doing nothing off Windows. Seen on 28 Nov: centred by Windows on
every start, the window opened a little lower each restart until its update button was off the screen."""

import json
import sys

import pytest

from pomona import config, winplace

WORK = {"x": 0, "y": 0, "width": 1920, "height": 1040}  # a 1080p screen less a 40 px taskbar


def spot(x, y, w=1320, h=860, maximized=False):
    return {"x": x, "y": y, "width": w, "height": h, "maximized": maximized}


@pytest.mark.parametrize(
    ("given", "fitted"),
    [
        (spot(300, 90), spot(300, 90)),  # on screen: left as it is
        (spot(300, 400), spot(300, 180)),  # its bottom below the taskbar: moved up until it shows
        (spot(1000, 90), spot(600, 90)),  # off the right edge: moved left
        (spot(-500, -60), spot(0, 0)),  # off the top left
        (spot(10, 10, 2400, 1300, True), spot(0, 0, 1920, 1040, True)),  # bigger than the screen: shrunk to fit
    ],
)
def test_fit_puts_the_whole_window_inside_the_work_area(given, fitted):
    assert winplace.fit(given, WORK) == fitted


def test_fit_on_a_second_monitor_left_of_the_main_one():
    left = {"x": -2560, "y": 0, "width": 2560, "height": 1400}
    assert winplace.fit(spot(-200, 700), left) == spot(-1320, 540)


def test_workspace_coordinates_are_shifted_by_a_taskbar_at_the_top():
    monitor, work = {"x": 0, "y": 0, "width": 1920, "height": 1080}, {"x": 0, "y": 48, "width": 1920, "height": 1032}
    r = {"x": 100, "y": 10, "width": 1320, "height": 860}
    assert winplace.from_workspace(r, monitor, work) == {"x": 100, "y": 58, "width": 1320, "height": 860}
    assert winplace.from_workspace(r, monitor, monitor) == r  # taskbar at the bottom: the same numbers


def test_saved_placement_round_trips_and_a_bad_one_is_ignored():
    assert winplace.load() is None
    winplace.save(spot(-1800, 120, maximized=True))
    assert winplace.load() == spot(-1800, 120, maximized=True)
    f = config.DATA / winplace.FILE
    for bad in ("{not json", json.dumps({"x": 1}), json.dumps({"x": 1, "y": 2, "width": 0, "height": 5}), "[]"):
        f.write_text(bad, encoding="utf-8")
        assert winplace.load() is None


def test_wanted_fits_the_saved_placement_into_its_monitor(monkeypatch):
    monkeypatch.setattr(winplace, "_monitor", lambda r, nearest=True: (WORK, WORK))
    assert winplace.wanted() is None  # nothing saved yet: Windows centres it
    winplace.save(spot(300, 400))
    assert winplace.wanted() == spot(300, 180)
    monkeypatch.setattr(winplace, "_monitor", lambda r, nearest=True: None)
    assert winplace.wanted() is None


def test_remember_saves_what_windows_reports_and_nothing_without_a_window(monkeypatch):
    winplace.remember(None)
    monkeypatch.setattr(winplace, "read", lambda hwnd: None)
    winplace.remember(42)  # a window already gone
    assert winplace.load() is None
    monkeypatch.setattr(winplace, "read", lambda hwnd: spot(250, 60))
    winplace.remember(42)
    assert winplace.load() == spot(250, 60)


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows the calls are real (the test below)")
def test_off_windows_the_win32_calls_do_nothing():
    assert winplace.read(42) is None and winplace._monitor(spot(0, 0)) is None
    assert winplace.settle(42, spot(0, 0)) is False and winplace.wanted() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_on_windows_a_monitor_is_found_and_a_missing_window_reads_as_none():
    for nearest in (True, False):
        mon, work = winplace._monitor(spot(-99999, 99999), nearest=nearest)
        assert work["width"] > 0 and work["height"] > 0
        assert mon["x"] <= work["x"] and work["x"] + work["width"] <= mon["x"] + mon["width"]
    assert winplace.read(0) is None and winplace.settle(0, spot(0, 0)) is False
    winplace.remember(0)
    assert winplace.load() is None
