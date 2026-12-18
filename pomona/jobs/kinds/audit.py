"""audit: the mp3tag / Desiccate replacement for library folders: check (and with write=True fix in place) every album
folder against the tag policy. Offline unless full=True (Apple's catalogue and the lyrics screen add titles and
explicit flags). params: folder, recursive, write, full."""

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict

from ... import config, jobs
from ...core import albumcheck, tagclean, tagwriteback
from ...core.atcsync import SyncError
from ...core.models import CleanReport, JSONObject
from ...core.trackfiles import TrackFiles
from .. import album
from ..model import Job

if TYPE_CHECKING:
    from ..manager import Manager

log = logging.getLogger(__name__)


class _Folder(TypedDict):
    """One album folder in an audit's result."""

    folder: str
    songs: int
    changed: list[dict[str, object]]  # the songs that need changes: file, out_file, changes
    problem: str | None
    skipped: NotRequired[str]  # why its tags weren't written (the folder is kept, jobs/album.kept_skip)
    album: NotRequired[str]
    album_artist: NotRequired[str]
    warnings: NotRequired[list[str]]
    written: NotRequired[int]


def _quiet(m: str) -> None:
    pass


def run(manager: Manager, job: Job) -> dict[str, object]:
    root = Path(job.params["folder"])
    if not root.is_dir():
        raise SyncError(f"not a folder: {root}")
    rules, write = _rules(job), job.params.get("write")
    folders = [root] if not job.params.get("recursive") else sorted({p.parent for p in root.rglob("*.mp3")})
    folders = [f for f in folders if any(f.glob("*.mp3"))]
    job.tracks = sum(len(list(f.glob("*.mp3"))) for f in folders)
    job.say(_intro(job, folders, write))
    out: list[_Folder] = []
    totals = {"folders": len(folders), "songs": 0, "songs_changed": 0, "problems": 0, "written": 0}
    for i, src in enumerate(folders, 1):
        entry = _folder(job, src, config.WORK / "audit" / f"{job.id}_{i}", rules, totals)
        totals["songs"] += entry["songs"]
        totals["songs_changed"] += len(entry["changed"])
        job.say(f"  {src.name}: " + _outcome(entry, write))
        out.append(entry)
    job.say(_summary(job, totals, write))
    job.verdict = "PASS" if not totals["problems"] and (write or not totals["songs_changed"]) else "CHECK"
    return {"totals": totals, "folders": out, "policy_version": tagclean.POLICY_VERSION}


def _intro(job: Job, folders: list[Path], write: object) -> str:
    return (
        f"{'fixing' if write else 'checking'} {len(folders)} "
        f"album folder{'s' if len(folders) != 1 else ''}, "
        f"{job.tracks} songs, against tag policy v{tagclean.POLICY_VERSION}"
        + ("" if job.params.get("full") else " (offline)")
    )


def _summary(job: Job, totals: dict[str, int], write: object) -> str:
    return (
        f"{totals['songs_changed']} of {totals['songs']} songs need changes in {totals['folders']} folders; "
        f"{totals['problems']} folder(s) with a problem"
        + (f"; {totals['written']} songs fixed, old tags saved in {jobs.tag_backup_dir(job)}" if write else "")
    )


def _rules(job: Job) -> JSONObject:
    rules = config.rules()
    if not job.params.get("full"):
        rules = {
            **rules,
            "catalog": {**rules.get("catalog", {}), "enabled": False},
            "lyrics_check": {"enabled": False},
        }
    return rules


def _folder(job: Job, src: Path, work: Path, rules: JSONObject, totals: dict[str, int]) -> _Folder:
    """One album folder: what the cleaner would change, and with write=True those changes written back."""
    entry: _Folder = {"folder": str(src), "songs": 0, "changed": [], "problem": None}
    try:
        if work.exists():
            shutil.rmtree(work)
        files = TrackFiles()  # each song read once, for the checks, the cleaner and the write-back
        opts, _ = albumcheck.decide(
            src,
            rules,
            cache_dir=config.CACHE,
            log=_quiet,
            store=files,
            policy=album.policy_lookup(src),
            contributors=album.contributors(),
        )
        rep = tagclean.clean_album(src, work, opts, files)
        entry["album"], entry["album_artist"] = rep["album"], rep["album_artist"]
        entry["songs"] = len(rep["tracks"])
        _changes(entry, rep)
        if job.params.get("write") and entry["changed"] and (why := album.kept_skip(job, src)):
            entry["skipped"] = why
        elif job.params.get("write") and entry["changed"]:
            _write(job, entry, rep, work, src, totals, files)
    except Exception as e:  # broad on purpose: one folder's problem is its entry's, and the audit goes on to the next
        entry["problem"] = f"{type(e).__name__}: {e}"
        totals["problems"] += 1
        log.info("audit of %s: %s", src.name, entry["problem"], exc_info=not isinstance(e, OSError))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return entry


def _changes(entry: _Folder, rep: CleanReport) -> None:
    for t in rep["tracks"]:
        ch = [c for c in t["changes"] if not c.startswith("WARNING")]
        if ch:
            entry["changed"].append({"file": t["file"], "out_file": t["out_file"], "changes": ch})
        warn = [c for c in t["changes"] if c.startswith("WARNING")]
        if warn:
            entry.setdefault("warnings", []).append(f"{t['file']}: {'; '.join(warn)}")


def _write(
    job: Job, entry: _Folder, rep: CleanReport, work: Path, src: Path, totals: dict[str, int], files: TrackFiles
) -> None:
    """Only the files that change are written back; a write-back that stops is the folder's problem."""
    names = {t["out_file"]: t["file"] for t in rep["tracks"]}
    for t in rep["tracks"]:
        if not any(c["file"] == t["file"] for c in entry["changed"]):
            (work / t["out_file"]).unlink()
    try:
        wb = tagwriteback.write_back(work, src, jobs.tag_backup_dir(job), names=names, log=_quiet, files=files)
    except tagwriteback.WriteBackError as e:
        wb = e.done
        entry["problem"] = f"write-back stopped: {e}"
        totals["problems"] += 1
    entry["written"] = sum(1 for w in wb if w.get("verified"))
    totals["written"] += entry["written"]


def _outcome(entry: _Folder, write: object) -> str:
    if entry["problem"]:
        return f"PROBLEM {entry['problem']}"
    return f"{len(entry['changed'])} of {entry['songs']} songs need changes" + (
        f", {entry.get('written', 0)} fixed" if write else ""
    )
