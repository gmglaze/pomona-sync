"""S5 Reconcile and score: what the ASR heard, against what the lyrics and Apple say, settled by a fixed rule table.
Also the pure steps the pipeline takes between worker calls: which windows the small model re-reads (S3), the edit
window, the repeat distances from the word onsets and the donor for a splice (S6), and the techniques offered, their
probes, the default pick and the auto-approve bar (S7).

Hits are listed words heard at or above the sub-gate (asr.subgate_keep). Hits of one class closer than
filters.cluster_s are one candidate. Its evidence: how many reads (windows) heard it out of the reads that covered
its time, the best probability, the models, and these flags:

  loop            every hit of it is a loop token: in its window, at least filters.loop_min_tokens tokens of the same
                  word with no length or sharing a start time (a looping decoder, not a sung word)
  tail            it was heard only in a full pass's last, short window (under filters.tail_window_s)
  lyric_predicted the lyrics have a word of its class there (S4's predicted window, or matched in place)
  near_hook_word  the lyrics have a repeated hook word there instead (the accent / lookalike guard)
  sub_gate        its best probability is under asr.gate
  lyric_name      the heard word is a name the lyrics have there (Dick, Cock), matched in place and nothing
                  predicts a listed word there (18 Dec 2026)

The rule table, first match wins (rule names are recorded with each candidate):

  loop             loop, not predicted                               dropped
  loop_predicted   loop, but the lyrics predict a word there         suspect
  tail             tail, not predicted, and at least
                   filters.tail_rereads re-reads heard nothing      dropped
  tail_unverified  tail, not predicted, too few re-reads             suspect
  predicted        the lyrics predict it (any probability >= sub-gate) confirmed
  name             the lyrics have a name there, not the word        dropped
  sub_gate         under the gate and nothing predicts it            dropped
  hook_word        lyrics usable, a hook word there                  dropped
  unsupported      lyrics usable, heard once, and the lyrics have
                   no word of its class at all                       dropped
  not_in_lyrics    lyrics usable, not predicted                      suspect
  apple_explicit   no lyrics, Apple explicit, 2+ reads               confirmed
  single_read      no lyrics, heard once                             suspect
  heard            anything else                                     suspect

Then each expected word of a class to clean that no confirmed or suspect candidate covers is matched to a word of the
same label heard within align.near_s of its window that the lyrics didn't place (rule not_in_lyrics) and no other
expected word took: the window was off, the word is the same one, and that candidate is confirmed (rule
"predicted_near"). 3 Dec 2026: a window extrapolated 4.4 s late left the heard word a suspect and listed the expected
one again as a false positive. Every expected word still not covered becomes a candidate
"expected-unlocated" at its predicted window (rule "expected"), for the listening queue; one with no window is listed
as unplaced, and one in a stanza this version drops is left out. A candidate of a class the policy keeps (mild_keep)
gets action "keep": listed, never cleaned. Ambiguous candidates (suspect) go to the listening queue: the design's
BB2, a language model that would settle some of them first, is not part of phase 1."""

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from typing import cast

from .align import Alignment
from .policy import SUBSTITUTES, Cls, Policy
from .protocol import DonorHit, DonorSearch, Read, Render, Tech, Word
from .record import Auto, Candidate, Donor, Evidence, Flags, Hit, LyricEntry, Lyrics, Probe, Status

XF_S = 0.010  # the renderer's crossfade either side of an edit
MAX_D_S = 4.0  # a repeat donor further away than this sounds wrong
TARGET_MERGE_S = 2.0
TARGET_SHAPES = ((-10.0, 6.0), (-6.0, 10.0), (-4.0, 4.0))  # 16 s, 16 s and 8 s windows around a target
FULL = "full"


@dataclass
class _Hit:
    read: int
    word: Word
    pass_name: str
    model: str
    loop: bool


def _loop_tokens(r: Read, pol: Policy) -> set[int]:
    """Indexes of the loop tokens in one read: per label, the tokens with no length or a start another shares, when
    there are at least loop_min of them."""
    out: set[int] = set()
    by_label: dict[str, list[int]] = {}
    for i, w in enumerate(r["words"]):
        if w["label"]:
            by_label.setdefault(w["label"], []).append(i)
    for idx in by_label.values():
        starts = Counter(round(r["words"][i]["t0"], 2) for i in idx)
        odd = [
            i
            for i in idx
            if r["words"][i]["t1"] - r["words"][i]["t0"] <= pol.loop_zero_s or starts[round(r["words"][i]["t0"], 2)] > 1
        ]
        if len(odd) >= pol.loop_min:
            out.update(odd)
    return out


def hits(reads: list[Read], pol: Policy) -> list[_Hit]:
    """Every listed word heard at or above the sub-gate, with its read and whether it is a loop token."""
    out: list[_Hit] = []
    for n, r in enumerate(reads):
        loops = _loop_tokens(r, pol)
        for i, w in enumerate(r["words"]):
            if w["label"] and w["p"] >= pol.subgate:
                out.append(_Hit(n, w, r["pass"], r["model"], i in loops))
    return sorted(out, key=lambda h: (h.word["t0"], h.read))


def _clusters(hs: list[_Hit], pol: Policy) -> list[tuple[Cls, list[_Hit]]]:
    out: list[tuple[Cls, list[_Hit]]] = []
    open_: dict[Cls, list[_Hit]] = {}
    for h in hs:
        cls = pol.cls_of(h.word["label"] or "")
        if cls is None:
            continue
        cur = open_.get(cls)
        if cur and h.word["t0"] - cur[-1].word["t0"] <= pol.cluster_s:
            cur.append(h)
        else:
            open_[cls] = [h]
            out.append((cls, open_[cls]))
    return out


def _is_tail_window(r: Read, pol: Policy, duration: float) -> bool:
    a, b = r["win"]
    return r["pass"] != "small" and b - a < pol.tail_window_s and b >= duration - 0.5


def _rep(cluster: list[_Hit]) -> _Hit:
    """The hit whose times the candidate takes: the small model's surest, else the surest of all."""
    small = [h for h in cluster if h.model == "small"]
    return max(small or cluster, key=lambda h: (h.word["p"], -h.word["t0"]))


def _flags(
    cls: Cls, cluster: list[_Hit], t: float, reads: list[Read], al: Alignment | None, pol: Policy, duration: float
) -> tuple[Flags, int, int, int]:
    """(the flags, reads agreeing, reads run, re-reads that heard nothing) of one candidate."""
    agreeing = {h.read for h in cluster}
    run = [n for n, r in enumerate(reads) if r["win"][0] - 0.05 <= t <= r["win"][1] + 0.05]
    tails = {n for n in run if _is_tail_window(reads[n], pol, duration)}
    tail = bool(agreeing) and agreeing <= tails
    rereads = len([n for n in run if n not in agreeing and n not in tails])
    predicted, hook, name = False, False, False
    if al is not None and al.coverage >= pol.min_coverage:
        ctx = al.context(t)
        same = [lb for lb in ctx.labels if pol.cls_of(lb) == cls]
        predicted = al.predicted(t, cls) is not None or (ctx.op == "equal" and bool(same))
        hook = ctx.hook and not same and ctx.op == "replace"
        label = _rep(cluster).word["label"]
        name = not predicted and ctx.op == "equal" and label is not None and label in ctx.names
    p_max = max(h.word["p"] for h in cluster)
    flags: Flags = {
        "loop": all(h.loop for h in cluster),
        "tail": tail,
        "lyric_predicted": predicted,
        "near_hook_word": hook and not predicted,
        "sub_gate": p_max < pol.gate,
        "lyric_name": name,
    }
    return flags, len(agreeing), len(run), rereads


def _rule(
    f: Flags, agreeing: int, rereads: int, lyrics_usable: bool, has_class: bool, apple: str | None, pol: Policy
) -> tuple[Status, str, str]:
    """The rule table (see the module's docstring): (status, rule, reason)."""
    pred = f["lyric_predicted"]
    if f["loop"]:
        if not pred:
            return "dropped", "loop", "loop artifact: the same word repeats with no length in one window"
        return "suspect", "loop_predicted", "looping tokens, but the lyrics have a word here"
    if f["tail"] and not pred:
        if rereads >= pol.tail_rereads:
            return "dropped", "tail", "heard only in the last short window; re-reads don't hear it"
        return "suspect", "tail_unverified", "heard only in the last short window, not re-read enough"
    if pred:
        if f["sub_gate"]:
            return "confirmed", "predicted", "heard under the gate, where the lyrics have it"
        return "confirmed", "predicted", "heard where the lyrics have it"
    if f.get("lyric_name"):
        return "dropped", "name", "the lyrics have a name here, not the word"
    if f["sub_gate"]:
        return "dropped", "sub_gate", "under the gate, and nothing predicts it"
    if lyrics_usable:
        if f["near_hook_word"]:
            return "dropped", "hook_word", "a misread: the lyrics have a repeated hook word here"
        if agreeing == 1 and not has_class:
            return "dropped", "unsupported", "a single hit, and the lyrics have no such word"
        return "suspect", "not_in_lyrics", "heard, but the lyrics don't have it here"
    if apple == "explicit" and agreeing >= 2:
        return "confirmed", "apple_explicit", "heard in 2 or more reads, and Apple marks the original explicit"
    if agreeing == 1:
        return "suspect", "single_read", "heard in one read only, and there are no lyrics to check"
    return "suspect", "heard", "heard, with no lyrics to check"


def edit_window(t0: float, t1: float, pol: Policy) -> list[float]:
    """The initial edit window: the word's start plus window.head_ms (negative: earlier) to its end plus tail_ms."""
    return [round(max(0.0, t0 + pol.head_ms / 1000), 3), round(t1 + pol.tail_ms / 1000, 3)]


def _candidate(
    cls: Cls,
    cluster: list[_Hit],
    reads: list[Read],
    al: Alignment | None,
    lyrics: Lyrics,
    apple: str | None,
    pol: Policy,
    duration: float,
) -> Candidate:
    rep = _rep(cluster)
    t0, t1 = rep.word["t0"], rep.word["t1"]
    flags, agreeing, run, rereads = _flags(cls, cluster, t0, reads, al, pol, duration)
    usable = al is not None and al.coverage >= pol.min_coverage
    status, rule, reason = _rule(flags, agreeing, rereads, usable, lyrics["totals"].get(cls, 0) > 0, apple, pol)
    ev: Evidence = {
        "reads_agreeing": agreeing,
        "reads_run": run,
        "p_max": round(max(h.word["p"] for h in cluster), 3),
        "models": sorted({h.model for h in cluster}),
        "lyric": ("predicted" if flags["lyric_predicted"] else "not predicted") if usable else "no lyrics",
        "flags": flags,
        "hits": [_hit(h, reads) for h in cluster],
        "apple": apple,
    }
    label = rep.word["label"] or ""
    return {
        "id": "",
        "t0": round(t0, 3),
        "t1": round(t1, 3),
        "label": label,
        "cls": cls,
        "masked": rep.word["m"] or "",
        "action": pol.action(cls),
        "status": status,
        "rule": rule,
        "reason": reason,
        "evidence": ev,
        "window": edit_window(t0, t1, pol),
    }


def _hit(h: _Hit, reads: list[Read]) -> Hit:
    out: Hit = {
        "t0": round(h.word["t0"], 3),
        "t1": round(h.word["t1"], 3),
        "p": round(h.word["p"], 3),
        "label": h.word["label"] or "",
        "masked": h.word["m"] or "",
        "read": f"{h.pass_name}@{reads[h.read]['win'][0]:g}",
    }
    if h.loop:
        out["loop"] = True
    return out


def all_hits(reads: list[Read], pol: Policy) -> list[Hit]:
    """Every masked hit at or above the sub-gate, for the record's ASR summary."""
    return [_hit(h, reads) for h in hits(reads, pol)]


def _expected_candidates(
    found: list[Candidate], al: Alignment, apple: str | None, pol: Policy
) -> tuple[list[Candidate], list[LyricEntry]]:
    """The expected words no candidate covers: candidates at their predicted windows, or unplaced."""
    out: list[Candidate] = []
    unplaced: list[LyricEntry] = []
    live = [c for c in found if c["status"] != "dropped"]
    taken: set[int] = set()  # the heard words an expected word took (by id)
    for e in al.expected:
        if pol.action(e.cls) != "clean" or e.section == "dropped":
            continue
        entry: LyricEntry = {
            "label": e.label,
            "cls": e.cls,
            "masked": e.masked,
            "count": 1,
            "stanza": e.stanza,
            "line": e.line,
        }
        if e.window is None:
            unplaced.append(entry)
            continue
        a, b = e.window
        if any(c["cls"] == e.cls and a - al.slack_s <= c["t0"] <= b + al.slack_s for c in live):
            continue
        near = _near(live, taken, e.label, a, b, pol.near_s)
        if near is not None:
            taken.add(id(near))
            gap = min(abs(near["t0"] - a), abs(near["t0"] - b))
            near["status"], near["rule"] = "confirmed", "predicted_near"
            near["reason"] = f"heard {gap:.1f} s from where the lyrics have it (stanza {e.stanza})"
            near["evidence"]["lyric"] = "predicted"
            near["evidence"]["flags"]["lyric_predicted"] = True
            continue
        flags: Flags = {
            "loop": False,
            "tail": False,
            "lyric_predicted": True,
            "near_hook_word": False,
            "sub_gate": False,
        }
        ev: Evidence = {
            "reads_agreeing": 0,
            "reads_run": 0,
            "p_max": None,
            "models": [],
            "lyric": "expected",
            "flags": flags,
            "hits": [],
            "apple": apple,
        }
        out.append(
            {
                "id": "",
                "t0": a,
                "t1": b,
                "label": e.label,
                "cls": e.cls,
                "masked": e.masked,
                "action": "clean",
                "status": "expected-unlocated",
                "rule": "expected",
                "reason": f"the lyrics have it here (stanza {e.stanza}); the audio scan didn't hear it",
                "evidence": ev,
                "window": [a, b],
            }
        )
    return out, unplaced


def _near(live: list[Candidate], taken: set[int], label: str, a: float, b: float, near_s: float) -> Candidate | None:
    """The heard word of this label nearest the window [a, b], within near_s of it, that the lyrics didn't place and
    no other expected word took; None when there is none."""

    def gap(c: Candidate) -> float:
        return 0.0 if a <= c["t0"] <= b else min(abs(c["t0"] - a), abs(c["t0"] - b))

    free = [
        c
        for c in live
        if c["rule"] == "not_in_lyrics" and c["label"] == label and id(c) not in taken and gap(c) <= near_s
    ]
    return min(free, key=gap, default=None)


def reconcile(
    reads: list[Read], al: Alignment | None, lyrics: Lyrics, apple: str | None, pol: Policy, duration: float
) -> tuple[list[Candidate], list[LyricEntry]]:
    """S5: the candidates, in time order and numbered c1, c2, ..., and the expected words that couldn't be placed."""
    cands = [
        _candidate(cls, cl, reads, al, lyrics, apple, pol, duration) for cls, cl in _clusters(hits(reads, pol), pol)
    ]
    unplaced: list[LyricEntry] = []
    if al is not None and al.coverage >= pol.min_coverage:
        more, unplaced = _expected_candidates(cands, al, apple, pol)
        cands += more
    cands.sort(key=lambda c: c["t0"])
    for n, c in enumerate(cands, 1):
        c["id"] = f"c{n}"
    return cands, unplaced


def carry_decisions(old: list[Candidate], new: list[Candidate], within_s: float = 0.3) -> int:
    """Decisions from an earlier scan of the same audio go to the new candidate of the same class at the same time.
    Returns how many were carried."""
    n = 0
    for c in new:
        prev = next(
            (o for o in old if o.get("decision") and o["cls"] == c["cls"] and abs(o["t0"] - c["t0"]) <= within_s), None
        )
        if prev is not None:
            c["decision"] = prev.get("decision")
            n += 1
    return n


# ---- S3: the targeted re-reads --------------------------------------------------------------------------------------


def targets(
    reads: list[Read], al: Alignment | None, pol: Policy, duration: float, said: Collection[Cls] = ()
) -> list[list[float]]:
    """The windows the small model re-reads: three shifted windows (16 s, 16 s and 8 s) around each full-pass hit at
    or over the gate, each sub-gate hit where the lyrics predict a word, each sub-gate hit of a class to clean that the
    lyrics have anywhere (said: those classes), and each expected word not heard.

    The third kind (8 Dec 2026): Afrojack's As Your Friend has its two strong words in a chant under the beat, in the
    two stanzas the alignment always judged missing from this version (coverage under 0.42). The base passes heard
    the f-word at 0.26 to 0.30 in every scan, under the gate, so whether the small model looked depended on the
    alignment happening to line up there: three scans of six re-read it and sent the song to be listened to (a strong
    word at 0.99), the other three left it clean. The owner heard the chant five times by ear. The lyrics saying the
    song has such a word at all is now reason enough for the small model to look."""
    centers: list[float] = []
    usable = al is not None and al.coverage >= pol.min_coverage
    for h in hits([r for r in reads if r["pass"] != "small"], pol):
        cls = pol.cls_of(h.word["label"] or "")
        if (
            h.word["p"] >= pol.gate
            or (usable and al is not None and cls and al.predicted(h.word["t0"], cls))
            or (cls in said and pol.action(cls) == "clean")
        ):
            centers.append(h.word["t0"])
    if al is not None and usable:
        centers += [(e.window[0] + e.window[1]) / 2 for e in al.expected if e.window and not e.heard]
    merged: list[float] = []
    for c in sorted(centers):
        if not merged or c - merged[-1] > TARGET_MERGE_S:
            merged.append(c)
    out: list[list[float]] = []
    for c in merged:
        for lo, hi in TARGET_SHAPES[: pol.targeted_windows]:
            a, b = round(max(0.0, c + lo), 1), round(min(duration, c + hi), 1)
            if b - a >= 2 and [a, b] not in out:
                out.append([a, b])
    return out[: pol.max_targeted]


# ---- S6: what the worker is asked about each candidate, and the repeat distances -------------------------------


def onsets(reads: list[Read]) -> list[float]:
    """Every word start any read heard, in order, each once (starts closer than 30 ms are one)."""
    out: list[float] = []
    for t in sorted(w["t0"] for r in reads for w in r["words"]):
        if not out or t - out[-1] > 0.03:
            out.append(round(t, 3))
    return out


def neighbours(reads: list[Read], t0: float, t1: float) -> tuple[float | None, float | None]:
    """(the end of the last word before t0, the start of the first word after t1) in any read."""
    ends = [w["t1"] for r in reads for w in r["words"] if w["t1"] < t0 - 0.02]
    starts = [w["t0"] for r in reads for w in r["words"] if w["t0"] > t1 + 0.02]
    return (round(max(ends), 3) if ends else None), (round(min(starts), 3) if starts else None)


def segment(t0: float, t1: float, pol: Policy, duration: float, around: float | None = None) -> list[float]:
    """The stretch of the track the worker separates into stems for one word: segment_s either side (or around)."""
    s = pol.segment_s if around is None else around
    return [round(max(0.0, t0 - s), 3), round(min(duration or t1 + s, t1 + s), 3)]


def avoid_windows(cands: list[Candidate], but: Candidate | None = None) -> list[list[float]]:
    """Where a repeat's or a splice's source may not be: the window of every candidate the rules didn't drop (one to
    clean or one the policy keeps: a listed word either way), but the one given."""
    return [list(c["window"]) for c in cands if c["status"] != "dropped" and c is not but]


def donor_search(reads: list[Read], cands: list[Candidate], pol: Policy) -> DonorSearch:
    """What S6 asks the worker for a donor splice: the policy's donor settings, and where no donor may be: every
    listed word any read heard (dropped or not: a distant donor is chosen without a listen) and every candidate's
    window."""
    heard = [[round(h.word["t0"], 3), round(h.word["t1"], 3)] for h in hits(reads, pol)]
    avoid: list[list[float]] = []
    for a, b in sorted(heard + [list(c["window"]) for c in cands]):  # one interval for every overlapping run
        if avoid and a <= avoid[-1][1]:
            avoid[-1][1] = max(avoid[-1][1], b)
        else:
            avoid.append([a, b])
    return {
        "avoid": avoid,
        "min_lag_s": pol.donor_min_lag_s,
        "context_s": pol.donor_context_s,
        "min_score": pol.donor_min_score,
        "margin_s": pol.donor_margin_s,
        "count": 3,
    }


def pick_donor(
    t0: float, t1: float, found: list[DonorHit], search: DonorSearch, pol: Policy, duration: float
) -> Donor | None:
    """The donor for a splice: the worker's best that holds (checked again here: far enough, inside the track, clear
    of every listed word and window by the margin, and scored at least min_score), with the stretch around it the
    worker separates into stems."""
    m = search["margin_s"]
    for d in found:
        a, b = t0 + d["lag"], t1 + d["lag"]
        if abs(d["lag"]) < search["min_lag_s"] or d["score"] < search["min_score"] or a - XF_S < 0:
            continue
        if (duration and b + XF_S > duration) or any(a - m < y and b + m > x for x, y in search["avoid"]):
            continue
        return {
            "lag": d["lag"],
            "t0": round(a, 3),
            "t1": round(b, 3),
            "score": d["score"],
            "seg": segment(a, b, pol, duration, pol.donor_segment_s),
        }
    return None


def repeat_distances(
    t0: float, t1: float, starts: list[float], avoid: list[list[float]], seg: list[float]
) -> tuple[float | None, float | None]:
    """(D for repeat_prev, D for repeat_next) from the word onsets. repeat_prev: the latest earlier onset whose donor
    (the same length from that onset) ends before the target with room for the crossfades; repeat_next: the first
    onset after the target. A donor that overlaps another edit, leaves the stem segment or is more than 4 s away is
    no donor."""
    length = t1 - t0

    def clear(a: float, b: float) -> bool:
        return seg[0] <= a - XF_S and b + XF_S <= seg[1] and all(b + XF_S <= x0 or a - XF_S >= x1 for x0, x1 in avoid)

    prev = [o for o in starts if o + length + 2 * XF_S <= t0 and t0 - o <= MAX_D_S and clear(o, o + length)]
    nxt = [o for o in starts if o >= t1 + 2 * XF_S and o - t0 <= MAX_D_S and clear(o, o + length)]
    return (round(t0 - max(prev), 3) if prev else None), (round(min(nxt) - t0, 3) if nxt else None)


# ---- S7: probes, the default pick and the auto-approve bar ----------------------------------------------------------


def probe_name(tech: str, offset_ms: int) -> str:
    """A probe's file-safe name: mute_0, winchk_m20 (20 ms earlier), mute_p10 (10 ms later)."""
    return f"{tech}_{'m' if offset_ms < 0 else 'p' if offset_ms > 0 else ''}{abs(offset_ms)}"


def renders(c: Candidate, pol: Policy, duration: float = 0.0) -> list[Render]:
    """What the listener can hear for one candidate, all made in the one probes run: the original, the full mix
    silenced (WINCHK) and the vocal muted at each start bracket, every other technique offered (at the start as
    found), and for a donor splice the donor as it is (donor_source, an excerpt around the donor)."""
    out: list[Render] = [{"name": "original", "tech": "original", "offset_ms": 0}]
    for tech in ("winchk", "mute"):
        for b in pol.brackets_ms:
            out.append({"name": probe_name(tech, b), "tech": "winchk" if tech == "winchk" else "mute", "offset_ms": b})
    loc = c.get("locate")
    if not loc:
        return out
    donor = loc.get("donor")
    for t in c.get("techniques") or techniques(c, pol):
        r: Render = {"name": probe_name(t, 0), "tech": cast(Tech, t), "offset_ms": 0}
        if t in ("repeat_prev", "repeat_next"):
            dist = loc["d_prev"] if t == "repeat_prev" else loc["d_next"]
            if not dist:
                continue
            r["D"] = dist
        elif t == "donor":
            if not donor:
                continue
            r["lag"], r["dseg"] = donor["lag"], donor["seg"]
        if t != "mute":  # mute has its probes at every bracket already
            out.append(r)
    if donor and any(r["tech"] == "donor" for r in out):
        src = excerpt_at(donor["t0"], donor["t1"], pol.excerpt_s, duration)
        out.append({"name": probe_name("donor_source", 0), "tech": "donor_source", "offset_ms": 0, "ctx": src})
    return out


def excerpt_at(t0: float, t1: float, length: float, duration: float) -> list[float]:
    """length seconds around [t0, t1], inside the track."""
    mid = (t0 + t1) / 2
    a = max(0.0, mid - length / 2)
    b = min(duration or a + length, a + length)
    return [round(max(0.0, b - length), 3), round(b, 3)]


def excerpt(c: Candidate, pol: Policy, duration: float) -> list[float]:
    """The probes' excerpt: excerpt_s around the word, inside the track."""
    return excerpt_at(c["t0"], c["t1"], pol.excerpt_s, duration)


def techniques(c: Candidate, pol: Policy) -> list[str]:
    """The techniques offered for a candidate, in the policy's order: those that can be rendered for it (a repeat
    needs its distance, a splice its donor; every other one only the stems around the word)."""
    loc = c.get("locate")
    if not loc:
        return ["mute"]
    have = {"repeat_prev": bool(loc["d_prev"]), "repeat_next": bool(loc["d_next"]), "donor": bool(loc.get("donor"))}
    return [t for t in pol.technique_order if have.get(t, True)] or ["mute"]


def default_technique(c: Candidate, pol: Policy) -> str:
    """The owner's table, by the vocal's share of the energy inside the window: under mute_safe_vocal_share mute is
    safe (the instrumental covers the gap); otherwise the first replacement offered (repeat previous, the strong
    default; then a donor splice, for when the bar before is silent or carries a listed word itself; then repeat
    next); with none, mute while the share is under substitute_default_above, and over it never mute: the first other
    technique in the policy's order (vocal reverse, which keeps the energy). An unknown share is not low."""
    can = c.get("techniques") or techniques(c, pol)
    loc = c.get("locate")
    share = loc["vocal_share"] if loc else None
    low = share is not None and share < pol.mute_safe_vocal_share
    if low and "mute" in can:
        return "mute"
    sub = next((t for t in can if t in SUBSTITUTES), None)
    if sub:
        return sub
    if "mute" in can and (share is None or share < pol.substitute_default_above):
        return "mute"
    return next((t for t in can if t != "mute"), can[0])


def heard_probes(c: Candidate, probes: list[Probe], pol: Policy) -> None:
    """S7, once the probes are made: a replacement whose source turned out silent (quieter than the word's vocal by
    more than max_gain_db: nothing is sung there, so level-matching would only raise the bleed) is no longer offered,
    nor its probes; then the default pick again, from what is left. An approval carried over from an earlier scan
    whose technique is no longer offered is cleared, so the word is listened to again."""
    silent = {p["tech"] for p in probes if p.get("donor_db", 0.0) < -pol.max_gain_db}
    if "donor" in silent:
        silent.add("donor_source")
    c["techniques"] = [t for t in c.get("techniques", []) if t not in silent] or ["mute"]
    c["probes"] = [p for p in probes if p["tech"] not in silent]
    c["technique"] = default_technique(c, pol)
    d = c.get("decision")
    if d and d["action"] == "approve" and d["technique"] not in c["techniques"]:
        c["decision"] = None


def auto_approve(c: Candidate, pol: Policy) -> Auto:
    """Whether an edit meets the auto-approve bar (design S7): confirmed, mute, vocal share under the limit, a clear
    onset, and the mute probe not over the source's ceiling. Eligible or not, it is only approved without a listen
    when auto_approve.enabled is on."""
    why: list[str] = []
    loc = c.get("locate")
    if pol.auto_require_confirmed and c["status"] != "confirmed":
        why.append("not confirmed by the rules")
    if c.get("technique") != "mute":
        why.append("the default technique is not mute")
    share = loc["vocal_share"] if loc else None
    if share is None or share >= pol.auto_max_vocal_share:
        why.append(f"vocal share not under {round(pol.auto_max_vocal_share * 100)}%")
    if pol.auto_require_onset and not (loc and loc["onset_found"]):
        why.append("no clear onset found")
    mute = [p for p in c.get("probes", []) if p["tech"] == "mute" and p["offset_ms"] == 0]
    if not mute:
        why.append("no mute probe")
    elif mute[0]["over"]:
        why.append("the mute peaks over the source's ceiling")
    return {"eligible": not why, "why_not": why}
