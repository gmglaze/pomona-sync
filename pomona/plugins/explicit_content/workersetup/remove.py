"""Remove: the worker folder Set up audio scan made, deleted as the explicit_remove_worker job (Settings' Remove
button, after a confirm that names the folder and its size). Only a folder that carries Pomona's mark is touched,
and only what is inside it; the API refuses it while a scan, a clean or a setup is waiting or running.

Everything but the mark goes first, one top-level part at a time (a cancel stops between parts), then the mark, then
the folder itself, if nothing else appeared in it. A removal cut short leaves the mark, so the folder is still
Pomona's and Remove (or Set up again) can finish it. Once the folder is gone, the worker settings that pointed
inside it are cleared and the audio scan is switched off (settings.clear); the ffmpeg folder is left alone."""

from .... import config
from . import layout, settings
from .context import Ctx
from .errors import Cancelled, SetupError
from .job import Outcome

NOT_OURS = "{root} isn't a folder Pomona made (it has no pomona-worker.json), so nothing in it was removed."


def check(lay: layout.Layout) -> None:
    """What the API checks before it queues a removal: a worker folder Pomona made."""
    if not lay.root.exists():
        raise ValueError(f"there is no audio worker in {lay.root} to remove")
    if not layout.owned(lay):
        raise ValueError(NOT_OURS.format(root=lay.root))


def _parts(lay: layout.Layout) -> list[str]:
    """What the folder holds, the mark left out: its biggest parts last, so a cancel is quick to come to."""
    return sorted(
        (p.name for p in lay.root.iterdir() if p.name != layout.MARK), key=lambda n: (n in ("venv", "models"), n)
    )


def _remove_parts(ctx: Ctx, freed: list[int]) -> None:
    lay = ctx.layout
    for name in _parts(lay):
        ctx.check()
        part = lay.root / name
        n = layout.size_of(part)
        ctx.say(f"Removing {name} ({layout.size_text(n)})")
        try:
            layout.remove(lay, part)
        except PermissionError as e:
            raise SetupError(
                f"{e.filename or name} is in use, so the worker isn't fully removed. Close what uses it, then press "
                "Remove again."
            ) from e
        freed.append(n)


def run(ctx: Ctx) -> Outcome:
    lay = ctx.layout
    freed: list[int] = []
    if lay.root.exists() and not layout.owned(lay):
        raise SetupError(NOT_OURS.format(root=lay.root))
    ctx.say(f"Removing the audio worker in {lay.root}")
    if lay.root.exists():
        try:
            _remove_parts(ctx, freed)
        except Cancelled:
            ctx.say("Cancelled. What's left is still marked as Pomona's, so Remove can finish it later")
            return Outcome(None, {"folder": str(lay.root), "freed": sum(freed), "cancelled": True})
        lay.mark.unlink(missing_ok=True)
        try:
            lay.root.rmdir()
        except OSError:
            ctx.say(f"{lay.root} isn't empty: something else was put there, so it was left")
    ctx.say(f"Removed: {layout.size_text(sum(freed))} freed")
    cleared = settings.clear(lay)
    if cleared:
        ctx.say(
            "Settings: the worker's Python, script and model folder are cleared, and the audio scan is switched off"
        )
    if any(config.settings().get(k) for k in settings.KEYS):
        ctx.say("Settings: the worker settings that name your own worker are left as they are")
    return Outcome(
        "PASS", {"folder": str(lay.root), "freed": sum(freed), "settings_cleared": cleared, "cancelled": False}
    )
