"""Can't play: the songs on the iPod that can't play (no audio file on it) and the store purchases never downloaded
to it, as the iPod's health check found them on its last library read (pomona/devices/health.py). Its fixes are the
ordinary send (Send again, which gives the songs their files back) and remove jobs, and Keep for a store album."""

from ..devices import health
from .registry import CleanupTool, Context, ToolState

NOT_READ = "the iPod's library hasn't been read yet"


def state(ctx: Context) -> ToolState:
    """The badge counts albums with songs that can't play or store purchases not downloaded (not those kept)."""
    ready = ctx.library is not None and bool(ctx.udid)
    return {
        "on": True,
        "ready": ready,
        "note": None if ready else NOT_READ,
        "badge": len(health.problems(ctx.udid, ctx.songs())) if ready and ctx.udid else 0,
    }


TOOL = CleanupTool(
    id="health",
    title="Can't play",
    summary="Songs on the iPod with no audio file, and store purchases never downloaded: send again, remove or keep.",
    job_kinds=(),  # its fixes are the ordinary send and remove jobs, which every view uses
    settings_keys=(),
    ui="health",
    state=state,
)
