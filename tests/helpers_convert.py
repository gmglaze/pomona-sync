"""Shared helpers for Convert to MP3's tests (pomona/plugins/convert_mp3): short WAV songs made with the wave module,
MP3s of silent 320 kbps frames, a stand-in for ffmpeg that writes one, and what a plugin job sees. Names are made up;
no real music is used."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

from pomona.plugins.runtime import Cancelled

RATE_BITS = {44100: 0, 48000: 1, 32000: 2}
BITRATE_BITS = {320: 14, 128: 9}


def wav(path: Path, seconds: float = 1.5, rate: int = 44100, channels: int = 2, frames=()) -> Path:
    """A WAV song of a quiet tone; frames: ID3 frames to give it (mutagen keeps them in its id3 chunk)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(seconds * rate)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        one = [struct.pack("<h", int(3000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(rate // 100)]
        w.writeframes(b"".join(one[i % len(one)] * channels for i in range(n)))
    if frames:
        from mutagen.wave import WAVE

        f = WAVE(str(path))
        f.add_tags()
        for fr in frames:
            f.tags.add(fr)
        f.save()
    return path


def mp3_bytes(seconds: float, rate: int = 44100, kbps: int = 320) -> bytes:
    """A constant-bit-rate MP3 of silent MPEG-1 Layer III frames (each its header and zeros), as long as asked."""
    header = bytes([0xFF, 0xFB, (BITRATE_BITS[kbps] << 4) | (RATE_BITS[rate] << 2), 0x00])
    size = 144000 * kbps // rate
    frames = math.ceil(seconds * rate / 1152)
    return (header + bytes(size - 4)) * frames


class FakeFfmpeg:
    """ffmpeg's stand-in: each convert writes an MP3 of silent frames as long as the song (mutagen reads its length),
    at the rate the real one would give. short: songs whose MP3 comes out half as long; fail: songs it refuses."""

    def __init__(self, short=(), fail=(), kbps=320):
        self.calls, self.short, self.fail, self.kbps = [], set(short), set(fail), kbps

    def convert(self, src: Path, out: Path, rate: int, channels: int) -> None:
        import mutagen

        from pomona.plugins.convert_mp3 import encode

        self.calls.append((src.name, rate, channels))
        if src.name in self.fail:
            raise ValueError(f"{src.name}: ffmpeg couldn't convert it: Invalid data found when processing input")
        length = mutagen.File(str(src)).info.length
        if src.name in self.short:
            length /= 2
        out.write_bytes(mp3_bytes(length, encode.rate_for(rate) or 48000, self.kbps))


class Host:
    def __init__(self, settings):
        self.settings = settings


class Ctx:
    """What a plugin job sees (runtime.JobContext), enough for the convert job: its params and settings, its lines,
    Cancel after so many checks, and the sends it queued."""

    def __init__(self, params, settings=None):
        self.params, self.settings = params, settings if settings is not None else {"folder": ""}
        self.lines, self.sent, self.checks = [], [], 0
        self.cancel_after: int | None = None
        self.send_error: str = ""

    def say(self, line):
        self.lines.append(line)

    def check(self):
        self.checks += 1
        if self.cancel_after is not None and self.checks > self.cancel_after:
            raise Cancelled("cancelled")

    def send(self, folder, files=None, title="", update_only=False):
        if self.send_error:
            raise ValueError(self.send_error)
        self.sent.append(Path(folder))
        return {"id": len(self.sent), "kind": "send"}
