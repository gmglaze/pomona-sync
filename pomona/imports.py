"""Imports: the history of what each import changed, and which ones wait for the owner.

An import is a send job: one an import made (params "auto": true, see jobs/kinds/send.py and jobs/concerns.py), one
sent from the review sheet, the command line or a script. The history is read from the send jobs' reports
(reports/send_<uid>.json, kept 90 days by housekeeping.py) and the sends still queued or running, newest first.

  entries(manager)        one line per import: when, which folder and album, the outcome, the plan's counts, and
                          whether it needs the owner (attention) and why
  detail(manager, uid)    one import in full: per song the plan's action and reasons, the tag changes written back,
                          the file renamed, where its old tags were saved; the log, the problems, the review, and
                          who matched its album when a plugin did (match)
  dismiss(manager, uid)   the owner has seen one that needed them: it no longer does
  attention(manager)      how many imports need the owner, for the window's status

Only an import (auto) can need the owner: one stopped for review (REVIEW), one that failed, or one whose read-back
did not match (CHECK). It stops needing them when dismissed, or when the same folder is imported again (or the same
songs of it, or more of them): what happens to that import is what counts now. A dismissal is kept in the import's
report ("dismissed": the time), whose file keeps its age for housekeeping."""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from . import config, jobs
from .core import fsutil
from .jobs import album, concerns

log = logging.getLogger(__name__)

UID = re.compile(r"\d{8}_\d{6}_[0-9a-f]{6}")  # contract C2: YYYYmmdd_HHMMSS_<6 hex>
LIMIT = 150  # imports listed, newest first
COUNTED = ("add", "update", "replace", "remove", "same", "keep")
NEEDS_OWNER = ("review", "failed", "check")


class Entry(TypedDict):
    """One import in the history list."""

    uid: str
    job: int | None  # its id this run (for /api/jobs/<id>), None for one from an earlier run
    created: float | None
    finished: float | None
    folder: str
    files: list[str] | None  # a selection of some songs
    album: str | None
    album_artist: str | None
    auto: bool  # an import nobody reviewed first
    plugin: NotRequired[str]  # the plugin that sent it (JobContext.send's params "plugin"), "" for none
    state: str
    verdict: str | None
    outcome: str  # waiting, running, added, updated, renamed, same, review, failed, check, cancelled
    renamed_from: str | None  # the album's old name on the iPod, for an album renamed since it was sent
    counts: dict[str, int]
    reasons: list[str]  # why it needs the owner (or needed them)
    asks: NotRequired[list[str]]  # what the owner can give to settle it: "genre" (concerns' ask)
    dismissed: float | None
    filed: dict[str, str | None] | None  # filing (pomona/filing.py): moved_to, or why it stayed
    match: NotRequired[dict[str, Any] | None]  # who matched its album, when a plugin was asked (albummatch.note)
    ipod: str  # the iPod it was for (its UDID; "" for one from before 1.5.0)
    ipod_name: str
    attention: NotRequired[bool]  # set by entries(): it needs the owner now


def report_path(uid: str) -> Path:
    return fsutil.within(config.REPORTS, f"send_{uid}.json")


def backups_dir(uid: str) -> Path:
    """Where a send's old tags went (contract C3)."""
    return fsutil.within(config.REPORTS, "tag_backups", uid)


def _plan(result: Mapping[str, Any]) -> Mapping[str, Any]:
    return result.get("plan") or (result.get("review") or {}).get("plan") or {}


def outcome(view: Mapping[str, Any]) -> str:
    """What became of an import, in a word the window shows."""
    state, verdict, result = view.get("state"), view.get("verdict"), view.get("result") or {}
    if state in ("queued", "waiting"):
        return "waiting"
    if state in ("running", "failed", "cancelled"):
        return str(state)
    if verdict == "REVIEW":
        return "review"
    if verdict == "CHECK":
        return "check"
    if not result.get("ops"):
        return "same"
    pl = _plan(result)
    if pl.get("renamed_from"):
        return "renamed"
    return "added" if pl.get("mode") == "new" else "updated"


def _match(result: Mapping[str, Any]) -> dict[str, Any] | None:
    """Who matched the import's album (core/albummatch.note), from its report or its review; None when no plugin was
    asked (14 Dec 2026, owner: the import's report and history say when a plugin decided the album and how)."""
    got = result.get("match") or (result.get("review") or {}).get("match")
    return dict(got) if isinstance(got, dict) else None


def summary(uid: str, view: Mapping[str, Any], job_id: int | None = None) -> Entry:
    """One import's line in the history, from its job's view (full) or its report."""
    params, result = view.get("params") or {}, view.get("result") or {}
    rep = result.get("tag_report") or {}
    counts = _plan(result).get("counts") or {}
    out = outcome(view)
    found = concerns.of_job(view) if out in NEEDS_OWNER else []
    return {
        "uid": uid,
        "job": job_id,
        "created": view.get("created"),
        "finished": view.get("finished"),
        "folder": str(params.get("folder") or ""),
        "files": list(params.get("files") or []) or None,
        "album": rep.get("album") or result.get("album"),
        "album_artist": rep.get("album_artist") or result.get("album_artist"),
        "auto": params.get("auto") is True,
        "plugin": str(params.get("plugin") or ""),
        "state": str(view.get("state")),
        "verdict": view.get("verdict"),
        "outcome": out,
        "counts": {k: int(counts[k]) for k in COUNTED if counts.get(k)},
        "renamed_from": (_plan(result).get("renamed_from") or {}).get("album"),
        "reasons": [c["reason"] for c in found],
        "asks": sorted({c["ask"] for c in found if "ask" in c}),
        "dismissed": view.get("dismissed"),
        "filed": result.get("filed") if isinstance(result.get("filed"), dict) else None,
        "match": _match(result),
        "ipod": str(view.get("ipod") or ""),
        "ipod_name": str(view.get("ipod_name") or ""),
    }


# ---- reading the reports ----------------------------------------------------------------------------------------
_cache: dict[Path, tuple[int, int, Entry]] = {}  # report -> (mtime_ns, size, its line): the window polls the list
_cache_lock = threading.Lock()


def _read(p: Path) -> dict[str, Any] | None:
    try:
        rep = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:  # gone since it was listed, being written, or damaged: left out
        log.debug("import report %s not read: %s: %s", p.name, type(e).__name__, e)
        return None
    return rep if isinstance(rep, dict) else None


def _from_disk(p: Path) -> Entry | None:
    try:
        st = p.stat()
    except OSError:
        return None
    with _cache_lock:
        hit = _cache.get(p)
    if hit and hit[:2] == (st.st_mtime_ns, st.st_size):
        return hit[2]
    rep = _read(p)
    if rep is None:
        return None
    e = summary(p.stem[len("send_") :], rep)
    with _cache_lock:
        _cache[p] = (st.st_mtime_ns, st.st_size, e)
    return e


def _all(manager: jobs.Manager) -> list[Entry]:
    """Every import there is a record of, newest first: the sends this run still holds that have no report yet (or
    are still to finish), then the reports on disk."""
    out: dict[str, Entry] = {}
    live: dict[str, int] = {}
    for j in manager.list_jobs():
        if j.kind != "send":
            continue
        live[j.uid] = j.id
        if j.state in jobs.ACTIVE or not report_path(j.uid).exists():
            out[j.uid] = summary(j.uid, j.view(full=True), j.id)
    reports = list(config.REPORTS.glob("send_*.json"))
    for p in reports:
        uid = p.stem[len("send_") :]
        if uid in out or not UID.fullmatch(uid):
            continue
        e = _from_disk(p)
        if e is not None:
            out[uid] = {**e, "job": live.get(uid)}
    with _cache_lock:  # reports housekeeping deleted are forgotten too
        for gone in set(_cache) - set(reports):
            del _cache[gone]
    # newest first: by the time each was made (two made in one second have uids in a random order), then the uid
    return sorted(out.values(), key=lambda e: (e["created"] or 0.0, e["uid"]), reverse=True)


def _covers(newer: Entry, older: Entry) -> bool:
    """Whether a newer import of the same folder takes an older one's place: the whole folder, or the same songs."""
    if newer["outcome"] == "cancelled":
        return False
    return not newer["files"] or (bool(older["files"]) and set(older["files"] or []) <= set(newer["files"]))


def _mark(entries: list[Entry]) -> list[Entry]:
    """Set attention on each entry (newest first): an import that needs the owner, not dismissed, not followed by
    another import of the same songs."""
    newer: dict[str, list[Entry]] = {}
    for e in entries:
        key = os.path.normcase(os.path.normpath(e["folder"])) if e["folder"] else ""
        later = newer.setdefault(key, [])
        e["attention"] = (
            e["auto"] and e["outcome"] in NEEDS_OWNER and not e["dismissed"] and not any(_covers(n, e) for n in later)
        )
        later.append(e)
    return entries


def entries(manager: jobs.Manager, limit: int = LIMIT) -> list[Entry]:
    """The history, newest first: every import that needs the owner, however old, and at most limit others. (3 Dec
    2026: an import from 30 Nov that needed the owner was left out once a night's renames made over 150 newer.)"""
    out: list[Entry] = []
    others = 0
    for e in _mark(_all(manager)):
        if e["attention"] or others < limit:
            out.append(e)
            others += not e["attention"]
    return out


def folders(manager: jobs.Manager) -> dict[str, str]:
    """The folder each album was last sent from whole and still is in (devices/health.album_key -> folder): where a
    song that lost its file on the iPod can be sent again from. A folder filed since (filing moved it) is followed."""
    from .devices import health

    out: dict[str, str] = {}
    for e in _all(manager):  # newest first: the latest send of an album wins
        if e["files"] or not e["album"] or e["state"] != "done" or e["outcome"] in NEEDS_OWNER:
            continue
        key = health.album_key(e["album"], e["album_artist"])
        if key in out:
            continue
        where = (e["filed"] or {}).get("moved_to") or e["folder"]
        if where and Path(str(where)).is_dir():
            out[key] = str(where)
    return out


_extra_cache: dict[Path, tuple[int, int, object]] = {}  # report -> (mtime_ns, size, its checks' extra)


def _extra(p: Path) -> object:
    """A report's checks' extra (what each plugin's album_checks kept under its id), read once per change."""
    try:
        st = p.stat()
    except OSError:
        return None
    with _cache_lock:
        hit = _extra_cache.get(p)
    if hit and hit[:2] == (st.st_mtime_ns, st.st_size):
        return hit[2]
    rep = _read(p) or {}
    result = rep.get("result") if isinstance(rep.get("result"), dict) else rep
    checks = result.get("checks") if isinstance(result, dict) else None
    extra = checks.get("extra") if isinstance(checks, dict) else None
    with _cache_lock:
        _extra_cache[p] = (st.st_mtime_ns, st.st_size, extra)
    return extra


def reported(key: str) -> list[tuple[Entry, Any]]:
    """What a plugin's album_checks kept under its id (key) in the reports of the imports on disk, newest first and
    the latest import of a folder only, each with History's summary of its import. Read from the reports alone, with
    no job manager (a Cleanup tool's badge asks), cached by file like History's (Tag cleanup, 4 Dec 2026)."""
    rows: list[tuple[Entry, Path]] = []
    for p in config.REPORTS.glob("send_*.json"):
        if UID.fullmatch(p.stem[len("send_") :]) and (e := _from_disk(p)) is not None:
            rows.append((e, p))
    rows.sort(key=lambda r: (r[0]["created"] or 0.0, r[0]["uid"]), reverse=True)
    out: list[tuple[Entry, Any]] = []
    seen: set[str] = set()
    for e, p in rows:
        key_ = os.path.normcase(os.path.normpath(e["folder"])) if e["folder"] else ""
        if not key_ or key_ in seen:
            continue
        seen.add(key_)
        extra = _extra(p)
        if isinstance(extra, dict) and extra.get(key) is not None:
            out.append((e, extra[key]))
    return out


def folder_of(manager: jobs.Manager, uid: str) -> str | None:
    """The folder an import worked on, by its job's uid, or None for an import there is no record of. A folder filing
    has moved since (into done) is followed there: Activity's Done rows of albums filed after their import showed no
    cover, as their cover was looked for where the album had been (14 Dec 2026)."""
    e = next((e for e in _all(manager) if e["uid"] == uid), None)
    if e is None or not e["folder"]:
        return None
    moved = (e["filed"] or {}).get("moved_to")
    if moved and not Path(e["folder"]).is_dir() and Path(str(moved)).is_dir():
        return str(moved)
    return e["folder"]


def cover(folder: Path) -> tuple[bytes, float] | None:
    """(the cover of an album folder, when it last changed) for an album that isn't on the iPod: core.cover's
    album_cover: a song's cover, else the image beside the songs, which the review sheet falls back to too
    (14 Dec 2026)."""
    from .core import cover as covers

    return covers.album_cover(folder)


class Flagged(TypedDict):
    uid: str
    folder: str
    album: str | None
    album_artist: str | None
    files: list[str]
    reasons: list[str]
    review: bool  # stopped for review, waiting for the owner to send it; else sent, its folder held from filing


def flagged(manager: jobs.Manager) -> list[Flagged]:
    """The imports whose songs were flagged as maybe explicit (Apple's catalogue or the lyrics screen) and still wait
    in their folder, newest first, the latest import of a folder only: one stopped for review (names from its review),
    and one sent but kept in its folder by filing until they are settled (names as filing has them, after the
    write-back). A dismissed import, a folder that is gone and one filed away are left out. For the Explicit content
    plugin, which offers to scan them (3 Dec 2026). Only these imports' reports are read in full."""
    out: list[Flagged] = []
    seen: set[str] = set()
    for e in _mark(_all(manager)):
        folder = e["folder"]
        key = os.path.normcase(folder)
        if not folder or key in seen:
            continue
        seen.add(key)  # newest first: the latest import of a folder is the one that counts
        filed = e["filed"] or {}
        sent = e["outcome"] in ("added", "updated", "renamed", "same")
        held = sent and not filed.get("moved_to") and filed.get("why")
        if e["dismissed"] or not (e["outcome"] == "review" or held) or not Path(folder).is_dir():
            continue
        view, _ = _view(manager, e["uid"])
        files, reasons = _flagged_files(view or {}, Path(folder))
        if files:
            out.append(
                {
                    "uid": e["uid"],
                    "folder": folder,
                    "album": e["album"],
                    "album_artist": e["album_artist"],
                    "files": files,
                    "reasons": reasons,
                    "review": e["outcome"] == "review",
                }
            )
    return out


def _flagged_files(view: Mapping[str, Any], folder: Path) -> tuple[list[str], list[str]]:
    """(the flagged songs' file names in the folder, why each was flagged) of one import."""
    result = view.get("result") or {}
    review = result.get("review")
    if view.get("verdict") == "REVIEW" and isinstance(review, Mapping):
        found = [c for c in review.get("concerns") or [] if c.get("code") in concerns.EXPLICIT_CODES]
        ns = {c["song"] for c in found if "song" in c}
        files = [str(t["file"]) for t in review.get("tracks") or [] if t.get("n") in ns and t.get("file")]
        return files, [str(c.get("reason") or "") for c in found]
    ns = concerns.flagged_songs(result.get("checks"))
    files = []
    for t in (result.get("tag_report") or {}).get("tracks") or []:
        tags = t.get("after") or t.get("before") or {}
        n = str(tags.get("TRCK") or "").split("/")[0].strip()
        if n.isdigit() and int(n) in ns:
            name = str(t.get("out_file") or t.get("file") or "")
            # a song in a disc folder is renamed in it (its report's file is its path from the album folder)
            beside = (Path(str(t.get("file") or name)).parent / name).as_posix()
            files.append(next((n for n in (name, beside) if (folder / n).exists()), str(t.get("file") or name)))
    flags = [str(f) for f in (result.get("checks") or {}).get("flags") or []]
    reasons = [f for f in flags if concerns.flag_concern(f).get("code") in concerns.EXPLICIT_CODES]
    return files, reasons


def attention(manager: jobs.Manager) -> int:
    """How many imports wait for the owner."""
    return sum(1 for e in _mark(_all(manager)) if e.get("attention"))


# ---- one import in full ------------------------------------------------------------------------------------------
def _view(manager: jobs.Manager, uid: str) -> tuple[dict[str, Any] | None, int | None]:
    """An import's job view: the job this run holds while it has no report, else its report."""
    j = next((j for j in manager.list_jobs() if j.uid == uid and j.kind == "send"), None)
    if j is not None and (j.state in jobs.ACTIVE or not report_path(uid).exists()):
        return dict(j.view(full=True)), j.id
    return _read(report_path(uid)), (j.id if j else None)


def _manifest(uid: str) -> dict[str, str]:
    """Where each file's old tags went (contract C3): the source's name -> its .tagbak, from the job's manifest. A song
    in a disc folder is also found by its path from the album folder ("CD2/01 Song.mp3", as the tag report names it)."""
    d = backups_dir(uid)
    m = _read(d / "manifest.json") or {}
    out: dict[str, str] = {}
    for e in m.get("files") or []:
        if e.get("source"):
            parts = Path(e["source"]).parts
            for k in range(1, min(len(parts), 4)):
                out.setdefault("/".join(parts[-k:]), str(d / e["tagbak"]))
    return out


def _songs(result: Mapping[str, Any], old_tags: Mapping[str, str]) -> list[dict[str, Any]]:
    """Per song: the plan's action and its reasons, and for a file written back its tag changes, its new name and
    where its old tags are."""
    tracks = {t.get("out_file"): t for t in (result.get("tag_report") or {}).get("tracks") or []}
    wrote = {w.get("file"): w for w in result.get("write_back") or []}
    order = {k: i for i, k in enumerate(("add", "replace", "update", "remove", "keep", "same"))}
    songs = []
    for a in sorted(_plan(result).get("actions") or [], key=lambda a: (a.get("n") or 0, order.get(a.get("action"), 9))):
        t = tracks.get(Path(a["path"]).name) if a.get("path") else None
        source = (t or {}).get("file")
        w = wrote.get(source) or {}
        written = bool(w.get("changed"))
        songs.append(
            {
                "n": a.get("n"),
                "title": a.get("title"),
                "action": a.get("action"),
                "reasons": a.get("reasons") or [],
                "plays": a.get("plays"),
                "ipod_title": a.get("ipod_title"),
                "file": source,
                "tags_written": written,
                "tag_changes": album.shown_changes((t or {}).get("changes") or []) if written else [],
                "renamed_to": w.get("renamed_to"),
                "old_tags": old_tags.get(source) if written and source else None,
            }
        )
    return songs


def detail(manager: jobs.Manager, uid: str) -> dict[str, Any] | None:
    """One import in full, or None for a uid that names none."""
    if not UID.fullmatch(uid):
        return None
    view, job_id = _view(manager, uid)
    if view is None:
        return None
    result = view.get("result") or {}
    backups = backups_dir(uid)
    entry = next((e for e in _mark(_all(manager)) if e["uid"] == uid), None) or _mark([summary(uid, view, job_id)])[0]
    return {
        **entry,
        "songs": _songs(result, _manifest(uid)),
        "concerns": concerns.of_job(view),
        "review": result.get("review"),
        "problems": result.get("problems") or [],
        "error": view.get("error"),
        "log": view.get("log") or [],
        "tag_backup": str(backups) if (backups / "manifest.json").exists() else None,
        "restore": f"pomona restore-tags {uid}" if (backups / "manifest.json").exists() else None,
        "app_version": view.get("app_version"),
    }


def dismiss(manager: jobs.Manager, uid: object) -> bool:
    """The owner has dealt with an import that needed them. False for one with no report (still to finish, or none)."""
    if not isinstance(uid, str) or not UID.fullmatch(uid):
        raise ValueError("uid must be an import's id")
    p = report_path(uid)
    rep = _read(p)
    if rep is None:
        return False
    rep["dismissed"] = time.time()
    st = p.stat()
    fsutil.atomic_write_json(p, rep, indent=2)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # its age for housekeeping stays the job's
    with _cache_lock:
        _cache.pop(p, None)
    log.info("import %s dismissed", uid)
    return True
