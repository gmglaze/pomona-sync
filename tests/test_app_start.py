"""Start the desktop window code with a stand-in for pywebview, so a broken start-up (such as a missing function)
fails here rather than on someone's PC. Also: how the window gets the API token (in the URL fragment, never in a
page or the log), and that a path dropped on the window or handed over by a second launch may be used this run."""

import json
import logging
import sys
import time
import types
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from pomona import app as appmod
from pomona import config


class _Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, h):
        self.handlers.append(h)
        return self

    def wait(self, timeout=None):
        return True


class _Element:
    def __init__(self):
        self.events = types.SimpleNamespace(drop=_Event())


class _Window:
    def __init__(self, title, url, **kw):
        self.title, self.url, self.js = title, url, []
        self.events = types.SimpleNamespace(
            before_show=_Event(), closing=_Event(), shown=_Event(), loaded=_Event(), restored=_Event()
        )
        self.native = types.SimpleNamespace()
        self.drop_target = _Element()
        self.dom = types.SimpleNamespace(get_element=lambda sel: self.drop_target)

    def evaluate_js(self, js):
        self.js.append(js)
        return None

    def create_confirmation_dialog(self, title, message):  # asked when a device job is still running at close
        self.asked = (title, message)
        return True


@pytest.fixture
def desktop(monkeypatch):
    """Run app.run() against the stand-in pywebview; returns what it started (window, app) once it 'closed'."""
    started = {}
    fake = types.ModuleType("webview")
    fake_dom = types.ModuleType("webview.dom")
    fake_dom.DOMEventHandler = lambda cb, *a, **k: cb

    def create_window(title, url, **kw):
        started["window"] = _Window(title, url, **kw)
        return started["window"]

    def start(func, window, **kw):
        started["dpi_aware"] = True  # pywebview's Windows code calls SetProcessDPIAware as start begins
        for h in window.events.before_show.handlers:
            h(window)
        func(window)  # what pywebview does once the window exists
        for h in window.events.shown.handlers:
            h()
        started["closing_ok"] = all(h() for h in window.events.closing.handlers)

    fake.create_window, fake.start, fake.dom = create_window, start, fake_dom
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setitem(sys.modules, "webview.dom", fake_dom)
    monkeypatch.setattr(appmod, "_running_instance", lambda: None)

    class Recorded(appmod.App):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            started["app"] = self

    monkeypatch.setattr(appmod, "App", Recorded)
    exits = []
    monkeypatch.setattr(appmod.os, "_exit", exits.append)
    started["exits"] = exits
    yield started
    watch = getattr(started.get("app"), "display_watch", None)
    if watch is not None:  # the run's monitor watch (a daemon thread) stops with the test
        watch.stop.set()


def test_window_starts_and_closes(desktop):
    appmod.run([], fake=True, port=0)
    assert desktop["window"].title == "Pomona" and desktop["closing_ok"] and desktop["exits"] == [0]


def test_the_window_gets_the_token_in_the_url_fragment_only(desktop):
    appmod.run([], fake=True, port=0)
    app, info = desktop["app"], json.loads((config.DATA / "app.port").read_text())
    assert desktop["window"].url == f"http://127.0.0.1:{info['port']}/#t={app.token}"
    logs = [h.baseFilename for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
    assert logs and all(app.token not in Path(f).read_text(encoding="utf-8") for f in logs), (
        "the token must not be logged"
    )


def test_the_browser_fallback_gets_the_token_in_the_url_fragment(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)  # no pywebview: the Edge (or browser) window instead
    monkeypatch.setattr(appmod, "_running_instance", lambda: None)
    opened = []
    monkeypatch.setattr(appmod, "_fallback", opened.append)
    appmod.run([], fake=True, port=0)
    info = json.loads((config.DATA / "app.port").read_text())
    assert opened == [f"http://127.0.0.1:{info['port']}/#t={info['token']}"]


def test_a_drop_on_the_window_is_handed_to_the_page_and_allowed(desktop, tmp_path):
    folder, song = tmp_path / "Elsewhere" / "Album Two", tmp_path / "Other" / "01 Intro.mp3"
    appmod.run([], fake=True, port=0)
    app, w = desktop["app"], desktop["window"]
    assert not app.allowed(str(folder)) and not app.allowed(str(song))
    [on_drop] = w.drop_target.events.drop.handlers
    on_drop(
        {
            "dataTransfer": {
                "files": [{"pywebviewFullPath": str(folder)}, {"pywebviewFullPath": str(song)}, {"name": "x"}]
            }
        }
    )
    assert app.allowed(str(folder)) and app.allowed(str(folder / "01 Intro.mp3")) and app.allowed(str(song))
    assert not app.allowed(str(song.parent / "02 Other.mp3"))
    assert w.js[-1] == f"window.pomonaDropped && window.pomonaDropped({json.dumps([str(folder), str(song)])})"


def test_paths_given_at_start_up_are_allowed_and_shown(desktop, tmp_path):
    folder = tmp_path / "Elsewhere" / "Album Two"
    appmod.run([str(folder)], fake=True, port=0)
    app = desktop["app"]
    assert app.allowed(str(folder)) and app.status()["pending_paths"] == [str(folder)]


def test_a_relative_path_at_start_up_is_made_absolute(desktop, tmp_path, monkeypatch):
    (tmp_path / "Album Two").mkdir()
    monkeypatch.chdir(tmp_path)
    appmod.run(["Album Two"], fake=True, port=0)
    app = desktop["app"]
    assert app.status()["pending_paths"] == [str(tmp_path / "Album Two")] and app.allowed(str(tmp_path / "Album Two"))


def test_a_second_launch_hands_its_paths_to_the_running_window(api, monkeypatch, tmp_path):
    app, port, _req = api
    folder = tmp_path / "Elsewhere" / "Album Two"
    monkeypatch.setattr(appmod, "_running_instance", lambda: {"port": port, "token": app.token})
    monkeypatch.setattr(appmod, "_setup_logging", lambda: None)
    appmod.run([str(folder)], fake=True)
    assert app.allowed(str(folder)) and app.status()["pending_paths"] == [str(folder)]


def test_the_window_opens_where_it_was_left_and_saves_where_it_is_at_close(desktop, monkeypatch):
    """Seen on 28 Nov: centred by Windows each start, the window opened lower each restart until its bottom was off
    the screen. Where it was left is put back before it shows, checked once shown, and saved again as it closes."""
    from pomona import winplace

    left = {"x": 140, "y": 60, "width": 1320, "height": 860, "maximized": False}
    placed, settled, asked = [], [], []

    def wanted():  # 29 Nov: asked before start, the work area came back in scaled pixels and squeezed the window
        asked.append(desktop.get("dpi_aware", False))
        return left

    monkeypatch.setattr(winplace, "wanted", wanted)
    monkeypatch.setattr(winplace, "place", lambda native, p: placed.append(p))
    monkeypatch.setattr(winplace, "settle", lambda hwnd, p: settled.append((hwnd, p)))
    monkeypatch.setattr(appmod, "_wait_for_own_window", lambda title: 4242)
    moved = {**left, "x": 600}
    monkeypatch.setattr(winplace, "read", lambda hwnd: moved if hwnd == 4242 else None)
    appmod.run([], fake=True, port=0)
    assert asked == [True] and placed == [left] and settled == [(4242, left)]
    assert desktop["closing_ok"] and winplace.load() == moved


def test_a_failure_to_place_the_window_never_stops_it_opening(desktop, monkeypatch, caplog):
    from pomona import winplace

    monkeypatch.setattr(winplace, "wanted", lambda: {"x": 0, "y": 0, "width": 1, "height": 1, "maximized": True})

    def broken(*a):
        raise RuntimeError("no WinForms here")

    monkeypatch.setattr(winplace, "place", broken)
    monkeypatch.setattr(winplace, "settle", broken)
    monkeypatch.setattr(appmod, "_wait_for_own_window", lambda title: 7)
    with caplog.at_level(logging.WARNING, logger="pomona.app"):
        appmod.run([], fake=True, port=0)
    assert desktop["closing_ok"] and desktop["exits"] == [0]
    assert any("not placed" in r.message for r in caplog.records)
    assert any("not checked" in r.message for r in caplog.records)


def test_once_shown_a_change_of_monitors_brings_the_window_back_on_screen(desktop, monkeypatch):
    """1 Dec 2026: a laptop taken off its dock left the window on a monitor that was gone.
    Once the window is shown one monitor watch starts, and a change brings the window back by its handle."""
    from pomona import winplace

    started, kept = [], []

    class Watch:
        def __init__(self, layout, on_change, every=2.0, on_check=None):
            self.layout, self.on_change, self.stop = layout, on_change, types.SimpleNamespace(set=lambda: None)
            self.on_check = on_check

        def start(self):
            started.append(self)
            return self

    monkeypatch.setattr(winplace, "DisplayWatch", Watch)
    monkeypatch.setattr(
        winplace, "keep_on_screen", lambda hwnd, lost_only=False: kept.append((hwnd, lost_only)) or True
    )
    monkeypatch.setattr(appmod, "_own_window", lambda title: 4242)
    appmod.run([], fake=True, port=0)
    [watch] = started
    app = desktop["app"]
    assert watch.layout is winplace.layout and app.display_watch is watch
    appmod._display_watcher(app)()  # shown again: still the one watch
    assert started == [watch]
    watch.on_change()  # no handle was found as it was shown (off Windows here): looked for now
    app.hwnd = 77
    watch.on_change()  # the handle found once shown
    watch.on_check()  # every 30 s: brought back only if it can't be reached
    assert kept == [(4242, False), (77, False), (77, True)]
    [restored] = desktop["window"].events.restored.handlers
    restored()  # restored from the taskbar: checked on a thread of its own
    for _ in range(100):
        if len(kept) == 4:
            break
        time.sleep(0.01)
    assert kept[3] == (77, False)
