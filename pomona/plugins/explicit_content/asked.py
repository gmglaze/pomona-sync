"""The albums the owner asked about (5 Dec 2026: "add items to be scanned into this view based on user request, and
not only based on what auto-scanning found"): each has a tile in Cleanup, Explicit content, as the albums an import
flagged have, with the songs asked about. Kept in <data>/plugins/explicit/asked.json until the owner closes the tile.

An entry: {folder, album, album_artist, files (the songs' file names in the folder), art (the iPod's cover token, when
asked from the iPod's views), at}. Asking again about the same folder adds the songs to its entry. Pomona writes the
file crash-safe and never saves over one it couldn't read (fsutil.read_json)."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TypedDict

from ...core import fsutil

log = logging.getLogger(__name__)

MAX_ALBUMS = 200  # the oldest are let go past this


class Asked(TypedDict):
    folder: str
    album: str
    album_artist: str
    files: list[str]
    art: str | None
    at: float


def uid(folder: str) -> str:
    """The tile's name for an asked album: from its folder, never shown."""
    return "asked-" + hashlib.sha256(_key(folder).encode("utf-8")).hexdigest()[:16]


def _key(folder: str) -> str:
    return os.path.normcase(os.path.normpath(folder))


class AskedStore:
    """The asked albums of one data folder (Host.state_dir)."""

    def __init__(self, state_dir: Path) -> None:
        self.file = Path(state_dir) / "asked.json"
        self._lock = threading.Lock()

    def all(self) -> list[Asked]:
        """Newest first; [] when the file can't be read now (and nothing is written until it can)."""
        with self._lock:
            got = self._read()
        return got if got is not None else []

    def add(
        self, folder: str | Path, files: Iterable[str], album: str = "", album_artist: str = "", art: str | None = None
    ) -> Asked:
        """Ask about these songs of the folder (added to what was asked about it before). OSError when the file is
        there but can't be read now: nothing is saved over it."""
        folder = str(folder)
        with self._lock:
            have = self._read()
            if have is None:
                raise OSError("the list of albums you asked about can't be opened now: try again in a moment")
            old = next((a for a in have if _key(a["folder"]) == _key(folder)), None)
            names = list(dict.fromkeys([*(old["files"] if old else []), *files]))
            entry: Asked = {
                "folder": folder,
                "album": album or (old["album"] if old else "") or Path(folder).name,
                "album_artist": album_artist or (old["album_artist"] if old else ""),
                "files": names,
                "art": art or (old["art"] if old else None),
                "at": time.time(),
            }
            rest = [a for a in have if a is not old]
            self._write([entry, *rest][:MAX_ALBUMS])
            return entry

    def close(self, tile: str) -> bool:
        """The owner closed the album's tile: its entry goes. False when there was none."""
        with self._lock:
            have = self._read()
            if have is None:
                raise OSError("the list of albums you asked about can't be opened now: try again in a moment")
            keep = [a for a in have if uid(a["folder"]) != tile]
            if len(keep) == len(have):
                return False
            self._write(keep)
            return True

    def _read(self) -> list[Asked] | None:
        try:
            raw = fsutil.read_json(self.file)
        except FileNotFoundError:
            return []
        except OSError as e:
            log.warning("the albums asked about can't be read now (%s)", e)
            return None
        except ValueError as e:
            fsutil.set_aside(self.file, e)
            return []
        out: list[Asked] = []
        for a in raw if isinstance(raw, list) else []:
            if isinstance(a, dict) and isinstance(a.get("folder"), str) and isinstance(a.get("files"), list):
                out.append(
                    {
                        "folder": a["folder"],
                        "album": str(a.get("album") or ""),
                        "album_artist": str(a.get("album_artist") or ""),
                        "files": [str(f) for f in a["files"] if isinstance(f, str)],
                        "art": str(a["art"]) if isinstance(a.get("art"), str) else None,
                        "at": float(a["at"]) if isinstance(a.get("at"), (int, float)) else 0.0,
                    }
                )
        return out

    def _write(self, items: list[Asked]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(self.file, items)
