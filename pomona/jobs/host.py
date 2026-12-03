"""The computer's side of a device job: whether iTunes is open (it must not be while Pomona writes), the latest
backup of the iPod's database, and the genre an artist usually has in the library."""

import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import TypedDict

from .. import jobs
from ..core import plan
from ..devices import store

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"


class _Seen(TypedDict):
    at: float  # time.monotonic() of the last answer
    running: bool


_itunes: _Seen = {"at": 0.0, "running": False}
_itunes_lock = threading.Lock()


def itunes_running(max_age: float = 5.0) -> bool:
    """Whether iTunes is open. Asked on every status poll (every 1.5 s), so the answer is kept for max_age seconds
    instead of starting a tasklist process each time."""
    if not jobs.IS_WINDOWS:
        return False
    seen = jobs._itunes
    with jobs._itunes_lock:
        if time.monotonic() - seen["at"] < max_age:
            return seen["running"]
        try:
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq iTunes.exe"],
                check=False,
                capture_output=True,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            running = "itunes.exe" in out.lower()
        except (OSError, ValueError, subprocess.SubprocessError) as e:  # no tasklist, or output it can't decode
            log.warning("could not ask Windows whether iTunes is open: %s", e)
            running = False
        seen.update({"at": time.monotonic(), "running": running})
        return running


def _whole(p: Path) -> bool:
    """A finished copy of the database: not a pull still filling (.part) or one being replaced (.old)."""
    return not p.name.endswith((".part", ".old")) and (p / "MediaLibrary.sqlitedb").is_file()


def latest_backup(udid: str) -> Path | None:
    """This iPod's newest whole backup."""
    if not udid:
        return None
    ds = sorted(
        (p for p in store.dirs(udid).backups.iterdir() if _whole(p)),
        key=lambda p: p.name,
        reverse=True,
    )
    return ds[0] if ds else None


def latest_db(udid: str) -> Path | None:
    """The newest copy of this iPod's database Pomona holds: a backup taken as a session opened, the read taken after
    one (snapshot/db_<job uid>) or a refresh's plain read (snapshot/db). A preview goes by this one, so straight after
    a send it sees what the send did (the backup that send took is from before it)."""
    if not udid:
        return None
    d = store.dirs(udid)
    ds = [p for p in (*d.backups.iterdir(), d.snapshot / "db", *d.snapshot.glob("db_*")) if _whole(p)]
    return max(ds, key=lambda p: ((p / "MediaLibrary.sqlitedb").stat().st_mtime_ns, p.name)) if ds else None


def library_genre(dbdir: Path, artist: str | None) -> tuple[str | None, list[tuple[str, int]]]:
    c, tmp = plan.open_copy(dbdir)
    try:
        rows = c.execute(
            """select g.genre, count(*) from item i join item_artist ia on ia.item_artist_pid=i.item_artist_pid
               join genre g on g.genre_id=i.genre_id where lower(ia.item_artist) like ? and g.genre != ''
               group by 1 order by 2 desc""",
            (f"%{(artist or '').lower()}%",),
        ).fetchall()
        return (rows[0][0] if rows else None), rows[:5]
    finally:
        c.close()
        shutil.rmtree(tmp, ignore_errors=True)
