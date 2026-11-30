"""explicit_setup: Set up audio scan (pomona/workersetup) as a local job, on the explicit thread like the scans (so a
scan never runs against a worker half made), cancellable while it runs.

params {"python": a Python 3.14 to start from, or "", "replace": switch Settings from the user's own worker to
Pomona's}, as workersetup.params checked them. The verdict is PASS when Test worker passes on what was made and
Settings point at it, CHECK when something is left to do (ffmpeg, or Settings that name the user's own worker)."""

from typing import TYPE_CHECKING

from ... import workersetup
from ...core.atcsync import SyncError
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager


def run(manager: Manager, job: Job) -> dict[str, object]:
    ctx = workersetup.context(job.params, job.say, lambda: job.cancelled)
    try:
        out = workersetup.run(ctx)
    except workersetup.SetupError as e:  # the message is the user's: no traceback in the report
        raise SyncError(str(e)) from e
    job.verdict = out.verdict
    return out.result
