"""The explicit pipeline as the app uses it: the store in the data folder (<data>/explicit), the policy from the rules,
the worker from Settings (and the home server's token, kept in its own file there, never in settings.json or a view),
the listening queue's view and its decisions (Keep explicit among them), the worker test,
the paths a clean job will write (so the API checks them before it starts one, as it checks every path it is given),
and where a song stands (the review sheet's and History's flagged songs, and filing)."""

import collections
import math
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

from .... import config
from ....core import fsutil, tagclean, tagwriteback
from ....core.models import JSONObject
from ... import registry
from .. import languages
from ..workersetup import script as worker_script
from . import install, mark, pipeline, worker
from . import policy as policy_mod
from .record import Candidate, Store, TrackRecord, check_sha, needs_decision, settle, waiting

_lock = threading.Lock()  # decisions are read, changed and written back one at a time
OFFSET_MS = (-300, 300)  # the start offsets a listener may pick


def store() -> Store:
    return Store(config.DATA / "explicit")


def policy() -> policy_mod.Policy:
    return policy_mod.load(config.rules())


def worker_setup(pol: policy_mod.Policy | None = None, require_on: bool = True) -> tuple[worker.Worker | None, str]:
    p = pol or policy()
    settings = {**config.settings(), "explicit_server_token": server_token()}
    return worker.setup(settings, timeout=p.worker_timeout_s, require_on=require_on)


def _token_file() -> Path:
    return config.DATA / "explicit" / "server_token"


def server_token() -> str:
    """The home server's token (Settings, Explicit content), or "" when none is saved. It is kept in a file of its own
    in the data folder, so no settings view, log or report ever holds it."""
    try:
        got = _token_file().read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return got if worker.TOKEN.fullmatch(got) else ""


def save_server_token(value: object) -> bool:
    """POST server_token: the home server's token saved (or removed, for ""); whether one is saved now."""
    tok = worker.check_token(value)
    f = _token_file()
    if tok:
        f.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_bytes(f, tok.encode("ascii"))
    else:
        f.unlink(missing_ok=True)
    return bool(tok)


def fresh_script() -> None:
    """Before the worker runs: Pomona's own copy of the worker script takes what an update of the app changed."""
    worker_script.refresh(config.settings())


def context(say: Callable[[str], object], cancelled: Callable[[], bool]) -> pipeline.Context:
    """One job's context: the policy, the worker, and the Settings switches for Apple and the lyrics screen."""
    fresh_script()
    pol = policy()
    w, why = worker_setup(pol)
    sw = config.rule_switches()
    country = config.rules().get("catalog", {}).get("country") or "us"
    return pipeline.Context(
        store=store(),
        pol=pol,
        worker=w,
        worker_note=why,
        cache_dir=config.CACHE,
        catalog_on=bool(sw["catalog"]),
        lyrics_on=bool(sw["lyrics"]),
        country=str(country),
        say=say,
        cancelled=cancelled,
    )


# ---- the listening queue's view ----------------------------------------------------------------------------------


def _donor_view(c: Candidate) -> JSONObject | None:
    """The donor of a splice, when one is offered: where it is and how closely the music matches there."""
    loc = c.get("locate")
    donor = loc.get("donor") if loc else None
    if not donor or "donor" not in c.get("techniques", []):
        return None
    return {"t0": donor["t0"], "t1": donor["t1"], "score": donor["score"]}


def _candidate_view(c: Candidate) -> JSONObject:
    ev, loc, d = c["evidence"], c.get("locate"), c.get("decision")
    return {
        "id": c["id"],
        "t0": c["t0"],
        "t1": c["t1"],
        "masked": c["masked"],
        "cls": c["cls"],
        "action": c["action"],
        "status": c["status"],
        "rule": c["rule"],
        "reason": c["reason"],
        "reads": f"{ev['reads_agreeing']}/{ev['reads_run']}",
        "p_max": ev["p_max"],
        "models": ev["models"],
        "lyric": ev["lyric"],
        "vocal_share": loc["vocal_share"] if loc else None,
        "onset_shift_ms": loc["onset_shift_ms"] if loc else None,
        "start": loc["t0"] if loc else c["window"][0],
        "technique": c.get("technique"),
        "techniques": c.get("techniques", []),
        "donor": _donor_view(c),
        "probes": [{k: p[k] for k in ("name", "file", "tech", "offset_ms", "over")} for p in c.get("probes", [])],
        "auto": c.get("auto"),
        "decision": d,
        "needs": needs_decision(c),
    }


def track_view(rec: TrackRecord) -> JSONObject:
    """A track as the listening queue shows it: never more than labels, masks, times and evidence counts."""
    song, lyr, out = rec.get("song"), rec.get("lyrics"), rec.get("output")
    return {
        "sha": rec["sha"],
        "name": rec["name"],
        "file": rec["file"],
        "state": rec["state"],
        "stage": rec["stage"],
        "note": rec["note"],
        "updated": rec["updated"],
        "archive": registry.kept(rec["file"]),  # scanned where it is kept (the NAS): never cleaned there
        "song": {
            "artist": song["artist"],
            "title": song["title"],
            "version": song["version"],
            "is_remix": song["is_remix"],
            "marker": song["marker"],
            "apple": song["apple"]["explicitness"] if song["apple"] else None,
            "apple_note": song["apple_note"],
        }
        if song
        else None,
        "lyrics": {
            "found": lyr["found"],
            "note": lyr["note"],
            "totals": lyr["totals"],
            "coverage": lyr.get("coverage"),
            "dropped": lyr.get("dropped", []),
            "unplaced": [{"masked": u["masked"], "stanza": u["stanza"]} for u in lyr.get("unplaced", [])],
        }
        if lyr
        else None,
        "candidates": [_candidate_view(c) for c in rec["candidates"]],
        "pending": waiting(rec),
        "output": {"file": out["file"], "moved_to": out["original_moved_to"]} if out else None,
        "kept": rec.get("kept"),
        **_language_view(rec),
    }


def _language_view(rec: TrackRecord) -> JSONObject:
    """A record's language when it isn't English: its name (language), and why it wasn't listened in (language_note)."""
    code = rec.get("lang")
    if not code or code == languages.BASE:
        return {}
    note = rec.get("lang_note")
    return {"language": languages.name_of(code), **({"language_note": note} if note else {})}


def queue() -> JSONObject:
    """GET /api/explicit: whether the audio scan is set up, and every scanned track, the ones to listen to first."""
    order = {"review": 0, "approved": 1, "failed": 2, "needs_worker": 3, "referenced": 4, "clean": 5, "kept": 6}
    order["installed"] = 7
    recs = sorted(store().all(), key=lambda r: (order.get(r["state"], 9), -r["updated"]))[:500]
    counts: dict[str, int] = {}
    for r in recs:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    return {"setup": setup_view(), "tracks": [track_view(r) for r in recs], "counts": counts}


# ---- decisions ---------------------------------------------------------------------------------------------------


def _offset(v: object) -> int:
    if v is None:
        return 0
    if isinstance(v, bool) or not isinstance(v, int) or not OFFSET_MS[0] <= v <= OFFSET_MS[1]:
        raise ValueError(f"offset_ms must be a whole number from {OFFSET_MS[0]} to {OFFSET_MS[1]}")
    return v


TRACK_ACTIONS = ("keep_explicit", "undo_keep")  # decisions on the whole track, not on one word


def decide(body: Mapping[str, object]) -> JSONObject:
    """POST /api/explicit_decide {"sha", "id", "action": approve | not_explicit | undo, "technique"?, "offset_ms"?}:
    the listener's decision on one candidate, recorded in the track's record. {"sha", "action": keep_explicit |
    undo_keep}: the decision on the whole track (keep)."""
    sha = check_sha(body.get("sha"))
    cid, action = body.get("id"), body.get("action")
    if action in TRACK_ACTIONS:
        return keep(sha, action == "keep_explicit")
    if action not in ("approve", "not_explicit", "undo"):
        raise ValueError("action must be approve, not_explicit, undo, keep_explicit or undo_keep")
    st = store()
    with _lock:
        rec = st.load(sha)
        if rec is None:
            raise ValueError("no such track")
        if rec["state"] == "installed":
            raise ValueError("this track's clean copy is already installed")
        if rec.get("kept"):
            raise ValueError("this track is kept explicit: undo that first")
        c = next((x for x in rec["candidates"] if x["id"] == cid), None)
        if c is None:
            raise ValueError("no such word in this track")
        if action == "undo":
            c.pop("decision", None)
        elif action == "not_explicit":
            c["decision"] = {
                "by": "human",
                "action": "not_explicit",
                "technique": None,
                "offset_ms": 0,
                "at": time.time(),
            }
        else:
            if not c.get("locate"):
                raise ValueError("this word has not been located: scan the track with the audio worker set up")
            tech = body.get("technique") or c.get("technique") or "mute"
            if tech not in c.get("techniques", ["mute"]):
                raise ValueError(f"technique must be one of {', '.join(c.get('techniques', ['mute']))}")
            c["decision"] = {
                "by": "human",
                "action": "approve",
                "technique": str(tech),
                "offset_ms": _offset(body.get("offset_ms")),
                "at": time.time(),
            }
        settle(rec)
        st.save(rec)
        return track_view(rec)


def keep(sha: str, on: bool) -> JSONObject:
    """Keep explicit (on) or its undo, for a whole track: no clean version; the song stays as it is and is marked
    EXPLICIT (title, file name, ITUNESADVISORY 1) by the explicit_mark job, which the API queues. Undo puts back the
    state it had, while the song is not marked yet (once it is, restore-tags puts its old tags back)."""
    st = store()
    with _lock:
        rec = st.load(check_sha(sha))
        if rec is None:
            raise ValueError("no such track")
        kept = rec.get("kept")
        if not on:
            if not kept:
                raise ValueError("this track isn't kept explicit")
            if kept["marked"]:
                raise ValueError(
                    f"it is marked EXPLICIT already: pomona restore-tags {kept['job']} puts its old tags back"
                    if kept["job"]
                    else "it is marked EXPLICIT already"
                )
            del rec["kept"]
            rec["state"] = kept["was"]
            if rec["state"] in ("review", "approved", "clean"):
                settle(rec)
        elif not kept:
            if rec["state"] == "installed":
                raise ValueError("this track's clean copy is already installed")
            if rec["state"] == "referenced":
                raise ValueError("its scan hasn't finished: wait for it, or scan it again")
            if (song := rec.get("song")) and song["marker"] == "CLEAN":
                raise ValueError("this track is a clean version")
            rec["kept"] = {"by": "human", "at": time.time(), "was": rec["state"], "marked": None, "job": None}
            rec["state"] = "kept"
        st.save(rec)
        return track_view(rec)


def to_mark(body: Mapping[str, object]) -> list[str]:
    """The tracks an explicit_mark job marks (params {"tracks": [sha, ...]}), checked to be track ids."""
    named = body.get("tracks")
    if not isinstance(named, list) or not named or len(named) > 2000:
        raise ValueError("tracks must be a list of track ids")
    return [check_sha(s) for s in named]


def mark_kept(sha: str, backup_dir: Path, job: str | None = None) -> mark.Marked | None:
    """One track of an explicit_mark job, marked EXPLICIT (mark.mark_track), or None when it is marked already (or
    no longer kept). A failure is noted on the record and raised."""
    st = store()
    with _lock:  # a decision and the marking never cross
        rec = st.load(sha)
        if rec is None:
            raise ValueError("no such track")
        kept = rec.get("kept")
        if rec["state"] != "kept" or not kept or kept["marked"]:
            return None
        try:
            return mark.mark_track(st, rec, backup_dir, job)
        except (install.InstallError, OSError, ValueError) as e:
            rec["note"] = f"not marked EXPLICIT: {e}"
            st.save(rec)
            raise


def ping() -> JSONObject:
    """POST /api/explicit_ping: run the worker named in Settings (switched on or not) and report what it has."""
    fresh_script()
    w, why = worker_setup(require_on=False)
    if w is None:
        return {"ok": False, "error": why}
    try:
        return worker.ping(w)
    except worker.WorkerError as e:
        return {"ok": False, "error": str(e)}


# ---- what a clean job touches -------------------------------------------------------------------------------------


ARCHIVE_ONLY = "it is in the archive folder (the NAS, say), where Pomona changes nothing: copy its album to this PC"


def clean_targets(body: Mapping[str, object]) -> list[TrackRecord]:
    """The tracks a clean job makes clean copies of: those named (by sha), or every approved one. A song scanned in
    the archive folder is never cleaned there (5 Dec 2026: scan there, clean only on this PC): left out of every
    approved one, refused when named."""
    st = store()
    named = body.get("tracks")
    if named is None:
        return [r for r in st.all() if r["state"] == "approved" and not registry.kept(r["file"])]
    if not isinstance(named, list) or len(named) > 2000:
        raise ValueError("tracks must be a list of track ids")
    out = []
    for sha in named:
        rec = st.load(check_sha(sha))
        if rec is None:
            raise ValueError(f"no such track: {sha}")
        if registry.kept(rec["file"]):
            raise ValueError(f"{rec['name']} can't be cleaned: {ARCHIVE_ONLY}")
        out.append(rec)
    return out


def clean_paths(body: Mapping[str, object]) -> list[str]:
    """Every path a clean job will write: each original (its clean copy goes beside it) and the _to_delete folder it
    moves to. The API checks them all before the job is queued."""
    where = policy().to_delete
    out: list[str] = []
    for rec in clean_targets(body):
        f = Path(rec["file"])
        out += [str(f), str(install.to_delete_dir(f.parent, where))]
    return out


# ---- where a song stands: the review sheet's and History's flagged songs, and filing ------------------------------

# Each song's place in the pipeline, as the window shows it. Settled: nothing more to do before the album is done.
SETTLED = frozenset({"nothing", "not_explicit", "cleaned", "kept"})
OPEN = {  # an unsettled status, as filing says it
    "not_scanned": "not scanned",
    "scanning": "being scanned",
    "failed": "scan stopped",
    "listen": "waiting for a listen",
    "approved": "approved, no clean version made yet",
    "unreadable": "couldn't be read",
}
_seen: dict[str, tuple[int, int, str, str | None]] = {}  # path -> (mtime_ns, size, audio sha, marker): polled often
_seen_lock = threading.Lock()
_SEEN_MAX = 4000


def _identity(path: Path) -> tuple[str, str | None]:
    """(the song's audio SHA-256, its EXPLICIT / CLEAN marker), read once until the file changes."""
    st = path.stat()
    key = os.path.normcase(os.fspath(path))
    with _seen_lock:
        hit = _seen.get(key)
    if hit and hit[:2] == (st.st_mtime_ns, st.st_size):
        return hit[2], hit[3]
    data = path.read_bytes()
    t = tagclean.read_tags(path, data)
    marker = tagclean.title_marker(tagclean._txt(t, "TIT2"))
    adv = tagclean.advisory(t)
    marker = marker or install.name_marker(path.name) or ({1: "EXPLICIT", 2: "CLEAN"}.get(adv) if adv else None)
    got = (st.st_mtime_ns, st.st_size, tagwriteback.audio_sha(data), marker)
    with _seen_lock:
        if len(_seen) >= _SEEN_MAX:
            _seen.clear()
        _seen[key] = got
    return got[2], got[3]


def settled_with_words(path: Path) -> bool:
    """Whether a scan's record of this song says explicit words were found and settled: kept explicit, or cleaned.
    Reads only; nothing is repointed. The file is read only when such a record has its name."""
    from mutagen import MutagenError

    st = store()
    if not any(r["state"] in ("kept", "installed") and r["name"] == path.name for r in st.all()):
        return False
    try:
        rec = st.load(_identity(path)[0])
    except OSError, ValueError, NotImplementedError, MutagenError:
        return False
    return rec is not None and rec["state"] in ("kept", "installed")


def _now_at(path: Path) -> Path | None:
    """Where a song is now: where it was, or beside it under the name Keep explicit or a clean version gives it."""
    if path.is_file():
        return path
    for name in (install.explicit_name, install.clean_name):
        try:
            p = path.with_name(name(path.name))
        except install.InstallError:
            continue
        if p != path and p.is_file():
            return p
    return None


_AGAIN = frozenset({"review", "approved", "clean", "installed"})  # scanned songs a Scan again scans afresh


def _status(rec: TrackRecord | None, marker: str | None, since: float | None, again: float | None = None) -> str:
    """since: when the scan jobs that name this song started (scanning_in), None when none does. A song such a job
    already tried, whose record it left stopped (failed, or waiting for the worker), is not scanning any more though the
    job goes on with the album's other songs (3 Dec 2026: two songs stopped at S6 kept their spinner). again: the same
    for the Scan again jobs only: a scanned song one of them hasn't redone yet is scanning, whatever it was before
    (5 Dec 2026: only the song being worked on spun, so a Scan again of four songs looked done after the first)."""
    if marker == "CLEAN":
        return "cleaned"  # the file is a clean version (one of the owner's; song() looks a copy Pomona made through)
    state = rec["state"] if rec else None
    if rec and again is not None and state in _AGAIN and rec["updated"] < again:
        return "scanning"
    if state == "kept":
        return "kept"
    if state == "installed":
        return "cleaned"
    if rec and state == "clean":
        decided = any((d := c.get("decision")) and d["action"] == "not_explicit" for c in rec["candidates"])
        return "not_explicit" if decided else "nothing"
    if state in ("review", "approved"):
        return {"review": "listen", "approved": "approved"}[state]
    tried = rec is not None and state in ("failed", "needs_worker") and since is not None and rec["updated"] >= since
    if since is not None and not tried:
        return "scanning"
    return "failed" if state == "failed" else "not_scanned"


def song(path: Path, st: Store | None = None, scanning: Scanning | None = None, made: Made | None = None) -> JSONObject:
    """Where one song stands: its status (SETTLED, OPEN, or "gone" for a file that is not there any more), its
    record's id, the words waiting for a listen, and its name now when Keep explicit or a clean version renamed it.
    A record found at another place than it names, which is no longer there, is pointed at this one. A clean copy
    Pomona made stands where the song it was made from stands (a Scan again can send it back to listen to, 5 Dec 2026),
    and Listen opens that song; made finds that song (pipeline.made_from, or an index of the store for many songs)."""
    from mutagen import MutagenError

    st = st or store()
    scanning = scanning or _no_scans
    now = _now_at(path)
    out: JSONObject = {"file": path.name, "now": None, "status": "gone", "sha": None, "pending": 0, "note": None}
    if now is None:
        return out
    try:
        sha, marker = _identity(now)
    except (OSError, ValueError, NotImplementedError, MutagenError) as e:  # in use elsewhere, or damaged tags
        return {**out, "now": now.name if now != path else None, "status": "unreadable", "note": f"{type(e).__name__}"}
    rec = st.load(sha)
    if rec and rec["file"] != str(now) and rec["state"] != "installed" and not Path(rec["file"]).exists():
        with _lock:  # the file was renamed or moved (a write-back added EXPLICIT, filing moved the folder)
            rec = st.load(sha)
            if rec is not None:
                rec["file"], rec["name"] = str(now), now.name
                st.save(rec)
    if marker == "CLEAN" and (orig := (made or (lambda p: pipeline.made_from(st, p)))(now)) is not None:
        rec, marker = orig, None

    def latest(again: bool) -> float | None:
        times = [t for t in (scanning(now, again), scanning(path, again)) if t is not None]
        return max(times) if times else None

    status = _status(rec, marker, latest(False), latest(True))
    out.update(
        now=now.name if now != path else None,
        status=status,
        sha=rec["sha"] if rec else None,
        pending=waiting(rec) if rec else 0,
        note=rec["note"] if rec and status == "failed" else None,
    )
    if rec:  # the language the song was scanned as, when it isn't English
        out.update({k: v for k, v in _language_view(rec).items() if k == "language"})
    return out


def _key(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(p)))


class Scanning(Protocol):
    """When the scan jobs naming a song started (again: only the Scan again ones); None: none names it."""

    def __call__(self, f: Path, again: bool = False) -> float | None: ...


Made = Callable[[Path], "TrackRecord | None"]  # the record of the song a clean copy Pomona made came from


def _no_scans(f: Path, again: bool = False) -> float | None:
    return None


def made_lookup(st: Store) -> Made:
    """made_from for many songs: the store is read once, and only when a clean copy is asked about."""
    index: dict[str, TrackRecord] | None = None

    def made(p: Path) -> TrackRecord | None:
        nonlocal index
        if install.name_marker(p.name) != "CLEAN":
            return None
        if index is None:
            index = pipeline.made_index(st)
        return index.get(pipeline.path_key(p))

    return made


def scanning_in(scans: Iterable[tuple[Mapping[str, object], float | None]]) -> Scanning:
    """For a song, when the active explicit_scan jobs that name it (by their params: a whole folder, or some of its
    files) started: the latest start, infinity for one still queued, None when none names it; with again, only the
    jobs of a Scan again (params rescan). These scans are each job's (params, started)."""
    named: list[tuple[str, set[str] | None, float, bool]] = []
    for p, started in scans:
        files = p.get("files")
        names = set(map(str, files)) if isinstance(files, list) else None
        t = math.inf if started is None else float(started)
        named.append((_key(str(p.get("folder") or "")), names, t, p.get("rescan") is True))

    def since(f: Path, again: bool = False) -> float | None:
        times = [
            t
            for folder, names, t, rescan in named
            if (rescan or not again) and _key(f.parent) == folder and (names is None or f.name in names)
        ]
        return max(times) if times else None

    return since


def setup_view() -> JSONObject:
    """Whether the audio scan is switched on and set up, and why not."""
    w, why = worker_setup()
    return {"on": config.settings().get("explicit_scan") is True, "ready": w is not None, "note": why or None}


def songs(folder: Path, names: Sequence[str], scanning: Scanning | None = None) -> JSONObject:
    """POST /api/explicit_songs: where each of these songs of the folder stands, and the audio scan's set-up. The clean
    copies among them are looked up in one read of the store, made only when one is asked about."""
    st = store()
    made = made_lookup(st)
    out = [song(Path(folder) / n, st, scanning, made) for n in names]
    return {"setup": setup_view(), "songs": out, "settled": sum(1 for s in out if s["status"] in SETTLED)}


def unsettled(folder: Path, names: Sequence[str]) -> str:
    """Why these flagged songs keep their folder from being filed, in plain words ("" when they don't): while the
    audio scan is switched on and set up, a song with no settled outcome (SETTLED) holds it. A song no longer there
    can't. With the scan off or not set up, none holds it."""
    if not names or worker_setup()[0] is None:
        return ""
    st = store()
    counts = collections.Counter(str(song(Path(folder) / n, st)["status"]) for n in names)
    todo = {k: n for k, n in counts.items() if k in OPEN}
    total = sum(todo.values())
    if not total:
        return ""
    parts = ", ".join(f"{todo[k]} {OPEN[k]}" for k in OPEN if k in todo)
    return (
        f"{total} of its songs flagged as maybe explicit {'is' if total == 1 else 'are'}n't settled yet: {parts} "
        "(Cleanup, Explicit content)"
    )
