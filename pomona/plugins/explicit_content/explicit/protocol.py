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
  language {"file"}                             -> {"languages": [[code, probability], ...]}, the likeliest first
                                                   (worker 1.2; an older one is not asked)
  asr      {"file", "language", "beam_size",    -> {"duration", "reads": [Read, ...]}
            "salt", "words": [WorkerWord],
            "passes": [{"name", "model", "win", "step", "start"} | {"name", "model", "windows": [[a, b], ...]}],
            "elision"?: <the language's elided articles>}
  locate   {"file", "items": [{"id", "t0", "t1", -> {"ceiling", "items": [{"id", "vocal_share", "shares",
            "seg", "prev_end", "next_onset"}],      "onset_found", "t0", "t1", "onset_shift_ms", "local_peak",
            "onset": {"search_ms", "margin_ms"},     "donors"?: [{"lag", "score"}]}]}
            "tail_ms", "donor"?: DonorSearch}
  probes   {"file", "out_dir", "technique",     -> {"items": [{"id", "probes": [{"name", "file", "peak",
            "items": [{"id", "seg", "ctx", "t0",     "over", "donor_db"?, "gain_db"?}]}]}
            "t1", "renders": [Render]}]}
  render   {"file", "out", "technique",         -> {"out", "verify": {"identity", "edited_fraction",
            "edits": [Edit]}                        "decode_ok", "lag", "duration_in", "duration_out", "limiter",
                                                    "techniques"}}

A Read is one window of one pass: {"pass", "model", "win": [a, b], "words": [Word, ...]}. A Word is
{"t0", "t1", "p", "k", "label", "m"}: its times and probability, its key (policy.token_key: "#<label>" for a listed
word, a salted hash for any other), and for a listed word its label and masked form. Never the word itself.

The techniques (policy.py says what each does) and what a render or an edit carries for them: repeat_prev and
repeat_next their distance D (seconds, onset to onset), donor its lag (seconds from the word's window to the donor's,
negative for earlier) and dseg (the stretch around the donor to separate into stems). "technique" holds the settings
(policy.Policy.technique_settings): muffle_hz, duck_db and max_gain_db. A replacement's probe says how loud its
source was against the word's vocal (donor_db) and the gain that matched it (gain_db, at most max_gain_db); Pomona
drops a technique whose source is quieter than -max_gain_db: there is nothing sung there. Two more probe renders
show where an edit sits and what a donor is: winchk (the whole mix silenced over the window) and donor_source (the
original around the donor, its excerpt given as ctx).

A worker script older than these techniques answers a probes request for one with "unknown render", but would render
one as a repeat at no distance (the word left in place): so a render's verify lists the techniques it made
("techniques"), and worker.rendered refuses a render that used one the worker did not list. Pomona's own copy of the
script is refreshed before each run (the plugin's workersetup/script.py)."""

from typing import Literal, NotRequired, TypedDict

PROTOCOL = 1
OPS = ("ping", "language", "asr", "locate", "probes", "render")
Op = Literal["ping", "language", "asr", "locate", "probes", "render"]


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


class DonorSearch(TypedDict):
    """What locate is asked for a donor splice (policy's donor settings), and where no donor may be: every listed
    word heard and every candidate's window, track-wide."""

    avoid: list[list[float]]
    min_lag_s: float
    context_s: float
    min_score: float
    margin_s: float
    count: int


class DonorHit(TypedDict):
    lag: float  # seconds from the word's window to the donor's (negative: earlier)
    score: float  # how closely the music around the window recurs there, 0 to 1


class Located(TypedDict):
    id: str
    vocal_share: float | None
    shares: dict[str, float]
    onset_found: bool
    t0: float
    t1: float
    onset_shift_ms: int
    local_peak: float | None
    donors: list[DonorHit]


Tech = Literal["mute", "repeat_prev", "repeat_next", "donor", "vocal_reverse", "muffle", "duck", "fullmix_reverse"]


class Render(TypedDict):
    name: str
    tech: Tech | Literal["original", "winchk", "donor_source"]
    offset_ms: int
    D: NotRequired[float]
    lag: NotRequired[float]
    dseg: NotRequired[list[float]]
    ctx: NotRequired[list[float]]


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
    donor_db: NotRequired[float]
    gain_db: NotRequired[float]


class Edit(TypedDict):
    t0: float
    t1: float
    tech: Tech
    seg: list[float]
    D: NotRequired[float]
    lag: NotRequired[float]
    dseg: NotRequired[list[float]]
