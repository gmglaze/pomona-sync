"""explicit_scan and explicit_clean: the explicit-content pipeline (pomona/explicit) as local jobs, one at a time on
their own thread beside the previews (an audio scan can take minutes a song).

explicit_scan params {"folder", "files"?, "rescan"?}: S1 to S7 for each MP3 of the folder (or the files named in it),
writing each track's record. Without the audio worker each track stops after S2 ("audio scan not set up"). A track
already scanned is left as it is unless rescan is set (decisions carry over to the same words).

explicit_clean params {"tracks"?: [sha, ...]}: S8 and S9 for the tracks named, or every approved one: the clean copy
rendered, checked, tagged (" CLEAN", ITUNESADVISORY 2) and installed beside the original, which moves into _to_delete
with its tags backed up in this job's tag backup folder (so `pomona restore-tags <uid>` moves it back).

Both can be cancelled while they run: the worker is stopped and the job ends after the track it was on."""

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from ... import jobs
from ...core.atcsync import SyncError
from ...explicit import install, pipeline, service
from ...explicit.record import TrackRecord, needs_decision
from ...explicit.worker import WorkerCancelled, WorkerError
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager

log = logging.getLogger(__name__)


def _files(params: dict) -> list[Path]:
    folder = Path(params["folder"])
    if not folder.is_dir():
        raise SyncError(f"not a folder: {folder}")
    if params.get("files"):
        files = [folder / f for f in params["files"]]
        missing = [f.name for f in files if not f.is_file()]
        if missing:
            raise SyncError(f"not in {folder.name}: {', '.join(missing)}")
        return files
    return sorted(p for p in folder.glob("*.mp3") if p.is_file())


def _line(rec: TrackRecord) -> str:
    """One track's outcome for the job's log: its state and counts, masked words only."""
    cands = rec["candidates"]
    if rec["state"] == "needs_worker":
        lyr = rec.get("lyrics")
        strong = lyr["totals"].get("strong", 0) if lyr else 0
        song = rec.get("song")
        apple = song["apple"]["explicitness"] if song and song["apple"] else "no Apple match"
        return f"{rec['name']}: Apple {apple}; lyrics {strong} strong word(s); {rec['note']}"
    if rec["state"] == "failed":
        return f"{rec['name']}: {rec['note']}"
    todo = [c for c in cands if needs_decision(c)]
    words = ", ".join(f"{c['masked']} {c['t0']:.1f}s" for c in todo[:6])
    if todo:
        return f"{rec['name']}: {len(todo)} to listen to ({words})"
    return f"{rec['name']}: {rec['state']}"


def scan(manager: "Manager", job: Job) -> dict[str, object]:
    files = _files(job.params)
    job.tracks = len(files)
    ctx = service.context(job.say, lambda: job.cancelled)
    for p in ctx.pol.problems:
        job.say(f"rules: {p}")
    plural = "s" if len(files) != 1 else ""
    job.say(f"scanning {len(files)} song{plural} for explicit words" + ("" if ctx.worker else f" ({ctx.worker_note})"))
    out: list[dict[str, object]] = []
    review = failed = 0
    for f in files:
        if job.cancelled:
            job.say("cancelled")
            break
        try:
            rec = pipeline.scan_track(ctx, f, rescan=bool(job.params.get("rescan")))
        except WorkerCancelled:
            job.say("cancelled; the worker was stopped")
            break
        except (OSError, ValueError) as e:
            job.say(f"{f.name}: {type(e).__name__}: {e}")
            out.append({"file": f.name, "error": f"{type(e).__name__}: {e}"})
            failed += 1
            continue
        job.say(_line(rec))
        todo = sum(1 for c in rec["candidates"] if needs_decision(c))
        review += todo
        failed += rec["state"] == "failed"
        out.append(
            {
                "file": f.name,
                "sha": rec["sha"],
                "state": rec["state"],
                "note": rec["note"],
                "candidates": len(rec["candidates"]),
                "to_review": todo,
            }
        )
    job.verdict = "CHECK" if failed else "READY" if review else "PASS"
    return {"tracks": out, "to_review": review, "failed": failed, "audio_scan": ctx.worker is not None}


def clean(manager: "Manager", job: Job) -> dict[str, object]:
    ctx = service.context(job.say, lambda: job.cancelled)
    if ctx.worker is None:
        raise SyncError(f"no clean copies made: {ctx.worker_note}")
    recs = service.clean_targets(job.params)
    job.tracks = len(recs)
    if not recs:
        job.verdict = "PASS"
        job.say("no approved tracks to make clean copies of")
        return {"installed": [], "failed": []}
    backup = jobs.tag_backup_dir(job)
    installed, failed = [], []
    for rec in recs:
        if job.cancelled:
            job.say("cancelled")
            break
        try:
            done = pipeline.clean_track(ctx, rec, backup)
        except WorkerCancelled:
            job.say("cancelled; the worker was stopped")
            break
        except (WorkerError, install.InstallError, OSError, ValueError) as e:
            job.say(f"{rec['name']}: not cleaned: {e}")
            rec["note"] = f"clean copy not made: {e}"
            ctx.store.save(rec)
            failed.append({"sha": rec["sha"], "file": rec["name"], "error": str(e)})
            continue
        out = done.get("output")
        job.say(f"{rec['name']}: installed {Path(out['file']).name if out else ''}; the original is in _to_delete")
        installed.append(
            {
                "sha": rec["sha"],
                "file": out["file"] if out else None,
                "moved_to": out["original_moved_to"] if out else None,
            }
        )
    if installed:
        job.say(f"the originals' tags are kept in {backup}; pomona restore-tags {job.uid} puts them back")
    job.verdict = "CHECK" if failed else "PASS"
    return {"installed": installed, "failed": failed, "tag_backup": str(backup) if installed else None}
