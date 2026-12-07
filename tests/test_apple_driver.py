"""Apple's driver on this PC (pomona/devices/appledriver.py): its versions read from the INF files Windows installed,
the driver store's folder of each package, and the copy kept of what a good send used. Windows is stood in for by a
folder laid out as Windows lays it out (INF, System32/DriverStore/FileRepository); the INF texts are as found on a
PC with the Microsoft Store's iTunes 12.13.9 (4 Dec 2026)."""

import json
import sys
from pathlib import Path

import pytest

from pomona.devices import appledriver

USB_INF = """; usbaapl64.inf
[Version]
Signature="$WINDOWS NT$"
Class=USB
Provider=%AAPL%
DriverVer=05/19/2017,6.0.9999.69
CatalogFile=USBAAPL64.CAT

[Strings]
AAPL="Apple, Inc."
"""
NET_INF = """[Version]
Signature   = "$Windows NT$"
Provider    = %Aapl%
DriverVer=07/15/2013,1.8.5.1
CatalogFile = netaapl64.cat
"""
OTHER_INF = """[Version]
Provider=%HP%
DriverVer=01/02/2024,61.1.2.3
CatalogFile=hpdriver.cat
"""


def windows(tmp_path: Path, infs: dict[str, str], utf16: tuple[str, ...] = ()) -> Path:
    """A stand-in for C:\\Windows: oem INF files in INF, and each Apple package's folder in the driver store."""
    w = tmp_path / "Windows"
    (w / "INF").mkdir(parents=True)
    repo = w / "System32" / "DriverStore" / "FileRepository"
    repo.mkdir(parents=True)
    for name, text in infs.items():
        data = b"\xff\xfe" + text.encode("utf-16-le") if name in utf16 else text.encode("cp1252")
        (w / "INF" / name).write_bytes(data)
        got = appledriver.parse_inf(text)
        if got:
            d = repo / f"{got['catalog']}.inf_amd64_{abs(hash(name)) % 10**12:012d}"
            d.mkdir()
            (d / f"{got['catalog']}.inf").write_bytes(data)
            (d / f"{got['catalog']}.sys").write_bytes(b"driver " + got["version"].encode())
            (d / f"{got['catalog']}.cat").write_bytes(b"catalog")
    return w


def test_an_inf_gives_its_catalog_version_and_date():
    assert appledriver.parse_inf(USB_INF) == {"catalog": "usbaapl64", "date": "05/19/2017", "version": "6.0.9999.69"}
    assert appledriver.parse_inf(NET_INF)["version"] == "1.8.5.1"  # spaces around = as Apple writes it
    assert appledriver.parse_inf("[Strings]\nCatalogFile=x.cat\nDriverVer=1/1/2020,1.0") is None  # not [Version]
    assert appledriver.parse_inf("[Version]\nCatalogFile.NTamd64 = Foo.CAT ; x\nDriverVer = 1/1/2020, 2.0.0.1")[
        "catalog"
    ] == ("foo")


def test_apples_packages_are_found_among_the_others_utf16_ones_too(tmp_path):
    w = windows(tmp_path, {"oem3.inf": OTHER_INF, "oem12.inf": USB_INF, "oem40.inf": NET_INF}, utf16=("oem40.inf",))
    got = appledriver.driver_packages(w)
    assert {k: (v["version"], v["date"], v["name"]) for k, v in got.items()} == {
        "usb": ("6.0.9999.69", "05/19/2017", "usbaapl64"),
        "net": ("1.8.5.1", "07/15/2013", "netaapl64"),
    }
    assert got["usb"]["folder"].startswith("usbaapl64.inf_amd64_") and got["net"]["folder"].startswith("netaapl64.inf_")


def test_the_newest_of_two_packages_is_the_one_windows_uses(tmp_path):
    newer = USB_INF.replace("05/19/2017,6.0.9999.69", "03/01/2026,486.0.0.0")
    w = windows(tmp_path, {"oem12.inf": USB_INF, "oem51.inf": newer})
    pkg = appledriver.driver_packages(w)["usb"]
    assert pkg["version"] == "486.0.0.0" and pkg["folder"].startswith("usbaapl64.inf_amd64_")
    folder = appledriver.store_folder(w, "usbaapl64", "486.0.0.0")
    assert folder and (folder / "usbaapl64.sys").read_bytes() == b"driver 486.0.0.0"
    assert appledriver.store_folder(w, "usbaapl64", "1.2.3.4") is None


@pytest.mark.parametrize(
    "image, program",
    [
        (
            r'"C:\Program Files\Common Files\Apple\Mobile Device Support\AppleMobileDeviceService.exe" -k',
            r"C:\Program Files\Common Files\Apple\Mobile Device Support\AppleMobileDeviceService.exe",
        ),
        (r"C:\Apple\AppleMobileDeviceService.exe -run", r"C:\Apple\AppleMobileDeviceService.exe"),
    ],
)
def test_the_services_program_is_read_from_its_command_line(image, program):
    assert str(appledriver.program_path(image)) == program


def test_a_copy_of_the_driver_in_use_is_kept_once_with_a_manifest(tmp_path):
    w = windows(tmp_path, {"oem12.inf": USB_INF, "oem40.inf": NET_INF})
    service = tmp_path / "Mobile Device Support"
    (service / "x.resources").mkdir(parents=True)
    (service / "AppleMobileDeviceService.exe").write_bytes(b"service")
    (service / "x.resources" / "Info.plist").write_bytes(b"plist")
    found = {"usb": "6.0.9999.69", "net": "1.8.5.1", "service": "20.0.1.47"}
    dest = appledriver.keep_copy(
        tmp_path / "copies", windir=w, found=found, program=service / "AppleMobileDeviceService.exe"
    )
    assert dest and dest.name == "usb 6.0.9999.69, net 1.8.5.1, service 20.0.1.47"
    m = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    files = {f["file"] for f in m["copied"]}
    assert {"usb/usbaapl64.inf", "usb/usbaapl64.sys", "usb/usbaapl64.cat", "net/netaapl64.sys"} <= files
    assert {"service/AppleMobileDeviceService.exe", "service/x.resources/Info.plist"} <= files
    assert m["versions"] == found and m["not"] == []
    sys_entry = next(f for f in m["copied"] if f["file"] == "usb/usbaapl64.sys")
    assert (dest / "usb" / "usbaapl64.sys").read_bytes() == b"driver 6.0.9999.69" and len(sys_entry["sha256"]) == 64
    (dest / "usb" / "usbaapl64.sys").write_bytes(b"changed")  # a second good send with the same versions: kept as is
    assert appledriver.keep_copy(tmp_path / "copies", windir=w, found=found, with_service=False) == dest
    assert (dest / "usb" / "usbaapl64.sys").read_bytes() == b"changed"
    assert not list((tmp_path / "copies").glob("*.part"))


def test_inside_an_apps_package_only_the_files_beside_the_service_are_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(appledriver, "SERVICE_COPY_MAX", 10)
    w = windows(tmp_path, {"oem12.inf": USB_INF})
    package = tmp_path / "AppleInc.iTunes_12139"
    (package / "iTunes").mkdir(parents=True)
    (package / "AppleMobileDeviceService.exe").write_bytes(b"service")
    (package / "iTunes" / "iTunes.exe").write_bytes(b"a large app" * 10)
    dest = appledriver.keep_copy(
        tmp_path / "copies", windir=w, found={"usb": "6.0.9999.69"}, program=package / "AppleMobileDeviceService.exe"
    )
    files = {f["file"] for f in json.loads((dest / "manifest.json").read_text(encoding="utf-8"))["copied"]}
    assert "service/AppleMobileDeviceService.exe" in files and not any("iTunes.exe" in f for f in files)


def test_nothing_is_copied_without_an_apple_driver(tmp_path):
    assert appledriver.keep_copy(tmp_path / "copies", windir=tmp_path, found={}, with_service=False) is None
    assert not (tmp_path / "copies").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="off Windows only")
def test_off_windows_there_is_no_service_to_read():
    assert appledriver.service_program() is None and appledriver.file_version(Path("x.exe")) is None


def test_the_window_gets_the_last_reading_while_a_stale_one_is_renewed_in_the_background(monkeypatch):
    import threading
    import time

    monkeypatch.setattr(appledriver, "_cache", {})
    readings = iter([{"usb": "1"}, {"usb": "2"}, {"usb": "3"}])
    taken, renewed = [], threading.Event()

    def probe():
        taken.append(1)
        out = next(readings)
        if len(taken) == 2:
            renewed.set()
        return out

    assert appledriver.cached(probe) == {"usb": "1"} and len(taken) == 1  # the first reading is taken now
    assert appledriver.cached(probe) == {"usb": "1"} and len(taken) == 1  # then kept
    monkeypatch.setattr(appledriver, "CACHE_SECONDS", 0.0)
    assert appledriver.cached(probe) == {"usb": "1"}  # stale: still returned at once, renewed in the background
    assert renewed.wait(5)
    end = time.time() + 5
    while appledriver._cache.get("refreshing") and time.time() < end:
        time.sleep(0.01)
    monkeypatch.setattr(appledriver, "CACHE_SECONDS", 60.0)
    assert appledriver.cached(probe) == {"usb": "2"}
    assert appledriver.cached(probe, refresh=True) == {"usb": "3"}  # a send's check reads now
