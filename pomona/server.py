"""Local API (127.0.0.1 only) shared by the desktop window, the command line and, later, the background service.
Every /api call needs the session token (header X-Token, or ?t= for images), so web pages can't drive it. The token
is never in a page: the window gets it in its URL fragment (#t=, which no request carries), scripts read it from
app.port. Paths on disk are used only inside the library roots or when picked, dropped or handed over this run."""

import functools
import gzip
import hashlib
import json
import logging
import mimetypes
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import parse_qs, unquote, urlparse

from . import activity, cleanup, config, drops, imports, incoming, jobs, library, readycheck
from .core.models import JobView, JSONObject
from .devices import health, knowngood, rules, store
from .devices import main as main_device
from .plugins import external as plugin_folders
from .plugins import registry as plugin_registry
from .plugins.base import API as PLUGIN_API
from .plugins.base import CONTENT_TYPES as PLUGIN_CONTENT_TYPES
from .plugins.base import MAX_PARTS, Plugin, Route
from .plugins.runtime import RouteOff, Runtime

if TYPE_CHECKING:
    from .updater import Updater

log = logging.getLogger(__name__)

UI = Path(__file__).resolve().parent / "ui"
MAX_BODY = 1 << 20  # 1 MB: the largest request the window ever sends is a list of paths
MAX_DROP = 500  # paths in one drop
DRAIN_MAX = 64 << 10  # a refused POST's body is read and dropped first when it is this small
DRAIN_TIMEOUT = 1.0  # seconds that read may take: a refused caller can't hold a thread longer
# Sent with every response (contract C6). Scripts only from the app's own files: no inline script, no on...=
# handlers, no eval, so markup that slips into a page (a tag value, a file name) can't run. Images from the app or
# data: URLs (the review sheet's cover). Inline style attributes stay allowed: the UI sets row positions, bar widths
# and theme swatches with them, and a style can't run code. frame-ancestors stops another page framing the window.
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; "
    "base-uri 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class PathRefused(Exception):
    """A path the API won't use: outside the library roots, and not picked, dropped or handed over this run."""


def _real(p: str) -> str:
    """A path as the file system sees it: absolute, links and .. resolved, and on Windows in one letter case."""
    return os.path.normcase(os.path.realpath(p))


def _within(path: str, top: str) -> bool:
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def _plain_name(n) -> bool:
    """A file or folder name on its own: no folder part, no .., no drive."""
    return isinstance(n, str) and n not in ("", ".", "..") and not any(c in n for c in "/\\\x00") and n[1:2] != ":"


def _paths_in(kind: str, body: dict) -> list:
    """The paths on disk a request names; each is checked (App.check_paths) before anything is queued or opened."""
    if kind in ("preview", "send", "import"):
        folder, files = body.get("folder"), body.get("files")
        if not isinstance(folder, str):
            raise ValueError("folder must be a path")
        if "genre" in body and not _genre_ok(body["genre"]):
            raise ValueError("genre must be a short name")
        if not files:
            return [folder]
        if not isinstance(files, list) or not all(_plain_name(f) for f in files):
            raise ValueError("files must be the names of songs in the folder")
        return [os.path.join(folder, f) for f in files]
    if kind == "replace":
        return [body.get("file")]
    if kind == "fix_covers":
        images = body.get("images") or {}
        if not isinstance(images, dict):
            raise ValueError("images must map song ids to image files")
        return list(images.values())
    if kind == "reveal":
        return [body.get("path")]
    if kind == "drop":
        paths = body.get("paths")
        if not isinstance(paths, list) or not paths or len(paths) > MAX_DROP:
            raise ValueError(f"paths must be a list of 1 to {MAX_DROP} paths")
        return paths
    return []


def _genre_ok(g) -> bool:
    """A genre the owner gives an album: absent, or a name of 1 to 60 printable characters."""
    return g is None or (isinstance(g, str) and 0 < len(g.strip()) <= 60 and g.isprintable())


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _what(body: dict) -> str:
    """What a check or send is about, for its title: the folder's name, or "3 songs from <name>"."""
    what = Path(body.get("folder") or "").name
    if body.get("files"):
        what = f"{_count(len(body['files']), 'song')} from {what}"
    return what


def _fix_covers_title(body: dict) -> str:
    if body.get("images"):
        name = Path(next(iter(body["images"].values()))).name
        return f"Set the cover of {_count(len(body['images']), 'song')} from {name}"
    n = len(body.get("ids") or [])
    return f"Find covers for {n or 'all'} song{'s' if n != 1 else ''} without one"


class App:
    window: Any  # pywebview's window (untyped), set by the desktop shell for native dialogs
    updater: Updater | None
    on_theme: Callable[[str], object] | None
    hwnd: object  # the window's handle (Windows), set by the desktop shell

    def __init__(self, fake: bool = False, watch: bool = True) -> None:
        self.token = secrets.token_urlsafe(24)
        self.fetcher = library.ArtFetcher() if not fake else None
        self.jobs = jobs.Manager(art=self.fetcher, fake_device=fake, wait_for_device=True, keep_queue=True)
        self.window = None  # set by the desktop shell (pywebview) for native dialogs
        self.updater = None  # set by the desktop shell: updates from GitHub Releases
        self.on_theme = None  # set by the desktop shell: recolours the title bar when the theme changes
        self.pending: list[str] = []  # paths handed over by a second launch or a drop
        self.fake = fake
        self._chosen: set[str] = set()  # real paths chosen this run (picked, dropped, handed over): see allowed()
        self._lock = threading.Lock()
        plugin_folders.load_all()  # the plugin folders the owner trusted, while their files are the ones trusted
        plugin_registry.first_start()  # Pomona's own plugins' first switches, once (Plugin.starts_on)
        self.plugins = Runtime(self.jobs)  # the plugins at work (pomona/plugins): their drops, looks, plans and jobs
        # Ready to import offers only albums Apple's catalogue knows (readycheck.py); an import running goes first
        self.ready = readycheck.ReadyCheck(busy=self._importing)
        if watch:
            self.jobs.watch()

    def _importing(self) -> bool:
        """Whether a send or a preview runs now (the ready check waits for it: both ask Apple's catalogue)."""
        return any(j.kind in ("send", "preview") and j.state == "running" for j in self.jobs.list_jobs())

    # ---- actions ---------------------------------------------------------------------------------------
    def status(self, take_pending: bool = True) -> dict[str, object]:
        """The window's status poll; take_pending=False (the automation inbox) leaves paths waiting for the window."""
        s = self.jobs.snapshot or {}
        active = [j.view() for j in self.jobs.list_jobs() if j.state in jobs.ACTIVE]
        with self._lock:
            pend = list(self.pending)
            if take_pending:
                self.pending = []
        from .updater import current_version

        return {
            "version": current_version(),
            "device": self.jobs.device,
            "devices": self.jobs.known_devices(),
            "shown": self.jobs.shown,
            "itunes_running": jobs.itunes_running(),
            "rules_problem": config.rules_problem(),
            "snapshot": {k: s.get(k) for k in ("taken", "stats", "device", "space", "anchor")} if s else None,
            "active": active,
            "pending_paths": pend,
            "fake": self.fake,
            "update": self.updater.view() if self.updater else None,
            "activity": activity.summary(self.jobs, self.plugins),  # Activity's badge: {need, running}
            "plugins": self.plugins.status(),
            "health": health.summary(self.jobs.shown, s.get("songs") or []) if self.jobs.shown and s else None,
            "versions": knowngood.view(self.jobs.shown, s.get("device") or {}) if self.jobs.shown and s else None,
        }

    def trust_versions(self, body: JSONObject) -> dict[str, object]:
        """POST /api/trust_versions: send with the versions now (iOS, Apple's driver) though no send has yet."""
        udid = self.jobs.target(body.get("device"))
        device = (self.jobs.library_of(udid) or {}).get("device") or {}
        knowngood.trust(udid, knowngood.current(device))
        return knowngood.view(udid, device)

    # ---- an iPod's health (devices/health.py) ------------------------------------------------------------------
    def health_view(self, q: dict) -> dict[str, object]:
        """GET /api/health: the shown iPod's (or ?device=) songs that can't play, by album, each lost album with the
        folder it can be sent again from when Pomona knows it, and whether Pomona puts them right by itself."""
        udid = self.jobs.target((q.get("device") or [""])[0])
        songs = (self.jobs.library_of(udid) or {}).get("songs") or []
        found = health.problems(udid, songs)
        folders = imports.folders(self.jobs) if any(g["kind"] == "lost" for g in found) else {}
        for g in found:
            g["folder"] = folders.get(g["key"]) if g["kind"] == "lost" else None
        h = health.load(udid)
        return {
            "device": udid,
            "name": main_device.label(udid),
            "checked": h.get("checked"),
            "spare": int(h.get("spare") or 0),
            "problems": found,
            "auto": bool(config.settings().get("import_without_review")),
        }

    def health_act(self, body: JSONObject) -> dict[str, object]:
        """POST /api/health: put an album right (send its folder again), remove its songs from the iPod, keep a store
        album as it is, or check the iPod again (a library read, which lists its music folders)."""
        udid = self.jobs.target(body.get("device"))
        action, key = body.get("action"), str(body.get("key") or "")
        songs = (self.jobs.library_of(udid) or {}).get("songs") or []
        group = next((g for g in health.problems(udid, songs) if g["key"] == key), None)
        if action == "check":
            return {"job": self.submit("refresh", {"device": udid})}
        if group is None:
            raise ValueError("that album has nothing wrong on this iPod any more")
        if action == "keep" and (group["kind"] == "cloud" or not group["synced"]):
            health.keep(udid, key)
            return {"ok": True}
        if action in ("remove", "fix") and not group["synced"]:
            raise ValueError(
                "these songs weren't put on the iPod by a computer, so no sync can change them: delete them on the "
                "iPod, and hide them in your Apple account's purchases so they don't come back"
            )
        if action == "remove":
            return {"job": self.submit("remove", {"device": udid, "ids": [s["id"] for s in group["songs"]]})}
        if action == "fix" and group["kind"] == "lost":
            folder = imports.folders(self.jobs).get(key)  # Pomona's own record of where it sent the album from
            if not folder:
                folder = str(body.get("folder") or "")  # one the owner chose: only from the music folders
                if not folder:
                    raise ValueError("Pomona doesn't know this album's folder: choose it, or remove the songs")
                self.check_paths([folder])
            return {"job": self.submit("send", {"device": udid, "folder": folder})}
        raise ValueError(f"can't {action} that album")

    def incoming(self) -> dict[str, object]:
        """GET /api/incoming, the New view: the album folders waiting in the incoming folder (Settings' file_from),
        newest first, each with on_ipod (the main iPod has it already) and sending (a job for it is queued, waiting
        or running)."""
        root = str(config.settings().get("file_from") or "")
        # the main iPod; before one is chosen, the one shown, where Send puts an album then (14 Dec 2026: with no main
        # iPod an album just sent stayed in Activity's Ready to import, checked against no iPod at all)
        udid = main_device.main()[0] or self.jobs.shown or ""
        out: dict[str, object] = {"folder": root, "albums": [], "loose": 0}
        if root and Path(root).is_dir():
            out = incoming.waiting(Path(root), self.jobs.library_of(udid) if udid else None)
        busy = {
            os.path.normcase(str(j.params.get("folder") or "")): j.state
            for j in self.jobs.list_jobs()
            if j.kind in ("send", "preview") and j.state in jobs.ACTIVE
        }
        albums: list[dict[str, object]] = out["albums"]  # type: ignore[assignment]  # incoming.waiting's list
        # what the plugins say isn't for the iPod (chart packs kept there for remixes): Ready to import leaves it out
        # A folder of several albums is asked about too, and what is said of it is said of each album in it: a chart
        # pack of weekly albums is named in the chart folders by the pack's folder, not by each week's (14 Dec 2026)
        asked = [Path(str(a["path"])) for a in albums if not a.get("on_ipod")]
        outer = {Path(str(a["path"])).parent for a in albums if a.get("within") and not a.get("on_ipod")}
        off = self.plugins.kept_off(asked + sorted(outer))
        for a in albums:
            key = os.path.normcase(str(a["path"]))
            a["sending"] = busy.get(key)
            up = os.path.normcase(str(Path(str(a["path"])).parent)) if a.get("within") else ""
            a["kept_off"] = off.get(key) or (off.get(up) if up else None)
        # only albums Apple's catalogue knows are offered (the owner, 14 Dec 2026): what it says, and how many wait
        out["apple"] = self.ready.mark(albums)
        if root and Path(root).is_dir():
            self.ready.forget_gone(albums)
        unzipping = {os.path.normcase(str(j.params.get("zip"))) for j in self.jobs.list_jobs() if j.kind == "unzip"}
        zs: list[dict[str, object]] = out.get("zips") or []  # type: ignore[assignment]  # incoming.waiting's list
        for z in zs:
            z["unzipping"] = os.path.normcase(str(z["path"])) in unzipping
        out.update(ipod=udid, ipod_name=main_device.label(udid) if udid else "", set=bool(root))
        return out

    def library(self) -> dict[str, object]:
        s = self.jobs.snapshot or {"songs": [], "albums": []}
        return {"taken": s.get("taken"), "songs": s["songs"], "albums": s["albums"], "stats": s.get("stats")}

    def art_file(self, token, size=0):
        """Cover for an artwork token (360 px, cached); size 40..120 gives a small square thumbnail for list rows."""
        safe = re.sub(r"[^0-9A-Za-z_-]", "", token)
        udid = self.jobs.shown
        if not udid:
            return None
        art = store.dirs(udid).art  # the shown iPod's covers
        if size:
            size = max(40, min(120, int(size)))
            small = art / f"{safe}_s{size}.jpg"
            if small.exists():
                return small
        cached = art / f"{safe}.jpg"
        if not cached.exists():
            if not self.fetcher or udid not in self.jobs.devices:
                return None
            rel = ((self.jobs.snapshot or {}).get("art_paths") or {}).get(token)
            got = self.fetcher.get(token, rel, udid)
            if not got:
                return None
            cached = got
        if not size:
            return cached
        try:
            small.write_bytes(library._thumb(cached.read_bytes(), size, quality=80))
            return small
        except OSError as e:  # the full-size cover is served instead
            log.debug("small cover not saved: %s", e)
            return cached

    def import_art(self, uid: str, size: int = 0) -> Path | None:
        """The cover of an import's folder (GET /api/imports/<uid>/art), for an album not on the iPod, such as one
        stopped for review: imports.cover, found by the import's uid in History, so no path comes from the request;
        made a small square (size 40..360, 120 by default) and kept in the cache, under a name made from the folder,
        until the folder's cover changes."""
        return self._folder_art(imports.folder_of(self.jobs, uid), size)

    def incoming_art(self, key: str, size: int = 0) -> Path | None:
        """The cover of an album folder waiting in the incoming folder (GET /api/incoming/<key>/art), for its row in
        Activity's Ready to import: found by its key (activity.new_key) in the incoming listing, so, as for an import's,
        no path comes from the request (14 Dec 2026)."""
        out = self.incoming()
        albums: list[dict[str, object]] = out.get("albums") or []  # type: ignore[assignment]  # incoming's list
        folder = next((str(a["path"]) for a in albums if activity.new_key(a["path"]) == key), None)
        return self._folder_art(folder, size)

    def _folder_art(self, folder: str | None, size: int) -> Path | None:
        """An album folder's cover (imports.cover) as a small square in the cache (import_art, incoming_art)."""
        found = imports.cover(Path(folder)) if folder and Path(folder).is_dir() else None
        if found is None:
            return None
        data, changed = found
        side = max(40, min(360, int(size or 120)))
        # named by the folder the server found, never by anything in the request
        key = hashlib.sha256(os.path.normcase(str(folder)).encode("utf-8")).hexdigest()[:24]
        out = config.CACHE / "import_art" / f"{key}_{side}.jpg"
        try:
            if not out.exists() or out.stat().st_mtime < changed:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(library._thumb(data, side, quality=82))
        except OSError as e:
            log.debug("import cover not cached: %s", e)
            return None
        return out

    def activity(self) -> list[activity.Row]:
        """GET /api/activity: every row of the Activity view (pomona/activity.py), the new albums included."""
        return activity.rows(self.jobs, self.plugins, self.incoming())

    def submit(self, kind: str, body: JSONObject, source: str | None = None) -> JobView:
        """Queue a job the API offers; source (e.g. "automation") is shown after its title in Activity. An import is
        what a drop or Import does: with "Import without review" on, a send that goes straight onto the iPod unless
        something needs the owner (params auto, jobs/concerns.py); with it off, a preview for the review sheet."""
        J = jobs.Job
        what = _what(body)
        if kind == "import":  # a hands-off send, or a preview for the review sheet (drops.import_job)
            j = drops.import_job(body, what)
        elif kind == "preview":
            j = J("preview", f"Check {what}", body, device=False)
        elif kind == "send":
            j = J("send", f"Send {what}", body)
        elif kind == "replace":
            j = J("replace", f"Replace a track with {Path(body['file']).name}", body)
        elif kind == "remove":
            j = J("remove", f"Remove {_count(len(body['ids']), 'track')}", body)
        elif kind == "refresh":
            j = J("refresh", "Read the iPod's library", {})
        elif kind == "flag_explicit":
            j = J("flag_explicit", "Flag explicit and clean songs on the iPod", body)
        elif kind == "fix_covers":
            j = J("fix_covers", _fix_covers_title(body), body)
        elif kind == "keep":
            j = J("keep", "Check what the iPod keeps", body, device=False)
        elif kind == "wifi":
            turn = body.get("turn")
            j = J("wifi", f"Turn Wi-Fi sync {turn} and try it" if turn in ("on", "off") else "Check Wi-Fi sync", body)
        else:
            raise ValueError(kind)
        self._aim(j, body, source)
        if source:
            j.title = f"{j.title} ({source})"
        return self.jobs.submit(j).view()

    def rules(self) -> dict[str, object]:
        """GET /api/rules: each iPod Pomona knows, with what it keeps (devices/rules.py)."""
        return {
            str(d["udid"]): {"name": d["name"], "main": d["main"], **rules.load(str(d["udid"])).view()}
            for d in self.jobs.known_devices()
            if d["udid"] != store.FAKE
        }

    def set_rules(self, body: JSONObject) -> dict[str, object]:
        """POST /api/rules {device, keep: [folders], auto}: settle what an iPod keeps."""
        udid = self.jobs.target(body.get("device"))
        if not udid:
            raise ValueError("which iPod? (device)")
        return {"device": udid, **rules.save(udid, body.get("keep", []), body.get("auto", True)).view()}

    def _aim(self, j: jobs.Job, body: JSONObject, source: str | None) -> None:
        """A job's iPod (body "device": a UDID): the one named, else the one shown in the window, or for scripts
        (automation) the main iPod. Local jobs that work for an iPod (preview, keep) get one too."""
        if not (j.device or j.kind in ("preview", "keep")):
            return
        wanted = body.get("device") or (main_device.main()[0] if source == "automation" else "")
        j.udid = self.jobs.target(wanted)
        if not source:  # the owner is using the shown iPod: a new iPod doesn't take the window over now
            self.jobs.shown_at = time.time()

    def show(self, body: JSONObject) -> dict[str, object]:
        """POST /api/show: the window shows this iPod (body "device": its UDID)."""
        udid = self.jobs.target(body.get("device"))
        self.jobs.show(udid)
        return {"shown": udid, "devices": self.jobs.known_devices()}

    # ---- drops, and the plugins' plans (pomona/drops.py, pomona/plugins) ----------------------------------------
    def drop(self, body: JSONObject) -> dict[str, object]:
        """POST /api/drop {"paths", "device"?, "row"?}: paths dropped on the window (or handed over, or an Import),
        each classified by the file system (drops.classify), offered to the plugins first, then imported: a folder
        (or each album folder under it), the songs of each folder, each zip extracted then imported. row: the drop
        landed on a song's row, so one song alone is a replace for the window to confirm ({"replace": path}).
        Answers the jobs queued, what the plugins took (with their plans) and what was skipped, with why."""
        items = [drops.classify(p) for p in body["paths"]]
        if body.get("row") and len(items) == 1 and items[0].kind == "mp3":
            return {"replace": items[0].path, "jobs": [], "claimed": [], "skipped": []}
        udid = self.jobs.target(body.get("device"))
        claimed, rest = self.plugins.claim(items, udid)
        planned = drops.plan(rest)
        aim = {"device": body["device"]} if body.get("device") else {}  # else App._aim: the iPod shown
        views: list[JobView] = [self.submit("import", {**b, **aim}) for b in planned.imports]
        for z in planned.zips:
            j = jobs.Job("unzip", f"Unzip {Path(z).name}", {"zip": z, "udid": udid}, device=False)
            views.append(self.jobs.submit(j).view())
        self.jobs.shown_at = time.time()  # the owner is using the shown iPod
        return {"jobs": views, "claimed": claimed, "skipped": planned.skipped}

    def plugin_folder(self, body: JSONObject) -> dict[str, object]:
        """POST /api/plugin_folder {"action", "folder", "sha256"?}: Settings, Plugins, Add a plugin folder.
        look: the folder's manifest, every file Pomona would load and the SHA-256 over them (nothing is imported);
        trust: the owner's Trust of exactly that SHA-256, kept and loaded now (off until switched on); forget: no
        longer trusted. The folder must be one picked this run (or inside the music folders), or one trusted already
        (looked at again after a change)."""
        action, folder = body.get("action"), body.get("folder")
        if action not in ("look", "trust", "forget"):
            raise ValueError("action must be look, trust or forget")
        if not isinstance(folder, str) or not folder or len(folder) > 1024 or "\x00" in folder:
            raise ValueError("folder must be the path of a plugin folder")
        if action == "forget":
            plugin_folders.forget(folder)
            return {"folders": plugin_folders.folders()}
        if not plugin_folders.is_trusted_folder(folder):
            self.check_paths([folder])
        if action == "look":
            return plugin_folders.look(folder).view()
        rec = plugin_folders.trust(folder, body.get("sha256"))
        return {"folder": rec.view(), "folders": plugin_folders.folders()}

    def plugins_view(self) -> dict[str, object]:
        """GET /api/plugins: every plugin, its settings, and for one that is on its status and its plans."""
        return {"plugins": self.plugins.view()}

    # ---- paths the API may use (review decision P1) ----------------------------------------------------------
    def allow(self, paths: Iterable[object] | None) -> list[str]:
        """Remember paths the user chose this run (picked in a dialog, dropped on the window, given at start-up or by
        a second launch): the API may then use them and anything inside them. Returns the ones it took."""
        took = [p for p in paths or [] if isinstance(p, str) and "\x00" not in p and os.path.isabs(p)]
        with self._lock:
            self._chosen.update(_real(p) for p in took)
        return took

    def hand_in(self, paths: Iterable[object] | None) -> list[str]:
        """Paths from a second launch or the command line: allowed for this run and shown in the window."""
        took = self.allow(paths)
        with self._lock:
            self.pending.extend(took)
        return took

    def _tops(self) -> list[str]:
        with self._lock:
            tops = list(self._chosen)
        # the library roots, and Pomona's own unzipped folder (only what it extracted from zips the owner dropped)
        return tops + [_real(str(r)) for r in config.library_roots()] + [_real(str(config.UNZIPPED))]

    def allowed(self, path: object, tops: list[str] | None = None) -> bool:
        """True if path is inside a library root or inside something chosen this run (after following links)."""
        try:
            if not isinstance(path, str) or not os.path.isabs(path):
                return False
            real = _real(path)
            tops = self._tops() if tops is None else tops
        except OSError, ValueError:
            return False
        return any(_within(real, t) for t in tops)

    def check_paths(self, paths: Iterable[object]) -> None:
        """ValueError for something that isn't a path; PathRefused, naming the folder, for one the API may not use."""
        tops = None
        for path in paths:
            if not isinstance(path, str) or not path.strip() or "\x00" in path:
                raise ValueError("a path must be text")
            tops = self._tops() if tops is None else tops
            if not self.allowed(path, tops):
                folder = path if os.path.isdir(path) or not os.path.splitext(path)[1] else os.path.dirname(path)
                raise PathRefused(
                    f"{folder} is outside your music folders. Pick it with Import or drag it onto the window, "
                    "or add it to library_roots in rules.json."
                )

    def resolve(self, names: object) -> list[dict[str, str | None]]:
        """Browser drops give names only: find those folders/files directly under the library roots. A name is only
        ever a name (no folder part, no ..), so this can't reach outside the roots."""
        if not isinstance(names, list):
            raise ValueError("names must be a list")
        roots = config.library_roots()
        out: list[dict[str, str | None]] = []
        for n in names:
            hit = next((str(r / n) for r in roots if (r / n).exists()), None) if _plain_name(n) else None
            out.append({"name": n, "path": hit})
        self.allow([o["path"] for o in out if o["path"]])
        return out

    def pick(self, kind: str) -> str | list[str] | None:
        if not self.window:
            return None
        import webview

        FD = getattr(webview, "FileDialog", None)
        folder = FD.FOLDER if FD else webview.FOLDER_DIALOG
        opener = FD.OPEN if FD else webview.OPEN_DIALOG
        if kind == "folder":
            r = self.window.create_file_dialog(folder)
        elif kind == "image":
            r = self.window.create_file_dialog(opener, file_types=("Images (*.jpg;*.jpeg;*.png)",))
        elif kind == "files":
            r = self.window.create_file_dialog(opener, allow_multiple=True, file_types=("MP3 files (*.mp3)",))
        else:
            r = self.window.create_file_dialog(opener, file_types=("MP3 files (*.mp3)",))
        r = [r] if isinstance(r, str) else list(r or [])
        chosen = self.allow(r if kind == "files" else r[:1])  # picked in a native dialog: usable this run
        if kind == "files":
            return chosen or None
        return chosen[0] if chosen else None


# ---- the HTTP side -------------------------------------------------------------------------------------------------


class Reply(NamedTuple):
    """A response, as Handler._send takes it."""

    code: int
    body: object = b""
    ctype: str = "application/json"
    gz: bool = False
    cache: bool = False


NOT_FOUND = {"error": "not found"}


def _settings_view() -> dict:
    """GET /api/settings: the settings, the rule switches, and each plugin with its settings (Settings' groups)."""
    plugs = [plugin_registry.view(p, plugin_registry.config_of(p)) for p in plugin_registry.REGISTRY.plugins()]
    return {
        "settings": config.settings(),
        "rules": config.rule_switches(),
        "plugins": plugs,
        "plugin_folders": plugin_folders.folders(),  # the trusted plugin folders, each with what became of it
        "plugin_api": PLUGIN_API,
        "data_folder": str(config.DATA),  # About
    }


def _page() -> Reply:
    """The window's page, in the saved theme (an allowed name only: config.theme). Never the token (contract C6)."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="en">', f'<html lang="en" data-theme="{config.theme()}">')
    return Reply(200, html.encode(), "text/html; charset=utf-8")


def _static_file(rel: str) -> Reply:
    """A file of the UI folder, and nothing outside it (.. and links are resolved first)."""
    f = (UI / rel).resolve()
    if UI in f.parents and f.is_file():
        return Reply(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream", gz=True)
    return Reply(404, NOT_FOUND)


def _cleanup_context(app: App) -> cleanup.Context:
    """What the Cleanup tools read: the shown iPod's library, and each plugin's plans waiting for Go (a plugin placed
    in Cleanup counts them in its tab's badge)."""
    waiting = {str(p["id"]): n for p in app.plugins.status() if isinstance(n := p["waiting"], int)}
    return cleanup.Context(library=app.jobs.snapshot, udid=app.jobs.shown, waiting=waiting)


def _plugin_static(rel: str) -> Reply:
    """A window file of a plugin switched on (Plugin.ui_scripts, ui_styles: /static/plugins/<id>/<name>), and only a
    name it declares, inside its package. Each segment is decoded on its own, so an encoded slash (%2f) or backslash
    is never a folder separator."""
    segments = [unquote(s) for s in rel.split("/")]
    if any("/" in s or "\\" in s for s in segments):
        return Reply(404, NOT_FOUND)
    pid, name = segments[0], "/".join(segments[1:])
    f = plugin_registry.ui_file(pid, name)
    if f is None:
        return Reply(404, NOT_FOUND)
    kind = "text/javascript; charset=utf-8" if f.suffix == ".js" else "text/css; charset=utf-8"
    return Reply(200, f.read_bytes(), kind, gz=True)


# GET /api/...: each route gets the app and the query string, and returns a Reply.
def _plugin_art(app: App, q: dict) -> Reply:
    """GET /api/plugin_art?plugin=<id>&id=<plan id>: the picture a plugin gives for one of its plans, or 404."""
    try:
        got = app.plugins.art((q.get("plugin") or [""])[0], (q.get("id") or [""])[0])
    except ValueError:  # a plugin that is off, or a plan that isn't there
        got = None
    return Reply(200, got[0], got[1], cache=True) if got else Reply(404, {"error": "no picture"})


GET_ROUTES = {
    "/api/status": lambda app, q: Reply(200, app.status()),
    "/api/library": lambda app, q: Reply(200, app.library(), gz=True),
    "/api/incoming": lambda app, q: Reply(200, app.incoming(), gz=True),  # the New view
    "/api/rules": lambda app, q: Reply(200, app.rules()),  # what each iPod keeps
    "/api/settings": lambda app, q: Reply(200, _settings_view()),
    "/api/activity": lambda app, q: Reply(200, app.activity(), gz=True),  # the Activity view (pomona/activity.py)
    "/api/jobs": lambda app, q: Reply(200, [j.view() for j in reversed(app.jobs.list_jobs())][:50]),
    "/api/imports": lambda app, q: Reply(200, imports.entries(app.jobs), gz=True),  # the History view
    # the Cleanup view's tools, their state and badges, read with the library as the window has it
    "/api/cleanup": lambda app, q: Reply(200, cleanup.view(_cleanup_context(app))),
    "/api/plugins": lambda app, q: Reply(200, app.plugins_view(), gz=True),  # the plugins and their plans
    "/api/plugin_art": _plugin_art,
    "/api/health": lambda app, q: Reply(
        200, app.health_view(q)
    ),  # the shown iPod's songs that can't play  # a plan's picture (an <img>, so the token comes as ?t=)
}


def _api_get(app: App, path: str, q: dict) -> Reply | None:
    """The reply to an authorised GET of an /api/ path, or None for a path the API doesn't have."""
    route = GET_ROUTES.get(path)
    if route:
        return route(app, q)
    if path.startswith("/api/art/"):  # a cover, by artwork token; ?s= asks for a small square
        f = app.art_file(path.rsplit("/", 1)[1], int((q.get("s") or ["0"])[0] or 0))
        return Reply(200, f.read_bytes(), "image/jpeg", cache=True) if f else Reply(404, {"error": "no cover"})
    m = re.fullmatch(r"/api/jobs/(\d+)", path)
    if m:
        j = app.jobs.get_job(int(m.group(1)))
        return Reply(200, j.view(full=True)) if j else Reply(404, {"error": "no such job"})
    m = re.fullmatch(r"/api/imports/(\d{8}_\d{6}_[0-9a-f]{6})/art", path)  # its folder's cover; ?s= its size
    if m:
        f = app.import_art(m.group(1), int((q.get("s") or ["0"])[0] or 0))
        return Reply(200, f.read_bytes(), "image/jpeg", cache=True) if f else Reply(404, {"error": "no cover"})
    m = re.fullmatch(r"/api/incoming/([0-9a-f]{16})/art", path)  # a new album's cover, by its key; ?s= its size
    if m:
        f = app.incoming_art(m.group(1), int((q.get("s") or ["0"])[0] or 0))
        return Reply(200, f.read_bytes(), "image/jpeg", cache=True) if f else Reply(404, {"error": "no cover"})
    m = re.fullmatch(r"/api/imports/(\d{8}_\d{6}_[0-9a-f]{6})", path)  # one import, by its job's uid (contract C2)
    if m:
        d = imports.detail(app.jobs, m.group(1))
        return Reply(200, d, gz=True) if d else Reply(404, {"error": "no such import"})
    return None


# A plugin's own routes (plugins/base.Route): /api/plugin/<plugin id>/<route name>[/<segment>...]
PLUGIN_PATH = re.compile(rf"/api/plugin/([a-z][a-z0-9_]{{0,31}})/([a-z][a-z0-9_]{{0,31}})((?:/[^/]+){{0,{MAX_PARTS}}})")


def _plugin_route(app: App, method: str, path: str) -> tuple[Plugin, Route, list[str]] | Reply:
    """The plugin route a path names, with its extra segments; else the Reply (404) that answers it."""
    m = PLUGIN_PATH.fullmatch(path)
    if not m:
        return Reply(404, NOT_FOUND)
    try:
        found = app.plugins.route(m.group(1), method, m.group(2))
    except RouteOff as e:
        return Reply(404, {"error": str(e)})
    parts = [unquote(x) for x in m.group(3).split("/")[1:]]
    if found is None or len(parts) != len(found[1].parts):
        return Reply(404, NOT_FOUND)
    for x, pattern in zip(parts, found[1].parts, strict=True):  # each segment a plain name its pattern takes whole
        if not (_plain_name(x) and not x.startswith(".") and re.fullmatch(pattern, x)):
            return Reply(404, NOT_FOUND)
    return found[0], found[1], parts


def _plugin_get(app: App, path: str, q: dict, by_header: bool) -> Reply:
    """GET /api/plugin/...: a JSON route needs the token in X-Token; a file route may have it in ?t= (an <audio> or
    <img> element can't send a header), and serves only a file inside the plugin's own data folders."""
    found = _plugin_route(app, "GET", path)
    if isinstance(found, Reply):
        return found
    p, r, parts = found
    if not r.file and not by_header:
        return Reply(403, {"error": "forbidden"})
    body: dict[str, Any] = {k: v[0] for k, v in q.items() if k != "t" and v}
    body["parts"] = parts
    try:
        _check_route_paths(app, r, body)
        out = app.plugins.run_route(p, r, body)
    except PathRefused as e:
        return Reply(403, {"error": str(e)})
    except RouteOff as e:
        return Reply(404, {"error": str(e)})
    except (ValueError, OSError) as e:
        return Reply(400, {"error": f"{type(e).__name__}: {e}"})
    if not r.file:
        if not isinstance(out, dict):
            raise TypeError(f"{p.name}'s route {r.name} answered {type(out).__name__}, not an object")
        return Reply(200, out, gz=True)
    f = _served_file(app, p, out)
    return Reply(200, f.read_bytes(), PLUGIN_CONTENT_TYPES[f.suffix.lower()]) if f else Reply(404, NOT_FOUND)


def _served_file(app: App, p: Plugin, out: object) -> Path | None:
    """The file a file route named, once it is a file inside one of the plugin's own data folders (.. and links
    resolved first) with a type it may be served as; None for anything else."""
    if not isinstance(out, Path):
        return None
    f = out.resolve()
    roots = [d.resolve() for d in app.plugins.data_roots(p)]
    if not any(r in f.parents for r in roots) or not f.is_file() or f.suffix.lower() not in PLUGIN_CONTENT_TYPES:
        return None
    return f


def _check_route_paths(app: App, r: Route, body: dict[str, Any]) -> None:
    """Every path a plugin route's request names (Route.paths), checked like every path from the window before the
    route runs, for a GET as for a POST: ValueError for a request that isn't one, PathRefused for a path it may not
    use."""
    if r.paths is None:
        return
    paths = r.paths(body)
    if not isinstance(paths, list):
        raise ValueError("the request's paths aren't a list")
    app.check_paths(paths)


def _plugin_post(app: App, kind: str, body: dict) -> Reply:
    """POST /api/plugin/...: its paths checked like every path from the window, then the route."""
    found = _plugin_route(app, "POST", f"/api/{kind}")
    if isinstance(found, Reply):
        return found
    p, r, _parts = found
    _check_route_paths(app, r, body)
    try:
        out = app.plugins.run_route(p, r, body)
    except RouteOff as e:
        return Reply(404, {"error": str(e)})
    if not isinstance(out, dict):
        raise TypeError(f"{p.name}'s route {r.name} answered {type(out).__name__}, not an object")
    return Reply(200, out)


# POST /api/<kind>: each route gets the app and the request's JSON object (its paths already checked), and returns
# a Reply. The job kinds go to App.submit, and so does import (a send or a preview, as Settings say).
API_JOB_KINDS = (
    "preview",
    "send",
    "import",
    "replace",
    "remove",
    "refresh",
    "flag_explicit",
    "fix_covers",
    "wifi",
    "keep",
)


def _post_job(app: App, body: dict, kind: str) -> Reply:
    return Reply(200, app.submit(kind, body))


def _post_settings(app: App, body: dict) -> Reply:
    config.save_settings(body.get("settings", {}))
    if body.get("settings", {}).get("theme") and app.on_theme:
        try:
            app.on_theme(body["settings"]["theme"])
        except Exception as e:  # noqa: BLE001 - recolouring the title bar is cosmetic (Win32 calls); the theme is saved
            log.warning("title bar not recoloured: %s: %s", type(e).__name__, e)
    if body.get("rules"):
        config.save_rule_switches(body["rules"])
    if app.updater and ({"update_channel", "update_minutes"} & set(body.get("settings", {}))):
        app.updater.check_soon()
    return Reply(200, _settings_view())


def _post_update(app: App, body: dict) -> Reply:
    if not app.updater:
        return Reply(200, {"result": "updates are off in this mode"})
    if body.get("action") == "apply":
        return Reply(200, {"result": app.updater.apply()})
    app.updater.check_soon()
    return Reply(200, {"result": "checking"})


def _post_open(app: App, body: dict) -> Reply:
    app.hand_in(body.get("paths") or [])
    return Reply(200, {"ok": True})


def _post_reveal(app: App, body: dict) -> Reply:
    p = Path(body["path"])
    if os.name == "nt" and p.exists():
        import subprocess

        subprocess.Popen(["explorer", "/select,", str(p)])
    return Reply(200, {"ok": True})


POST_ROUTES = {
    "settings": _post_settings,
    **{kind: functools.partial(_post_job, kind=kind) for kind in API_JOB_KINDS},
    "cancel": lambda app, body: Reply(200, {"ok": app.jobs.cancel(int(body["id"]))}),
    "show": lambda app, body: Reply(200, app.show(body)),
    "rules": lambda app, body: Reply(200, app.set_rules(body)),
    "update": _post_update,
    "resolve": lambda app, body: Reply(200, app.resolve(body.get("names", []))),
    "pick": lambda app, body: Reply(200, {"path": app.pick(body.get("kind", "folder"))}),
    "open": _post_open,
    "reveal": _post_reveal,
    "dismiss": lambda app, body: Reply(200, {"ok": imports.dismiss(app.jobs, body.get("uid"))}),
    "health": lambda app, body: Reply(200, app.health_act(body)),  # put right, remove, keep, or check again
    "trust_versions": lambda app, body: Reply(200, app.trust_versions(body)),  # the device card's Trust these versions
    "drop": lambda app, body: Reply(200, app.drop(body)),  # paths dropped, handed over or imported
    # a plugin's plans: Go, Skip (or bring one back), and Look now
    "plugin_go": lambda app, body: Reply(
        200, app.plugins.proposal_view(app.plugins.go(body.get("plugin"), body.get("id")))
    ),
    "plugin_skip": lambda app, body: Reply(
        200, app.plugins.proposal_view(app.plugins.skip(body.get("plugin"), body.get("id"), body.get("undo") is True))
    ),
    "plugin_look": lambda app, body: Reply(200, {"found": app.plugins.look(body.get("plugin"))}),
    # a plugin's kind of job the window may start (JobKind.offered): {"kind": "<id>.<name>" or an alias, ...params}
    "plugin_job": lambda app, body: Reply(200, app.plugins.start(body.get("kind"), body)),
    "plugin_folder": lambda app, body: Reply(200, app.plugin_folder(body)),  # Settings: Add a plugin folder, Trust
}
# Routes only another program may call: a second launch of Pomona sends no Origin. Any request carrying one (a web
# page, even the window itself) is refused.
PROGRAMS_ONLY = {"open"}


def _content_length(value) -> int:
    """A request's Content-Length; -1 when it isn't a number, so the length check refuses it."""
    try:
        return int(value or 0)
    except ValueError:
        return -1


def _json_object(raw: bytes) -> dict:
    body = json.loads(raw or b"{}")
    if not isinstance(body, dict):
        raise ValueError("the request body must be a JSON object")
    return body


class Handler(BaseHTTPRequestHandler):
    """The API's HTTP handler; make_handler gives it the app. Every check runs here, in this order, before a route
    is called:

    GET   1. Host is this server by its own name (127.0.0.1:<port> or localhost:<port>), else 421
          2. the page and /static/ files need nothing more (a plugin's window files only while it is on)
          3. any other path outside /api/ is 404
          4. the token (X-Token, or ?t= for images and a plugin's file routes, such as audio excerpts), else 403
          5. the route (GET_ROUTES, covers, job details, import details, a plugin's own under /api/plugin/,
             whose JSON routes take the token in X-Token only); an unknown path is 404 (and a plugin switched off
             says so), an error in a route 500
    POST  1. Host as above, else 421
          2. no Origin (a program) or this server's own, else 403
          3. the token in X-Token (never the query string), else 403
             (a POST refused at 1 to 3 has a body of up to DRAIN_MAX read and dropped first, then is closed)
          4. Content-Length a number from 0 to MAX_BODY, else 400 or 413 (and the connection is closed)
          5. the body a JSON object, else 400
          6. every path it names usable (App.check_paths, or a plugin's route's own paths), else 400 or 403
          7. PROGRAMS_ONLY routes: no Origin at all, else 403
          8. the route (POST_ROUTES, by the path after /api/); any other path is 404, an error in a route 400
    Every response carries SECURITY_HEADERS."""

    server_version = "Pomona"
    app: App  # set by make_handler

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body=b"", ctype="application/json", gz=False, cache=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, default=str).encode()
        if gz and "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 2048:
            body = gzip.compress(body, 5)
            self.send_response(code)
            self.send_header("Content-Encoding", "gzip")
        else:
            self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, code, msg):
        """Answer a POST refused before its body was read (wrong host, origin or token), and close the connection.
        A small declared body is read and dropped first: closing a socket with unread data makes Windows reset the
        connection, and the reset can reach the caller before the answer does. Bounded in size and time, because the
        caller is one Pomona doesn't trust."""
        n = _content_length(self.headers.get("Content-Length"))
        if 0 < n <= DRAIN_MAX:
            try:
                self.connection.settimeout(DRAIN_TIMEOUT)
                self.rfile.read(n)
            except OSError:
                pass  # slow or gone: answered and closed all the same
        self.close_connection = True
        return self._send(code, {"error": msg})

    def _origins(self):
        port = self.server.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _host_ok(self):
        """Only requests addressed to this server by its own name: a web page that rebinds its own domain to
        127.0.0.1 (DNS rebinding) still sends its domain as Host, so it is refused before it reads anything."""
        return (self.headers.get("Host") or "").lower() in self._origins()

    def _origin_ok(self):
        """A POST from a page must come from the window itself (no Origin: the command line and scripts)."""
        o = self.headers.get("Origin")
        return o is None or o.lower() in {f"http://{h}" for h in self._origins()}

    def _authed(self, q):
        return secrets.compare_digest(self.headers.get("X-Token") or (q.get("t") or [""])[0], self.app.token)

    def do_GET(self):
        self._timed(self._get)

    def do_POST(self):
        self._timed(self._post)

    def _timed(self, fn):
        t0 = time.time()
        try:
            fn()
        finally:
            dt = time.time() - t0
            if dt > 1.0:
                log.info("slow request %s %s: %.1f s", self.command, urlparse(self.path).path, dt)

    def _get(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._host_ok():
            return self._send(421, {"error": "wrong host"})
        if u.path in ("/", "/index.html"):
            return self._send(*_page())
        if u.path.startswith("/static/plugins/"):
            return self._send(*_plugin_static(u.path[len("/static/plugins/") :]))
        if u.path.startswith("/static/"):
            return self._send(*_static_file(u.path[len("/static/") :]))
        if not u.path.startswith("/api/"):
            return self._send(404, NOT_FOUND)
        if not self._authed(q):
            return self._send(403, {"error": "forbidden"})
        try:
            if u.path.startswith("/api/plugin/"):
                by_header = bool(self.headers.get("X-Token"))  # checked above: X-Token wins over ?t= when both come
                return self._send(*_plugin_get(self.app, u.path, q, by_header))
            reply = _api_get(self.app, u.path, q)
            if reply is not None:
                return self._send(*reply)
        except Exception as e:  # broad on purpose: any error is the request's 500 answer, and the server carries on
            log.exception("GET %s failed", u.path)  # the path only: a query may carry the token
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        return self._send(404, NOT_FOUND)

    def _post(self):
        u = urlparse(self.path)
        if not self._host_ok():
            return self._refuse(421, "wrong host")
        if not self._origin_ok():
            return self._refuse(403, "forbidden origin")
        if not self._authed({}):
            return self._refuse(403, "forbidden")
        n = _content_length(self.headers.get("Content-Length"))
        if not 0 <= n <= MAX_BODY:
            self.close_connection = True
            return self._send(
                413 if n > MAX_BODY else 400, {"error": "request body too large" if n > MAX_BODY else "bad length"}
            )
        try:
            body = _json_object(self.rfile.read(n))
            kind = u.path[len("/api/") :] if u.path.startswith("/api/") else None  # anything else: 404
            if kind and kind.startswith("plugin/"):  # a plugin's own route: its paths are checked there
                return self._send(*_plugin_post(self.app, kind, body))
            if kind == "plugin_job":  # a plugin's kind names its own paths (JobKind.paths)
                self.app.check_paths(self.app.plugins.offered_paths(body.get("kind"), body))
            self.app.check_paths(_paths_in(kind, body))  # before anything is queued or opened
            route = POST_ROUTES.get(kind)
            if route is not None:
                if kind in PROGRAMS_ONLY and self.headers.get("Origin") is not None:
                    return self._send(403, {"error": "only another launch of Pomona can hand over paths"})
                return self._send(*route(self.app, body))
        except PathRefused as e:
            return self._send(403, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 - any error is the request's 400 answer, and the server carries on
            log.info("POST %s answered 400: %s: %s", u.path, type(e).__name__, e)
            return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        return self._send(404, NOT_FOUND)


def make_handler(app: App):
    """The handler class for one app's server."""
    return type("H", (Handler,), {"app": app})


def serve(app: App, port: int = 0) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="http").start()
    from .core import fsutil

    fsutil.atomic_write_json(
        config.DATA / "app.port", {"port": httpd.server_address[1], "token": app.token, "pid": os.getpid()}
    )
    return httpd
