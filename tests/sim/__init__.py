"""Device simulator (review contract C7): a simulated iPod touch, so every device job runs end to end without one.

    dev = build_device(tmp_path, albums=[{"album": "Album One", "album_artist": "Example Artist",
                                          "tracks": ["First Song", "Second Song"]}])
    plug_in(monkeypatch, dev)          # pomona.core.ipodsession.Ipod now finds this device on USB
    jobs.Manager().run_now(job)        # the app's real jobs, sessions and checks
    dev.tracks()                       # what the iPod's database holds now

The pytest fixture sim_ipod (tests/conftest.py) does the first two steps with an empty library.

What is real and what is simulated: Pomona's code runs unchanged (ipodsession, atcsync with its signing, plan,
syncplan, library, jobs). The device's side is scripted: its files are held in memory (sim.afc), its database is a
real SQLite file pair built from the schema of a real iPod touch (sim.medialib), and its sync service answers in the
order the iPod does and applies what it is sent (sim.atc). Only made-up names are used; audio is the silent fixture.
Nothing here imports pytest, so the app's fake mode (pomona/fakeipod.py) can use it in a source checkout."""

from pathlib import Path

from .device import FakeLockdown, MuxDevice, SimDevice
from .media import FIXTURE, album_folder, jpeg, make_track, song_bytes, song_frames

__all__ = [
    "FIXTURE",
    "FakeLockdown",
    "MuxDevice",
    "SimDevice",
    "album_folder",
    "build_device",
    "demo_albums",
    "jpeg",
    "make_track",
    "plug_in",
    "plug_in_many",
    "song_bytes",
    "song_frames",
]


def build_device(tmp_path, albums=(), **options) -> SimDevice:
    """A new simulated iPod with the given albums on it (each a dict of SimDevice.add_album's arguments).
    options go to SimDevice: name, anchor, itunes_anchor (iTunes' copy of the anchor, to make them disagree), seed,
    wal, compressed_cdb, artwork_next."""
    dev = SimDevice(Path(tmp_path) / "simulated_ipod", **options)
    for spec in albums:
        dev.add_album(**spec)
    dev.tree.log.clear()
    return dev


class Bus:
    """Several simulated iPods connected at once: listing shows them all, and opening one by its serial reaches it."""

    def __init__(self, devices):
        self.devices = list(devices)

    async def list_devices(self, *a, **k) -> list:
        found = []
        for d in self.devices:
            found += [m for m in await d.list_devices() if m.serial == d.serial]
        return found

    async def create_using_usbmux(self, serial=None, *a, **k):
        dev = next((d for d in self.devices if d.serial == serial), None)
        if dev is None:
            raise ConnectionError(f"no device {serial}")
        return await dev.create_using_usbmux(serial, *a, **k)

    @staticmethod
    def afc_service(lockdown=None, *a, **k):
        return lockdown.dev.afc_service(lockdown)


def plug_in_many(monkeypatch, *devices: SimDevice) -> Bus:
    """plug_in for several iPods at once (each built with its own serial)."""
    from pymobiledevice3 import lockdown, usbmux
    from pymobiledevice3.services import afc

    bus = Bus(devices)
    for module, name, value in (
        (usbmux, "list_devices", bus.list_devices),
        (lockdown, "create_using_usbmux", bus.create_using_usbmux),
        (afc, "AfcService", bus.afc_service),
    ):
        monkeypatch.setattr(module, name, value)
    from pomona.core import ipodsession

    real = ipodsession.Ipod.reread

    async def reread(self, settle: float = 0.0):
        return await real(self, 0.0)

    monkeypatch.setattr(ipodsession.Ipod, "reread", reread)
    return bus


def plug_in(monkeypatch, device: SimDevice) -> SimDevice:
    """Point pymobiledevice3's USB, lockdown and AFC entry points at the device for one test (undone after it), and
    skip the few seconds a real iPod needs to settle before its database is read back."""
    for module, name, value in device.patches():
        monkeypatch.setattr(module, name, value)
    from pomona.core import ipodsession

    real = ipodsession.Ipod.reread

    async def reread(self, settle: float = 0.0):
        return await real(self, 0.0)

    monkeypatch.setattr(ipodsession.Ipod, "reread", reread)
    return device


def demo_albums() -> list:
    """A small made-up library for the app's fake mode: covers, a song without one, plays, and a title marked EXPLICIT
    that the iPod doesn't flag yet, so every job has something to do."""
    return [
        {
            "album": "Album One",
            "album_artist": "Example Artist",
            "genre": "Pop",
            "year": 2024,
            "tracks": [{"title": "First Song", "plays": 3}, "Second Song", "Third Song"],
        },
        {
            "album": "Album Two",
            "album_artist": "Another Artist",
            "genre": "Rock",
            "year": 2023,
            "cover": None,
            "tracks": ["Opening Number", {"title": "Loud Song EXPLICIT", "plays": 1}],
        },
        {
            "album": "Album Three",
            "album_artist": "Example Artist",
            "genre": "Electronic",
            "year": 2025,
            "tracks": [{"title": "Third Album Song (feat. Guest Singer)", "artist": "Example Artist"}, "Closing Song"],
        },
    ]
