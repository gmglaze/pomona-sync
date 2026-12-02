"""Explicit content's Cleanup tool (Plugin.cleanup_tools): the explicit-content pipeline (pomona/explicit) described to
the Cleanup view while the plugin is on. The pipeline keeps its own modules, job kinds and routes; this only reports
their state. The iPod's explicit flags are the base app's own tool (pomona/cleanup/flags.py)."""

from ... import config
from ...cleanup.registry import CleanupTool, Context, ToolState


def state(ctx: Context) -> ToolState:
    """The audio scan's switch and set-up (as the listening queue reports them); the badge is the words waiting for a
    listen."""
    from ...explicit import service
    from ...explicit.record import waiting

    w, why = service.worker_setup()
    return {
        "on": config.settings().get("explicit_scan") is True,
        "ready": w is not None,
        "note": why or None,
        "badge": sum(waiting(rec) for rec in service.store().all()),
    }


TOOL = CleanupTool(
    id="explicit",
    title="Explicit content",
    summary=(
        "Finds the explicit words in songs, lets you listen to each one and makes clean copies (or keeps a song "
        "explicit, marked EXPLICIT)."
    ),
    job_kinds=("explicit.scan", "explicit.clean", "explicit.mark"),
    settings_keys=("explicit_scan", "explicit_python", "explicit_worker", "explicit_models", "explicit_ffmpeg"),
    ui="explicit",
    state=state,
)
