"""Jobs: everything that touches the iPod runs here, one at a time, each in its own signed session that never
moves the sync anchor. Previews (no iPod needed) run beside the queue.

Device jobs: refresh, send (new album, or update an album already on the iPod), replace, remove, renumber,
fix_covers, flag_explicit. Every device job backs up the iPod's database first, reads the iPod back afterwards and
verifies, through the one pipeline in pipeline.py. Local jobs: preview, audit, and the explicit-content pipeline's
explicit_scan and explicit_clean, and explicit_setup, which sets its worker up (one at a time on their own thread).

  manager.py   the Manager: the device queue, the preview pool, the registry (C5), the carried-over queue, the watcher
  pipeline.py  the device pipeline every device job runs through, and the DeviceJob a kind of job fills in
  kinds/       one module per kind of job: a device kind only plans and verifies; a local kind is a function
  album.py     album work shared by send, replace and the preview: preparing a folder, planning it, writing back
  concerns.py  what about an import needs the owner before it is sent (an import with none goes straight on)
  model.py     a Job, the kinds of job (contract C4) and their unique ids (C2)
  host.py      the computer's side: whether iTunes is open, the latest backup, an artist's usual genre

Callers and tests use the names on this package (jobs.Manager, jobs.Job, jobs.itunes_running, jobs.DEVICE_KINDS,
...) and patch them here. The modules inside look the package's own names up on it when they run (jobs.X, never a
copy taken at import), so a patch on pomona.jobs reaches them."""

import subprocess as subprocess  # jobs.subprocess, as before the split: a test patches subprocess.run through it

from ..core.atcsync import SyncError as SyncError
from ..devices.session import Ipod as Ipod
from .album import carry as _carry
from .album import mmss as _mmss
from .host import IS_WINDOWS, _itunes, _itunes_lock, itunes_running, latest_backup, latest_db, library_genre
from .manager import Manager
from .model import (
    ACTIVE,
    CARRY_KINDS,
    DEVICE_KINDS,
    KEEP_FINISHED,
    LOCAL_KINDS,
    PENDING,
    SLOW_LOCAL_KINDS,
    Job,
    _ids,
    _songs_in,
    canonical,
    new_uid,
    plugin_kind,
    plugin_kinds,
    stamp,
    tag_backup_dir,
)

__all__ = [
    "ACTIVE",
    "CARRY_KINDS",
    "DEVICE_KINDS",
    "IS_WINDOWS",
    "KEEP_FINISHED",
    "LOCAL_KINDS",
    "PENDING",
    "SLOW_LOCAL_KINDS",
    "Ipod",
    "Job",
    "Manager",
    "SyncError",
    "_carry",
    "_ids",
    "_itunes",
    "_itunes_lock",
    "_mmss",
    "_songs_in",
    "canonical",
    "itunes_running",
    "latest_backup",
    "latest_db",
    "library_genre",
    "new_uid",
    "plugin_kind",
    "plugin_kinds",
    "stamp",
    "subprocess",
    "tag_backup_dir",
]
