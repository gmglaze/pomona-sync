"""Duplicates: second copies of a song in one album, which the ordinary remove job takes off the iPod, and two songs
that share a track number, which the owner fixes in the album's folder (then Update from folder)."""

from .covers import NOT_READ
from .registry import CleanupTool, Context, ToolState


def state(ctx: Context) -> ToolState:
    """The badge counts albums with an extra copy or a track number used twice, as Needs Attention's count did."""
    return {
        "on": True,
        "ready": ctx.library is not None,
        "note": None if ctx.library is not None else NOT_READ,
        "badge": sum(1 for a in ctx.albums() if a.get("dupes") or a.get("duplicate_numbers")),
    }


TOOL = CleanupTool(
    id="duplicates",
    title="Duplicates",
    summary="Finds second copies of a song in one album, which it can remove, and songs that share a track number.",
    job_kinds=(),  # removing the extra copies is the ordinary remove job, which every view uses; no tool owns it
    settings_keys=(),
    ui="duplicates",
    state=state,
)
