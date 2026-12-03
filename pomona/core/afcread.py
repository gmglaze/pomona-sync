"""Reading a whole file off the iPod over AFC.

AFC may answer a read with fewer bytes than were asked for. Seen on 30 Nov 2026 over Wi-Fi, on an iPod touch 6th
generation (iOS 12.5.8): a 4.1 MB MediaLibrary.sqlitedb-wal came back as 3.3 MB, twice running, so the session
stopped before anything was sent. pymobiledevice3's get_file_contents asks for the file in 4 MB pieces and takes each
first answer as the whole piece, so a short answer is a short file. read_file asks for 1 MiB at a time, each within
one AFC read, and asks again until the file's size is reached or the iPod has nothing more to give."""

from __future__ import annotations

from .models import Afc

PIECE = 1 << 20  # bytes asked for per read: under pymobiledevice3's 4 MB single-read limit, so each is one AFC read


async def read_file(afc: Afc, path: str) -> bytes:
    """The whole file, as long as the iPod's own count says (shorter only if the iPod stops giving: the caller
    compares, as pull does)."""
    size = int((await afc.stat(path)).get("st_size", 0))
    handle = await afc.fopen(path, "r")
    out = bytearray()
    try:
        while len(out) < size:
            piece = await afc.fread(handle, min(PIECE, size - len(out)))
            if not piece:
                break
            out += piece
    finally:
        await afc.fclose(handle)
    return bytes(out)
