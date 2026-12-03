"""Synthetic drum patterns at known tempos, for the tempo detector's tests (tests/test_tempo.py): made-up sounds (a
sine kick, noise snares and hats, a sine click) placed at exact times, rendered to 16-bit mono PCM. No real music."""

import array
import io
import math
import random
import wave
from pathlib import Path

RATE = 8000


def _kick(rate):
    n = int(0.12 * rate)
    return [
        math.sin(2 * math.pi * (55 + 60 * math.exp(-i / (0.02 * rate))) * i / rate) * math.exp(-i / (0.04 * rate))
        for i in range(n)
    ]


def _snare(rng, rate):
    n = int(0.09 * rate)
    return [
        (rng.uniform(-1, 1) * 0.7 + 0.3 * math.sin(2 * math.pi * 190 * i / rate)) * math.exp(-i / (0.025 * rate))
        for i in range(n)
    ]


def _hat(rng, rate):
    out, prev = [], 0.0
    for i in range(int(0.03 * rate)):
        x = rng.uniform(-1, 1)
        out.append((x - prev) * 0.5 * math.exp(-i / (0.008 * rate)))
        prev = x
    return out


def _click(rate):
    n = int(0.01 * rate)
    return [math.sin(2 * math.pi * 1000 * i / rate) * (1 - i / n) for i in range(n)]


def render(events, seconds=30.0, rate=RATE, noise=0.0, seed=1) -> array.array:
    """events: (time in seconds, "kick" | "snare" | "hat" | "click", loudness); noise: white noise's level against
    a sound's peak of 1."""
    rng = random.Random(seed)
    buf = [0.0] * int(seconds * rate)
    for t, kind, amp in events:
        sound = {"kick": _kick, "click": _click}.get(kind)
        s = sound(rate) if sound else (_snare if kind == "snare" else _hat)(rng, rate)
        i0 = int(t * rate)
        for j, v in enumerate(s[: max(0, len(buf) - i0)]):
            buf[i0 + j] += amp * v
    if noise:
        buf = [x + rng.gauss(0, noise) for x in buf]
    peak = max([1e-9, *(abs(x) for x in buf)])
    return array.array("h", (int(x / peak * 20000) for x in buf))


def _beats(bpm, seconds):
    beat, b = 60.0 / bpm, 0
    while b * beat < seconds:
        yield b, b * beat
        b += 1


def clicks(bpm, seconds=30.0, accent_every=0):
    """A click on every beat (every accent_every-th one louder)."""
    return [(t, "click", 1.0 if not accent_every or b % accent_every == 0 else 0.5) for b, t in _beats(bpm, seconds)]


def rock(bpm, seconds=30.0, swing=0.5):
    """Kick on 1 and 3, snare on 2 and 4, hats on the eighths; swing: where the off-beat hat falls in the beat (0.5
    straight, 2/3 a triplet swing)."""
    out = []
    for b, t in _beats(bpm, seconds):
        out += [(t, "kick" if b % 2 == 0 else "snare", 1.0), (t, "hat", 0.6), (t + swing * 60.0 / bpm, "hat", 0.4)]
    return out


def four(bpm, seconds=30.0):
    """Four on the floor: a kick on every beat, a hat between, a snare on 2 and 4."""
    out = []
    for b, t in _beats(bpm, seconds):
        out += [(t, "kick", 1.0), (t + 30.0 / bpm, "hat", 0.5)]
        if b % 2:
            out.append((t, "snare", 0.8))
    return out


def wav(path: Path, samples: array.array, rate=RATE, channels=1) -> Path:
    """samples as a 16-bit WAV file (channels > 1: the same samples in each)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = array.array("h", (x for x in samples for _ in range(channels)))
        w.writeframes(frames.tobytes())
    path.write_bytes(buf.getvalue())
    return path
