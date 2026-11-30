"""Explicit content, the first cleanup tool: the explicit-content pipeline (pomona/explicit) and the iPod's explicit
flags (the flag_explicit job) described to the Cleanup view. The pipeline keeps its own modules, job kinds and
/api/explicit* routes; this only reports their state."""

from .. import config
from ..explicit import service
from ..explicit.record import needs_decision
from .registry import CleanupTool, Context, ToolState


def state(ctx: Context) -> ToolState:
    """The audio scan's switch and set-up (as the listening queue reports them); the badge is the words waiting for a
    listen plus the songs whose title says EXPLICIT or CLEAN while the iPod's own flag doesn't."""
    w, why = service.worker_setup()
    waiting = sum(1 for rec in service.store().all() for c in rec["candidates"] if needs_decision(c))
    to_flag = sum(1 for s in ctx.songs() if s.get("flag"))
    return {
        "on": config.settings().get("explicit_scan") is True,
        "ready": w is not None,
        "note": why or None,
        "badge": waiting + to_flag,
    }


TOOL = CleanupTool(
    id="explicit",
    title="Explicit content",
    summary=(
        "Finds the explicit words in songs, lets you listen to each one and makes clean copies, and sets the iPod's "
        "explicit flags to match the titles."
    ),
    job_kinds=("explicit_scan", "explicit_clean", "flag_explicit"),
    settings_keys=("explicit_scan", "explicit_python", "explicit_worker", "explicit_models", "explicit_ffmpeg"),
    ui="explicit",
    state=state,
)
