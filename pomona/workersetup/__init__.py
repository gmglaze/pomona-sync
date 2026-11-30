"""Set up audio scan: the explicit-content audio worker (tools/explicit_worker.py, pomona/explicit/worker.py) set up
for the user by one button in Settings, in a folder Pomona owns: %LOCALAPPDATA%\\Pomona\\worker. It runs as the
explicit_setup job (jobs/kinds/explicit_setup.py), a local job on the explicit thread that Activity shows step by
step and that can be cancelled; every step is skipped when it is already done, so it is safe to run again.

  layout.py    where everything goes, the files the app ships for it (the lock, the worker script) and the mark that
               makes the folder Pomona's (nothing in a folder without it is ever changed)
  seams.py     the outside world behind thin seams the tests replace: running a program, opening an https address,
               finding a program on PATH, the environment, the worker's ping
  context.py   one run's folder, seams, progress, cancel, settings and request
  pythons.py   step 1: a 64-bit Python 3.14 (named, from Settings, Pomona's own, or from the Python install manager)
  lockfile.py  the worker's lock: exact pins with their hashes, and nothing else
  packages.py  step 2: the worker's environment and the lock installed with pip --require-hashes
  script.py    step 3: the worker script copied from the app, and refreshed when an update changes it
  ffmpeg.py    step 4: ffmpeg and ffprobe found (Settings' folder, PATH, winget's links), never downloaded
  download.py  one file over https into a .part file, resumable, size-capped, checked against its SHA-256
  models.py    step 5: the pinned models (faster-whisper base and small, Demucs htdemucs)
  settings.py  step 6: the worker settings pointed at it, never over the user's own without their say
  job.py       the steps in order, Test worker on what was made, the job's result
  remove.py    Remove: the folder setup made deleted (only one with the mark), and its settings cleared
  status.py    what the Settings section shows before anything runs
  request.py   what POST /api/explicit_setup and /api/explicit_remove_worker may ask

Nothing downloaded is run, except the wheels pip installs into the worker's own environment, each one checked against
the lock's hashes."""

from collections.abc import Callable

from .. import config
from ..core.models import JSONObject
from . import layout
from .context import Ctx
from .errors import Cancelled, SetupError
from .job import Outcome, run
from .remove import run as remove_worker
from .request import params, remove_params
from .script import refresh
from .seams import Seams
from .status import view

__all__ = [
    "WORKER_JOBS",
    "Cancelled",
    "Ctx",
    "Outcome",
    "Seams",
    "SetupError",
    "context",
    "params",
    "refresh",
    "remove_params",
    "remove_worker",
    "run",
    "view",
]

# The jobs that make or remove the worker, and what the updater says it waits for while one is queued or running
WORKER_JOBS = {"explicit_setup": "the audio scan setup", "explicit_remove_worker": "the audio worker's removal"}


def context(
    p: JSONObject, say: Callable[[str], object], cancelled: Callable[[], bool], seams: Seams | None = None
) -> Ctx:
    """A run for a job's params (request.params made them): the user's worker folder, the settings as they are now."""
    return Ctx(
        layout=layout.default(),
        say=say,
        cancelled=cancelled,
        seams=seams or Seams(),
        settings=config.settings(),
        python=str(p.get("python") or ""),
        replace=p.get("replace") is True,
    )
