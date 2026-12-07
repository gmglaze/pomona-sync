"""Test stand-in for the iPod (POMONA_FAKE=1), to exercise the app and its UI without a device.

With a backup of a real iPod in the data folder, it imitates that iPod: the newest backup is read, sessions are
recorded and nothing changes, so verdicts read CHECK. Without one (a fresh data folder, or CI), and when the source
checkout's device simulator (tests/sim) is there, a simulated iPod with a few made-up albums stands in: Pomona's own
session code runs against it, changes apply and verdicts read PASS. The simulated iPod lives in memory for as long
as the app runs; the backups taken from it are marked, so they never count as a real iPod's."""

import asyncio
import contextlib
import importlib.util
import shutil
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any, Self

from . import config
from .core import plan
from .core.atcsync import SyncError, itunescdb_info, library_id_from_prefs
from .core.ipodsession import DEVICE_KEYS, Ipod, pull
from .core.models import Log
from .devices import main, store

SIM_MARK = "simulated-ipod.txt"  # in every backup taken from the simulated iPod
RUN_DELAY = 1.5  # seconds a recorded session takes when imitating a backup
_SIMULATOR = Path(__file__).resolve().parent.parent / "tests" / "sim"
_devices: dict[str, Any] = {}  # data folder -> its simulated iPod (tests/sim, loaded at run time: untyped here)


class _Afc:
    async def exists(self, p: str) -> bool:
        return False

    async def get_device_info(self) -> dict[str, int]:
        return {"FSTotalBytes": 256_000_000_000, "FSFreeBytes": 109_000_000_000}


def simulator():
    """The device simulator package (tests/sim) of a source checkout, or None (an installed build has no tests)."""
    if getattr(sys, "frozen", False):
        return None  # an installed build never loads code from beside itself
    loaded = sys.modules.get("sim")
    if loaded is not None and Path(getattr(loaded, "__file__", "") or "").resolve().parent == _SIMULATOR:
        return loaded
    if not (_SIMULATOR / "__init__.py").is_file():
        return None
    name = "pomona_device_simulator"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, _SIMULATOR / "__init__.py", submodule_search_locations=[str(_SIMULATOR)]
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            del sys.modules[name]
            raise
    return sys.modules[name]


def simulated_device() -> Any:  # the simulator's SimDevice
    """This data folder's simulated iPod (made on first use), or None without the simulator."""
    key = str(config.DATA)
    if key not in _devices:
        sim = simulator()
        if sim is None:
            return None
        _devices[key] = sim.build_device(config.WORK, albums=sim.demo_albums())
    return _devices[key]


class SimulatedIpod(Ipod):
    """The real Ipod (its sessions, signing and read-back), connected to the simulated iPod instead of USB. Only the
    connection differs: the simulator's lockdown and AFC objects are used directly, so nothing global is patched (a
    test may be patching pymobiledevice3 itself at the same time). The steps after connecting repeat Ipod's: the
    backup, then the anchor checked against iTunes' copy before anything can be written."""

    def __init__(self, bdir: Path, log: Log, device: Any) -> None:  # device: the simulator's SimDevice
        super().__init__(bdir, log)
        self.sim = device

    async def __aenter__(self) -> Self:
        self.serial = store.FAKE  # the demo mode's iPod, whichever simulated device stands in for it
        self.ld = await self.sim.create_using_usbmux(serial=self.sim.serial, autopair=False, connection_type="USB")
        self.device = {k: self.ld.all_values.get(k) for k in DEVICE_KEYS}
        self._stack = contextlib.AsyncExitStack()
        self.afc = await self._stack.enter_async_context(self.sim.afc_service(self.ld))
        try:
            await pull(self.afc, self.bdir)
            (self.bdir / SIM_MARK).write_text(
                "A backup of the simulated iPod (fake mode), not of a real device.\n", encoding="utf-8"
            )
            self.db = plan.read_db(self.bdir)
            cdb = itunescdb_info((self.bdir / "iTunesCDB").read_bytes())
            self.libid = library_id_from_prefs((self.bdir / "iTunesPrefs").read_bytes())
            self.artdb_next = struct.unpack_from("<I", (self.bdir / "ArtworkDB").read_bytes(), 0x1C)[0]
            self.log(
                f"(test iPod) simulated iPod with {self.db['items']} songs; changes apply, nothing leaves this computer"
            )
            if str(cdb["anchors"]["Media"]) != self.db["anchor"]:
                raise SyncError("iPod and iTunes' copy disagree on the anchor; stopping before any write")
        except BaseException:
            await self._stack.aclose()
            raise
        self.anchor = self.db["anchor"]
        return self

    async def reread(self, settle: float = 0.2) -> Path:  # the simulator needs no wait
        return await super().reread(settle)


class FakeIpod:
    """Imitates an Ipod session from a backup. Its session methods stay unannotated: it covers only part of Ipod (its
    AFC answers two calls), so it can't claim Ipod's type, and callers read it as Ipod (jobs.Manager._ipod)."""

    def __init__(self, bdir: Path, log: Log = print) -> None:
        self.bdir, self.log = Path(bdir), log
        self._sim = None
        self.serial, self.via = store.FAKE, "USB"  # as Ipod's: the demo mode's iPod (devices/store.py)

    async def __aenter__(self):
        from .jobs import latest_backup

        src = latest_backup(main.main()[0])  # the real main iPod's newest backup, imitated
        if src is None or (src / SIM_MARK).exists():
            dev = simulated_device()
            if dev is not None:
                self._sim = SimulatedIpod(self.bdir, self.log, dev)
                return await self._sim.__aenter__()
        if not src:
            raise RuntimeError("no backup to imitate")
        if self.bdir != src:
            shutil.copytree(src, self.bdir, dirs_exist_ok=True)
        self.log(f"(test iPod) backup copied from {src.name}")
        self.db = plan.read_db(self.bdir)
        self.anchor = self.db["anchor"]
        self.artdb_next = 20721
        self.device = {
            "DeviceName": "Test iPod touch",
            "ProductType": "iPod9,1",
            "ProductVersion": "15.8.8",
            "BuildVersion": "19H412",
        }
        self.afc = _Afc()
        self.sessions = []
        self.log(f"iPod {self.device['DeviceName']}: anchor {self.anchor} / iTunes copy {self.anchor}")
        return self

    async def __aexit__(self, *a):
        if self._sim is not None:
            await self._sim.__aexit__(*a)

    async def run(self, ops, assets):
        await asyncio.sleep(RUN_DELAY)
        self.sessions.append(ops)
        self.log(f"(test iPod) session recorded: {len(ops)} operations, {len(assets)} assets; nothing sent")
        return {"uploaded": [], "art": [], "refused": [], "manifest": None}

    async def reread(self, settle=0):
        d = Path(tempfile.mkdtemp(prefix="pomona_fake_"))
        shutil.copytree(self.bdir, d, dirs_exist_ok=True)
        return d
