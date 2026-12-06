"""Programs Pomona runs but never ships or downloads: ffmpeg and ffprobe (a missing BPM's detection, core/tempo.py, and
the audio scan's worker). Found in a folder a plugin names (Plugin.program_folder: explicit content's ffmpeg folder
setting), else on PATH, else where winget links them when it installs them (winget puts them in a folder a running app
may not yet have on its PATH)."""

import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# Where winget links the commands of a portable package such as Gyan.FFmpeg: for the user, or for everyone
WINGET_LINKS = (("LOCALAPPDATA", "Microsoft/WinGet/Links"), ("ProgramFiles", "WinGet/Links"))
WINGET_FFMPEG = "winget install --id Gyan.FFmpeg -e --source winget"  # how the owner gets ffmpeg, in a terminal


@dataclass(frozen=True)
class Found:
    where: str  # "folder" (a folder a plugin names), "path" or "winget"
    folder: str  # the folder holding both; "" for PATH


def ffmpeg_tools(folder: str) -> dict[str, str]:
    """{"ffmpeg": path, "ffprobe": path} when the folder holds both (ffmpeg.exe or ffmpeg), else {}."""
    found = {}
    for t in ("ffmpeg", "ffprobe"):
        f = next((Path(folder) / n for n in (f"{t}.exe", t) if (Path(folder) / n).is_file()), None)
        if f is None:
            return {}
        found[t] = str(f)
    return found


def find_ffmpeg(
    folder: str = "",
    which: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Found | None:
    """Where ffmpeg and ffprobe are. folder: one a plugin names, which is then the only place looked (None when it
    doesn't hold both, so a folder named by mistake is never passed over silently). which and environ: the PATH
    search and the environment, read when called (shutil.which and os.environ unless given)."""
    if folder:
        return Found("folder", folder) if ffmpeg_tools(folder) else None
    which = shutil.which if which is None else which
    if which("ffmpeg") and which("ffprobe"):
        return Found("path", "")
    env = os.environ if environ is None else environ
    for key, sub in WINGET_LINKS:
        base = env.get(key)
        if base and ffmpeg_tools(str(Path(base) / sub)):
            return Found("winget", str(Path(base) / sub))
    return None


def ffmpeg(folders: Sequence[str] = ()) -> str | None:
    """The ffmpeg Pomona runs: in the first folder named (folders: what the plugins switched on name), else on PATH,
    else where winget put it; None when there is none."""
    found = find_ffmpeg(next((f for f in folders if f), ""))
    if found is None:
        return None
    return ffmpeg_tools(found.folder).get("ffmpeg") if found.folder else shutil.which("ffmpeg")
