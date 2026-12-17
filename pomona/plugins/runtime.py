"""The plugins at work: the Runtime the app makes (server.App) runs the hooks, keeps each plugin's proposals, runs
its jobs and answers the window.

Plan, then Go (the owner's decision, 1 Dec 2026): a plugin never acts on what it finds on its own. It proposes a plan
(a Proposal: every file it will extract, copy, rename, tag, archive and send, with where to), which waits in the
window for Go (or Skip). Only with its hands-off setting on does a plan it found go straight through. A drop of its
files makes a plan too, which waits for Go unless the plugin's drop setting says a drop goes straight through. A plan
marked owner_only (bulk work) waits for the owner's Go whatever those settings say.

Slow work (a full check of a big download before its plan is made) doesn't belong in watch, which runs in the
watcher's look: the plugin hands it to Host.submit, which runs it on the runtime's own thread, one piece at a time,
and keeps the plan it hands back as if watch had returned it.

A job that ends (any kind, API 3) is handed to each plugin switched on that listens (Plugin.job_ended), on a thread of
the runtime's own (plugin-ended), one ended job at a time and in the order they ended: the job's thread only queues it.
The plans a plugin returns are kept as its watch's are.

  Host         a hook's view of the app: the plugin's checked settings, its state folder, folder watches, the main iPod,
               and submit (slow work on the runtime's own thread, handing back a plan)
  JobContext   a plugin job's view: its log, whether it was cancelled, its proposal, and send (the album to an iPod)
  Runtime      claim (drops), tick (the watcher's looks), propose / go / skip, run_job, and the views for the API

Each plugin's proposals are kept in <data>/plugins/<id>/proposals.json (the newest KEEP finished ones, and every one
still waiting), so a plan waiting for Go is still there after a restart."""

from __future__ import annotations

import fnmatch
import functools
import json
import logging
import os
import queue
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import config, jobs
from ..core import fsutil
from ..core.albumpolicy import AlbumPolicy
from ..core.models import JobView
from . import external, registry
from .base import (
    ACTIONS,
    MAX_ART,
    MAX_PENDING,
    MAX_STEPS,
    MAX_TEXT,
    ActivityNote,
    Drop,
    DropItem,
    JobEnded,
    JobKind,
    Plugin,
    Proposal,
    Route,
    Status,
    Step,
)

if TYPE_CHECKING:
    from ..jobs.manager import Manager

log = logging.getLogger(__name__)

KEEP = 100  # finished proposals kept per plugin
PROPOSAL_ID = re.compile(r"p_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}")
WAITING, APPROVED, SKIPPED, DONE, FAILED, STOPPED = "waiting", "approved", "skipped", "done", "failed", "stopped"
CAN_GO = (WAITING, FAILED, STOPPED)
VERIFY_EVERY = 60.0  # seconds between checks that a folder plugin's files are still the ones trusted
NOTES_EVERY = 5.0  # seconds between asks of the plugins' activity hooks (the watcher's look, or Activity's rows)
UID = re.compile(r"\d{8}_\d{6}_[0-9a-f]{6}")  # a job's uid (contract C2)


Later = Callable[[], "Proposal | list[Proposal] | None"]  # slow work for Host.submit: the plan (or plans) it found


class RouteOff(LookupError):
    """A route of a plugin switched off: the request is answered 404 with this message."""


class Cancelled(Exception):
    """A plugin job saw its Cancel (JobContext.check)."""


# ---- folder watches: cheap looks, only names, sizes and times -----------------------------------------------------
@dataclass(frozen=True)
class Seen:
    """An entry of a watched folder that has settled (the same size and time at two looks)."""

    path: str
    name: str
    is_dir: bool
    size: int
    mtime: float

    @property
    def key(self) -> str:
        """What it is, for a proposal's key: the same name, size and time is the same thing found again."""
        return f"{self.name}|{self.size}|{int(self.mtime)}"


class FolderWatch:
    """The entries directly in a folder whose names match patterns (fnmatch, any letter case), each reported once it
    has settled: its size and time the same at two looks at least settle seconds apart (a download still being
    written keeps changing). Reads only the folder's listing and each entry's stat (for a folder, its own and its
    files' sizes and times one level down), never a file's contents."""

    def __init__(self, folder: str | Path, patterns: tuple[str, ...] = ("*",), settle: float = 2.0) -> None:
        self.folder, self.patterns, self.settle = Path(folder), patterns, settle
        self._last: dict[str, tuple[tuple[int, int], float]] = {}  # name -> (signature, first seen at)
        self._told: dict[str, tuple[int, int]] = {}  # name -> the signature reported

    def _sig(self, e: os.DirEntry[str]) -> tuple[int, int] | None:
        try:
            st = e.stat()
            if not e.is_dir():
                return (st.st_size, st.st_mtime_ns)
            size, newest = 0, st.st_mtime_ns
            with os.scandir(e.path) as it:
                for c in it:
                    if c.is_file():
                        cs = c.stat()
                        size, newest = size + cs.st_size, max(newest, cs.st_mtime_ns)
            return (size, newest)
        except OSError:
            return None

    def look(self, now: float | None = None) -> list[Seen]:
        now = time.time() if now is None else now
        out: list[Seen] = []
        try:
            with os.scandir(self.folder) as it:
                entries = [e for e in it if any(fnmatch.fnmatch(e.name.lower(), p.lower()) for p in self.patterns)]
        except OSError:
            return out
        names = set()
        for e in entries:
            if e.name.startswith((".", "~$")) or e.name.lower().endswith((".part", ".crdownload", ".tmp")):
                continue
            sig = self._sig(e)
            if sig is None:
                continue
            names.add(e.name)
            was = self._last.get(e.name)
            if was is None or was[0] != sig:
                self._last[e.name] = (sig, now)
                continue
            if now - was[1] >= self.settle and self._told.get(e.name) != sig:
                self._told[e.name] = sig
                out.append(Seen(e.path, e.name, e.is_dir(), sig[0], sig[1] / 1e9))
        for gone in set(self._last) - names:
            self._last.pop(gone, None)
            self._told.pop(gone, None)
        return out


# ---- what a hook and a job see ---------------------------------------------------------------------------------
class Host:
    """A plugin hook's view of the app."""

    def __init__(self, runtime: Runtime, plugin: Plugin, owner: bool = False) -> None:
        """owner: the hook runs for something the owner did (a route of its own) or inside its own job, so it may
        queue jobs (queue); the unattended hooks (watch, claim, submitted work) get a Host that may not."""
        self.runtime, self.plugin, self.owner = runtime, plugin, owner

    @property
    def config(self) -> registry.Config:
        return registry.config_of(self.plugin)

    @property
    def settings(self) -> dict[str, object]:
        """Its own settings, each checked (an unusable one reads as its default)."""
        return self.config.settings

    @property
    def state_dir(self) -> Path:
        """<data>/plugins/<id>: the plugin's own files (made when asked for)."""
        d = config.DATA / "plugins" / self.plugin.id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def main_ipod(self) -> str:
        """The main iPod's UDID ("" before Pomona knows one; the simulated iPod in test mode)."""
        from ..devices import main, store

        return store.FAKE if self.runtime.manager.fake else main.main()[0]

    def ipod_albums(self, udid: str = "", songs: bool = False) -> list[dict[str, object]]:
        """The albums on an iPod (the main one by default) as Pomona last read its library: each {"album",
        "album_artist", "tracks"}, and with songs, its songs too ("songs": [{"track", "title", "artist"}], in track
        order: a plugin compares them with its folder, 4 Dec 2026). [] for an iPod not read yet (or none known)."""
        from .. import library
        from ..devices import store

        udid = udid or self.main_ipod()
        if not udid:
            return []
        try:  # its folders as they are (store.dirs would make them for an iPod never read)
            snap = library.load_snapshot(store.Dirs(store.check(udid), fsutil.within(store.root(), udid)))
        except ValueError:  # not an iPod's id
            return []
        by_album: dict[object, list[dict[str, object]]] = {}
        if songs:
            for s in (snap or {}).get("songs") or []:
                row = {"track": s.get("track") or 0, "title": s.get("title") or "", "artist": s.get("artist") or ""}
                by_album.setdefault(s.get("album_id"), []).append(row)
        out: list[dict[str, object]] = []
        for a in (snap or {}).get("albums") or []:
            row = {
                "album": a.get("album") or "",
                "album_artist": a.get("album_artist") or "",
                "tracks": a.get("tracks") or 0,
            }
            if songs:
                row["songs"] = sorted(by_album.get(a.get("id"), []), key=lambda r: int(str(r["track"] or 0)))
            out.append(row)
        return out

    def folder_watch(self, name: str, folder: str | Path, patterns: tuple[str, ...] = ("*",)) -> FolderWatch:
        """The watch of one folder, kept between looks (a new one when the folder setting changes)."""
        return self.runtime._watch(self.plugin.id, name, folder, patterns)

    def proposals(self) -> list[Proposal]:
        return self.runtime.store(self.plugin.id).all()

    def known(self, key: str) -> bool:
        """Whether a proposal about this key exists already (in any state): found again, it isn't proposed again."""
        return self.runtime.store(self.plugin.id).by_key(key) is not None

    def submit(self, fn: Later, key: str) -> bool:
        """Slow work (a full check of a big download, a read of every file of a folder) off the watcher's look: fn
        runs on the runtime's own thread, one piece at a time across the plugins, and the plan (or plans) it returns
        is kept as one its watch found (going straight through when the plugin is hands-off, unless it is
        owner_only); None for nothing to propose. key names the work (the same as the plan's key, as a rule):
        work already waiting or running under that key, or about a key already proposed, is not submitted again.
        False when it wasn't submitted. ValueError past MAX_PENDING pieces waiting for this plugin. A failure in fn
        is the plugin's problem, shown in the window, as a hook's is; fn is not run if the plugin was switched off
        meanwhile."""
        return self.runtime.submit(self.plugin, fn, key)

    @property
    def pending(self) -> list[str]:
        """The keys of its submitted work still waiting or running."""
        return self.runtime.pending(self.plugin.id)

    def data(self, name: str) -> Path:
        """(API 2) One of its own data folders (Plugin.data_folders): <data>/<name>, as it was before the feature
        became a plugin. Not made here."""
        if name not in self.plugin.data_folders:
            raise ValueError(f"{self.plugin.name} has no data folder {name!r}")
        return config.DATA / name

    def local_album(self, album: object, album_artist: object) -> Path | None:
        """(API 2) Where an album on the iPod is on this PC (localcopies.find_folder): the folder it was last sent
        from whole, else an album folder in the music folders whose tags name it; None when none is found."""
        from .. import localcopies

        return localcopies.find_folder(self.runtime.manager, album, album_artist)

    def local_songs(self, folder: str | Path, songs: Iterable[Mapping[str, object]]) -> dict[str, str | None]:
        """(API 2) Which file of the folder each song is (by the song's id, as the window has it: title, disc and
        track), or None for a song no file clearly is (localcopies.match_files)."""
        from .. import localcopies

        return localcopies.match_files(Path(folder), songs)

    def archive_state(self) -> dict[str, object]:
        """(API 2) The archive folder (Settings: the NAS, say), when the list of its albums local_album looks in was
        made, how many albums it has, and whether it is being made now (localcopies.ArchiveIndex.state)."""
        from .. import localcopies

        return localcopies.ARCHIVE.state()

    def album_policy(self, folder: str | Path, album_artist: str | None) -> AlbumPolicy:
        """(API 2) An album's policy as a send sees it (the first plugin switched on that owns it, else Pomona's general
        rules): the marker style and lyrics screen it asks for."""
        return registry.album_policy(folder, album_artist)

    def queue(self, kind: str, params: Mapping[str, object], title: str = "") -> JobView:
        """(API 2) Queue one of its own kinds of job now, by its short name, and get the job's view. Only for something
        the owner did (a route of its own) or from inside its own job: what a plugin finds on its own is a plan that
        waits for Go (Plan, then Go), so the unattended hooks are refused (ValueError)."""
        if not self.owner:
            raise ValueError(
                "a plugin queues a job only for something the owner did or from its own job; what it finds on its own "
                "is a plan that waits for Go"
            )
        return self.runtime.queue(self.plugin, kind, params, title)


class JobContext:
    """A plugin job's view: say a line in Activity, check for Cancel, read its proposal, send an album."""

    def __init__(self, runtime: Runtime, plugin: Plugin, job: jobs.Job) -> None:
        self.runtime, self.plugin, self.job = runtime, plugin, job
        self.host = Host(runtime, plugin, owner=True)
        pid = job.params.get("proposal")
        self.proposal = runtime.store(plugin.id).get(pid) if isinstance(pid, str) else None

    @property
    def params(self) -> dict[str, Any]:
        return self.job.params

    @property
    def settings(self) -> dict[str, object]:
        return self.host.settings

    def say(self, line: str) -> None:
        self.job.say(line)

    @property
    def cancelled(self) -> bool:
        return self.job.cancelled

    def check(self) -> None:
        """Raise Cancelled when the owner pressed Cancel: call it between steps."""
        if self.job.cancelled:
            raise Cancelled("cancelled")

    def queue(self, kind: str, params: Mapping[str, object], title: str = "") -> JobView:
        """(API 2) Queue another of its own kinds of job (Host.queue)."""
        return self.host.queue(kind, params, title)

    HOLD_POLL = 2.0  # seconds between looks at the jobs that hold a folder

    def wait_for_sends(self, folder: str | Path, also: Iterable[str] = ()) -> None:
        """(Pomona's own plugins only, 17 Dec 2026) Wait while a send or replace of this album folder runs, or a job of
        one of the kinds named in also (another plugin's job that rewrites the same files), saying so once in the log:
        a send's write-back rewrites the files a job that changes the folder is about to change. Returns at once when
        none runs, or when the job is cancelled meanwhile (check then raises)."""
        key = os.path.normcase(os.path.normpath(folder))
        said = False
        while not self.job.cancelled:
            busy = [
                j
                for j in self.runtime.manager.list_jobs()
                if j.state == "running"
                and j is not self.job
                and (
                    j.kind in tuple(also)
                    or (
                        j.kind in ("send", "replace")
                        and os.path.normcase(os.path.normpath(_sent_folder(j.params))) == key
                    )
                )
            ]
            if not busy:
                return
            if not said:
                self.say(f"waiting for {busy[0].title} to finish: it writes to the same folder")
                said = True
            time.sleep(self.HOLD_POLL)

    def send(
        self, folder: str | Path, files: list[str] | None = None, title: str = "", update_only: bool = False
    ) -> dict[str, object]:
        """(e) An album folder to an iPod, as a hands-off import (it stops for the owner only when something needs
        them): to the iPod its proposal names (a drop's: the one shown in the window; one found on its own: the main
        iPod), waiting in the queue until that iPod is connected, by USB or Wi-Fi. Returns the send job's view.
        update_only: bring the iPod's copy of the album (under its name, or an older one) up to the folder, and
        nothing else: an album the iPod doesn't have is not added, and no song of it is removed."""
        udid = str((self.proposal.udid if self.proposal else "") or self.params.get("udid") or "")
        origin = self.proposal.origin if self.proposal else "found"
        if not udid and origin == "found":
            udid = self.host.main_ipod()
        if not udid:
            raise ValueError("Pomona doesn't know a main iPod yet: plug it in once, then try again")
        folder = Path(folder)
        params: dict[str, object] = {"folder": str(folder), "auto": True}
        params["remove_missing"] = not files and not update_only
        params["plugin"] = self.plugin.id
        if update_only:
            params["update_only"] = True
        if files:
            params["files"] = list(files)
        j = jobs.Job("send", title or f"{self.plugin.name}: send {folder.name}", params, udid=udid)
        self.runtime.manager.submit(j)
        if self.proposal is not None:
            self.runtime._add_job(self.plugin.id, self.proposal.id, j)
        from ..devices import main

        what = "an update of" if update_only else "the send of"
        self.say(f"queued {what} {folder.name} to {main.label(udid)}; it waits until that iPod is connected")
        return dict(j.view())


def _sent_folder(params: Mapping[str, Any]) -> str:
    """The album folder a send (its folder) or a replace (its file's folder) writes to."""
    if params.get("folder"):
        return str(params["folder"])
    return str(Path(str(params["file"])).parent) if params.get("file") else ""


# ---- each plugin's proposals ------------------------------------------------------------------------------------
def _fields(d: dict[str, Any]) -> dict[str, Any]:
    keep = set(Proposal.__dataclass_fields__)
    return {k: v for k, v in d.items() if k in keep}


class Store:
    """One plugin's proposals, in memory and in proposals.json."""

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self.file = config.DATA / "plugins" / plugin_id / "proposals.json"
        self._lock = threading.RLock()
        self._unread = False  # proposals.json was there but couldn't be opened: not saved over until it is read
        self._items: list[Proposal] = self._read()

    def _read(self) -> list[Proposal]:
        """The proposals in proposals.json. One that can't be opened now counts as none for the moment and is not
        saved over (save) until it is read (5 Dec 2026); one that isn't JSON is kept aside (fsutil.set_aside)."""
        try:
            raw = fsutil.read_json(self.file)
        except FileNotFoundError:
            raw = []
        except OSError as e:
            log.warning("plugin %s: its proposals can't be read now (%s); none shown until they can", self.plugin_id, e)
            self._unread = True
            return []
        except ValueError as e:
            fsutil.set_aside(self.file, e)
            raw = []
        self._unread = False
        out = []
        for d in raw if isinstance(raw, list) else []:
            if not isinstance(d, dict):
                continue
            try:
                p = Proposal(**_fields(d))
                p.steps = [Step(**s) for s in d.get("steps") or []]
                if PROPOSAL_ID.fullmatch(p.id):
                    out.append(p)
            except (TypeError, ValueError) as e:
                log.warning("plugin %s: a proposal can't be read back: %s", self.plugin_id, e)
        return out

    def _catch_up(self) -> bool:
        """If proposals.json couldn't be read before, read it now, keeping what it holds before the proposals made
        since. False while it still can't be read."""
        if self._unread:
            have = {p.id for p in self._items}
            self._items = [p for p in self._read() if p.id not in have] + self._items
        return not self._unread

    def save(self) -> None:
        with self._lock:
            if not self._catch_up():  # still unreadable: left as it is rather than saved over
                log.warning("plugin %s: its proposals can't be opened now, so they were not saved", self.plugin_id)
                return
            done = [p for p in self._items if p.state not in (WAITING, APPROVED)]
            drop = {id(p) for p in done[:-KEEP]} if len(done) > KEEP else set()
            self._items = [p for p in self._items if id(p) not in drop]
            data = [asdict(p) for p in self._items]
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            fsutil.atomic_write_json(self.file, data)
        except OSError as e:
            log.warning("plugin %s: its proposals could not be saved: %s", self.plugin_id, e)

    def all(self) -> list[Proposal]:
        with self._lock:
            self._catch_up()
            return list(self._items)

    def get(self, pid: str) -> Proposal | None:
        with self._lock:
            return next((p for p in self._items if p.id == pid), None)

    def by_key(self, key: str) -> Proposal | None:
        with self._lock:
            return next((p for p in reversed(self._items) if p.key == key), None)

    def add(self, p: Proposal) -> Proposal:
        with self._lock:
            self._items.append(p)
        self.save()
        return p


def _check_proposal(p: Proposal, plugin: Plugin) -> None:
    kinds = {k.name for k in plugin.jobs}
    if p.kind not in kinds:
        raise ValueError(f"plugin {plugin.id}: a proposal's kind must be one of its jobs ({', '.join(kinds)})")
    for what, v in (("key", p.key), ("title", p.title)):
        if not isinstance(v, str) or not v.strip() or len(v) > MAX_TEXT:
            raise ValueError(f"plugin {plugin.id}: a proposal's {what} must be text")
    if not isinstance(p.summary, str) or len(p.summary) > MAX_TEXT:
        raise ValueError(f"plugin {plugin.id}: a proposal's summary must be text")
    if not isinstance(p.owner_only, bool):
        raise ValueError(f"plugin {plugin.id}: a proposal's owner_only must be true or false")
    for what, v in (("go_label", p.go_label), ("skip_label", p.skip_label)):
        if not isinstance(v, str) or len(v) > 40 or (v and not plugin.part_of_pomona):
            raise ValueError(f"plugin {plugin.id}: a proposal's {what} must be a few words, from Pomona's own plugins")
    if not p.steps or len(p.steps) > MAX_STEPS:
        raise ValueError(f"plugin {plugin.id}: a proposal needs its plan: 1 to {MAX_STEPS} steps")
    for s in p.steps:
        if s.action not in ACTIONS or not s.text or len(s.text) > MAX_TEXT:
            raise ValueError(f"plugin {plugin.id}: a step needs an action ({', '.join(ACTIONS)}) and its text")
    json.dumps(p.params)  # the params must be JSON: they are saved, and become the job's


PICTURES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}  # a picture's first bytes, its type


def _has_art(plugin_id: str) -> bool:
    """Whether a plugin gives pictures for its plans (it fills in the art hook): the page asks for each, then."""
    p = registry.REGISTRY.get(plugin_id)
    return p is not None and type(p).art is not Plugin.art


def _picture(f: str | Path, root: Path) -> tuple[bytes, str] | None:
    """The picture a plugin named, if it is a JPEG or PNG of at most MAX_ART bytes inside its folder (root)."""
    try:
        path = Path(f).resolve()
        if not path.is_relative_to(root.resolve()) or path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            log.warning("a plugin's picture must be a .jpg or .png in its own folder, not %s", f)
            return None
        if not path.is_file() or path.stat().st_size > MAX_ART:
            return None
        data = path.read_bytes()
    except OSError, ValueError, TypeError:
        return None
    kind = next((t for magic, t in PICTURES.items() if data.startswith(magic)), None)
    return (data, kind) if kind and len(data) <= MAX_ART else None


# ---- the runtime ------------------------------------------------------------------------------------------------
class Runtime:
    """The plugins at work for one app: made by server.App, which hands it the job manager."""

    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self._stores: dict[str, Store] = {}
        self._watches: dict[tuple[str, str], tuple[str, FolderWatch]] = {}
        self._last_look: dict[str, float] = {}
        self._hands_off_tried: set[str] = set()  # waiting plans hands-off has tried to start this run (once each)
        self._last_check: dict[str, float] = {}  # a folder plugin's files last checked against its trust
        self._problems: dict[str, str] = {}  # plugin id -> its last hook's failure, shown in the window
        self._lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._later: queue.Queue[tuple[str, str, Later]] = queue.Queue()
        self._pending: dict[str, list[str]] = {}  # plugin id -> keys of its submitted work, in order
        self._later_idle = threading.Condition(self._lock)
        self._later_thread: threading.Thread | None = None
        self._ended: queue.Queue[tuple[jobs.Job, JobEnded, tuple[str, ...]]] = queue.Queue()  # for job_ended
        self._ended_waiting = 0  # ended jobs queued or being handed to the plugins (settle waits for them)
        self._ended_thread: threading.Thread | None = None
        self._notes: tuple[float, list[tuple[str, ActivityNote]]] | None = None  # (when, (plugin id, note) each)
        self._notes_lock = threading.Lock()
        manager.plugins = self
        manager.watchers.append(self.tick)

    # ---- helpers ----
    def store(self, plugin_id: str) -> Store:
        with self._lock:
            if plugin_id not in self._stores:
                self._stores[plugin_id] = Store(plugin_id)
            return self._stores[plugin_id]

    def host(self, plugin: Plugin, owner: bool = False) -> Host:
        return Host(self, plugin, owner)

    def _watch(self, pid: str, name: str, folder: str | Path, patterns: tuple[str, ...]) -> FolderWatch:
        with self._lock:
            have = self._watches.get((pid, name))
            if have is None or have[0] != str(folder) or have[1].patterns != patterns:
                have = (str(folder), FolderWatch(folder, patterns))
                self._watches[(pid, name)] = have
            return have[1]

    def _hook(self, plugin: Plugin, what: str, fn: Callable[[], Any], default: Any) -> Any:
        """A hook, run so that its failure is the plugin's problem (logged and shown in the window), never the app's."""
        try:
            got = fn()
            if self._problems.get(plugin.id, "").startswith(f"{what}:"):
                self._problems.pop(plugin.id, None)
            return got
        except Exception as e:  # noqa: BLE001 - a plugin's mistake must not stop the drop, the watcher or the view
            self._problems[plugin.id] = registry.failed(plugin, what, e)[:MAX_TEXT]
            return default

    # ---- (a) drops ----
    def claim(self, items: list[DropItem], udid: str) -> tuple[list[dict[str, object]], list[DropItem]]:
        """Offer the dropped items to each plugin that is on and claims drops, in turn. Returns what they took (with
        the plan each made, waiting for Go unless the plugin's drop setting says go) and the items left."""
        rest, claimed = list(items), []
        for p, c in registry.enabled():
            if not p.claims_drops or not rest:
                continue
            offered = tuple(rest)
            got = self._hook(p, "claim", functools.partial(p.claim, self.host(p), Drop(offered, udid)), [])
            taken: set[str] = set()
            for item, prop in got or []:
                if item not in offered or item.path in taken:
                    continue
                taken.add(item.path)
                entry: dict[str, object] = {"path": item.path, "name": item.name, "plugin": p.id, "plugin_name": p.name}
                if prop is not None:
                    prop.origin, prop.udid = "drop", prop.udid or udid
                    got_prop = self._hook(p, "claim", functools.partial(self.propose, p, prop, True), None)
                    made = got_prop[0] if got_prop else None
                    if made is not None:
                        if c.drop_go and made.state == WAITING and not made.owner_only:
                            made = self.go(p.id, made.id, by="drop")
                        entry["proposal"] = self.proposal_view(made)
                claimed.append(entry)
            rest = [i for i in rest if i.path not in taken]
        return claimed, rest

    # ---- (b) the watcher's looks ----
    def tick(self, now: float | None = None) -> int:
        """Called at the end of every look by the watcher: each plugin that is on and watches gets its look when its
        watch_every has passed. Returns the plans proposed."""
        if not self._tick_lock.acquire(blocking=False):
            return 0  # the last tick is still running
        try:
            now = time.time() if now is None else now
            n = 0
            for p, _c in registry.enabled():
                if registry.REGISTRY.source(p.id) and now - self._last_check.get(p.id, 0.0) >= VERIFY_EVERY:
                    self._last_check[p.id] = now
                    if not external.verify(p.id):
                        continue  # its files changed: switched off for this run
                if p.watch_every and now - self._last_look.get(p.id, 0.0) >= p.watch_every:
                    self._last_look[p.id] = now
                    n += self.look(p.id)
                if _c.hands_off:
                    self._start_waiting(p)
            self.notes(NOTES_EVERY)
            return n
        finally:
            self._tick_lock.release()

    def look(self, plugin_id: object) -> int:
        """One plugin's look now (the watcher's, or Look now in the window): the plans it proposes, each going
        straight through when the plugin is hands-off. Returns how many were new."""
        p = self._enabled(plugin_id)
        found = self._hook(p, "watch", functools.partial(p.watch, self.host(p)), [])
        return sum(self._found(p, prop, "watch") for prop in found or [])

    def _start_waiting(self, p: Plugin) -> int:
        """Hands-off on, with plans it found before still waiting (found while it was off): they go now, so switching
        hands-off on picks them up (2 Dec 2026). Not drops (drop_go decides those) and never owner_only ones; each
        is tried once a run, so a plan that can't start isn't retried on every look. Returns how many started."""
        started = 0
        for prop in self.store(p.id).all():
            if prop.state != WAITING or prop.origin != "found" or prop.owner_only or prop.id in self._hands_off_tried:
                continue
            self._hands_off_tried.add(prop.id)
            try:
                self.go(p.id, prop.id, by="hands-off")
                started += 1
            except (ValueError, OSError) as e:
                log.warning("plugin %s: hands-off couldn't start %s: %s", p.id, prop.title, e)
        return started

    def _found(self, p: Plugin, prop: Proposal, what: str) -> bool:
        """A plan a plugin found on its own (by watch, or by work it submitted): kept, and going straight through when
        the plugin is hands-off and the plan isn't owner_only. Whether it was new."""
        prop.origin = "found"
        made, new = self._hook(p, what, functools.partial(self.propose, p, prop), (None, False))
        if made is None or not new:
            return False  # proposed before, or not a plan it may propose
        if registry.config_of(p).hands_off and made.state == WAITING and not made.owner_only:
            try:
                self.go(p.id, made.id, by="hands-off")
            except ValueError as e:  # started meanwhile by the watcher's hands-off pass (_start_waiting): a race
                log.info("plugin %s: %s went already (%s)", p.id, made.title, e)
        return True

    # ---- slow work: Host.submit ----
    def submit(self, plugin: Plugin, fn: Later, key: str) -> bool:
        if not callable(fn):
            raise ValueError(f"plugin {plugin.id}: submit takes the work to run")
        if not isinstance(key, str) or not key.strip() or len(key) > MAX_TEXT:
            raise ValueError(f"plugin {plugin.id}: submitted work needs a key (text)")
        with self._lock:
            keys = self._pending.setdefault(plugin.id, [])
            if key in keys or self.store(plugin.id).by_key(key) is not None:
                return False
            if len(keys) >= MAX_PENDING:
                raise ValueError(f"plugin {plugin.id}: {MAX_PENDING} pieces of work are waiting already")
            keys.append(key)
            if self._later_thread is None or not self._later_thread.is_alive():
                self._later_thread = threading.Thread(target=self._later_loop, daemon=True, name="plugin-later")
                self._later_thread.start()
        self._later.put((plugin.id, key, fn))
        return True

    def pending(self, plugin_id: str) -> list[str]:
        with self._lock:
            return list(self._pending.get(plugin_id, []))

    def _later_loop(self) -> None:
        """The runtime's own thread for submitted work (a daemon: closing Pomona doesn't wait for a long check; what
        it found is found again at the next look)."""
        while True:
            pid, key, fn = self._later.get()
            try:
                self._run_later(pid, key, fn)
            except Exception:  # broad on purpose: one plugin's work must not stop the others'
                log.exception("plugin %s: submitted work %r failed", pid, key)
            finally:
                with self._lock:
                    keys = self._pending.get(pid, [])
                    if key in keys:
                        keys.remove(key)
                    self._later_idle.notify_all()

    def _run_later(self, pid: str, key: str, fn: Later) -> None:
        p = registry.REGISTRY.get(pid)
        if p is None or not registry.config_of(p).enabled or registry.REGISTRY.off(p.id):
            log.info("plugin %s: its work %r was not run: the plugin is off now", pid, key)
            return
        got = self._hook(p, "submit", fn, None)
        for prop in got if isinstance(got, list) else [got] if got is not None else []:
            if not isinstance(prop, Proposal):
                self._problems[p.id] = f"submit: its work handed back {type(prop).__name__}, not a Proposal"
                continue
            self._found(p, prop, "submit")

    # ---- jobs that ended: Plugin.job_ended (API 3) ----
    def job_ended(self, job: jobs.Job, state: str) -> None:
        """Manager._ended, on the job's thread just before its end state shows: the job's end queued for the plugins
        switched on that listen, as a frozen copy (JobEnded) taken now. Quick: no plugin code runs here."""
        listening = tuple(p.id for p, _c in registry.enabled() if type(p).job_ended is not Plugin.job_ended)
        if not listening:
            return
        ended = JobEnded.of(job.kind, state, job.verdict, job.params, job.result, job.uid, job.title)
        with self._lock:
            self._ended_waiting += 1
            if self._ended_thread is None or not self._ended_thread.is_alive():
                self._ended_thread = threading.Thread(target=self._ended_loop, daemon=True, name="plugin-ended")
                self._ended_thread.start()
        self._ended.put((job, ended, listening))

    ENDED_SHOWS = 10.0  # seconds the plugin-ended thread waits for a job's end state to show before telling anyway

    def _ended_loop(self) -> None:
        """The runtime's own thread for jobs that ended (a daemon, like plugin-later): each is handed over once its end
        state shows (Manager._ended tells the runtime just before it does)."""
        while True:
            job, ended, listening = self._ended.get()
            end = time.time() + self.ENDED_SHOWS
            while job.state in jobs.ACTIVE and time.time() < end:
                time.sleep(0.005)
            try:
                for pid in listening:
                    try:
                        self._tell_ended(pid, ended)
                    except Exception:  # broad on purpose: one plugin's trouble must not keep the others from hearing
                        log.exception("plugin %s couldn't be told that a %s job ended", pid, ended.kind)
            finally:
                with self._lock:
                    self._ended_waiting -= 1
                    self._later_idle.notify_all()

    def _tell_ended(self, pid: str, ended: JobEnded) -> None:
        """One plugin's job_ended, if it is still on: its failure is its own problem, and the plans it returns are
        kept as its watch's are."""
        p = registry.REGISTRY.get(pid)
        if p is None or not registry.config_of(p).enabled or registry.REGISTRY.off(p.id):
            return
        got = self._hook(p, "job_ended", functools.partial(p.job_ended, self.host(p), ended), [])
        for prop in got if isinstance(got, list) else []:
            if not isinstance(prop, Proposal):
                self._problems[p.id] = f"job_ended: it handed back {type(prop).__name__}, not a Proposal"
                continue
            self._found(p, prop, "job_ended")

    def settle(self, timeout: float = 20.0) -> bool:
        """Wait until no submitted work and no ended job is waiting or running (the tests); whether that is so."""
        end = time.time() + timeout
        with self._lock:
            while any(self._pending.values()) or self._ended_waiting:
                left = end - time.time()
                if left <= 0:
                    return False
                self._later_idle.wait(left)
        return True

    # ---- proposals ----
    def propose(self, plugin: Plugin, prop: Proposal, again: bool = False) -> tuple[Proposal, bool]:
        """Keep a plan, waiting for Go; (the plan, whether it is new). One about a key already proposed is not
        proposed twice: the one there is returned (again: a drop, which makes a new plan unless the last one is still
        waiting or running)."""
        _check_proposal(prop, plugin)
        st = self.store(plugin.id)
        have = st.by_key(prop.key)
        if have is not None and (not again or have.state in (WAITING, APPROVED)):
            return have, False
        prop.id, prop.plugin, prop.state = f"p_{jobs.stamp()}_{secrets.token_hex(3)}", plugin.id, WAITING
        prop.created, prop.decided, prop.by, prop.jobs, prop.note = time.time(), None, "", [], ""
        return st.add(prop), True

    def _enabled(self, plugin_id: object) -> Plugin:
        p = registry.REGISTRY.get(plugin_id)
        if p is None:
            raise ValueError(f"no plugin {plugin_id!r}")
        if not registry.config_of(p).enabled:
            raise ValueError(f"{p.name} is switched off in Settings")
        if why := registry.REGISTRY.off(p.id):
            raise ValueError(f"{p.name} is switched off for this run: {why}")
        return p

    def _proposal(self, plugin_id: object, proposal_id: object) -> tuple[Plugin, Proposal]:
        p = self._enabled(plugin_id)
        if not isinstance(proposal_id, str) or not PROPOSAL_ID.fullmatch(proposal_id):
            raise ValueError("which plan? (id)")
        prop = self.store(p.id).get(proposal_id)
        if prop is None:
            raise ValueError("that plan isn't there any more")
        return p, prop

    def go(self, plugin_id: object, proposal_id: object, by: str = "owner") -> Proposal:
        """Go: the plan's job is queued (the plugin's own thread, Activity shows its log). A plan that failed or was
        stopped can be started again."""
        p, prop = self._proposal(plugin_id, proposal_id)
        self.refresh(p.id)
        if prop.owner_only and by != "owner":
            raise ValueError("that plan waits for the owner's Go")
        kind = next(k for k in p.jobs if k.name == prop.kind)
        params = {**prop.params, "proposal": prop.id, "udid": prop.udid}
        job = jobs.Job(f"{p.id}.{kind.name}", f"{p.name}: {prop.title}"[:MAX_TEXT], params, device=False)
        with self._lock:  # checked and taken in one step: two threads going at once start it once (6 Dec 2026)
            if prop.state not in CAN_GO:
                raise ValueError(f"that plan is {prop.state} already")
            prop.state, prop.decided, prop.by, prop.note = APPROVED, time.time(), by, ""
            prop.jobs = []
        # listed before it can run, so a send it queues at once comes after it; and both under the lock refresh
        # settles plans with, so the status poll never sees it listed but not yet queued (and calls it gone)
        with self._lock:
            self._add_job(p.id, prop.id, job)
            try:
                self.manager.submit(job)
            except Exception:  # broad on purpose: whatever stops the queue taking it, the plan doesn't list it
                prop.jobs = [j for j in prop.jobs if j["id"] != job.id]
                self.store(p.id).save()
                raise
        return prop

    def skip(self, plugin_id: object, proposal_id: object, undo: bool = False) -> Proposal:
        """Skip (not now): the plan is set aside and not proposed again; undo brings it back, waiting for Go."""
        p, prop = self._proposal(plugin_id, proposal_id)
        if undo:
            if prop.state != SKIPPED:
                raise ValueError("only a skipped plan can be brought back")
            prop.state, prop.decided = WAITING, None
        else:
            if prop.state != WAITING:
                raise ValueError(f"that plan is {prop.state}: only one waiting for Go can be skipped")
            prop.state, prop.decided, prop.by = SKIPPED, time.time(), "owner"
        self.store(p.id).save()
        return prop

    def _add_job(self, plugin_id: str, proposal_id: str, job: jobs.Job) -> None:
        st = self.store(plugin_id)
        prop = st.get(proposal_id)
        if prop is None:
            return
        with self._lock:
            prop.jobs.append({"id": job.id, "uid": job.uid, "kind": job.kind, "title": job.title})
        st.save()

    def _job_state(self, rec: dict[str, Any]) -> tuple[str, str]:
        """(state, error) of one of a proposal's jobs: from the job this run, else its report, else "gone"."""
        jid = rec.get("id")
        j = self.manager.get_job(jid) if isinstance(jid, int) else None
        if j is not None and j.uid == rec.get("uid"):
            return j.state, j.error or ""
        try:
            rep = json.loads((config.REPORTS / f"{rec.get('kind')}_{rec.get('uid')}.json").read_text(encoding="utf-8"))
            return str(rep.get("state") or "gone"), str(rep.get("error") or "")
        except OSError, ValueError:
            return "gone", ""

    def refresh(self, plugin_id: str) -> None:
        """An approved plan's state from its jobs: done when every one is done, failed when one failed or was
        cancelled, stopped when Pomona closed before one ran."""
        st, changed = self.store(plugin_id), False
        with self._lock:  # the status poll and the plugin's page may settle plans at the same moment
            changed = self._settle(st)
        if changed:
            st.save()

    def _settle(self, st: Store) -> bool:
        changed = False
        for prop in st.all():
            if prop.state != APPROVED or not prop.jobs:
                continue
            states = [self._job_state(r) for r in prop.jobs]
            if any(s in jobs.ACTIVE for s, _ in states):
                continue
            bad = next(((s, e) for s, e in states if s in ("failed", "cancelled")), None)
            if bad:
                prop.state, prop.note = FAILED, bad[1] or "cancelled"
            elif any(s == "gone" for s, _ in states):
                prop.state, prop.note = STOPPED, "Pomona closed before it finished: press Go to start it again"
            else:
                prop.state = DONE
            changed = True
        return changed

    # ---- its routes (API 2) ----
    def route(self, plugin_id: str, method: str, name: str) -> tuple[Plugin, Route] | None:
        """A plugin's route by its name and method; None when it has none such (or isn't registered); RouteOff when
        it is switched off, in Settings or for this run."""
        p = registry.REGISTRY.get(plugin_id)
        r = next((r for r in p.routes if r.name == name and r.method == method), None) if p else None
        if p is None or r is None:
            return None
        if not registry.config_of(p).enabled or registry.REGISTRY.off(p.id):
            raise RouteOff(f"{p.name} is switched off")
        return p, r

    def run_route(self, p: Plugin, r: Route, body: dict[str, Any]) -> object:
        """A route's run, for something the owner did: its Host may queue jobs. A ValueError or OSError is the
        plugin saying it can't (the request's 400); anything else is a mistake in it, which switches a plugin that is
        not one of the app's own features off for this run, and is the request's 500."""
        if not external.verify(p.id):  # a plugin from a folder: its files still the ones the owner trusted
            raise RouteOff(f"{p.name} is switched off")
        try:
            return r.run(Host(self, p, owner=True), body)
        except ValueError, OSError:
            raise
        except Exception as e:
            if not p.part_of_pomona:
                registry.failed(p, f"its route {r.name}", e)
            raise

    def data_roots(self, p: Plugin) -> list[Path]:
        """The folders a plugin's file routes may serve from: its own state folder and its data folders."""
        return [config.DATA / "plugins" / p.id, *(config.DATA / d for d in p.data_folders)]

    # ---- (c) its jobs ----
    def queue(self, plugin: Plugin, name: str, params: Mapping[str, object], title: str = "") -> JobView:
        """Host.queue: one of the plugin's own kinds, queued now (the plugin must be on, and written for API 2)."""
        if registry.REGISTRY.api(plugin.id) < 2:
            raise ValueError(f'{plugin.name} queues jobs, which is plugin API 2: its manifest must say "api": 2')
        p = self._enabled(plugin.id)
        kind = next((k for k in p.jobs if k.name == name), None)
        if kind is None:
            raise ValueError(f"{p.name} has no kind of job {name!r}")
        return self.manager.submit(self._job(p, kind, params, title)).view()

    def _job(self, p: Plugin, kind: JobKind, params: Mapping[str, object], title: str = "") -> jobs.Job:
        if not isinstance(params, Mapping):
            raise ValueError("a job's params must be an object")
        params = dict(params)
        try:
            json.dumps(params)
        except (TypeError, ValueError) as e:
            raise ValueError(f"a job's params must be JSON: {e}") from None
        if not title and kind.describe is not None:
            title = self._hook(p, f"describe of {kind.name}", functools.partial(kind.describe, params), "")
        title = str(title or f"{p.name}: {kind.title}")[:MAX_TEXT]
        return jobs.Job(f"{p.id}.{kind.name}", title, params, device=False)

    def offered(self, name: object) -> tuple[Plugin, JobKind]:
        """A kind the window and the automation inbox may start (JobKind.offered), by its full name or an alias,
        of a plugin switched on; ValueError for any other."""
        found = registry.REGISTRY.kind(name)
        if found is None or not found[1].offered:
            raise ValueError(f"no kind of job {name!r} can be started this way")
        return self._enabled(found[0].id), found[1]

    def offered_paths(self, name: object, params: Mapping[str, object]) -> list[object]:
        """The paths an offered kind's params name, for the API's path checks before anything is queued."""
        _p, kind = self.offered(name)
        if kind.paths is None:  # check_plugin refuses an offered kind without paths: never reached
            raise ValueError(f"no kind of job {name!r} can be started this way")
        paths = kind.paths(params)
        if not isinstance(paths, list):
            raise ValueError("the job's paths aren't a list")
        return paths

    def start(self, name: object, params: Mapping[str, object], source: str | None = None) -> JobView:
        """POST /api/plugin_job and the automation inbox: an offered kind queued (its paths already checked)."""
        p, kind = self.offered(name)
        job = self._job(p, kind, {k: v for k, v in params.items() if k != "kind"})
        if source:
            job.title = f"{job.title} ({source})"[: MAX_TEXT + 20]
        return self.manager.submit(job).view()

    def run_job(self, job: jobs.Job) -> dict[str, object]:
        """A plugin job's run (the manager calls it on the plugins' thread)."""
        pid, _, name = job.kind.partition(".")
        p = self._enabled(pid)
        external.verify(p.id)  # a plugin from a folder: its files still the ones the owner trusted
        p = self._enabled(pid)
        kind: JobKind = next(k for k in p.jobs if k.name == name)
        ctx = JobContext(self, p, job)
        try:
            out = kind.run(ctx)
        except Cancelled:
            job.say("cancelled")
            return {"cancelled": True}
        except Exception as e:
            if not p.part_of_pomona:  # one of the app's own features fails that job only, as the app's own kinds do
                registry.failed(p, f"its job {kind.name}", e)  # switched off for this run unless it said it can't
            raise
        if not isinstance(out, dict):
            out = {}
        if job.verdict is None:
            job.verdict = "PASS"
        return out

    # ---- Activity's rows: what the plugins say about the imports they follow (Plugin.activity) ----
    def notes(self, max_age: float = NOTES_EVERY, now: float | None = None) -> list[tuple[str, ActivityNote]]:
        """(plugin id, its note) for each import a plugin switched on says something about, asked again when the
        last answers are older than max_age seconds (the watcher's look asks every NOTES_EVERY, so the window's
        status poll, which passes a long max_age, reads what was asked last and runs no plugin code of its own).
        A note that isn't an ActivityNote, names no import, or repeats one the plugin gave already is left out."""
        now = time.time() if now is None else now
        with self._notes_lock:
            if self._notes is not None and now - self._notes[0] < max_age:
                return list(self._notes[1])
            got: list[tuple[str, ActivityNote]] = []
            for p, _c in registry.enabled():
                if type(p).activity is Plugin.activity:
                    continue
                seen: set[str] = set()
                for n in self._hook(p, "activity", functools.partial(p.activity, self.host(p)), []) or []:
                    if not isinstance(n, ActivityNote) or not isinstance(n.uid, str) or not UID.fullmatch(n.uid):
                        continue
                    if n.uid in seen:
                        continue
                    seen.add(n.uid)
                    line = n.line if isinstance(n.line, str) else ""
                    got.append(
                        (p.id, ActivityNote(n.uid, line[:MAX_TEXT], n.need is True, n.busy is True, n.panel is True))
                    )
            self._notes = (now, got)
            return list(got)

    # ---- Ready to import: the incoming folder's albums that aren't for the iPod (Plugin.keeps_off) ----
    def kept_off(self, folders: list[Path]) -> dict[str, str]:
        """{the folder's normcase'd path: why} for each album folder a plugin switched on says isn't for the iPod (the
        first plugin to say so wins). An answer that isn't a dict of text, or names a folder it wasn't asked about,
        is left out."""
        asked = {os.path.normcase(str(f)) for f in folders}
        out: dict[str, str] = {}
        for p, _c in registry.enabled():
            if type(p).keeps_off is Plugin.keeps_off or not folders:
                continue
            got = self._hook(p, "keeps_off", functools.partial(p.keeps_off, self.host(p), list(folders)), {})
            if not isinstance(got, dict):
                continue
            for k, why in got.items():
                key = os.path.normcase(str(k))
                if isinstance(why, str) and key in asked:
                    out.setdefault(key, why[:MAX_TEXT])
        return out

    # ---- Activity's Ready group: rows a plugin offers to start (Plugin.activity_rows) ----
    def ready_rows(self) -> list[dict[str, Any]]:
        """The rows the plugins switched on offer in Activity's Ready group, each made whole (what a row lacks is
        filled in, its plugin is the plugin that gave it, and its source defaults to the plugin's name). A row that
        isn't a dict, has no text id, repeats an id or is for another group is left out."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for p, _c in registry.enabled():
            if type(p).activity_rows is Plugin.activity_rows:
                continue
            for r in self._hook(p, "activity_rows", functools.partial(p.activity_rows, self.host(p)), []) or []:
                if not isinstance(r, dict) or not isinstance(r.get("id"), str) or r["id"] in seen:
                    continue
                if r.get("group", "ready") not in ("ready", "done"):
                    continue
                seen.add(r["id"])
                whole: dict[str, Any] = {
                    "source": {"id": p.id, "name": p.name},
                    "state": "",
                    "label": "",
                    "tone": "",
                    "title": "",
                    "sub": "",
                    "line": "",
                    "progress": None,
                    "cover": None,
                    "actions": [],
                    "detail": {},
                    "links": {},
                    "when": 0.0,
                }
                out.append({**whole, **r, "group": r.get("group", "ready"), "plugin": p.id})
        return out

    # ---- (f) what the window shows ----
    def art(self, plugin_id: object, proposal_id: object) -> tuple[bytes, str] | None:
        """A plan's picture (Plugin.art) as (bytes, its type), or None: the plugin has none for it, its hook failed,
        or the file it named isn't a JPEG or PNG of at most MAX_ART bytes inside its own folder. ValueError for a
        plugin that is off or a plan that isn't there."""
        p, prop = self._proposal(plugin_id, proposal_id)
        if type(p).art is Plugin.art:
            return None
        host = self.host(p)
        try:
            f = p.art(host, prop)
        except Exception as e:  # noqa: BLE001 - a plugin's hook failing costs it its picture, nothing more
            log.warning("plugin %s: no picture for %s: %s: %s", p.id, prop.title, type(e).__name__, e)
            return None
        return _picture(f, host.state_dir) if f else None

    def proposal_view(self, prop: Proposal) -> dict[str, object]:
        from ..devices import main

        js = []
        for r in prop.jobs:
            s, e = self._job_state(r)
            js.append({**r, "state": s, "error": e})
        return {
            "id": prop.id,
            "plugin": prop.plugin,
            "title": prop.title,
            "summary": prop.summary,
            "origin": prop.origin,
            "state": prop.state,
            "created": prop.created,
            "decided": prop.decided,
            "by": prop.by,
            "ipod": prop.udid,
            "ipod_name": main.label(prop.udid) if prop.udid else "",
            "owner_only": prop.owner_only,
            "steps": [s.view() for s in prop.steps],
            "jobs": js,
            "note": prop.note,
            "art": _has_art(prop.plugin),
        }

    def status(self) -> list[dict[str, object]]:
        """For the window's status poll (kept quick: no plugin code runs): each plugin that is on, with how many plans
        wait for Go, how many are under way, whether a hook failed, and the addresses of its window files (API 2:
        app.js loads them once it is on). A plan whose jobs have all ended is settled here first (refresh: only
        plans under way are looked at), so the sidebar's spinner stops when the last job does (3 Dec 2026: it kept
        spinning until the plugin's page was opened, the only place that settled them)."""
        out = []
        for p, _c in registry.enabled():
            self.refresh(p.id)
            items = self.store(p.id).all()
            v: dict[str, object] = {
                "id": p.id,
                "name": p.name,
                "waiting": sum(1 for x in items if x.state == WAITING),
                "busy": sum(1 for x in items if x.state == APPROVED),
                "problem": bool(self._problems.get(p.id)),
            }
            if p.place != "sidebar":  # API 2 only: the window gives it no page of its own (Plugin.place)
                v["place"] = p.place
            if p.ui_scripts or p.ui_styles:  # API 2 only, so a plugin written for API 1 is shown as it was
                at = f"/static/plugins/{p.id}/"
                v |= {"scripts": [at + n for n in p.ui_scripts], "styles": [at + n for n in p.ui_styles]}
            out.append(v)
        return out

    def view(self) -> list[dict[str, object]]:
        """GET /api/plugins: every plugin, with its settings; one that is on also with its status and its plans,
        the newest first."""
        out = []
        for p in registry.REGISTRY.plugins():
            c = registry.config_of(p)
            v = registry.view(p, c)
            if c.enabled and not registry.REGISTRY.off(p.id):
                self.refresh(p.id)
                s: Status = self._hook(p, "status", functools.partial(p.status, self.host(p)), Status())
                needs = [*s.needs] + (
                    [f"Something went wrong in {self._problems[p.id]}"] if p.id in self._problems else []
                )
                v["status"] = {"line": s.line, "doing": s.doing, "needs": needs}
                v["checking"] = len(self.pending(p.id))
                v["proposals"] = [self.proposal_view(x) for x in reversed(self.store(p.id).all())][:60]
            out.append(v)
        return out
