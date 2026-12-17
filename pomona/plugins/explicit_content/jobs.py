"""Explicit content's scan, clean and mark jobs (explicit.scan, explicit.clean, explicit.mark; once explicit_scan,
explicit_clean and explicit_mark): the explicit-content pipeline (explicit/) on the plugin's audio lane, one at
a time beside the previews (an audio scan can take minutes a song).

scan params {"folder", "files"?, "rescan"?}: S1 to S7 for each MP3 of the folder (or the files named in it), writing
each track's record. Without the audio worker each track stops after S2 ("audio scan not set up"). A track already
scanned is left as it is unless rescan is set (decisions carry over to the same words).

clean params {"tracks"?: [sha, ...]}: S8 and S9 for the tracks named, or every approved one: the clean copy rendered,
checked, tagged (" CLEAN", ITUNESADVISORY 2) and installed beside the original, which is marked EXPLICIT and moves
into _to_delete with its tags backed up in this job's tag backup folder (so `pomona restore-tags <uid>` puts it back).

mark params {"tracks": [sha, ...]}: each track kept explicit (Keep explicit in the listening queue, which queues this
job) marked EXPLICIT where it is: title, file name and ITUNESADVISORY 1, its old tags backed up in this job's tag
backup folder. No worker needed.

All three can be cancelled while they run: the worker is stopped and the job ends after the track it was on. Clean
and mark wait while a send of the track's folder runs, since its write-back rewrites the same files."""

import logging
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import jobs
from ...core.atcsync import SyncError
from ...jobs.model import Job
from .explicit import install, pipeline, service
from .explicit.progress import ScanProgress
from .explicit.record import TrackRecord, needs_decision, waiting
from .explicit.worker import WorkerCancelled, WorkerError

if TYPE_CHECKING:
    from ...jobs.manager import Manager

log = logging.getLogger(__name__)
HOLD_POLL = 2.0  # seconds between looks at a send of the same folder


def _files(params: dict[str, Any]) -> list[Path]:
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
    todo = [c for c in cands if needs_decision(c)] if waiting(rec) else []
    words = ", ".join(f"{c['masked']} {c['t0']:.1f}s" for c in todo[:6])
    if todo:
        return f"{rec['name']}: {len(todo)} to listen to ({words})"
    return f"{rec['name']}: {'kept explicit' if rec['state'] == 'kept' else rec['state']}"


def _hold_for_sends(manager: Manager | None, job: Job, folder: Path) -> None:
    """Wait while a send or replace of this folder runs: its write-back rewrites the files this job changes."""
    if manager is None:
        return
    key = os.path.normcase(os.path.normpath(folder))
    said = False
    while not job.cancelled:
        busy = [
            j
            for j in manager.list_jobs()
            if j.kind in ("send", "replace")
            and j.state == "running"
            and os.path.normcase(os.path.normpath(_folder_of(j.params))) == key
        ]
        if not busy:
            return
        if not said:
            job.say(f"waiting for {busy[0].title} to finish: it writes to the same folder")
            said = True
        time.sleep(HOLD_POLL)


def _folder_of(params: dict[str, Any]) -> str:
    """The album folder a send (its folder) or a replace (its file's folder) writes to."""
    if params.get("folder"):
        return str(params["folder"])
    return str(Path(str(params["file"])).parent) if params.get("file") else ""


def _length(f: Path) -> float:
    """A song's length in seconds, for how much of a scan job it is (0 when it can't be read: a typical song)."""
    from mutagen import MutagenError
    from mutagen.mp3 import MP3

    try:
        info = MP3(f).info
        return float(info.length or 0.0) if info is not None else 0.0
    except (OSError, MutagenError, ValueError) as e:
        log.debug("no length for %s: %s: %s", f.name, type(e).__name__, e)
        return 0.0


def scan(manager: Manager, job: Job) -> dict[str, object]:
    files = _files(job.params)
    job.tracks = len(files)
    ctx = service.context(job.say, lambda: job.cancelled)
    # Activity's % and the album tile's (explicit/progress.py), with the song it is on for that song's own chip
    sp = ScanProgress(
        [_length(f) for f in files],
        lambda f: job.set_progress(f, files[min(sp.song, len(files) - 1)].name if files else None, sp.within),
    )
    ctx.progress = sp.stage
    for p in ctx.pol.problems:
        job.say(f"rules: {p}")
    plural = "s" if len(files) != 1 else ""
    job.say(f"scanning {len(files)} song{plural} for explicit words" + ("" if ctx.worker else f" ({ctx.worker_note})"))
    out: list[dict[str, object]] = []
    review = failed = 0
    for n, f in enumerate(files):
        if job.cancelled:
            job.say("cancelled")
            break
        sp.song_start(n)
        try:
            rec = pipeline.scan_track(ctx, f, rescan=bool(job.params.get("rescan")))
        except WorkerCancelled:
            job.say("cancelled; the worker was stopped")
            break
        except (OSError, ValueError) as e:
            job.say(f"{f.name}: {type(e).__name__}: {e}")
            out.append({"file": f.name, "error": f"{type(e).__name__}: {e}"})
            failed += 1
            sp.song_done(n)
            continue
        sp.song_done(n)
        job.say(_line(rec))
        todo = waiting(rec)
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


def clean(manager: Manager, job: Job, settings: Mapping[str, object] | None = None) -> dict[str, object]:
    ctx = service.context(job.say, lambda: job.cancelled)
    ctx.keep_original = (settings or {}).get("clean_arrives") == "keep"  # "When a clean version arrives": Keep both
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
        before = rec.get("output")  # cleaned before: its clean copy's folder is the album's
        _hold_for_sends(manager, job, Path(before["file"] if before else rec["file"]).parent)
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
        if before and out and out.get("replaced"):
            job.say(f"{rec['name']}: made {Path(out['file']).name} again; the copy it replaced is in _to_delete")
        else:
            where = "stays in the album" if out and out.get("original_kept") else "is in _to_delete"
            name = Path(out["file"]).name if out else ""
            job.say(f"{rec['name']}: installed {name}; the original {where}, marked EXPLICIT")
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


def mark(manager: Manager | None, job: Job) -> dict[str, object]:
    shas = service.to_mark(job.params)
    job.tracks = len(shas)
    backup = jobs.tag_backup_dir(job)
    marked: list[dict[str, object]] = []
    failed: list[dict[str, object]] = []
    for sha in shas:
        rec = service.store().load(sha)
        if rec is not None:
            _hold_for_sends(manager, job, Path(rec["file"]).parent)
        if job.cancelled:
            job.say("cancelled")
            break
        name = rec["name"] if rec else sha[:12]
        try:
            done = service.mark_kept(sha, backup, job.uid)
        except (install.InstallError, OSError, ValueError) as e:
            job.say(f"{name}: not marked EXPLICIT: {e}")
            failed.append({"sha": sha, "file": name, "error": str(e)})
            continue
        if done is None:
            job.say(f"{name}: nothing to mark (marked already, or no longer kept explicit)")
            continue
        now = Path(done["file"]).name
        if not done["changed"]:
            job.say(f"{name}: carries EXPLICIT already")
        else:
            job.say(f"{name}: marked EXPLICIT" + (f", now {now}" if now != name else ""))
        marked.append({"sha": sha, "file": done["file"], "changed": done["changed"]})
    wrote = any(m["changed"] for m in marked)
    if wrote:
        job.say(f"the old tags are kept in {backup}; pomona restore-tags {job.uid} puts them back")
    job.verdict = "CHECK" if failed else "PASS"
    return {"marked": marked, "failed": failed, "tag_backup": str(backup) if wrote else None}
