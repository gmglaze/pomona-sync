"""Test stand-in for the iPod (POMONA_FAKE=1): reads the latest real backup, records sessions, changes nothing.
Used only to exercise the app and its UI without a device; its verdicts read CHECK because nothing really changes."""
import asyncio, shutil, tempfile
from pathlib import Path

from .core import plan


class _Afc:
    async def exists(self, p): return False
    async def get_device_info(self): return {"FSTotalBytes": 256_000_000_000, "FSFreeBytes": 109_000_000_000}


class FakeIpod:
    def __init__(self, bdir, log=print):
        self.bdir, self.log = Path(bdir), log

    async def __aenter__(self):
        from .jobs import latest_backup
        src = latest_backup()
        if not src: raise RuntimeError("no backup to imitate")
        if self.bdir != src:
            shutil.copytree(src, self.bdir, dirs_exist_ok=True)
        self.log(f"(test iPod) backup copied from {src.name}")
        self.db = plan.read_db(self.bdir); self.anchor = self.db["anchor"]; self.artdb_next = 20721
        self.device = {"DeviceName": "Test iPod touch", "ProductType": "iPod9,1", "ProductVersion": "15.8.8"}
        self.afc = _Afc(); self.sessions = []
        self.log(f"iPod {self.device['DeviceName']}: anchor {self.anchor} / iTunes copy {self.anchor}")
        return self

    async def __aexit__(self, *a): pass

    async def run(self, ops, assets):
        await asyncio.sleep(1.5)
        self.sessions.append(ops)
        self.log(f"(test iPod) session recorded: {len(ops)} operations, {len(assets)} assets; nothing sent")
        return {"uploaded": [], "art": [], "refused": [], "manifest": None}

    async def reread(self, settle=0):
        d = Path(tempfile.mkdtemp(prefix="pomona_fake_")); shutil.copytree(self.bdir, d, dirs_exist_ok=True); return d
