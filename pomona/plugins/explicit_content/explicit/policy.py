"""The explicit-content policy (design section 6): which words are cleaned and which are kept, the techniques in the
order they are offered and tried, their settings, the ASR, window, probe and filter parameters, and when an edit may
be approved without a listen. These are the defaults; the user's rules.json may override any of them under the key
"explicit_pipeline" (only the keys given there change; a value of the wrong kind or out of range is ignored and listed
in problems).

Techniques. Each replaces what is sung over the word's window, at full strength across the window and crossfaded
only outside it:

  repeat_prev      the vocal replaced by the same length of vocal from the word onset before it (level-matched)
  donor            the vocal replaced by the vocal at the same place in a recurrence of the music elsewhere in the
                   song (a donor splice, level-matched; the donor is found automatically and shown)
  repeat_next      the vocal replaced by the vocal from the word onset after it (level-matched)
  mute             the vocal stem silenced
  vocal_reverse    the vocal stem reversed (keeps its energy; can read as a deliberate effect)
  muffle           the vocal stem low-passed at techniques.muffle_hz
  duck             the vocal stem turned down by techniques.duck_db
  fullmix_reverse  the whole mix reversed, for when the stems are no use

technique_order lists the ones offered, in that order. The default pick follows the owner's table (reconcile.
default_technique): mute when the vocal's share of the window is under mute_safe_vocal_share; otherwise the first
replacement offered (repeat_prev, donor, repeat_next) that has a usable source; failing that mute while the share is
under substitute_default_above, and above it the first other technique (vocal_reverse by default). Pitch shift is
not offered: it does not mask a word.

Words. The wordlist is compact patterns, one per label: letters, and a trailing * for any ending; a label may list
several spellings, separated by | ("abc*|abd*"). A label names a word without spelling it ("f-word"); records, the
window and the logs only ever show a label and a masked form ("f***").
A token matches its label's pattern plainly, or in a masked form a lyrics site or the ASR printed ("f**k", "s***":
the first letter, and stars or the pattern's own letters for the rest). Each label belongs to one class:

  strong       always cleaned
  mild_clean   cleaned (the user's choice)
  mild_keep    left in (the user's choice)

Languages (languages.py, 28 Dec 2026). The words above are English, checked for every song. Policy.for_language adds a
song's own language's words after them; a language's elided article may be written onto a word ("d'" and the like).

Tokens. A word is compared, aligned and classified as norm(word): case folded, punctuation other than ' and * removed.
The audio worker applies the same norm and the same patterns, and returns each word as a key, never as text: a
profanity's key is "#<label>", any other word's is a salted hash (token_key) that means nothing outside one scan. So
neither the ASR's words nor the lyrics' are ever stored, logged or sent anywhere in readable form."""

import copy
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, TypedDict, cast

from ....core.models import JSONObject
from .. import languages
from .protocol import Tech

Cls = languages.Cls
Action = Literal["clean", "keep"]
Technique = Tech  # the protocol's names
CLASSES: tuple[Cls, ...] = ("strong", "mild_clean", "mild_keep")
CLEAN_CLASSES: tuple[Cls, ...] = ("strong", "mild_clean")
TECHNIQUES: tuple[Technique, ...] = (
    "repeat_prev",
    "donor",
    "repeat_next",
    "mute",
    "vocal_reverse",
    "muffle",
    "duck",
    "fullmix_reverse",
)
SUBSTITUTES: tuple[Technique, ...] = ("repeat_prev", "donor", "repeat_next")  # other singing in place of the word
TO_DELETE = ("beside", "inside")

# Compact patterns (letters, then * for any ending). Labels name the words in everything Pomona shows or keeps.
DEFAULT_WORDS: dict[str, str] = {
    "mf-word": "motherfuck*",
    "f-word": "fuck*",
    "s-word": "shit*",
    "bs-word": "bullshit*",
    "b-word": "bitch*",
    "c-word": "cunt*",
    # the n-word in every spelling lyrics and the ASR use, however it is used (3 Dec 2026: not listened for before)
    "n-word": "nigg*|niga*|nikka*",
    # the import's lyrics screen counted these strong and the scan didn't listen for them (4 Dec 2026)
    "p-word": "pussy|pussies",
    "d-word": "dick|dicks|dickhead*",
    "ck-word": "cock|cocks|cocksucker*",
    "wh-word": "whore*|hoe|hoes|slut*",
    "ah-word": "asshole*",
    "gd-word": "goddamn*",
    "dm-word": "damn",
    "hl-word": "hell",
    "ps-word": "pissed",
    "as-word": "ass",
}
DEFAULT_CLASSES: dict[str, list[str]] = {
    "strong": [
        *("mf-word", "f-word", "s-word", "bs-word", "b-word", "c-word", "n-word"),
        *("p-word", "d-word", "ck-word", "wh-word", "ah-word"),
    ],
    "mild_clean": ["gd-word"],
    "mild_keep": ["dm-word", "hl-word", "ps-word", "as-word"],
}

DEFAULTS: JSONObject = {
    "words": DEFAULT_WORDS,
    "classes": DEFAULT_CLASSES,
    "technique_order": list(TECHNIQUES),  # offered in this order; replacements tried in it
    "mute_safe_vocal_share": 0.20,  # under this vocal share in the window, mute is the default
    "substitute_default_above": 0.50,  # at or over it, never mute by default: a replacement, else an effect
    "techniques": {
        "muffle_hz": 340,  # muffle: the vocal low-passed here
        "duck_db": -24,  # duck: the vocal turned down this much
        "max_gain_db": 18,  # a replacement is raised at most this much to match the word; quieter is silent
    },
    "donor": {
        "min_lag_s": 2.0,  # a donor at least this far from the word
        "context_s": 1.0,  # the music this far either side of the window must recur too
        "min_score": 0.6,  # how closely (0 to 1) it must recur
        "margin_s": 0.3,  # a donor this close to a listed word or another edit is no donor
        "segment_s": 3.0,  # the stretch either side of the donor separated into stems
    },
    "asr": {
        "language": "en",
        "beam_size": 5,
        "base": {"win": 20, "step": 16, "offset": 8},  # the second full pass starts this much later
        "small": {"targeted_windows": 3, "max_windows": 60},
        "gate": 0.35,
        "subgate_keep": 0.15,
    },
    "window": {"head_ms": -45, "tail_ms": 70, "onset_search_ms": 300, "onset_margin_ms": 20, "segment_s": 10},
    "probes": {"winchk_brackets_ms": [0, -20], "excerpt_s": 12},
    "auto_approve": {
        "enabled": False,  # the design: measure how often an auto-approved edit would be changed by ear first
        "technique": "mute",
        "max_vocal_share": 0.20,
        "require_onset": True,
        "require_confirmed": True,
    },
    "filters": {
        "cluster_s": 0.6,  # hits of one class closer than this are one candidate
        "loop_min_tokens": 3,  # this many zero-length or same-time tokens of one word in one window: a loop
        "loop_zero_s": 0.02,
        "tail_window_s": 14,  # a full pass's last window shorter than this is a tail window
        "tail_rereads": 2,  # re-reads that must miss a tail-only hit before it is dropped
        "hook_min_repeats": 3,  # a lyric word repeated this often (not a stop word) is a hook word
    },
    "align": {
        "min_block": 2,  # matched runs shorter than this are not anchors
        "max_gap_tokens": 8,  # an expected word this far from its nearest anchor gets no window
        "max_span_s": 8,
        "slack_s": 0.25,
        "word_s": 0.3,  # a word's length when a window is extrapolated from one side
        "section_kept_min": 0.3,  # a stanza with at least this share of its words matched is in this version
        "min_coverage": 0.15,  # below this share of the lyrics matched, the lyrics don't say where words are
        "near_s": 6.0,  # a word heard this near where the lyrics put the same word, unclaimed, is that word
    },
    "worker_timeout_s": 3600,
    "to_delete": "beside",  # the original goes to <album's parent>/_to_delete/<album>/; "inside": <album>/_to_delete/
}

# Common words a hook can't be made of (the lookalike guard looks for a repeated word, and these repeat everywhere).
STOPWORDS = frozenset(
    {"a", "an", "and", "are", "as", "at", "be", "but", "by", "do", "for", "from", "i", "i'm", "im", "in", "is", "it"}
    | {"it's", "its", "me", "my", "no", "not", "of", "oh", "on", "or", "so", "that", "the", "this", "to", "up", "we"}
    | {"what", "when", "with", "ya", "yeah", "you", "your", "you're", "la", "na", "da"}
)
_LETTERS = "a-zàâäæçéèêëîïìíñôöòóœùûüúÿ'"  # the accented ones as French and other lyrics write them
_PATTERN = re.compile(rf"[{_LETTERS}]+\*?(?:\|[{_LETTERS}]+\*?){{0,7}}")  # up to 8 spellings
_LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")


class WorkerWord(TypedDict):
    """One label as the audio worker applies it (the request's "words"): regular expressions, matched in full."""

    label: str
    plain: str
    masked: str


@dataclass(frozen=True)
class WordRule:
    label: str
    cls: Cls
    pattern: str
    plain: re.Pattern[str]
    masked: re.Pattern[str]


norm = languages.norm  # the worker's norm is the same function


def mask(word: str) -> str:
    """The masked form shown for a word: its first letter and a star for each letter after it."""
    w = norm(word)
    return w[:1] + "*" * max(0, len(w) - 1) if w else ""


def token_key(normed: str, label: str | None, salt: str) -> str:
    """A word's key for alignment: "#<label>" for a profanity (so a masked lyric and a heard word align), else a salted
    hash of the word, which means nothing outside the scan that chose the salt."""
    if label:
        return "#" + label
    return hashlib.sha256(f"{salt}\x00{normed}".encode()).hexdigest()[:12]


def _regexes(pattern: str) -> tuple[str, str]:
    """The plain and the masked regular expression of a compact pattern ("abc*": abc and any ending; "abc*|abd": either
    spelling)."""
    plain, masked = [], []
    for one in pattern.split("|"):
        stem, open_end = one.rstrip("*"), one.endswith("*")
        plain.append(re.escape(stem) + (r"[\w']*" if open_end else ""))
        m = re.escape(stem[0]) + "".join(f"[*{re.escape(c)}]" for c in stem[1:])
        masked.append(m + (r"[\w*']*" if open_end else ""))
    if len(plain) == 1:
        return plain[0], r"(?=.*\*)" + masked[0]
    return "(?:" + "|".join(plain) + ")", r"(?=.*\*)(?:" + "|".join(masked) + ")"


def _rule(label: str, cls: Cls, pattern: str, elision: str = "") -> WordRule:
    """A label's rule; with a language's elision, its words match with an elided article written onto them too."""
    plain, masked = _regexes(pattern)
    if elision:
        article = f"(?:(?:{elision})')?"
        star = r"(?=.*\*)"
        plain, masked = article + plain, star + article + masked.removeprefix(star)
    return WordRule(label, cls, pattern, re.compile(plain), re.compile(masked))


@dataclass(frozen=True)
class Policy:
    """The policy in force for one job: the defaults with the user's overrides, checked."""

    words: tuple[WordRule, ...]
    technique_order: tuple[Technique, ...]
    mute_safe_vocal_share: float
    substitute_default_above: float
    muffle_hz: float
    duck_db: float
    max_gain_db: float
    donor_min_lag_s: float
    donor_context_s: float
    donor_min_score: float
    donor_margin_s: float
    donor_segment_s: float
    language: str
    beam_size: int
    base_win: float
    base_step: float
    offset_pass: float
    targeted_windows: int
    max_targeted: int
    gate: float
    subgate: float
    head_ms: int
    tail_ms: int
    onset_search_ms: int
    onset_margin_ms: int
    segment_s: float
    brackets_ms: tuple[int, ...]
    excerpt_s: float
    auto_enabled: bool
    auto_max_vocal_share: float
    auto_require_onset: bool
    auto_require_confirmed: bool
    cluster_s: float
    loop_min: int
    loop_zero_s: float
    tail_window_s: float
    tail_rereads: int
    hook_min: int
    min_block: int
    max_gap: int
    max_span_s: float
    near_s: float
    slack_s: float
    word_s: float
    section_kept_min: float
    min_coverage: float
    worker_timeout_s: float
    to_delete: str
    problems: tuple[str, ...] = field(default=())
    stopwords: frozenset[str] = STOPWORDS
    elision: str = ""  # the song's language's elided articles (languages.Language.elision)
    compounds: tuple[tuple[str, str], ...] = ()
    forced: str | None = None  # a language other than English the user's rules.json names: every song's
    user_words: tuple[tuple[str, str], ...] = ()  # the user's own patterns and classes for a language's labels
    user_classes: tuple[tuple[str, Cls], ...] = ()

    def for_language(self, code: str) -> Policy:
        """The policy for a song in this language: its words after the English ones (the user's own words and classes
        first and winning), its stop words, and the scan listening in it when that has been tested. The policy itself
        for English, and for a language Pomona has no entry for."""
        lang = languages.get(code)
        if lang is None or code == languages.BASE:
            return self
        words, classes = dict(self.user_words), dict(self.user_classes)
        rules = list(self.words)
        for label, cls, pattern in lang.words:
            own = languages.is_label(label)
            # an English label (the n-word) keeps the class it has there; a language's own is the user's to set
            as_english = None if own else self.cls_of(label)
            rules.append(
                _rule(label, classes.get(label) or as_english or cls, words.get(label, pattern) if own else pattern,
                      lang.elision)
            )  # fmt: skip
        return replace(
            self,
            words=tuple(rules),
            stopwords=self.stopwords | lang.stopwords,
            elision=lang.elision,
            compounds=lang.compounds,
            language=code if lang.scan else self.language,
        )

    def classify(self, word: str) -> tuple[str, Cls] | None:
        """(label, class) of a word, plain or masked, or None for a word the wordlist doesn't have."""
        w = norm(word)
        if not w or not w[0].isalpha():
            return None
        masked = "*" in w
        if not masked:
            return next(((r.label, r.cls) for r in self.words if r.plain.fullmatch(w)), None)
        fits = [r for r in self.words if r.masked.fullmatch(w)]
        if len({r.cls for r in fits}) > 1:
            return None  # "d***": damn (kept) or the d-word (cleaned); a mask that fits both says neither for sure
        return (fits[0].label, fits[0].cls) if fits else None

    def cls_of(self, label: str) -> Cls | None:
        return next((r.cls for r in self.words if r.label == label), None)

    @staticmethod
    def action(word_class: Cls | None) -> Action:
        return "clean" if word_class in CLEAN_CLASSES else "keep"

    def worker_words(self) -> list[WorkerWord]:
        """The wordlist as the audio worker applies it, in the order it is tried."""
        return [{"label": r.label, "plain": r.plain.pattern, "masked": r.masked.pattern} for r in self.words]

    def technique_settings(self) -> dict[str, float]:
        """The techniques' settings as the worker takes them (a probes or render request's "technique")."""
        return {"muffle_hz": self.muffle_hz, "duck_db": self.duck_db, "max_gain_db": self.max_gain_db}

    def stop_keys(self, salt: str) -> set[str]:
        """The keys the stop words have in a scan with this salt (they are never hook words)."""
        return {token_key(w, None, salt) for w in self.stopwords}


def _merge(base: JSONObject, over: Mapping[str, object]) -> JSONObject:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, Mapping) and isinstance(out.get(k), dict) else v
    return out


class _Reader:
    """Reads the merged settings, falling back to the default (and noting why) for a value it can't use."""

    def __init__(self, merged: JSONObject) -> None:
        self.m = merged
        self.problems: list[str] = []

    def _get(self, path: str) -> tuple[object, object]:
        cur: object = self.m
        dflt: object = DEFAULTS
        for k in path.split("."):
            cur = cur.get(k) if isinstance(cur, dict) else None
            dflt = dflt[k] if isinstance(dflt, dict) else None
        return cur, dflt

    def num(self, path: str, lo: float, hi: float) -> float:
        v, d = self._get(path)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:
            return float(v)
        self.problems.append(f"explicit_pipeline.{path} must be a number from {lo:g} to {hi:g}; the default is used")
        return float(cast(float, d))  # the defaults are numbers

    def whole(self, path: str, lo: int, hi: int) -> int:
        return int(self.num(path, lo, hi))

    def flag(self, path: str) -> bool:
        v, d = self._get(path)
        if isinstance(v, bool):
            return v
        self.problems.append(f"explicit_pipeline.{path} must be true or false; the default is used")
        return bool(d)

    def choice(self, path: str, options: tuple[str, ...]) -> str:
        v, d = self._get(path)
        if v not in options:
            self.problems.append(f"explicit_pipeline.{path} must be one of {', '.join(options)}; the default is used")
            v = d
        return str(v)


def _words(r: _Reader, user_classes: Mapping[str, object]) -> tuple[WordRule, ...]:
    """The word rules, strong first: each label with a usable pattern, in its class. A class the user lists is that
    class's whole list, and a label the user puts in a class leaves the class the defaults gave it."""
    words, classes = r.m.get("words"), r.m.get("classes")
    if not isinstance(words, dict) or not isinstance(classes, dict):
        r.problems.append("explicit_pipeline.words and .classes must be objects; the defaults are used")
        words, classes, user_classes = DEFAULT_WORDS, DEFAULT_CLASSES, {}
    assigned: dict[str, Cls] = {}
    for mine in (True, False):  # the user's classes first, so their labels win
        for cls in CLASSES:
            labels = classes.get(cls, [])
            if (cls in user_classes) != mine:
                continue
            for label in labels if isinstance(labels, list) else []:
                ok = isinstance(label, str) and _LABEL.fullmatch(label)
                if not ok or (mine and label in assigned):
                    r.problems.append(f"explicit_pipeline.classes.{cls}: {label!r} is not a label or is listed twice")
                elif label not in assigned:
                    assigned[label] = cls
    out: list[WordRule] = []
    for cls in CLASSES:
        for label in (lb for lb, c in assigned.items() if c == cls and not languages.is_label(lb)):
            got = words.get(label)
            pattern = got if isinstance(got, str) else ""
            if not _PATTERN.fullmatch(pattern) or not all(one.strip("*'") for one in pattern.split("|")):
                r.problems.append(
                    f"explicit_pipeline.words.{label} must be letters with an optional * at the end (spellings: a|b)"
                )
                continue
            out.append(_rule(label, cls, pattern))
    return tuple(out)


def _language_words(r: _Reader) -> tuple[tuple[str, str], ...]:
    """The user's own patterns for a language's labels, which only that language's songs are checked for."""
    words = r.m.get("words")
    out: list[tuple[str, str]] = []
    for label, pattern in words.items() if isinstance(words, dict) else []:
        if not (isinstance(label, str) and languages.is_label(label)):
            continue
        if isinstance(pattern, str) and _PATTERN.fullmatch(pattern):
            out.append((label, pattern))
        else:
            r.problems.append(f"explicit_pipeline.words.{label} must be letters with an optional * at the end")
    return tuple(out)


def _language_classes(user_classes: Mapping[str, object]) -> tuple[tuple[str, Cls], ...]:
    """The classes the user's rules put a language's labels, or an English one it shares, in."""
    out: list[tuple[str, Cls]] = []
    for cls in CLASSES:
        labels = user_classes.get(cls)
        out += [(x, cls) for x in labels if isinstance(x, str)] if isinstance(labels, list) else []
    return tuple(out)


def _techniques(r: _Reader) -> tuple[Technique, ...]:
    v = r.m.get("technique_order")
    if isinstance(v, list) and v and all(t in TECHNIQUES for t in v) and len(set(v)) == len(v):
        return tuple(next(x for x in TECHNIQUES if x == t) for t in v)  # the user's order
    r.problems.append(f"explicit_pipeline.technique_order must list some of {', '.join(TECHNIQUES)}; default used")
    return TECHNIQUES


def _brackets(r: _Reader) -> tuple[int, ...]:
    v, _ = r._get("probes.winchk_brackets_ms")
    if isinstance(v, list) and 0 < len(v) <= 4 and all(isinstance(x, int) and -300 <= x <= 300 for x in v):
        return tuple(int(x) for x in v)
    r.problems.append("explicit_pipeline.probes.winchk_brackets_ms must be 1 to 4 whole ms from -300 to 300")
    return (0, -20)


def load(rules: Mapping[str, object] | None = None) -> Policy:
    """The policy from the merged rules (config.rules()): the defaults with rules["explicit_pipeline"] laid over."""
    over = (rules or {}).get("explicit_pipeline")
    over = over if isinstance(over, Mapping) else {}
    r = _Reader(_merge(DEFAULTS, over))
    user_classes = over.get("classes")
    lang, _ = r._get("asr.language")
    if not isinstance(lang, str) or not re.fullmatch(r"[a-z]{2,3}", lang):
        r.problems.append("explicit_pipeline.asr.language must be a language code such as en; en is used")
        lang = "en"
    mine = user_classes if isinstance(user_classes, Mapping) else {}
    return Policy(
        forced=None if lang == languages.BASE else str(lang),
        user_words=_language_words(r),
        user_classes=_language_classes(mine),
        words=_words(r, mine),
        technique_order=_techniques(r),
        mute_safe_vocal_share=r.num("mute_safe_vocal_share", 0, 1),
        substitute_default_above=r.num("substitute_default_above", 0, 1),
        muffle_hz=r.num("techniques.muffle_hz", 100, 4000),
        duck_db=r.num("techniques.duck_db", -60, -3),
        max_gain_db=r.num("techniques.max_gain_db", 0, 40),
        donor_min_lag_s=r.num("donor.min_lag_s", 1, 120),
        donor_context_s=r.num("donor.context_s", 0, 5),
        donor_min_score=r.num("donor.min_score", 0, 1),
        donor_margin_s=r.num("donor.margin_s", 0, 2),
        donor_segment_s=r.num("donor.segment_s", 1, 10),
        language=str(lang),
        beam_size=r.whole("asr.beam_size", 1, 10),
        base_win=r.num("asr.base.win", 5, 30),
        base_step=r.num("asr.base.step", 2, 30),
        offset_pass=r.num("asr.base.offset", 0, 30),
        targeted_windows=r.whole("asr.small.targeted_windows", 0, 3),
        max_targeted=r.whole("asr.small.max_windows", 0, 400),
        gate=r.num("asr.gate", 0, 1),
        subgate=r.num("asr.subgate_keep", 0, 1),
        head_ms=r.whole("window.head_ms", -500, 0),
        tail_ms=r.whole("window.tail_ms", 0, 500),
        onset_search_ms=r.whole("window.onset_search_ms", 0, 1000),
        onset_margin_ms=r.whole("window.onset_margin_ms", 0, 200),
        segment_s=r.num("window.segment_s", 3, 30),
        brackets_ms=_brackets(r),
        excerpt_s=r.num("probes.excerpt_s", 4, 30),
        auto_enabled=r.flag("auto_approve.enabled"),
        auto_max_vocal_share=r.num("auto_approve.max_vocal_share", 0, 1),
        auto_require_onset=r.flag("auto_approve.require_onset"),
        auto_require_confirmed=r.flag("auto_approve.require_confirmed"),
        cluster_s=r.num("filters.cluster_s", 0.1, 3),
        loop_min=r.whole("filters.loop_min_tokens", 2, 50),
        loop_zero_s=r.num("filters.loop_zero_s", 0, 0.2),
        tail_window_s=r.num("filters.tail_window_s", 0, 30),
        tail_rereads=r.whole("filters.tail_rereads", 1, 10),
        hook_min=r.whole("filters.hook_min_repeats", 2, 50),
        min_block=r.whole("align.min_block", 1, 10),
        max_gap=r.whole("align.max_gap_tokens", 1, 50),
        max_span_s=r.num("align.max_span_s", 1, 60),
        near_s=r.num("align.near_s", 0, 30),
        slack_s=r.num("align.slack_s", 0, 2),
        word_s=r.num("align.word_s", 0.05, 2),
        section_kept_min=r.num("align.section_kept_min", 0, 1),
        min_coverage=r.num("align.min_coverage", 0, 1),
        worker_timeout_s=r.num("worker_timeout_s", 10, 86400),
        to_delete=r.choice("to_delete", TO_DELETE),
        problems=tuple(r.problems),
    )
