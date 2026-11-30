"""Covers: the songs on the iPod without a cover, and the fix_covers job that finds them one (the same song elsewhere
on the iPod, then Apple's cover while the catalogue and its covers are switched on in Settings)."""

from .registry import CleanupTool, Context, ToolState

NOT_READ = "the iPod's library hasn't been read yet"


def state(ctx: Context) -> ToolState:
    """The badge counts albums with a song that has no cover, as Needs Attention's count did."""
    return {
        "on": True,
        "ready": ctx.library is not None,
        "note": None if ctx.library is not None else NOT_READ,
        "badge": sum(1 for a in ctx.albums() if a.get("missing_art")),
    }


TOOL = CleanupTool(
    id="covers",
    title="Covers",
    summary="Finds a cover for each song on the iPod that has none: the same song elsewhere on the iPod, then Apple's.",
    job_kinds=("fix_covers",),
    settings_keys=(),  # its switches (catalog, fetch_cover) are rules in rules.json, not settings
    ui="covers",
    state=state,
)
