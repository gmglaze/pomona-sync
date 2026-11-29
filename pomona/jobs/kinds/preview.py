"""preview: what sending an album folder would do, without the iPod: the checks, the cleaned tags and the plan, made
against the latest backup of the iPod's database. params as for send."""

import base64
import shutil
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from ... import config, jobs, library
from ...core import cover
from ...core.atcsync import SyncError
from ...core.models import SendTrack
from .. import album
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager

QUIET_CHANGES = ("removed GEOB", "removed PRIV", "removed MCDI")  # hidden tags every file sheds; not worth showing


def run(manager: "Manager", job: Job) -> dict[str, object]:
    src = Path(job.params["folder"])
    if not src.is_dir():
        raise SyncError(f"not a folder: {src}")
    dbdir = jobs.latest_backup()
    work = config.WORK / "preview" / f"{job.id}"
    prep = album.prepare(job, src, work, partial(jobs.library_genre, dbdir) if dbdir else None, job.say)
    _ip_rows, pl = album.plan_against(job, prep, dbdir, job.params.get("remove_missing", False))
    rep, rows, checks = prep.rep, prep.rows, prep.checks
    art = _cover(rows)
    tracks = _tracks(prep)
    shutil.rmtree(work, ignore_errors=True)
    verb = {"new": "new album", "update": "already on the iPod"}[pl["mode"]]
    job.say(f"'{rep['album']}' by {rep['album_artist']}: {len(rows)} tracks, {verb}; plan {pl['counts']}")
    job.verdict = "READY"
    return {
        "folder": str(src),
        "files": job.params.get("files") or None,
        "album": rep["album"],
        "album_artist": rep["album_artist"],
        "genre": rep["genre"],
        "year": rep["year"],
        "cover": art,
        "tracks": tracks,
        "plan": pl,
        "checks": {k: checks.get(k) for k in ("flags", "notes", "titles", "explicit")},
        "catalog": cat.get("collection") if (cat := checks.get("catalog")) else None,
        "snapshot_from": dbdir.name if dbdir else None,
    }


def _cover(rows: list[SendTrack]) -> str | None:
    """The album's cover as the window shows it: the first cleaned copy's front cover, as a small data URL."""
    for r in rows:
        data = cover.front_cover(Path(r["path"]).read_bytes())
        if data:
            return "data:image/jpeg;base64," + base64.b64encode(library._thumb(data, 300)).decode()
    return None


def _tracks(prep: album.Prepared) -> list[dict[str, object]]:
    changes = {t["out_file"]: [c for c in t["changes"] if not c.startswith(QUIET_CHANGES)] for t in prep.rep["tracks"]}
    return [
        {
            "n": r["track"],
            "title": r["title"],
            "artist": r["artist"],
            "ms": r["total_time_ms"],
            "kbps": r["bit_rate"],
            "file": prep.names.get(Path(r["path"]).name, Path(r["path"]).name),
            "changes": changes.get(Path(r["path"]).name, []),
        }
        for r in prep.rows
    ]
