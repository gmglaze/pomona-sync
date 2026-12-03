"""The cleanup tool contract and the registry the Cleanup view reads.

A tool describes itself (id, title, one plain sentence), names the job kinds and settings it owns and the UI module
that draws it, and reports its state on demand: whether its Settings switch is on, whether it is set up for its full
work (and why not), and how many items wait for the user (its badge). Its jobs, settings and API routes are the
app's ordinary ones (jobs/kinds, config, server); the registry only says which belong to which tool. Every badge is
worked out here, on the server, from the tool's own data and the iPod's library (Context), so the sidebar's sum
has one source."""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TypedDict

from ..core.models import JSONObject, LibrarySnapshot

log = logging.getLogger(__name__)

NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")  # a tool's id and its UI module's id: they end up in URLs and file names
KIND = re.compile(r"[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31})?")  # a job kind: Pomona's, or a plugin's "<id>.<name>"


class ToolState(TypedDict):
    on: bool  # its own Settings switch is on (always True for a tool without one)
    ready: bool  # set up to do its full work
    note: str | None  # when it isn't ready, why, in the user's words
    badge: int  # items waiting for the user (the sidebar shows the sum over every tool)


@dataclass(frozen=True)
class Context:
    """What a tool's state may read besides its own data: the iPod's library as the window has it (the manager's
    snapshot, in memory; None before the first read), that iPod's UDID, and how many plans each plugin has waiting for
    Go (a plugin placed in Cleanup counts them in its tool's badge)."""

    library: LibrarySnapshot | None = None
    udid: str | None = None
    waiting: Mapping[str, int] = field(default_factory=dict)

    def albums(self) -> list[dict[str, object]]:
        return list(self.library.get("albums") or []) if self.library else []

    def songs(self) -> list[dict[str, object]]:
        return list(self.library.get("songs") or []) if self.library else []


@dataclass(frozen=True)
class CleanupTool:
    id: str  # "explicit": the tool in the API and the UI
    title: str  # "Explicit content": its tab in the Cleanup view
    summary: str  # one plain sentence on what it does
    job_kinds: tuple[str, ...]  # the scan and apply jobs it owns (jobs.LOCAL_KINDS or DEVICE_KINDS, or its plugin's)
    settings_keys: tuple[str, ...]  # the settings.json keys it uses (config.DEFAULTS, or its plugin's stored_as)
    ui: str  # its UI module: pomona/ui/<ui>.js, which registers itself under this id
    state: Callable[[Context], ToolState]  # read when the window asks (GET /api/cleanup), so keep it quick
    # A plugin's tool only: Pomona's own tools it takes the place of while it is on. They leave the tabs; this tool
    # takes the first one's place, adds their badges and job kinds to its own, and the Cleanup view draws their
    # screens under its own (3 Dec 2026: Explicit content took the Explicit flags tab back into itself)
    replaces: tuple[str, ...] = ()


def check_tool(tool: CleanupTool) -> None:
    """ValueError for a tool that doesn't describe itself properly."""
    for what, v in (("id", tool.id), ("ui", tool.ui)):
        if not isinstance(v, str) or not NAME.fullmatch(v):
            raise ValueError(f"a cleanup tool's {what} must be a short lower-case name, not {v!r}")
    for what, v in (("title", tool.title), ("summary", tool.summary)):
        if not isinstance(v, str) or not v.strip():
            raise ValueError(f"cleanup tool {tool.id}: {what} must be text")
    for what, names, pat in (("job_kinds", tool.job_kinds, KIND), ("settings_keys", tool.settings_keys, NAME)):
        if not isinstance(names, tuple) or not all(isinstance(n, str) and pat.fullmatch(n) for n in names):
            raise ValueError(f"cleanup tool {tool.id}: {what} must be a tuple of names")
    if not callable(tool.state):
        raise ValueError(f"cleanup tool {tool.id}: state must be a function")
    if not isinstance(tool.replaces, tuple) or not all(isinstance(n, str) and NAME.fullmatch(n) for n in tool.replaces):
        raise ValueError(f"cleanup tool {tool.id}: replaces must be a tuple of tool ids")


class Registry:
    """The tools in the order they were registered, which is the order the Cleanup view shows them."""

    def __init__(self) -> None:
        self._tools: dict[str, CleanupTool] = {}

    def register(self, tool: CleanupTool) -> CleanupTool:
        check_tool(tool)
        if tool.id in self._tools:
            raise ValueError(f"a cleanup tool named {tool.id} is already registered")
        owned = {k: t.id for t in self._tools.values() for k in t.job_kinds}
        taken = [f"{k} ({owned[k]})" for k in tool.job_kinds if k in owned]
        if taken:  # a job belongs to one tool, so Activity and the badges never count it twice
            raise ValueError(f"cleanup tool {tool.id}: job kinds owned by another tool: {', '.join(taken)}")
        self._tools[tool.id] = tool
        return tool

    def tools(self) -> list[CleanupTool]:
        return list(self._tools.values())

    def get(self, tool_id: str) -> CleanupTool | None:
        return self._tools.get(tool_id)

    def view(self, ctx: Context | None = None) -> list[JSONObject]:
        """GET /api/cleanup: each tool as the Cleanup view shows it, in order."""
        return [_entry(t, ctx or Context()) for t in self._tools.values()]


def _state(tool: CleanupTool, ctx: Context) -> ToolState:
    try:
        s = tool.state(ctx)
        return {"on": bool(s["on"]), "ready": bool(s["ready"]), "note": s["note"], "badge": max(0, int(s["badge"]))}
    except Exception as e:  # broad on purpose: one tool whose state can't be read must not hide the others
        log.warning("cleanup tool %s: state not read", tool.id, exc_info=True)
        return {"on": False, "ready": False, "note": f"its state can't be read ({type(e).__name__})", "badge": 0}


def _entry(tool: CleanupTool, ctx: Context) -> JSONObject:
    s = _state(tool, ctx)
    return {
        "id": tool.id,
        "title": tool.title,
        "summary": tool.summary,
        "ui": tool.ui,
        "jobs": list(tool.job_kinds),
        "state": {"on": s["on"], "ready": s["ready"], "note": s["note"]},
        "badge": s["badge"],
    }


REGISTRY = Registry()  # the app's own tools, registered by pomona/cleanup/__init__.py


def register(tool: CleanupTool) -> CleanupTool:
    """Add a tool after the ones registered before it; ValueError for a bad description, a name already taken or a
    job kind another tool owns."""
    return REGISTRY.register(tool)


def tools() -> list[CleanupTool]:
    """Pomona's own tools in registration order (the plugins' come after them in the view: shown())."""
    return REGISTRY.tools()


def _placed() -> list[tuple[CleanupTool, str | None, list[CleanupTool]]]:
    """Each tool shown, in order, with the plugin it belongs to when that plugin is placed in Cleanup, and the tools of
    Pomona's own it takes the place of: Pomona's own tools, but those a plugin's tool replaces (that tool stands where
    the first of them stood), then the other tools of the plugins switched on (Plugin.cleanup_tools)."""
    from .. import plugins

    own = REGISTRY.tools()
    out: list[tuple[CleanupTool, str | None, list[CleanupTool]]] = [(t, None, []) for t in own]
    tail: list[tuple[CleanupTool, str | None, list[CleanupTool]]] = []
    for p, t in plugins.placed_tools():
        home = p.id if p.place == "cleanup" else None
        gone = [o for o in own if o.id in t.replaces and any(x[0] is o for x in out)]
        if not gone:
            tail.append((t, home, []))
            continue
        at = next(i for i, x in enumerate(out) if x[0] is gone[0])
        out = [x for x in out if x[0] not in gone]
        out.insert(at, (t, home, gone))
    return out + tail


def shown() -> list[CleanupTool]:
    """The tools the Cleanup view shows, as tabs, in order (_placed)."""
    return [t for t, _home, _with in _placed()]


def get(tool_id: str) -> CleanupTool | None:
    """A tool shown, or one of Pomona's own that a plugin's tool replaces (still the owner of its job kinds)."""
    return next((t for t in [*shown(), *REGISTRY.tools()] if t.id == tool_id), None)


def view(ctx: Context | None = None) -> list[JSONObject]:
    """GET /api/cleanup: each tool shown, in order. A plugin's tool that replaces some of Pomona's own lists them
    ("with": their id, ui and title, drawn under its own screen) and counts their badges and job kinds as its own; a
    tool of a plugin placed in Cleanup names it ("plugin") and counts its plans waiting for Go."""
    ctx = ctx or Context()
    out = []
    for t, home, gone in _placed():
        e = _entry(t, ctx)
        if gone:
            more = [_entry(o, ctx) for o in gone]
            e["with"] = [{"id": m["id"], "ui": m["ui"], "title": m["title"]} for m in more]
            e["badge"] = int(e["badge"]) + sum(int(m["badge"]) for m in more)
            e["jobs"] = [*e["jobs"], *(j for m in more for j in m["jobs"])]
        if home:
            e["plugin"] = home
            e["badge"] = int(e["badge"]) + max(0, int(ctx.waiting.get(home, 0)))
        out.append(e)
    return out
