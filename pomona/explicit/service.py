"""The explicit pipeline as the app uses it: the store in the data folder (<data>/explicit), the policy from the rules,
the worker from Settings, the listening queue's view and its decisions, the worker test, and the paths a clean job
will write (so the API checks them before it starts one, as it checks every path it is given)."""

import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from .. import config
from ..core.models import JSONObject
from ..workersetup import script as worker_script
from . import install, pipeline, worker
from . import policy as policy_mod
from .record import Candidate, Store, TrackRecord, check_sha, needs_decision, settle

_lock = threading.Lock()  # decisions are read, changed and written back one at a time
OFFSET_MS = (-300, 300)  # the start offsets a listener may pick


def store() -> Store:
    return Store(config.DATA / "explicit")


def policy() -> policy_mod.Policy:
    return policy_mod.load(config.rules())


def worker_setup(pol: policy_mod.Policy | None = None, require_on: bool = True) -> tuple[worker.Worker | None, str]:
    p = pol or policy()
    return worker.setup(config.settings(), timeout=p.worker_timeout_s, require_on=require_on)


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
        "pending": sum(1 for c in rec["candidates"] if needs_decision(c)),
        "output": {"file": out["file"], "moved_to": out["original_moved_to"]} if out else None,
    }


def queue() -> JSONObject:
    """GET /api/explicit: whether the audio scan is set up, and every scanned track, the ones to listen to first."""
    order = {"review": 0, "approved": 1, "failed": 2, "needs_worker": 3, "referenced": 4, "clean": 5, "installed": 6}
    recs = sorted(store().all(), key=lambda r: (order.get(r["state"], 9), -r["updated"]))[:500]
    w, why = worker_setup()
    counts: dict[str, int] = {}
    for r in recs:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    s = config.settings()
    return {
        "setup": {"on": s.get("explicit_scan") is True, "ready": w is not None, "note": why or None},
        "tracks": [track_view(r) for r in recs],
        "counts": counts,
    }


# ---- decisions ---------------------------------------------------------------------------------------------------


def _offset(v: object) -> int:
    if v is None:
        return 0
    if isinstance(v, bool) or not isinstance(v, int) or not OFFSET_MS[0] <= v <= OFFSET_MS[1]:
        raise ValueError(f"offset_ms must be a whole number from {OFFSET_MS[0]} to {OFFSET_MS[1]}")
    return v


def decide(body: Mapping[str, object]) -> JSONObject:
    """POST /api/explicit_decide {"sha", "id", "action": approve | not_explicit | undo, "technique"?, "offset_ms"?}:
    the listener's decision on one candidate, recorded in the track's record."""
    sha = check_sha(body.get("sha"))
    cid, action = body.get("id"), body.get("action")
    if action not in ("approve", "not_explicit", "undo"):
        raise ValueError("action must be approve, not_explicit or undo")
    st = store()
    with _lock:
        rec = st.load(sha)
        if rec is None:
            raise ValueError("no such track")
        if rec["state"] == "installed":
            raise ValueError("this track's clean copy is already installed")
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


def clean_targets(body: Mapping[str, object]) -> list[TrackRecord]:
    """The tracks a clean job makes clean copies of: those named (by sha), or every approved one."""
    st = store()
    named = body.get("tracks")
    if named is None:
        return [r for r in st.all() if r["state"] == "approved"]
    if not isinstance(named, list) or len(named) > 2000:
        raise ValueError("tracks must be a list of track ids")
    out = []
    for sha in named:
        rec = st.load(check_sha(sha))
        if rec is None:
            raise ValueError(f"no such track: {sha}")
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
