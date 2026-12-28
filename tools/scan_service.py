"""Pomona's scan service: the explicit-content audio worker (explicit_worker.py, beside this file) run for Pomona on
another computer, an always-on home server say, over HTTP on the home network.

Pomona drives a scan as it always does. Each worker step it would run on its own PC is sent here instead
(pomona/plugins/explicit_content/explicit/remote.py), and this service runs it with the same worker script, one step
at a time, below normal priority. The song is named by its path on this computer when it is in a folder this computer
reads itself (the config's path_map and roots: a NAS music share, say), or uploaded with the step (about 10 MB). The
answer goes back as the worker gave it; probe excerpts and a clean copy go back as files, which Pomona writes where it
asked for them. The service writes only inside its own work folder, and reads the roots only.

Standard library only: it runs with the worker's own Python, and never imports Pomona.

    python scan_service.py --config C:\\PomonaScan\\pomona-scan\\config.json [--check]

The config, one JSON object (a relative path is taken from the config's own folder):

    bind, port          where it listens (default 127.0.0.1 and 47811); the firewall decides who may connect
    token_file          a file holding the shared token (at least 32 characters): every request carries it as
                        "Authorization: Bearer <token>", and anything without it is refused
    work_dir            its own folder for uploads, working folders and results (default: "work" beside the config)
    python, script      the worker's Python and explicit_worker.py
    models, ffmpeg      the model folder, and the folder holding ffmpeg and ffprobe ("" for the ones on PATH)
    roots               the folders it may read songs from by path (read only)
    path_map            {Pomona's path prefix: this computer's}, as {"M:\\\\Music": "\\\\\\\\your-nas\\\\Music"}
    max_upload_mb, max_request_kb, keep_minutes, max_job_minutes, threads (0: the worker's own choice)

The API, version 1 (JSON unless said; every request needs the token):

    GET    /v1/health                     the service's version, the worker script's, and how busy it is
    GET    /v1/ping                       the worker's own ping answer (its Python, packages, ffmpeg and models)
    GET    /v1/uploads/<sha256>           whether that song is here
    PUT    /v1/uploads/<sha256>           a song's bytes, checked against its SHA-256
    POST   /v1/jobs                       {"request": <a protocol request>, "timeout": s}: a step, queued
    GET    /v1/jobs/<id>?since=n&wait=s   its state, its progress lines from n on, and once ended its answer
    GET    /v1/jobs/<id>/files/<name>     a file its answer names (a probe excerpt, the clean copy)
    POST   /v1/jobs/<id>/cancel           stop it (the worker is killed)
    DELETE /v1/jobs/<id>                  done with it: its folder is removed

A step's "file" is "upload:<sha256>" or a path: a path is mapped by path_map, must stay inside a root once links are
resolved (no .., no device paths, nothing outside the roots is ever opened), and must be an .mp3. Every path the worker
writes is the service's own: "cache", "out_dir", "out", "models", "ffmpeg" and "ffprobe" from the request are dropped
and set here, and an answer's paths go back as plain file names. The log has requests, steps and their times, never a
request's body or the token."""

import argparse
import hashlib
import hmac
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any, cast
from urllib.parse import parse_qs, urlsplit

VERSION = "1.1"  # 1.1: health lists this computer's addresses, for Find the server
PROTOCOL = 1
OPS = ("ping", "language", "asr", "locate", "probes", "render")
# What a request may not set: the paths the worker writes or runs, and what the service decides
RESERVED = ("protocol", "op", "file", "cache", "out_dir", "out", "models", "ffmpeg", "ffprobe", "threads")
PORT = 47811
MIN_TOKEN = 32
MAX_OUT = 64 << 20  # the largest answer read from the worker
MAX_QUEUE = 32
MAX_WAIT = 10.0  # the longest a status request waits for news
PING_TIMEOUT = 180.0
CHUNK = 1 << 16
FINISHED = ("done", "failed", "cancelled")
CLEAN = "clean.mp3"  # the render's output, in its job's folder
UPLOAD = re.compile(r"upload:([0-9a-f]{64})")
SHA = re.compile(r"[0-9a-f]{64}")
JOB = re.compile(r"[0-9a-f]{16}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3")  # a result file: a plain name (Pomona's PROBE_NAME)
WORKER_LINE = re.compile(rb'^WORKER\s*=\s*"(\d+(?:\.\d+){0,3})"', re.M)
# As Pomona starts the worker: no console window, below normal priority (on Windows by its class, elsewhere by nice)
CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
NICE = 10
_NOT_INHERITED = ("PYTHON", "_PYI_", "_MEIPASS")
_SEP = re.compile(r"[\\/]+")
_BAD_CHARS = set(':*?"<>|')

log = logging.getLogger("scan_service")


class ConfigError(ValueError):
    """The config can't be used; the message says which key and why."""


class Refused(Exception):
    """A request the service won't take: an HTTP status, a short code Pomona acts on, and a message for the owner."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- the config ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    work: Path
    python: str
    script: str
    models: str
    ffmpeg: str = ""
    bind: str = "127.0.0.1"
    port: int = PORT
    roots: tuple[str, ...] = ()
    path_map: tuple[tuple[str, str], ...] = ()
    max_upload: int = 200 << 20
    max_request: int = 1 << 20
    keep_s: float = 7200.0
    max_job_s: float = 7200.0
    threads: int = 0


KEYS = {
    "bind",
    "port",
    "token_file",
    "work_dir",
    "python",
    "script",
    "models",
    "ffmpeg",
    "roots",
    "path_map",
    "max_upload_mb",
    "max_request_kb",
    "keep_minutes",
    "max_job_minutes",
    "threads",
}
LIMITS = {  # key: (default, lowest, highest)
    "port": (PORT, 0, 65535),  # 0: any free port (the tests')
    "max_upload_mb": (200, 1, 4096),
    "max_request_kb": (1024, 16, 65536),
    "keep_minutes": (120, 1, 10080),
    "max_job_minutes": (120, 1, 1440),
    "threads": (0, 0, 64),
}


def _abs(p: str) -> bool:
    """A full path, in Windows' form or this computer's (a config may be checked on another system)."""
    return os.path.isabs(p) or bool(re.match(r"[A-Za-z]:[\\/]|[\\/]{2}[^\\/]", p))


def _text(raw: dict[str, Any], key: str, default: str = "") -> str:
    v = raw.get(key, default)
    if not isinstance(v, str) or "\x00" in v or len(v) > 1024:
        raise ConfigError(f"{key} must be text")
    return v


def _number(raw: dict[str, Any], key: str) -> int:
    default, lo, hi = LIMITS[key]
    v = raw.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ConfigError(f"{key} must be a whole number from {lo} to {hi}")
    return v


def _folders(raw: dict[str, Any]) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    roots, pmap = raw.get("roots", []), raw.get("path_map", {})
    if not isinstance(roots, list) or not all(isinstance(r, str) and _abs(r) for r in roots):
        raise ConfigError("roots must be a list of full paths of folders")
    if not isinstance(pmap, dict) or not all(isinstance(v, str) and _abs(k) and _abs(v) for k, v in pmap.items()):
        raise ConfigError("path_map must map full paths (Pomona's) to full paths (this computer's)")
    return tuple(roots), tuple(pmap.items())


def read_token(path: Path) -> str:
    """The shared token from its file (a byte order mark and spaces around it ignored)."""
    tok = path.read_text(encoding="utf-8-sig").strip()
    if len(tok) < MIN_TOKEN or not tok.isascii() or any(c.isspace() for c in tok):
        raise ConfigError(f"the token file must hold one token of at least {MIN_TOKEN} characters")
    return tok


def load_config(path: Path) -> Config:
    """The service's config from its file: every key checked, the token read from its own file."""
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ConfigError("the config must be one JSON object")
    unknown = sorted(set(raw) - KEYS)
    if unknown:
        raise ConfigError(f"unknown key in the config: {', '.join(unknown)}")
    base = Path(os.path.abspath(path)).parent

    def where(key: str, default: str = "") -> str:
        v = _text(raw, key, default)
        return str(base / v) if v and not _abs(v) else v

    if not _text(raw, "token_file"):
        raise ConfigError("token_file must name the file that holds the token")
    roots, pmap = _folders(raw)
    return Config(
        token=read_token(Path(where("token_file"))),
        work=Path(where("work_dir", "work")),
        python=where("python") or sys.executable,
        script=where("script", "explicit_worker.py"),
        models=where("models"),
        ffmpeg=where("ffmpeg"),
        bind=_text(raw, "bind", "127.0.0.1"),
        port=_number(raw, "port"),
        roots=roots,
        path_map=pmap,
        max_upload=_number(raw, "max_upload_mb") << 20,
        max_request=_number(raw, "max_request_kb") << 10,
        keep_s=_number(raw, "keep_minutes") * 60.0,
        max_job_s=_number(raw, "max_job_minutes") * 60.0,
        threads=_number(raw, "threads"),
    )


def own_addresses() -> list[str]:
    """This computer's IPv4 addresses, loopback and link-local aside: where Pomona may reach it, for its Find the
    server, which keeps the home network's and a Meshnet one (100.64.0.0/10) to fall back to away from home."""
    found: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        ip = str(info[4][0])
        if ip not in found and not ip.startswith(("127.", "169.254.", "0.")):
            found.append(ip)
    return found[:16]


def script_version(path: str) -> str | None:
    """The worker script's version (its WORKER line), read without running it."""
    try:
        with open(path, "rb") as f:
            m = WORKER_LINE.search(f.read(64 << 10))
    except OSError:
        return None
    return m.group(1).decode() if m else None


def ffmpeg_tools(folder: str) -> dict[str, str]:
    """{"ffmpeg": path, "ffprobe": path} when the folder holds both, else {} (the worker then looks on PATH)."""
    if not folder:
        return {}
    out = {}
    for name in ("ffmpeg", "ffprobe"):
        hit = next((p for p in (Path(folder) / f"{name}.exe", Path(folder) / name) if p.is_file()), None)
        if hit is None:
            return {}
        out[name] = str(hit)
    return out


# ---- the song a step reads -------------------------------------------------------------------------------------------


def _parts(p: str) -> tuple[bool, list[str]]:
    """(whether it is a UNC path, its parts), either separator taken."""
    return bool(re.match(r"[\\/]{2}[^\\/]", p)), [x for x in _SEP.split(p) if x]


def _bad_part(x: str) -> bool:
    """A part of a path that could lead elsewhere than it says: . or .., a drive or stream (:), a wildcard, a control
    character, or a trailing dot or space (Windows drops them)."""
    return x in (".", "..") or x != x.rstrip(". ") or bool(set(x) & _BAD_CHARS) or any(ord(c) < 32 for c in x)


def map_path(path_map: tuple[tuple[str, str], ...], given: str) -> str | None:
    """Pomona's path as this computer names it: the first path_map prefix it starts with (case aside) replaced by this
    computer's. None when no prefix fits."""
    unc, parts = _parts(given)
    low = [x.casefold() for x in parts]
    for theirs, ours in path_map:
        t_unc, t_parts = _parts(theirs)
        n = len(t_parts)
        if unc == t_unc and n and len(parts) > n and low[:n] == [x.casefold() for x in t_parts]:
            rest = parts[n:]
            if any(_bad_part(x) for x in rest):
                raise Refused(400, "path_refused", "the song's path has a part that could lead elsewhere")
            return os.path.join(ours, *rest)
    return None


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def inside(path: str, root: str) -> bool:
    """path is in root (not root itself), as written: nothing is opened to find out."""
    r = _norm(root).rstrip("\\/")
    return _norm(path).startswith(r + os.sep)


def _plain(p: str) -> bool:
    """A full path with no device prefix (\\\\?\\, \\\\.\\) and no part that could lead elsewhere (_bad_part; a
    drive's own colon aside)."""
    if not _abs(p) or re.match(r"[\\/]{2}[?.][\\/]", p):
        return False
    _unc, parts = _parts(p)
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    return not any(_bad_part(x) for x in parts)


def song_path(cfg: Config, given: str) -> Path:
    """The song a step names by path, as this computer reads it: mapped, inside a root as written and again once links
    are resolved, an .mp3 that is there. Song_unavailable (Pomona then uploads it) when it can't be read here; refused
    for a path that could lead anywhere else."""
    mapped = map_path(cfg.path_map, given)
    cand = mapped if mapped is not None else given
    if not _plain(cand):
        raise Refused(400, "path_refused", "the song's path must be a full path, without . or ..")
    root = next((r for r in cfg.roots if inside(cand, r)), None)  # checked before anything is opened
    if root is None:
        raise Refused(404, "song_unavailable", "the song isn't in a folder this server reads")
    try:
        real = os.path.realpath(cand, strict=True)
        real_root = os.path.realpath(root, strict=True)
    except OSError as e:
        raise Refused(404, "song_unavailable", "the song can't be found on this server") from e
    if not inside(real, real_root) or not os.path.isfile(real) or not real.lower().endswith(".mp3"):
        raise Refused(404, "song_unavailable", "the song isn't an .mp3 in a folder this server reads")
    return Path(real)


# ---- uploaded songs --------------------------------------------------------------------------------------------------


class Uploads:
    """Songs uploaded for steps, each named by its SHA-256. A song's file is never written again once there, so the
    worker's cached decode (keyed by its size and time) stays good for every step of its scan."""

    def __init__(self, folder: Path) -> None:
        self.dir = folder
        self.used: dict[str, float] = {}
        self._lock = threading.Lock()

    def path(self, sha: str) -> Path:
        return self.dir / f"{sha}.mp3"

    def touch(self, sha: str) -> None:
        with self._lock:
            self.used[sha] = time.time()

    def last_used(self, sha: str, mtime: float) -> float:
        with self._lock:
            return self.used.get(sha, mtime)

    def size(self, sha: str) -> int | None:
        try:
            n = self.path(sha).stat().st_size
        except OSError:
            return None
        self.touch(sha)
        return n

    def put(self, sha: str, body: IO[bytes], length: int) -> int:
        """length bytes from body, kept only if their SHA-256 is sha."""
        tmp = self.dir / f".{sha}.{secrets.token_hex(4)}.part"
        h = hashlib.sha256()
        try:
            with open(tmp, "wb") as f:
                left = length
                while left:
                    chunk = body.read(min(CHUNK, left))
                    if not chunk:
                        raise Refused(400, "short_upload", "the upload ended before its Content-Length")
                    h.update(chunk)
                    f.write(chunk)
                    left -= len(chunk)
            if h.hexdigest() != sha:
                raise Refused(400, "sha_mismatch", "the upload's SHA-256 is not the one it was sent as")
            if self.path(sha).is_file():  # the same bytes already: kept as they are (a step may be reading them)
                tmp.unlink()
            else:
                os.replace(tmp, self.path(sha))
        finally:
            tmp.unlink(missing_ok=True)
        self.touch(sha)
        return length

    def forget(self, sha: str) -> None:
        with self._lock:
            self.used.pop(sha, None)


# ---- steps -----------------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class Job:
    id: str
    op: str
    request: dict[str, Any]  # as the worker gets it: this computer's paths
    folder: Path
    timeout: float
    upload: str | None = None  # the uploaded song it reads
    cache: Path | None = None  # the working folder it shares with the other steps of its song
    state: str = "queued"
    progress: list[str] = field(default_factory=list)
    tail: list[str] = field(default_factory=list)
    answer: dict[str, Any] | None = None
    code: int | None = None
    error: str | None = None
    files: list[dict[str, Any]] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    ended: float | None = None
    cancel: bool = False
    release: bool = False  # its folder goes as soon as it ends


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The worker's environment: this one's, without what would make its Python load another's modules, plus UTF-8
    and unbuffered pipes for the protocol (as Pomona starts it)."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if not k.upper().startswith(_NOT_INHERITED)}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    return env


def _lower(pid: int) -> None:
    if sys.platform == "win32" or not hasattr(os, "setpriority"):
        return
    try:
        os.setpriority(os.PRIO_PROCESS, pid, NICE)
    except OSError as e:  # gone already, or not allowed: it runs at the usual priority
        log.debug("worker priority not lowered: %s", e)


def last_answer(out: bytes) -> dict[str, Any] | None:
    """The answer: the last line of the worker's stdout that is a JSON object."""
    lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.strip().startswith("{")]
    try:
        ans = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    return ans if isinstance(ans, dict) else None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _remove(path: Path) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError as e:  # in use: the next sweep takes it
        log.debug("not removed yet: %s (%s)", path.name, type(e).__name__)


class Service:
    """The queue of steps, the worker that runs them one at a time, and the folders they use."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.cond = threading.Condition()
        self.jobs: dict[str, Job] = {}
        self.queue: deque[Job] = deque()
        self.running: Job | None = None
        self.uploads = Uploads(cfg.work / "uploads")
        self.caches = cfg.work / "cache"
        self.jobs_dir = cfg.work / "jobs"
        self._stop = threading.Event()
        self._ping = threading.Lock()
        _remove(self.jobs_dir)  # what an earlier run left: no client can ask for it any more
        for d in (self.uploads.dir, self.caches, self.jobs_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._threads = [
            threading.Thread(target=self._run_queue, name="scan-worker", daemon=True),
            threading.Thread(target=self._sweep_loop, name="scan-sweep", daemon=True),
        ]

    def start(self) -> None:
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        with self.cond:
            for j in [*self.queue, *([self.running] if self.running else [])]:
                j.cancel = True
            self.cond.notify_all()
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=10)

    # ---- what the API asks ----------------------------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        with self.cond:
            queued, running = len(self.queue), self.running is not None
        return {
            "service": VERSION,
            "protocol": PROTOCOL,
            "worker": script_version(self.cfg.script),
            "queued": queued,
            "running": running,
            "max_upload": self.cfg.max_upload,
            "max_request": self.cfg.max_request,
            "addresses": own_addresses(),
        }

    def ping(self) -> dict[str, Any]:
        """The worker's own ping, run now (it is quick and reads no song), not queued behind a scan's step."""
        if not self._ping.acquire(timeout=PING_TIMEOUT):
            raise Refused(503, "busy", "another ping is running")
        try:
            job = self._job({"protocol": PROTOCOL, "op": "ping"}, PING_TIMEOUT)
            self._execute(job)
            _remove(job.folder)
        finally:
            self._ping.release()
        out = {k: v for k, v in self.view(job, 0).items() if k in ("answer", "code", "tail", "error", "state")}
        return {"service": VERSION, **out}

    def submit(self, body: dict[str, Any]) -> Job:
        """A step queued: its request checked and given this computer's paths."""
        req, timeout = body.get("request"), body.get("timeout", self.cfg.max_job_s)
        if not isinstance(req, dict) or req.get("protocol") != PROTOCOL or req.get("op") not in OPS:
            raise Refused(400, "bad_request", f"a step must be a protocol {PROTOCOL} request for {', '.join(OPS)}")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise Refused(400, "bad_request", "timeout must be a number of seconds")
        job = self._job(req, min(float(timeout), self.cfg.max_job_s))
        with self.cond:
            if len(self.queue) >= MAX_QUEUE:
                _remove(job.folder)
                raise Refused(503, "busy", "too many steps are waiting")
            self.jobs[job.id] = job
            self.queue.append(job)
            self.cond.notify_all()
        log.info("step %s queued: %s", job.id, job.op)
        return job

    def _job(self, req: dict[str, Any], timeout: float) -> Job:
        op = str(req["op"])
        song, upload = self._song(req.get("file")) if op != "ping" else (None, None)
        jid = secrets.token_hex(8)
        folder = self.jobs_dir / jid
        cache = self._cache(req.get("cache"), folder)
        out = {k: v for k, v in req.items() if k not in RESERVED}
        out.update(protocol=PROTOCOL, op=op, models=self.cfg.models, cache=str(cache), **ffmpeg_tools(self.cfg.ffmpeg))
        if self.cfg.threads:
            out["threads"] = self.cfg.threads
        if song is not None:
            out["file"] = str(song)
        if op == "probes":
            out["out_dir"] = str(folder / "out")
        if op == "render":
            out["out"] = str(folder / "out" / CLEAN)
        (folder / "out").mkdir(parents=True)
        return Job(jid, op, out, folder, timeout, upload, cache)

    def _song(self, given: object) -> tuple[Path, str | None]:
        if not isinstance(given, str) or not given or len(given) > 1024 or "\x00" in given:
            raise Refused(400, "bad_request", 'a step needs its song: "file" is an upload id or a path')
        m = UPLOAD.fullmatch(given)
        if m is None:
            return song_path(self.cfg, given), None
        if self.uploads.size(m.group(1)) is None:
            raise Refused(404, "song_unavailable", "that upload isn't here (any more)")
        return self.uploads.path(m.group(1)), m.group(1)

    def _cache(self, given: object, folder: Path) -> Path:
        """The working folder a song's steps share (its decode and stems): named from what Pomona calls it, never a
        path of the client's. A step without one gets a folder of its own."""
        if not isinstance(given, str) or not given or len(given) > 1024:
            return folder / "cache"
        return self.caches / hashlib.sha256(given.encode("utf-8", "replace")).hexdigest()[:24]

    def get(self, jid: str) -> Job:
        with self.cond:
            job = self.jobs.get(jid)
        if job is None:
            raise Refused(404, "no_step", "no such step here (it ended long ago, or the service restarted)")
        return job

    def view(self, job: Job, since: int) -> dict[str, Any]:
        with self.cond:
            v: dict[str, Any] = {"id": job.id, "op": job.op, "state": job.state}
            v |= {"progress": job.progress[since:], "next": len(job.progress)}
            if job.state == "queued":
                v["ahead"] = self.queue.index(job) + (1 if self.running else 0) if job in self.queue else 0
            if job.state in FINISHED:
                v |= {"answer": job.answer, "code": job.code, "tail": job.tail, "error": job.error, "files": job.files}
        return v

    def status(self, jid: str, since: int, wait: float) -> dict[str, Any]:
        """A step's state, waiting up to wait seconds for news (a progress line, or a change of state)."""
        job = self.get(jid)
        with self.cond:
            state = job.state
            self.cond.wait_for(
                lambda: job.state != state or len(job.progress) > since or job.state in FINISHED,
                timeout=max(0.0, min(wait, MAX_WAIT)),
            )
        return self.view(job, since)

    def cancel(self, jid: str) -> dict[str, Any]:
        job = self.get(jid)
        with self.cond:
            if job.state == "queued":
                self.queue.remove(job)
                self._end(job, "cancelled")
            elif job.state == "running":
                job.cancel = True
        return self.view(job, len(job.progress))

    def release(self, jid: str) -> None:
        """Done with a step: stopped if it still runs, and its folder removed (now, or as soon as it ends)."""
        job = self.get(jid)
        with self.cond:
            if job.state == "queued":
                self.queue.remove(job)
                self._end(job, "cancelled")
            if job.state == "running":
                job.cancel = job.release = True
                return
            self.jobs.pop(job.id, None)
        _remove(job.folder)

    def file(self, jid: str, name: str) -> Path:
        job = self.get(jid)
        if job.state != "done" or name not in [f["name"] for f in job.files]:
            raise Refused(404, "no_file", "that step's answer names no such file")
        return job.folder / "out" / name

    # ---- running steps --------------------------------------------------------------------------------------------

    def _end(self, job: Job, state: str, **what: Any) -> None:
        """Under the lock: a step ended."""
        for k, v in what.items():
            setattr(job, k, v)
        job.state, job.ended = state, time.time()
        self.cond.notify_all()

    def _run_queue(self) -> None:
        while not self._stop.is_set():
            with self.cond:
                if not self.queue:
                    self.cond.wait(timeout=1.0)
                    continue
                job = self.queue.popleft()
                job.state, self.running = "running", job
                self.cond.notify_all()
            try:
                self._execute(job)
            except Exception as e:  # noqa: BLE001 - one step that fails in a way nobody foresaw must not stop the queue
                log.error("step %s: the service failed: %s", job.id, type(e).__name__)
                with self.cond:
                    self._end(job, "failed", error=f"the scan service failed ({type(e).__name__})")
            finally:
                with self.cond:
                    self.running = None
                    gone = job.release and job.state in FINISHED
                    if gone:
                        self.jobs.pop(job.id, None)
                    self.cond.notify_all()
                if gone:
                    _remove(job.folder)

    def _relay(self, job: Job, stream: object) -> None:
        """The worker's stderr: progress lines kept for the client; the last few others for a failure's message."""
        for raw in iter(cast(IO[bytes], stream).readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            try:
                msg = json.loads(line) if line.startswith("{") else None
            except ValueError:
                msg = None
            with self.cond:
                if isinstance(msg, dict) and isinstance(msg.get("progress"), str):
                    job.progress.append(msg["progress"][:200])
                    self.cond.notify_all()
                elif line:
                    job.tail.append(line[:300])
                    del job.tail[:-6]

    def _execute(self, job: Job) -> None:
        """Run one step's worker to its end (or its cancel, or its time limit) and keep what it answered."""
        if job.cache is not None:
            job.cache.mkdir(parents=True, exist_ok=True)
            os.utime(job.cache)  # in use: the sweep leaves it
        t0 = time.monotonic()
        try:
            proc = subprocess.Popen(
                [self.cfg.python, self.cfg.script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(job.folder),
                env=child_env(),
                creationflags=CREATION_FLAGS,
            )
        except OSError as e:
            with self.cond:
                self._end(job, "failed", error=f"the worker could not be started: {e}")
            return
        _lower(proc.pid)
        out = bytearray()
        threads = [
            threading.Thread(target=_feed, args=(proc.stdin, json.dumps(job.request).encode()), daemon=True),
            threading.Thread(target=_collect, args=(proc.stdout, out), daemon=True),
            threading.Thread(target=self._relay, args=(job, proc.stderr), daemon=True),
        ]
        for t in threads:
            t.start()
        stopped = self._wait(job, proc)
        for t in threads:
            t.join(timeout=5)
        if job.cache is not None and job.cache.is_dir():
            os.utime(job.cache)
        with self.cond:
            if stopped:
                self._end(job, stopped[0], error=stopped[1])
            else:
                ans = last_answer(bytes(out))
                files = self._results(job, ans) if ans else []
                self._end(job, "done", answer=ans, code=proc.returncode, files=files)
        log.info("step %s %s: %s in %.1f s", job.id, job.op, job.state, time.monotonic() - t0)

    def _wait(self, job: Job, proc: subprocess.Popen[bytes]) -> tuple[str, str | None] | None:
        """Until the worker ends: None, or (state, error) when it was stopped (cancelled, or past its time)."""
        limit = time.monotonic() + job.timeout
        while proc.poll() is None:
            why = None
            if job.cancel or self._stop.is_set():
                why = ("cancelled", None)
            elif time.monotonic() > limit:
                why = ("failed", f"the worker took longer than {round(job.timeout)} s and was stopped")
            if why:
                proc.kill()
                proc.wait()
                return why
            time.sleep(0.1)
        return None

    def _results(self, job: Job, ans: dict[str, Any]) -> list[dict[str, Any]]:
        """The files an answer names, inside the step's out folder (each a plain name, size and SHA-256); the answer's
        own paths become those names, so no path of this computer's goes back."""
        out = job.folder / "out"
        names: list[str] = []
        if job.op == "probes":
            for it in ans.get("items") or []:
                for p in it.get("probes") or [] if isinstance(it, dict) else []:
                    f = p.get("file") if isinstance(p, dict) else None
                    if isinstance(f, str) and NAME.fullmatch(f) and (out / f).is_file():
                        names.append(f)
        if job.op == "render" and "out" in ans:
            ans["out"] = CLEAN
            if (out / CLEAN).is_file():
                names.append(CLEAN)
        return [{"name": n, "size": (out / n).stat().st_size, "sha256": _sha256(out / n)} for n in dict.fromkeys(names)]

    # ---- the sweep -------------------------------------------------------------------------------------------------

    def _sweep_loop(self) -> None:
        every = max(1.0, min(60.0, self.cfg.keep_s / 4))
        while not self._stop.wait(every):
            try:
                self.sweep()
            except OSError as e:  # a folder busy now: the next sweep tries again
                log.warning("sweep stopped: %s", type(e).__name__)

    def sweep(self, now: float | None = None) -> int:
        """Remove what nobody needs any more: steps ended keep_minutes ago (and their folders), uploads and working
        folders not used for keep_minutes. Returns how many things went."""
        now = time.time() if now is None else now
        old = now - self.cfg.keep_s
        with self.cond:
            gone = [j for j in self.jobs.values() if j.state in FINISHED and (j.ended or now) < old]
            for j in gone:
                self.jobs.pop(j.id, None)
            active = [j for j in self.jobs.values() if j.state not in FINISHED]
            busy_up = {j.upload for j in active if j.upload}
            busy_cache = {str(j.cache) for j in active if j.cache}
        for j in gone:
            _remove(j.folder)
        n = len(gone)
        for f in list(self.uploads.dir.iterdir()):
            sha = f.name[:64]
            if sha not in busy_up and self.uploads.last_used(sha, _mtime(f, now)) < old:
                _remove(f)
                self.uploads.forget(sha)
                n += 1
        for d in list(self.caches.iterdir()):
            if str(d) not in busy_cache and _mtime(d, now) < old:
                _remove(d)
                n += 1
        return n


def _mtime(p: Path, default: float) -> float:
    try:
        return p.stat().st_mtime
    except OSError:  # gone already
        return default


def _feed(stream: object, data: bytes) -> None:
    s = cast(IO[bytes], stream)
    try:
        s.write(data)
        s.close()
    except OSError as e:  # the worker ended before reading its request: its exit says why
        log.debug("the worker did not take its request: %s", type(e).__name__)


def _collect(stream: object, out: bytearray) -> None:
    s = cast(IO[bytes], stream)
    while chunk := s.read(CHUNK):
        if len(out) < MAX_OUT:
            out += chunk[: MAX_OUT - len(out)]


# ---- HTTP ------------------------------------------------------------------------------------------------------------


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows it would let another program take the port too

    def __init__(self, cfg: Config, service: Service) -> None:
        self.address_family = socket.AF_INET6 if ":" in cfg.bind else socket.AF_INET
        self.service = service
        super().__init__((cfg.bind, cfg.port), Handler)

    def handle_error(self, request: object, client_address: Any) -> None:
        """A connection that ended badly (the client went away): a line in the log, not a traceback on stderr."""
        log.debug("a connection from %s ended: %s", client_address[0], type(sys.exc_info()[1]).__name__)


Route = tuple[str, re.Pattern[str], str]
ROUTES: tuple[Route, ...] = (
    ("GET", re.compile(r"/v1/health"), "health"),
    ("GET", re.compile(r"/v1/ping"), "ping"),
    ("GET", re.compile(r"/v1/uploads/([0-9a-f]{64})"), "has_upload"),
    ("PUT", re.compile(r"/v1/uploads/([0-9a-f]{64})"), "put_upload"),
    ("POST", re.compile(r"/v1/jobs"), "submit"),
    ("GET", re.compile(r"/v1/jobs/([0-9a-f]{16})"), "status"),
    ("GET", re.compile(r"/v1/jobs/([0-9a-f]{16})/files/([A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3)"), "file"),
    ("POST", re.compile(r"/v1/jobs/([0-9a-f]{16})/cancel"), "cancel"),
    ("DELETE", re.compile(r"/v1/jobs/([0-9a-f]{16})"), "release"),
)


class Handler(BaseHTTPRequestHandler):
    server_version = f"PomonaScan/{VERSION}"
    timeout = 120  # a client that stops sending mid-request is dropped
    server: Server

    @property
    def svc(self) -> Service:
        return self.server.service

    def log_message(self, format: str, *args: Any) -> None:
        """http.server's own lines (a malformed request) go to the log, never to stderr."""
        log.debug("http: " + format, *args)

    def do_GET(self) -> None:
        self._handle("GET")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def _handle(self, method: str) -> None:
        t0, path, status = time.monotonic(), urlsplit(self.path).path, 500
        self.sent = False
        try:
            if not self._authorized():
                self.close_connection = True
                raise Refused(401, "unauthorized", "the token is missing or wrong")
            status = self._route(method, path)
        except Refused as e:
            status = e.status
            self._error(e.status, {"error": e.message, "code": e.code})
        except (OSError, ValueError) as e:  # the client went away, or a file here couldn't be read
            status = 500
            log.warning("%s %s failed: %s", method, path, type(e).__name__)
            self._error(500, {"error": f"the scan service failed ({type(e).__name__})", "code": "failed"})
        finally:
            log.info("%s %s %d %.2f s %s", method, path, status, time.monotonic() - t0, self.client_address[0])

    def _error(self, status: int, obj: object) -> None:
        """An error's answer, unless an answer was already on its way (then the connection just ends)."""
        if self.sent:
            self.close_connection = True
            return
        try:
            self._json(status, obj)
        except OSError as e:  # the client is gone
            log.debug("an error's answer wasn't sent: %s", type(e).__name__)

    def _authorized(self) -> bool:
        scheme, _, given = (self.headers.get("Authorization") or "").partition(" ")
        want = self.svc.cfg.token.encode()
        return scheme.lower() == "bearer" and hmac.compare_digest(given.strip().encode("utf-8", "replace"), want)

    def _route(self, method: str, path: str) -> int:
        for m, rx, name in ROUTES:
            hit = rx.fullmatch(path)
            if hit and m == method:
                handler: Callable[..., int] = getattr(self, f"r_{name}")
                return handler(*hit.groups())
        raise Refused(404, "not_found", "no such endpoint")

    # ---- the endpoints -------------------------------------------------------------------------------------------

    def r_health(self) -> int:
        return self._json(200, self.svc.health())

    def r_ping(self) -> int:
        return self._json(200, self.svc.ping())

    def r_has_upload(self, sha: str) -> int:
        n = self.svc.uploads.size(sha)
        if n is None:
            raise Refused(404, "song_unavailable", "that song isn't here")
        return self._json(200, {"id": f"upload:{sha}", "size": n})

    def r_put_upload(self, sha: str) -> int:
        n = self._length(self.svc.cfg.max_upload)
        self.svc.uploads.put(sha, self.rfile, n)
        log.info("upload %s: %d bytes", sha[:12], n)
        return self._json(201, {"id": f"upload:{sha}", "size": n})

    def r_submit(self) -> int:
        return self._json(202, self.svc.view(self.svc.submit(self._body()), 0))

    def r_status(self, jid: str) -> int:
        q = parse_qs(urlsplit(self.path).query)
        since, wait = _int(q, "since", 0), _float(q, "wait", 0.0)
        return self._json(200, self.svc.status(jid, since, wait))

    def r_cancel(self, jid: str) -> int:
        return self._json(200, self.svc.cancel(jid))

    def r_release(self, jid: str) -> int:
        self.svc.release(jid)
        return self._json(200, {"released": jid})

    def r_file(self, jid: str, name: str) -> int:
        path = self.svc.file(jid, name)
        size = path.stat().st_size
        self.sent = True
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile, CHUNK)
        return 200

    # ---- bodies --------------------------------------------------------------------------------------------------

    def _length(self, cap: int) -> int:
        n = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding") or n is None or not n.isdigit():
            self.close_connection = True
            raise Refused(411, "length_required", "a body needs its Content-Length")
        if int(n) > cap:
            self.close_connection = True
            raise Refused(413, "too_large", f"a body here may be at most {cap} bytes")
        return int(n)

    def _body(self) -> dict[str, Any]:
        raw = self.rfile.read(self._length(self.svc.cfg.max_request))
        try:
            body = json.loads(raw)
        except ValueError as e:
            raise Refused(400, "bad_request", "the body must be JSON") from e
        if not isinstance(body, dict):
            raise Refused(400, "bad_request", "the body must be one JSON object")
        return body

    def _json(self, status: int, obj: object) -> int:
        data = json.dumps(obj).encode()
        self.sent = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        return status


def _int(q: dict[str, list[str]], key: str, default: int) -> int:
    v = (q.get(key) or [""])[0]
    return int(v) if v.isdigit() and len(v) < 10 else default


def _float(q: dict[str, list[str]], key: str, default: float) -> float:
    try:
        return float((q.get(key) or [""])[0])
    except ValueError:
        return default


def make_server(cfg: Config) -> Server:
    """The service and its HTTP server, its worker thread started; serve_forever() runs it."""
    service = Service(cfg)
    httpd = Server(cfg, service)
    service.start()
    return httpd


def _logging(work: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(
            work / "scan_service.log", maxBytes=1 << 20, backupCount=3, encoding="utf-8"
        )
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pomona's scan service: the audio worker for Pomona, over HTTP.")
    ap.add_argument("--config", required=True, type=Path, help="the service's config (JSON)")
    ap.add_argument("--check", action="store_true", help="check the config and the token file, then stop")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except (OSError, ValueError) as e:
        print(f"scan service: the config can't be used: {e}", file=sys.stderr)
        return 2
    if a.check:
        print(f"scan service: the config is fine: {cfg.bind}:{cfg.port}, {len(cfg.roots)} read-only root(s)")
        return 0
    _logging(cfg.work)
    httpd = make_server(cfg)
    log.info(
        "service %s listening on %s:%d; worker script %s; %d read-only root(s)",
        VERSION,
        cfg.bind,
        cfg.port,
        script_version(cfg.script) or "without a version",
        len(cfg.roots),
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        httpd.service.stop()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
