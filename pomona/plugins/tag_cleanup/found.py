"""Tag cleanup's list: the songs its album checks found with an underscore left in their title (titles.findings, kept
in each import's report), that still have one now and that the owner hasn't chosen to keep as they are. Read from the
reports (imports.reported) and the songs' own tags, so a title fixed anywhere (here, by hand, by a later import) drops
off by itself. New imports only: an import made before the plugin was on has no findings of its.

Also the one place a song's path comes from: its import (by uid) and its number, with the file named in the import's
findings, else the song of that number in the folder now (a write-back may have renamed it). Nothing a request sends
names a path (4 Dec 2026)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, TypedDict

from ... import config
from ...core import fsutil
from . import titles

log = logging.getLogger(__name__)
SENT = ("added", "updated", "renamed", "same")  # outcomes of an import that reached the iPod
_lock = threading.Lock()


class Song(TypedDict):
    n: int
    file: str  # its name in the folder now
    title: str  # its title now
    choices: list[str]


class Album(TypedDict):
    uid: str
    folder: str  # where it is now (filed to done, or still where it was imported from)
    album: str | None
    album_artist: str | None
    sent: bool  # on the iPod: a fixed title reaches it with the next send (Update the iPod)
    songs: list[Song]


def state_dir() -> Path:
    """<data>/plugins/tags, as the runtime's Host.state_dir names it."""
    return config.DATA / "plugins" / titles.ID


def _kept_path() -> Path:
    return state_dir() / "kept.json"


def _key(folder: str | Path, n: int, title: str) -> str:
    """One song's title, as Keep as is remembers it: a new title (a later import, a hand edit) is asked about again."""
    raw = f"{os.path.normcase(os.path.normpath(str(folder)))}\x00{n}\x00{title}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def kept() -> set[str]:
    try:
        v = json.loads(_kept_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as e:
        log.warning("tag cleanup's kept list can't be read (%s); every title is listed", e)
        return set()
    return {str(x) for x in v} if isinstance(v, list) else set()


def keep(folder: str | Path, n: int, title: str) -> None:
    with _lock:
        have = kept() | {_key(folder, n, title)}
        state_dir().mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(_kept_path(), sorted(have))


def _title(f: Path) -> str | None:
    from mutagen import MutagenError
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        t = ID3(str(f))
    except ID3NoHeaderError, MutagenError, OSError:
        return None
    fr = t.get("TIT2")
    return str(fr.text[0]) if fr is not None and fr.text else None


def _number(f: Path) -> int | None:
    from mutagen import MutagenError
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        fr = ID3(str(f)).get("TRCK")
        return int(str(fr.text[0]).split("/")[0]) if fr is not None and fr.text else None
    except ID3NoHeaderError, MutagenError, OSError, ValueError:
        return None


def locate(folder: Path, n: int, name: str) -> Path | None:
    """The song now: the file its import named, else the one MP3 of the folder with that track number."""
    f = folder / Path(name).name
    if f.is_file():
        return f
    same = [p for p in sorted(folder.glob("*.mp3")) if _number(p) == n]
    return same[0] if len(same) == 1 else None


def _where(e: Any) -> Path:
    return Path(str((e["filed"] or {}).get("moved_to") or e["folder"]))


def albums() -> list[Album]:
    """Every album an import of it found titles with an underscore in, newest first, with the songs that still have
    one and aren't kept as they are. An import that failed, was cancelled or was dismissed unsent is left out, as is
    a folder that is gone."""
    out: list[Album] = []
    keep_set = kept()
    for e, found in _reported():
        if e["outcome"] not in (*SENT, "review") or (e["outcome"] == "review" and e["dismissed"]):
            continue
        folder = _where(e)
        if not folder.is_dir():
            continue
        songs: list[Song] = []
        for x in found:
            f = locate(folder, x["n"], x["file"])
            now = _title(f) if f else None
            if f is None or not now or not titles.leftover(now) or _key(folder, x["n"], now) in keep_set:
                continue
            songs.append({"n": x["n"], "file": f.name, "title": now, "choices": titles.choices(now)})
        if songs:
            out.append(
                {
                    "uid": e["uid"],
                    "folder": str(folder),
                    "album": e["album"],
                    "album_artist": e["album_artist"],
                    "sent": e["outcome"] in SENT,
                    "songs": sorted(songs, key=lambda s: s["n"]),
                }
            )
    return out


def _reported() -> list[tuple[Any, list[dict[str, Any]]]]:
    """(History's summary, the songs its findings name) for each import with some, checked for shape."""
    from ... import imports

    out = []
    for e, extra in imports.reported(titles.ID):
        rows = extra.get("leftovers") if isinstance(extra, dict) else None
        good = [
            x
            for x in rows or []
            if isinstance(x, dict) and isinstance(x.get("n"), int) and isinstance(x.get("file"), str)
        ]
        if good:
            out.append((e, good))
    return out


def song(uid: str, n: int) -> tuple[Album, Song, Path] | None:
    """One listed song by its import and number: its album, itself, and its path now; None when it isn't listed (its
    title was fixed, it was kept, or nothing like it was found)."""
    for a in albums():
        if a["uid"] != uid:
            continue
        for s in a["songs"]:
            if s["n"] == n:
                return a, s, Path(a["folder"]) / s["file"]
    return None


def count() -> int:
    return sum(len(a["songs"]) for a in albums())
