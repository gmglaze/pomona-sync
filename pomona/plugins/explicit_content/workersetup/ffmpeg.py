"""Step 4: ffmpeg and ffprobe, which the worker decodes and encodes with. Pomona never downloads them: it uses the
folder Settings names, or the ones on PATH, or the links winget makes when it installs them (winget puts them in a
folder a running app may not yet have on its PATH). Without them setup still does everything else, and says how to
get them: the winget command below, or a folder named in Settings."""

from collections.abc import Mapping

from .... import programs
from .context import Ctx
from .seams import Seams

WINGET = "winget install --id Gyan.FFmpeg -e --source winget"
WINGET_LINKS = programs.WINGET_LINKS
MISSING = (
    f"ffmpeg: not found. Install it (in a terminal: {WINGET}) or name the folder that holds ffmpeg.exe and "
    "ffprobe.exe in Settings, then press Test worker"
)
Found = programs.Found


def find(settings: Mapping[str, object], seams: Seams) -> Found | None:
    """Where ffmpeg and ffprobe are for the worker: the folder Settings names (only there, when named), else PATH,
    else winget's links (programs.find_ffmpeg)."""
    return programs.find_ffmpeg(str(settings.get("explicit_ffmpeg") or ""), seams.which, seams.environ)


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
