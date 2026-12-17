"""Shared helpers for Store purchases' tests (pomona/plugins/purchases and Explicit content's answer to a bought song):
an album of made-up songs with one explicit, the records Explicit content keeps of it, a store's MP3 and, when ffmpeg is
there, a store's AAC, and what a plugin job sees. No network, no real store file, no real account: names are made up."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from helpers_convert import mp3_bytes
from pomona import config
from pomona.plugins.explicit_content import cleancheck, offers
from pomona.plugins.runtime import Cancelled
from sim import album_folder

ARTIST = "Example Artist"
ALBUM = "Example Album"
SONGS = ("Opener", "Second Song", "Third Song", "Rude Song EXPLICIT", "Closer")  # the explicit one is track 04
SECONDS = 1.5


def settings(**plugins) -> None:
    """The plugins switched on, each with its settings: settings(explicit={"clean_arrives": "keep"}, purchases={})."""
    plugs = {pid: {"enabled": True, "settings": dict(s)} for pid, s in plugins.items()}
    config.SETTINGS.write_text(json.dumps({"plugins": plugs}), encoding="utf-8")


def album(root: Path, name: str = "Example Album", titles=SONGS, album_name: str = ALBUM) -> Path:
    """An album folder as the library has it, its explicit songs marked as iTunes marks them (ITUNESADVISORY 1)."""
    from mutagen.id3 import ID3, TXXX

    folder = album_folder(root / "Music" / "done" / name, list(titles), album=album_name, album_artist=ARTIST)
    for f in folder.glob("*EXPLICIT.mp3"):
        t = ID3(f)
        t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="1"))
        t.save(f, v2_version=3)
    return folder


def record(folder: Path, apple_track: int = 0, apple_album: int = 0) -> dict:
    """The album's record in Explicit content's offers (what an import of it makes), with an Apple song offer for each
    explicit song when apple_track says its id, and an Apple album offer when apple_album does."""
    now = time.time()
    album_name, album_artist, artist, songs = cleancheck.explicit_songs(folder)

    def change(recs):
        rid, _ = offers.note_import(recs, folder, album_name, album_artist, artist, songs, now)
        found = []
        for s in songs if apple_track else ():
            found.append(
                {
                    "id": f"o{apple_track}",
                    "store": "apple",
                    "kind": "song",
                    "song": s["title"],
                    "name": s["title"],
                    "collection": album_name,
                    "price": 1.29,
                    "currency": "USD",
                    "url": "https://music.apple.com/us/album/1?i=2",
                    "songs": 0,
                    "ids": {"collection_id": 1, "track_id": apple_track},
                    "found": now,
                }
            )
        if apple_album:
            found.append(
                {
                    "id": f"a{apple_album}",
                    "store": "apple",
                    "kind": "album",
                    "song": None,
                    "name": f"{album_name} (Clean)",
                    "collection": f"{album_name} (Clean)",
                    "price": 6.99,
                    "currency": "USD",
                    "url": "https://music.apple.com/us/album/2",
                    "songs": 5,
                    "ids": {"collection_id": apple_album, "track_id": None},
                    "found": now,
                }
            )
        recs[rid]["offers"] = found
        return rid

    return offers.update(change)


def store_mp3(
    path: Path, title="Rude Song", artist=ARTIST, album_name="Single Version", seconds=SECONDS, comment=""
) -> Path:
    """A store's MP3 of a song: silent 320 kbps frames, its own store tags (an Amazon song id comment when asked, and
    the account-like fields a store writes, which must never come out the other side)."""
    from mutagen.id3 import COMM, ID3, TALB, TCON, TIT2, TPE1, TPE2, TRCK, TXXX

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mp3_bytes(seconds))
    t = ID3()
    t.add(TIT2(encoding=3, text=title))
    t.add(TPE1(encoding=3, text=artist))
    t.add(TPE2(encoding=3, text=artist))
    t.add(TALB(encoding=3, text=album_name))
    t.add(TRCK(encoding=3, text="1/1"))
    t.add(TCON(encoding=3, text="Store Genre"))
    t.add(TXXX(encoding=3, desc="apID", text="someone@example.invalid"))
    t.add(TXXX(encoding=3, desc="ownr", text="A Buyer"))
    t.add(TXXX(encoding=3, desc="purd", text="2026-12-17 10:00:00"))
    if comment:
        t.add(COMM(encoding=3, lang="eng", desc="", text=comment))
    t.save(str(path), v2_version=3)
    return path


def ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def store_m4a(
    path: Path,
    title="Rude Song",
    artist=ARTIST,
    album_name="Single Version",
    seconds=SECONDS,
    rating=2,
    track_id=0,
    album_id=0,
) -> Path:
    """An iTunes purchase: a small AAC made by ffmpeg, tagged with Apple's atoms (cnID, plID, rtng) and the account
    atoms a purchase carries (apID, ownr, purd), which are never to be read."""
    from mutagen.mp4 import MP4, MP4FreeForm

    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg() or "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={seconds}",
    ]
    subprocess.run([*cmd, "-c:a", "aac", "-b:a", "64k", str(path)], check=True, capture_output=True)
    f = MP4(str(path))
    f["\xa9nam"], f["\xa9ART"], f["aART"], f["\xa9alb"], f["trkn"] = [title], [artist], [artist], [album_name], [(1, 1)]
    f["rtng"] = [rating]
    if track_id:
        f["cnID"] = [track_id]
    if album_id:
        f["plID"] = [album_id]
    f["apID"] = ["someone@example.invalid"]
    f["ownr"] = ["A Buyer"]
    f["purd"] = ["2026-12-17 10:00:00"]
    f["----:com.apple.iTunes:note"] = [MP4FreeForm(b"x")]
    f.save()
    return path


class Job:
    uid = "job-test-1"


class Ctx:
    """What the purchases job sees (runtime.JobContext): its params and settings, its lines, the sends it queued and
    the holds it waited for."""

    def __init__(self, params, state_dir: Path, settings=None, owner=False):
        self.params = params
        self.settings = settings if settings is not None else {"after": "to_delete"}
        self.host = SimpleNamespace(state_dir=state_dir)
        self.job = Job()
        self.proposal = SimpleNamespace(owner_only=owner, by="owner" if owner else "plugin")
        self.lines: list[str] = []
        self.sent: list[tuple[Path, dict]] = []
        self.held: list[Path] = []
        self.cancel = False
        self.send_error = ""

    def say(self, line):
        self.lines.append(line)

    def check(self):
        if self.cancel:
            raise Cancelled("cancelled")

    def wait_for_sends(self, folder, also=()):
        self.held.append(Path(folder))

    def send(self, folder, files=None, title="", update_only=False):
        if self.send_error:
            raise ValueError(self.send_error)
        self.sent.append((Path(folder), {"title": title, "update_only": update_only}))
        return {"id": len(self.sent), "kind": "send"}
