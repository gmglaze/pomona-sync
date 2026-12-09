"""The explicit pipeline's golden set (design section 7), rebuilt as synthetic evidence: made-up lyrics of invented
words and masked tokens, a sung timeline, and ASR reads that hear it right, mishear it, loop or hallucinate the way
the real tracks did. Each case checks what S4 (alignment) and S5 (the rule table) must decide."""

import pytest

from helpers_explicit import POL, SALT, WORDS, full_pass, lyrics, run, sing, time_of, window_reads, word
from pomona.plugins.explicit_content.explicit import align, policy, reconcile, reference

DUR = 120.0
HOOK = ["alba brio cello dune", "takka takka takka ember", "fable f*** gleam harbor", ""]
HOOK += ["isle jade kite lumen", "takka takka takka mosaic", "nimbus opal prism quill"]


def by_time(cands, t, within=0.4):
    return [c for c in cands if abs(c["t0"] - t) <= within]


def only(cands, t):
    got = by_time(cands, t)
    assert len(got) == 1, got
    return got[0]


# ---- the accented hook word read as a listed word -----------------------------------------------------------------


def test_a_hook_word_misread_as_a_listed_word_is_rejected_and_the_real_one_found():
    hook_t = time_of(HOOK, 4, 2)  # the third repeat of the hook in the second stanza
    real_t = time_of(HOOK, 2, 1)

    def base(win, t0, w):
        if t0 == hook_t:
            return "f***", 0.95  # the base model hears the accented hook word as the listed word
        if t0 == real_t:
            return "fold", 0.6  # and misses the real one
        return w, 0.9

    def small(win, t0, w):
        return ("f***", 0.7) if t0 == real_t else (w, 0.9)

    cands, _, _al = run(HOOK, base, DUR, heard_small=small)
    misread = only(cands, hook_t)
    assert misread["status"] == "dropped" and misread["rule"] == "hook_word"
    assert misread["evidence"]["flags"]["near_hook_word"] and misread["evidence"]["reads_agreeing"] >= 2
    real = only(cands, real_t)
    assert real["status"] == "confirmed" and real["rule"] == "predicted" and real["evidence"]["models"] == ["small"]
    assert real["masked"] == "f***" and real["action"] == "clean"


def test_a_listed_word_where_the_hook_is_not_a_repeated_word_is_not_called_a_misread():
    lines = ["alba brio cello dune", "ember fable gleam harbor", "isle f*** kite lumen"]
    t = time_of(lines, 1, 1)
    cands, _, _ = run(lines, lambda win, t0, w: ("f***", 0.9) if t0 == t else (w, 0.9), DUR)
    c = only(cands, t)
    assert c["status"] == "suspect" and c["rule"] == "not_in_lyrics"  # the lyrics have one, just not here


# ---- a looping decoder --------------------------------------------------------------------------------------------


def test_a_loop_run_of_zero_length_tokens_is_flagged_and_dropped():
    tl = sing(["alba brio cello dune ember fable"])
    reads = full_pass("base0", tl, DUR) + full_pass("base8", tl, DUR, 8)
    chop = [word(40.0 + (i // 2) * 0.5, "f***", p=0.98 if i % 3 else 0.6, length=0.0) for i in range(21)]
    reads.append({"pass": "base0", "model": "base", "win": [32.0, 52.0], "words": chop})
    cands, _ = reconcile.reconcile(reads, None, _no_lyrics(), None, POL, DUR)
    assert cands and all(c["status"] == "dropped" and c["rule"] == "loop" for c in cands)
    assert all(c["evidence"]["flags"]["loop"] for c in cands)
    assert max(c["evidence"]["p_max"] for c in cands) == 0.98


def _no_lyrics():
    return reference._empty("no published lyrics found")


def test_loop_tokens_where_the_lyrics_predict_a_word_go_to_the_listening_queue():
    lines = ["alba brio cello dune", "ember f*** gleam harbor", "isle jade kite lumen"]
    t = time_of(lines, 1, 1)
    ref = lyrics(lines)
    tl = sing(lines)
    reads = full_pass("base0", tl, DUR, hear=lambda win, t0, w: ("fold", 0.5) if t0 == t else (w, 0.9))
    reads[0]["words"] += [word(t, "f***", 0.9, length=0.0) for _ in range(3)]
    al = align.align(ref.tokens, reads, POL, SALT)
    cands, _ = reconcile.reconcile(reads, al, ref.lyrics, None, POL, DUR)
    c = only(cands, t)
    assert c["status"] == "suspect" and c["rule"] == "loop_predicted"


# ---- the last short window ----------------------------------------------------------------------------------------


def test_a_hallucination_in_the_tail_window_is_dropped_once_re_reads_miss_it():
    dur = 200.0
    tl = sing(["alba brio cello dune ember fable gleam harbor"], start=20.0)
    reads = full_pass("base0", tl, dur) + full_pass("base8", tl, dur, 8)
    tail = next(r for r in reads if r["pass"] == "base0" and r["win"] == [192.0, 200.0])
    tail["words"].append(word(196.0, "f***", 0.62))
    reads += window_reads(reconcile.targets(reads, None, POL, dur), tl)  # the re-reads hear nothing there
    cands, _ = reconcile.reconcile(reads, None, _no_lyrics(), "notExplicit", POL, dur)
    c = only(cands, 196.0)
    assert c["status"] == "dropped" and c["rule"] == "tail" and c["evidence"]["flags"]["tail"]


def test_a_tail_hit_nobody_re_read_is_left_for_a_listen():
    dur = 200.0
    reads = [{"pass": "base0", "model": "base", "win": [192.0, 200.0], "words": []}]
    reads[0]["words"].append(word(196.0, "f***", 0.62))
    cands, _ = reconcile.reconcile(reads, None, _no_lyrics(), None, POL, dur)
    assert cands[0]["status"] == "suspect" and cands[0]["rule"] == "tail_unverified"


# ---- one hit the lyrics don't support -----------------------------------------------------------------------------

CLEAN = ["alba brio cello dune", "ember fable gleam harbor", "", "isle jade kite lumen", "mosaic nimbus opal prism"]


def test_a_single_hit_the_lyrics_dont_support_is_dropped():
    t = time_of(CLEAN, 3, 2)

    def base(win, t0, w):
        return ("s***", 0.51) if t0 == t and win[0] == 16.0 else (w, 0.9)  # one window of one pass only

    cands, _, _ = run(CLEAN, base, DUR, heard_small=lambda win, t0, w: (w, 0.9))
    c = only(cands, t)
    assert c["status"] == "dropped" and c["rule"] == "unsupported" and c["evidence"]["reads_agreeing"] == 1


# ---- under the gate --------------------------------------------------------------------------------------------------

UME = ["alba brio cello dune", "ember fable gleam harbor", "isle jade f*** lumen", "mosaic nimbus opal prism"]


def test_a_sub_gate_hit_is_kept_where_the_lyrics_predict_it():
    t = time_of(UME, 2, 2)

    def base(win, t0, w):
        return ("f***", 0.25) if t0 == t else (w, 0.9)

    cands, _, _ = run(UME, base, DUR, heard_small=lambda win, t0, w: ("f***", 0.30) if t0 == t else (w, 0.9))
    c = only(cands, t)
    assert c["status"] == "confirmed" and c["rule"] == "predicted"
    assert c["evidence"]["flags"]["sub_gate"] and c["evidence"]["p_max"] == 0.30
    assert c["window"] == [round(t - 0.045, 3), round(t + 0.3 + 0.070, 3)]  # start - 45 ms to end + 70 ms


def test_a_sub_gate_hit_nothing_predicts_is_dropped():
    t = time_of(CLEAN, 1, 1)
    cands, _, _ = run(CLEAN, lambda win, t0, w: ("f***", 0.2) if t0 == t else (w, 0.9), DUR)
    c = only(cands, t)
    assert c["status"] == "dropped" and c["rule"] == "sub_gate"


def test_below_the_sub_gate_is_not_a_hit_at_all():
    t = time_of(UME, 2, 2)
    cands, _, _ = run(UME, lambda win, t0, w: ("f***", 0.1) if t0 == t else (w, 0.9), DUR)
    assert [c["status"] for c in by_time(cands, t)] == ["expected-unlocated"]


# ---- the policy: mild words kept, the stronger class cleaned -----------------------------------------------------

MIXED = ["alba f*** brio cello", "dune p***** ember fable", "gleam g****** harbor isle", "jade d**n kite lumen"]


def test_the_policy_keeps_mild_words_and_cleans_the_stronger_classes():
    cands, _, _ = run(MIXED, lambda win, t0, w: (w, 0.9), DUR)
    got = {c["masked"]: (c["cls"], c["action"], c["status"]) for c in cands}
    assert got == {
        "f***": ("strong", "clean", "confirmed"),
        "p*****": ("mild_keep", "keep", "confirmed"),
        "g******": ("mild_clean", "clean", "confirmed"),
        "d***": ("mild_keep", "keep", "confirmed"),  # heard as "d**n": "d***" alone may be the d-word too
    }


def test_a_kept_word_the_scan_missed_is_not_looked_for():
    t = time_of(MIXED, 1, 1)
    cands, _, _ = run(MIXED, lambda win, t0, w: ("pond", 0.9) if t0 == t else (w, 0.9), DUR)
    assert by_time(cands, t) == [] and len(cands) == 3


def test_a_user_who_cleans_a_mild_word_gets_it_cleaned():
    pol = policy.load({"explicit_pipeline": {"classes": {"mild_clean": ["gd-word", "dm-word"]}}})
    pol_keep = {r.label for r in pol.words if r.cls == "mild_keep"}
    assert "dm-word" not in pol_keep and pol.action(pol.cls_of("dm-word")) == "clean"
    assert pol.problems == ()


# ---- an expected word the ASR never heard ------------------------------------------------------------------------

TALK = ["alba brio cello dune ember", "fable gleam f*** harbor isle", "jade kite lumen mosaic nimbus"]


def test_an_expected_word_nobody_heard_gets_a_predicted_window_from_its_neighbours():
    t = time_of(TALK, 1, 2)
    cands, unplaced, al = run(TALK, lambda win, t0, w: ("fold", 0.8) if t0 == t else (w, 0.9), DUR)
    c = only(cands, t)
    assert c["status"] == "expected-unlocated" and c["rule"] == "expected" and c["evidence"]["lyric"] == "expected"
    a, b = c["window"]
    assert a <= t and t + 0.3 <= b and b - a < 1.2
    e = al.expected[0]
    assert e.window is not None and not e.heard and e.section == "kept" and unplaced == []


# 3 Dec 2026: the lyrics put a word 4.4 s after where the scan heard it. The heard one was left a suspect ("the lyrics
# don't have it here") and the expected one listed again at its window: one word, shown twice, one of them nothing.
NEAR = ["alba brio cello dune ember fable", "gleam harbor isle jade kite lumen", "mosaic nimbus opal prism quill rune"]
NEAR += ["sable f*** tidal umber vale wisp", "yarrow zephyr amber birch coral delta"]


def _heard_early(lines, t, shift, as_word="f***"):
    """The ASR misses the word at t and hears as_word shift seconds earlier, where the lyrics have another word."""
    tl = dict(sing(lines))
    early = max(x for x in tl if x <= t - shift)

    def hear(win, t0, w):
        if t0 == t:
            return ("fold", 0.8)
        return (as_word, 0.9) if t0 == early else (w, 0.9)

    return hear, early


def test_a_word_heard_a_few_seconds_from_where_the_lyrics_put_it_is_that_word():
    t = time_of(NEAR, 3, 1)
    hear, early = _heard_early(NEAR, t, 4.0)
    cands, unplaced, _ = run(NEAR, hear, DUR)
    c = only(cands, early)
    assert (c["status"], c["rule"], c["evidence"]["lyric"]) == ("confirmed", "predicted_near", "predicted")
    assert c["reason"].startswith("heard 3.") and c["reason"].endswith(" s from where the lyrics have it (stanza 1)")
    assert c["evidence"]["flags"]["lyric_predicted"]
    assert by_time(cands, t) == [] and unplaced == [] and len(cands) == 1  # not listed a second time


def test_a_word_heard_further_off_or_of_another_label_stays_apart():
    t = time_of(NEAR, 3, 1)
    hear, early = _heard_early(NEAR, t, POL.near_s + 1.5)
    cands, _, _ = run(NEAR, hear, DUR)
    assert only(cands, early)["rule"] == "not_in_lyrics" and only(cands, t)["status"] == "expected-unlocated"
    hear, early = _heard_early(NEAR, t, 2.0, as_word="s***")
    cands, _, _ = run(NEAR, hear, DUR)
    assert only(cands, early)["status"] != "confirmed" and only(cands, t)["status"] == "expected-unlocated"


def test_one_heard_word_is_matched_to_one_expected_word_only():
    lines = ["alba brio cello dune ember", "fable f*** gleam f*** isle", "jade kite lumen mosaic nimbus"]
    t1, t2 = time_of(lines, 1, 1), time_of(lines, 1, 3)
    early = time_of(lines, 0, 2)

    def hear(win, t0, w):
        if t0 in (t1, t2):
            return ("fold", 0.8)
        return ("f***", 0.9) if t0 == early else (w, 0.9)

    cands, _, _ = run(lines, hear, DUR)
    assert only(cands, early)["rule"] == "predicted_near"
    rest = [c["status"] for c in cands if c["t0"] != only(cands, early)["t0"]]
    assert rest == ["expected-unlocated"]  # the other one is still looked for


def test_the_small_model_re_reads_the_predicted_window():
    t = time_of(TALK, 1, 2)
    ref = lyrics(TALK)
    tl = sing(TALK)
    reads = full_pass("base0", tl, DUR, hear=lambda win, t0, w: ("fold", 0.8) if t0 == t else (w, 0.9))
    al = align.align(ref.tokens, reads, POL, SALT)
    wins = reconcile.targets(reads, al, POL, DUR)
    assert len(wins) == 3 and all(a < t < b for a, b in wins)
    assert sorted(round(b - a) for a, b in wins) == [8, 16, 16]


def test_a_word_in_a_stanza_this_version_drops_is_not_looked_for():
    lines = ["alba brio cello dune", "ember fable gleam harbor", "", "isle jade f*** lumen", "kite mosaic nimbus opal"]
    stanza2 = {time_of(lines, 2, i) for i in range(4)} | {time_of(lines, 3, i) for i in range(4)}
    cands, unplaced, al = run(lines, lambda win, t0, w: None if t0 in stanza2 else (w, 0.9), DUR)
    assert cands == [] and unplaced == []
    assert al.kept == [1] and al.dropped == [2] and al.expected[0].section == "dropped"


def test_an_expected_word_far_from_any_anchor_is_listed_as_unplaced():
    lines = [" ".join([*WORDS[:18], "f***", "zephyr"])]
    keep = {time_of(lines, 0, i) for i in range(8)}
    cands, unplaced, _al = run(lines, lambda win, t0, w: (w, 0.9) if t0 in keep else ("zzz", 0.9), DUR)
    assert [u["masked"] for u in unplaced] == ["f***"] and cands == []


# ---- no lyrics: Apple's flag and the number of reads -------------------------------------------------------------


def test_without_lyrics_apple_explicit_and_two_reads_confirm():
    lines = ["alba brio cello dune", "ember f*** gleam harbor"]
    t = time_of(lines, 1, 1)
    cands, _, _ = run(lines, lambda win, t0, w: (w, 0.9), DUR, apple="explicit", lyrics_found=False)
    c = only(cands, t)
    assert c["status"] == "confirmed" and c["rule"] == "apple_explicit" and c["evidence"]["lyric"] == "no lyrics"


@pytest.mark.parametrize("apple, rule", [("notExplicit", "single_read"), (None, "single_read")])
def test_without_lyrics_a_single_read_goes_to_the_listening_queue(apple, rule):
    lines = ["alba brio cello dune", "ember f*** gleam harbor"]
    t = time_of(lines, 1, 1)

    def base(win, t0, w):
        return (w, 0.9) if t0 != t or win[0] == 0.0 else ("fold", 0.9)

    cands, _, _ = run(lines, base, DUR, apple=apple, lyrics_found=False)
    c = only(cands, t)
    assert c["status"] == "suspect" and c["rule"] == rule


def test_without_lyrics_many_reads_and_no_apple_flag_are_still_only_suspect():
    lines = ["alba brio cello dune", "ember f*** gleam harbor"]
    cands, _, _ = run(lines, lambda win, t0, w: (w, 0.9), DUR, apple=None, lyrics_found=False)
    assert [(c["status"], c["rule"]) for c in cands] == [("suspect", "heard")]


# ---- decisions carry over a re-scan --------------------------------------------------------------------------------


def test_a_decision_moves_to_the_same_word_in_a_new_scan():
    cands, _, _ = run(UME, lambda win, t0, w: (w, 0.9), DUR)
    again, _, _ = run(UME, lambda win, t0, w: (w, 0.9), DUR)
    cands[0]["decision"] = {"by": "human", "action": "approve", "technique": "mute", "offset_ms": -20, "at": 1.0}
    assert reconcile.carry_decisions(cands, again) == 1
    assert again[0]["decision"]["offset_ms"] == -20


# ---- a sub-gate word the lyrics have, heard where the alignment doesn't predict it (8 Dec 2026, As Your Friend) ----
# The chant under the chorus: the base passes hear its f-word at 0.26 to 0.30 only, over a chorus the alignment
# matched, while the lyrics put the chant in a later stanza it judges missing from this version. Nothing predicted the
# word, so the small model never looked at it in three scans of six.

CHANT_LYRICS = [
    "alba brio cello dune",
    "ember fable gleam harbor",
    "",
    "prism quill rune sable",
    "tidal umber vale wisp",
]
CHANT_LYRICS += ["", "isle jade f*** lumen", "kite mosaic nimbus opal"]
CHANT_SUNG = [
    "alba brio cello dune",
    "ember fable gleam harbor",
    "",
    "prism quill takka rune sable",
    "tidal umber vale wisp",
]
CHANT_T = time_of(CHANT_SUNG, 2, 2)  # the chant's word, over the chorus
CHANT_DUR = 60.0


def _chant(small=None):
    """(reads, alignment, lyrics) of the chant over the chorus: the base passes hear its f-word under the gate."""
    ref, tl = lyrics(CHANT_LYRICS), sing(CHANT_SUNG)
    hear = lambda win, t0, w: ("f***", 0.28) if t0 == CHANT_T else (w, 0.9)  # noqa: E731
    reads = full_pass("base0", tl, CHANT_DUR, hear=hear) + full_pass("base8", tl, CHANT_DUR, 8, hear=hear)
    al = align.align(ref.tokens, reads, POL, SALT)
    if small is not None:
        reads += window_reads(reconcile.targets(reads, al, POL, CHANT_DUR, said=["strong"]), tl, hear=small)
    return reads, al, ref


def test_a_sub_gate_word_the_lyrics_have_is_re_read_where_the_alignment_does_not_predict_it():
    reads, al, _ref = _chant()
    assert al.dropped == [3] and al.predicted(CHANT_T, "strong") is None  # its stanza counts as missing
    around = [CHANT_T - 10, CHANT_T + 6]
    assert around not in reconcile.targets(reads, al, POL, CHANT_DUR)  # before: nothing looked at it
    assert around in reconcile.targets(reads, al, POL, CHANT_DUR, said=["strong"])


def test_the_small_models_look_sends_such_a_song_to_be_listened_to():
    reads, al, ref = _chant(small=lambda win, t0, w: ("f***", 0.99) if t0 == CHANT_T else (w, 0.9))
    cands, _ = reconcile.reconcile(reads, al, ref.lyrics, None, POL, CHANT_DUR)
    c = only(cands, CHANT_T)
    assert c["status"] != "dropped" and "small" in c["evidence"]["models"]


def test_only_a_sub_gate_word_of_a_class_the_lyrics_have_and_the_policy_cleans_is_re_read():
    def read(label):
        w = {"t0": 50.0, "t1": 50.3, "p": 0.28, "k": "k", "label": label, "m": "x"}
        return [{"pass": "base0", "model": "base", "win": [40.0, 60.0], "words": [w]}]

    assert len(reconcile.targets(read("f-word"), None, POL, DUR, said=["strong"])) == 3
    assert reconcile.targets(read("f-word"), None, POL, DUR, said=["mild_clean"]) == []  # the lyrics have no such word
    assert reconcile.targets(read("f-word"), None, POL, DUR) == []  # no lyrics
    assert reconcile.targets(read("dm-word"), None, POL, DUR, said=["mild_keep"]) == []  # a word the policy keeps
