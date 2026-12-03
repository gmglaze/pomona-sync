"""Explicit flags: the songs on the iPod whose title says EXPLICIT or CLEAN while the iPod's own content rating
doesn't match, and the flag_explicit job that sets it (plan.content_rating). Tag data for any album, so it is the
base app's, with or without the Explicit content plugin."""

from .registry import CleanupTool, Context, ToolState

NOT_READ = "the iPod's library hasn't been read yet"


def state(ctx: Context) -> ToolState:
    """The badge counts the songs whose flag doesn't match their title, as the Explicit content tool's did."""
    return {
        "on": True,
        "ready": ctx.library is not None,
        "note": None if ctx.library is not None else NOT_READ,
        "badge": sum(1 for s in ctx.songs() if s.get("flag")),
    }


TOOL = CleanupTool(
    id="flags",
    title="Explicit flags",
    summary="Sets the iPod's explicit flag on each song whose title says EXPLICIT or CLEAN, so the Music app shows it.",
    job_kinds=("flag_explicit",),
    settings_keys=(),
    ui="flags",
    state=state,
)
