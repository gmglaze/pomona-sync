"""Cleanup tools: the kinds of cleanup the Cleanup view offers, each one a plugin with a small contract. The view is
the one place for things to fix; other kinds of audio cleanup will join these.

  registry.py    the contract (CleanupTool, ToolState, Context), register, tools, get, and the view GET /api/cleanup
                 sends
  flags.py       Explicit flags: songs whose iPod flag doesn't match the EXPLICIT or CLEAN in their title
  covers.py      Covers: songs on the iPod without a cover, and the fix_covers job
  duplicates.py  Duplicates: extra copies of a song in one album, and track numbers used twice
  health.py      Can't play: songs on the iPod with no audio file, and store purchases never downloaded

Tools are Pomona's own modules, registered below in the order the view shows them. Nothing is loaded from disk, from
entry points or from other packages, so no code but the app's own ever runs as a tool. Adding one: a module here that
builds its CleanupTool, a register() line below, its job kinds and settings added the usual way (jobs/kinds, config),
and its UI module in pomona/ui (docs/architecture.html, Cleanup tools, has the steps)."""

from . import covers, duplicates, flags, health
from .registry import CleanupTool, Context, Registry, ToolState, get, register, shown, tools, view

register(flags.TOOL)
register(covers.TOOL)
register(duplicates.TOOL)
register(health.TOOL)

__all__ = ["CleanupTool", "Context", "Registry", "ToolState", "get", "register", "shown", "tools", "view"]
