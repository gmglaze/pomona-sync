"""Tempo (BPM) detection, in pure Python on decoded PCM: no numpy, which Pomona doesn't ship.

A song is decoded to 16-bit mono PCM at 8 kHz by the ffmpeg Pomona already finds (a WAV file is read directly), and
only its first ANALYSE_SECONDS are used. Then:

  1. an onset envelope, 100 frames a second: the energy in each frame of two bands (below about 200 Hz, where kicks
     are, and the rest, where snares, claps and hats are), compressed with a log, and how much each rises from the
     frame before (a rise is an onset; a fall is not), the two bands added, their local average (half a second each
     side) taken off so a loud passage doesn't count as a beat, and smoothed over three frames;
  2. the envelope's autocorrelation, at every lag up to four beats at lo;
  3. each tempo from lo to hi, in steps of 0.05 BPM, scored by a comb: the mean of the autocorrelation one, two,
     three and four beats away, each read on the parabola through the three nearest lags (so a beat between two
     frames counts where it is), then the best refined to a hundredth of a step;
  4. the half / double question. A pattern at 170 lines up at 85 too (every other beat), and one at 85 with eighth
     notes lines up at 170: the two score about the same. When the best tempo's half or double scores within NEAR of
     it, the one nearest the hint wins, else the one nearest PREFERRED (120) on a log scale, which picks 85 over 170
     and 128 over 64. A range (lo, hi) that holds only one of them settles it as well: plugins that know their music
     pass one, or a hint (a hint of 128 for a gym release, say). With a hint, a half or double that scores within
     HINTED_NEAR of the best and lies within HINT_SPAN of the hint is chosen too: the hint is the plugin's word for
     the music, and a strong half-time pulse can score a little above the beat (3 Dec 2026: a gym track read
     at 65.9, its double 131.9 scoring 0.9 of that, just short of NEAR, with a hint of 125.5). The span keeps a
     track whose hint sits between two usual tempos (a gym program's slow strength track is often half-time)
     where it read: on 130 tracks of one tagged gym program, 7 read at half their tag were fixed and 1 tagged
     half-time was doubled; without the span, 3 were.

The confidence (0 to 1) is how far the best score stands above the median score, halved when a half or double tempo
scored as well and no hint settled which. Silence or noise without a beat scores about 0; fill_missing fills a BPM
from MIN_CONFIDENCE up.

Accuracy on the test patterns (tests/test_tempo.py, 30 seconds each, clean and with noise): clicks, rock (kick,
snare, eighth-note hats), four-on-the-floor and swung patterns at 64, 85, 97, 100, 126.5, 128, 140, 170 and 174 BPM
all come out within 0.1 BPM. The octave: 85 and 64 patterns read 85 and 64 on their own; 128 and 140 read 128 and
140 (their halves score as well, so the confidence is about 0.5); 170 reads 85 on its own and 170 with a hint of 170
or a range from 100 up. A pattern whose hats play at one tempo and whose kick and snare at half of it (a half-time
feel) reads the half."""

import array
import logging
import math
import operator
import shutil
import subprocess
import sys
import wave
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

log = logging.getLogger(__name__)

RATE = 8000  # what ffmpeg decodes to: enough for kicks, snares and hats
# Pomona has no console, so on Windows each ffmpeg would open a console window of its own: one per song (1 Dec 2026)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FRAMES = 100  # onset envelope frames a second
ANALYSE_SECONDS = 120.0
LOW_HZ = 200.0  # the low band's edge
PREFERRED = 120.0  # between two tempos that fit as well, the one nearer this (log scale) wins
NEAR = 0.9  # a tempo within this fraction of the best score fits "as well"
HINTED_NEAR = 0.7  # with a hint: a half or double within this fraction of the best score, and
HINT_SPAN = 0.1  # within this of the hint (on a log scale: about 10%), is chosen
STEP = 0.05  # BPM between tempos scored
RELATIVES = (0.5, 2.0)  # the octave question: half and double tempo
MIN_CONFIDENCE = 0.25  # below this, fill_missing leaves the BPM empty
DECODE_TIMEOUT = 120.0


def detect_bpm(
    path: str | Path,
    lo: float = 60.0,
    hi: float = 200.0,
    hint: float | None = None,
    ffmpeg: str | None = None,
    seconds: float = ANALYSE_SECONDS,
) -> tuple[float, float]:
    """(BPM to 0.1, confidence 0 to 1) of an audio file; (0.0, 0.0) for one with no beat (silence, a drone).
    lo, hi: the tempo range to look in; hint: the tempo expected, which settles a half / double question (any
    tempo: one outside the range is taken to the range by halving or doubling). ffmpeg: its full path (None: the one
    on PATH); a .wav file needs none. Raises ValueError for a bad range, OSError when the file can't be decoded."""
    samples, rate = decode(path, ffmpeg, seconds)
    return bpm_of_samples(samples, rate, lo, hi, hint)


def bpm_of_samples(
    samples: Sequence[int], rate: int, lo: float = 60.0, hi: float = 200.0, hint: float | None = None
) -> tuple[float, float]:
    """detect_bpm on 16-bit mono PCM already decoded (samples at rate Hz)."""
    _check_range(lo, hi, hint)
    env = envelope(samples, rate)
    return bpm_of_envelope(env, FRAMES, lo, hi, hint)


def _check_range(lo: float, hi: float, hint: float | None) -> None:
    if not (isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and 20 <= lo < hi <= 400):
        raise ValueError(f"a tempo range must be 20 to 400 BPM, lo below hi, not {lo!r} to {hi!r}")
    if hi < lo * 1.25:
        raise ValueError("a tempo range must be at least a quarter wide (hi at least 1.25 times lo)")
    if hint is not None and not (isinstance(hint, (int, float)) and 10 <= hint <= 1000):
        raise ValueError(f"a tempo hint must be 10 to 1000 BPM, not {hint!r}")


# ---- decoding ---------------------------------------------------------------------------------------------------


def decode(
    path: str | Path, ffmpeg: str | None = None, seconds: float = ANALYSE_SECONDS
) -> tuple[array.array[int], int]:
    """(16-bit mono samples, their rate) of the file's first seconds: a WAV file read here, anything else by ffmpeg."""
    p = Path(path)
    if p.suffix.lower() == ".wav":
        return read_wav(p, seconds)
    exe = ffmpeg or shutil.which("ffmpeg")
    if not exe:
        raise OSError("ffmpeg not found: tempo detection needs it to decode MP3s")
    cmd = [exe, "-nostdin", "-v", "error", "-i", str(p), "-t", f"{seconds:.1f}", "-ac", "1", "-ar", str(RATE)]
    cmd += ["-f", "s16le", "-"]
    try:
        out = subprocess.run(  # an argument list
            cmd, capture_output=True, timeout=DECODE_TIMEOUT, check=False, stdin=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        )  # fmt: skip
    except subprocess.TimeoutExpired as e:
        raise OSError(f"ffmpeg took over {DECODE_TIMEOUT:.0f} s to decode {p.name}") from e
    if out.returncode != 0:
        why = out.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [f"exit {out.returncode}"]
        raise OSError(f"ffmpeg could not decode {p.name}: {why[0][:200]}")
    return _pcm(out.stdout), RATE


def _pcm(raw: bytes) -> array.array[int]:
    a = array.array("h")
    a.frombytes(raw[: len(raw) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def read_wav(path: Path, seconds: float = ANALYSE_SECONDS) -> tuple[array.array[int], int]:
    """A 16-bit PCM WAV file's first seconds, mixed down to mono."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path.name}: only 16-bit WAV files are read here")
        rate, ch = w.getframerate(), w.getnchannels()
        a = _pcm(w.readframes(int(rate * seconds)))
    if ch > 1:
        a = array.array("h", (sum(a[i : i + ch]) // ch for i in range(0, len(a) - ch + 1, ch)))
    return a, rate


# ---- 1. the onset envelope --------------------------------------------------------------------------------------


def envelope(samples: Sequence[int], rate: int) -> list[float]:
    """The onset strength, FRAMES a second: how much each band's compressed energy rises, the local average off."""
    hop = max(1, round(rate / FRAMES))
    a = 1.0 - math.exp(-2 * math.pi * LOW_HZ / rate)  # a one-pole low-pass filter's coefficient
    low_e: list[float] = []
    high_e: list[float] = []
    y = 0.0
    for start in range(0, len(samples) - hop + 1, hop):
        el = eh = 0.0
        for x in samples[start : start + hop]:
            y += a * (x - y)
            el += y * y
            h = x - y
            eh += h * h
        low_e.append(el)
        high_e.append(eh)
    onset = [0.0] * len(low_e)
    for band in (low_e, high_e):
        mean = sum(band) / len(band) if band else 0.0
        if mean <= 0:
            continue
        v = [math.log1p(100.0 * e / mean) for e in band]
        for i in range(1, len(v)):
            if v[i] > v[i - 1]:
                onset[i] += v[i] - v[i - 1]
    flat = _less_local_mean(onset, FRAMES // 2)
    # smoothed over three frames, so an onset that lands on a frame's edge still peaks where it should
    return [(flat[max(0, i - 1)] + 2 * flat[i] + flat[min(len(flat) - 1, i + 1)]) / 4 for i in range(len(flat))]


def _less_local_mean(x: list[float], half: int) -> list[float]:
    """x less its average over the frames around each (half each side), what is left below zero cut to zero."""
    n = len(x)
    pre = [0.0]
    for v in x:
        pre.append(pre[-1] + v)
    out = []
    for i in range(n):
        a, b = max(0, i - half), min(n, i + half + 1)
        out.append(max(0.0, x[i] - (pre[b] - pre[a]) / (b - a)))
    return out


# ---- 2 to 4. the tempo ------------------------------------------------------------------------------------------


def bpm_of_envelope(
    env: Sequence[float], fps: float, lo: float = 60.0, hi: float = 200.0, hint: float | None = None
) -> tuple[float, float]:
    """The tempo of an onset envelope at fps frames a second, as detect_bpm answers."""
    _check_range(lo, hi, hint)
    n = len(env)
    max_lag = math.ceil(4 * 60.0 * fps / lo) + 2
    if n < max_lag + fps or not any(env):  # too short to hold four beats at lo, or no onsets at all
        return 0.0, 0.0
    ac = autocorrelation(env, max_lag)
    if ac[0] <= 0:
        return 0.0, 0.0
    tempos = [lo + i * STEP for i in range(int((hi - lo) / STEP) + 1)]
    score = {t: comb(ac, 60.0 * fps / t) for t in tempos}
    best = max(tempos, key=score.__getitem__)
    s_best = score[best]
    if s_best <= 0:
        return 0.0, 0.0
    chosen, rivalled = _octave(best, s_best, _rivals(best, score, lo, hi), hint)
    typical = sorted(score.values())[len(score) // 2]
    salience = max(0.0, min(1.0, (s_best - typical) / s_best))
    settled = not rivalled or hint is not None
    confidence = salience if settled else salience * 0.5
    return round(_refine(chosen, ac, fps), 1), round(confidence, 2)


def autocorrelation(x: Sequence[float], max_lag: int) -> list[float]:
    """The mean of x[i] * x[i + lag] at each lag from 0 to max_lag (a lag past the end: 0)."""
    n = len(x)
    return [
        (sum(map(operator.mul, x[: n - lag], x[lag:], strict=True)) / (n - lag)) if lag < n else 0.0
        for lag in range(max_lag + 1)
    ]


def _at(ac: Sequence[float], lag: float) -> float:
    """The autocorrelation between whole lags, read on the parabola through the three nearest, which puts a peak
    that falls between two lags where it is (a straight line between two would pull it onto a whole lag)."""
    i = round(lag)
    if not 0 < i < len(ac) - 1:
        return 0.0
    f = lag - i
    a, b, c = ac[i - 1], ac[i], ac[i + 1]
    return b + f * (c - a) / 2 + f * f * (a - 2 * b + c) / 2


def comb(ac: Sequence[float], beat_lag: float) -> float:
    """How well beats line up one to four beats apart, at this beat length in frames."""
    return sum(_at(ac, k * beat_lag) for k in (1, 2, 3, 4)) / 4


def _rivals(best: float, score: dict[float, float], lo: float, hi: float) -> list[tuple[float, float]]:
    """The best tempo's half, double, two-thirds, three-halves, third and triple in the range, each at the best
    score within 3% of it."""
    out = []
    for r in RELATIVES:
        t = best * r
        if not lo <= t <= hi:
            continue
        around = [x for x in score if abs(x - t) <= 0.03 * t]
        if around:
            top = max(around, key=score.__getitem__)
            out.append((top, score[top]))
    return out


def _octave(
    best: float, s_best: float, rivals: Sequence[tuple[float, float]], hint: float | None
) -> tuple[float, bool]:
    """(the tempo, whether a half or double fit about as well): the best and its rivals that score within NEAR of it,
    or with a hint within HINTED_NEAR and HINT_SPAN of the hint, settled by the hint or PREFERRED."""

    def fits(t: float, s: float) -> bool:
        if s >= NEAR * s_best:
            return True
        return hint is not None and s >= HINTED_NEAR * s_best and abs(math.log(t / hint)) <= HINT_SPAN

    near = [t for t, s in rivals if fits(t, s)]
    return _settle([best, *near], hint), bool(near)


def _settle(candidates: Sequence[float], hint: float | None) -> float:
    """Among tempos that fit as well: the one nearest the hint, else nearest PREFERRED, on a log scale."""
    target = hint if hint is not None else PREFERRED
    return min(candidates, key=lambda t: abs(math.log(t / target)))


def _refine(t: float, ac: Sequence[float], fps: float) -> float:
    """The tempo to a finer step: the best comb score within half a step either side, a hundredth apart."""
    cands = [t + (i - 5) * STEP / 10 for i in range(11)]
    return max(cands, key=lambda c: comb(ac, 60.0 * fps / c))


# ---- filling a missing BPM ----------------------------------------------------------------------------------------


Detect = Callable[[Path], tuple[float, float]]


def fill_missing(
    files: Iterable[tuple[Path, int | None]],
    lo: float = 60.0,
    hi: float = 200.0,
    hint: float | None = None,
    ffmpeg: str | None = None,
    say: Callable[[str], object] = log.info,
    detect: Detect | None = None,
) -> dict[str, int]:
    """file name -> the BPM detected, for each (path, its BPM tag) whose tag is empty: a BPM already set is never
    looked at, let alone changed. A song whose beat isn't clear (confidence below MIN_CONFIDENCE) or that can't be
    decoded is left empty and said. detect: for tests (detect_bpm with lo, hi, hint and ffmpeg)."""
    _check_range(lo, hi, hint)
    run = detect or (lambda p: detect_bpm(p, lo, hi, hint, ffmpeg))
    out: dict[str, int] = {}
    for path, bpm in files:
        if bpm:
            continue
        try:
            got, conf = run(path)
        except (OSError, ValueError) as e:
            say(f"BPM not detected for {path.name}: {e}")
            continue
        if got <= 0 or conf < MIN_CONFIDENCE:
            say(f"BPM not detected for {path.name}: no clear beat")
            continue
        out[path.name] = round(got)
        say(f"BPM detected for {path.name}: {out[path.name]} (confidence {conf:.2f})")
    return out
