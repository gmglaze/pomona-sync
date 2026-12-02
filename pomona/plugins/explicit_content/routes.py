"""Explicit content's routes in the local API (Plugin.routes), at /api/plugin/explicit/<name>, behind the checks every
route has (host, origin, token, size, JSON, and every path a request names checked like every path from the window):

  GET  queue          the listening queue (Cleanup, Explicit content)
  GET  setup          what Settings shows for Set up audio scan, and the last setup or removal (?size=1 also counts
                      what the worker folder takes, for the Remove confirm)
  GET  probe/<sha>/<file>.mp3   a probe excerpt, from <data>/explicit/probes/<sha>/ (the token may be in ?t=)
  POST decide         a listener's decision; Keep explicit also queues the mark job, once the song's file is checked
  POST songs          where the songs an import's checks flagged stand (the review sheet and History)
  POST ping           Settings' Test worker
  POST setup          queue Set up audio scan
  POST remove_worker  queue the worker's removal

They were /api/explicit, /api/explicit_setup, /api/explicit_decide and so on before explicit content became a plugin;
only the window called them, and its scripts moved with the plugin."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.models import JSONObject
from ..base import Params, Route

if TYPE_CHECKING:
    from ..runtime import Host

PREFIX = "explicit."  # the plugin's kinds of job, as the queue knows them
SETUP_JOBS = {"explicit.setup": "set up", "explicit.remove_worker": "removed"}
MAX_SONGS = 500  # songs one POST songs may ask about
_setup_lock = threading.Lock()  # one setup or removal queued at a time, even for two requests at once


def _plain_name(n: object) -> bool:
    """A file name on its own: no folder part, no .., no drive."""
    return isinstance(n, str) and n not in ("", ".", "..") and not any(c in n for c in "/\\\x00") and n[1:2] != ":"


def folder_paths(body: Params) -> list[object]:
    """The paths a scan or a POST songs names: the folder, or each named song in it (checked before anything runs)."""
    folder, files = body.get("folder"), body.get("files")
    if not isinstance(folder, str):
        raise ValueError("folder must be a path")
    if not files:
        return [folder]
    if not isinstance(files, list) or not all(_plain_name(f) for f in files):
        raise ValueError("files must be the names of songs in the folder")
    return [str(Path(folder) / str(f)) for f in files]


def _jobs(host: Host) -> list[Any]:
    return [j for j in host.runtime.manager.list_jobs() if str(j.kind).startswith(PREFIX)]


# ---- the listening queue and its decisions ----------------------------------------------------------------------
def queue(host: Host, body: dict[str, Any]) -> JSONObject:
    from .explicit import service

    return service.queue()


def probe(host: Host, body: dict[str, Any]) -> Path | None:
    """A probe excerpt by the track's SHA-256 and its plain file name (the route's segments already matched them);
    None (404) for no such file."""
    from .explicit import service

    sha, name = body["parts"]
    return service.store().probe_file(sha, name)


def decide_paths(body: Params) -> list[object]:
    """Keep explicit writes to the song's file: that path, checked as every path the API writes is."""
    if body.get("action") != "keep_explicit":
        return []
    from .explicit import service
    from .explicit.record import check_sha

    rec = service.store().load(check_sha(body.get("sha")))
    return [rec["file"]] if rec is not None else []


def decide(host: Host, body: dict[str, Any]) -> JSONObject:
    """A listener's decision (service.decide). Keep explicit also queues the job that marks the song EXPLICIT."""
    from .explicit import service

    view = service.decide(body)
    kept = view.get("kept")
    if body.get("action") == "keep_explicit" and isinstance(kept, dict) and not kept.get("marked"):
        view["job"] = dict(host.queue("mark", {"tracks": [view["sha"]]}, f"Mark {view['name']} EXPLICIT"))
    return view


def songs(host: Host, body: dict[str, Any]) -> JSONObject:
    """Where each of these songs stands in the pipeline (the songs an import's checks flagged), and whether the audio
    scan is set up. Its paths are checked first, as for a scan."""
    from ... import jobs
    from .explicit import service

    files = body.get("files")
    if not isinstance(files, list) or not files or len(files) > MAX_SONGS:
        raise ValueError(f"files must name the songs (at most {MAX_SONGS})")
    scans = [j.params for j in _jobs(host) if j.kind == "explicit.scan" and j.state in jobs.ACTIVE]
    return service.songs(Path(str(body["folder"])), [str(f) for f in files], service.scanning_in(scans))


def ping(host: Host, body: dict[str, Any]) -> JSONObject:
    from .explicit import service

    return service.ping()


# ---- Set up audio scan and Remove (workersetup/) ---------------------------------------------------------------------
def _worker_jobs(host: Host) -> list[Any]:
    return [j for j in _jobs(host) if j.kind in SETUP_JOBS]


def setup_view(host: Host, body: dict[str, Any]) -> JSONObject:
    """What the Settings section shows, and the last setup or removal (Activity has its log)."""
    from ... import config
    from . import workersetup

    made = _worker_jobs(host)
    view = workersetup.view(config.settings(), size=bool(body.get("size")))
    return {**view, "job": dict(made[-1].view()) if made else None}


def _busy(host: Host) -> str | None:
    """What stops the worker being made or removed now: a setup or removal waiting or running."""
    from ... import jobs

    j = next((j for j in _worker_jobs(host) if j.state in jobs.ACTIVE), None)
    return SETUP_JOBS[j.kind] if j is not None else None


def set_up(host: Host, body: dict[str, Any]) -> JSONObject:
    """Queue the setup job (refused while a setup or removal is waiting or running, and when Settings name the user's
    own worker and the request doesn't say to replace them)."""
    from ... import config
    from . import workersetup

    params = workersetup.params(body, config.settings())
    with _setup_lock:
        if busy := _busy(host):
            raise ValueError(f"the audio worker is already being {busy}: Activity shows how far it has got")
        return dict(host.queue("setup", params, "Set up the audio scan"))


def remove_worker(host: Host, body: dict[str, Any]) -> JSONObject:
    """Queue the removal of the worker folder setup made (only a folder with Pomona's mark), refused while a scan, a
    clean, a setup or another removal is waiting or running."""
    from ... import jobs
    from . import workersetup

    params = workersetup.remove_params(body)
    with _setup_lock:
        if any(j.state in jobs.ACTIVE for j in _jobs(host)):
            raise ValueError(
                "the audio worker can't be removed while a scan, a clean or a setup is waiting or running: "
                "wait for it to end, or cancel it in Activity"
            )
        return dict(host.queue("remove_worker", params, "Remove the audio worker"))


ROUTES = (
    Route("queue", "GET", queue),
    Route("setup", "GET", setup_view),
    # an excerpt: its track's SHA-256 and its file name (record.PROBE_NAME checks it again)
    Route("probe", "GET", probe, file=True, parts=(r"[0-9a-f]{64}", r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3")),
    Route("decide", "POST", decide, paths=decide_paths),
    Route("songs", "POST", songs, paths=folder_paths),
    Route("ping", "POST", ping),
    Route("setup", "POST", set_up),
    Route("remove_worker", "POST", remove_worker),
)
