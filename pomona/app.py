"""The desktop window: the local API plus a native WebView2 window (pywebview). Folders and files dragged in from
Explorer arrive with their real paths. A second launch (e.g. a folder dropped on the shortcut) hands its paths to
the running window. Without pywebview the same UI opens in an Edge app window.

The window gets the API token in its URL fragment (http://127.0.0.1:<port>/#t=<token>): a fragment is never sent
to the server or in a Referer, the page reads it and clears it from the address, and the token is never in a page
or the log. Paths dropped on the window or given to a launch are allowed for this run (server.App.allow)."""

import http.client
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import NoReturn

from . import config, jobs, winplace
from .core.models import JSONObject
from .server import App, serve

log = logging.getLogger(__name__)


def _running_instance() -> JSONObject | None:  # app.port of a window already open
    f = config.DATA / "app.port"
    try:
        info = json.loads(f.read_text())
        req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/api/status", headers={"X-Token": info["token"]})
        urllib.request.urlopen(req, timeout=1.5).read()
        return info
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as e:
        # no app.port, one of another shape or from a run that has ended: this launch opens the window itself
        log.debug("no running window to hand over to: %s: %s", type(e).__name__, e)
        return None


def _hand_over(info: JSONObject, paths: list[str]) -> None:
    data = json.dumps({"paths": paths}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}/api/open",
        data=data,
        method="POST",
        headers={"X-Token": info["token"], "Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=3).read()


def _setup_logging():
    """Everything goes to app.log in the data folder: our messages, pywebview's and any uncaught exception.
    Each module logs to its own logger, logging.getLogger(__name__) (pomona.server, pomona.jobs.manager, ...), all
    under "pomona" with no handler or level of their own, so their records reach the handler on the root logger and
    the %(name)s field says which module wrote the line."""
    import threading
    import traceback
    from logging.handlers import RotatingFileHandler

    h = RotatingFileHandler(str(config.DATA / "app.log"), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(x, RotatingFileHandler) for x in root.handlers):
        root.addHandler(h)
    pv = logging.getLogger("pywebview")
    if h not in pv.handlers:
        pv.addHandler(h)
    sys.excepthook = lambda t, v, tb: log.error("uncaught: %s", "".join(traceback.format_exception(t, v, tb)))
    threading.excepthook = lambda a: log.error(
        "uncaught in thread %s: %s",
        a.thread.name if a.thread else "?",
        "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)),
    )
    try:
        import importlib.metadata as md

        pvv = md.version("pywebview")
    except (ImportError, OSError, ValueError) as e:  # not installed (PackageNotFoundError), or its metadata unreadable
        log.debug("pywebview's version is unknown: %s: %s", type(e).__name__, e)
        pvv = "?"
    admin = None
    if os.name == "nt":
        try:
            import ctypes

            admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError) as e:
            log.debug("could not ask Windows whether this is an administrator: %s", e)
    from .updater import current_version

    log.info(
        "Pomona %s, %s, Python %s, pywebview %s, administrator: %s",
        current_version(),
        "installed" if getattr(sys, "frozen", False) else "from source",
        sys.version.split()[0],
        pvv,
        admin,
    )


def _own_window(title: str) -> int | None:
    """This process's top-level window with that title
    (FindWindow alone can find an Explorer window of the same name)."""
    if sys.platform != "win32":  # Windows only; this also tells mypy the rest is Windows code (ctypes.windll)
        return None
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    me = os.getpid()
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == me and u.IsWindowVisible(hwnd):
            n = u.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == title:
                found.append(hwnd)
                return False
        return True

    u.EnumWindows(proc(cb), 0)
    return found[0] if found else None


def run(paths=None, fake=False, port=0):
    _setup_logging()
    paths = [os.path.abspath(p) for p in (paths or [])]  # as this launch sees them (a second one has its own folder)
    info = _running_instance()
    if info:
        if paths:
            _hand_over(info, paths)
        log.info("handed %s to the running window", paths)
        return
    _set_app_id()
    _install_waiting_update(fake)  # when it installs, this process ends there
    app = App(fake=fake)
    _attach_updater(app, fake)
    httpd = serve(app, port)
    from .inbox import Inbox

    Inbox(app).start()  # reads requests only while the automation_inbox setting is on

    from . import housekeeping

    housekeeping.start()  # old reports and expired cache entries, now and daily
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    window_url = f"{url}#t={app.token}"  # the token travels only in the fragment (contract C6)
    app.hand_in(paths)
    log.info("serving %s (fake=%s)", url, fake)  # never the token
    try:
        import webview
        from webview.dom import DOMEventHandler
    except Exception as e:  # noqa: BLE001 - pywebview fails to import in many ways (no WebView2 or .NET runtime); each means the Edge window
        log.warning("pywebview not available (%s); opening an Edge app window", e)
        return _fallback(window_url)
    theme = config.settings().get("theme", "midnight")
    window = webview.create_window(
        "Pomona", window_url, width=1320, height=860, min_size=(1000, 640), background_color=theme_colors(theme)[0]
    )
    app.window = window
    where = _Where()  # where it was left, fitted on screen; worked out in before_show (see _Where)
    if hasattr(window.events, "before_show"):  # pywebview 5.1 and later
        window.events.before_show += _placer(where)
    window.events.closing += _close_guard(app, window)
    window.events.shown += _icon_setter(app)
    window.events.shown += _place_keeper(app, where)
    window.events.shown += _display_watcher(app)
    window.events.restored += _restored(app)
    webview.start(
        _drop_binder(app, DOMEventHandler), window, private_mode=False, storage_path=str(config.DATA / "webview")
    )
    _save_and_exit(app, "window closed")


def _set_app_id():
    """Windows: the process's own taskbar identity, so Windows shows Pomona's icon rather than Python's."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError) as e:
        log.warning("taskbar app id not set: %s", e)


def _install_waiting_update(fake: bool) -> None:
    """An update downloaded earlier is installed before the window opens (installed builds only); then the update
    folder's leftovers are tidied."""
    from .updater import Updater, installed

    pre = Updater()
    if not fake and installed() and pre.ready_installer():
        log.info("start-up update: %s", pre.apply("start-up"))  # when it installs, this process ends here
    pre.cleanup()


def _update_waits_for(app: App) -> str:
    """What an update must wait for ("" when nothing): a device job running, or a plugin's job that says an update
    waits for it, queued too (such as the audio worker being set up or removed: quitting for the installer would cut
    it short)."""
    running = app.jobs.list_jobs()
    if any(j.device and j.state == "running" for j in running):
        return "the current sync"
    for j in running:  # a plugin's kind that says an update waits for it (JobKind.blocks_update)
        found = jobs.plugin_kind(j.kind) if j.state in jobs.ACTIVE and not j.device else None
        if found and found[1].blocks_update:
            return found[1].blocks_update
    return ""


def _attach_updater(app: App, fake: bool) -> None:
    """The app's updater: it waits while a device job runs or a plugin's job that blocks updates is waiting or running,
    and quits the app (queue saved) to install."""
    from .updater import Updater

    app.updater = Updater(
        busy=lambda: _update_waits_for(app),
        exit_app=lambda: _save_and_exit(app, "closing for the update"),
    )
    if not fake:
        app.updater.start()


def _save_and_exit(app: App, why: str) -> NoReturn:
    """End the process: log why, keep where the window is and the job queue for the next start, flush the log."""
    log.info(why)
    winplace.remember(getattr(app, "hwnd", None))  # the update's exit closes no window, so save it here too
    try:
        app.jobs._save_queue()
    except Exception as e:  # broad on purpose: the process must end even when the queue can't be saved
        log.warning("could not save the job queue on the way out: %s", e, exc_info=True)
    logging.shutdown()
    os._exit(0)


def _close_guard(app, window):
    """The window's closing handler: while a device job runs, closing asks first."""

    def on_closing():
        winplace.remember(getattr(app, "hwnd", None))  # while the window still exists to ask
        busy = [j for j in app.jobs.list_jobs() if j.device and j.state == "running"]
        if busy:
            return window.create_confirmation_dialog(
                "Pomona is syncing",
                "A sync with the iPod is running. Closing now can leave it unfinished. Quit anyway?",
            )
        return True

    return on_closing


class _Where:
    """Where the window should open (None: Windows centres it). Worked out in before_show, as only by then has
    pywebview made the process DPI-aware (SetProcessDPIAware, in its own create_window): the saved position, read in
    physical pixels as the window closed, and the monitor's work area are then in the same pixels. Worked out before
    webview.start, the work area came back scaled (1440 x 912 on a 200% screen) and the window was squeezed into
    the screen's top-left corner (29 Nov)."""

    p: winplace.Placement | None = None


def _placer(where: _Where):
    """The window's before_show handler (on its own thread, before it appears): open where it was left."""

    def place(window):
        try:
            where.p = winplace.wanted()  # None when none is saved, or not on Windows
            if where.p:
                winplace.place(window.native, where.p)
        except Exception as e:  # noqa: BLE001 - pythonnet and WinForms fail in many ways; the window opens centred
            log.warning("window not placed where it was left: %s", e)

    return place


def _place_keeper(app, where: _Where):
    """The window's shown handler: if it appeared anywhere but where it was left, move it there."""

    def keep():
        if not where.p:
            return
        try:
            hwnd = getattr(app, "hwnd", None) or _wait_for_own_window("Pomona")
            if hwnd:
                app.hwnd = hwnd  # also what closing saves the position by
                winplace.settle(hwnd, where.p)
        except Exception as e:  # noqa: BLE001 - Win32 calls through ctypes fail in many ways; the window stays put
            log.warning("window position not checked: %s", e)

    return keep


def _keep(app, lost_only: bool = False) -> bool:
    """The window brought back onto a monitor (winplace.keep_on_screen), by the handle found once shown, or found now
    if that failed."""
    return winplace.keep_on_screen(getattr(app, "hwnd", None) or _own_window("Pomona"), lost_only)


def _display_watcher(app):
    """The window's shown handler: from now on, whenever the monitors change (a laptop taken off its dock), the
    window is brought back onto one that is there, and every 30 s a window that can't be reached is brought back too
    (winplace.DisplayWatch, winplace.keep_on_screen). Started once shown, as only then is the process DPI-aware, so
    the monitors are read in the same pixels as the window."""

    def watch():
        if getattr(app, "display_watch", None) is None:
            app.display_watch = winplace.DisplayWatch(
                winplace.layout, lambda: _keep(app), on_check=lambda: _keep(app, lost_only=True)
            ).start()

    return watch


def _restored(app):
    """The window's restored handler (from the taskbar, after being minimized): back on a monitor if its place is off
    them now, on a thread of its own so the window's own thread never waits for it."""

    def restored():
        threading.Thread(target=_keep, args=(app,), name="display-restored", daemon=True).start()

    return restored


def _drop_binder(app, DOMEventHandler):
    """webview.start's function: once the page has loaded, paths dropped on the window's drop area are allowed for
    this run and handed to the page."""

    def bind(w):
        t0 = time.time()
        try:
            w.events.loaded.wait(60)

            def on_drop(e):
                files = (e.get("dataTransfer") or {}).get("files") or []
                got = app.allow([f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")])
                log.info("dropped %d item(s)", len(got))
                if got:
                    w.evaluate_js(f"window.pomonaDropped && window.pomonaDropped({json.dumps(got)})")

            w.dom.get_element("#drop").events.drop += DOMEventHandler(on_drop, True, False)
            log.info("drop target ready in %.1f s", time.time() - t0)
        except Exception:  # broad on purpose: pywebview's DOM events fail in many ways; the window works without drops
            log.exception("drag and drop could not be set up")

    return bind


def _icon_setter(app):
    """The window's shown handler: title-bar and taskbar icon, taskbar identity and the themed title bar
    (pywebview's own icon option is GTK/Qt only, so this goes through Win32)."""

    def set_icon():
        if os.name != "nt":
            return
        try:
            ico = str(Path(__file__).resolve().parent / "ui" / "pomona.ico")
            hwnd = _wait_for_own_window("Pomona")
            if not hwnd:
                return
            _set_window_icon(hwnd, ico)
        except Exception as e:  # noqa: BLE001 - Win32 calls through ctypes fail in many ways; only the icon is lost
            log.warning("icon not set: %s", e)
            return
        try:
            _taskbar_identity(hwnd, ico)
        except Exception as e:  # noqa: BLE001 - Win32 calls through ctypes fail in many ways; only the taskbar pin is lost
            log.warning("taskbar identity not set: %s", e)
        app.hwnd = hwnd
        app.on_theme = lambda t: set_title_bar(hwnd, t)
        set_title_bar(hwnd, config.settings().get("theme", "midnight"))

    return set_icon


def _wait_for_own_window(title: str, tries: int = 40, pause: float = 0.1) -> int | None:
    """This process's window with that title, waiting up to tries x pause seconds for it to appear; None if not."""
    for _ in range(tries):
        hwnd = _own_window(title)
        if hwnd:
            return hwnd
        time.sleep(pause)
    return None


def _set_window_icon(hwnd, ico):
    import ctypes

    u = ctypes.windll.user32
    u.LoadImageW.restype = ctypes.c_void_p
    u.FindWindowW.restype = ctypes.c_void_p
    big = u.LoadImageW(None, ico, 1, 256, 256, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
    small = u.LoadImageW(None, ico, 1, 16, 16, 0x10)
    u.SendMessageW(ctypes.c_void_p(hwnd), 0x80, 1, ctypes.c_void_p(big))  # WM_SETICON, ICON_BIG
    u.SendMessageW(ctypes.c_void_p(hwnd), 0x80, 0, ctypes.c_void_p(small))  # ICON_SMALL


APP_ID = "Pomona.MusicSync"


def theme_colors(theme: str) -> tuple[str, str, bool]:
    """(chrome colour, text colour, is_dark) for a theme, read from the themes in app.css so there is one source."""
    import re

    css = (Path(__file__).resolve().parent / "ui" / "app.css").read_text(encoding="utf-8")
    m = re.search(r'\[data-theme="' + re.escape(theme) + r'"\]\s*\{([^}]*)\}', css) or re.search(
        r'\[data-theme="midnight"\]\s*\{([^}]*)\}', css
    )
    block = m.group(1) if m else ""

    def var(n: str, d: str) -> str:
        v = re.search("--" + n + r":\s*(#[0-9A-Fa-f]{6})", block)
        return v.group(1) if v else d

    bg, fg = var("side", "#0E2033"), var("text", "#E8EFF6")
    r, g, b = (int(bg[i : i + 2], 16) for i in (1, 3, 5))
    return bg, fg, (0.2126 * r + 0.7152 * g + 0.0722 * b) < 128


def set_title_bar(hwnd, theme):
    """Colour the window's title bar to match the theme: caption and text colours on Windows 11, dark or light
    title bar on Windows 10. Harmless where Windows doesn't support it."""
    if os.name != "nt" or not hwnd:
        return
    import ctypes

    bg, fg, dark = theme_colors(theme)
    dwm = ctypes.windll.dwmapi

    def setattr_(attr, value):
        v = ctypes.c_int(value)
        return dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(v), ctypes.sizeof(v))

    def colorref(h):
        return int(h[5:7], 16) << 16 | int(h[3:5], 16) << 8 | int(h[1:3], 16)  # 0x00BBGGRR

    if setattr_(20, int(dark)) != 0:
        setattr_(19, int(dark))  # DWMWA_USE_IMMERSIVE_DARK_MODE (19 before 20H1)
    setattr_(35, colorref(bg))  # DWMWA_CAPTION_COLOR (Windows 11)
    setattr_(36, colorref(fg))  # DWMWA_TEXT_COLOR
    setattr_(34, colorref(bg))  # DWMWA_BORDER_COLOR


def _taskbar_identity(hwnd, ico):
    """Tell Windows what a taskbar pin of this window should be: our app id, icon, name and a relaunch command
    (pythonw + Pomona.pyw), instead of the bare python.exe it would otherwise pin."""
    import ctypes
    import uuid
    from ctypes import POINTER, Structure, byref, c_ubyte, c_ulong, c_ushort, c_void_p

    class GUID(Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", c_ushort), ("Data3", c_ushort), ("Data4", c_ubyte * 8)]

    def guid(s):
        u = uuid.UUID(s)
        g = GUID(u.time_low, u.time_mid, u.time_hi_version)
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g

    class PROPERTYKEY(Structure):
        _fields_ = [("fmtid", GUID), ("pid", ctypes.c_uint32)]

    class PROPVARIANT(Structure):  # vt + 3 reserved words + a 2-pointer union (24 bytes on x64)
        _fields_ = [
            ("vt", c_ushort),
            ("r1", c_ushort),
            ("r2", c_ushort),
            ("r3", c_ushort),
            ("p", c_void_p),
            ("p2", c_void_p),
        ]

    fmt = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"  # PKEY_AppUserModel_*
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").is_file():
        exe = exe.parent / "pythonw.exe"
    launcher = Path(__file__).resolve().parent.parent / "Pomona.pyw"
    command = (
        f'"{sys.executable}"' if getattr(sys, "frozen", False) else f'"{exe}" "{launcher}"'
    )  # installed build: the exe itself
    values = [(5, APP_ID), (3, f"{ico},0"), (2, command), (4, "Pomona")]  # ID, icon, command, name

    ps = c_void_p()
    hr = ctypes.windll.shell32.SHGetPropertyStoreForWindow(
        c_void_p(hwnd), byref(guid("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")), byref(ps)
    )
    if hr != 0 or not ps:
        raise OSError(f"SHGetPropertyStoreForWindow failed ({hr & 0xFFFFFFFF:#x})")
    vtbl = ctypes.cast(ctypes.cast(ps, POINTER(c_void_p))[0], POINTER(c_void_p))
    SetValue = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(vtbl[6])
    Commit = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p)(vtbl[7])
    Release = ctypes.WINFUNCTYPE(c_ulong, c_void_p)(vtbl[2])
    try:
        keep = []
        for pid, text in values:
            buf = ctypes.create_unicode_buffer(text)
            keep.append(buf)
            pv = PROPVARIANT(31, 0, 0, 0, ctypes.cast(buf, c_void_p), None)  # VT_LPWSTR; SetValue copies it
            hr = SetValue(ps, byref(PROPERTYKEY(guid(fmt), pid)), byref(pv))
            if hr != 0:
                raise OSError(f"SetValue {pid} failed ({hr & 0xFFFFFFFF:#x})")
        hr = Commit(ps)
        if hr != 0:
            raise OSError(f"Commit failed ({hr & 0xFFFFFFFF:#x})")
    finally:
        Release(ps)


def _fallback(url: str) -> NoReturn:
    """No pywebview: the same page in an Edge app window (or the default browser). url carries the token in its
    fragment; it's printed so the page can be opened again from this console, and never logged."""
    edge = [
        Path(os.environ.get(v, "")) / r"Microsoft\Edge\Application\msedge.exe"
        for v in ("ProgramFiles(x86)", "ProgramFiles")
    ]
    exe = next((str(p) for p in edge if p.is_file()), None) or shutil.which("msedge")
    if exe:
        subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={config.DATA / 'edge'}"])
    else:
        import webbrowser

        webbrowser.open(url)
    print(f"Pomona is running at {url} (close this window to stop it)", flush=True)
    while True:
        time.sleep(3600)
