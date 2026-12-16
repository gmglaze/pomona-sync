"""Housekeeping (decided 28 Nov 2026): what Pomona keeps on disk doesn't grow for ever.

At start-up, and then once a day while the app runs:
- job reports (reports/<kind>_<uid>.json) and the automation inbox's answers (automation/outbox/*.json) older than
  REPORT_DAYS are deleted;
- Apple catalogue and lyrics cache entries (cache/*.json) older than CACHE_DAYS are deleted: they are stale by
  then and would be fetched again anyway;
- each plugin switched on tidies its own state folder (Plugin.housekeeping; AI album matching drops the kept answers
  for folders that are gone and older than 90 days, 14 Dec 2026).

Tag backups (reports/tag_backups/) are never touched: they are the only way back to a file's original tags. Database
backups keep their own rule (each iPod's newest 10, store.prune_backups). Cover thumbnails (art/) have no expiry."""

import logging
import threading
import time
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

REPORT_DAYS = 90
CACHE_DAYS = 30  # the age at which catalog.get_json and lyricscheck stop using an entry
EVERY = 24 * 3600


def _old_files(folder: Path, days: float, now: float) -> list[Path]:
    """The *.json files directly in folder last changed more than days ago (never a folder, never below it)."""
    if not folder.is_dir():
        return []
    cutoff = now - days * 86400
    out = []
    for p in folder.glob("*.json"):
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                out.append(p)
        except OSError as e:
            log.debug("housekeeping: can't look at %s: %s", p.name, e)
    return out


def _delete(files: list[Path]) -> int:
    n = 0
    for p in files:
        try:
            p.unlink()
            n += 1
        except FileNotFoundError:
            pass  # gone already: nothing to do
        except OSError as e:
            log.warning("housekeeping: couldn't delete %s: %s", p.name, e)
    return n


def prune(now: float | None = None) -> dict[str, int]:
    """Delete old reports, inbox answers and expired cache entries. Returns how many of each were deleted."""
    now = time.time() if now is None else now
    done = {
        "reports": _delete(_old_files(config.REPORTS, REPORT_DAYS, now)),
        "inbox_answers": _delete(_old_files(config.DATA / "automation" / "outbox", REPORT_DAYS, now)),
        "cache": _delete(_old_files(config.CACHE, CACHE_DAYS, now)),
    }
    from . import plugins

    plugins.housekeeping(now)
    if any(done.values()):
        log.info(
            "housekeeping: deleted %d reports and %d inbox answers older than %d days, %d cache entries older than %d",
            done["reports"],
            done["inbox_answers"],
            REPORT_DAYS,
            done["cache"],
            CACHE_DAYS,
        )
    return done


def _loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            prune()
        except Exception:  # broad on purpose: housekeeping must never stop the app; the next day tries again
            log.exception("housekeeping failed")
        stop.wait(EVERY)


def start() -> threading.Event:
    """Prune now and once a day, in a background thread. Returns the event that stops it."""
    stop = threading.Event()
    threading.Thread(target=_loop, args=(stop,), daemon=True, name="housekeeping").start()
    return stop
