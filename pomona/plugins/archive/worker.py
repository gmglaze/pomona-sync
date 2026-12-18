"""The thread that builds and keeps the Archive plugin's index (index.py): started from the plugin's watch (every few
minutes, cheap when nothing is due) and straight after a copy (touch), it checks that the archive can be reached, and
if a look is due (never looked, albums waiting to be read, LOOK_EVERY since the last, an album just copied) makes one
pass and ends. It is not a job: nothing shows in Activity for it, its progress is the plugin's status line. At most one
runs; one stuck on a share that doesn't answer holds up only itself, and later starts find it running and leave it."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .. import registry
from . import index

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)

_lock = threading.Lock()
_thread: threading.Thread | None = None


def index_of(host: Host) -> index.Index:
    return index.Index(host.state_dir)


def out_of(settings: object) -> set[str]:
    """The folder names left out of the index, from the plugin's checked settings."""
    got = settings.get("left_out") if isinstance(settings, dict) else None
    return index.left_out(got if isinstance(got, str) else index.DEFAULT_LEFT_OUT)


def start(host: Host) -> bool:
    """A pass on a thread of its own unless one is running or no archive folder is set. Whether one was started."""
    global _thread  # noqa: PLW0603 - the one pass at a time
    from . import folder_of

    root = folder_of(host.settings)
    if root is None:
        return False
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _thread = threading.Thread(target=_work, args=(host, root), name="archive-index", daemon=True)
        _thread.start()
    return True


def touch(host: Host, folder: str | os.PathLike[str] | object) -> None:
    """An album folder in the archive was just copied or updated: its entry is looked at again now (that album only)."""
    if isinstance(folder, (str, os.PathLike)) and str(folder):
        index.touch(folder)
        start(host)


def wait(timeout: float = 30.0) -> None:
    """Until the running pass ends (for tests)."""
    t = _thread
    if t is not None:
        t.join(timeout)


def _stopper(host: Host, root: Path) -> Callable[[], bool]:
    from . import folder_of

    def stop() -> bool:
        return not registry.config_of(host.plugin).enabled or folder_of(host.settings) != root

    return stop


def _work(host: Host, root: Path) -> None:
    try:
        idx = index_of(host)
        reachable = root.is_dir()  # may take a while on a share that doesn't answer: why this isn't the watcher's
        if not idx.due(str(root)) and idx.state(str(root))["reachable"] == reachable:
            return  # nothing to do, and the archive is as the index last found it
        idx.run(root, out_of(host.settings), _stopper(host, root))
    except Exception:  # broad on purpose: a thread must never die silently; logged, and the next look retries
        log.exception("the archive's index failed")
