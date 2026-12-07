"""Step 6's first half: the worker settings (explicit_python, explicit_worker, explicit_models) pointed at what setup
made. Settings the user filled in themselves are never replaced without their say:

  empty   none of the three is set: setup fills them
  ours    each one set is Pomona's own (an earlier setup): setup fills them again
  theirs  at least one names something else, the user's own worker: setup replaces them only when the request says
          so (replace, which the window asks the user for first); otherwise it leaves them and says so

The ffmpeg folder is filled only when it is empty and ffmpeg was found where winget put it (off PATH). Remove clears
the three worker settings that still point inside the folder it removed, and then switches the audio scan off;
settings that name anything else, and the ffmpeg folder, are left alone."""

import os
from collections.abc import Mapping
from typing import Literal

from .... import config
from ..explicit import worker
from .ffmpeg import Found as FfmpegFound
from .layout import Layout

KEYS = ("explicit_python", "explicit_worker", "explicit_models")
Claim = Literal["empty", "ours", "theirs"]


def ours(lay: Layout) -> dict[str, str]:
    return {
        "explicit_python": str(lay.venv_python),
        "explicit_worker": str(lay.script),
        "explicit_models": str(lay.models),
    }


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def claim(settings: Mapping[str, object], lay: Layout) -> Claim:
    mine = ours(lay)
    got = {k: str(settings.get(k) or "") for k in KEYS}
    if not any(got.values()):
        return "empty"
    return "ours" if all(not v or _same(v, mine[k]) for k, v in got.items()) else "theirs"


def points_inside(value: str, lay: Layout) -> bool:
    """A setting's path is in the worker folder (the folder may be gone: compared as written, normalised)."""
    if not value or not os.path.isabs(value):
        return False
    root = os.path.normcase(os.path.normpath(lay.root))
    return os.path.normcase(os.path.normpath(value)).startswith(root.rstrip(os.sep) + os.sep)


def clear(lay: Layout) -> list[str]:
    """After Remove: the worker settings that point inside the removed folder emptied, and the audio scan switched
    off if any was. Returns the keys cleared."""
    now = config.settings()
    gone = [k for k in KEYS if points_inside(str(now.get(k) or ""), lay)]
    if gone:
        config.save_settings({**dict.fromkeys(gone, ""), "explicit_scan": False})
    return gone


def theirs_ok(settings: Mapping[str, object]) -> bool:
    """The user's own worker settings name files that are there (on this PC, wherever Settings send scans)."""
    return worker.local(settings)[0] is not None


def apply(lay: Layout, replace: bool, ffmpeg: FfmpegFound | None) -> tuple[bool, dict[str, object]]:
    """Point the settings at Pomona's worker, unless they name the user's own and replace wasn't given. Reads the
    settings as they are now (they may have changed while setup ran). Returns (changed, the settings after)."""
    now = config.settings()
    if claim(now, lay) == "theirs" and not replace:
        return False, now
    changes: dict[str, object] = dict(ours(lay))
    if ffmpeg and ffmpeg.where == "winget" and not now.get("explicit_ffmpeg"):
        changes["explicit_ffmpeg"] = ffmpeg.folder
    return True, config.save_settings(changes)
