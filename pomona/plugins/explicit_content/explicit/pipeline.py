"""The explicit-content pipeline (design section 3) as a deterministic state machine over one track's record:

  S1 identify    the song and its original in Apple's catalogue (identify.py)
  S2 reference   Apple's flag and the masked lyric map (reference.py)
                 -> without the audio worker, the track stops here: "audio scan not set up"
  S3 ASR         the worker: two full passes of the base model (20 s windows, 16 s apart, the second 8 s later),
                 then the small model's targeted re-reads (reconcile.targets)
  S4 align       the lyrics against the transcript (align.py)
  S5 reconcile   the rule table: confirmed, suspect, expected-unlocated or dropped (reconcile.py)
  S6 locate      the worker: stems around each word to clean, its vocal share and refined start; then the repeat
                 distances from the word onsets
  S7 probes      the worker: the excerpts the listening queue plays; the default technique and the auto-approve bar
  (BB3)          the listening queue in the window records a decision for each candidate
  S8 render      the worker: the clean copy, spliced only where the edits are, and its checks (worker.rendered)
  S9 install     the clean copy beside the original, the original into _to_delete (install.py)

The record is saved after each stage, so a scan stopped part-way (or one that ran before the worker was set up)
carries on from what it has, and a decision is kept when the same audio is scanned again. The transcript reaches
this module only as keys (protocol.py), and the lyric tokens live only for one scan_track call: neither is saved.
BB1 and BB2 (language models for messy names and ambiguous evidence) are not part of phase 1."""

import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ....core import tagwriteback
from ....core.models import JSONObject
from .. import lyricscheck
from . import align, identify, install, reconcile, reference, worker
from .policy import TECHNIQUES, Policy
from .protocol import Edit, LocateItem, Op, ProbeItem, Read
from .record import Candidate, Output, Probe, Store, TrackRecord, approved, needs_decision, settle
from .record import new as new_record
from .worker import Worker, WorkerCancelled, WorkerError

DONE = ("review", "approved", "clean", "installed", "kept")  # a scan leaves these as they are (unless rescanned)


@dataclass
class Context:
    """What one job's stages share."""

    store: Store
    pol: Policy
    worker: Worker | None
    worker_note: str  # why there is no worker
    cache_dir: Path  # the catalogue's and the lyrics screen's cache
    catalog_on: bool = True
    lyrics_on: bool = True
    country: str = "us"
    say: Callable[[str], object] = print
    cancelled: Callable[[], bool] = lambda: False
    fetch_lyrics: reference.Fetch = field(default=lyricscheck.lines)
    salt: Callable[[], str] = field(default=lambda: secrets.token_hex(8))  # a new one for every scan


def _call(ctx: Context, op: Op, payload: Mapping[str, object], sha: str) -> JSONObject:
    w = ctx.worker
    if w is None:
        raise WorkerError(ctx.worker_note)
    return worker.call(
        w,
        op,
        payload,
        cache=ctx.store.work_dir(sha),
        timeout=ctx.pol.worker_timeout_s,
        cancelled=ctx.cancelled,
        progress=lambda m: ctx.say(f"  {m}"),
    )


def scan_track(ctx: Context, path: Path, rescan: bool = False) -> TrackRecord:
    """S1 to S7 for one MP3. A track already scanned (and not asked to be again) is left as it is."""
    data = path.read_bytes()
    sha = tagwriteback.audio_sha(data)
    old = ctx.store.load(sha)
    if old and old["state"] in DONE and not rescan:
        if old["state"] != "installed" and old["file"] != str(path):
            old["file"], old["name"] = str(path), path.name
            ctx.store.save(old)
        return old
    rec = old or new_record(sha, path)
    rec.update({"file": str(path), "name": path.name, "note": None, "state": "referenced"})
    song = identify.identify(path, data, ctx.cache_dir, ctx.catalog_on, ctx.country)
    rec["song"], rec["stage"] = song, "S1"
    salt = ctx.salt()
    ref = reference.check(song, ctx.pol, ctx.lyrics_on, salt, ctx.fetch_lyrics)
    rec["lyrics"], rec["stage"] = ref.lyrics, "S2"
    ctx.store.save(rec)
    if ctx.worker is None:
        rec["state"], rec["note"] = "needs_worker", ctx.worker_note
        ctx.store.save(rec)
        return rec
    try:
        _audio(ctx, rec, path, ref, salt, old["candidates"] if old else [])
    except WorkerCancelled:
        rec["note"] = f"cancelled after {rec['stage']}"
        ctx.store.save(rec)
        raise
    except WorkerError as e:
        rec["state"], rec["note"] = "failed", f"audio scan stopped after {rec['stage']}: {e}"
        ctx.store.save(rec)
        return rec
    settle(rec)
    ctx.store.save(rec)
    return rec


def _audio(
    ctx: Context, rec: TrackRecord, path: Path, ref: reference.Reference, salt: str, old: list[Candidate]
) -> None:
    """S3 to S7 (the worker's stages) for a track whose S1 and S2 are done."""
    pol, sha = ctx.pol, rec["sha"]
    song = rec["song"]
    duration = song["duration"]
    labels = [w["label"] for w in pol.worker_words()]
    asr = {
        "file": str(path),
        "language": pol.language,
        "beam_size": pol.beam_size,
        "salt": salt,
        "words": pol.worker_words(),
    }
    full = [
        {"name": "base0", "model": "base", "win": pol.base_win, "step": pol.base_step, "start": 0},
        {
            "name": f"base{pol.offset_pass:g}",
            "model": "base",
            "win": pol.base_win,
            "step": pol.base_step,
            "start": pol.offset_pass,
        },
    ]
    ctx.say(f"{path.name}: listening (two full passes)")
    ans = _call(ctx, "asr", {**asr, "passes": full}, sha)
    reads = worker.reads(ans, labels)
    got = ans.get("duration")
    duration = float(got) if isinstance(got, (int, float)) and got > 0 else duration
    al = align.align(ref.tokens, reads, pol, salt) if ref.usable else None
    rec["stage"] = "S4" if al else "S3"
    wins = reconcile.targets(reads, al, pol, duration)
    if wins:
        ctx.say(f"{path.name}: {len(wins)} targeted re-reads")
        reads += worker.reads(
            _call(ctx, "asr", {**asr, "passes": [{"name": "small", "model": "small", "windows": wins}]}, sha), labels
        )
    apple = song["apple"]["explicitness"] if song["apple"] else None
    cands, unplaced = reconcile.reconcile(reads, al, rec["lyrics"], apple, pol, duration)
    reconcile.carry_decisions(old, cands)
    passes: dict[str, int] = {}
    for r in reads:
        passes[r["pass"]] = passes.get(r["pass"], 0) + 1
    rec["asr"] = {
        "passes": passes,
        "words": sum(len(r["words"]) for r in reads),
        "hits": reconcile.all_hits(reads, pol),
    }
    if al is not None:
        rec["lyrics"].update({"kept": al.kept, "dropped": al.dropped, "coverage": al.coverage, "unplaced": unplaced})
    rec["candidates"], rec["stage"] = cands, "S5"
    ctx.store.save(rec)
    todo = [c for c in cands if c["action"] == "clean" and c["status"] != "dropped"]
    if not todo:
        return
    _locate(ctx, rec, path, todo, reads, duration)
    _probes(ctx, rec, path, todo, duration)


def _locate(
    ctx: Context, rec: TrackRecord, path: Path, todo: list[Candidate], reads: list[Read], duration: float
) -> None:
    """S6: the worker refines each word's window, measures its vocal share and finds the donors for a splice; the
    repeat distances come from the word onsets the ASR heard, clear of every other listed word."""
    pol = ctx.pol
    items: list[LocateItem] = []
    for c in todo:
        prev_end, next_onset = reconcile.neighbours(reads, c["t0"], c["t1"])
        items.append(
            {
                "id": c["id"],
                "t0": c["t0"],
                "t1": c["t1"],
                "seg": reconcile.segment(c["t0"], c["t1"], pol, duration),
                "prev_end": prev_end,
                "next_onset": next_onset,
            }
        )
    refine = {c["id"]: c["status"] != "expected-unlocated" for c in todo}
    search = reconcile.donor_search(reads, rec["candidates"], pol)
    payload: JSONObject = {
        "file": str(path),
        "items": [{**it, "refine": refine[it["id"]]} for it in items],
        "onset": {"search_ms": pol.onset_search_ms, "margin_ms": pol.onset_margin_ms},
        "head_ms": pol.head_ms,
        "tail_ms": pol.tail_ms,
    }
    if "donor" in pol.technique_order:
        payload["donor"] = search
    got = worker.located(_call(ctx, "locate", payload, rec["sha"]), [c["id"] for c in todo])
    starts = reconcile.onsets(reads)
    seg = {it["id"]: it["seg"] for it in items}
    for c in todo:
        loc = got.get(c["id"])
        if loc is None:
            raise WorkerError(f"the worker did not locate {c['id']}")
        others = reconcile.avoid_windows(rec["candidates"], but=c)
        d_prev, d_next = reconcile.repeat_distances(loc["t0"], loc["t1"], starts, others, seg[c["id"]])
        c["locate"] = {
            "seg": seg[c["id"]],
            "vocal_share": loc["vocal_share"],
            "shares": loc["shares"],
            "onset_found": loc["onset_found"],
            "onset_shift_ms": loc["onset_shift_ms"],
            "t0": round(loc["t0"], 3),
            "t1": round(loc["t1"], 3),
            "d_prev": d_prev,
            "d_next": d_next,
            "local_peak": loc["local_peak"],
            "donor": reconcile.pick_donor(loc["t0"], loc["t1"], loc["donors"], search, pol, duration),
        }
        c["techniques"] = reconcile.techniques(c, pol)
        c["technique"] = reconcile.default_technique(c, pol)
    rec["stage"] = "S6"
    ctx.store.save(rec)


def _probes(ctx: Context, rec: TrackRecord, path: Path, todo: list[Candidate], duration: float) -> None:
    """S7: the probe excerpts, and the auto-approve bar (an edit that meets it is approved without a listen only when
    the policy's auto_approve.enabled is on, and is then marked for a spot check)."""
    pol, sha = ctx.pol, rec["sha"]
    out_dir = ctx.store.probes_dir(sha)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.mp3"):
        old.unlink()
    items: list[ProbeItem] = []
    plans = {}
    for c in todo:
        loc = c["locate"]
        plan = reconcile.renders(c, pol, duration)
        plans[c["id"]] = {r["name"]: r for r in plan}
        c["ctx"] = reconcile.excerpt(c, pol, duration)
        items.append(
            {"id": c["id"], "seg": loc["seg"], "ctx": c["ctx"], "t0": loc["t0"], "t1": loc["t1"], "renders": plan}
        )
    payload = {"file": str(path), "out_dir": str(out_dir), "technique": pol.technique_settings(), "items": items}
    got = worker.probes(_call(ctx, "probes", payload, sha), [c["id"] for c in todo], out_dir)
    now = time.time()
    for c in todo:
        probes: list[Probe] = []
        for p in got.get(c["id"], []):
            r = plans[c["id"]].get(p["name"])
            if r is not None:
                probe: Probe = {
                    "name": p["name"],
                    "file": p["file"],
                    "tech": r["tech"],
                    "offset_ms": r["offset_ms"],
                    "over": p["over"],
                    "peak": p["peak"],
                }
                if "donor_db" in p:
                    probe["donor_db"] = p["donor_db"]
                probes.append(probe)
        reconcile.heard_probes(c, probes, pol)
        c["auto"] = reconcile.auto_approve(c, pol)
        if pol.auto_enabled and c["auto"]["eligible"] and not c.get("decision"):
            c["decision"] = {
                "by": "auto",
                "action": "approve",
                "technique": "mute",
                "offset_ms": 0,
                "at": now,
                "spot_check": True,
            }
    rec["stage"] = "S7"


# ---- S8 and S9 ---------------------------------------------------------------------------------------------------


def _edit(c: Candidate) -> Edit:
    """One approved candidate's edit: its located window moved by the listener's start offset, and what its technique
    needs (a repeat's distance, a splice's donor). Raises ValueError for one that can't be rendered."""
    d, loc = c.get("decision"), c.get("locate")
    what = f"{c['id']} ({c['masked']})"
    if not d or not loc:
        raise ValueError(f"{what} has no located window: scan the track with the audio worker")
    tech = d["technique"] or "mute"
    if tech not in TECHNIQUES or tech not in c.get("techniques", [tech]):
        raise ValueError(f"{what}: {tech} is not offered for it any more; pick another technique")
    t0 = round(loc["t0"] + d["offset_ms"] / 1000, 3)
    e: Edit = {"t0": t0, "t1": loc["t1"], "tech": tech, "seg": loc["seg"]}
    if tech in ("repeat_prev", "repeat_next"):
        dist = loc["d_prev"] if tech == "repeat_prev" else loc["d_next"]
        if not dist:
            raise ValueError(f"{what} has no donor for {tech}")
        e["D"] = dist
    elif tech == "donor":
        donor = loc.get("donor")
        if not donor:
            raise ValueError(f"{what} has no donor for a splice")
        e["lag"], e["dseg"] = donor["lag"], donor["seg"]
    return e


def edits(rec: TrackRecord) -> list[Edit]:
    """The approved edits of a track, in time order, with overlapping mutes joined. Raises ValueError for one that
    can't be rendered (not located yet, a technique without its source or no longer offered, or an edit other than
    a mute overlapping another)."""
    out: list[Edit] = []
    for c in sorted((c for c in rec["candidates"] if approved(c)), key=lambda c: c["t0"]):
        e = _edit(c)
        if out and e["t0"] < out[-1]["t1"] + 2 * reconcile.XF_S:
            if e["tech"] != "mute" or out[-1]["tech"] != "mute":
                raise ValueError(f"{c['id']} ({c['masked']}) overlaps the edit before it; mute both or pick one")
            out[-1]["t1"] = max(out[-1]["t1"], e["t1"])
            out[-1]["seg"] = [min(out[-1]["seg"][0], e["seg"][0]), max(out[-1]["seg"][1], e["seg"][1])]
            continue
        out.append(e)
    if not out:
        raise ValueError("no approved edits")
    return out


def clean_track(ctx: Context, rec: TrackRecord, backup_dir: Path) -> TrackRecord:
    """S8 and S9 for an approved track: render, check, tag, install, and move the original to _to_delete."""
    if rec["state"] != "approved":
        raise ValueError(f"{rec['name']} is {rec['state']}, not approved")
    if any(needs_decision(c) for c in rec["candidates"]):
        raise ValueError(f"{rec['name']} still has words waiting for a listen")
    src = Path(rec["file"])
    data = src.read_bytes()
    if tagwriteback.audio_sha(data) != rec["sha"]:
        raise ValueError(f"{src.name}'s audio changed since it was scanned; scan it again")
    plan = edits(rec)
    out = ctx.store.work_dir(rec["sha"]) / "clean.mp3"
    out.unlink(missing_ok=True)
    ctx.say(f"{src.name}: rendering {len(plan)} edit{'s' if len(plan) != 1 else ''}")
    payload = {"file": str(src), "out": str(out), "technique": ctx.pol.technique_settings(), "edits": plan}
    ans = _call(ctx, "render", payload, rec["sha"])
    verify = worker.rendered(ans, out, {e["tech"] for e in plan})
    rec["stage"] = "S8"
    done = install.install(src, out, data, ctx.pol.to_delete, backup_dir)
    output: Output = {
        "file": done["file"],
        "sha256": done["sha256"],
        "advisory": 2,
        "original_moved_to": done["moved_to"],
        "tag_backup": done["tag_backup"],
        "verify": verify,
        "at": time.time(),
    }
    rec.update({"output": output, "state": "installed", "stage": "S9", "file": done["moved_to"], "note": None})
    ctx.store.save(rec)
    ctx.store.clear_working(rec["sha"])
    return rec
