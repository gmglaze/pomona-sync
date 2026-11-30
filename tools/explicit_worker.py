"""Pomona's explicit-content audio worker: the heavy stages of the explicit pipeline (pomona/explicit), run in a Python
of its own so Pomona never loads torch, faster-whisper or Demucs.

  S3 asr      faster-whisper over windows of the track (full passes, or given windows), every word as a key
  S6 locate   Demucs stems around each word: its vocal share, and its start refined to where the hiss begins
  S7 probes   short excerpts to listen to: the original, the full mix silenced (WINCHK), the vocal muted, the vocal
              replaced by the one before or after it (repeat_prev, repeat_next), each patch level-matched and held
              under the original's own local peak
  S8 render   the whole clean copy: only the edits spliced into the original decode, every sample outside them
              checked identical, a limiter only where an edit would pass the source's ceiling, LAME 320k, and the
              decode, lag and length checked

The easy way: Settings, Explicit-content scan, "Set up audio scan". Pomona then makes all of it in
%LOCALAPPDATA%\\Pomona\\worker (pomona/workersetup): a Python 3.14 environment with the packages of its hash-pinned
lock, a copy of this file (refreshed when an update of Pomona changes it), and the models checked against their pins,
and fills in the settings below.

To set it up yourself instead, install it into its own 64-bit Python 3.14 (not Pomona's; two of its packages have no
Windows build for 3.15 yet), for example a virtual environment, from the same lock:

    py -V:3.14 -m venv C:\\PomonaWorker
    C:\\PomonaWorker\\Scripts\\python -m pip install --require-hashes --only-binary :all: ^
        --extra-index-url https://download.pytorch.org/whl/cpu -r pomona\\workersetup\\worker-lock.txt

with ffmpeg and ffprobe on PATH (or their folder named in Settings). The model folder holds (models.py in
pomona/workersetup pins the revision, size and SHA-256 of every file):

    faster-whisper-base\\    model.bin, config.json, tokenizer.json, vocabulary.txt (Systran/faster-whisper-base)
    faster-whisper-small\\   the same for the small model (Systran/faster-whisper-small)
    demucs\\                 an htdemucs model as *.safetensors (955717e8.safetensors, from adefossez/HTDemucs, is
                            the one tested)

Then in Pomona's Settings, Explicit-content scan: the Python (C:\\PomonaWorker\\Scripts\\python.exe), this file, and
the model folder; "Test worker" runs the ping below.

The protocol (pomona/explicit/protocol.py has every shape): Pomona runs `python explicit_worker.py`, writes one JSON
request to stdin, and reads one JSON answer from the last line of stdout. Progress goes to stderr as
{"progress": "..."} lines. Anything a library prints goes to stderr too. A word is never printed or answered as text:
only its times, probability, key (the salted hash Pomona's policy.token_key makes, or "#<label>" for a listed word)
and, for a listed word, its label and masked form. To check an install by hand:

    echo {"protocol": 1, "op": "ping", "models": "C:\\Models"} | python explicit_worker.py
"""

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

WORKER = "1.0"
PROTOCOL = 1
SR = 44100  # the render rate
ASR_SR = 16000
XF = 0.010  # crossfade either side of an edit, outside its window
_answer_to = sys.stdout


def progress(msg):
    print(json.dumps({"progress": msg}), file=sys.stderr, flush=True)


# ---- words: the same norm, keys and patterns as pomona/explicit/policy.py ------------------------------------------

_LEET = str.maketrans({"1": "i", "0": "o", "3": "e", "@": "a", "$": "s"})
_KEEP = re.compile(r"[^\w'*]")


def norm(word):
    t = unicodedata.normalize("NFKC", word or "").casefold()
    if re.search(r"[a-z]", t) and re.search(r"[103@$]", t):
        t = t.translate(_LEET)
    return _KEEP.sub("", t).strip("'")


def mask(w):
    return w[:1] + "*" * max(0, len(w) - 1) if w else ""


def token_key(normed, label, salt):
    if label:
        return "#" + label
    return hashlib.sha256(f"{salt}\x00{normed}".encode()).hexdigest()[:12]


class Words:
    """The request's wordlist: each label's plain and masked patterns, tried in order."""

    def __init__(self, spec):
        self.rules = [(w["label"], re.compile(w["plain"]), re.compile(w["masked"])) for w in spec]

    def label(self, w):
        if not w or not w[0].isalpha():
            return None
        masked = "*" in w
        for label, plain, masked_rx in self.rules:
            if (masked_rx if masked else plain).fullmatch(w):
                return label
        return None


# ---- audio in and out --------------------------------------------------------------------------------------------


def tool(req, name):
    p = req.get(name) or shutil.which(name)
    if not p:
        raise RuntimeError(f"{name} not found: put it on PATH or name it in the request")
    return p


def decode(req, path, sr, channels):
    import numpy as np

    raw = subprocess.run(
        [
            tool(req, "ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-ar",
            str(sr),
            "-ac",
            str(channels),
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    x = np.frombuffer(raw, np.float32).copy()
    return x.reshape(-1, channels) if channels > 1 else x


def cache_dir(req):
    d = Path(req.get("cache") or Path.cwd())
    d.mkdir(parents=True, exist_ok=True)
    return d


def full(req, path):
    """The track decoded to 44.1 kHz stereo float, cached in the request's working folder."""
    import numpy as np

    st = Path(path).stat()
    f = cache_dir(req) / f"full_{st.st_size}_{st.st_mtime_ns}.npy"
    if f.exists():
        return np.load(f)
    x = decode(req, path, SR, 2)
    np.save(f, x)
    return x


def encode(req, y, out):
    """LAME 320k CBR, q0, no tags (Pomona writes the tags)."""
    import numpy as np

    subprocess.run(
        [
            tool(req, "ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "f32le",
            "-ar",
            str(SR),
            "-ac",
            "2",
            "-i",
            "-",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "320k",
            "-compression_level",
            "0",
            "-id3v2_version",
            "0",
            "-write_id3v1",
            "0",
            str(out),
        ],
        input=np.ascontiguousarray(y, dtype=np.float32).tobytes(),
        capture_output=True,
        check=True,
    )


def threads(req):
    return int(req.get("threads") or max(1, (os.cpu_count() or 2) // 2))


# ---- stems -------------------------------------------------------------------------------------------------------

_demucs = {}  # the one model, loaded on first use


def demucs_model(req):
    if "model" not in _demucs:
        import torch
        from demucs.apply import BagOfModels
        from demucs.hf import load_safetensors_model

        torch.set_num_threads(threads(req))
        d = Path(req["models"]) / "demucs"
        files = sorted(d.glob("*.safetensors"), key=lambda p: (p.name != "955717e8.safetensors", p.name))
        if not files:
            raise RuntimeError(f"no Demucs model (*.safetensors) in {d}")
        _demucs["model"] = BagOfModels([load_safetensors_model(str(files[0]))])
    return _demucs["model"]


def stems(req, x, a, b):
    """The four stems of x[a:b] (seconds), cached per segment."""
    import numpy as np

    f = cache_dir(req) / f"seg_{a:.3f}_{b:.3f}.npz"
    if f.exists():
        return dict(np.load(f))
    import torch
    from demucs.apply import apply_model

    m = demucs_model(req)
    seg = torch.from_numpy(x[int(a * SR) : int(b * SR)].T.copy())
    ref = seg.mean(0)
    wav = (seg - ref.mean()) / (ref.std() + 1e-8)
    out = apply_model(m, wav[None], device="cpu", progress=False, split=True, overlap=0.25, shifts=0)[0]
    out = out * ref.std() + ref.mean()
    st = {n: s.numpy().T.astype(np.float32) for n, s in zip(m.sources, out, strict=True)}
    np.savez(f, **st)
    return st


def shares(st, a, t0, t1):
    i, j = max(0, int((t0 - a) * SR)), int((t1 - a) * SR)
    e = {n: float((v[i:j].astype("float64") ** 2).mean()) if j > i else 0.0 for n, v in st.items()}
    tot = sum(e.values()) or 1e-12
    return {n: round(q / tot, 3) for n, q in e.items()}


# ---- edits (as the Nov 2026 tools did them, now with arguments instead of fixed paths) -------------------------


def _min_filter(g, size):
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view

    pad = size // 2
    return sliding_window_view(np.pad(g, (pad, size - 1 - pad), mode="edge"), size).min(axis=1)


def _mean_filter(g, size):
    import numpy as np

    pad = size // 2
    c = np.cumsum(np.concatenate([[0.0], np.pad(g.astype("float64"), (pad, size - 1 - pad), mode="edge")]))
    return ((c[size:] - c[:-size]) / size).astype(np.float32)


def _env(n_xf, length):
    import numpy as np

    w = np.ones(length, np.float32)
    r = np.linspace(0, np.pi / 2, n_xf, dtype=np.float32)
    w[:n_xf] = np.sin(r) ** 2
    w[-n_xf:] = np.cos(r) ** 2
    return w


def _rms(y):
    import numpy as np

    return float(np.sqrt((y.astype("float64") ** 2).mean()) + 1e-12)


def _bounds(t0, t1):
    xf = int(XF * SR)
    return xf, round(t0 * SR) - xf, round(t1 * SR) + xf


def silence(x, t0, t1):
    """WINCHK: the whole mix silenced over the window (crossfades outside it)."""
    xf, e0, e1 = _bounds(t0, t1)
    y = x.copy()
    y[e0:e1] = x[e0:e1] * (1 - _env(xf, e1 - e0))[:, None]
    return y


def splice(x, st, a, t0, t1, tech, d=0.0, att=0.002):
    """The vocal stem replaced over [t0, t1] (a delta splice: x += w * (patch - vocal)): by silence (mute), or by the
    vocal d seconds before (repeat_prev) or after (repeat_next), level-matched and run through a patch-only limiter
    that tucks it just where it would push the mix past the original's own local peak."""
    import numpy as np

    voc = st["vocals"]
    xf, e0, e1 = _bounds(t0, t1)
    n = e1 - e0
    s0 = e0 - round(a * SR)
    v = voc[s0 : s0 + n]
    w = _env(xf, n)[:, None]
    y = x.copy()
    if tech == "mute":
        y[e0:e1] = x[e0:e1] - w * v
        return y, (e0, e1), {}
    sign = -1 if tech == "repeat_prev" else 1
    k = round(d * SR)
    if s0 + sign * k < 0 or s0 + sign * k + n > len(voc):
        raise ValueError(f"the donor for {tech} at D={d} is outside the stem segment")
    patch = voc[s0 + sign * k : s0 + sign * k + n].copy()
    g0 = _rms(v) / _rms(patch)
    patch *= g0
    base, add = x[e0:e1] - w * v, w * patch
    ceiling = float(np.abs(x[e0:e1]).max())
    with np.errstate(divide="ignore", invalid="ignore"):
        lim = np.where(add > 0, (ceiling - base) / add, np.where(add < 0, (-ceiling - base) / add, np.inf))
    g = np.clip(np.nan_to_num(lim.min(1), nan=1.0, posinf=1.0), 0, 1).astype(np.float32)
    na = max(1, int(att * SR))
    gs = np.minimum(_mean_filter(_min_filter(g, 2 * na + 1), na), g)
    y[e0:e1] = base + gs[:, None] * add
    info = {
        "gain_db": round(20 * float(np.log10(g0)), 2),
        "tucked_pct": round(100 * float((gs < 0.99).mean()), 1),
        "peak": round(float(np.abs(y[e0:e1]).max()), 4),
        "local_ceiling": round(ceiling, 4),
    }
    return y, (e0, e1), info


def limit_regions(y, regions, ceiling):
    """A limiter inside the edited regions only, and only where they pass the source's own ceiling."""
    import numpy as np

    out = []
    for e0, e1 in regions:
        pk = float(np.abs(y[e0:e1]).max())
        if pk <= ceiling:
            continue
        seg = y[e0:e1]
        g = np.minimum(1.0, ceiling / np.maximum(np.abs(seg).max(1), 1e-9)).astype(np.float32)
        a, r = int(0.001 * SR), int(0.010 * SR)
        gs = np.minimum(_mean_filter(_min_filter(g, 2 * a + 1), a), g)
        gs = np.minimum(gs, _mean_filter(_min_filter(gs, 2 * r + 1), r))
        y[e0:e1] = seg * gs[:, None]
        out.append({"region": [round(e0 / SR, 3), round(e1 / SR, 3)], "peak_in": round(pk, 4)})
        out[-1]["max_reduction_db"] = round(20 * float(np.log10(max(float(gs.min()), 1e-6))), 2)
    return out


def refine_onset(voc, sr, t, lo, search, rise_db=8.0):
    """Where the word that the ASR starts at t really begins: the start of the unvoiced hiss (4-10 kHz at least
    rise_db over the floor before it, 150-1200 Hz voicing low) running into it, searched back up to search seconds
    and never past lo (the previous word's end). Times in seconds from the start of voc. None when there is no clear
    fricative onset (the hiss runs to the search limit, or there is none)."""
    import numpy as np

    n, hop = int(0.020 * sr), int(0.005 * sr)
    a = max(0, int((t - search - 0.15) * sr))
    b = min(len(voc), int((t + 0.06) * sr))
    if b - a < 6 * n:
        return None
    seg = voc[a:b].astype("float64")
    idx = np.arange(0, len(seg) - n, hop)
    frames = np.stack([seg[i : i + n] for i in idx]) * np.hanning(n)
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    f = np.fft.rfftfreq(n, 1 / sr)
    hf = 10 * np.log10(spec[:, (f >= 4000) & (f <= 10000)].sum(1) + 1e-12)
    lf = 10 * np.log10(spec[:, (f >= 150) & (f <= 1200)].sum(1) + 1e-12)
    times = (a + idx + n // 2) / sr  # frame centres
    bound = max(lo, t - search)
    before = times < bound
    floor = float(np.percentile(hf[before], 20)) if before.sum() >= 3 else float(np.percentile(hf, 10))
    voiced = lf > lf.max() - 15
    hiss = (hf >= floor + rise_db) & ~voiced
    k = int(np.argmin(np.abs(times - t)))
    while k > 0 and voiced[k] and times[k] > t - 0.10:  # the ASR start can be late, inside the vowel
        k -= 1
    if not hiss[k]:
        return None
    while k > 0 and times[k - 1] >= bound and hiss[k - 1]:
        k -= 1
    if k == 0 or times[k - 1] < bound:
        return None  # the hiss runs on past the search: no clear start
    return float(times[k])


# ---- the ops -----------------------------------------------------------------------------------------------------


def op_ping(req):
    pk = {}
    for name in ("numpy", "faster-whisper", "ctranslate2", "torch", "demucs"):
        try:
            pk[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pk[name] = None
    ff = all(req.get(t) or shutil.which(t) for t in ("ffmpeg", "ffprobe"))
    m = Path(req.get("models") or ".")
    md = {
        "faster-whisper-base": (m / "faster-whisper-base" / "model.bin").is_file(),
        "faster-whisper-small": (m / "faster-whisper-small" / "model.bin").is_file(),
        "demucs": any((m / "demucs").glob("*.safetensors")),
    }
    missing = [f"package {n}" for n, v in pk.items() if v is None] + ([] if ff else ["ffmpeg and ffprobe"])
    missing += [f"model {n}" for n, ok in md.items() if not ok]
    py = platform.python_version()
    return {
        "worker": WORKER,
        "python": py,
        "packages": pk,
        "ffmpeg": ff,
        "models": md,
        "ready": not missing,
        "missing": missing,
    }


_whisper = {}


def whisper(req, name):
    if name not in _whisper:
        from faster_whisper import WhisperModel

        d = Path(req["models"]) / f"faster-whisper-{name}"
        if not (d / "model.bin").is_file():
            raise RuntimeError(f"no faster-whisper model in {d}")
        _whisper[name] = WhisperModel(str(d), device="cpu", compute_type="int8", cpu_threads=threads(req))
    return _whisper[name]


def _windows(p, duration):
    if "windows" in p:
        return [[float(a), min(float(b), duration)] for a, b in p["windows"]]
    out, s = [], float(p.get("start", 0))
    while s < duration:
        out.append([round(s, 3), round(min(duration, s + float(p["win"])), 3)])
        s += float(p["step"])
    return out


def op_asr(req):
    audio = decode(req, req["file"], ASR_SR, 1)
    duration = len(audio) / ASR_SR
    words, salt = Words(req["words"]), str(req["salt"])
    reads = []
    for p in req["passes"]:
        model = whisper(req, p["model"])
        wins = _windows(p, duration)
        for i, (a, b) in enumerate(wins, 1):
            progress(f"{p['name']}: window {i} of {len(wins)}")
            seg = audio[int(a * ASR_SR) : int(b * ASR_SR)]
            got = []
            if len(seg) >= ASR_SR // 10:
                segs, _ = model.transcribe(
                    seg,
                    language=req.get("language") or "en",
                    word_timestamps=True,
                    beam_size=int(req.get("beam_size") or 5),
                    condition_on_previous_text=False,
                )
                for s in segs:
                    for w in s.words or []:
                        n = norm(w.word)
                        if not n:
                            continue
                        label = words.label(n)
                        got.append(
                            {
                                "t0": round(a + w.start, 3),
                                "t1": round(a + w.end, 3),
                                "p": round(float(w.probability), 3),
                                "k": token_key(n, label, salt),
                                "label": label,
                                "m": mask(n) if label else None,
                            }
                        )
            reads.append({"pass": p["name"], "model": p["model"], "win": [a, b], "words": got})
    return {"duration": round(duration, 3), "reads": reads}


def op_locate(req):
    import numpy as np

    x = full(req, req["file"])
    head, tail = float(req.get("head_ms", -45)) / 1000, float(req.get("tail_ms", 70)) / 1000
    onset = req.get("onset") or {}
    search, margin = float(onset.get("search_ms", 300)) / 1000, float(onset.get("margin_ms", 20)) / 1000
    items = []
    for n, it in enumerate(req["items"], 1):
        progress(f"locate: word {n} of {len(req['items'])}")
        a, b = it["seg"]
        st = stems(req, x, a, b)
        t0d = max(a, it["t0"] + head)
        t1d = it["t1"] + tail
        if it.get("next_onset") and it["next_onset"] < t1d:
            t1d = max(it["t1"], it["next_onset"] - 0.005)
        found, t0 = False, t0d
        if it.get("refine", True):
            lo = (it.get("prev_end") or a) - a
            on = refine_onset(st["vocals"].mean(1), SR, it["t0"] - a, lo, search)
            if on is not None:
                t0, found = max(a, a + on - margin), True
        sh = shares(st, a, t0, t1d)
        i0, i1 = max(0, int((t0 - 0.2) * SR)), int((t1d + 0.2) * SR)
        items.append(
            {
                "id": it["id"],
                "vocal_share": sh.get("vocals"),
                "shares": sh,
                "onset_found": found,
                "t0": round(t0, 3),
                "t1": round(t1d, 3),
                "onset_shift_ms": round((t0 - t0d) * 1000),
                "local_peak": round(float(np.abs(x[i0:i1]).max()), 4) if i1 > i0 else None,
            }
        )
    return {"ceiling": round(float(np.abs(x).max()), 4), "items": items}


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3")


def op_probes(req):
    import numpy as np

    x = full(req, req["file"])
    ceiling = float(np.abs(x).max())
    out = Path(req["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    items = []
    for it in req["items"]:
        a, b = it["seg"]
        st = stems(req, x, a, b)
        c0, c1 = it["ctx"]
        got = []
        for r in it["renders"]:
            t0, tech = it["t0"] + float(r.get("offset_ms", 0)) / 1000, r["tech"]
            if tech == "original":
                y = x
            elif tech == "winchk":
                y = silence(x, t0, it["t1"])
            elif tech in ("mute", "repeat_prev", "repeat_next"):
                y, _, _ = splice(x, st, a, t0, it["t1"], tech, float(r.get("D") or 0))
            else:
                raise ValueError(f"unknown render {tech}")
            name = f"{it['id']}_{r['name']}.mp3"
            if not _NAME.fullmatch(name):
                raise ValueError(f"not a plain probe name: {name}")
            seg = y[int(c0 * SR) : int(c1 * SR)]
            peak = float(np.abs(seg).max()) if len(seg) else 0.0
            encode(req, seg, out / name)
            got.append({"name": r["name"], "file": name, "peak": round(peak, 4), "over": peak > ceiling + 1e-6})
        progress(f"probes: {it['id']} done")
        items.append({"id": it["id"], "probes": got})
    return {"items": items}


def _lag(y, z):
    import numpy as np

    n = min(len(y), len(z))
    a, b = (30 * SR, 60 * SR) if n > 62 * SR else (0, n - 2)
    if b - a < SR // 10:
        return 0
    corr = {}
    for lag in (-2, -1, 0, 1, 2):
        lo, hi = a + max(0, -lag), b - max(0, lag)
        corr[lag] = float(np.corrcoef(y[lo:hi, 0], z[lo + lag : hi + lag, 0])[0, 1])
    return max(corr, key=lambda k: corr[k])


def op_render(req):
    import numpy as np

    x = full(req, req["file"])
    ceiling = float(np.abs(x).max())
    y, regions = x, []
    for n, e in enumerate(sorted(req["edits"], key=lambda e: e["t0"]), 1):
        progress(f"render: edit {n} of {len(req['edits'])}")
        a, b = e["seg"]
        y, r, _ = splice(y, stems(req, x, a, b), a, e["t0"], e["t1"], e["tech"], float(e.get("D") or 0))
        regions.append(r)
    y = y.copy()
    limiter = limit_regions(y, regions, ceiling)
    keep = np.ones(len(x), bool)
    for e0, e1 in regions:
        keep[e0:e1] = False
    identity = len(y) == len(x) and bool(np.array_equal(y[keep], x[keep]))
    out = Path(req["out"])
    out.parent.mkdir(parents=True, exist_ok=True)
    encode(req, y, out)
    errors = subprocess.run(
        [tool(req, "ffmpeg"), "-nostdin", "-v", "error", "-i", str(out), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    ).stderr.strip()
    z = decode(req, out, SR, 2)
    return {
        "out": str(out),
        "regions": [[round(e0 / SR, 3), round(e1 / SR, 3)] for e0, e1 in regions],
        "verify": {
            "identity": identity,
            "edited_fraction": round(float((~keep).mean()), 6),
            "decode_ok": not errors,
            "lag": _lag(y, z),
            "duration_in": round(len(x) / SR, 3),
            "duration_out": round(len(z) / SR, 3),
            "limiter": limiter,
        },
    }


OPS = {"ping": op_ping, "asr": op_asr, "locate": op_locate, "probes": op_probes, "render": op_render}


def answer(obj):
    _answer_to.write(json.dumps(obj) + "\n")
    _answer_to.flush()


def main():
    sys.stdout = sys.stderr  # whatever a library prints goes to stderr, never into the answer
    op = None
    try:
        req = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        op = req.get("op") if isinstance(req, dict) else None
        if not isinstance(req, dict) or req.get("protocol") != PROTOCOL or op not in OPS:
            raise ValueError(f"not a protocol {PROTOCOL} request for one of {', '.join(OPS)}")
        answer({"protocol": PROTOCOL, "op": op, "ok": True, **OPS[op](req)})
    except Exception as e:  # noqa: BLE001 - the answer says what failed; Pomona shows it
        answer({"protocol": PROTOCOL, "op": op, "ok": False, "error": f"{type(e).__name__}: {e}"[:500]})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
