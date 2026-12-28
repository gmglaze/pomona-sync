"""Pomona's explicit-content audio worker: the heavy stages of the explicit pipeline (pomona/explicit), run in a Python
of its own so Pomona never loads torch, faster-whisper or Demucs.

  language    what language is sung: faster-whisper's detection (small model) on up to three stretches of the track
  S3 asr      faster-whisper over windows of the track (full passes, or given windows), every word as a key
  S6 locate   Demucs stems around each word: its vocal share, and its start refined to where the hiss begins; and,
              when asked, the donors for a splice: where the music around the word recurs elsewhere in the track
  S7 probes   short excerpts to listen to: the original, the full mix silenced (WINCHK), and each technique (TECHS):
              the vocal muted, replaced by the one before or after it (repeat_prev, repeat_next) or by a donor from
              elsewhere in the song, reversed, low-passed (muffle) or turned down (duck), or the whole mix reversed;
              a replacement is level-matched and held under the original's own local peak; LAME q2
  S8 render   the whole clean copy: only the edits spliced into the original decode, every sample outside them
              checked identical, a limiter only where an edit would pass the source's ceiling, LAME 320k, and the
              decode, lag and length checked

Every technique works on the envelope [t0 - XF, t1 + XF] and ramps in only in those margins (equal power), so the
treatment is at full strength on every sample of [t0, t1]. A vocal technique is a delta on the original decode,
y = x + w * (patch - vocal), so the drums, bass and the rest are never re-summed from stems. numpy is all the edits
use: no scipy, librosa or torchaudio (the lock has none of them).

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

WORKER = "1.2"  # 1.2: language (28 Dec 2026); a language's elided articles left out of its words
PROTOCOL = 1
SR = 44100  # the render rate
ASR_SR = 16000
XF = 0.010  # crossfade either side of an edit, outside its window
# The techniques an edit can use. Pitch shift is left out on purpose: it is a pleasant effect that does not mask a word.
TECHS = ("mute", "repeat_prev", "repeat_next", "donor", "vocal_reverse", "muffle", "duck", "fullmix_reverse")
MATCHED = ("repeat_prev", "repeat_next", "donor")  # a patch of other singing: level-matched to the word's vocal
OPTS = {"muffle_hz": 340.0, "duck_db": -24.0, "max_gain_db": 18.0}  # the request's "technique" may change them
LOWPASS_TAPS = 2047  # muffle's filter: about 120 Hz from pass to stop band, -74 dB beyond
D_FFT, D_HOP = 4096, 512  # the donor search's frames: 93 ms long, every 11.6 ms
PROBE_LEVEL = 2  # LAME q2 for the probes: as good to the ear as q0 at 320k, in half the time (about 0.5 s a probe)
_answer_to = sys.stdout


def progress(msg):
    print(json.dumps({"progress": msg}), file=sys.stderr, flush=True)


# ---- words: the same norm, keys and patterns as pomona/explicit/policy.py ------------------------------------------

_LEET = str.maketrans({"1": "i", "0": "o", "3": "e", "@": "a", "$": "s"})
_KEEP = re.compile(r"[^\w'*]")


def norm(word):
    t = unicodedata.normalize("NFKC", word or "").casefold().replace(chr(0x2019), "'")
    if re.search(r"[a-z]", t) and re.search(r"[103@$]", t):
        t = t.translate(_LEET)
    return _KEEP.sub("", t).strip("'")


def unelide(normed, elision):
    if not elision:
        return normed
    if re.fullmatch(f"(?:{elision})", normed):
        return ""
    m = re.match(f"(?:{elision})'", normed)
    return normed[m.end() :] if m else normed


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


def encode(req, y, out, level=0):
    """LAME 320k CBR, no tags (Pomona writes the tags): q0 for a clean copy; a probe passes PROBE_LEVEL."""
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
            str(level),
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


def options(req):
    """The technique settings of a request (its "technique" object), the defaults for any it leaves out."""
    got = req.get("technique") or {}
    return {k: float(got.get(k, v)) for k, v in OPTS.items()}


def lowpass(y, hz, taps=LOWPASS_TAPS):
    """y (samples x channels) low-passed at hz: a zero-phase windowed-sinc (Blackman) filter, by FFT convolution, the
    output aligned with the input. The caller pads y with real audio, so the part it keeps never sees the edges."""
    import numpy as np

    m = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(2 * hz / SR * m) * np.blackman(taps)
    h /= h.sum()
    n = len(y) + taps - 1
    nfft = 1 << (n - 1).bit_length()
    full_conv = np.fft.irfft(np.fft.rfft(y.astype("float64"), nfft, axis=0) * np.fft.rfft(h, nfft)[:, None], nfft, 0)
    k = (taps - 1) // 2
    return full_conv[k : k + len(y)].astype(np.float32)


def _stretch(voc, s, n, what):
    """voc[s : s + n], refused when it isn't all inside the stem segment."""
    if s < 0 or s + n > len(voc):
        raise ValueError(f"the donor for {what} is outside its stem segment")
    return voc[s : s + n].copy()


def _padded(voc, s, n, pad):
    """voc[s - pad : s + n + pad], with silence for what lies outside the segment."""
    import numpy as np

    lo, hi = s - pad, s + n + pad
    got = voc[max(0, lo) : min(len(voc), hi)]
    return np.pad(got, ((max(0, -lo), max(0, hi - len(voc))), (0, 0)))


def vocal_patch(e, voc, s0, n, opts, donor=None):
    """What a vocal technique puts in place of the vocal over the envelope (n samples from s0 in the stem segment):
    silence, the vocal D seconds before or after, the donor's vocal (donor: the donor segment's vocal stem and where
    the envelope's copy starts in it), the vocal reversed, low-passed at muffle_hz, or lowered by duck_db."""
    import numpy as np

    tech = e["tech"]
    v = voc[s0 : s0 + n]
    if tech == "mute":
        return np.zeros_like(v)
    if tech in ("repeat_prev", "repeat_next"):
        k = round(float(e.get("D") or 0) * SR) * (-1 if tech == "repeat_prev" else 1)
        if k == 0:
            raise ValueError(f"{tech} needs its distance D")
        return _stretch(voc, s0 + k, n, f"{tech} at D={e.get('D')}")
    if tech == "donor":
        if donor is None:
            raise ValueError("a donor splice needs its lag and the donor's stem segment")
        dvoc, k0 = donor
        return _stretch(dvoc, k0, n, "the splice")
    if tech == "vocal_reverse":
        return v[::-1].copy()
    if tech == "muffle":
        pad = (LOWPASS_TAPS - 1) // 2
        return lowpass(_padded(voc, s0, n, pad), opts["muffle_hz"])[pad : pad + n]
    if tech == "duck":
        return (v * np.float32(10 ** (opts["duck_db"] / 20))).astype(np.float32)
    raise ValueError(f"unknown technique {tech}")


def _tuck(base, add, ceiling, att):
    """The patch-only limiter: a gain on add, smoothed, just where base + add would pass the ceiling."""
    import numpy as np

    with np.errstate(divide="ignore", invalid="ignore"):
        lim = np.where(add > 0, (ceiling - base) / add, np.where(add < 0, (-ceiling - base) / add, np.inf))
    g = np.clip(np.nan_to_num(lim.min(1), nan=1.0, posinf=1.0), 0, 1).astype(np.float32)
    na = max(1, int(att * SR))
    return np.minimum(_mean_filter(_min_filter(g, 2 * na + 1), na), g)


def splice(x, st, a, t0, t1, e, opts=None, donor=None, att=0.002):
    """One edit over [t0, t1] (e: {"tech", "D"?, "lag"?}; st: the stems of the segment starting at a seconds; donor,
    for a donor splice: (the donor segment's stems, the time that segment starts)). A vocal technique is a delta
    splice, x + w * (patch - vocal): the vocal replaced by vocal_patch's patch; a patch of other singing (MATCHED) is
    level-matched to the word's vocal by RMS, raised at most max_gain_db. fullmix_reverse crossfades the whole mix into
    its own reverse. Either way the new part then runs through a patch-only limiter that tucks it just where it would
    push the mix past the original's own local peak. Returns (y, (e0, e1), info)."""
    import numpy as np

    opts = {**OPTS, **(opts or {})}
    tech = e["tech"]
    if tech not in TECHS:
        raise ValueError(f"unknown technique {tech}")
    xf, e0, e1 = _bounds(t0, t1)
    n = e1 - e0
    w = _env(xf, n)[:, None]
    seg = x[e0:e1]
    info = {}
    if tech == "fullmix_reverse":
        base, add = seg * (1 - w), w * seg[::-1]
    else:
        s0 = e0 - round(a * SR)
        voc = st["vocals"]
        if s0 < 0 or s0 + n > len(voc):
            raise ValueError("the edit is outside its stem segment")
        v = voc[s0 : s0 + n]
        src = None
        if tech == "donor":
            if donor is None or e.get("lag") is None:
                raise ValueError("a donor splice needs its lag and the donor's stem segment")
            src = (donor[0]["vocals"], e0 + round(float(e["lag"]) * SR) - round(donor[1] * SR))
        patch = vocal_patch(e, voc, s0, n, opts, src)
        if tech in MATCHED:
            level = _rms(patch) / _rms(v)
            g0 = min(1 / level, 10 ** (opts["max_gain_db"] / 20))
            patch = patch * np.float32(g0)
            info = {
                "donor_db": round(20 * float(np.log10(level)), 2) + 0.0,
                "gain_db": round(20 * float(np.log10(g0)), 2) + 0.0,
            }
        base, add = seg - w * v, w * patch
    ceiling = float(np.abs(seg).max())
    gs = _tuck(base, add, ceiling, att)
    y = x.copy()
    y[e0:e1] = base + gs[:, None] * add
    info |= {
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


# ---- donors: where the music around a word recurs ------------------------------------------------------------------


def donor_features(x):
    """Per-frame features of the whole mix (mono), every D_HOP samples, frame k centred on sample k * D_HOP: a
    chroma (12 pitch classes, 65 Hz to 4.2 kHz) for the harmony and the spectral shape in 16 log-spaced bands (60 Hz
    to 11 kHz, the frame's mean level taken off) for the timbre and the beat, each scaled to its largest value, as the
    owner's donor finder did with librosa; then the track's own average taken off, so that a match is music that
    recurs, not merely music in the same key (on noise the best match scores about 0.1, a repeated section about
    0.98). A frame 60 dB under the loudest is silence: all zeros."""
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view

    mono = np.pad(x.mean(1).astype(np.float32), (D_FFT // 2, D_FFT // 2))
    frames = sliding_window_view(mono, D_FFT)[::D_HOP]
    freqs = np.fft.rfftfreq(D_FFT, 1 / SR)
    sel = np.flatnonzero((freqs >= 65) & (freqs <= 4200))
    chroma = np.zeros((len(freqs), 12), np.float32)
    chroma[sel, (np.round(12 * np.log2(freqs[sel] / 440.0)) % 12).astype(int)] = 1
    band = np.digitize(freqs, np.geomspace(60, 11000, 17)) - 1
    inside = np.flatnonzero((band >= 0) & (band < 16))
    bands = np.zeros((len(freqs), 16), np.float32)
    bands[inside, band[inside]] = 1
    win = np.hanning(D_FFT).astype(np.float32)
    feats, power = [], []
    for i in range(0, len(frames), 256):
        p = np.abs(np.fft.rfft(frames[i : i + 256] * win, axis=1)) ** 2
        ch = p @ chroma
        ch /= ch.max(1, keepdims=True) + 1e-20
        bd = 10 * np.log10(p @ bands + 1e-20)
        bd -= bd.mean(1, keepdims=True)
        bd /= np.abs(bd).max(1, keepdims=True) + 1e-12
        feats.append(np.hstack([ch, bd]))
        power.append(p.sum(1))
    out = np.vstack(feats).astype(np.float32)
    pw = np.concatenate(power)
    live = pw >= pw.max() * 1e-6
    if live.any():
        out -= out[live].mean(0)
    out[~live] = 0
    return out


def find_donors(feat, t0, t1, duration, opt, avoid):
    """Donors for the window [t0, t1], best first: the lags (seconds, negative is earlier) at which the music from
    context_s before the window to context_s after it recurs most closely (cosine similarity of the features over the
    whole stretch, so harmony, timbre and the place in the bar all count), at least min_lag_s away, inside the track,
    and with the donor's window clear of every avoid interval (the listed words, the other edits) by margin_s. At most
    count, each a different recurrence, none under min_score."""
    import numpy as np

    fps = SR / D_HOP
    ctx = float(opt.get("context_s", 1.0))
    f0 = max(0, round((t0 - ctx) * fps))
    f1 = min(len(feat), round((t1 + ctx) * fps) + 1)
    target = feat[f0:f1].astype("float64")
    width = len(target)
    tn = float(np.sqrt((target**2).sum()))
    if width < 2 or len(feat) < width or tn == 0:
        return []
    num = sum(np.correlate(feat[:, d].astype("float64"), target[:, d], "valid") for d in range(feat.shape[1]))
    energy = np.concatenate([[0.0], np.cumsum((feat.astype("float64") ** 2).sum(1))])
    score = num / (np.sqrt(np.maximum(energy[width:] - energy[:-width], 0)) * tn + 1e-9)
    min_lag, margin = float(opt.get("min_lag_s", 2.0)), float(opt.get("margin_s", 0.3))
    min_score, count = float(opt.get("min_score", 0.6)), int(opt.get("count", 3))
    out = []
    for s in np.argsort(-score, kind="stable"):
        if score[s] < min_score or len(out) >= count:
            break
        lag = round(float((s - f0) / fps), 3)
        d0, d1 = t0 + lag, t1 + lag
        if abs(lag) < min_lag or d0 - XF < 0 or d1 + XF > duration:
            continue
        if any(d0 - margin < b and d1 + margin > a for a, b in avoid):
            continue
        if any(abs(lag - o["lag"]) < max(0.5, t1 - t0) for o in out):
            continue  # the same recurrence a frame or two along
        out.append({"lag": lag, "score": round(float(score[s]), 3)})
    return out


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
    elision = str(req.get("elision") or "")  # the articles the language writes onto the next word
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
                        n = unelide(norm(w.word), elision)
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


STRETCH_S = 30.0  # what whisper's language detection listens to at a time
STRETCHES = 3


def stretches(duration):
    """Up to STRETCHES stretches of STRETCH_S spread over a track: its start, middle and end for a long one."""
    if duration <= STRETCH_S:
        return [(0.0, duration)]
    n = min(STRETCHES, int(-(-duration // STRETCH_S)))
    step = (duration - STRETCH_S) / (n - 1)
    return [(round(i * step, 3), round(i * step + STRETCH_S, 3)) for i in range(n)]


def op_language(req):
    """The languages the track is likely sung in: the small model's probabilities, averaged over the stretches."""
    audio = decode(req, req["file"], ASR_SR, 1)
    model = whisper(req, "small")
    parts = stretches(len(audio) / ASR_SR)
    total = {}
    for i, (a, b) in enumerate(parts, 1):
        progress(f"language: stretch {i} of {len(parts)}")
        _, _, probs = model.detect_language(audio=audio[int(a * ASR_SR) : int(b * ASR_SR)])
        for code, p in probs:
            total[code] = total.get(code, 0.0) + float(p)
    top = sorted(total.items(), key=lambda x: -x[1])[:5]
    return {"languages": [[code, round(p / len(parts), 3)] for code, p in top]}


def cached_features(req, x):
    """donor_features of the track, kept in the request's working folder."""
    import numpy as np

    f = cache_dir(req) / f"donor_features_{len(x)}.npy"
    if f.exists():
        return np.load(f)
    feat = donor_features(x)
    np.save(f, feat)
    return feat


def op_locate(req):
    import numpy as np

    x = full(req, req["file"])
    head, tail = float(req.get("head_ms", -45)) / 1000, float(req.get("tail_ms", 70)) / 1000
    onset = req.get("onset") or {}
    search, margin = float(onset.get("search_ms", 300)) / 1000, float(onset.get("margin_ms", 20)) / 1000
    donor = req.get("donor")
    feat = cached_features(req, x) if donor else None
    avoid = [(float(a), float(b)) for a, b in (donor or {}).get("avoid", [])]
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
        if feat is not None:
            items[-1]["donors"] = find_donors(feat, t0, t1d, len(x) / SR, donor, avoid)
    return {"ceiling": round(float(np.abs(x).max()), 4), "items": items}


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3")


def donor_stems(req, x, e):
    """For a donor splice (an edit or render with "dseg", the stretch around the donor to separate): (its stems, the
    time it starts). None for any other technique."""
    if e["tech"] != "donor":
        return None
    da, db = e["dseg"]
    return stems(req, x, da, db), float(da)


def probe_audio(req, x, st, a, it, r, opts):
    """One probe's audio: (the whole track as this render makes it, its excerpt [c0, c1], the edit's info)."""
    t0, tech = it["t0"] + float(r.get("offset_ms", 0)) / 1000, r["tech"]
    if tech in ("original", "donor_source"):  # donor_source: the donor as it is, around its own place
        return x, r.get("ctx") or it["ctx"], {}
    if tech == "winchk":
        return silence(x, t0, it["t1"]), it["ctx"], {}
    if tech not in TECHS:
        raise ValueError(f"unknown render {tech}: this worker script is older than Pomona")
    y, _, info = splice(x, st, a, t0, it["t1"], r, opts, donor_stems(req, x, r))
    return y, it["ctx"], info


def op_probes(req):
    import numpy as np

    x = full(req, req["file"])
    ceiling = float(np.abs(x).max())
    opts = options(req)
    out = Path(req["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    items = []
    for it in req["items"]:
        a, b = it["seg"]
        st = stems(req, x, a, b)
        got = []
        for r in it["renders"]:
            y, (c0, c1), info = probe_audio(req, x, st, a, it, r, opts)
            name = f"{it['id']}_{r['name']}.mp3"
            if not _NAME.fullmatch(name):
                raise ValueError(f"not a plain probe name: {name}")
            seg = y[int(c0 * SR) : int(c1 * SR)]
            peak = float(np.abs(seg).max()) if len(seg) else 0.0
            encode(req, seg, out / name, PROBE_LEVEL)
            p = {"name": r["name"], "file": name, "peak": round(peak, 4), "over": peak > ceiling + 1e-6}
            got.append(p | {k: info[k] for k in ("donor_db", "gain_db") if k in info})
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


def decode_errors(req, out):
    """What ffmpeg says when it decodes the whole file (nothing: it decodes cleanly)."""
    return subprocess.run(
        [tool(req, "ffmpeg"), "-nostdin", "-v", "error", "-i", str(out), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    ).stderr.strip()


def op_render(req):
    import numpy as np

    x = full(req, req["file"])
    ceiling = float(np.abs(x).max())
    opts = options(req)
    y, regions = x, []
    for n, e in enumerate(sorted(req["edits"], key=lambda e: e["t0"]), 1):
        progress(f"render: edit {n} of {len(req['edits'])}")
        a, b = e["seg"]
        y, r, _ = splice(y, stems(req, x, a, b), a, e["t0"], e["t1"], e, opts, donor_stems(req, x, e))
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
    errors = decode_errors(req, out)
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
            "techniques": sorted({e["tech"] for e in req["edits"]}),  # what it made: Pomona checks it knew them all
        },
    }


OPS = {
    "ping": op_ping,
    "language": op_language,
    "asr": op_asr,
    "locate": op_locate,
    "probes": op_probes,
    "render": op_render,
}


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
