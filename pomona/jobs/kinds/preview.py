"""preview: what sending an album folder would do, without the iPod: the checks, the cleaned tags and the plan, made
against the newest copy of its iPod's database (jobs.latest_db: the job's iPod, else the main one). params as for
send. The result is what the review sheet shows (album.review), with the concerns an import would stop for
(jobs.concerns)."""

import shutil
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from ... import config, jobs
from ...core.atcsync import SyncError
from ...devices import main
from .. import album, concerns
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager


def run(manager: Manager, job: Job) -> dict[str, object]:
    src = Path(job.params["folder"])
    if not src.is_dir():
        raise SyncError(f"not a folder: {src}")
    dbdir = jobs.latest_db(job.udid or main.main()[0])
    work = config.WORK / "preview" / f"{job.id}"
    prep = album.prepare(job, src, work, partial(jobs.library_genre, dbdir) if dbdir else None, job.say)
    _ip_rows, pl = album.plan_against(job, prep, dbdir, job.params.get("remove_missing", False))
    found = concerns.concerns(pl, prep.checks, partial=prep.partial)
    result = album.review(job, prep, pl, src, dbdir.name if dbdir else None, found)
    shutil.rmtree(work, ignore_errors=True)
    verb = {"new": "new album", "update": "already on the iPod"}[pl["mode"]]
    if old := pl.get("renamed_from"):
        verb = f"renamed from '{old['album']}' on the iPod"
    rep = prep.rep
    job.say(f"'{rep['album']}' by {rep['album_artist']}: {len(prep.rows)} tracks, {verb}; plan {pl['counts']}")
    job.verdict = "READY"
    return result
