"""The MP3 Pomona makes from a song in another format, and the check of it (17 Dec 2026: moved here from Convert to MP3,
so Store purchases can make the MP3 of a bought song the same way, without one plugin importing another).

ffmpeg, which makes each MP3: the ffmpeg Pomona already finds (a folder a plugin names, PATH, or where winget put it:
pomona/programs.py), never one it downloads.

Each song becomes a constant 320 kbps MP3 (LAME, -b:a 320k), its audio alone: no tag (carry.py writes it after), no
cover, no chapters. 44.1 and 48 kHz are kept as the song has them; a high-resolution song is resampled, to 44.1 kHz
from 88.2, 176.4 or 352.8 kHz (a whole multiple) and to 48 kHz from any other rate above 48 kHz; a song below 44.1
kHz is brought up to 44.1, as LAME makes 320 kbps only at MPEG-1's rates. A song with more than two channels is mixed
down to stereo. 24-bit audio needs nothing: an MP3 has no bit depth.

  rate_for, command, Ffmpeg, find   the sample rate, the ffmpeg command, running it, finding ffmpeg
  check_audio                       the check of a new MP3's audio: every frame (core/mp3info.py), a constant
                                    320 kbps at the rate asked for, and as long as the song it came from (the tags are
                                    the caller's)

How long: within TOLERANCE seconds of the song (an MP3 adds a few frames of the encoder's own, about 0.05 s). A raw AAC
stream (.aac) says how long it is only as an estimate from its bit rate, so within ESTIMATED of its length too."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Protocol

from .. import programs
from . import mp3info

BITRATE = 320  # kbps
KEPT = (44100, 48000)  # sample rates kept as they are
TIMEOUT = 1800.0  # seconds one song may take: a two-hour mix at 20 times real time, with room to spare
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Pomona has no console: ffmpeg mustn't open one per song
NO_FFMPEG = (
    f"ffmpeg isn't installed, and it makes the MP3s: run {programs.WINGET_FFMPEG} in a terminal, then press Go "
    "again (Pomona finds it on PATH or where winget puts it)."
)


def rate_for(rate: int) -> int:
    """The MP3's sample rate for a song at this one (0 when the song doesn't say: ffmpeg's own choice, which for Opus
    is 48 kHz)."""
    if rate in KEPT or rate == 0:
        return rate
    if rate > KEPT[-1]:
        return KEPT[0] if rate % KEPT[0] == 0 else KEPT[-1]
    return KEPT[0]


def command(exe: str, src: Path, out: Path, rate: int, channels: int) -> list[str]:
    """The ffmpeg command for one song (rate and channels: the song's, 0 when it doesn't say)."""
    cmd = [exe, "-nostdin", "-hide_banner", "-v", "error", "-i", str(src)]
    cmd += ["-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"]
    cmd += ["-c:a", "libmp3lame", "-b:a", f"{BITRATE}k"]
    if rate_for(rate) != rate:
        cmd += ["-ar", str(rate_for(rate))]
    if channels > 2:
        cmd += ["-ac", "2"]
    return [*cmd, "-id3v2_version", "0", "-write_id3v1", "0", "-f", "mp3", str(out)]


class Converter(Protocol):
    """What makes each MP3: ffmpeg (Ffmpeg), or a test's stand-in."""

    def convert(self, src: Path, out: Path, rate: int, channels: int) -> None: ...


class Ffmpeg:
    """The ffmpeg that converts."""

    def __init__(self, exe: str, timeout: float = TIMEOUT) -> None:
        self.exe, self.timeout = exe, timeout

    def convert(self, src: Path, out: Path, rate: int, channels: int) -> None:
        """One song into a new MP3 at out. ValueError, with ffmpeg's own reason, when it can't."""
        try:
            done = subprocess.run(  # an argument list, never a shell
                command(self.exe, src, out, rate, channels), capture_output=True, timeout=self.timeout,
                check=False, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise ValueError(
                f"{src.name}: ffmpeg took over {self.timeout / 60:.0f} minutes, so it was stopped"
            ) from None
        if done.returncode != 0 or not out.is_file():
            lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
            why = lines[-1][:200] if lines else f"it ended with code {done.returncode}"
            raise ValueError(f"{src.name}: ffmpeg couldn't convert it: {why}")


def find() -> Ffmpeg | None:
    """The ffmpeg Pomona uses (jobs.album.ffmpeg_path: a folder a plugin switched on names, PATH, or winget's), or
    None when there is none."""
    from ..jobs.album import ffmpeg_path

    exe = ffmpeg_path()
    return Ffmpeg(exe) if exe else None


TOLERANCE = 0.5  # seconds
ESTIMATED = 0.05  # of the length, for a song whose length is an estimate


def check_audio(mp3: Path, name: str, rate: int, length: float, estimated: bool = False) -> None:
    """ValueError, saying what is wrong (name is the song's, as the message says it), unless the MP3 made from a song
    of this sample rate (0: not said) and length in seconds is whole: every frame readable, a constant 320 kbps, at
    the rate the song asks for, and as long as the song."""
    try:
        info = mp3info.analyse(mp3)
    except (ValueError, OSError) as e:
        raise ValueError(f"{name}: its MP3 can't be read back ({e})") from None
    if info["bit_rate"] != BITRATE or info["vbr_header"]:
        raise ValueError(f"{name}: its MP3 isn't a constant {BITRATE} kbps ({info['bit_rate']} kbps)")
    rates = (rate_for(rate),) if rate else KEPT
    if info["sample_rate"] not in rates:
        raise ValueError(f"{name}: its MP3 is at {info['sample_rate']} Hz, not {' or '.join(map(str, rates))} Hz")
    seconds = info["total_time_ms"] / 1000
    allowed = max(TOLERANCE, ESTIMATED * length) if estimated else TOLERANCE
    if abs(seconds - length) > allowed:
        raise ValueError(f"{name}: its MP3 is {seconds:.1f} s long, the song {length:.1f} s")
