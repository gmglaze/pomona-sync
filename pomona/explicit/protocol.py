"""The audio worker's protocol (version 1): JSON over a subprocess, one request per run of the worker.

Pomona runs the Python the user set in Settings with the worker script (tools/explicit_worker.py), writes one request
object to its stdin and closes it, and reads one response object from the last line of its stdout. The worker writes
progress to stderr as JSON lines {"progress": "..."} (anything else there is ignored). Pomona never imports the
worker's libraries (faster-whisper, torch, Demucs): they are the worker's own.

Every request: {"protocol": 1, "op": ..., "models": <model folder>, "cache": <a working folder for this track>}.
Every response: {"protocol": 1, "op": <the same>, "ok": true, ...} or {"protocol": 1, "op": ..., "ok": false,
"error": "<why>"}.

  ping     {}                                   -> {"worker", "python", "packages": {name: version|null},
                                                    "ffmpeg": bool, "models": {name: bool}, "ready": bool,
                                                    "missing": [...]}
  asr      {"file", "language", "beam_size",    -> {"duration", "reads": [Read, ...]}
            "salt", "words": [WorkerWord],
            "passes": [{"name", "model", "win", "step", "start"} | {"name", "model", "windows": [[a, b], ...]}]}
  locate   {"file", "items": [{"id", "t0", "t1", -> {"ceiling", "items": [{"id", "vocal_share", "shares",
            "seg", "prev_end", "next_onset"}],      "onset_found", "t0", "t1", "onset_shift_ms", "local_peak"}]}
            "onset": {"search_ms", "margin_ms"}, "tail_ms"}
  probes   {"file", "out_dir", "items": [{"id",  -> {"items": [{"id", "probes": [{"name", "file", "peak",
            "seg", "ctx", "t0", "t1", "renders":     "over"}]}]}
            [{"name", "tech", "offset_ms", "D"?}]}]}
  render   {"file", "out", "edits": [{"t0",     -> {"out", "verify": {"identity", "edited_fraction",
            "t1", "tech", "D"?, "seg"}]}            "decode_ok", "lag", "duration_in", "duration_out", "limiter"}}

A Read is one window of one pass: {"pass", "model", "win": [a, b], "words": [Word, ...]}. A Word is
{"t0", "t1", "p", "k", "label", "m"}: its times and probability, its key (policy.token_key: "#<label>" for a listed
word, a salted hash for any other), and for a listed word its label and masked form. Never the word itself."""

from typing import Literal, NotRequired, TypedDict

PROTOCOL = 1
OPS = ("ping", "asr", "locate", "probes", "render")
Op = Literal["ping", "asr", "locate", "probes", "render"]


class Word(TypedDict):
    t0: float
    t1: float
    p: float
    k: str
    label: str | None
    m: str | None


# One window of one ASR pass. "pass" is the pass's name (base0, base8, small): a Python keyword, hence this spelling.
Read = TypedDict("Read", {"pass": str, "model": str, "win": list[float], "words": list[Word]})


class FullPass(TypedDict):
    name: str
    model: str
    win: float
    step: float
    start: float


class WindowPass(TypedDict):
    name: str
    model: str
    windows: list[list[float]]


class LocateItem(TypedDict):
    id: str
    t0: float
    t1: float
    seg: list[float]
    prev_end: float | None
    next_onset: float | None


class Located(TypedDict):
    id: str
    vocal_share: float | None
    shares: dict[str, float]
    onset_found: bool
    t0: float
    t1: float
    onset_shift_ms: int
    local_peak: float | None


class Render(TypedDict):
    name: str
    tech: Literal["original", "winchk", "mute", "repeat_prev", "repeat_next"]
    offset_ms: int
    D: NotRequired[float]


class ProbeItem(TypedDict):
    id: str
    seg: list[float]
    ctx: list[float]
    t0: float
    t1: float
    renders: list[Render]


class ProbeOut(TypedDict):
    name: str
    file: str
    peak: float | None
    over: bool


class Edit(TypedDict):
    t0: float
    t1: float
    tech: Literal["mute", "repeat_prev", "repeat_next"]
    seg: list[float]
    D: NotRequired[float]
