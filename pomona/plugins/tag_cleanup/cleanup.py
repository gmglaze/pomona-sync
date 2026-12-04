"""Tag cleanup's Cleanup tool (Plugin.cleanup_tools): its tab, the plugin's place in the window (Plugin.place
"cleanup"); the badge is the songs waiting for a title."""

from ...cleanup.registry import CleanupTool, Context, ToolState


def state(ctx: Context) -> ToolState:
    from . import found

    return {"on": True, "ready": True, "note": None, "badge": found.count()}


TOOL = CleanupTool(
    id="tags",
    title="Tag cleanup",
    summary=(
        "Lists the song titles a new import left with an underscore Pomona couldn't settle on its own, with what each "
        "could be (' : / ? and others), for you to pick, keep as is, or type."
    ),
    job_kinds=("tags.fix",),
    settings_keys=(),
    ui="tags",
    state=state,
)
