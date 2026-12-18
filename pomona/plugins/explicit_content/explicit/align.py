"""S4 Align: the lyrics against what the ASR heard, word by word, to say where each expected word should be.

Both sides are sequences of keys (policy.token_key): a listed word is "#<label>" on both sides, any other word a
salted hash, so the words line up without either side's text. For each full ASR pass, difflib's SequenceMatcher
pairs the lyric keys with the pass's keys (its windows' overlaps cut at their middle, so no word is there twice).
Runs of at least align.min_block matched words are anchors.

  - Each expected word (a listed word in the lyrics) gets a predicted window: between the anchors either side of it,
    spread evenly over the words between them, or extrapolated a few words from one side. The pass that places it
    most tightly wins. A word the ASR heard where the lyrics have it is "heard".
  - A stanza is kept in this version when enough of its words matched (align.section_kept_min), else dropped: a
    remix may skip or reorder sections, so an expected word in a dropped stanza is not looked for.
  - context(t) says what the lyrics have at a time: the matched or replaced lyric words around it, whether one of
    them is a hook word (a word, not a stop word, the lyrics repeat at least filters.hook_min_repeats times), and
    which listed words are there. S5's lookalike guard uses it.

Without lyrics nothing is aligned (finding repeated sections from the vocal stem is not part of phase 1)."""

import bisect
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .policy import Cls, Policy
from .protocol import Read, Word
from .reference import LyricToken

NEAR_S = 0.35  # a time is "at" a word of the primary pass when its start is this close
PREDICT_SLACK_S = 0.5  # a hit this far outside an expected word's window is still where the lyrics predict it


@dataclass
class Expected:
    idx: int  # its place in the lyric tokens
    label: str
    cls: Cls
    masked: str
    stanza: int
    line: int
    window: tuple[float, float] | None = None
    heard: bool = False
    by: str | None = None  # the pass that placed it
    section: str = "unknown"  # kept, dropped or unknown


@dataclass
class Context:
    op: str | None  # equal, replace or insert; None when no word of the primary pass is at that time
    labels: list[str] = field(default_factory=list)  # listed words the lyrics have there
    hook: bool = False
    names: list[str] = field(default_factory=list)  # listed words the lyrics have there as a name (Dick, Cock)


@dataclass
class _PassAlign:
    name: str
    words: list[Word]
    anchors: dict[int, tuple[float, float]]  # lyric index -> (start, end) of the matched word
    heard: set[int]
    opcodes: Sequence[tuple[str, int, int, int, int]]
    matched: int


@dataclass
class Alignment:
    tokens: list[LyricToken]
    expected: list[Expected]
    kept: list[int]
    dropped: list[int]
    coverage: float  # the best pass's share of the lyric words matched
    primary: _PassAlign | None
    hooks: set[str]
    slack_s: float

    def context(self, t: float) -> Context:
        """What the lyrics have at time t, from the primary pass's alignment."""
        p = self.primary
        if p is None or not p.words:
            return Context(None)
        starts = [w["t0"] for w in p.words]
        j = bisect.bisect_left(starts, t)
        near = [x for x in (j - 1, j) if 0 <= x < len(starts)]
        j = min(near, key=lambda x: abs(starts[x] - t))
        if abs(starts[j] - t) > NEAR_S:
            return Context(None)
        for tag, i1, i2, j1, j2 in p.opcodes:
            if not j1 <= j < j2:
                continue
            if tag == "insert":
                return Context("insert")
            li = i1 + (j - j1) if tag == "equal" else i1 + round((j - j1) / max(1, j2 - j1) * (i2 - i1))
            span = range(max(i1, li - 1), min(i2, li + 2)) if tag == "replace" else range(li, li + 1)
            toks = [self.tokens[i] for i in span if 0 <= i < len(self.tokens)]
            return Context(
                tag,
                [x["label"] for x in toks if x["label"]],
                any(x["k"] in self.hooks for x in toks),
                [x["name"] for x in toks if x.get("name")],
            )
        return Context(None)

    def predicted(self, t: float, cls: Cls) -> Expected | None:
        """The expected word of this class whose predicted window holds time t (give or take the slack)."""
        best: tuple[float, Expected] | None = None
        for e in self.expected:
            if e.cls != cls or e.window is None:
                continue
            a, b = e.window
            far = abs(t - (a + b) / 2)
            if a - self.slack_s <= t <= b + self.slack_s and (best is None or far < best[0]):
                best = (far, e)
        return best[1] if best else None


def full_passes(reads: list[Read]) -> list[str]:
    """The names of the passes that read the whole track (every pass but the targeted small-model one)."""
    return sorted({r["pass"] for r in reads if r["pass"] != "small"})


def pass_words(reads: list[Read], name: str) -> list[Word]:
    """One pass's words in time order, each once: where two windows overlap, each keeps the words that start in its
    half of the overlap."""
    wins = sorted((r for r in reads if r["pass"] == name), key=lambda r: r["win"][0])
    out: list[Word] = []
    for i, r in enumerate(wins):
        a, b = r["win"]
        lo = (a + wins[i - 1]["win"][1]) / 2 if i and wins[i - 1]["win"][1] > a else a
        hi = (b + wins[i + 1]["win"][0]) / 2 if i + 1 < len(wins) and wins[i + 1]["win"][0] < b else b
        out += [w for w in r["words"] if lo <= w["t0"] < hi or (i + 1 == len(wins) and w["t0"] == hi)]
    return sorted(out, key=lambda w: w["t0"])


def _align_pass(tokens: list[LyricToken], words: list[Word], name: str, pol: Policy) -> _PassAlign:
    a = [t["k"] for t in tokens]
    b = [w["k"] for w in words]
    sm = SequenceMatcher(None, a, b, autojunk=False)
    anchors: dict[int, tuple[float, float]] = {}
    heard: set[int] = set()
    for i, j, size in sm.get_matching_blocks():
        for o in range(size):
            w = words[j + o]
            if a[i + o].startswith("#"):
                heard.add(i + o)
                anchors[i + o] = (w["t0"], w["t1"])
            elif size >= pol.min_block:
                anchors[i + o] = (w["t0"], w["t1"])
    return _PassAlign(name, words, anchors, heard, sm.get_opcodes(), len(anchors))


def _window(i: int, pa: _PassAlign, keys: list[int], pol: Policy) -> tuple[float, float] | None:
    """The predicted window of lyric word i from the anchors either side of it."""
    k = bisect.bisect_left(keys, i)
    prev = keys[k - 1] if k > 0 else None
    k = bisect.bisect_right(keys, i)
    nxt = keys[k] if k < len(keys) else None
    use_prev = prev is not None and i - prev <= pol.max_gap
    use_next = nxt is not None and nxt - i <= pol.max_gap
    s = pol.slack_s
    if use_prev and use_next and prev is not None and nxt is not None:
        ta, tb = pa.anchors[prev][1], pa.anchors[nxt][0]
        if 0 < tb - ta <= pol.max_span_s:
            per = (tb - ta) / (nxt - prev - 1)
            s0 = ta + (i - prev - 1) * per
            return round(max(ta - 0.05, s0 - s), 3), round(min(tb + 0.05, s0 + per + s), 3)
        if tb <= ta:
            return round(min(ta, tb) - s, 3), round(max(ta, tb) + s, 3)
        use_next = (nxt - i) < (i - prev)  # a pause between them: the nearer side only
        use_prev = not use_next
    if use_prev and prev is not None:
        s0 = pa.anchors[prev][1] + (i - prev - 1) * pol.word_s
        return round(s0 - s, 3), round(s0 + pol.word_s + s, 3)
    if use_next and nxt is not None:
        e1 = pa.anchors[nxt][0] - (nxt - i - 1) * pol.word_s
        return round(e1 - pol.word_s - s, 3), round(e1 + s, 3)
    return None


def _sections(tokens: list[LyricToken], matched: set[int], pol: Policy) -> tuple[list[int], list[int]]:
    stanzas = sorted({t["stanza"] for t in tokens})
    kept: list[int] = []
    dropped: list[int] = []
    for s in stanzas:
        idx = [i for i, t in enumerate(tokens) if t["stanza"] == s]
        share = sum(1 for i in idx if i in matched) / len(idx)
        (kept if share >= pol.section_kept_min else dropped).append(s)
    return kept, dropped


def align(tokens: list[LyricToken], reads: list[Read], pol: Policy, salt: str) -> Alignment:
    """S4: align the lyric tokens with each full pass and place every expected word."""
    expected = [
        Expected(i, t["label"], t["cls"], t["m"] or "", t["stanza"], t["line"])
        for i, t in enumerate(tokens)
        if t["label"] and t["cls"]
    ]
    counts = Counter(t["k"] for t in tokens if not t["label"] and not t.get("name"))
    stops = pol.stop_keys(salt)
    hooks = {k for k, n in counts.items() if n >= pol.hook_min and k not in stops}
    aligned = [_align_pass(tokens, pass_words(reads, name), name, pol) for name in full_passes(reads)]
    aligned = [p for p in aligned if p.words]
    primary = max(aligned, key=lambda p: p.matched, default=None)
    coverage = round(primary.matched / len(tokens), 3) if primary and tokens else 0.0
    for e in expected:
        for pa in aligned:
            keys = sorted(pa.anchors)
            if e.idx in pa.heard:
                t0, t1 = pa.anchors[e.idx]
                win: tuple[float, float] | None = (round(t0 - pol.slack_s, 3), round(t1 + pol.slack_s, 3))
                e.heard = True
            else:
                win = _window(e.idx, pa, keys, pol)
            if win and (e.window is None or win[1] - win[0] < e.window[1] - e.window[0]):
                e.window, e.by = win, pa.name
    kept: list[int] = []
    dropped: list[int] = []
    if coverage >= pol.min_coverage:
        kept, dropped = _sections(tokens, set().union(*(set(p.anchors) for p in aligned)), pol)
        for e in expected:
            e.section = "dropped" if e.stanza in dropped and not e.heard else "kept"
    return Alignment(tokens, expected, kept, dropped, coverage, primary, hooks, PREDICT_SLACK_S)
