"""Shared iPod connection for Pomona (upload, replace, remove):
find the one USB iPod, back up its music database, check the sync anchor against iTunes' copy, and hand out
signed sync sessions that never move the anchor."""

import asyncio
import contextlib
import inspect
import os
import shutil
import socket
import struct
import tempfile
from pathlib import Path
from typing import Any, Self, cast

from . import afcread, plan
from .atcsync import TRUST_HINT, AtcSession, DeviceGone, NotTrusted, SyncError, itunescdb_info, library_id_from_prefs
from .models import Afc, Asset, IpodDb, Lockdown, Log, Operation, SyncSummary

FILES = [
    "iTunes_Control/iTunes/MediaLibrary.sqlitedb",
    "iTunes_Control/iTunes/MediaLibrary.sqlitedb-wal",
    "iTunes_Control/iTunes/MediaLibrary.sqlitedb-shm",
    "iTunes_Control/iTunes/iTunesCDB",
    "iTunes_Control/iTunes/iTunesPrefs",
    "iTunes_Control/iTunes/iTunesPrefs.plist",
    "iTunes_Control/Artwork/ArtworkDB",
]
# Written by a computer's first music sync (iTunes or the Apple Devices app): a device whose music has only ever come
# from the store or the cloud has none of them (an iPhone on iOS 27, 4 Dec 2026). Its music can be read without them;
# nothing is written to it until it has them (Ipod.set_up), as a sync's anchor and library id come from them.
SYNC_FILES = frozenset(FILES[3:])
OPTIONAL = SYNC_FILES | {FILES[1], FILES[2]}  # and the database's journal files, absent while it is checkpointed


def kind_of(product_type: object) -> str:
    """The kind of device (iPhone, iPad or iPod) from its product type ("iPhone18,1"): what messages call it."""
    t = str(product_type or "")
    return "iPhone" if t.startswith("iPhone") else "iPad" if t.startswith("iPad") else "iPod"


def not_set_up(kind: str) -> str:
    """Why nothing can be sent to a device no computer has synced music to, and what to do."""
    return (
        f"this {kind} has never had music synced from a computer, so it lacks the files a sync works from "
        f"(iTunesCDB). Sync it once with the Apple Devices app or iTunes (Music, Sync music, one album), "
        f"then read it again here: after that, Pomona can send to it."
    )


CALL_LIMIT = 120.0  # seconds any one call to the iPod's file service may take: a read, a piece of an upload, a rename


class TimedAfc:
    """The iPod's file service with a time limit on every call (CALL_LIMIT, read when the call is made). An iPod on
    Wi-Fi that goes to sleep mid-session can leave a connection that neither answers nor closes: on 3 Dec 2026 a
    send to one hung after its last upload for over half an hour, holding every other job and the update behind it.
    A call past the limit raises TimeoutError, which a session counts as the connection lost (_connection_lost)."""

    def __init__(self, afc: Any, limit: float | None = None) -> None:
        self._afc, self._limit = afc, limit

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._afc, name)
        if not inspect.iscoroutinefunction(attr):
            return attr

        async def timed(*a: Any, **k: Any) -> Any:
            limit = CALL_LIMIT if self._limit is None else self._limit
            try:
                return await asyncio.wait_for(attr(*a, **k), limit)
            except TimeoutError:
                raise TimeoutError(
                    f"the iPod didn't answer ({name}) within {limit:g} s; an iPod on Wi-Fi may have gone to sleep"
                ) from None

        return timed


async def pull(afc: Afc, d: Path) -> None:
    """Copy the iPod's database files into d. They go first into a folder beside it (d.part), each file's size
    checked against the iPod's own count, and that folder takes d's place only once all are in: a pull cut short
    (a cable pulled, say) never leaves a copy that looks whole. Each file (the database can be tens of MB) is written
    off the event loop, so the device connection is served meanwhile."""
    part = d.with_name(d.name + PART)
    await asyncio.to_thread(shutil.rmtree, part, True)
    await asyncio.to_thread(part.mkdir, parents=True)
    for f in FILES:
        if f in OPTIONAL and not await afc.exists(f):
            continue
        data = await _read_whole(afc, f)
        await asyncio.to_thread((part / Path(f).name).write_bytes, data)
    await asyncio.to_thread(_swap_in, part, d)


PART, OLD = ".part", ".old"  # the folders a pull fills and replaces (never taken for a copy of the database)


def _connection_lost() -> tuple[type[BaseException], ...]:
    """The errors that mean the connection to the iPod is gone: the operating system's, and pymobiledevice3's own
    (which aren't ConnectionError: seen 30 Nov 2026 as ConnectionTerminatedError, an iPod on Wi-Fi dropping off
    mid-read)."""
    from pymobiledevice3 import exceptions as x

    return (
        ConnectionError,  # reset, refused, aborted
        TimeoutError,
        x.ConnectionTerminatedError,
        x.ConnectionFailedError,
        x.DeviceNotFoundError,
        x.NoDeviceConnectedError,
    )


async def _read_whole(afc: Afc, f: str) -> bytes:
    """One file off the iPod, its size checked against the iPod's own count. A file that changed as it was read (a
    song played on the iPod meanwhile) is read once more before giving up."""
    for _ in (1, 2):
        data = await afcread.read_file(afc, f)
        size = int((await afc.stat(f)).get("st_size", -1))  # still the size it was read at: it didn't change meanwhile
        if size == len(data):
            return data
    raise SyncError(f"{f} read as {len(data)} bytes but the iPod counts {size}; try again")


def _swap_in(part: Path, d: Path) -> None:
    """part takes d's place (d may hold an earlier read, as snapshot/db does)."""
    old = d.with_name(d.name + OLD)
    shutil.rmtree(old, ignore_errors=True)
    if d.exists():
        d.rename(old)
    part.rename(d)
    shutil.rmtree(old, ignore_errors=True)


class Ipod:
    """async with Ipod(backup_dir, log) as ip: ip.db, ip.bdir, ip.session(), await ip.reread()"""

    # set when the session opens (__aenter__)
    ld: Lockdown
    afc: Afc
    device: dict[str, object]  # DeviceName, ProductType, ProductVersion, as lockdown gives them
    db: IpodDb
    libid: str
    artdb_next: int  # ArtworkDB's next record id
    anchor: str

    set_up = True  # a computer has synced music to it (its sync files are there): writes allowed (_open)

    def __init__(self, backup_dir: Path, log: Log = print) -> None:
        self.bdir, self.log = Path(backup_dir), log
        self.serial = ""  # the UDID of the iPod the session opened
        self.via = "USB"  # how: "USB" or "Wi-Fi"

    def _reachable(self, devs: list[Any]) -> list[Any]:
        """The listed devices a session may open: here, those on USB. The app's Ipod adds the main iPod over Wi-Fi
        when Settings allow it and it isn't plugged in."""
        return [x for x in devs if str(x.connection_type).upper().startswith("USB")]

    def _pick(self, found: list[Any]) -> Any:
        """The device to open: here, the only one there is. The app's Ipod (pomona/devices/session.py) picks its main
        iPod instead, so another iPod is never opened."""
        if len(found) != 1:
            raise SyncError(f"expected one USB device, found {len(found)}")
        return found[0]

    def _opened(self, serial: str) -> None:
        """Called once the device is open (self.device is set); the app's Ipod remembers its main iPod here."""

    async def __aenter__(self) -> Self:
        from pymobiledevice3 import usbmux
        from pymobiledevice3.lockdown import create_using_usbmux

        try:
            devs = await usbmux.list_devices()
        except Exception as e:
            raise SyncError(
                "can't reach Apple's device service (Apple Mobile Device Service, installed with iTunes). "
                f"Restart Windows or start the service, then try again. ({type(e).__name__}: {e})"
            ) from e
        found = self._reachable(devs)
        if not found:
            raise DeviceGone("no iPod is connected")
        dev = self._pick(found)
        serial = self.serial = dev.serial
        kind = str(dev.connection_type)  # "USB", or "Network" over Wi-Fi: the same serial can be listed both ways
        self.via = "USB" if kind.upper().startswith("USB") else "Wi-Fi"
        gone = _connection_lost()
        opening: tuple[type[BaseException], ...] = (*gone, OSError)
        try:
            self.ld = await asyncio.wait_for(
                create_using_usbmux(serial=serial, autopair=False, connection_type=kind), CALL_LIMIT
            )
        except opening as e:  # gone again between the listing and the connection
            raise DeviceGone(f"the iPod went away as the session opened ({type(e).__name__}: {e})") from e
        if getattr(self.ld, "paired", True) is False:  # listed and opened, but no trust to start a session with
            raise NotTrusted(f"the iPod {TRUST_HINT}")
        self.device = {k: self.ld.all_values.get(k) for k in ("DeviceName", "ProductType", "ProductVersion")}
        self._opened(serial)
        self._stack = contextlib.AsyncExitStack()
        try:
            await self._open()
        except gone as e:  # lost while only reading (an iPod on Wi-Fi going to sleep): nothing was written
            # (an error of this PC's own disk, an OSError, still stops the job as it is)
            await self._stack.aclose()
            raise DeviceGone(f"the iPod went away as the session opened ({type(e).__name__}: {e})") from e
        except BaseException:
            await self._stack.aclose()  # the file service, and anything else opened, is closed on the way out
            raise
        return self

    async def _open(self) -> None:
        """Inside the session's exit stack: the file service, the backup of the database, and the checks on it."""
        from pymobiledevice3.services.afc import AfcService

        self.afc = cast(Afc, TimedAfc(await self._stack.enter_async_context(AfcService(self.ld))))
        await pull(self.afc, self.bdir)
        self.log(f"backup saved to {self.bdir.name}")
        self.db = plan.read_db(self.bdir)
        if not (self.bdir / "iTunesCDB").is_file():  # never synced from a computer: read only
            self.set_up = False
            self.libid, self.artdb_next, self.anchor = "", 0, self.db["anchor"]  # unused: run() refuses
            self.log(f"{self.kind} {self.device['DeviceName']}: no music synced from a computer yet; read only")
            return
        cdb = itunescdb_info((self.bdir / "iTunesCDB").read_bytes())
        self.libid = library_id_from_prefs((self.bdir / "iTunesPrefs").read_bytes())
        self.artdb_next = struct.unpack_from("<I", (self.bdir / "ArtworkDB").read_bytes(), 0x1C)[0]
        self.log(
            f"iPod {self.device['DeviceName']}{' over Wi-Fi' if self.via == 'Wi-Fi' else ''}: "
            f"anchor {self.db['anchor']} / iTunes copy {cdb['anchors']['Media']}"
        )
        if str(cdb["anchors"]["Media"]) != self.db["anchor"]:
            raise SyncError("iPod and iTunes' copy disagree on the anchor; stopping before any write")
        self.anchor = self.db["anchor"]

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    def session(self) -> AtcSession:
        return AtcSession(
            self.ld,
            self.afc,
            library_id=self.libid,
            anchor=self.anchor,
            keep_anchor=self.anchor,
            log=self.log,
            host_name=os.environ.get("POMONA_HOST_NAME") or socket.gethostname().lower(),
            host_version="12.13.12.3",
        )

    @property
    def kind(self) -> str:
        return kind_of((getattr(self, "device", None) or {}).get("ProductType"))

    async def run(self, ops: list[Operation], assets: dict[str, Asset]) -> SyncSummary:
        if not self.set_up:  # pipeline.run refuses first; this is the last line before anything is written
            raise SyncError(not_set_up(self.kind))
        async with self.session() as s:
            return await s.run(ops, assets, revision=int(self.anchor) + 1)

    async def reread(self, settle: float = 4.0) -> Path:
        """Pull a fresh copy of the database after a session; returns its folder (caller removes it)."""
        await asyncio.sleep(settle)
        d = Path(tempfile.mkdtemp(prefix="pomona_"))
        await pull(self.afc, d)
        return d
