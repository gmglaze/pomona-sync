"""The device side of a com.apple.atc Media sync session, scripted: the messages Pomona's AtcSession expects
(pomona/core/atcsync.py), in the order the iPod sends them.

  host                                   simulated iPod
  Ping                          ->       Ping (Pomona answers Pong), SyncAllowed
  RequestingSync (LibraryID, anchor) ->  ReadyForSync (its anchor, a fresh Grappa blob)
  (op file and .cig staged)
  FinishedSyncingMetadata (anchor) ->    checks the signature, applies the operations to its database,
                                         AssetManifest (audio and covers it needs), or SyncFinished if none
  FileComplete / FileError per asset ->  files each upload; SyncFinished once every request is answered

The signature is checked on the device side independently of pomona/core/grappa.py: the blob's secret is the
simulator's own, and the expected .cig is computed here from the published calculation (rustunes docs 02 section
11.4), so a change to Pomona's signing that a real iPod would refuse fails here too.

Faults a test can switch on (SimDevice attributes): fail_at ("RequestingSync" or "FinishedSyncingMetadata"),
anchor_on_ready (the anchor ReadyForSync reports), fill_staging_on_request (another host stages a file during the
handshake), extra_requests (asset ids of other tracks the iPod also asks for), genius_bit (bit 4 on every request),
manifest_batch (requests sent a few at a time), unplug_after ("AssetManifest": the cable is pulled once the iPod has
asked for the uploads)."""

import hashlib
import hmac
import plistlib
import posixpath
import re
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .medialib import ARTWORK_ROOT, OpError

STAGING = "iTunes_Control/Sync/Media"
OPFILE = f"{STAGING}/Sync_00000000.plist"
AIRLOCK = "Airlock/Media"
PERMANENT = re.compile(r"^iTunes_Control/Music/F\d\d/[A-Z]{4}\.mp3$")
# the published constants of the Grappa calculation (see the module docstring)
_REPLY_KEY = b"\x95" * 16
_WRAP_KEY = bytes.fromhex("7776eb98ab6ce602e8e892e41ba7e915")
_KEY_XOR = bytes.fromhex("c6c7c4c5cacbc8c9cecfcccdb2b3b0b1")
_TAG_XOR = bytes.fromhex("f9fafbfcfdfefff0f1f2f3f4f5f6f7e8e9eaebec")


class Grappa:
    """This session's secret: the 83-byte Ready blob sent to the host, and the .cig the host must produce."""

    def __init__(self, rng):
        self.secret = rng.randbytes(64)
        iv = rng.randbytes(16)
        enc = Cipher(algorithms.AES(_REPLY_KEY), modes.CBC(iv)).encryptor()
        self.blob = b"\x01\x01" + iv + b"\x40" + enc.update(self.secret) + enc.finalize()
        d = self.secret
        k = bytes(d[1 + i] ^ d[39 + i] ^ _KEY_XOR[i] for i in range(16))
        wrap = Cipher(algorithms.AES(_WRAP_KEY), modes.ECB()).encryptor()
        self.key = wrap.update(k) + wrap.finalize()
        self.mask = bytes(d[18 + i] ^ _TAG_XOR[i] for i in range(20))

    def expected(self, op_bytes: bytes) -> bytes:
        tag = hmac.new(self.key, op_bytes, hashlib.sha1).digest()
        return b"\x01" + bytes(t ^ m for t, m in zip(tag, self.mask, strict=True))


class Session:
    """What one session did, for tests to look at (SimDevice.sessions)."""

    def __init__(self):
        self.frames, self.ops, self.revision, self.anchor_sent = [], None, None, None
        self.requested, self.completed, self.refused = {}, [], []
        self.signature_ok, self.result, self.pongs, self.closed = None, None, 0, False

    def commands(self, direction=None) -> list:
        return [c for d, c in self.frames if direction in (None, d)]


class FakeAtc:
    """The com.apple.atc service of the simulated iPod: async sendall / recvall / close, like a lockdown service."""

    def __init__(self, device):
        self.dev, self.tree = device, device.tree
        self.s = Session()
        device.sessions.append(self.s)
        self._in, self._out = bytearray(), bytearray()
        self.grappa, self.keep_anchor, self.pending, self.batches = None, None, {}, []

    # ---- the socket ---------------------------------------------------------------------------------------------
    async def sendall(self, data: bytes):
        if not self.dev.connected():
            raise ConnectionResetError("the simulated iPod was unplugged")
        self._in += data
        while len(self._in) >= 4:
            n = struct.unpack_from("<I", self._in)[0]
            if len(self._in) < 4 + n:
                break
            msg = plistlib.loads(bytes(self._in[4 : 4 + n]))
            del self._in[: 4 + n]
            self.s.frames.append(("in", msg.get("Command")))
            self._handle(msg)

    async def recvall(self, size: int) -> bytes:
        if len(self._out) < size:
            # every reply is queued as soon as the host's message arrives, so a short buffer is a deadlock on a real
            # device: fail at once instead of making the test wait out the host's timeout
            raise ConnectionAbortedError(f"the simulated iPod has nothing more to send (after {self.s.commands()})")
        out = bytes(self._out[:size])
        del self._out[:size]
        return out

    async def close(self):
        self.s.closed = True

    def _send(self, command: str, session: int, params: dict | None = None):
        msg = {"Command": command, "Session": session}
        if params is not None:
            msg["Params"] = params
        body = plistlib.dumps(msg, fmt=plistlib.FMT_BINARY)
        self._out += struct.pack("<I", len(body)) + body
        self.s.frames.append(("out", command))

    def _fail(self, why: str):
        self.s.result = f"failed: {why}"
        self._send("SyncFailed", 2, {"ErrorCode": 12, "Reason": why})

    # ---- the session --------------------------------------------------------------------------------------------
    def _handle(self, msg: dict):
        c, p = msg.get("Command"), msg.get("Params") or {}
        if c == "Ping":
            if self.dev.ping:
                self._send("Ping", 0)
            self._send("SyncAllowed", msg.get("Session", 1), {"Dataclasses": ["Media", "Book", "Keybag"]})
        elif c == "Pong":
            self.s.pongs += 1
        elif c == "RequestingSync":
            self._requesting_sync(p)
        elif c == "FinishedSyncingMetadata":
            self._finished_metadata(p)
        elif c == "FileComplete":
            self._file_complete(p)
        elif c == "FileError":
            self._file_error(p)
        else:
            self.dev.problems.append(f"unexpected message from the host: {c}")

    def _requesting_sync(self, p: dict):
        host = p.get("HostInfo") or {}
        if self.dev.fail_at == "RequestingSync":
            return self._fail("simulated refusal at RequestingSync")
        if "Media" not in (p.get("Dataclasses") or []):
            return self._fail("no Media dataclass requested")
        if host.get("LibraryID") != self.dev.library_id:
            return self._fail(f"LibraryID {host.get('LibraryID')} is not the library this iPod syncs with")
        req = host.get("Grappa") or b""
        if len(req) != 84 or req[:2] != b"\x01\x01":
            return self._fail("no Grappa request in HostInfo")
        if self.dev.fill_staging_on_request:
            self.tree.write(f"{STAGING}/Sync_00000001.plist", b"another host")
        self.grappa = Grappa(self.dev.rng)
        anchor = self.dev.anchor_on_ready if self.dev.anchor_on_ready is not None else self.dev.anchor
        self._send(
            "ReadyForSync",
            2,
            {
                "DataclassAnchors": {"Media": str(anchor)},
                "DeviceInfo": {"Grappa": self.grappa.blob, "DeviceName": self.dev.name},
            },
        )

    def _finished_metadata(self, p: dict):
        if self.grappa is None:
            return self._fail("FinishedSyncingMetadata before ReadyForSync")
        self.keep_anchor = str((p.get("DataclassAnchors") or {}).get("Media"))
        self.s.anchor_sent = self.keep_anchor
        if self.dev.fail_at == "FinishedSyncingMetadata":
            return self._fail("simulated refusal after the metadata")
        if not (self.tree.exists(OPFILE) and self.tree.exists(OPFILE + ".cig")):
            return self._fail("no operation file staged")
        op_bytes, cig = self.tree.read(OPFILE), self.tree.read(OPFILE + ".cig")
        self.tree.remove(OPFILE)
        self.tree.remove(OPFILE + ".cig")  # the iPod consumes the staged files
        self.s.signature_ok = hmac.compare_digest(cig, self.grappa.expected(op_bytes))
        if not self.s.signature_ok:
            return self._fail("the operation file's signature doesn't match this session")
        doc = plistlib.loads(op_bytes)
        self.s.ops, self.s.revision = doc.get("operations") or [], doc.get("revision")
        try:
            requests = self.dev.apply(self.s.ops)
        except OpError as e:
            return self._fail(str(e))
        for aid in self.dev.extra_requests:
            requests.append((int(aid), 1))
        if self.dev.genius_bit:
            requests = [(a, parts | 4) for a, parts in requests]
        self.s.requested = dict(requests)
        size = self.dev.manifest_batch or max(1, len(requests))
        self.batches = [requests[i : i + size] for i in range(0, len(requests), size)]
        self._next_batch()

    def _next_batch(self):
        if not self.batches:
            self.dev.finish(self.keep_anchor, self.s.revision)
            self.s.result = "finished"
            return self._send("SyncFinished", 2, {"DataclassAnchors": {"Media": self.keep_anchor}})
        batch = self.batches.pop(0)
        self.pending = dict(batch)
        self._send(
            "AssetManifest",
            2,
            {
                "AssetManifest": {
                    "Media": [
                        {"AssetID": aid, "AssetType": "Music", "IsDownload": False, "Variant": {"AssetParts": parts}}
                        for aid, parts in batch
                    ]
                }
            },
        )
        if self.dev.unplug_after == "AssetManifest":
            self.dev.plugged = False  # the cable is pulled just as the uploads would start

    def _answered(self, aid):
        if self.pending.pop(aid, None) is not None and not self.pending:
            self._next_batch()

    def _file_complete(self, p: dict):
        aid, path = int(p.get("AssetID")), p.get("AssetPath")
        parts = self.pending.get(aid)
        if parts is None:
            self.dev.problems.append(f"FileComplete for {aid}, which wasn't requested")
            return
        if parts & 1:
            src = f"{AIRLOCK}/{aid}"
            if not self.tree.exists(src):
                self.dev.problems.append(f"FileComplete for {aid}, but no upload in {AIRLOCK}")
            elif not PERMANENT.match(path or ""):
                self.dev.problems.append(f"{aid}: not a permanent path: {path!r}")
            elif self.tree.exists(path):
                self.dev.problems.append(f"{aid}: {path} is already taken")
            else:
                data = self.tree.read(src)
                self.tree.write(path, data)
                self.tree.remove(src)
                self.dev.filed_audio(aid, path, len(data))
        elif path:
            self.dev.problems.append(f"{aid}: a cover-only completion with a path ({path!r})")
        if parts & 2:
            src = f"{AIRLOCK}/Artwork/{aid}"
            if not self.tree.exists(src):
                self.dev.problems.append(f"FileComplete for {aid}, but no cover in {AIRLOCK}/Artwork")
            else:
                data = self.tree.read(src)
                self.tree.remove(src)
                if data[:2] != b"\xff\xd8":
                    self.dev.problems.append(f"{aid}: the cover is not a JPEG")
                else:
                    self.dev.filed_cover(aid, data)
        self.s.completed.append(aid)
        self._answered(aid)

    def _file_error(self, p: dict):
        aid = int(p.get("AssetID"))
        self.s.refused.append((aid, p.get("ErrorCode")))
        if aid not in self.pending:
            self.dev.problems.append(f"FileError for {aid}, which wasn't requested")
            return
        self._answered(aid)


def artwork_path(rel: str) -> str:
    return posixpath.join(ARTWORK_ROOT, rel)
