"""What the Settings section shows before anything runs (the Explicit content plugin's GET setup): where setup puts
the worker, whose worker Settings name, whether ffmpeg and the Python install manager are there, and whether Pomona's
own worker has this version's packages and script. Quick: file checks and PATH lookups only, nothing is run. With
size (the ?size=1 of the Remove confirm) it also counts what the folder takes, which walks it."""

from collections.abc import Mapping

from ....core.models import JSONObject
from . import ffmpeg, layout, models, packages, pythons, script, settings
from .seams import Seams


def view(
    current: Mapping[str, object], seams: Seams | None = None, lay: layout.Layout | None = None, size: bool = False
) -> JSONObject:
    seams = seams or Seams()
    lay = lay or layout.default()
    claim = settings.claim(current, lay)
    found = ffmpeg.find(current, seams)
    return {
        "folder": str(lay.root),
        "settings": claim,
        "theirs_ok": settings.theirs_ok(current) if claim == "theirs" else None,
        "made": layout.owned(lay),
        "packages_current": packages.current(lay),
        "script_current": script.current(lay),
        "ffmpeg": found.where if found else None,
        "ffmpeg_command": ffmpeg.WINGET,
        "python_manager": bool(seams.which("pymanager")),
        "python_url": pythons.PYTHON_URL,
        "download_mb": round(models.total() / 1048576) + packages.DOWNLOAD_MB,
        "models": [{"what": m.what, "repo": m.repo, "url": f"https://huggingface.co/{m.repo}"} for m in models.PINS],
        **(_size(lay) if size else {}),
    }


def _size(lay: layout.Layout) -> JSONObject:
    n = layout.size_of(lay.root)
    return {"size": n, "size_text": layout.size_text(n)}
