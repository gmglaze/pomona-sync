"""Where the window was: saved as it closes (or as the app quits to install an update) and put back as it opens, so
Pomona reopens where it was left, wholly on screen. Before this the window was centred by Windows each start, and on
28 Nov it opened a little lower on each restart until its bottom, with the update button, was off the screen.

Kept in the data folder as window.json, in physical pixels on the virtual screen: {"x", "y", "width", "height",
"maximized"}, the normal (not maximized) bounds. As it opens the window is fitted into the work area of the monitor
nearest to those bounds (moved, and shrunk only if it is bigger than that work area), so a monitor unplugged since,
or a smaller screen, never leaves part of it out of reach. The same check runs again whenever the monitors change
while the app runs (a laptop taken off its dock, a resolution or scale changed: DisplayWatch, started by app.py once
the window is shown), since Windows does not always move a window off a monitor that went away, and never moves the
normal bounds a minimized or maximized window goes back to (1 Dec 2026). Every 30 seconds or so it also looks for a
window that can't be reached (lost), and whenever the window is restored from the taskbar, since a change of monitors
isn't always seen and Windows can put a window back on a monitor that has gone (2 Dec 2026). Windows only:
elsewhere every call does nothing, and no failure here stops the window opening."""

import json
import logging
import sys
import threading
from collections.abc import Callable
from typing import TypedDict

from . import config
from .core import fsutil

log = logging.getLogger(__name__)

FILE = "window.json"


class Rect(TypedDict):
    x: int
    y: int
    width: int
    height: int


class Placement(Rect):
    maximized: bool


class Shown(TypedDict):
    """How Windows has the window (GetWindowPlacement)."""

    show: int  # SW_SHOWNORMAL, SW_SHOWMINIMIZED or SW_SHOWMAXIMIZED
    flags: int  # WPF_RESTORETOMAXIMIZED when a minimized window goes back to maximized
    normal: Rect  # the normal (restored) bounds, in screen pixels


Layout = tuple[tuple[int, int, int, int], ...]  # each monitor's work area (x, y, width, height), sorted

SW_SHOWNORMAL, SW_SHOWMINIMIZED, SW_SHOWMAXIMIZED, SW_SHOWMINNOACTIVE = 1, 2, 3, 7
WPF_RESTORETOMAXIMIZED = 2
ORIGIN: Rect = {"x": 0, "y": 0, "width": 1, "height": 1}  # a point on the primary monitor


def fit(p: Placement, work: Rect) -> Placement:
    """p moved (and shrunk only where it is bigger) so that it lies wholly inside work."""
    w, h = min(p["width"], work["width"]), min(p["height"], work["height"])
    x = min(max(p["x"], work["x"]), work["x"] + work["width"] - w)
    y = min(max(p["y"], work["y"]), work["y"] + work["height"] - h)
    return {"x": x, "y": y, "width": w, "height": h, "maximized": p["maximized"]}


def from_workspace(r: Rect, monitor: Rect, work: Rect) -> Rect:
    """GetWindowPlacement's normal bounds are in workspace coordinates, which start at the primary monitor's work
    area (they differ from screen coordinates when the taskbar is at the top or left): the same rect on the screen."""
    return {**r, "x": r["x"] + work["x"] - monitor["x"], "y": r["y"] + work["y"] - monitor["y"]}


def to_workspace(r: Rect, monitor: Rect, work: Rect) -> Rect:
    """The opposite of from_workspace: a screen rect in the workspace coordinates SetWindowPlacement takes."""
    return {**r, "x": r["x"] - work["x"] + monitor["x"], "y": r["y"] - work["y"] + monitor["y"]}


def load() -> Placement | None:
    """The saved placement, or None when there is none or it can't be used (then Windows centres the window)."""
    try:
        d = json.loads((config.DATA / FILE).read_text(encoding="utf-8"))
        p: Placement = {
            "x": int(d["x"]),
            "y": int(d["y"]),
            "width": int(d["width"]),
            "height": int(d["height"]),
            "maximized": bool(d.get("maximized")),
        }
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
        log.warning("window position not read (%s: %s); the window opens centred", type(e).__name__, e)
        return None
    return p if p["width"] > 0 and p["height"] > 0 else None


def save(p: Placement) -> None:
    try:
        fsutil.atomic_write_json(config.DATA / FILE, p)
    except OSError as e:
        log.warning("window position not saved: %s", e)


# ---- Win32 ------------------------------------------------------------------------------------------------------


def _user32():
    """user32 of our own, so the argument types set here never change the calls other code makes (windll's)."""
    import ctypes

    return ctypes.WinDLL("user32", use_last_error=True)


def _rect(r: object) -> Rect:  # a ctypes RECT
    left, top, right, bottom = (int(getattr(r, k)) for k in ("left", "top", "right", "bottom"))
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}


def _monitor_info():  # Windows only: user32 and the MONITORINFO it fills
    import ctypes
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]  # fmt: skip

    u = _user32()
    u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    return u, MONITORINFO


def _window_placement():  # Windows only: user32 and the WINDOWPLACEMENT it takes
    import ctypes
    from ctypes import wintypes

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                    ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                    ("rcNormalPosition", wintypes.RECT)]  # fmt: skip

    u = _user32()
    u.GetWindowPlacement.argtypes = u.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    return u, WINDOWPLACEMENT


def _monitor(r: Rect, nearest: bool = True) -> tuple[Rect, Rect] | None:
    """(monitor, work area) of the monitor nearest to r, or of the primary one (nearest=False), in screen pixels."""
    if sys.platform != "win32":  # Windows only; this also tells mypy the rest is Windows code (ctypes.windll)
        return None
    import ctypes
    from ctypes import wintypes

    u, MONITORINFO = _monitor_info()
    u.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    u.MonitorFromRect.restype = u.MonitorFromPoint.restype = wintypes.HMONITOR
    if nearest:
        rc = wintypes.RECT(r["x"], r["y"], r["x"] + r["width"], r["y"] + r["height"])
        mon = u.MonitorFromRect(ctypes.byref(rc), 2)  # MONITOR_DEFAULTTONEAREST
    else:
        mon = u.MonitorFromPoint(wintypes.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not mon or not u.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return None
    return _rect(mi.rcMonitor), _rect(mi.rcWork)


def _shown(hwnd: int) -> Shown | None:
    """How Windows has the window now; None if it can't be read (a window already gone, say)."""
    if sys.platform != "win32":
        return None
    import ctypes

    u, WINDOWPLACEMENT = _window_placement()
    wp = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
    if not u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
        return None
    normal, primary = _rect(wp.rcNormalPosition), _monitor(ORIGIN, nearest=False)
    if primary:
        normal = from_workspace(normal, *primary)
    return {"show": int(wp.showCmd), "flags": int(wp.flags), "normal": normal}


def _set_normal(hwnd: int, show: int, r: Rect) -> bool:
    """Give the window the normal bounds r (screen pixels) and the show state given, the rest as it is. Used for a
    minimized or maximized window, whose normal bounds SetWindowPos would not change."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    u, WINDOWPLACEMENT = _window_placement()
    wp = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
    if not u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
        return False
    primary = _monitor(ORIGIN, nearest=False)
    w = to_workspace(r, *primary) if primary else r
    wp.showCmd = show
    wp.rcNormalPosition = wintypes.RECT(w["x"], w["y"], w["x"] + w["width"], w["y"] + w["height"])
    return bool(u.SetWindowPlacement(hwnd, ctypes.byref(wp)))


def _set_pos(hwnd: int, r: Rect) -> bool:
    """Move and size a window that is neither minimized nor maximized, without activating it or changing its order."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    u = _user32()
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    # SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS: from the watch's thread, posted to the window's own
    # thread rather than waited for, so a window busy elsewhere can't hold the watch up
    flags = 0x0004 | 0x0010 | 0x4000
    return bool(u.SetWindowPos(hwnd, None, r["x"], r["y"], r["width"], r["height"], flags))


def read(hwnd: int) -> Placement | None:
    """The window's normal bounds (in screen pixels) and whether it is maximized; None if it can't be read (a window
    already gone, say)."""
    now = _shown(hwnd)
    if not now:
        return None
    # SW_SHOWMAXIMIZED, or minimized from maximized (WPF_RESTORETOMAXIMIZED)
    maximized = now["show"] == SW_SHOWMAXIMIZED or (
        now["show"] == SW_SHOWMINIMIZED and bool(now["flags"] & WPF_RESTORETOMAXIMIZED)
    )
    return {**now["normal"], "maximized": maximized}


def remember(hwnd: int | None) -> None:
    """Save where the window is now. Any thread may call it: it asks Windows, not the window's own thread."""
    if not hwnd:
        return
    try:
        p = read(hwnd)
    except (OSError, AttributeError, ValueError) as e:
        log.warning("window position not read: %s", e)
        return
    if p and p["width"] > 0 and p["height"] > 0:
        save(p)


def wanted() -> Placement | None:
    """Where the window should open: the saved placement fitted into its nearest monitor's work area."""
    p = load()
    if not p:
        return None
    try:
        mon = _monitor(p)
    except (OSError, AttributeError, ValueError) as e:
        log.warning("monitor not found for the saved window position: %s", e)
        return None
    if not mon:
        return None
    q = fit(p, mon[1])
    if q != p:
        log.info("window position %s fitted into the work area %s: %s", p, mon[1], q)
    return q


def place(native: object, p: Placement) -> None:
    """Before the window is shown (pywebview's before_show, on the window's own thread): open at p rather than
    centred. native is pywebview's WinForms form."""
    from System.Windows.Forms import FormStartPosition, FormWindowState  # pythonnet, as pywebview's own Windows code

    native.StartPosition = FormStartPosition.Manual  # type: ignore[attr-defined]
    native.SetBounds(p["x"], p["y"], p["width"], p["height"])  # type: ignore[attr-defined]
    if p["maximized"]:
        native.WindowState = FormWindowState.Maximized  # type: ignore[attr-defined]


def _bounds(p: Placement) -> tuple[int, int, int, int]:
    return p["x"], p["y"], p["width"], p["height"]


def settle(hwnd: int, p: Placement) -> bool:
    """Once the window is shown: if Windows or WinForms put it anywhere else, move it to p. True if it moved."""
    if sys.platform != "win32" or p["maximized"]:
        return False
    now = read(hwnd)
    if not now or now["maximized"] or _bounds(now) == _bounds(p):
        return False
    log.info("window opened at %s, moved to %s", now, p)
    _set_pos(hwnd, p)
    return True


# ---- monitors changing while the app runs -------------------------------------------------------------------------


def layout() -> Layout:
    """The monitors as they are now (each one's work area), to notice a change: a dock unplugged, a monitor added, a
    resolution or scale changed. Empty off Windows."""
    if sys.platform != "win32":
        return ()
    import ctypes
    from ctypes import wintypes

    u, MONITORINFO = _monitor_info()
    found: list[tuple[int, int, int, int]] = []
    proc_t = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )
    u.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), proc_t, wintypes.LPARAM]

    def each(mon: int, _hdc: int, _rc: object, _lp: int) -> bool:
        mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if u.GetMonitorInfoW(mon, ctypes.byref(mi)):
            w = _rect(mi.rcWork)
            found.append((w["x"], w["y"], w["width"], w["height"]))
        return True

    u.EnumDisplayMonitors(None, None, proc_t(each), 0)
    return tuple(sorted(found))


TITLE = 32  # pixels: the strip along a window's top edge it is dragged by
GRAB = (96, 16)  # pixels: as much of that strip as must be on a monitor for the window to be within reach


def lost(r: Rect, works: Layout) -> bool:
    """Whether a window at r can't be reached: too little of its title strip (its top TITLE pixels) is on any of the
    monitors' work areas (works, as layout() gives them) to drag it by. A window left partly off a screen on purpose
    is still within reach; one on a monitor that is gone, or wholly beyond the edges, is not."""
    for x, y, w, h in works:
        across = min(r["x"] + r["width"], x + w) - max(r["x"], x)
        down = min(r["y"] + TITLE, y + h) - max(r["y"], y)
        if across >= GRAB[0] and down >= GRAB[1]:
            return False
    return bool(works)


def keep_on_screen(hwnd: int | None, lost_only: bool = False) -> bool:
    """Bring the window back onto a monitor if it is not wholly on one any more (a laptop taken off its dock while
    the window was on the other monitor): moved, and shrunk only if it is bigger than that monitor's work area, as on
    opening. A maximized window stays maximized, on that monitor; a minimized one stays minimized, without being
    activated, and comes back there when restored. lost_only (the watch's regular look): only a window shown as it
    is, and only when it can't be reached (lost: Windows put it back on a monitor that went away, say), so a window
    the owner left half off a screen stays where it is. True if it moved."""
    if not hwnd:
        return False
    now = _shown(hwnd)
    if not now:
        return False
    if lost_only and (now["show"] != SW_SHOWNORMAL or not lost(now["normal"], layout())):
        return False
    p: Placement = {**now["normal"], "maximized": False}
    mon = _monitor(p)
    if not mon:
        return False
    q = fit(p, mon[1])
    if _bounds(q) == _bounds(p):
        return False
    log.info("window at %s (show state %d) was off the screen; moved to %s", now["normal"], now["show"], q)
    if now["show"] == SW_SHOWMAXIMIZED:
        return _set_normal(hwnd, SW_SHOWMAXIMIZED, q)
    if now["show"] == SW_SHOWMINIMIZED:
        return _set_normal(hwnd, SW_SHOWMINNOACTIVE, q)
    return _set_pos(hwnd, q)


class DisplayWatch:
    """Notices a change of monitors while the app runs and calls on_change once for each, one look after it settles
    (Windows moves things about for a moment after a change). layout is winplace.layout, polled every few seconds
    because the window's own message loop belongs to pywebview. Every check_every looks it also calls on_check (the
    window brought back if it can't be reached), which catches what a change alone doesn't: on 2 Dec 2026 the window
    ended up beyond the screen with no change seen after its first move, so the watch now also looks for that.

    Each call goes to a thread of its own and is waited for at most `slow` seconds, so a Win32 call that blocks can't
    stop the watch: it says so in the log, and the next calls wait until that one has returned."""

    def __init__(
        self,
        layout: Callable[[], Layout],
        on_change: Callable[[], object],
        every: float = 2.0,
        on_check: Callable[[], object] | None = None,
        check_every: int = 15,
        slow: float = 10.0,
    ) -> None:
        self.layout, self.on_change, self.every = layout, on_change, every
        self.on_check, self.check_every, self.slow = on_check, max(1, check_every), slow
        self.last: Layout | None = None
        self.pending = False
        self.failed = False
        self.looks = 0
        self.busy: threading.Thread | None = None  # the last call, while it hasn't returned
        self.stuck_said = False
        self.stop = threading.Event()

    def tick(self) -> bool:
        """One look. True when it called on_change: the layout changed and stayed the same for one more look."""
        self.looks += 1
        try:
            now = self.layout()
        except Exception as e:  # noqa: BLE001 - ctypes fails in many ways; tried again next look, said once
            if not self.failed:
                log.warning("monitors not read: %s", e)
            self.failed = True
            return False
        self.failed = False
        if self.last is None:
            self.last = now
            return False
        if now != self.last:
            self.last, self.pending = now, True
            return False
        if self.pending:
            self.pending = False
            log.info("monitors changed: %s", now)
            return self._call(self.on_change, "window not brought back on screen")
        if self.on_check is not None and self.looks % self.check_every == 0:
            self._call(self.on_check, "window not checked")
        return False

    def _call(self, fn: Callable[[], object], failed: str) -> bool:
        """fn on a thread of its own, waited for at most `slow` seconds; not while an earlier call hasn't returned.
        True if it was called."""
        if self.busy is not None and self.busy.is_alive():
            if not self.stuck_said:
                log.warning("the window is still being moved from before (over %g s): not again until that returns",
                            self.slow)  # fmt: skip
                self.stuck_said = True
            return False
        self.stuck_said = False

        def run() -> None:
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - Win32 calls through ctypes fail in many ways; the window stays put
                log.warning("%s: %s", failed, e)

        t = threading.Thread(target=run, name="display-move", daemon=True)
        t.start()
        t.join(self.slow)
        if t.is_alive():
            log.warning("moving the window hasn't returned after %g s; the watch carries on", self.slow)
        self.busy = t
        return True

    def run(self) -> None:
        log.info("watching the monitors every %g s", self.every)
        while not self.stop.wait(self.every):
            try:
                self.tick()
            except Exception:  # broad on purpose: nothing in a look may end the watch
                log.exception("a look at the monitors failed; the watch carries on")

    def start(self) -> DisplayWatch:
        threading.Thread(target=self.run, name="display-watch", daemon=True).start()
        return self
