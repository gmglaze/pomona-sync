"""Where a store saves a purchase: the folders Store purchases watches, and what its setting says (17 Dec 2026, owner:
"I may have changed that location. So let's make it configurable, but you should default it to the default one").

The default is iTunes' standard media folder, Music/iTunes/iTunes Media, and the Downloads folder of the user running
Pomona (where Amazon, Bandcamp and Qobuz leave a song or a zip). Both are found the Windows way, by the Music and
Downloads known folders (SHGetKnownFolderPath: they move when the owner moves them, as OneDrive does), falling back to
~/Music and ~/Downloads; never a user name written into Pomona.

  known(name)      one of the user's known folders ("Music", "Downloads")
  defaults()       the default folders, in the order they are shown
  default_text()   the same as a lines setting's value, one folder a line
  chosen(text)     the folders a lines setting names, in order, each once (an empty setting means the defaults)"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# the known-folder ids (KNOWNFOLDERID, shlobj_core.h)
FOLDER_IDS = {"Music": "{4BD8D571-6D19-48D3-BE97-422220080E43}", "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}"}
ITUNES_MEDIA = ("iTunes", "iTunes Media")  # <Music>/iTunes/iTunes Media


def _windows_known(guid: str) -> str:
    """SHGetKnownFolderPath for a known folder's id ("" when Windows doesn't say, or this isn't Windows)."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = (("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8))

    raw = bytes.fromhex(guid.strip("{}").replace("-", ""))
    g = GUID(int.from_bytes(raw[:4], "big"), int.from_bytes(raw[4:6], "big"), int.from_bytes(raw[6:8], "big"))
    for i, b in enumerate(raw[8:]):
        g.d4[i] = b
    out = ctypes.c_wchar_p()
    shell, ole = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    try:
        if shell.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) != 0:
            return ""
        return out.value or ""
    finally:
        ole.CoTaskMemFree(out)


def known(name: str) -> Path:
    """One of the user's known folders ("Music" or "Downloads"): where Windows says it is, else ~/<name>."""
    found = _windows_known(FOLDER_IDS[name])
    return Path(found) if found else Path.home() / name


def defaults() -> list[Path]:
    """The folders a store saves to by default: iTunes' media folder, then Downloads."""
    return [known("Music").joinpath(*ITUNES_MEDIA), known("Downloads")]


def default_text() -> str:
    """The default folders as the lines setting shows them."""
    return "\n".join(str(p) for p in defaults())


def chosen(text: object) -> list[Path]:
    """The folders the setting names, one a line, each once (a path compared as Windows does); a blank setting means the
    default ones. A blank line, and a line starting # (a note the owner keeps), are left out."""
    lines = [x.strip() for x in str(text or "").splitlines()]
    named = [x for x in lines if x and not x.startswith("#")]
    if not named:
        return defaults()
    out: list[Path] = []
    seen: set[str] = set()
    for x in named:
        key = os.path.normcase(os.path.normpath(x))
        if key not in seen:
            seen.add(key)
            out.append(Path(x))
    return out
