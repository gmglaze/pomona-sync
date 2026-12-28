"""The boundary to the audio worker: S3 (ASR), S6 (stems, vocal share, onset refinement), S7 (probe excerpts) and S8
(the final render and its checks) run in a separate Python named in Settings, with the worker script
(tools/explicit_worker.py): the one Set up audio scan makes (the plugin's workersetup), or one the user installs.
protocol.py describes the protocol.

Pomona never imports torch, faster-whisper or Demucs, and works exactly as before when no worker is set up: the scan
then stops after S2 with "audio scan not set up". One request runs one worker process, with a time limit, and is
killed if its job is cancelled.

With "The home server" chosen in Settings (explicit_where), each request goes to the scan service there instead
(remote.py, tools/scan_service.py), which runs the same worker script and answers the same way. When the server can't be
reached the request runs on this PC, if a worker is set up here too; an error the server reports is the request's
error, as one here would be.

Every answer is checked before it is used. Words must come back as keys ("#<label>" or a 12-digit hex hash) with a
known label and a masked form (a letter and stars), so no text of the transcript can reach a record, a report or a
log through this boundary; probe files must be plain names inside the folder they were asked for in."""

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, TypeGuard, cast

from .... import programs
from ....core.models import JSONObject
from .protocol import OPS, PROTOCOL, DonorHit, Located, Op, ProbeOut, Read, Word
from .record import PROBE_NAME

log = logging.getLogger(__name__)

MAX_OUT = 64 << 20  # the largest answer read from a worker
PING_TIMEOUT = 180.0
_KEY = re.compile(r"#[a-z0-9][a-z0-9-]{0,23}|[0-9a-f]{12}")
_MASK = re.compile(r"\w\**")
_PY = re.compile(r"python[w3]?(\d+(\.\d+)?)?(\.exe)?", re.I)
NOT_SET_UP = "audio scan not set up: press Set up audio scan in Settings, or name your own worker's parts there"
OLD_SCRIPT = "the worker script is older than Pomona: press Set up audio scan, or copy tools/explicit_worker.py again"


class WorkerError(Exception):
    """The worker couldn't do what was asked; the message says why (never any transcript text)."""


class WorkerCancelled(WorkerError):
    """The job was cancelled while the worker ran; the worker was stopped."""


@dataclass(frozen=True)
class Server:
    """The scan service a worker's requests go to (Settings: The home server)."""

    address: str  # host:port, as Settings have it
    token: str = field(repr=False)  # the shared token: never in a log, a report or the window
    shared: str = ""  # the folder of this PC's the server reads itself (its path map): songs in it aren't uploaded


@dataclass(frozen=True)
class Worker:
    python: str  # the local worker's parts: all three empty for a server with no worker on this PC to fall back to
    script: str
    models: str
    timeout: float = 3600.0
    ffmpeg: str = ""  # a folder with ffmpeg and ffprobe; empty: the ones on PATH
    server: Server | None = None  # the scan service its requests go to, when Settings choose the home server

    @property
    def local(self) -> bool:
        """It can run a request on this PC (the server's fallback)."""
        return bool(self.python and self.script and self.models)


def check_python(v: object) -> str:
    """A Settings value for the worker's Python: empty, or the absolute path of a python executable."""
    return _path(v, "the worker's Python", lambda p: bool(_PY.fullmatch(Path(p).name)), "a python executable")


def check_script(v: object) -> str:
    return _path(v, "the worker script", lambda p: p.lower().endswith(".py"), "a .py file")


def check_models(v: object) -> str:
    return _path(v, "the model folder", lambda p: True, "a folder")


def check_ffmpeg(v: object) -> str:
    """A Settings value for the folder holding ffmpeg and ffprobe: empty (the ones on PATH), or its full path."""
    return _path(v, "the ffmpeg folder", lambda p: True, "a folder")


WHERE = ("pc", "server")  # Settings' explicit_where: This PC, or The home server
SERVER_PORT = 47811  # the scan service's port when the address names none (tools/scan_service.py PORT)
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*|\[[0-9A-Fa-f:.]{2,45}\]")
_ADDRESS = re.compile(r"(\[[^\]]*\]|[^:\[\]]+)(?::(\d{1,5}))?")
SHARED_DEFAULT = "M:\\Music"


def server_address(v: str) -> tuple[str, int]:
    """(host, port) of an address as Settings take it: host[:port] (a name, an IPv4 or a bracketed IPv6 address), an
    http:// in front allowed. ValueError for anything else (a path, a user, another scheme)."""
    s = v.strip()
    s = s[7:] if s.lower().startswith("http://") else s
    m = _ADDRESS.fullmatch(s.rstrip("/"))
    port = int(m.group(2)) if m and m.group(2) else SERVER_PORT
    if not m or not _HOST.fullmatch(m.group(1)) or not 1 <= port <= 65535:
        raise ValueError("the server's address must be its name or IP address, and a port if not 47811 (host:port)")
    return m.group(1).strip("[]"), port


MAX_ADDRESSES = 4


def server_addresses(v: str) -> list[tuple[str, int]]:
    """Each (host, port) of a Settings value, in order: one address, or several separated by commas or spaces, tried
    in that order (8 Dec 2026: the home network's first, then one that reaches the server from away, a Meshnet
    address say). ValueError as server_address, or for none or more than MAX_ADDRESSES."""
    parts = [p for p in re.split(r"[,\s]+", v.strip()) if p]
    if not parts:
        raise ValueError("the server's address is empty")
    if len(parts) > MAX_ADDRESSES:
        raise ValueError(f"the server's address can list at most {MAX_ADDRESSES} addresses")
    return [server_address(p) for p in parts]


def check_server(v: object) -> str:
    """A Settings value for the home server's address: empty, or host[:port], or several separated by commas or
    spaces (kept as "a, b")."""
    if v == "":
        return ""
    if not isinstance(v, str) or len(v) > 300:
        raise ValueError("the server's address must be text")
    server_addresses(v)
    return ", ".join(p for p in re.split(r"[,\s]+", v.strip()) if p)


def check_where(v: object) -> str:
    if v not in WHERE:
        raise ValueError("must be pc (This PC) or server (The home server)")
    return str(v)


def check_shared(v: object) -> str:
    """A Settings value for the folder of this PC's the server reads itself: empty, or a full path (a network drive
    may be offline when it is set). Checked in Windows' form on any system, so its default holds everywhere."""
    if v == "":
        return ""
    if (
        not isinstance(v, str)
        or len(v) > 1024
        or any(ord(c) < 32 for c in v)
        or not (os.path.isabs(v) or re.match(r"[A-Za-z]:[\\/]|[\\/]{2}[^\\/]", v))
    ):
        raise ValueError("the shared folder must be the full path of a folder, as this PC names it")
    return v


TOKEN = re.compile(r"[A-Za-z0-9_-]{32,256}")


def check_token(v: object) -> str:
    """The scan service's token as the window gives it: empty (none), or 32 to 256 letters, digits, - and _."""
    if v == "":
        return ""
    if not isinstance(v, str) or not TOKEN.fullmatch(v.strip()):
        raise ValueError("the token must be the one in the server's token file: 32 or more letters and digits")
    return v.strip()


def ffmpeg_tools(folder: str) -> dict[str, str]:
    """{"ffmpeg": path, "ffprobe": path} when the folder holds both (ffmpeg.exe or ffmpeg), else {}."""
    return programs.ffmpeg_tools(folder)


def _path(v: object, what: str, ok: Callable[[str], bool], kind: str) -> str:
    if v == "":
        return ""
    if not isinstance(v, str) or "\x00" in v or len(v) > 1024 or not os.path.isabs(v) or not ok(v):
        raise ValueError(f"{what} must be the full path of {kind}")
    return v


def setup(
    settings: Mapping[str, object], timeout: float = 3600.0, require_on: bool = True
) -> tuple[Worker | None, str]:
    """(the worker, "") when the audio scan is switched on and set up; else (None, why not). With the home server
    chosen (explicit_where "server"), the worker sends its requests there, and keeps this PC's worker, when one is set
    up, to fall back to; the server's token comes in settings as explicit_server_token (service.worker_setup)."""
    if require_on and settings.get("explicit_scan") is not True:
        return None, "audio scan not set up: it is switched off in Settings"
    here, why = local(settings, timeout)
    if settings.get("explicit_where") != "server":
        return here, why
    address, token = str(settings.get("explicit_server") or ""), str(settings.get("explicit_server_token") or "")
    if not address or not token:
        return None, NO_SERVER
    srv = Server(address, token, str(settings.get("explicit_shared") or ""))
    if here is not None:
        return replace(here, server=srv), ""
    return Worker("", "", "", timeout, server=srv), ""


NO_SERVER = (
    "audio scan not set up: Settings send scans to the home server, but its address or token is missing there "
    "(Settings, Explicit content)"
)


def local(settings: Mapping[str, object], timeout: float = 3600.0) -> tuple[Worker | None, str]:
    """(this PC's worker, "") when Settings name its parts and they are there; else (None, why not)."""
    py, script, models = (str(settings.get(k) or "") for k in ("explicit_python", "explicit_worker", "explicit_models"))
    if not (py and script and models):
        return None, NOT_SET_UP
    missing = [what for what, p in (("Python", py), ("worker script", script)) if not Path(p).is_file()]
    missing += ["model folder"] if not Path(models).is_dir() else []
    ff = str(settings.get("explicit_ffmpeg") or "")
    missing += ["ffmpeg and ffprobe in the ffmpeg folder"] if ff and not ffmpeg_tools(ff) else []
    if missing:
        return None, f"audio scan not set up: the {', '.join(missing)} can't be found"
    have = script_version(Path(script))
    if have is not None and older(have):
        # found before a scan spends its long first steps, not after (3 Dec 2026: a 1.0 script stopped at S6)
        return (
            None,
            f"audio scan not set up: the worker script is version {have}, this Pomona needs {NEEDS_WORKER}; {FIX_OLD}",
        )
    return Worker(py, script, models, timeout, ff), ""


NEEDS_WORKER = "1.1"  # the version of tools/explicit_worker.py this Pomona needs (its WORKER): its renders
# The version that tells a song's language (the language op, 28 Dec 2026). Not needed: with an older one everything
# works as before, and a song without published lyrics is listened to in English
TELLS_LANGUAGE = "1.2"
FIX_OLD = "press Set up audio scan, or copy tools/explicit_worker.py again"
_VERSION_LINE = re.compile(rb'^WORKER\s*=\s*"(\d+(?:\.\d+){0,3})"', re.M)
_seen_versions: dict[str, tuple[int, int, str | None]] = {}  # path -> (mtime_ns, size, version): read once per change


def script_version(path: Path) -> str | None:
    """The worker script's version (its WORKER line), read from the file without running it; None when it has no
    such line (a script of the owner's own, which is then trusted to answer as the protocol says)."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    got = _seen_versions.get(key)
    if got and got[:2] == (st.st_mtime_ns, st.st_size):
        return got[2]
    try:
        with path.open("rb") as f:
            m = _VERSION_LINE.search(f.read(64 << 10))
    except OSError:
        return None
    ver = m.group(1).decode() if m else None
    _seen_versions[key] = (st.st_mtime_ns, st.st_size, ver)
    return ver


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def older(have: str, need: str = NEEDS_WORKER) -> bool:
    """A worker script's version (its WORKER line, as numbers) is older than this Pomona needs."""
    return _ver(have) < _ver(need)


def version(w: Worker) -> str | None:
    """The version of the worker script the requests go to: the home server's when Settings choose it and it answers,
    else this PC's (script_version). None for a script of the owner's own, or when it can't be told."""
    if w.server is not None:
        from . import remote

        try:
            return remote.worker_version(w.server)
        except remote.Unreachable as e:
            log.debug("the worker's version is this PC's: %s", e)
        except WorkerError as e:  # the server answers with an error: the step's own request will say it
            log.debug("the home server didn't say its worker's version: %s", e)
            return None
    return script_version(Path(w.script)) if w.local else None


# ---- one request ---------------------------------------------------------------------------------------------------


# Variables a worker must not inherit from the app. PYTHON*: the installed app runs with PYTHONPATH set to its own
# folder (Pomona.pyw), so a worker on another Python would import the app's extension modules, built for the app's
# Python, and stop at once ("Module use of python315.dll conflicts with this version of Python"); a PYTHONHOME or
# PYTHONPATH set on the PC is no business of the worker's venv either. _PYI_* and _MEIPASS*: PyInstaller's own.
_NOT_INHERITED = ("PYTHON", "_PYI_", "_MEIPASS")


def child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The worker's environment: the app's, without what would make the worker's Python load the app's modules,
    plus UTF-8 and unbuffered pipes for the protocol."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if not k.upper().startswith(_NOT_INHERITED)}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    return env


def _relay(stream: object, progress: Callable[[str], object] | None, tail: list[str]) -> None:
    """The worker's stderr: progress lines go to progress; the last few other lines are kept for a failure's message."""
    for raw in iter(cast(IO[bytes], stream).readline, b""):
        line = raw.decode("utf-8", "replace").strip()
        try:
            msg = json.loads(line) if line.startswith("{") else None
        except ValueError:
            msg = None
        if isinstance(msg, dict) and isinstance(msg.get("progress"), str):
            if progress:
                progress(msg["progress"][:200])
        elif line:
            tail.append(line[:300])
            del tail[:-6]


def _collect(stream: object, out: bytearray) -> None:
    s = cast(IO[bytes], stream)
    while chunk := s.read(1 << 16):
        if len(out) < MAX_OUT:
            out += chunk[: MAX_OUT - len(out)]


def _feed(stream: object, data: bytes) -> None:
    s = cast(IO[bytes], stream)
    try:
        s.write(data)
        s.close()
    except OSError as e:  # the worker ended before reading its request: its exit says why
        log.debug("the worker did not take its request: %s", e)


def request(w: Worker, op: str, payload: Mapping[str, object]) -> dict[str, object]:
    """What the worker is sent: the payload, the protocol and op, the model folder, and ffmpeg and ffprobe by full
    path when Settings names their folder (the worker otherwise finds them on PATH)."""
    return {
        **payload,
        "protocol": PROTOCOL,
        "op": op,
        "models": w.models,
        **(ffmpeg_tools(w.ffmpeg) if w.ffmpeg else {}),
    }


# The worker runs below normal priority, so the computer stays usable while it listens (5 Dec 2026: a Scan again of
# four songs held the laptop's CPU for 19 minutes): on Windows by its priority class, elsewhere by its nice value.
CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
NICE = 10


def _lower(pid: int) -> None:
    """Outside Windows, the worker's nice value raised (Windows sets its class as it starts: CREATION_FLAGS)."""
    if sys.platform == "win32" or not hasattr(os, "setpriority") or not hasattr(os, "PRIO_PROCESS"):
        return
    try:
        os.setpriority(os.PRIO_PROCESS, pid, NICE)
    except OSError as e:  # gone already, or not allowed: it runs at the usual priority
        log.debug("worker priority not lowered: %s", e)


def call(
    w: Worker,
    op: Op,
    payload: Mapping[str, object],
    cache: Path | None = None,
    timeout: float | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[str], object] | None = None,
) -> JSONObject:
    """Run one request and return the worker's answer (checked to be protocol 1, for this op, and ok): on the home
    server when Settings choose it (on this PC instead when the server can't be reached and a worker is set up here),
    else on this PC."""
    if op not in OPS:
        raise ValueError(f"unknown worker request {op!r}")
    limit = timeout if timeout is not None else w.timeout
    if w.server is not None:
        from . import remote

        try:
            return _answer(op, *remote.run(w.server, op, payload, cache, limit, cancelled, progress))
        except remote.Unreachable as e:
            if not w.local:
                raise WorkerError(f"{e}, and this PC has no audio worker set up to scan instead") from e
            log.warning("%s: this step runs on this PC", e)
            if progress:
                progress(remote.ON_THIS_PC)
    return _local(w, op, payload, cache, limit, cancelled, progress)


def _local(
    w: Worker,
    op: Op,
    payload: Mapping[str, object],
    cache: Path | None,
    limit: float,
    cancelled: Callable[[], bool],
    progress: Callable[[str], object] | None,
) -> JSONObject:
    """One request run by this PC's worker, as a process of its own."""
    req = request(w, op, payload)
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        req["cache"] = str(cache)
    env = child_env()
    try:
        proc = subprocess.Popen(
            [w.python, w.script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cache or Path(w.script).parent),
            env=env,
            creationflags=CREATION_FLAGS,
        )
    except OSError as e:
        raise WorkerError(f"the worker could not be started: {e}") from e
    _lower(proc.pid)
    out, tail = bytearray(), cast(list[str], [])
    threads = [
        threading.Thread(target=_feed, args=(proc.stdin, json.dumps(req).encode()), daemon=True),
        threading.Thread(target=_collect, args=(proc.stdout, out), daemon=True),
        threading.Thread(target=_relay, args=(proc.stderr, progress, tail), daemon=True),
    ]
    for t in threads:
        t.start()
    deadline = time.monotonic() + limit
    while proc.poll() is None:
        if cancelled():
            proc.kill()
            proc.wait()
            raise WorkerCancelled("cancelled")
        if time.monotonic() > deadline:
            proc.kill()
            proc.wait()
            raise WorkerError(f"the worker took longer than {round(limit)} s and was stopped")
        time.sleep(0.1)
    for t in threads:
        t.join(timeout=5)
    return _answer(op, bytes(out), proc.returncode, tail)


def _answer(op: str, out: bytes, code: int, tail: list[str]) -> JSONObject:
    lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.strip().startswith("{")]
    try:
        ans = json.loads(lines[-1]) if lines else None
    except ValueError:
        ans = None
    if not isinstance(ans, dict):
        why = f" ({tail[-1]})" if tail else ""
        raise WorkerError(f"the worker stopped without an answer (exit code {code}){why}")
    if ans.get("protocol") != PROTOCOL or ans.get("op") != op:
        raise WorkerError(f"the worker's answer is not protocol {PROTOCOL} for {op}")
    if ans.get("ok") is not True:
        why = str(ans.get("error") or "the worker failed")[:500]
        if "unknown render" in why or "unknown technique" in why:
            why += f" ({OLD_SCRIPT})"
        raise WorkerError(why)
    return ans


# ---- the answers, checked --------------------------------------------------------------------------------------------


def _num(v: object) -> TypeGuard[int | float]:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _bad(op: str, what: str) -> WorkerError:
    return WorkerError(f"the worker's {op} answer is malformed: {what}")


def _word(w: object, labels: Collection[str]) -> Word:
    if not isinstance(w, dict) or not all(_num(w.get(k)) for k in ("t0", "t1", "p")):
        raise _bad("asr", "a word without its times and probability")
    k, label, m = w.get("k"), w.get("label"), w.get("m")
    if not isinstance(k, str) or not _KEY.fullmatch(k):
        raise _bad("asr", "a word that is not a key")
    if label is None and m is None and not k.startswith("#"):
        return {"t0": float(w["t0"]), "t1": float(w["t1"]), "p": float(w["p"]), "k": k, "label": None, "m": None}
    if label not in labels or k != f"#{label}" or not isinstance(m, str) or not _MASK.fullmatch(m):
        raise _bad("asr", "a listed word without its label and masked form")
    return {"t0": float(w["t0"]), "t1": float(w["t1"]), "p": float(w["p"]), "k": k, "label": label, "m": m}


_LANGUAGE = re.compile(r"[a-z]{2,3}")


def heard_languages(ans: JSONObject) -> list[tuple[str, float]]:
    """The languages of a language answer, each a code and a probability, the likeliest first."""
    raw = ans.get("languages")
    if not isinstance(raw, list):
        raise _bad("language", "no languages")
    out: list[tuple[str, float]] = []
    for x in raw[:10]:
        code, p = x if isinstance(x, list) and len(x) == 2 else (None, None)
        if not isinstance(code, str) or not _LANGUAGE.fullmatch(code) or not _num(p) or not 0 <= p <= 1.001:
            raise _bad("language", "not a language and its probability")
        out.append((code, float(p)))
    return sorted(out, key=lambda x: -x[1])


def reads(ans: JSONObject, labels: Collection[str]) -> list[Read]:
    """The reads of an asr answer, every word checked to be a key."""
    raw = ans.get("reads")
    if not isinstance(raw, list):
        raise _bad("asr", "no reads")
    out: list[Read] = []
    for r in raw:
        if not isinstance(r, dict) or not isinstance(r.get("pass"), str) or not isinstance(r.get("model"), str):
            raise _bad("asr", "a read without its pass")
        win = r.get("win")
        if not isinstance(win, list) or len(win) != 2 or not all(_num(x) for x in win):
            raise _bad("asr", "a read without its window")
        words = r.get("words")
        if not isinstance(words, list):
            raise _bad("asr", "a read without words")
        out.append(
            {
                "pass": r["pass"][:16],
                "model": r["model"][:16],
                "win": [float(win[0]), float(win[1])],
                "words": [_word(w, labels) for w in words],
            }
        )
    return out


def _donors(raw: object) -> list[DonorHit]:
    """A located item's donors: each a lag and a score from 0 to 1; anything else is left out."""
    out: list[DonorHit] = []
    for d in raw if isinstance(raw, list) else []:
        lag, score = (d.get("lag"), d.get("score")) if isinstance(d, dict) else (None, None)
        if _num(lag) and _num(score) and 0 <= score <= 1 and abs(lag) < 3600:
            out.append({"lag": round(float(lag), 3), "score": round(float(score), 3)})
    return out[:10]


def located(ans: JSONObject, ids: Collection[str]) -> dict[str, Located]:
    items = ans.get("items")
    if not isinstance(items, list):
        raise _bad("locate", "no items")
    out: dict[str, Located] = {}
    for it in items:
        if not isinstance(it, dict) or it.get("id") not in ids or not _num(it.get("t0")) or not _num(it.get("t1")):
            raise _bad("locate", "an item without its id and times")
        share, peak, shift = it.get("vocal_share"), it.get("local_peak"), it.get("onset_shift_ms")
        raw_shares = it.get("shares")
        shares: dict[object, object] = raw_shares if isinstance(raw_shares, dict) else {}
        out[str(it["id"])] = {
            "id": str(it["id"]),
            "vocal_share": float(share) if _num(share) else None,
            "shares": {str(k)[:16]: float(v) for k, v in shares.items() if _num(v)},
            "onset_found": it.get("onset_found") is True,
            "t0": float(it["t0"]),
            "t1": float(it["t1"]),
            "onset_shift_ms": int(shift) if _num(shift) else 0,
            "local_peak": float(peak) if _num(peak) else None,
            "donors": _donors(it.get("donors")),
        }
    return out


def probes(ans: JSONObject, ids: Collection[str], out_dir: Path) -> dict[str, list[ProbeOut]]:
    items = ans.get("items")
    if not isinstance(items, list):
        raise _bad("probes", "no items")
    out: dict[str, list[ProbeOut]] = {}
    for it in items:
        if not isinstance(it, dict) or it.get("id") not in ids or not isinstance(it.get("probes"), list):
            raise _bad("probes", "an item without its id and probes")
        got: list[ProbeOut] = []
        for p in it["probes"]:
            name, file = (p.get("name"), p.get("file")) if isinstance(p, dict) else (None, None)
            if not isinstance(name, str) or not isinstance(file, str) or not PROBE_NAME.fullmatch(file):
                raise _bad("probes", "a probe that is not a plain file name")
            if not (out_dir / file).is_file():
                raise _bad("probes", f"{file} was not written")
            peak = p.get("peak")
            probe: ProbeOut = {
                "name": name[:40],
                "file": file,
                "peak": float(peak) if _num(peak) else None,
                "over": p.get("over") is True,
            }
            donor_db, gain_db = p.get("donor_db"), p.get("gain_db")
            if _num(donor_db):
                probe["donor_db"] = round(float(donor_db), 2)
            if _num(gain_db):
                probe["gain_db"] = round(float(gain_db), 2)
            got.append(probe)
        out[str(it["id"])] = got
    return out


# What a worker script older than the other techniques renders. It made any other technique silently as a repeat at
# no distance, which leaves the word in place: so a render that uses one must come from a worker that says it made it.
FIRST_TECHNIQUES = ("mute", "repeat_prev", "repeat_next")


def rendered(ans: JSONObject, out: Path, asked: Collection[str] = ()) -> JSONObject:
    """The render's checks, when they all hold: the file decodes, nothing outside the edits changed, no lag, the same
    length (within 0.1 s), and every technique asked (beyond the first three) one the worker says it made."""
    v = ans.get("verify")
    if not isinstance(v, dict) or not out.is_file():
        raise _bad("render", "no checks, or no file")
    made = v.get("techniques")
    unknown = sorted(t for t in asked if t not in FIRST_TECHNIQUES and not (isinstance(made, list) and t in made))
    if unknown:
        raise WorkerError(f"the worker did not say it made {', '.join(unknown)}; {OLD_SCRIPT}")
    problems = []
    if v.get("identity") is not True:
        problems.append("audio outside the edits changed")
    if v.get("decode_ok") is not True:
        problems.append("the clean copy doesn't decode cleanly")
    if v.get("lag") != 0:
        problems.append("the clean copy is shifted in time")
    din, dout = v.get("duration_in"), v.get("duration_out")
    if not (_num(din) and _num(dout) and abs(float(din) - float(dout)) < 0.1):
        problems.append("the clean copy's length differs")
    if problems:
        raise WorkerError("the render failed its checks: " + "; ".join(problems))
    return {
        k: v[k]
        for k in ("identity", "edited_fraction", "decode_ok", "lag", "duration_in", "duration_out", "limiter")
        if k in v
    }


def ping(w: Worker) -> JSONObject:
    """The worker's own report: its Python, its packages, ffmpeg and the models it can find. With the home server
    chosen, the server's worker's (where: server, and the service's version); when it can't be reached, this PC's
    worker's, if one is set up, with a note that says so."""
    if w.server is None:
        return _ping_view(call(w, "ping", {}, timeout=PING_TIMEOUT))
    from . import remote

    try:
        out, code, tail, service, at = remote.ping(w.server)
    except remote.Unreachable as e:
        if not w.local:
            raise WorkerError(f"{e}, and this PC has no audio worker set up") from e
        got = _local(w, "ping", {}, None, PING_TIMEOUT, lambda: False, None)
        return {**_ping_view(got), "where": "pc", "note": f"{e}: this PC's worker answered instead"}
    # at: the address that answered, when Settings list more than one
    return {**_ping_view(_answer("ping", out, code, tail)), "where": "server", "service": service, "at": at}


def _ping_view(ans: JSONObject) -> JSONObject:
    raw_pk, raw_md = ans.get("packages"), ans.get("models")
    pk: dict[object, object] = raw_pk if isinstance(raw_pk, dict) else {}
    md: dict[object, object] = raw_md if isinstance(raw_md, dict) else {}
    return {
        "ok": True,
        "ready": ans.get("ready") is True,
        "worker": str(ans.get("worker") or "")[:40],
        "python": str(ans.get("python") or "")[:40],
        "packages": {str(k)[:40]: (str(v)[:40] if v else None) for k, v in pk.items()},
        "ffmpeg": ans.get("ffmpeg") is True,
        "models": {str(k)[:40]: v is True for k, v in md.items()},
        "missing": [str(x)[:80] for x in ans.get("missing") or [] if isinstance(x, str)][:20],
    }
