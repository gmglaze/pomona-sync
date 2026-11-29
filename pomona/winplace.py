"""Where the window was: saved as it closes (or as the app quits to install an update) and put back as it opens, so
Pomona reopens where it was left, wholly on screen. Before this the window was centred by Windows each start, and on
28 Nov it opened a little lower on each restart until its bottom, with the update button, was off the screen.

Kept in the data folder as window.json, in physical pixels on the virtual screen: {"x", "y", "width", "height",
"maximized"}, the normal (not maximized) bounds. As it opens the window is fitted into the work area of the monitor
nearest to those bounds (moved, and shrunk only if it is bigger than that work area), so a monitor unplugged since,
or a smaller screen, never leaves part of it out of reach. Windows only: elsewhere every call does nothing, and no
failure here stops the window opening."""

import json
import logging
import sys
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


def _monitor(r: Rect, nearest: bool = True) -> tuple[Rect, Rect] | None:
    """(monitor, work area) of the monitor nearest to r, or of the primary one (nearest=False), in screen pixels."""
    if sys.platform != "win32":  # Windows only; this also tells mypy the rest is Windows code (ctypes.windll)
        return None
    import ctypes
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]  # fmt: skip

    u = _user32()
    u.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    u.MonitorFromRect.restype = u.MonitorFromPoint.restype = wintypes.HMONITOR
    u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    if nearest:
        rc = wintypes.RECT(r["x"], r["y"], r["x"] + r["width"], r["y"] + r["height"])
        mon = u.MonitorFromRect(ctypes.byref(rc), 2)  # MONITOR_DEFAULTTONEAREST
    else:
        mon = u.MonitorFromPoint(wintypes.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not mon or not u.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return None
    return _rect(mi.rcMonitor), _rect(mi.rcWork)


def read(hwnd: int) -> Placement | None:
    """The window's normal bounds (in screen pixels) and whether it is maximized; None if it can't be read (a window
    already gone, say)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                    ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                    ("rcNormalPosition", wintypes.RECT)]  # fmt: skip

    u = _user32()
    u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    wp = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
    if not u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
        return None
    normal, primary = _rect(wp.rcNormalPosition), _monitor({"x": 0, "y": 0, "width": 1, "height": 1}, nearest=False)
    if primary:
        normal = from_workspace(normal, *primary)
    # SW_SHOWMAXIMIZED, or minimized from maximized (WPF_RESTORETOMAXIMIZED)
    maximized = wp.showCmd == 3 or (wp.showCmd == 2 and bool(wp.flags & 2))
    return {**normal, "maximized": maximized}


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
    import ctypes
    from ctypes import wintypes

    log.info("window opened at %s, moved to %s", now, p)
    u = _user32()
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    flags = 0x0004 | 0x0010  # SWP_NOZORDER | SWP_NOACTIVATE
    u.SetWindowPos(hwnd, None, p["x"], p["y"], p["width"], p["height"], flags)
    return True
