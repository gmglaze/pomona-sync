"""The small binary files iTunes leaves on an iPod, built just far enough for Pomona to read them:
iTunesCDB (iTunes' own copy of the library, here only its root header and the dataset 11 sync anchors),
iTunesPrefs (the 1232-byte image that holds the library identity), iTunesPrefs.plist and the ArtworkDB header
(its next record id). The layouts follow what pomona/core/atcsync.py and ipodsession.py read."""

import plistlib
import struct
import zlib

MHBD_HEADER = 0xF4
MHSD_HEADER = 0x60


def _mhsd(kind: int, body: bytes) -> bytes:
    head = bytearray(MHSD_HEADER)
    head[0:4] = b"mhsd"
    struct.pack_into("<III", head, 4, MHSD_HEADER, MHSD_HEADER + len(body), kind)
    return bytes(head) + body


def itunes_cdb(media_anchor: int, library_pid: int, compressed: bool = True, ringtone=0, voice_memo=1, book=0) -> bytes:
    """mhbd root (total length at 0x08, library pid at 0x48, compression flag at 0xa8), then the datasets:
    a placeholder dataset 1 and dataset 11 holding the anchors Media, Ringtone, VoiceMemo, Book."""
    data = _mhsd(1, b"\0" * 16) + _mhsd(11, struct.pack("<4I", media_anchor, ringtone, voice_memo, book))
    payload = zlib.compress(data) if compressed else data
    head = bytearray(MHBD_HEADER)
    head[0:4] = b"mhbd"
    struct.pack_into("<I", head, 4, MHBD_HEADER)
    struct.pack_into("<I", head, 8, MHBD_HEADER + len(payload))
    struct.pack_into("<I", head, 0x10, 0x75)  # format minor version
    struct.pack_into("<q", head, 0x48, library_pid)
    head[0xA8] = 1 if compressed else 0
    return bytes(head) + payload


def itunes_prefs(catalog_id: int, user_id: int) -> bytes:
    """The configured 1232-byte iTunesPrefs: 'frpd', configured flag 1 at 0x08, two ids whose XOR is the LibraryID."""
    b = bytearray(1232)
    b[0:4] = b"frpd"
    b[8] = 1
    struct.pack_into("<Q", b, 0x0C, catalog_id)
    struct.pack_into("<Q", b, 0x14, user_id)
    return bytes(b)


def library_id(catalog_id: int, user_id: int) -> str:
    return "%016X" % (catalog_id ^ user_id)


def itunes_prefs_plist() -> bytes:
    return plistlib.dumps({"iPodPrefs": {"SyncMusic": True}}, fmt=plistlib.FMT_BINARY)


def artwork_db(next_record_id: int) -> bytes:
    """ArtworkDB header: 'mhfd', its header length, and the next record id at 0x1c."""
    b = bytearray(0x84)
    b[0:4] = b"mhfd"
    struct.pack_into("<II", b, 4, 0x84, 0x84)
    struct.pack_into("<I", b, 0x1C, next_record_id)
    return bytes(b)
