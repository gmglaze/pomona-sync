"""One worker request sent to the scan service on the home server (tools/scan_service.py; Settings: where scans run,
The home server) instead of run on this PC, and answered exactly as this PC's worker would answer it.

A request goes in five steps, each over HTTP with the shared token (Authorization: Bearer):

  1. health    the service is there, takes the token, and runs a worker script this Pomona can use
  2. the song  named by its path when it is in the folder the server reads itself (Settings' shared folder, the NAS
               music share say, which the server maps to its own path), else uploaded, by its SHA-256 and only when the
               server doesn't have it yet; a song the server can't read by its path is uploaded after all
  3. the step  queued there; its progress lines come back while it runs (polled), Cancel stops it there, and its time
               limit is this PC's, counted from when it starts there
  4. its files the probe excerpts or the clean copy its answer names, downloaded and checked against their size and
               SHA-256, into the folder or file the request asked for, as this PC's worker would have written them
  5. done      the step's folder there is removed

Unreachable (the server can't be reached, or the connection is lost for GRACE_S while the step runs) lets the worker
fall back to this PC (worker.call); anything the server answers is a WorkerError, as an error of this PC's worker is.
The token goes only in the Authorization header: never in a log line, a message or a report. No transcript text
crosses either: an answer holds keys and masks only (protocol.py), and worker.py checks it as it checks any answer."""

import hashlib
import http.client
import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from ....core import fsutil
from ....core.models import JSONObject
from .protocol import PROTOCOL
from .record import PROBE_NAME
from .worker import NEEDS_WORKER, Server, WorkerCancelled, WorkerError, older, server_addresses

log = logging.getLogger(__name__)

CONNECT_S = 5.0  # a server that doesn't answer a connection within this counts as unreachable
READ_S = 60.0
PING_S = 200.0  # the worker's ping there may take its time (tools/scan_service.py PING_TIMEOUT, and some)
POLL_S = 1.0  # how long a status request waits there for news: Cancel is seen within about this
GRACE_S = 30.0  # a connection lost while a step runs there is tried again for this long
MAX_SONG = 200 << 20  # the largest song uploaded when the server doesn't say what it takes
MAX_FILE = 512 << 20  # the largest result file taken
MAX_ANSWER = 64 << 20  # the largest JSON body read (worker.MAX_OUT)
CHUNK = 1 << 16
FINISHED = ("done", "failed", "cancelled")
# What stays on this PC: its paths (the server uses its own) and what the server decides
LOCAL_ONLY = ("file", "out_dir", "out", "cache", "models", "ffmpeg", "ffprobe", "threads")
ON_THIS_PC = "the server can't be reached: scanning on this PC"
_JOB = re.compile(r"[0-9a-f]{16}")
_SHA = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"\d+(?:\.\d+){0,3}")


class Unreachable(Exception):
    """The server can't be reached (refused, timed out, no route, the connection lost): the step may run here."""


class ServerSaid(WorkerError):
    """The server answered with an error: its code (song_unavailable, say) and its message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"the home server: {message}")
        self.status, self.code = status, code


def _why(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:200]


def _under(path: Path, folder: str) -> bool:
    """path is inside folder, as written (case and separators aside, as Windows compares them)."""
    a, b = os.path.normcase(os.path.normpath(str(path))), os.path.normcase(os.path.normpath(folder))
    return a.startswith(b.rstrip("\\/") + os.sep)


def request(op: str, payload: Mapping[str, object], cache: Path | None) -> JSONObject:
    """What the server is sent: the payload without this PC's paths, and the working folder's name only (the
    server keeps one of its own for each)."""
    req: JSONObject = {k: v for k, v in payload.items() if k not in LOCAL_ONLY}
    req.update(protocol=PROTOCOL, op=op)
    if cache is not None:
        req["cache"] = cache.name
    return req


PREFER_S = 900.0  # the address that answered last is tried first for this long; then in order again (back home)
_ANSWERED: dict[str, tuple[int, float]] = {}  # Settings' address: which of its addresses answered last, and when
_SAID: dict[str, int] = {}  # Settings' address: the one Activity was last told about


class Client:
    """The scan service at its address, or at the first of several that answers (Settings list them in order: the
    home network's, then one that reaches it from away), with its token."""

    def __init__(self, srv: Server) -> None:
        self.srv = srv
        self.hosts = server_addresses(srv.address)
        last, when = _ANSWERED.get(srv.address, (0, 0.0))
        self.at = last if last < len(self.hosts) and time.monotonic() - when < PREFER_S else 0

    @property
    def address(self) -> str:
        """The address in use, as host:port."""
        host, port = self.hosts[self.at]
        return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"

    # ---- HTTP ------------------------------------------------------------------------------------------------------

    def _connect(self, read_s: float) -> http.client.HTTPConnection:
        """A connection to the address in use, else to the next that answers (a connection lost on the way home or
        out moves to the other); Unreachable when none does."""
        whys = []
        for i in [self.at, *(i for i in range(len(self.hosts)) if i != self.at)]:
            host, port = self.hosts[i]
            c = http.client.HTTPConnection(host, port, timeout=CONNECT_S)
            try:
                c.connect()
            except OSError as e:
                c.close()
                whys.append(_why(e) if len(self.hosts) == 1 else f"{host}: {_why(e)}")
                continue
            self.at = i
            _ANSWERED[self.srv.address] = (i, time.monotonic())
            if c.sock is not None:
                c.sock.settimeout(read_s)
            return c
        raise Unreachable(f"the home server can't be reached ({'; '.join(whys)})")

    def say_where(self, progress: Callable[[str], object] | None) -> None:
        """Tell Activity when steps go to another of the server's addresses than the last one said (the first, at
        the start)."""
        if len(self.hosts) > 1 and _SAID.get(self.srv.address, 0) != self.at:
            _SAID[self.srv.address] = self.at
            if progress is not None:
                progress(f"the home server answers at {self.address}")

    def _headers(self, body: bytes | None, ctype: str) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.srv.token}"}
        if body is not None:
            h |= {"Content-Type": ctype, "Content-Length": str(len(body))}
        return h

    def send(
        self, method: str, path: str, body: bytes | None = None, ctype: str = "application/json", read_s: float = READ_S
    ) -> tuple[int, bytes]:
        """(status, body) of one request; Unreachable when the connection can't be made or is lost."""
        c = self._connect(read_s)
        try:
            c.request(method, path, body=body, headers=self._headers(body, ctype))
            r = c.getresponse()
            return r.status, r.read(MAX_ANSWER)
        except (OSError, http.client.HTTPException) as e:
            raise Unreachable(f"the connection to the home server was lost ({_why(e)})") from e
        finally:
            c.close()

    def call(
        self, method: str, path: str, obj: object = None, raw: bytes | None = None, read_s: float = READ_S
    ) -> JSONObject:
        """A JSON request (obj) or an upload (raw) and its JSON answer; ServerSaid for an error the server answers."""
        body, ctype = (raw, "application/octet-stream") if raw is not None else (None, "application/json")
        if obj is not None:
            body = json.dumps(obj).encode()
        status, data = self.send(method, path, body, ctype, read_s)
        try:
            got = json.loads(data) if data else {}
        except ValueError:
            got = None
        if not isinstance(got, dict):
            got = {}
        if status == 401:
            raise WorkerError(
                "the home server refused Pomona's token: copy it again from the server's token file into Settings, "
                "Explicit content"
            )
        if status >= 400:
            raise ServerSaid(status, str(got.get("code") or ""), str(got.get("error") or f"HTTP {status}")[:300])
        return got

    # ---- the steps -------------------------------------------------------------------------------------------------

    def health(self) -> JSONObject:
        """The service's health: it is there, takes the token, and runs a worker script new enough for this Pomona."""
        h = self.call("GET", "/v1/health")
        v = h.get("worker")
        if isinstance(v, str) and _VERSION.fullmatch(v) and older(v):
            raise WorkerError(
                f"the home server's worker script is version {v}, this Pomona needs {NEEDS_WORKER}: run "
                "tools/server/setup_scan_service.ps1 there again"
            )
        return h

    def song(self, path: Path, limit: int, again: bool = False) -> str:
        """The song as the server takes it: its path when it is in the folder the server reads itself, else an upload
        (again: uploaded even when the server had it, or reads its folder: it couldn't read it there)."""
        if not again and self.srv.shared and _under(path, self.srv.shared):
            return str(path)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise WorkerError(f"the song couldn't be read to send it to the home server ({_why(e)})") from e
        if len(data) > limit:
            raise WorkerError(f"the song is larger than the home server takes ({limit >> 20} MB)")
        sha = hashlib.sha256(data).hexdigest()
        if not again:
            status, _ = self.send("GET", f"/v1/uploads/{sha}")
            if status == 200:
                return f"upload:{sha}"
        self.call("PUT", f"/v1/uploads/{sha}", raw=data, read_s=READ_S + len(data) / (256 << 10))
        return f"upload:{sha}"

    def submit(self, req: JSONObject, timeout: float, song: Path | None, limit: int) -> str:
        """The step queued there; its id. A song the server can't read where it is named is uploaded, once."""
        body = {"request": req, "timeout": timeout}
        try:
            st = self.call("POST", "/v1/jobs", body)
        except ServerSaid as e:
            if e.code != "song_unavailable" or song is None:
                raise
            req["file"] = self.song(song, limit, again=True)
            st = self.call("POST", "/v1/jobs", body)
        jid = st.get("id")
        if not isinstance(jid, str) or not _JOB.fullmatch(jid):
            raise WorkerError("the home server didn't say which step it queued")
        return jid

    def _poll(self, jid: str, since: int, lost: list[float]) -> JSONObject | None:
        """The step's state; None after a lost connection that is still within GRACE_S (Unreachable past it)."""
        try:
            st = self.call("GET", f"/v1/jobs/{jid}?since={since}&wait={POLL_S}", read_s=POLL_S + READ_S)
        except Unreachable:
            now = time.monotonic()
            lost[:] = lost or [now]
            if now - lost[0] > GRACE_S:
                raise
            time.sleep(min(2.0, POLL_S))
            return None
        lost.clear()
        return st

    def follow(
        self, jid: str, timeout: float, cancelled: Callable[[], bool], progress: Callable[[str], object] | None
    ) -> JSONObject:
        """Until the step ends there: its progress relayed, Cancel and the time limit (from when it starts there)."""
        since, state, ahead = 0, "queued", 0
        lost: list[float] = []
        deadline = time.monotonic() + timeout
        while True:
            if cancelled():
                self.cancel(jid)
                raise WorkerCancelled("cancelled")
            if time.monotonic() > deadline:
                self.cancel(jid)
                raise WorkerError(f"the worker took longer than {round(timeout)} s and was stopped")
            st = self._poll(jid, since, lost)
            if st is None:
                continue
            since = _relay(st, since, progress)
            now = str(st.get("state") or "")
            if now == "running" and state == "queued":
                deadline = time.monotonic() + timeout
            if now == "queued":
                ahead = _waiting(st.get("ahead"), ahead, progress)
            state = now
            if state in FINISHED:
                return st

    def finish(self, jid: str, st: JSONObject, op: str, payload: Mapping[str, object]) -> tuple[bytes, int, list[str]]:
        """What the step ended with, as this PC's worker gives it (its stdout's answer, exit code and stderr's last
        lines), its files downloaded to where the request asked."""
        if st.get("state") == "failed":
            raise WorkerError(str(st.get("error") or "the home server's worker failed")[:500])
        if st.get("state") == "cancelled":
            raise WorkerError("the home server stopped this step")
        ans, code = st.get("answer"), st.get("code")
        tail = [str(x)[:300] for x in st.get("tail") or [] if isinstance(x, str)][-6:]
        if isinstance(ans, dict) and ans.get("ok") is True:
            self._files(jid, op, payload, ans, _listed(st.get("files")))
        out = json.dumps(ans).encode() if isinstance(ans, dict) else b""
        return out, code if isinstance(code, int) and not isinstance(code, bool) else -1, tail

    def _files(
        self, jid: str, op: str, payload: Mapping[str, object], ans: JSONObject, files: dict[str, tuple[int, str]]
    ) -> None:
        if op == "probes":
            out_dir = Path(str(payload.get("out_dir")))
            for name, (size, sha) in files.items():
                self.download(jid, name, size, sha, fsutil.within(out_dir, name))
        elif op == "render":
            made, out = ans.get("out"), Path(str(payload.get("out")))
            if isinstance(made, str) and made in files:
                self.download(jid, made, *files[made], out)
                ans["out"] = str(out)

    def download(self, jid: str, name: str, size: int, sha: str, dest: Path) -> None:
        """One file the step's answer names, checked against its size and SHA-256, put in place whole."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(f".{dest.name}.part")
        c = self._connect(READ_S)
        try:
            try:
                c.request("GET", f"/v1/jobs/{jid}/files/{name}", headers=self._headers(None, ""))
                r = c.getresponse()
            except (OSError, http.client.HTTPException) as e:
                raise Unreachable(f"the connection to the home server was lost ({_why(e)})") from e
            if r.status != 200:
                raise ServerSaid(r.status, "no_file", f"{name} couldn't be fetched (HTTP {r.status})")
            if _stream(r, name, part, size) != sha:
                raise WorkerError(f"{name} came back from the home server damaged")
            os.replace(part, dest)
        finally:
            c.close()
            part.unlink(missing_ok=True)

    def cancel(self, jid: str) -> None:
        """Stop the step there, as far as the server can be told now."""
        try:
            self.call("POST", f"/v1/jobs/{jid}/cancel")
        except (Unreachable, WorkerError) as e:
            log.info("the home server wasn't told to stop a step: %s", type(e).__name__)

    def release(self, jid: str) -> None:
        """Done with the step: its folder there is removed (the server's own sweep does it otherwise)."""
        try:
            self.call("DELETE", f"/v1/jobs/{jid}")
        except (Unreachable, WorkerError) as e:
            log.debug("a step's folder on the home server is left to its sweep: %s", type(e).__name__)


def _relay(st: JSONObject, since: int, progress: Callable[[str], object] | None) -> int:
    """A status's progress lines to progress; where the next status starts."""
    for line in st.get("progress") or []:
        if isinstance(line, str) and progress:
            progress(line[:200])
    nxt = st.get("next")
    return nxt if isinstance(nxt, int) and not isinstance(nxt, bool) and nxt >= since else since


def _waiting(ahead: object, said: int, progress: Callable[[str], object] | None) -> int:
    """While the step waits its turn there: how many are ahead of it, said when that changes."""
    n = ahead if isinstance(ahead, int) and not isinstance(ahead, bool) else 0
    if n and n != said and progress:
        progress(f"waiting for the home server: {n} step{'s' if n != 1 else ''} ahead")
    return n


def _listed(files: object) -> dict[str, tuple[int, str]]:
    """The files a status lists, by name: (size, SHA-256), each a plain name; anything else is left out."""
    out: dict[str, tuple[int, str]] = {}
    for f in files if isinstance(files, list) else []:
        name, size, sha = (f.get("name"), f.get("size"), f.get("sha256")) if isinstance(f, dict) else (None, 0, "")
        if not (isinstance(size, int) and not isinstance(size, bool) and 0 <= size <= MAX_FILE):
            continue
        if isinstance(name, str) and PROBE_NAME.fullmatch(name) and isinstance(sha, str) and _SHA.fullmatch(sha):
            out[name] = (size, sha)
    return out


def _read(r: http.client.HTTPResponse) -> bytes:
    try:
        return r.read(CHUNK)
    except (OSError, http.client.HTTPException) as e:
        raise Unreachable(f"the connection to the home server was lost ({_why(e)})") from e


def _stream(r: http.client.HTTPResponse, name: str, part: Path, size: int) -> str:
    """A response's body into part, no more than size bytes; its SHA-256 ("" for a body shorter than size)."""
    h, got = hashlib.sha256(), 0
    try:
        with open(part, "wb") as f:
            while chunk := _read(r):
                got += len(chunk)
                if got > size:
                    raise WorkerError(f"{name} came back from the home server larger than it should be")
                h.update(chunk)
                f.write(chunk)
    except OSError as e:  # this PC's disk: the network's errors are Unreachable
        raise WorkerError(f"{name} couldn't be written on this PC ({_why(e)})") from e
    return h.hexdigest() if got == size else ""


def run(
    srv: Server,
    op: str,
    payload: Mapping[str, object],
    cache: Path | None,
    timeout: float,
    cancelled: Callable[[], bool],
    progress: Callable[[str], object] | None,
) -> tuple[bytes, int, list[str]]:
    """One request run by the scan service: (the answer, as the last line of the worker's stdout would hold it, its
    exit code, its stderr's last lines), the files it names already where the request asked. Unreachable when the
    server can't be reached; WorkerCancelled, or WorkerError for anything the server says."""
    c = Client(srv)
    health = c.health()
    c.say_where(progress)
    limit = health.get("max_upload")
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else MAX_SONG
    req = request(op, payload, cache)
    given = payload.get("file")
    song = Path(given) if isinstance(given, str) and given else None
    if song is not None:
        req["file"] = c.song(song, limit)
    jid = c.submit(req, timeout, song, limit)
    try:
        st = c.follow(jid, timeout, cancelled, progress)
        return c.finish(jid, st, op, payload)
    finally:
        c.release(jid)


def worker_version(srv: Server) -> str | None:
    """The version of the server's worker script, as its health says; None when it doesn't say."""
    v = Client(srv).health().get("worker")
    return v if isinstance(v, str) and _VERSION.fullmatch(v) else None


def ping(srv: Server) -> tuple[bytes, int, list[str], str, str]:
    """The server's worker's ping (as run gives an answer), the service's version, and the address that answered
    when Settings list more than one (else "")."""
    c = Client(srv)
    c.health()
    got = c.call("GET", "/v1/ping", read_s=PING_S)
    if got.get("state") == "failed":
        raise WorkerError(str(got.get("error") or "the home server's worker didn't answer")[:500])
    ans, code = got.get("answer"), got.get("code")
    tail = [str(x)[:300] for x in got.get("tail") or [] if isinstance(x, str)][-6:]
    out = json.dumps(ans).encode() if isinstance(ans, dict) else b""
    at = c.address if len(c.hosts) > 1 else ""
    return (
        out,
        code if isinstance(code, int) and not isinstance(code, bool) else -1,
        tail,
        str(got.get("service"))[:20],
        at,
    )
