"""Pomona: our own Music sync sender for the iPod's com.apple.atc service.

A Python port of the session flow documented and implemented by rustunes
(https://github.com/fbiba/rustunes, MIT licence, Copyright (c) the rustunes
authors): docs/02-atc-sync-protocol.md sections 3 to 14. Adapted for an
iPod touch on iOS 15 synced by iTunes for Windows.

Rules kept from rustunes:
- reuse the library identity (LibraryID) and db_info ids that iTunes left;
- sign the exact operation bytes (grappa.py) with a fresh Ready blob per session;
- staging folder must be empty before and after ReadyForSync;
- refuse only ancillary requests for other tracks, with FileError 16.
Our own rule: the Media anchor is kept at the value iTunes' copy expects
(iTunesCDB dataset 11), so iTunes' next attach sees an unchanged iPod.
"""

import asyncio
import datetime
import logging
import plistlib
import random
import string
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, Self, cast

from . import afcread
from .grappa import HOST_REQUEST, FixedHostSession
from .models import Afc, Asset, CdbInfo, Lockdown, Log, Operation, Plist, ServiceConnection, SyncSummary

logger = logging.getLogger(__name__)  # not "log": a session's log is the job's progress lines

STAGING = "iTunes_Control/Sync/Media"
OPFILE = f"{STAGING}/Sync_00000000.plist"
CHUNK = 4 * 1024 * 1024  # an upload's piece: what pymobiledevice3's set_file_contents writes at a time


class SyncError(RuntimeError):
    pass


class DeviceGone(SyncError):
    """The iPod could not be reached as a session opened: nothing was read from it or written to it yet, so the job
    may be tried once more when it is back (jobs.Manager does)."""


TRUST_HINT = (
    "hasn't trusted this computer yet: unlock it and tap Trust "
    "(if Pomona still can't open it after that, unplug it and plug it back in)"
)


class NotTrusted(DeviceGone):
    """The iPod is on the cable but hasn't trusted this computer: its Trust prompt not answered yet, or the trust
    gone from the iPod or from Apple's device service. Pomona never asks for the trust itself; it waits for it
    (2 Dec 2026: after a Trust, Apple's service may only use it once the iPod is plugged in again)."""


SEND_LIMIT = 60.0  # seconds a message to the iPod, or starting its sync service, may take (see ipodsession.TimedAfc)
UNSTAGE_LIMIT = 15.0  # seconds each step of taking a failed session's files out of staging may take
MAX_MESSAGE = 16 * 1024 * 1024  # the most a single message from the iPod may claim to be (they are a few KB)


def library_id_from_prefs(prefs: bytes) -> str:
    if len(prefs) != 1232 or prefs[:4] != b"frpd" or prefs[8] != 1:
        raise SyncError("iTunesPrefs is not the expected configured 1232-byte image")
    cat = struct.unpack_from("<Q", prefs, 0x0C)[0]
    usr = struct.unpack_from("<Q", prefs, 0x14)[0]
    if not cat or not usr or not (cat ^ usr):
        raise SyncError("iTunesPrefs holds no library identity")
    return "%016X" % (cat ^ usr)


def itunescdb_info(cdb: bytes) -> CdbInfo:
    """Root library id and dataset 11 anchors from the host copy iTunes keeps on the iPod."""
    if cdb[:4] != b"mhbd" or struct.unpack_from("<I", cdb, 8)[0] != len(cdb):
        raise SyncError("iTunesCDB root is not valid")
    hl = struct.unpack_from("<I", cdb, 4)[0]
    data = zlib.decompress(cdb[hl:]) if cdb[0xA8] else cdb[hl:]
    off = 0
    anchors: dict[str, int] | None = None
    while off + 16 <= len(data) and data[off : off + 4] == b"mhsd":
        h, tot, typ = struct.unpack_from("<III", data, off + 4)
        if typ == 11:
            anchors = dict(
                zip(("Media", "Ringtone", "VoiceMemo", "Book"), struct.unpack_from("<4I", data, off + h), strict=True)
            )
        off += tot
    if anchors is None:
        raise SyncError("iTunesCDB has no anchor dataset")
    return {
        "library_pid": struct.unpack_from("<q", cdb, 0x48)[0],
        "minor": struct.unpack_from("<I", cdb, 0x10)[0],
        "anchors": anchors,
    }


def _open_local(path: str) -> BinaryIO:
    return open(path, "rb")


def random_pid(taken: set[int]) -> int:
    while True:
        v = random.getrandbits(64)
        if v >= 1000:
            s = v - (1 << 64) if v >= (1 << 63) else v
            if s not in taken:
                taken.add(s)
                return s


class AtcSession:
    """One Media sync session. Use: async with AtcSession(lockdown, afc, ...) as s: await s.run(ops, assets)."""

    def __init__(
        self,
        lockdown: Lockdown,
        afc: Afc,
        *,
        library_id: str,
        anchor: str,
        keep_anchor: str,
        host_name: str,
        host_version: str,
        log: Log,
    ) -> None:
        self.ld, self.afc = lockdown, afc
        self.library_id, self.anchor, self.keep_anchor = library_id, anchor, keep_anchor
        self.host_name, self.host_version, self.log = host_name, host_version, log
        self._svc: ServiceConnection | None = None
        self.frames: list[tuple[str, object, object]] = []  # (direction, command, session) of every message

    @property
    def svc(self) -> ServiceConnection:
        """The atc service connection, open inside async with."""
        if self._svc is None:
            raise SyncError("the sync session is not open")
        return self._svc

    @svc.setter
    def svc(self, connection: ServiceConnection | None) -> None:
        self._svc = connection  # set by __aenter__; a test or the simulator may hand one in directly

    async def __aenter__(self) -> Self:
        self._svc = await asyncio.wait_for(self.ld.start_lockdown_service("com.apple.atc"), SEND_LIMIT)
        return self

    async def __aexit__(self, *exc: object) -> None:
        try:
            await self.svc.close()
        except Exception as e:  # noqa: BLE001 - closing the service on the way out must not hide how the session went
            logger.debug("closing the iPod's sync service: %s: %s", type(e).__name__, e)

    # framing: u32 little-endian length + binary plist (docs 02 section 3.1)
    async def send(self, msg: dict[str, object]) -> None:
        body = plistlib.dumps(msg, fmt=plistlib.FMT_BINARY)
        await asyncio.wait_for(self.svc.sendall(struct.pack("<I", len(body)) + body), SEND_LIMIT)
        self.frames.append(("out", msg.get("Command"), msg.get("Session")))

    async def recv(self, timeout: float) -> Plist:  # noqa: ASYNC109 - the device session API (WP5) takes its wait limits this way
        hdr = await asyncio.wait_for(self.svc.recvall(4), timeout=timeout)
        n = struct.unpack("<I", hdr)[0]
        if n > MAX_MESSAGE:  # a length that can't be right: never read (or hold) that much
            raise SyncError(f"the iPod sent a message of {n} bytes (at most {MAX_MESSAGE} expected); stopping")
        body = await asyncio.wait_for(self.svc.recvall(n), timeout=30)
        msg: Plist = plistlib.loads(body)
        self.frames.append(("in", msg.get("Command"), msg.get("Session")))
        if msg.get("Command") == "Ping":
            await self.send({"Session": msg.get("Session", 0), "Command": "Pong"})
        return msg

    async def until(self, wanted: set[str], timeout: float) -> Plist:  # noqa: ASYNC109 - the device session API (WP5) takes its wait limits this way
        loop = asyncio.get_running_loop()
        t_end = loop.time() + timeout
        while True:
            left = t_end - loop.time()
            if left <= 0:
                raise SyncError(f"timed out waiting for {sorted(wanted)}")
            msg = await self.recv(left)
            c = msg.get("Command")
            if c == "SyncFailed":
                raise SyncError(f"iPod sent SyncFailed: {msg.get('Params')}")
            if c in wanted:
                return msg

    async def staging_empty(self) -> bool:
        try:
            return not [n for n in await self.afc.listdir(STAGING) if n not in (".", "..")]
        except Exception as e:  # noqa: BLE001 - a staging folder that can't be listed counts as not empty: the session refuses to start
            logger.warning("could not list the iPod's staging folder: %s: %s", type(e).__name__, e)
            return False

    async def upload(self, remote: str, local: str, data: bytes | None = None) -> int:
        """Write one audio file to the iPod at remote: data, when the job already holds the file's bytes, else the
        local file, streamed a piece at a time (each piece read off the event loop), never whole in memory. Either
        way the iPod gets the same bytes, in pieces of CHUNK (as pymobiledevice3 11.66 writes data). Returns how
        many bytes were sent."""
        if data is not None:
            await self.afc.set_file_contents(remote, data)
            return len(data)
        sent = 0
        f = await asyncio.to_thread(_open_local, local)
        try:
            handle = await self.afc.fopen(remote, "w")
            try:
                while piece := await asyncio.to_thread(f.read, CHUNK):
                    await self.afc.fwrite(handle, piece)
                    sent += len(piece)
            finally:
                await self.afc.fclose(handle)
        finally:
            f.close()
        return sent

    async def handshake(self) -> FixedHostSession:
        if not await self.staging_empty():
            raise SyncError("staging folder iTunes_Control/Sync/Media is not empty; refusing to start")
        await self.send({"Session": 1, "Command": "Ping"})
        await self.until({"SyncAllowed"}, 10)
        await self.send(
            {
                "Session": 2,
                "Command": "RequestingSync",
                "Params": {
                    "Dataclasses": ["Media", "Book", "Keybag"],
                    "DataclassAnchors": {"Media": self.anchor, "VoiceMemo": "1"},
                    "HostInfo": {
                        "Type": "iTunes",
                        "Version": self.host_version,
                        "WindowsOSVersion": "10.0",
                        "SyncHostName": self.host_name,
                        "LibraryID": self.library_id,
                        "SyncedDataclasses": ["Media"],
                        "SyncedAssetTypes": ["Music"],
                        "Wakeable": 0,
                        "Grappa": HOST_REQUEST,
                    },
                },
            }
        )
        ready = await self.until({"ReadyForSync"}, 30)
        if ready.get("Session") != 2:
            raise SyncError(f"ReadyForSync for another session: {ready.get('Session')}")
        got = ready.get("Params", {}).get("DataclassAnchors", {}).get("Media")
        if got != self.anchor:
            raise SyncError(f"iPod anchor changed under us: expected {self.anchor}, got {got}")
        signer = FixedHostSession(ready["Params"]["DeviceInfo"]["Grappa"])
        if not await self.staging_empty():
            raise SyncError("staging folder filled during handshake; another host is syncing")
        return signer

    async def run(self, operations: list[Operation], assets: dict[str, Asset], revision: int) -> SyncSummary:
        """operations: list of op dicts (update_db_info first).
        assets: {asset_id(str): {"audio": (local_path, permanent_path) or None, "art": cover bytes or None}}.
        Returns a summary dict."""
        signer = await self.handshake()
        op_bytes = plistlib.dumps(
            {
                "revision": revision,
                "timestamp": datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
                "operations": operations,
            },
            fmt=plistlib.FMT_BINARY,
        )
        cig = signer.sign(op_bytes)
        try:
            await self.afc.set_file_contents(OPFILE, op_bytes)
            await self.afc.set_file_contents(OPFILE + ".cig", cig)
            self.log(f"staged operation file: {len(op_bytes)} bytes, {len(operations)} operations, signed")
            return await self._send_assets(assets)
        except Exception:
            await self._unstage()  # else every later session refuses to start on a staging folder not empty
            raise

    async def _unstage(self) -> None:
        """After a session that failed: take our operation file and its signature out of the staging folder again.
        The iPod consumes them when a session finishes; one it stopped leaves them there."""
        for p in (OPFILE + ".cig", OPFILE):
            try:
                if await asyncio.wait_for(self.afc.exists(p), UNSTAGE_LIMIT):
                    await asyncio.wait_for(self.afc.rm(p), UNSTAGE_LIMIT)
            except Exception as e:  # noqa: BLE001 - a dropped connection fails in many ways; the next session's check says so
                logger.warning("could not take %s out of the staging folder: %s: %s", p, type(e).__name__, e)

    async def _send_assets(self, assets: dict[str, Asset]) -> SyncSummary:
        """The rest of a session once the operation file is staged: hand over, then serve the iPod's requests."""
        await self.send(
            {
                "Session": 2,
                "Command": "FinishedSyncingMetadata",
                "Params": {
                    "DataclassAnchors": {"Media": self.keep_anchor, "VoiceMemo": "1"},
                    "SyncTypes": {"Media": 1, "Book": 0, "Keybag": 1},
                },
            }
        )
        summary: SyncSummary = {"uploaded": [], "art": [], "refused": [], "manifest": None}
        while True:
            msg = await self.until({"AssetManifest", "SyncFinished"}, 300)
            if msg["Command"] == "SyncFinished":
                if msg.get("Session") != 2:
                    continue
                return summary
            entries = msg.get("Params", {}).get("AssetManifest", {}).get("Media", [])
            summary["manifest"] = [
                {
                    "id": e.get("AssetID"),
                    "parts": e.get("Variant", {}).get("AssetParts"),
                    "type": e.get("AssetType"),
                    "dl": e.get("IsDownload"),
                }
                for e in entries
            ]
            ours = [e for e in entries if str(e.get("AssetID")) in assets]
            others = [e for e in entries if str(e.get("AssetID")) not in assets]
            for e in ours:  # check every request we can serve before sending anything
                a = assets[str(e["AssetID"])]
                parts = e.get("Variant", {}).get("AssetParts", 0)
                if parts & 1 and not a.get("audio"):
                    raise SyncError(f"iPod asked for audio of {e['AssetID']} but we have none; stopping")
                if parts & 2 and not a.get("art"):
                    raise SyncError(f"iPod asked for artwork of {e['AssetID']} but we have none; stopping")
                if not parts & 3:
                    raise SyncError(f"unexpected request {parts} for our own asset {e['AssetID']}; stopping")
            for e in ours:  # our own first (docs 02 section 12.4); genius bit (4) on top is accepted and ignored
                aid = str(e["AssetID"])
                a = assets[aid]
                parts = e["Variant"]["AssetParts"]
                art = cast(bytes, a["art"])  # there whenever it is asked for (checked above)
                if parts & 2:  # cover goes first, unchanged, at Airlock/Media/Artwork/<AssetID> (docs 02 section 12.3)
                    if not await self.afc.exists("Airlock/Media/Artwork"):
                        await self.afc.makedirs("Airlock/Media/Artwork")
                    ap = f"Airlock/Media/Artwork/{aid}"
                    await self.afc.set_file_contents(ap, art)
                    if await afcread.read_file(self.afc, ap) != art:
                        raise SyncError(f"cover read-back mismatch for {aid}")
                    summary["art"].append({"id": aid, "bytes": len(art)})
                if parts & 1:
                    local, permanent = cast(tuple[str, str], a["audio"])  # likewise
                    ext = Path(local).suffix.lower()
                    tmp, final = f"Airlock/Media/{aid}{ext}", f"Airlock/Media/{aid}"
                    size = await self.upload(tmp, local, a.get("data"))
                    st = await self.afc.stat(tmp)
                    if int(st.get("st_size", -1)) != size:
                        raise SyncError(f"upload size mismatch for {aid}")
                    await self.afc.rename(tmp, final)
                    path = permanent
                    summary["uploaded"].append({"id": aid, "bytes": size, "path": permanent})
                    self.log(f"uploaded {Path(local).name} -> {permanent}" + (" with cover" if parts & 2 else ""))
                else:
                    path = ""  # artwork-only completion uses an empty path
                    self.log(f"cover sent for {aid} ({len(art)} bytes)")
                await self.send(
                    {
                        "Session": 2,
                        "Command": "FileComplete",
                        "Params": {"AssetID": aid, "Dataclass": "Media", "AssetPath": path},
                    }
                )
            for e in others:  # ancillary or unrelated requests: decline, recoverable code 16
                await self.send(
                    {
                        "Session": 2,
                        "Command": "FileError",
                        "Params": {
                            "AssetID": str(e.get("AssetID")),
                            "Dataclass": "Media",
                            "ErrorCode": 16,
                            "ErrorIsVisible": False,
                        },
                    }
                )
                summary["refused"].append(
                    {"id": str(e.get("AssetID")), "parts": e.get("Variant", {}).get("AssetParts")}
                )


def permanent_path(taken_paths: set[str]) -> str:
    while True:
        folder, name = random.randrange(50), "".join(random.choice(string.ascii_uppercase) for _ in range(4))
        p = f"iTunes_Control/Music/F{folder:02d}/{name}.mp3"
        if p.lower() not in taken_paths:
            taken_paths.add(p.lower())
            return p
