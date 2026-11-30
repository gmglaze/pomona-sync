"""Step 4: ffmpeg and ffprobe, which the worker decodes and encodes with. Pomona never downloads them: it uses the
folder Settings names, or the ones on PATH, or the links winget makes when it installs them (winget puts them in a
folder a running app may not yet have on its PATH). Without them setup still does everything else, and says how to
get them: the winget command below, or a folder named in Settings."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..explicit import worker
from .context import Ctx
from .seams import Seams

WINGET = "winget install --id Gyan.FFmpeg -e --source winget"
# Where winget links the commands of a portable package such as Gyan.FFmpeg: for the user, or for everyone
WINGET_LINKS = (("LOCALAPPDATA", "Microsoft/WinGet/Links"), ("ProgramFiles", "WinGet/Links"))
MISSING = (
    f"ffmpeg: not found. Install it (in a terminal: {WINGET}) or name the folder that holds ffmpeg.exe and "
    "ffprobe.exe in Settings, then press Test worker"
)


@dataclass(frozen=True)
class Found:
    where: str  # "folder" (Settings' ffmpeg folder), "path" or "winget"
    folder: str  # the folder holding both; "" for PATH


def find(settings: Mapping[str, object], seams: Seams) -> Found | None:
    folder = str(settings.get("explicit_ffmpeg") or "")
    if folder:
        return Found("folder", folder) if worker.ffmpeg_tools(folder) else None
    if seams.which("ffmpeg") and seams.which("ffprobe"):
        return Found("path", "")
    for key, sub in WINGET_LINKS:
        base = seams.environ.get(key)
        if base and worker.ffmpeg_tools(str(Path(base) / sub)):
            return Found("winget", str(Path(base) / sub))
    return None


def step(ctx: Ctx) -> Found | None:
    found = find(ctx.settings, ctx.seams)
    if found is None:
        named = bool(ctx.settings.get("explicit_ffmpeg"))
        ctx.say("ffmpeg: the ffmpeg folder in Settings doesn't hold ffmpeg and ffprobe" if named else MISSING)
    else:
        where = {
            "folder": "in the folder Settings names",
            "path": "on PATH",
            "winget": f"where winget put it ({found.folder})",
        }
        ctx.say(f"ffmpeg: found {where[found.where]}")
    return found
