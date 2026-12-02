"""Step 3: the worker script, copied from the app into the worker folder. An update of Pomona can change the script
(the protocol and the worker change together), so the copy is refreshed whenever it differs from the app's: by every
setup, and before each use of the worker when Settings name Pomona's own copy (refresh, from explicit/service.py).
A script anywhere else is the user's, and is never touched."""

import logging
from collections.abc import Mapping
from pathlib import Path

from ....core import fsutil
from . import layout
from .context import Ctx
from .errors import SetupError

log = logging.getLogger(__name__)


def _differs(src: Path, dst: Path) -> bool:
    try:
        return dst.read_bytes() != src.read_bytes()
    except FileNotFoundError:
        return True


def step(ctx: Ctx) -> str:
    src = layout.shipped_script()
    if src is None:
        raise SetupError("This copy of Pomona doesn't include the worker script (explicit_worker.py).")
    if not _differs(src, ctx.layout.script):
        ctx.say("Worker script: up to date")
        return "up to date"
    fsutil.atomic_copy(src, ctx.layout.script)
    ctx.say("Worker script: copied")
    return "copied"


def current(lay: layout.Layout) -> bool | None:
    """Whether the worker folder's script is the app's (None: there is no copy, or the app has none)."""
    src = layout.shipped_script()
    if src is None or not lay.script.is_file():
        return None
    return not _differs(src, lay.script)


def refresh(settings: Mapping[str, object], lay: layout.Layout | None = None) -> bool:
    """Before the worker runs: when Settings name the script in Pomona's own worker folder and the app's copy is
    different (an update changed it), put the app's in its place. Returns whether it did; a failure is logged and the
    old copy stays."""
    lay = lay or layout.default()
    if str(settings.get("explicit_worker") or "") != str(lay.script) or not layout.owned(lay):
        return False
    src = layout.shipped_script()
    try:
        if src is None or not _differs(src, lay.script):
            return False
        fsutil.atomic_copy(src, lay.script)
    except OSError as e:
        log.warning("the worker script in %s was not refreshed: %s", lay.root, e)
        return False
    log.info("the worker script in %s was refreshed from this version of Pomona", lay.root)
    return True
