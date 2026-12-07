"""Apple's device driver on this PC, which Pomona talks to the iPod through: the Apple Mobile Device Service (from
iTunes or the Apple Devices app) and the USB and network drivers Windows loads for the device. Their versions are
part of what a send was proven with (knowngood.py), and a copy of the driver a send last worked with is kept
(keep_copy), so an update that breaks syncing can be put back.

All of it is read without administrator rights: the service's program from the registry, with its file version, and
Apple's driver packages in the driver store (C:\\Windows\\System32\\DriverStore\\FileRepository\\usbaapl64.inf_* and
netaapl64.inf_*: only those folders are read, not every driver Windows has). The window's status uses the last
reading and takes a new one in the background once it is a minute old; a send's check takes a fresh one. Seen 4 Dec
2026 on Windows 11 with the Microsoft Store's iTunes 12.13.9: the USB driver usbaapl64 6.0.9999.69 and the network
driver netaapl64 1.8.5.1, also kept by iTunes under Common Files\\Apple\\Mobile Device Support (Drivers, NetDrivers).
Elsewhere than Windows there is nothing to read: versions() is empty."""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SERVICE = "Apple Mobile Device Service"
PACKAGES = {"usbaapl64": "usb", "netaapl64": "net"}  # the catalog's name (no .cat) -> what versions() calls it
LABELS = {"service": "Apple Mobile Device Service", "usb": "Apple USB driver", "net": "Apple network driver"}
SERVICE_COPY_MAX = 300 * 1024 * 1024  # beyond this the service's folder is an app's whole package: its own files only
CACHE_SECONDS = 60.0  # the window asks for the status every second or two; the driver changes far less often
_cache: dict[str, Any] = {}  # "at": when read (monotonic), "found": what was, "refreshing": a reading under way
_lock = threading.Lock()


def versions(refresh: bool = False) -> dict[str, str]:
    """{"service": "20.0.1.47", "usb": "6.0.9999.69", "net": "1.8.5.1"}: what could be read, nothing off Windows.
    refresh: a fresh reading now (a send's check); otherwise the last one, renewed in the background when stale."""
    if sys.platform != "win32":
        return {}
    return cached(_probe, refresh)


def cached(probe: Callable[[], dict[str, str]], refresh: bool = False) -> dict[str, str]:
    """probe's last reading: taken now the first time (or when refresh), else the one kept; one older than
    CACHE_SECONDS is returned as it is while a thread takes the next, so the caller never waits for it."""
    with _lock:
        have = "found" in _cache
        if have and not refresh:
            if time.monotonic() - _cache["at"] >= CACHE_SECONDS and not _cache.get("refreshing"):
                _cache["refreshing"] = True
                threading.Thread(target=_renew, args=(probe,), daemon=True, name="apple-driver-probe").start()
            return dict(_cache["found"])
    found = probe()
    with _lock:
        _cache.update(at=time.monotonic(), found=found)
    return dict(found)


def _renew(probe: Callable[[], dict[str, str]]) -> None:
    try:
        found = probe()
    finally:
        with _lock:
            _cache["refreshing"] = False
    with _lock:
        _cache.update(at=time.monotonic(), found=found)


def _probe() -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        program = service_program()
        version = file_version(program) if program else None
        if version:
            found["service"] = version
        for kind, pkg in driver_packages(windows_dir()).items():
            found[kind] = pkg["version"]
    except Exception as e:  # noqa: BLE001 - a probe that fails says nothing changed rather than stopping a send
        log.warning("Apple's driver versions not read: %s: %s", type(e).__name__, e)
    return found


def windows_dir() -> Path:
    return Path(os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT") or r"C:\Windows")


# ---- the driver packages --------------------------------------------------------------------------------------------
def read_inf(path: Path) -> str:
    """An INF file's text: Windows writes them as UTF-16 (with a byte order mark) or in the ANSI code page."""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def parse_inf(text: str) -> dict[str, str] | None:
    """The catalog (lower case, no .cat), version and date in an INF's [Version] section; None without a catalog.
    DriverVer reads "05/19/2017,6.0.9999.69"; CatalogFile may carry a platform (CatalogFile.NTamd64)."""
    section, found = "", dict[str, str]()
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section != "version" or "=" not in line:
            continue
        key, value = (s.strip().strip('"') for s in line.split("=", 1))
        key = key.lower()
        if key.startswith("catalogfile"):
            found.setdefault("catalog", value.lower().removesuffix(".cat"))
        elif key == "driverver":
            date, _, version = (s.strip() for s in value.partition(","))
            found["date"], found["version"] = date, version
    return found if found.get("catalog") and found.get("version") else None


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def driver_packages(windir: Path) -> dict[str, dict[str, str]]:
    """Apple's driver packages in the driver store: {"usb": {"version", "date", "folder":
    "usbaapl64.inf_amd64_<hash>", "name": "usbaapl64"}}. Where an older package is still there too, the newest
    version is the one Windows uses."""
    best: dict[str, dict[str, str]] = {}
    for name, kind in PACKAGES.items():
        for folder in _repository(windir, name):
            try:
                got = parse_inf(read_inf(folder / f"{name}.inf"))
            except OSError as e:
                log.info("%s not read: %s", folder.name, e)
                continue
            if got is None or got["catalog"] != name:
                continue
            pkg = {"version": got["version"], "date": got.get("date", ""), "folder": folder.name, "name": name}
            if kind not in best or _version_key(pkg["version"]) > _version_key(best[kind]["version"]):
                best[kind] = pkg
    return best


def _repository(windir: Path, name: str) -> list[Path]:
    """The driver store's folders for one package name (all its versions still there)."""
    repo = windir / "System32" / "DriverStore" / "FileRepository"
    return sorted(d for d in repo.glob(f"{name}.inf_*") if d.is_dir()) if repo.is_dir() else []


def store_folder(windir: Path, name: str, version: str) -> Path | None:
    """The driver store's folder for a package (FileRepository\\usbaapl64.inf_amd64_<hash>) of this version."""
    for d in _repository(windir, name):
        try:
            got = parse_inf(read_inf(d / f"{name}.inf"))
        except OSError:
            continue
        if got and got["version"] == version:
            return d
    return None


# ---- the service ----------------------------------------------------------------------------------------------------
def service_program() -> Path | None:
    """The Apple Mobile Device Service's program, from its registry entry (ImagePath, quoted, maybe with arguments)."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{SERVICE}") as k:
            image = str(winreg.QueryValueEx(k, "ImagePath")[0])
    except OSError:
        return None
    return program_path(os.path.expandvars(image))


def program_path(image: str) -> Path:
    """The program in a service's command line: "C:\\a b\\x.exe" -arg, or C:\\a\\x.exe -arg."""
    image = image.strip()
    if image.startswith('"'):
        return Path(image[1:].split('"', 1)[0])
    m = re.match(r"(.+?\.exe)\b", image, re.IGNORECASE)
    return Path(m.group(1) if m else image)


def file_version(path: Path) -> str | None:
    """A Windows program's file version (its VS_FIXEDFILEINFO), "20.0.1.47"; None when it has none or can't be read."""
    if sys.platform != "win32":
        return None
    ver = ctypes.WinDLL("version")
    size = ver.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(str(path), 0, size, buf):
        return None
    info, n = ctypes.c_void_p(), ctypes.c_uint()
    if not ver.VerQueryValueW(buf, "\\", ctypes.byref(info), ctypes.byref(n)) or not info.value:
        return None
    words = ctypes.cast(info, ctypes.POINTER(ctypes.c_uint32))  # dwSignature, dwStrucVersion, then the version
    ms, ls = words[2], words[3]
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


# ---- a copy of what worked ------------------------------------------------------------------------------------------
def copy_name(found: dict[str, str]) -> str:
    """The folder a copy of these versions goes in: "usb 6.0.9999.69, net 1.8.5.1, service 20.0.1.47"."""
    return ", ".join(f"{k} {found[k]}" for k in ("usb", "net", "service") if found.get(k))


def keep_copy(
    dest_root: Path,
    windir: Path | None = None,
    found: dict[str, str] | None = None,
    program: Path | None = None,
    with_service: bool = True,
) -> Path | None:
    """Copy the driver packages and the service's program folder now in use into dest_root/<versions>, with
    manifest.json (each file's size and SHA-256, and what could not be copied, and why). Once per set of versions: a
    folder already there is kept as it is. None when there is nothing to copy (no Apple driver found). The service's
    folder is copied whole when it is the service's own; inside an app's package (the Microsoft Store's iTunes, a few
    hundred MB) only the files beside the program are."""
    windir = windir or windows_dir()
    found = versions() if found is None else found
    if with_service and program is None:
        program = service_program()
    name = copy_name(found)
    if not name:
        return None
    dest = dest_root / name
    if (dest / "manifest.json").is_file():
        return dest
    part = dest.with_name(dest.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    sources: list[tuple[str, Path, bool]] = []  # (label, folder, with its subfolders)
    for kind, pkg in driver_packages(windir).items():
        folder = store_folder(windir, pkg["name"], pkg["version"])
        if folder:
            sources.append((f"{kind} driver ({pkg['folder']})", folder, True))
    if with_service and program and program.parent.is_dir():
        sources.append(("service", program.parent, _size(program.parent) <= SERVICE_COPY_MAX))
    manifest: dict[str, Any] = {"versions": found, "made": time.strftime("%Y-%m-%d %H:%M:%S"), "copied": [], "not": []}
    for label, src, deep in sources:
        out = part / label.split(" ")[0]
        for f in sorted(p for p in (src.rglob("*") if deep else src.glob("*")) if p.is_file()):
            rel = f.relative_to(src)
            try:
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out / rel)
                digest = hashlib.sha256((out / rel).read_bytes()).hexdigest()
            except OSError as e:
                manifest["not"].append({"from": str(f), "why": f"{type(e).__name__}: {e}"})
                continue
            manifest["copied"].append(
                {"file": f"{out.name}/{rel.as_posix()}", "from": str(f), "bytes": f.stat().st_size, "sha256": digest}
            )
    (part / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    shutil.rmtree(dest, ignore_errors=True)
    part.rename(dest)
    log.info("kept a copy of Apple's driver (%s): %d files", name, len(manifest["copied"]))
    return dest


def _size(folder: Path) -> int:
    total = 0
    for f in folder.rglob("*"):
        try:
            total += f.stat().st_size if f.is_file() else 0
        except OSError:
            continue
        if total > SERVICE_COPY_MAX:
            break
    return total
