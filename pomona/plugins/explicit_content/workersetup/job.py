"""The explicit.setup job's work: the six steps in order, each one skipped when it is already done, so running it again
repairs what is missing and takes what an update of Pomona changed, and nothing else.

  1 Python      pythons.py     a 64-bit Python 3.14 to make the environment from
  2 Packages    packages.py    the environment, and the lock installed with pip --require-hashes
  3 Script      script.py      the worker script copied from the app
  4 ffmpeg      ffmpeg.py      found, never downloaded (without it the rest still goes on)
  5 Models      models.py      each file downloaded and checked against its pin
  6 Settings    settings.py    the worker settings pointed at it (never over the user's own without their say),
                               then Test worker (the worker's ping) on what was made

A step that can't be done stops the job with a SetupError that says why. A cancel stops it where it is: the steps
done stay done, a download keeps its .part file, and the next run carries on from there."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass

from .... import config
from ....core.models import JSONObject
from ..explicit import worker
from . import ffmpeg, layout, models, packages, pythons, script, settings
from .context import Ctx
from .errors import Cancelled


@dataclass(frozen=True)
class Outcome:
    verdict: str | None  # PASS when Test worker passes on what was made and Settings point at it; else CHECK
    result: JSONObject


def _test(ctx: Ctx, ff: ffmpeg.Found | None) -> JSONObject:
    """Test worker on what setup made (whatever Settings say): the worker's own report."""
    lay = ctx.layout
    w = worker.Worker(
        str(lay.venv_python), str(lay.script), str(lay.models), worker.PING_TIMEOUT, ff.folder if ff else ""
    )
    try:
        return ctx.seams.ping(w)
    except worker.WorkerError as e:
        return {"ok": False, "error": str(e)}


def _test_line(t: Mapping[str, object]) -> str:
    if not t.get("ok"):
        return f"Test worker: it didn't answer: {t.get('error')}"
    pk = t.get("packages")
    names = ", ".join(f"{k} {v}" for k, v in pk.items() if v) if isinstance(pk, dict) else ""
    if t.get("ready"):
        return f"Test worker: ready (Python {t.get('python')}; {names})"
    missing = t.get("missing")
    return "Test worker: not ready; missing " + (", ".join(map(str, missing)) if isinstance(missing, list) else "parts")


def _steps(ctx: Ctx, done: dict[str, object]) -> ffmpeg.Found | None:
    layout.claim(ctx.layout)
    py = pythons.step(ctx)
    done["python"] = {"version": py.version, "from": py.source}
    ctx.check()
    done["packages"] = packages.step(ctx, py)
    ctx.check()
    done["script"] = script.step(ctx)
    ff = ffmpeg.step(ctx)
    done["ffmpeg"] = asdict(ff) if ff else None
    ctx.check()
    done["models"] = models.step(ctx)
    ctx.check()
    return ff


def _finish(ctx: Ctx, ff: ffmpeg.Found | None, done: dict[str, object]) -> Outcome:
    lay = ctx.layout
    changed, now = settings.apply(lay, ctx.replace, ff)
    if changed:
        ctx.say("Settings: the worker's Python, script and model folder now point at it")
    else:
        ctx.say(f"Settings: left as they are, since they name your own worker; Pomona's is ready in {lay.root}")
    t = _test(ctx, ff)
    ctx.say(_test_line(t))
    ready = changed and t.get("ok") is True and t.get("ready") is True
    switched = ready and now.get("explicit_scan") is not True
    if switched:
        config.save_settings({"explicit_scan": True})
        ctx.say("Settings: the audio scan is switched on")
    done.update(settings="pointed at it" if changed else "left as they were", scan_switched_on=switched, test=t)
    return Outcome("PASS" if ready else "CHECK", {**done, "cancelled": False})


def run(ctx: Ctx) -> Outcome:
    done: dict[str, object] = {"folder": str(ctx.layout.root)}
    ctx.say(f"Setting up the audio scan in {ctx.layout.root}: 6 steps; a step already done is skipped")
    try:
        ff = _steps(ctx, done)
    except Cancelled:
        ctx.say("Cancelled. What was done is kept, and setting up again carries on from there")
        return Outcome(None, {**done, "cancelled": True})
    return _finish(ctx, ff, done)
