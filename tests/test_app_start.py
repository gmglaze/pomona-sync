"""Start the desktop window code with a stand-in for pywebview, so a broken start-up (such as a missing function)
fails here rather than on someone's PC."""
import sys, types

from pomona import app as appmod


class _Event:
    def __init__(self): self.handlers = []
    def __iadd__(self, h): self.handlers.append(h); return self
    def wait(self, timeout=None): return True


class _Element:
    def __init__(self): self.events = types.SimpleNamespace(drop=_Event())


class _Window:
    def __init__(self, title, url, **kw):
        self.title, self.url = title, url
        self.events = types.SimpleNamespace(closing=_Event(), shown=_Event(), loaded=_Event())
        self.dom = types.SimpleNamespace(get_element=lambda sel: _Element())
    def evaluate_js(self, js): return None
    def create_confirmation_dialog(self, title, message):   # asked when a device job is still running at close
        self.asked = (title, message); return True


def test_window_starts_and_closes(monkeypatch):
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
    exits = []
    monkeypatch.setattr(appmod.os, "_exit", lambda code: exits.append(code))
    appmod.run([], fake=True, port=0)
    assert started["window"].title == "Pomona" and started["closing_ok"] and exits == [0]
