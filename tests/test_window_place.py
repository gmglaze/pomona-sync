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


def test_workspace_coordinates_both_ways():
    monitor, work = {"x": 0, "y": 0, "width": 1920, "height": 1080}, {"x": 48, "y": 0, "width": 1872, "height": 1080}
    r = {"x": 300, "y": 200, "width": 800, "height": 600}
    assert winplace.to_workspace(r, monitor, work) == {"x": 252, "y": 200, "width": 800, "height": 600}
    assert winplace.from_workspace(winplace.to_workspace(r, monitor, work), monitor, work) == r


@pytest.mark.parametrize(
    ("show", "flags", "maximized"),
    [(1, 0, False), (3, 0, True), (2, 2, True), (2, 0, False)],  # normal, maximized, minimized from either
)
def test_read_says_maximized_for_a_window_minimized_from_maximized(monkeypatch, show, flags, maximized):
    normal = {"x": 10, "y": 20, "width": 1320, "height": 860}
    monkeypatch.setattr(winplace, "_shown", lambda hwnd: {"show": show, "flags": flags, "normal": normal})
    assert winplace.read(42) == {**normal, "maximized": maximized}


GONE = {"x": 2880, "y": 100, "width": 1320, "height": 860}  # on the dock's monitor, right of the laptop's screen


@pytest.fixture
def moves(monkeypatch):
    """keep_on_screen against the laptop's screen alone (WORK), recording what it asks Windows to do."""
    done = []
    monkeypatch.setattr(winplace, "_monitor", lambda r, nearest=True: (WORK, WORK))
    monkeypatch.setattr(winplace, "_set_pos", lambda hwnd, r: done.append(("pos", hwnd, r)) or True)
    monkeypatch.setattr(winplace, "_set_normal", lambda hwnd, show, r: done.append(("normal", hwnd, show, r)) or True)

    def shown(show, normal=GONE, flags=0):
        monkeypatch.setattr(winplace, "_shown", lambda hwnd: {"show": show, "flags": flags, "normal": normal})

    return done, shown


def test_a_window_left_on_a_monitor_that_went_away_is_moved_back(moves):
    """1 Dec 2026: a laptop taken off its dock left the window on a monitor that was gone."""
    done, shown = moves
    shown(winplace.SW_SHOWNORMAL)
    assert winplace.keep_on_screen(42) is True
    assert done == [("pos", 42, spot(600, 100))]  # moved, not shrunk, not activated


def test_a_maximized_window_stays_maximized_and_a_minimized_one_stays_minimized(moves):
    done, shown = moves
    shown(winplace.SW_SHOWMAXIMIZED)
    assert winplace.keep_on_screen(42) is True
    shown(winplace.SW_SHOWMINIMIZED, flags=winplace.WPF_RESTORETOMAXIMIZED)
    assert winplace.keep_on_screen(42) is True
    back = spot(600, 100)  # its normal bounds
    assert done == [
        ("normal", 42, winplace.SW_SHOWMAXIMIZED, back),  # maximized again, on the laptop's screen
        ("normal", 42, winplace.SW_SHOWMINNOACTIVE, back),  # still minimized, not activated; restored there
    ]


def test_a_window_already_on_screen_or_unreadable_is_left_alone(moves, monkeypatch):
    done, shown = moves
    shown(winplace.SW_SHOWNORMAL, normal={"x": 300, "y": 90, "width": 1320, "height": 860})
    assert winplace.keep_on_screen(42) is False
    assert winplace.keep_on_screen(None) is False and winplace.keep_on_screen(0) is False
    monkeypatch.setattr(winplace, "_monitor", lambda r, nearest=True: None)
    shown(winplace.SW_SHOWNORMAL)
    assert winplace.keep_on_screen(42) is False  # no monitor found: where it is
    monkeypatch.setattr(winplace, "_shown", lambda hwnd: None)
    assert winplace.keep_on_screen(42) is False  # a window already gone
    assert done == []


def test_a_change_of_monitors_brings_the_window_back_once_it_settles():
    layouts = [(1, 2), (1, 2), (1,), (1,), (1,), (1, 2), (3,), (3,)]
    moved = []
    w = winplace.DisplayWatch(lambda: layouts.pop(0), lambda: moved.append(1))
    # once per change, one look after the monitors stop changing (the dock back, then a resolution change at once)
    assert [w.tick() for _ in range(8)] == [False, False, False, True, False, False, False, True]
    assert len(moved) == 2


def test_the_monitor_watch_carries_on_when_a_look_or_a_move_fails(caplog):
    def broken():
        raise OSError("no monitors")

    w = winplace.DisplayWatch(broken, lambda: None)
    assert [w.tick(), w.tick()] == [False, False]
    assert sum("monitors not read" in r.message for r in caplog.records) == 1  # said once, not every 2 seconds

    layouts = [(1, 2), (1,), (1,)]

    def fails():
        raise OSError("window gone")

    w = winplace.DisplayWatch(lambda: layouts.pop(0), fails)
    assert [w.tick(), w.tick(), w.tick()] == [False, False, True]
    assert any("not brought back on screen" in r.message for r in caplog.records)


def test_the_monitor_watch_runs_on_its_own_thread_until_stopped():
    import threading

    looks, changed = iter([(1, 2), (1,)]), threading.Event()
    w = winplace.DisplayWatch(lambda: next(looks, (1,)), changed.set, every=0.01).start()
    try:
        assert changed.wait(5)
    finally:
        w.stop.set()


def test_a_move_that_never_returns_doesnt_stop_the_watch(caplog):
    """2 Dec 2026: after its first move the watch saw no more changes. A Win32 call that blocks now costs that one
    move: the watch carries on, says so, and moves again once the call has returned."""
    import threading

    release, moves = threading.Event(), []
    layouts = [(1, 2), (1,), (1,), (1, 2), (1, 2), (3,), (3,), (3,)]

    def move():
        moves.append(1)
        release.wait(5)  # the first one blocks until released

    w = winplace.DisplayWatch(lambda: layouts.pop(0), move, slow=0.05)
    assert [w.tick() for _ in range(5)] == [False, False, True, False, False]  # the second change: not while busy
    assert any("hasn't returned after 0.05 s" in r.message for r in caplog.records)
    assert any("still being moved from before" in r.message for r in caplog.records)
    release.set()
    w.busy.join(5)
    assert [w.tick() for _ in range(3)] == [False, True, False] and len(moves) == 2


def test_every_few_looks_the_watch_checks_for_a_window_out_of_reach():
    checks, moved = [], []
    w = winplace.DisplayWatch(lambda: (1,), lambda: moved.append(1), on_check=lambda: checks.append(1), check_every=3)
    for _ in range(9):
        w.tick()
    assert len(checks) == 3 and moved == []


def test_a_look_that_fails_never_ends_the_watch(monkeypatch, caplog):
    import threading

    done = threading.Event()
    w = winplace.DisplayWatch(lambda: (1,), lambda: None, every=0.01)
    calls = []

    def tick():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        done.set()
        return False

    monkeypatch.setattr(w, "tick", tick)
    w.start()
    try:
        assert done.wait(5)
    finally:
        w.stop.set()
    assert any("the watch carries on" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "where, out",
    [
        ({"x": 300, "y": 90, "width": 1320, "height": 860}, False),  # on the screen
        ({"x": -1200, "y": 90, "width": 1320, "height": 860}, False),  # half off the left: its title bar in reach
        ({"x": -2960, "y": 100, "width": 2744, "height": 1700}, True),  # on a monitor that went away
        ({"x": 300, "y": 1170, "width": 1320, "height": 860}, True),  # below the bottom edge
        ({"x": 300, "y": -40, "width": 1320, "height": 860}, True),  # its title bar above the top
        ({"x": 1880, "y": 90, "width": 1320, "height": 860}, True),  # only 40 px of its title bar in reach
    ],
)
def test_a_window_is_lost_when_its_title_bar_is_out_of_reach(where, out):
    works = ((0, 0, 1920, 1160),)
    assert winplace.lost(where, works) is out
    assert winplace.lost(where, ()) is False  # no monitors read: never called lost


def test_the_regular_look_moves_only_a_lost_window_shown_as_it_is(moves, monkeypatch):
    done, shown = moves
    monkeypatch.setattr(winplace, "layout", lambda: ((0, 0, 1920, 1160),))
    shown(winplace.SW_SHOWNORMAL, normal={"x": -1200, "y": 90, "width": 1320, "height": 860})  # half off: in reach
    assert winplace.keep_on_screen(42, lost_only=True) is False
    shown(winplace.SW_SHOWMAXIMIZED)  # maximized: Windows shows it on a monitor anyway
    assert winplace.keep_on_screen(42, lost_only=True) is False
    shown(winplace.SW_SHOWNORMAL)  # GONE: beyond every monitor
    assert winplace.keep_on_screen(42, lost_only=True) is True
    assert done == [("pos", 42, spot(600, 100))]


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows the calls are real (the test below)")
def test_off_windows_the_win32_calls_do_nothing():
    assert winplace.read(42) is None and winplace._monitor(spot(0, 0)) is None
    assert winplace.settle(42, spot(0, 0)) is False and winplace.wanted() is None
    assert winplace.layout() == () and winplace.keep_on_screen(42) is False
    assert winplace._set_pos(42, spot(0, 0)) is False and winplace._set_normal(42, 1, spot(0, 0)) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_on_windows_a_monitor_is_found_and_a_missing_window_reads_as_none():
    for nearest in (True, False):
        mon, work = winplace._monitor(spot(-99999, 99999), nearest=nearest)
        assert work["width"] > 0 and work["height"] > 0
        assert mon["x"] <= work["x"] and work["x"] + work["width"] <= mon["x"] + mon["width"]
    assert winplace.read(0) is None and winplace.settle(0, spot(0, 0)) is False
    winplace.remember(0)
    assert winplace.load() is None
    found = winplace.layout()
    assert found and all(len(m) == 4 and m[2] > 0 and m[3] > 0 for m in found)
    assert winplace.keep_on_screen(0) is False and winplace._set_normal(0, 1, spot(0, 0)) is False
