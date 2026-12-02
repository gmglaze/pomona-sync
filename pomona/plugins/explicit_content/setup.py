"""Explicit content's setup and remove_worker jobs (explicit.setup, explicit.remove_worker; once explicit_setup and
explicit_remove_worker): Set up audio scan and Remove (pomona/workersetup), on the plugin's audio lane like the scans
(so a scan never runs against a worker half made or half removed), cancellable while they run.

setup params {"python": a Python 3.14 to start from, or "", "replace": switch Settings from the user's own worker to
Pomona's}, as workersetup.params checked them. The verdict is PASS when Test worker passes on what was made and
Settings point at it, CHECK when something is left to do (ffmpeg, or Settings that name the user's own worker).

remove_worker params {}: the worker folder removed (only one with Pomona's mark) and the settings that pointed into it
cleared; PASS when it is gone."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from ... import workersetup
from ...core.atcsync import SyncError
from ...jobs.model import Job

if TYPE_CHECKING:
    from ...jobs.manager import Manager


def _run(job: Job, work: Callable[[workersetup.Ctx], workersetup.Outcome]) -> dict[str, object]:
    ctx = workersetup.context(job.params, job.say, lambda: job.cancelled)
    try:
        out = work(ctx)
    except workersetup.SetupError as e:  # the message is the user's: no traceback in the report
        raise SyncError(str(e)) from e
    job.verdict = out.verdict
    return out.result


def run(manager: Manager, job: Job) -> dict[str, object]:
    return _run(job, workersetup.run)


def remove(manager: Manager, job: Job) -> dict[str, object]:
    return _run(job, workersetup.remove_worker)
