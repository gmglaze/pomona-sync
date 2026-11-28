"""Start the desktop window code with a stand-in for pywebview, so a broken start-up (such as a missing function)
fails here rather than on someone's PC. Also: how the window gets the API token (in the URL fragment, never in a
page or the log)."""
import json, logging, sys, types
from logging.handlers import RotatingFileHandler

import pytest

from pomona import app as appmod
from pomona import config


class _Event:
    def __init__(self): self.handlers = []
    def __iadd__(self, h): self.handlers.append(h); return self
    def wait(self, timeout=None): return True


class _Element:
    def __init__(self): self.events = types.SimpleNamespace(drop=_Event())


class _Window:
    def __init__(self, title, url, **kw):
        self.title, self.url, self.js = title, url, []
        self.events = types.SimpleNamespace(closing=_Event(), shown=_Event(), loaded=_Event())
        self.drop_target = _Element()
        self.dom = types.SimpleNamespace(get_element=lambda sel: self.drop_target)
    def evaluate_js(self, js): self.js.append(js); return None
    def create_confirmation_dialog(self, title, message):   # asked when a device job is still running at close
        self.asked = (title, message); return True


@pytest.fixture
def desktop(monkeypatch):
    """Run app.run() against the stand-in pywebview; returns what it started (window, app) once it 'closed'."""
    started = {}
    fake = types.ModuleType("webview"); fake_dom = types.ModuleType("webview.dom")
    fake_dom.DOMEventHandler = lambda cb, *a, **k: cb
    def create_window(title, url, **kw):
        started["window"] = _Window(title, url, **kw); return started["window"]
    def start(func, window, **kw):
        func(window)                                  # what pywebview does once the window exists
        for h in window.events.shown.handlers: h()
        started["closing_ok"] = all(h() for h in window.events.closing.handlers)
    fake.create_window, fake.start, fake.dom = create_window, start, fake_dom
    monkeypatch.setitem(sys.modules, "webview", fake); monkeypatch.setitem(sys.modules, "webview.dom", fake_dom)
    monkeypatch.setattr(appmod, "_running_instance", lambda: None)

    class Recorded(appmod.App):
        def __init__(self, *a, **k):
            super().__init__(*a, **k); started["app"] = self
    monkeypatch.setattr(appmod, "App", Recorded)
    exits = []
    monkeypatch.setattr(appmod.os, "_exit", lambda code: exits.append(code))
    started["exits"] = exits
    return started


def test_window_starts_and_closes(desktop):
    appmod.run([], fake=True, port=0)
    assert desktop["window"].title == "Pomona" and desktop["closing_ok"] and desktop["exits"] == [0]


def test_the_window_gets_the_token_in_the_url_fragment_only(desktop):
    appmod.run([], fake=True, port=0)
    app, info = desktop["app"], json.loads((config.DATA / "app.port").read_text())
    assert desktop["window"].url == f"http://127.0.0.1:{info['port']}/#t={app.token}"
    logs = [h.baseFilename for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
    assert logs and all(app.token not in open(f, encoding="utf-8").read() for f in logs), "the token must not be logged"


def test_the_browser_fallback_gets_the_token_in_the_url_fragment(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)       # no pywebview: the Edge (or browser) window instead
    monkeypatch.setattr(appmod, "_running_instance", lambda: None)
    opened = []
    monkeypatch.setattr(appmod, "_fallback", lambda url: opened.append(url))
    appmod.run([], fake=True, port=0)
    info = json.loads((config.DATA / "app.port").read_text())
    assert opened == [f"http://127.0.0.1:{info['port']}/#t={info['token']}"]
