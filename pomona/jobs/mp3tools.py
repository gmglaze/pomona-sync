"""Where the MP3 encoder comes from: the ffmpeg Pomona uses, as core/mp3encode's Ffmpeg, and what to tell the owner when
there is none. Kept apart from core/mp3encode because finding ffmpeg asks the plugins switched on (a folder one names),
and core imports nothing from the app layers (17 Dec 2026, when the encoder moved into core for Store purchases)."""

from __future__ import annotations

from .. import programs
from ..core.mp3encode import Ffmpeg
from . import album

NO_FFMPEG = (
    f"ffmpeg isn't installed, and it makes the MP3s: run {programs.WINGET_FFMPEG} in a terminal, then press Go "
    "again (Pomona finds it on PATH or where winget puts it)."
)


def find() -> Ffmpeg | None:
    """The ffmpeg Pomona uses (jobs.album.ffmpeg_path: a folder a plugin switched on names, PATH, or winget's), or
    None when there is none."""
    exe = album.ffmpeg_path()
    return Ffmpeg(exe) if exe else None
