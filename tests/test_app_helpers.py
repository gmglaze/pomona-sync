"""The desktop shell's start-up pieces (WP13 moved them out of app.run): the close guard, the exit that keeps the
job queue, the updater's hooks, the start-up install, and the window icon steps, with stand-ins for the window,
the jobs and Win32, so they run on any system."""

import logging
import types

import pytest

from pomona import app as appmod


class _Jobs:
    def __init__(self, jobs=(), fail_save=False):
        self.jobs, self.fail_save, self.saved = list(jobs), fail_save, 0

    def list_jobs(self):
        return list(self.jobs)

    def _save_queue(self):
        self.saved += 1
        if self.fail_save:
            raise OSError("disk full")


def _job(device, state, kind="refresh"):
    return types.SimpleNamespace(device=device, state=state, kind=kind)


def _app(*jobs, fail_save=False):
    return types.SimpleNamespace(jobs=_Jobs(jobs, fail_save), updater=None, on_theme=None)


class _Window:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def create_confirmation_dialog(self, title, message):
        self.asked.append(title)
        return self.answer


def test_closing_asks_only_while_a_device_job_runs():
    w = _Window(False)
    assert appmod._close_guard(_app(_job(False, "running"), _job(True, "waiting")), w)() is True and w.asked == []
    assert appmod._close_guard(_app(_job(True, "running")), w)() is False and w.asked == ["Pomona is syncing"]


@pytest.mark.parametrize("fail_save", [False, True])
def test_the_exit_saves_the_queue_and_says_why(monkeypatch, caplog, fail_save):
    exits = []
    monkeypatch.setattr(appmod.os, "_exit", exits.append)
    monkeypatch.setattr(appmod.logging, "shutdown", lambda: exits.append("log flushed"))
    a = _app(fail_save=fail_save)
    with caplog.at_level(logging.INFO, logger="pomona"):
        appmod._save_and_exit(a, "closing for a test")
    assert a.jobs.saved == 1 and exits == ["log flushed", 0]  # a failed save still exits
    assert "closing for a test" in caplog.text


def test_the_updater_waits_for_device_jobs_and_exits_through_the_queue_save(monkeypatch):
    made = []

    class Updater:
        def __init__(self, busy, exit_app):
            self.busy, self.exit_app, self.started = busy, exit_app, False
            made.append(self)

        def start(self):
            self.started = True

    monkeypatch.setattr("pomona.updater.Updater", Updater)
    a = _app(_job(True, "done"), _job(False, "running"))
    appmod._attach_updater(a, fake=False)
    assert a.updater is made[0] and a.updater.started and a.updater.busy() == ""
    a.jobs.jobs.append(_job(True, "running"))
    assert a.updater.busy() == "the current sync"
    exits = []
    monkeypatch.setattr(appmod, "_save_and_exit", lambda app, why: exits.append((app, why)))
    a.updater.exit_app()
    assert exits == [(a, "closing for the update")]
    b = _app()
    appmod._attach_updater(b, fake=True)
    assert b.updater.started is False  # the fake mode never checks for updates


@pytest.mark.parametrize(
    "kind, state, waits",
    [
        ("explicit_setup", "queued", "the audio scan setup"),
        ("explicit_setup", "running", "the audio scan setup"),
        ("explicit_remove_worker", "running", "the audio worker's removal"),
        ("explicit_setup", "done", ""),
        ("explicit_scan", "running", ""),  # a scan doesn't hold an update back
        ("preview", "running", ""),
    ],
)
def test_an_update_waits_while_the_audio_worker_is_set_up_or_removed(kind, state, waits):
    a = _app(_job(False, state, kind))
    assert appmod._update_waits_for(a) == waits
    a.jobs.jobs.append(_job(True, "running", "send"))
    assert appmod._update_waits_for(a) == "the current sync"  # a running sync says so first


@pytest.mark.parametrize(
    "fake, installed, ready, applied",
    [(False, True, True, True), (True, True, True, False), (False, False, True, False), (False, True, False, False)],
)
def test_a_waiting_update_installs_at_start_only_when_installed_and_ready(monkeypatch, fake, installed, ready, applied):
    seen = []

    class Updater:
        def ready_installer(self):
            seen.append("asked")
            return ready

        def apply(self, why):
            seen.append(why)
            return "installed"

        def cleanup(self):
            seen.append("cleanup")

    monkeypatch.setattr("pomona.updater.Updater", Updater)
    monkeypatch.setattr("pomona.updater.installed", lambda: installed)
    appmod._install_waiting_update(fake)
    assert ("start-up" in seen) is applied and seen[-1] == "cleanup"


def test_waiting_for_the_window(monkeypatch):
    answers = iter([None, None, 77])
    monkeypatch.setattr(appmod, "_own_window", lambda title: next(answers))
    naps = []
    monkeypatch.setattr(appmod, "time", types.SimpleNamespace(sleep=naps.append))  # not the real time.sleep
    assert appmod._wait_for_own_window("Pomona") == 77 and naps == [0.1, 0.1]
    monkeypatch.setattr(appmod, "_own_window", lambda title: None)
    naps.clear()
    assert appmod._wait_for_own_window("Pomona", tries=3, pause=0.5) is None and naps == [0.5, 0.5, 0.5]


class _OsAs:
    """The os module as seen on another system: only its name differs."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, k):
        import os

        return getattr(os, k)


@pytest.fixture
def win32(monkeypatch):
    """set_icon as on Windows, with every Win32 call replaced by a recorder."""
    calls = []
    monkeypatch.setattr(appmod, "os", _OsAs("nt"))
    monkeypatch.setattr(appmod, "_wait_for_own_window", lambda title: calls.append(("find", title)) or 42)
    monkeypatch.setattr(appmod, "_set_window_icon", lambda hwnd, ico: calls.append(("icon", hwnd)))
    monkeypatch.setattr(appmod, "_taskbar_identity", lambda hwnd, ico: calls.append(("taskbar", hwnd)))
    monkeypatch.setattr(appmod, "set_title_bar", lambda hwnd, theme: calls.append(("title bar", hwnd, theme)))
    return calls


def test_the_icon_is_set_then_the_taskbar_identity_and_the_title_bar(win32):
    a = _app()
    appmod._icon_setter(a)()
    assert [c[0] for c in win32] == ["find", "icon", "taskbar", "title bar"] and a.hwnd == 42
    a.on_theme("forest")
    assert win32[-1] == ("title bar", 42, "forest")


def test_no_window_no_icon(win32, monkeypatch):
    monkeypatch.setattr(appmod, "_wait_for_own_window", lambda title: None)
    a = _app()
    appmod._icon_setter(a)()
    assert win32 == [] and a.on_theme is None


def test_an_icon_or_taskbar_failure_is_logged_and_the_rest_goes_on(win32, monkeypatch, caplog):
    def boom(*a):
        raise OSError("no such icon")

    monkeypatch.setattr(appmod, "_taskbar_identity", boom)
    a = _app()
    with caplog.at_level(logging.WARNING, logger="pomona"):
        appmod._icon_setter(a)()
    assert "taskbar identity not set: no such icon" in caplog.text and a.hwnd == 42 and a.on_theme
    monkeypatch.setattr(appmod, "_set_window_icon", boom)
    b = _app()
    with caplog.at_level(logging.WARNING, logger="pomona"):
        appmod._icon_setter(b)()
    assert "icon not set: no such icon" in caplog.text and b.on_theme is None


def test_off_windows_the_icon_and_app_id_steps_do_nothing(monkeypatch):
    monkeypatch.setattr(appmod, "os", _OsAs("posix"))
    monkeypatch.setattr(appmod, "_wait_for_own_window", lambda title: pytest.fail("looked for a window"))
    a = _app()
    appmod._icon_setter(a)()
    appmod._set_app_id()
    assert a.on_theme is None
