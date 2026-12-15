"""The Anthropic API key, kept in the plugin's own state folder and nowhere else (14 Dec 2026, the owner's rule).

On Windows the key is encrypted with DPAPI (CryptProtectData, current-user scope, through ctypes) before it is written,
so the file is useless to another account or another computer; on other systems it is a file only the user can read
(mode 0600), which is the best a plain file can be, and the docs say so. The key is never logged, never shown back in
full (hint() gives its last 4 characters) and goes to https://api.anthropic.com only (client.py)."""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from pathlib import Path

from ...core import fsutil

log = logging.getLogger(__name__)

NAME_WINDOWS = "key.dpapi"  # DPAPI's blob
NAME_PLAIN = "key.txt"  # a file only the user can read, where there is no DPAPI
DESCRIPTION = "Pomona AI album matching"
UI_FORBIDDEN = 1  # CRYPTPROTECT_UI_FORBIDDEN: Windows never asks the user anything
MAX_KEY = 400  # characters: Anthropic's keys are about 110


def windows() -> bool:
    """Whether DPAPI is there (Windows); a seam for the tests."""
    return sys.platform == "win32"


def _call(encrypt: bool, data: bytes) -> bytes:
    """CryptProtectData (encrypt) or CryptUnprotectData over data, for the current user. OSError if Windows refuses."""
    if sys.platform != "win32":  # Windows only; this also tells mypy the rest is Windows code (ctypes.windll)
        raise OSError("DPAPI is only on Windows")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = (("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char)))

    buf = ctypes.create_string_buffer(data, len(data))
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    if encrypt:
        ok = crypt32.CryptProtectData(ctypes.byref(src), DESCRIPTION, None, None, None, UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise OSError("Windows couldn't " + ("encrypt" if encrypt else "decrypt") + " the key")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def _file(folder: Path) -> Path:
    return folder / (NAME_WINDOWS if windows() else NAME_PLAIN)


def check(key: object) -> str:
    """The key as it would be kept, or ValueError in the user's words: text on one line with no spaces."""
    if not isinstance(key, str):
        raise ValueError("the key must be text")
    key = key.strip()
    if not key or len(key) > MAX_KEY or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in key):
        raise ValueError("that doesn't look like an API key: paste it again, without spaces")
    return key


def save(folder: Path, key: object) -> None:
    """Keeps the key (encrypted on Windows, 0600 elsewhere), replacing any kept before; the other form's file is
    removed, so a key is never left in a form that is weaker than the one in use."""
    text = check(key)
    folder.mkdir(parents=True, exist_ok=True)
    if windows():
        fsutil.atomic_write_bytes(_file(folder), _call(True, text.encode("ascii")))
        stale = folder / NAME_PLAIN
    else:
        _write_private(_file(folder), text.encode("ascii"))
        stale = folder / NAME_WINDOWS
    with contextlib.suppress(OSError):
        stale.unlink()


def _write_private(path: Path, data: bytes) -> None:
    """A file only its owner can read, made so (0600 from its first byte), then moved into place whole."""
    tmp = path.with_name(path.name + ".part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load(folder: Path) -> str:
    """The kept key, or "" for none (or one that can't be read: another user's, a damaged file; said in the log
    without the key)."""
    f = _file(folder)
    try:
        raw = f.read_bytes()
        return (_call(False, raw) if windows() else raw).decode("ascii").strip()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as e:
        log.warning("AI album matching's key can't be read (%s: %s)", type(e).__name__, e)
        return ""


def forget(folder: Path) -> None:
    """Removes the kept key."""
    for name in (NAME_WINDOWS, NAME_PLAIN):
        with contextlib.suppress(OSError):
            (folder / name).unlink()


def hint(key: str) -> str:
    """What may be shown of a key: its last 4 characters, "...abcd"; "" for none or one too short to show any of."""
    return "..." + key[-4:] if len(key) >= 12 else ""
