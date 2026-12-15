"""unzip: a zip dropped on the window (or listed in the New view), extracted and imported. A local job: the zip is
extracted into a new folder named after it (pomona/zips.py: in Auto-import's incoming folder when it is on, else
Pomona's unzipped folder),
then each album folder in it is imported as a drop's would be (drops.import_job), for the iPod the drop was for.
params {"zip": path, "udid": the iPod's UDID ("" for the default)}. The zip itself is kept."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ... import drops, zips
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager


def run(manager: Manager, job: Job) -> dict[str, object]:
    src = Path(str(job.params["zip"]))
    parent, where = zips.destination()
    job.say(f"extracting {src.name} into {where}")
    folder = zips.extract(src, parent, job.say, cancelled=lambda: job.cancelled)
    albums = zips.album_dirs(folder, drops.MAX_DEPTH)[: drops.MAX_ALBUMS]
    udid = str(job.params.get("udid") or "")
    queued = []
    for a in albums:
        j = drops.import_job({"folder": str(a)}, a.name)
        if j.device or j.kind == "preview":
            j.udid = udid
        manager.submit(j)
        queued.append(j.id)
    job.say(f"{len(albums)} album folder(s) to import: {', '.join(a.name for a in albums)}")
    job.verdict = "PASS"
    return {"folder": str(folder), "albums": [str(a) for a in albums], "jobs": queued}
