"""The explicit-content pipeline (design section 3) as a deterministic state machine over one track's record:

  S1 identify    the song and its original in Apple's catalogue (identify.py)
  S2 reference   Apple's flag and the masked lyric map (reference.py), and the song's language: its lyrics', else
                 the worker's word from the audio, else English (one the user's rules.json names wins). The policy from
                 here on is that language's (Policy.for_language)
                 -> without the audio worker, the track stops here: "audio scan not set up"
  S3 ASR         the worker: two full passes of the base model (20 s windows, 16 s apart, the second 8 s later),
                 then the small model's targeted re-reads (reconcile.targets). In a language other than English the two
                 full passes are one of the small model and one of the base model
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

import copy
import json
import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ....core import tagwriteback
from ....core.models import JSONObject
from .. import languages, lyricscheck
from . import align, identify, install, progress, reconcile, reference, worker
from .policy import CLASSES, TECHNIQUES, Cls, Policy
from .protocol import Edit, LocateItem, Op, ProbeItem, Read
from .record import Candidate, Output, Probe, Store, TrackRecord, approved, needs_decision, settle
from .record import new as new_record
from .worker import Worker, WorkerCancelled, WorkerError

DONE = ("review", "approved", "clean", "installed", "kept")  # a scan leaves these as they are (unless rescanned)
NEW_WITHIN_S = 1.0  # a hit this close to one the last scan had, of the same word, is the same one (nothing_new)
HEARD_P = 0.6  # a language heard at this average probability or more counts
SMALL_FULL = "small-full"  # the small model's full pass in a language other than English: "small" is the re-reads


@dataclass
class Context:
    """What one job's stages share."""

    store: Store
    pol: Policy
    worker: Worker | None
    worker_note: str  # why there is no worker
    cache_dir: Path  # the catalogue's and the lyrics screen's cache
    keep_original: bool = False  # the setting "When a clean version arrives": Keep both (the explicit song stays)
    catalog_on: bool = True
    lyrics_on: bool = True
    country: str = "us"
    say: Callable[[str], object] = print
    cancelled: Callable[[], bool] = lambda: False
    fetch_lyrics: reference.Fetch = field(default=lyricscheck.lines)
    salt: Callable[[], str] = field(default=lambda: secrets.token_hex(8))  # a new one for every scan
    progress: Callable[[str, float], object] = lambda stage, fraction: None  # a stage this far along (progress.py)
    said: set[str] = field(default_factory=set)  # what the job says once


def _call(ctx: Context, op: Op, payload: Mapping[str, object], sha: str) -> JSONObject:
    w = ctx.worker
    if w is None:
        raise WorkerError(ctx.worker_note)
    stage, read = progress.stage_of(op, payload), progress.reader(op, payload)

    def relay(m: str) -> None:  # the worker's line to the job's log, and to its progress when it says how far
        ctx.say(f"  {m}")
        if stage and (f := read(m)) is not None:
            ctx.progress(stage, f)

    if stage:
        ctx.progress(stage, 0.0)
    ans = worker.call(
        w,
        op,
        payload,
        cache=ctx.store.work_dir(sha),
        timeout=ctx.pol.worker_timeout_s,
        cancelled=ctx.cancelled,
        progress=relay,
    )
    if stage:
        ctx.progress(stage, 1.0)
    return ans


def scan_track(ctx: Context, path: Path, rescan: bool = False) -> TrackRecord:
    """S1 to S7 for one MP3. A track already scanned (and not asked to be again) is left as it is. A clean copy Pomona
    made is never scanned on its own: its original (in _to_delete) is, as the song it came from. Scanned again, a song
    cleaned before keeps its clean copy unless the scan finds words the copy doesn't cover (rescan_cleaned)."""
    made = made_from(ctx.store, path)
    if made is not None:
        _settle_copy(ctx.store, path, made)
        if made["state"] in ("referenced", "failed", "needs_worker"):  # a scan again cut off part way: Pomona closed
            made["state"], made["note"] = "installed", "a scan again stopped part way; its clean copy is as it was"
            ctx.store.save(made)
        if not rescan:
            return made
        path = Path(made["file"])
    data = path.read_bytes()
    sha = tagwriteback.audio_sha(data)
    old = ctx.store.load(sha)
    if old and old["state"] in DONE and not rescan:
        if old["state"] != "installed" and old["file"] != str(path):
            old["file"], old["name"] = str(path), path.name
            ctx.store.save(old)
        return old
    if old and old["state"] == "installed":
        return _rescan_cleaned(ctx, old, path, data)
    return _scan(ctx, old, path, data, sha)


def made_from(store: Store, path: Path) -> TrackRecord | None:
    """The record of the song a clean copy Pomona made at this path came from (its output this file), whatever it is
    doing now (a scan again takes it through the scan's states); None for any other file. Only files marked CLEAN are
    looked up."""
    if install.name_marker(path.name) != "CLEAN":
        return None
    return made_index(store).get(path_key(path))


def made_index(store: Store) -> dict[str, TrackRecord]:
    """Each clean copy Pomona made, by its path (path_key), and the record of the song it was made from: the newest when
    two name it. One read of the store for a whole album's songs."""
    out: dict[str, TrackRecord] = {}
    for rec in store.all():  # newest first
        made = rec.get("output")
        if made:
            out.setdefault(path_key(made["file"]), rec)
    return out


def _settle_copy(store: Store, copy: Path, made: TrackRecord) -> None:
    """A record of the clean copy itself (a folder scan before 5 Dec 2026 scanned it as a song of its own) can't lead
    anywhere, as a clean copy is never cleaned: it is settled as clean, pointing at the song it was made from."""
    rec = store.load(tagwriteback.audio_sha(copy.read_bytes()))
    if rec is None or rec["sha"] == made["sha"] or rec["state"] in ("clean", "installed", "kept"):
        return
    rec["state"], rec["note"] = "clean", f"the clean copy Pomona made of {made['name']}: that song is what is scanned"
    store.save(rec)


def path_key(p: str | Path) -> str:
    """A path as Windows compares them: case and separators aside."""
    return os.path.normcase(os.path.normpath(os.fspath(p)))


def _plan(rec: TrackRecord) -> list[tuple[str, float, str]]:
    """The approved edits a clean copy is made of, as (masked word, time, technique): what a scan again compares."""
    out = []
    for c in sorted((c for c in rec["candidates"] if approved(c)), key=lambda c: c["t0"]):
        d = c.get("decision")
        out.append((c["masked"], float(c["t0"]), str(d["technique"] if d and d["technique"] else "mute")))
    return out


def _same_plan(a: list[tuple[str, float, str]], b: list[tuple[str, float, str]]) -> bool:
    """The same edits: the same words with the same techniques, each within a second of where it was (a scan places a
    word a little differently each time)."""
    if len(a) != len(b):
        return False
    return all(x[0] == y[0] and x[2] == y[2] and abs(x[1] - y[1]) <= 1.0 for x, y in zip(a, b, strict=True))


def _rescan_cleaned(ctx: Context, rec: TrackRecord, path: Path, data: bytes) -> TrackRecord:
    """A song cleaned before, scanned again with the words the scan knows now (its original, from _to_delete, with
    every decision carried over). Nothing new: it stays installed, its clean copy as it is. Words its copy doesn't
    cover: it waits for a listen (or, all decided, for Clean), and Clean then makes a new copy that replaces the old
    one (clean_track). A scan that stops leaves it installed as it was."""
    before = _plan(rec)
    try:
        rec = _scan(ctx, rec, path, data, rec["sha"])
    except BaseException as e:  # stopped (cancelled, the file unreadable): still the song cleaned before, as it was
        rec["state"], rec["note"] = "installed", f"scan again stopped ({type(e).__name__}); its clean copy is as it was"
        ctx.store.save(rec)
        raise
    if rec["state"] in ("failed", "needs_worker"):
        why = rec["note"]
        rec["state"], rec["note"] = "installed", f"scan again stopped ({why}); its clean copy is as it was"
    elif rec["state"] == "review":
        rec["note"] = "scan again found words its clean copy doesn't cover: listen to them, then Clean makes it again"
    elif rec["state"] == "approved" and not _same_plan(_plan(rec), before):
        rec["note"] = "scan again found more to clean: Clean makes its clean copy again"
    else:
        rec["state"], rec["note"] = "installed", None
    ctx.store.save(rec)
    return rec


def _scan(ctx: Context, old: TrackRecord | None, path: Path, data: bytes, sha: str) -> TrackRecord:
    """S1 to S7 for a song, its bytes in data (old: its record, kept and carried on from, or None)."""
    prev = copy.deepcopy(old) if old else None  # as the last scan left it, before this one changes it
    rec = old or new_record(sha, path)
    rec.update({"file": str(path), "name": path.name, "note": None, "state": "referenced"})
    song = identify.identify(path, data, ctx.cache_dir, ctx.catalog_on, ctx.country)
    rec["song"], rec["stage"] = song, "S1"
    salt = ctx.salt()
    chosen: list[Policy] = []  # the song's policy, once its language is known

    def choose(from_lyrics: str | None) -> Policy:
        chosen.append(_language(ctx, rec, path, from_lyrics))
        return chosen[-1]

    try:
        ref = reference.check(song, ctx.pol, ctx.lyrics_on, salt, ctx.fetch_lyrics, choose)
    except WorkerCancelled:
        rec["note"] = f"cancelled after {rec['stage']}"
        ctx.store.save(rec)
        raise
    ctx = replace(ctx, pol=chosen[-1])
    rec["lyrics"], rec["stage"] = ref.lyrics, "S2"
    ctx.store.save(rec)
    if ctx.worker is None:
        rec["state"], rec["note"] = "needs_worker", ctx.worker_note
        ctx.store.save(rec)
        return rec
    try:
        _audio(ctx, rec, path, ref, salt, prev)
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


def _language(ctx: Context, rec: TrackRecord, path: Path, from_lyrics: str | None) -> Policy:
    """The policy for this song's language: the one the user's rules.json names, else its lyrics', else the one heard
    in the audio, else English. The record keeps the language (lang), and why it isn't listened to when it isn't
    (lang_note); the job's log says it for any language but English."""
    rec.pop("lang", None)
    rec.pop("lang_note", None)
    code = ctx.pol.forced or from_lyrics or _heard_language(ctx, path, rec["sha"])
    if code is None:
        return ctx.pol
    rec["lang"] = code
    if code == languages.BASE:
        return ctx.pol
    pol, name = ctx.pol.for_language(code), languages.name_of(code)
    if pol.language == code:
        ctx.say(f"{path.name}: {name}, listening in {name}")
    else:
        rec["lang_note"] = f"it is in {name}, which Pomona doesn't check yet: listened to in English"
        ctx.say(f"{path.name}: {name}, listening in English (Pomona doesn't check {name} yet)")
    return pol


def _heard_language(ctx: Context, path: Path, sha: str) -> str | None:
    """The language the worker hears in the song, when it is sure enough (HEARD_P); None when there is no worker, it
    is too old to tell, or it can't say."""
    w = ctx.worker
    if w is None:
        return None
    have = worker.version(w)
    if have is not None and worker.older(have, worker.TELLS_LANGUAGE):
        said = (
            f"the worker script is version {have}: songs without published lyrics are listened to in English until "
            "it is updated"
        )
        if said not in ctx.said:
            ctx.said.add(said)
            ctx.say(said)
        return None
    try:
        heard = worker.heard_languages(_call(ctx, "language", {"file": str(path)}, sha))
    except WorkerCancelled:
        raise
    except WorkerError as e:  # the scan goes on in English; what is wrong with the worker the scan itself will say
        ctx.say(f"{path.name}: the language couldn't be told ({e}); listening in English")
        return None
    return heard[0][0] if heard and heard[0][1] >= HEARD_P else None


def listed(pol: Policy) -> dict[str, list[str]]:
    """The words a scan listens for, each with its class and what the policy does with it (label -> [class, action])."""
    out: dict[str, list[str]] = {}
    for w in pol.worker_words():
        cls = pol.cls_of(w["label"])
        out[w["label"]] = [str(cls or ""), str(pol.action(cls) if cls else "")]
    return out


def nothing_new(
    prev: TrackRecord | None,
    reads: list[Read],
    lyrics: object,
    now: dict[str, list[str]],
    pol: Policy,
    rereads: bool = False,
) -> bool:
    """Whether a scan of audio scanned before has heard nothing the last scan didn't (5 Dec 2026: a Scan again took
    3 to 7 minutes a song; most of it re-reading and rendering words already found). True only when the last scan
    finished (S5 or later, settled), listened for its words with the same class and action as now, the lyric map is
    the same, and every hit of the full passes now is one of the last scan's hits or found words (the same word within
    a second). Then what it found is kept as it was, decisions, edits and excerpts included, and the small model,
    the stems and the excerpts are skipped. Any doubt: the whole scan runs, as before.

    A scan that listened in another language than this one would (a song scanned in English before and now known
    to be in French, 28 Dec 2026) is scanned whole.

    rereads: this scan would have the small model re-read somewhere (reconcile.targets). When the last scan re-read
    nothing, its result is not kept: it was made without the look this scan wants (8 Dec 2026: As Your Friend's last
    scan heard the same two sub-gate words, so a Scan again kept "clean" without ever re-reading them)."""
    if prev is None or prev["state"] not in ("review", "approved", "clean", "installed") or prev["stage"] < "S5":
        return False
    asr: Mapping[str, Any] = prev.get("asr") or {}
    passes = asr.get("passes")
    if str(asr.get("language") or languages.BASE) != pol.language:
        return False
    if rereads and not (isinstance(passes, dict) and passes.get("small")):
        return False
    then = asr.get("listed")
    if not isinstance(then, dict) or any(label in then and then[label] != how for label, how in now.items()):
        return False  # an older record, or a word whose class or action changed since: scanned whole
    if _lyric_sig(prev.get("lyrics")) != _lyric_sig(lyrics):
        return False
    known = [(h["label"], h["t0"]) for h in asr.get("hits") or []]
    known += [(str(c.get("label") or ""), c["t0"]) for c in prev.get("candidates") or []]
    for h in reconcile.hits([r for r in reads if r["pass"] != "small"], pol):
        label, t0 = h.word["label"] or "", h.word["t0"]
        if label not in then or not any(k == label and abs(t - t0) <= NEW_WITHIN_S for k, t in known):
            return False
    return True


def _lyric_sig(lyr: object) -> object:
    """The lyric map as S2 makes it (what it found, never the lyrics), to compare two scans'."""
    if not isinstance(lyr, Mapping):
        return None
    keys = ("found", "instrumental", "totals", "entries", "stanzas")
    return json.dumps({k: lyr.get(k) for k in keys}, sort_keys=True, default=str)


def _keep_last(ctx: Context, rec: TrackRecord, prev: TrackRecord, path: Path) -> None:
    """What the last scan found, kept as it was (nothing_new)."""
    for k in ("candidates", "asr", "lyrics", "stage"):
        rec[k] = copy.deepcopy(prev[k])
    ctx.say(f"{path.name}: nothing new heard since the last scan, so what it found is kept")
    ctx.store.save(rec)


def _audio(
    ctx: Context, rec: TrackRecord, path: Path, ref: reference.Reference, salt: str, prev: TrackRecord | None
) -> None:
    """S3 to S7 (the worker's stages) for a track whose S1 and S2 are done (prev: its record as the last scan left
    it, or None)."""
    old = prev["candidates"] if prev else []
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
    english = pol.language == languages.BASE
    if pol.elision:
        asr["elision"] = pol.elision
    first = {"name": "base0", "model": "base", "win": pol.base_win, "step": pol.base_step, "start": 0}
    if english:
        full = [first, {**first, "name": f"base{pol.offset_pass:g}", "start": pol.offset_pass}]
    else:  # the small model hears far more of another language's words than the base one (the test of 26 Dec 2026)
        full = [{**first, "name": SMALL_FULL, "model": "small"}, first]
    ctx.say(f"{path.name}: listening (two full passes)")
    ans = _call(ctx, "asr", {**asr, "passes": full}, sha)
    reads = worker.reads(ans, labels)
    got = ans.get("duration")
    duration = float(got) if isinstance(got, (int, float)) and got > 0 else duration
    words_now = listed(pol)
    al = align.align(ref.tokens, reads, pol, salt) if ref.usable else None
    totals = rec["lyrics"]["totals"] if ref.usable else {}
    said: list[Cls] = [c for c in CLASSES if totals.get(c)]  # the classes the lyrics have, anywhere
    wins = reconcile.targets(reads, al, pol, duration, said=said)
    if nothing_new(prev, reads, rec["lyrics"], words_now, pol, rereads=bool(wins)) and prev is not None:
        return _keep_last(ctx, rec, prev, path)
    rec["stage"] = "S4" if al else "S3"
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
        "listed": words_now,
    }
    if pol.language != languages.BASE:
        rec["asr"]["language"] = pol.language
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
    """S8 and S9 for an approved track: render, check, tag, install, and move the original to _to_delete (or, with the
    setting "When a clean version arrives" on Keep both, leave it in the album, marked EXPLICIT: ctx.keep_original). A
    song cleaned before (scanned again, with more to clean) is rendered from its original where it is (in _to_delete, or
    in the album), and the new copy replaces the old one, which is kept in _to_delete too (install.replace_clean)."""
    if rec["state"] != "approved":
        raise ValueError(f"{rec['name']} is {rec['state']}, not approved")
    if any(needs_decision(c) for c in rec["candidates"]):
        raise ValueError(f"{rec['name']} still has words waiting for a listen")
    src = Path(rec["file"])
    data = src.read_bytes()
    if tagwriteback.audio_sha(data) != rec["sha"]:
        raise ValueError(f"{src.name}'s audio changed since it was scanned; scan it again")
    if rec.get("bought"):
        raise ValueError(f"{rec['name']}: a clean version bought from a store has taken its place in the album")
    plan = edits(rec)
    out = ctx.store.work_dir(rec["sha"]) / "clean.mp3"
    out.unlink(missing_ok=True)
    ctx.say(f"{src.name}: rendering {len(plan)} edit{'s' if len(plan) != 1 else ''}")
    payload = {"file": str(src), "out": str(out), "technique": ctx.pol.technique_settings(), "edits": plan}
    ans = _call(ctx, "render", payload, rec["sha"])
    verify = worker.rendered(ans, out, {e["tech"] for e in plan})
    rec["stage"] = "S8"
    before = rec.get("output")
    if before and path_key(before["original_moved_to"]) == path_key(src):
        again = install.replace_clean(Path(before["file"]), out, data, ctx.pol.to_delete)
        replaced = [*before.get("replaced", []), again["replaced_to"]]
        output: Output = {
            **before,
            "file": again["file"],
            "sha256": again["sha256"],
            "verify": verify,
            "at": time.time(),
            "replaced": replaced,
        }
        rec.update({"output": output, "state": "installed", "stage": "S9", "note": None})
        ctx.store.save(rec)
        ctx.store.clear_working(rec["sha"])
        return rec
    done = install.install(src, out, data, ctx.pol.to_delete, backup_dir, keep=ctx.keep_original)
    output = {
        "file": done["file"],
        "sha256": done["sha256"],
        "advisory": 2,
        "original_moved_to": done["moved_to"],
        "tag_backup": done["tag_backup"],
        "verify": verify,
        "at": time.time(),
    }
    if ctx.keep_original:
        output["original_kept"] = True
    rec.update({"output": output, "state": "installed", "stage": "S9", "file": done["moved_to"], "note": None})
    ctx.store.save(rec)
    ctx.store.clear_working(rec["sha"])
    return rec
