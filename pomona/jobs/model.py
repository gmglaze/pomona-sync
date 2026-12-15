"""A job: what the queue holds, what the window shows and what its report on disk records. Also the kinds of job
there are (contract C4), the states a job goes through, and the unique id every per-job path is built from (C2)."""

import datetime
import itertools
import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from .. import config, jobs
from ..core import albumfolder, fsutil
from ..core.albummatch import MatchAnswer
from ..core.models import JobProgress, JobView, JSONObject

_ids = itertools.count(1)
log = logging.getLogger(__name__)

# Every kind of job there is (contract C4): the device queue takes DEVICE_KINDS, previews take LOCAL_KINDS,
# and anything else is refused on submit and skipped when an old queue.json is read back.
DEVICE_KINDS = frozenset({"refresh", "send", "replace", "remove", "renumber", "fix_covers", "flag_explicit", "wifi"})
LOCAL_KINDS = frozenset({"preview", "audit", "keep", "unzip"})
KEEP_FINISHED = 200  # finished jobs kept in memory (their reports stay on disk)
LEFT_FROM = 0.10  # a running job's time left is given once it is this far along (the pace before that says little)
LEFT_AFTER_S = 20.0  # and this long into its run


def plugin_kinds() -> frozenset[str]:
    """The plugins' own local kinds of job, "<plugin id>.<name>" (pomona/plugins): each runs on its plugin's lane, one
    at a time, and can be cancelled while it runs."""
    from ..plugins import registry

    return frozenset(f"{p.id}.{k.name}" for p in registry.REGISTRY.plugins() for k in p.jobs)


def plugin_kind(kind: object):  # -> tuple[Plugin, JobKind] | None
    """The plugin and its JobKind for a plugin kind named by its full name or one of its aliases (API 2)."""
    from ..plugins import registry

    return registry.REGISTRY.kind(kind)


def canonical(kind: str) -> str:
    """A job kind's name as the queue knows it: an alias of a plugin's kind (its name before it was a plugin's, as
    explicit_scan for explicit.scan) becomes the kind's full name; any other name is as given."""
    if kind in DEVICE_KINDS or kind in LOCAL_KINDS:
        return kind
    found = plugin_kind(kind)
    return f"{found[0].id}.{found[1].name}" if found else kind


PENDING = ("queued", "waiting")
ACTIVE = ("queued", "waiting", "running")
CARRY_KINDS = (
    "send",
    "remove",
    "replace",
    "renumber",
    "fix_covers",
    "flag_explicit",
)  # iPod changes worth keeping across restarts


def stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def new_uid() -> str:
    """A job's unique id (contract C2): the time it was created, which keeps ids sorted by time, plus a random
    suffix, so two jobs created in the same second never share a backup, report or working folder."""
    return f"{jobs.stamp()}_{secrets.token_hex(3)}"


def tag_backup_dir(job: Job) -> Path:
    return config.REPORTS / "tag_backups" / job.uid


def _songs_in(kind: str, params: JSONObject | None) -> int:
    """A first count of the songs a job covers, before it has read anything."""
    p = params or {}
    try:
        found = plugin_kind(kind) if "." in kind else None
        if found and found[1].songs is not None:
            return _plugin_songs(found[1].songs, p)
        if kind in ("preview", "send"):
            # an album in disc folders counts the songs of all its discs (14 Dec 2026)
            return len(p["files"]) if p.get("files") else len(albumfolder.songs(Path(p["folder"])))
        if kind == "remove":
            return len(p.get("ids") or [])
        if kind == "replace":
            return 1
        if kind == "renumber":
            return len(p.get("numbers") or {})
        if kind == "fix_covers":
            return len(p.get("images") or p.get("ids") or [])
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as e:  # params of another shape: no first count
        log.debug("no first song count for a %s job: %s: %s", kind, type(e).__name__, e)
    return 0


def _plugin_songs(count: Callable[[JSONObject], int], params: JSONObject) -> int:
    try:
        n = count(params)
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 0
    except Exception as e:  # noqa: BLE001 - a plugin's count is only a first guess: none rather than no job
        log.debug("a plugin's first song count failed: %s: %s", type(e).__name__, e)
        return 0


class Job:
    # what a job holds besides its id, kind, title and params (set in __init__ and as it runs)
    state: str  # queued, waiting, running, done, failed, cancelled
    verdict: str | None
    error: str | None
    result: dict[str, object] | None
    log: list[str]
    created: float
    started: float | None
    finished: float | None
    temp_paths: list[Path]

    def __init__(self, kind: str, title: str, params: JSONObject, device: bool = True, udid: str = "") -> None:
        kind = canonical(kind)  # an older name of a plugin's kind (an inbox request, a test) is its new name
        self.id, self.kind, self.title, self.params, self.device = next(jobs._ids), kind, title, params, device
        self.udid = udid  # a device job's iPod: set when it is made, or when it starts (the default iPod then)
        self.state, self.verdict, self.error, self.result = "queued", None, None, None
        self.log, self.created, self.started, self.finished = [], time.time(), None, None
        self.uid = jobs.new_uid()
        self.stamp = self.uid[:15]  # the time part, for display
        self.tracks = jobs._songs_in(kind, params)  # songs this job works on; refined once the job knows exactly
        self.cancelled = False
        self.temp_paths = []  # working folders removed when the job ends, whatever happens
        self.keep_work = False  # set when a failed write-back leaves the cleaned copies needed
        # the matching plugin's answers this job was given, by folder and signature (jobs/album.matcher): a job that
        # checks its album again (the genre came late) doesn't ask again
        self.matched: dict[tuple[str, tuple[object, ...]], MatchAnswer | None] = {}
        self.told_ended = False  # the plugins have been told it ended (Manager._ended): once only
        self.progress: float | None = (
            None  # how far along a running job is (0 to 1), for a job that says (set_progress)
        )
        self.progress_item: tuple[str, float] | None = None  # the item it works on now, and how far through it

    def set_progress(self, fraction: float, item: str | None = None, item_fraction: float = 0.0) -> None:
        """How far along this job is (0 to 1): Activity shows it as a % with the time left. It never goes back (8 Dec
        2026: a scan's %, explicit_content/explicit/progress.py). item: the one it works on now (a scan's song, by its
        file name) and how far through that one, for the window to show beside it."""
        f = min(1.0, max(0.0, float(fraction)))
        self.progress = f if self.progress is None else max(self.progress, f)
        if item is not None:
            self.progress_item = (item, min(1.0, max(0.0, float(item_fraction))))

    def progress_view(self, now: float | None = None) -> JobProgress | None:
        """A running job's progress as the window shows it: the % done, and the seconds left at the pace so far once
        it is LEFT_FROM along and LEFT_AFTER_S into its run (None before)."""
        if self.progress is None or self.state != "running":
            return None
        p, now = self.progress, time.time() if now is None else now
        ran = now - self.started if self.started else 0.0
        left = round(ran * (1 - p) / p) if p >= LEFT_FROM and ran >= LEFT_AFTER_S else None
        view: JobProgress = {"pct": int(p * 100), "left_s": left}
        if self.progress_item is not None:
            view["item"], view["item_pct"] = self.progress_item[0], int(self.progress_item[1] * 100)
        return view

    def say(self, m: str) -> None:
        line = f"{datetime.datetime.now():%H:%M:%S} {m}"
        self.log.append(line)
        if self.listener:
            self.listener(self, line)

    listener: Callable[[Job, str], object] | None = None  # told every line (the inbox's reports)
    waiting_for: str | None = None  # why a device job is waiting, as last said

    def view(self, full: bool = False) -> JobView:
        v: JobView = {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "state": self.state,
            "verdict": self.verdict,
            "error": self.error,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "tracks": self.tracks,
            "log": self.log if full else self.log[-6:],
        }
        if (prog := self.progress_view()) is not None:
            v["progress"] = prog
        if isinstance(self.params, dict) and isinstance(self.params.get("folder"), str):
            v["folder"] = self.params["folder"]  # which album a job works on (an album tile shows its scan's %)
        if self.device:
            from ..devices import main

            v["ipod"], v["ipod_name"] = self.udid, main.label(self.udid) if self.udid else ""
        if full:
            v["result"] = self.result
            v["params"] = self.params
        return v

    def report(self, state: str | None = None) -> None:
        """The job's report in reports/<kind>_<uid>.json (contract C2): its full view, and the version of Pomona that
        ran it (app_version, as the status and app.log's first line give it). state: the state it ends in, when the
        report is written before that state is set (Manager._run)."""
        from ..updater import current_version  # looked up when the report is written, so a patched version shows

        rep = {**self.view(full=True), **({"state": state} if state else {}), "app_version": current_version()}
        try:
            fsutil.atomic_write_json(config.REPORTS / f"{self.kind}_{self.uid}.json", rep, indent=2)
        except (OSError, TypeError, ValueError) as e:
            log.warning("could not save the report of job %s: %s", self.uid, e)
