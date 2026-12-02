"""Automation inbox: requests as files, for scripts and agents that can't reach the local API (Claude's shell on this
PC runs in a VM that can't open 127.0.0.1). Off unless the setting automation_inbox is on.

A request is a file <data folder>/automation/inbox/<anything>.json:

    {"token": "<this run's token, from app.port>", "id": "<a plain name>", "kind": "<what to do>",
     "body": {<what the API would get>}, "created": <unix time>}

kind is a job the API offers (preview, send, import, replace, remove, refresh, flag_explicit, fix_covers, wifi, keep),
a plugin's kind it offers while the plugin is on (explicit.scan and explicit.clean, or their older names explicit_scan
and explicit_clean), "status", or "cancel" (body {"job": <id>}, for a job started from the inbox). Each request is
checked as the API checks one, and then some: this run's token (it changes at every start, so a file left from an
earlier run is refused), created in the last 10 minutes, at most 1 MB, paths only inside the music folders or ones
chosen in the window this run, and at most 20 inbox jobs waiting at once. Settings, updates, dialogs and handing over
paths are not offered here.

An import is what a drop on the window does: with "Import without review" on, a send that goes straight onto the
iPod unless something needs the owner (then it waits for them, verdict REVIEW); with it off, a preview.

A request file is removed once read, so it runs once. Accepted jobs are ordinary jobs, titled "(automation)" in
Activity, with their usual report. The outcome goes to automation/outbox/<id>.json: "accepted" or "refused" when the
request is read, then the job's full view (state, verdict, log, result) when it ends. A job still waiting when
Pomona closes carries over as usual; its outbox file then stays at "accepted" and its report has the outcome.

The boundary is the same as the API's: whoever can read app.port and write the data folder can use it, which is
your Windows account and anything you grant access to that folder. The switch keeps it closed until you open it."""

import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self, TypedDict

from . import config, jobs
from .core import fsutil
from .core.models import JSONObject
from .server import MAX_BODY, App, PathRefused, _paths_in

log = logging.getLogger(__name__)

JOB_KINDS = (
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
MAX_AGE = 600  # seconds a request stays valid after it is written
MAX_AHEAD = 60  # clock difference tolerated for a request dated in the future
MAX_OPEN = 20  # inbox jobs waiting or running at once
PER_POLL = 20  # request files read per poll
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class Refused(Exception):
    """A request the inbox won't run; the message says why."""


def enabled() -> bool:
    return config.settings().get("automation_inbox") is True


def folders() -> tuple[Path, Path]:
    top = config.DATA / "automation"
    return top / "inbox", top / "outbox"


def _safe_id(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", name).lstrip("._-")[:64]
    return s or "request"


class _Request(TypedDict):
    """A request as read from a file, checked: a plain id, the kind asked for (checked in _run) and its body."""

    id: str
    kind: Any  # as the request file gave it
    body: JSONObject


class Inbox:
    def __init__(self, app: App, poll: float = 2.0) -> None:
        self.app, self.poll = app, poll
        self.open: dict[int, str] = {}  # job id -> request id, for inbox jobs not yet reported
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- the loop -------------------------------------------------------------------------------------------
    def start(self) -> Self:
        if self._thread:
            return self
        self._thread = threading.Thread(target=self._loop, daemon=True, name="inbox")
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:  # broad on purpose: nothing may end the inbox's thread; the next poll tries again
                log.exception("automation inbox: poll failed")
            self._stop.wait(self.poll)

    def poll_once(self) -> int:
        """Report inbox jobs that ended; then, if the inbox is on, read new requests. Returns the requests read."""
        self.report_finished()
        if not enabled():
            return 0
        inbox, outbox = folders()
        inbox.mkdir(parents=True, exist_ok=True)
        outbox.mkdir(parents=True, exist_ok=True)
        files = sorted(p for p in inbox.glob("*.json") if p.is_file())[:PER_POLL]
        for f in files:
            self.take(f)
        return len(files)

    # ---- one request ----------------------------------------------------------------------------------------
    def take(self, f: Path) -> None:
        """Read, remove and run (or refuse) one request file."""
        claimed = f.with_name(f.name + ".reading")
        try:
            os.replace(f, claimed)  # claimed by this reader only; a second poll can't run it again
        except OSError:
            return
        try:
            raw = claimed.read_bytes()
        except OSError as e:
            log.warning("automation inbox: could not read %s: %s", f.name, e)
            raw = None
        finally:
            try:
                claimed.unlink()
            except OSError as e:  # it stays as <name>.json.reading, which no poll reads again
                log.warning("automation inbox: could not remove %s: %s", claimed.name, e)
        rid = _safe_id(f.stem)
        try:
            if raw is None:
                raise Refused("the request file could not be read")
            req = self._parse(raw)
            rid = req["id"]
            self._run(rid, req)
        except PathRefused as e:
            self._refuse(rid, str(e))
        except Refused as e:
            self._refuse(rid, str(e))
        except (ValueError, KeyError, TypeError) as e:
            self._refuse(rid, f"{type(e).__name__}: {e}")

    def _parse(self, raw: bytes) -> _Request:
        if len(raw) > MAX_BODY:
            raise Refused("the request is larger than 1 MB")
        try:
            req = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise Refused(f"the request is not JSON ({e})") from None
        if not isinstance(req, dict):
            raise Refused("a request must be a JSON object")
        rid = req.get("id")
        if not isinstance(rid, str) or not _ID.fullmatch(rid):
            raise Refused("id must be a plain name: letters, digits, '.', '_' and '-', at most 64")
        tok = req.get("token")
        if not isinstance(tok, str) or not secrets.compare_digest(tok, self.app.token):
            raise Refused("wrong or old token: read it again from app.port (it changes at every start)")
        created, now = req.get("created"), time.time()
        if (
            isinstance(created, bool)
            or not isinstance(created, (int, float))
            or not now - MAX_AGE <= created <= now + MAX_AHEAD
        ):
            raise Refused("created must be the time the request was written, at most 10 minutes ago")
        body = req.get("body", {})
        if not isinstance(body, dict):
            raise Refused("body must be a JSON object")
        return {"id": rid, "kind": req.get("kind"), "body": body}

    def _run(self, rid: str, req: _Request) -> None:
        kind, body = req["kind"], req["body"]
        if kind == "status":
            self._write(rid, {"state": "done", "kind": "status", "status": self.app.status(take_pending=False)})
            return
        if kind == "cancel":
            jid: Any = body.get("job")  # as the request gave it: checked next
            with self._lock:
                mine = isinstance(jid, int) and not isinstance(jid, bool) and jid in self.open
            if not mine:
                raise Refused("only a job started from the inbox can be cancelled here")
            self._write(rid, {"state": "done", "kind": "cancel", "cancelled": self.app.jobs.cancel(jid)})
            return
        plugin = kind not in JOB_KINDS and self._offered(kind)
        if kind not in JOB_KINDS and not plugin:
            raise Refused(f"kind must be one of {', '.join((*JOB_KINDS, 'status', 'cancel'))}, not {kind!r}")
        with self._lock:
            if len(self.open) >= MAX_OPEN:
                raise Refused(f"{MAX_OPEN} inbox jobs are already waiting; try again later")
        if plugin:  # a plugin's kind the inbox may start (JobKind.offered), by its name or an older one
            self.app.check_paths(self.app.plugins.offered_paths(kind, body))
            view = self.app.plugins.start(kind, body, source="automation")
        else:
            self.app.check_paths(_paths_in(kind, body))  # before anything is queued or opened
            view = self.app.submit(kind, body, source="automation")
        with self._lock:
            self.open[view["id"]] = rid
        log.info("automation inbox: request %s accepted as job %s (%s)", rid, view["id"], kind)
        self._write(rid, {"state": "accepted", "kind": kind, "job": view})

    def _offered(self, kind: object) -> bool:
        """Whether kind names a plugin's kind the inbox may start; Refused, saying why, for one of a plugin switched
        off or not offered."""
        try:
            self.app.plugins.offered(kind)
            return True
        except ValueError as e:
            if jobs.plugin_kind(kind) is None:
                return False
            raise Refused(str(e)) from None

    def _refuse(self, rid: str, why: str) -> None:
        log.info("automation inbox: request %s refused: %s", rid, why)
        self._write(rid, {"state": "refused", "error": why})

    # ---- outcomes -------------------------------------------------------------------------------------------
    def report_finished(self) -> None:
        with self._lock:
            todo = list(self.open.items())
        for jid, rid in todo:
            j = self.app.jobs.get_job(jid)
            if j is not None and j.state in jobs.ACTIVE:
                continue
            out = (
                {"state": j.state, "kind": j.kind, "job": j.view(full=True)}
                if j
                else {"state": "unknown", "job": {"id": jid}}
            )
            self._write(rid, out)
            with self._lock:
                self.open.pop(jid, None)

    def _write(self, rid: str, obj: Mapping[str, object]) -> None:
        _, outbox = folders()
        try:
            outbox.mkdir(parents=True, exist_ok=True)
            fsutil.atomic_write_json(outbox / f"{rid}.json", {**obj, "id": rid, "written": time.time()}, indent=2)
        except OSError as e:
            log.warning("automation inbox: could not write the outcome of %s: %s", rid, e)
