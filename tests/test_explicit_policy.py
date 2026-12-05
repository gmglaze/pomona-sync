"""The explicit pipeline's policy (design section 6 and the rules.json override), S2's masked lyric map, the details
of S4's alignment, and the per-track record store. Masked tokens and invented words only."""

import json
import re

import pytest

from helpers_explicit import POL, SALT, full_pass, lyrics, sing
from pomona.plugins.explicit_content.explicit import align, policy, record, reference

# ---- the policy ---------------------------------------------------------------------------------------------------


def test_the_defaults_are_the_design_policy():
    p = policy.load({})
    assert p.problems == ()
    assert p.technique_order == (
        "repeat_prev",
        "donor",
        "repeat_next",
        "mute",
        "vocal_reverse",
        "muffle",
        "duck",
        "fullmix_reverse",
    )
    assert "pitch" not in " ".join(policy.TECHNIQUES)  # pitch shift does not mask a word: never offered
    assert (p.mute_safe_vocal_share, p.substitute_default_above) == (0.20, 0.50)
    assert p.technique_settings() == {"muffle_hz": 340, "duck_db": -24, "max_gain_db": 18}
    assert (p.donor_min_lag_s, p.donor_context_s, p.donor_min_score, p.donor_margin_s, p.donor_segment_s) == (
        2.0,
        1.0,
        0.6,
        0.3,
        3.0,
    )
    assert (p.base_win, p.base_step, p.offset_pass, p.gate, p.subgate) == (20, 16, 8, 0.35, 0.15)
    assert (p.head_ms, p.tail_ms, p.onset_search_ms, p.onset_margin_ms) == (-45, 70, 300, 20)
    assert (p.brackets_ms, p.excerpt_s) == ((0, -20), 12)
    assert not p.auto_enabled and p.auto_max_vocal_share == 0.20 and p.to_delete == "beside"
    classes = {r.label: r.cls for r in p.words}
    assert {lb for lb, c in classes.items() if c == "mild_clean"} == {"gd-word"}
    assert {lb for lb, c in classes.items() if c == "mild_keep"} == {"dm-word", "hl-word", "ps-word", "as-word"}


@pytest.mark.parametrize(
    "token, want",
    [
        ("f***", ("f-word", "strong")),
        ("F**K", ("f-word", "strong")),
        ("f******", ("f-word", "strong")),
        ("s***", ("s-word", "strong")),
        ("s**t", ("s-word", "strong")),
        ("b****", ("b-word", "strong")),
        ("m***********", ("mf-word", "strong")),
        ("g******", ("gd-word", "mild_clean")),
        ("d***", None),  # damn or the d-word, hell or hoes: a mask that fits words of two strengths is neither
        ("h***", None),
        ("p*****", ("ps-word", "mild_keep")),
        ("a**", ("as-word", "mild_keep")),
        ("f***!", ("f-word", "strong")),
        ("'f***'", ("f-word", "strong")),
        ("d**k", ("d-word", "strong")),  # stars fit the pattern's letters: only the d-word's
        ("d**n", ("dm-word", "mild_keep")),
        ("a*", None),
        ("***", None),
        ("fable", None),
        ("hello", None),
        ("class", None),
        ("as", None),
        ("", None),
    ],
)
def test_words_are_classified_plain_or_masked(token, want):
    assert POL.classify(token) == want


# 3 Dec 2026: the scan didn't listen for the n-word at all, though the lyrics screen counted it. It is strong (always
# cleaned) however it is used, in the spellings lyrics and the ASR use, and in masked forms.
N_SPELLINGS = ["nigga", "Niggas", "NIGGAZ", "nigger", "niggers", "nigguh", "niga", "nigas", "nikka", "nikkas", "n1gga"]
N_MASKED = ["n***a", "n****", "ni**a", "n*gga", "n**gas"]


@pytest.mark.parametrize("token", N_SPELLINGS + N_MASKED)
def test_the_n_word_is_strong_in_every_spelling(token):
    assert POL.classify(token) == ("n-word", "strong")


@pytest.mark.parametrize("token", ["niger", "night", "nigh", "nikki", "nickel", "knickers", "nag", "nice", "n*"])
def test_words_near_the_n_word_are_left_alone(token):
    assert POL.classify(token) is None


# 4 Dec 2026: the import's lyrics screen counted these as strong and the scan didn't listen for them; the owner agreed
# they are strong words to clean
FIVE = {
    "p-word": ["pussy", "pussies", "p****"],
    "d-word": ["dick", "dicks", "dickhead"],
    "ck-word": ["cock", "cocks", "cocksucker"],
    "wh-word": ["whore", "whores", "hoe", "hoes", "slut", "sluts"],
    "ah-word": ["asshole", "assholes", "a******"],
}


@pytest.mark.parametrize("label, token", [(k, t) for k, ts in FIVE.items() for t in ts])
def test_the_words_the_lyrics_screen_counts_strong_are_strong_in_the_scan(label, token):
    assert POL.classify(token) == (label, "strong")


@pytest.mark.parametrize("token", ["pushy", "pussycat", "dickens", "dickinson", "cocktail", "cocky", "shoe", "whoever"])
def test_words_that_only_start_like_them_are_left_alone(token):
    assert POL.classify(token) is None


def test_a_mask_that_fits_words_of_two_strengths_is_neither():
    """ "d***" may be damn (kept) or the d-word (cleaned), "h***" hell or hoes: neither is counted from a mask alone.
    A mask that fits words of one strength still counts ("s***", "c***")."""
    assert POL.classify("d***") is None and POL.classify("h***") is None
    assert POL.classify("damn") == ("dm-word", "mild_keep") and POL.classify("hell") == ("hl-word", "mild_keep")
    assert POL.classify("s***") == ("s-word", "strong") and POL.classify("c***") == ("c-word", "strong")


def test_a_label_may_list_several_spellings_and_the_worker_gets_them_all():
    p = policy.load({"explicit_pipeline": {"words": {"zz-word": "zork*|zirk"}, "classes": {"strong": ["zz-word"]}}})
    assert not p.problems
    assert [p.classify(w) for w in ("zork", "zorkish", "zirk", "z***", "z**k")] == [("zz-word", "strong")] * 5
    assert p.classify("zirks") is None  # no * on that spelling: only the word itself
    w = next(x for x in p.worker_words() if x["label"] == "zz-word")
    assert re.fullmatch(w["plain"], "zirk") and re.fullmatch(w["plain"], "zorks")
    assert not re.fullmatch(w["plain"], "zirks")
    assert re.fullmatch(w["masked"], "z***") and not re.fullmatch(w["masked"], "zork")  # masked needs a star
    n = next(x for x in POL.worker_words() if x["label"] == "n-word")
    assert all(re.fullmatch(n["plain"], policy.norm(t)) for t in N_SPELLINGS)


@pytest.mark.parametrize("bad", ["zork||zirk", "|zork", "zork|", "zork|*", "z*rk", "a|b|c|d|e|f|g|h|i"])
def test_a_spelling_list_it_cannot_use_is_reported(bad):
    p = policy.load({"explicit_pipeline": {"words": {"zz-word": bad}, "classes": {"strong": ["zz-word", "f-word"]}}})
    assert p.problems and [r.label for r in p.words if r.cls == "strong"] == ["f-word"]


def test_the_worker_gets_the_same_patterns_as_regular_expressions():
    ww = POL.worker_words()
    assert [w["label"] for w in ww] == [r.label for r in POL.words]
    for w in ww:
        assert re.compile(w["masked"]).fullmatch("x") is None
    f = next(w for w in ww if w["label"] == "f-word")
    assert re.fullmatch(f["masked"], "f***") and not re.fullmatch(f["masked"], "fable")


@pytest.mark.parametrize(
    "raw, normed",
    [("Fable,", "fable"), ("'cause", "cause"), ("don't", "don't"), ("F**K!", "f**k"), ("gl3am", "gleam"), ("2", "2")],
)
def test_norm(raw, normed):
    assert policy.norm(raw) == normed


def test_mask_and_key():
    assert policy.mask("Fable") == "f****" and policy.mask("") == ""
    assert policy.token_key("x", "f-word", SALT) == "#f-word"
    a, b = policy.token_key("fable", None, "one"), policy.token_key("fable", None, "two")
    assert a != b and len(a) == 12 and a == policy.token_key("fable", None, "one")


def test_overrides_change_only_what_they_name_and_bad_values_fall_back():
    p = policy.load(
        {
            "explicit_pipeline": {
                "asr": {"gate": 0.5, "subgate_keep": 7},
                "technique_order": ["repeat_prev", "mute"],
                "auto_approve": {"enabled": True, "require_onset": "yes"},
                "probes": {"winchk_brackets_ms": [0, -10, -30]},
                "to_delete": "inside",
                "words": {"zz-word": "zork*"},
                "classes": {"strong": ["f-word", "zz-word", "zz-word", 5]},
            }
        }
    )
    assert p.gate == 0.5 and p.subgate == 0.15 and p.technique_order == ("repeat_prev", "mute")
    assert p.auto_enabled and p.auto_require_onset and p.brackets_ms == (0, -10, -30) and p.to_delete == "inside"
    assert p.classify("zorkish") == ("zz-word", "strong") and p.classify("s***") is None  # strong is the user's list
    assert len(p.problems) == 4  # subgate, require_onset, the twice-listed label and the number


@pytest.mark.parametrize(
    "over",
    [
        {"technique_order": ["louder"]},
        {"probes": {"winchk_brackets_ms": "0"}},
        {"to_delete": "bin"},
        {"words": [], "classes": {}},
        {"words": {"f-word": "f u"}},
        {"asr": {"language": "English"}},
    ],
)
def test_a_value_it_cannot_use_is_reported_and_the_default_used(over):
    p = policy.load({"explicit_pipeline": over})
    assert p.problems and p.words


def test_a_rules_file_without_the_key_or_with_the_wrong_kind_is_the_defaults():
    assert policy.load({"explicit_pipeline": "on"}) == policy.load(None)


# ---- S2: the masked lyric map ------------------------------------------------------------------------------------


def test_the_lyric_map_holds_labels_counts_and_places_never_words():
    lines = ["[Verse]", "alba f*** brio f***", "cello dune", "", "  ", "ember s*** fable", "gleam p***** harbor"]
    ref = lyrics(lines)
    m = ref.lyrics
    assert m["found"] and m["stanzas"] == 2 and m["totals"] == {"strong": 3, "mild_clean": 0, "mild_keep": 1}
    assert [(e["masked"], e["count"], e["stanza"], e["line"]) for e in m["entries"]] == [
        ("f***", 2, 1, 1),
        ("s***", 1, 2, 3),
        ("p*****", 1, 2, 4),
    ]
    text = json.dumps(m)
    assert not any(w in text for w in ("alba", "brio", "cello", "fable"))
    assert len(ref.tokens) == 12 and ref.tokens[1]["k"] == "#f-word" and ref.tokens[0]["k"] != "alba"


def _song(**k):
    s = {"artist": "Nova", "lead_artist": "Nova", "title": "Glass Heart", "version": None, "is_remix": False}
    return {**s, "marker": None, "source": "tags", "duration": 200.0, "apple": None, "apple_note": None, **k}


def test_s2_looks_up_the_originals_lyrics_and_a_remix_by_any_length():
    asked = []

    def fetch(artist, title, album, duration):
        asked.append((artist, title, album, duration))
        return {"found": True, "instrumental": False, "lines": ["alba f*** brio"]}

    ref = reference.check(_song(), POL, True, SALT, fetch)
    assert ref.usable and ref.lyrics["totals"]["strong"] == 1
    reference.check(_song(is_remix=True, title="Glass Heart"), POL, True, SALT, fetch)
    assert asked == [("Nova", "Glass Heart", None, 200.0), ("Nova", "Glass Heart", None, None)]


@pytest.mark.parametrize(
    "got, note",
    [
        ({"found": False, "instrumental": False, "lines": []}, "no published lyrics found"),
        ({"found": True, "instrumental": True, "lines": []}, "an instrumental"),
        ({"found": False, "instrumental": False, "lines": [], "error": "URLError: offline"}, "could not be looked up"),
        ({"found": True, "instrumental": False, "lines": ["", "[Chorus]"]}, "have no words"),
    ],
)
def test_s2_says_why_there_is_no_lyric_map(got, note):
    ref = reference.check(_song(), POL, True, SALT, lambda *a: got)
    assert not ref.usable and note in ref.lyrics["note"]


def test_s2_asks_nothing_with_the_lyrics_screen_off_or_no_name():
    def fetch(*a):
        raise AssertionError("asked")

    assert "switched off" in reference.check(_song(), POL, False, SALT, fetch).lyrics["note"]
    assert "no artist" in reference.check(_song(lead_artist=""), POL, True, SALT, fetch).lyrics["note"]


def test_lyricscheck_lines_never_caches_and_reports_a_failure(monkeypatch, tmp_path):
    from helpers_logic import FakeHTTP
    from pomona.plugins.explicit_content import lyricscheck

    entry = {
        "id": 1,
        "trackName": "Glass Heart",
        "duration": 200.0,
        "instrumental": False,
        "plainLyrics": "alba\n\nbrio",
    }
    monkeypatch.setattr(lyricscheck, "_spacing", type("S", (), {"wait": lambda self: None})())
    monkeypatch.setattr(lyricscheck.urllib.request, "urlopen", FakeHTTP(lambda url: entry))
    got = lyricscheck.lines("Nova", "Glass Heart (feat. Guest)", None, 200.0)
    assert got == {"found": True, "instrumental": False, "lines": ["alba", "", "brio"]}
    monkeypatch.setattr(lyricscheck.urllib.request, "urlopen", FakeHTTP(lambda url: ValueError("bad answer")))
    assert lyricscheck.lines("Nova", "Glass Heart")["error"] == "ValueError: bad answer"
    assert not list(tmp_path.rglob("lyr_*.json"))


# ---- S4 details ---------------------------------------------------------------------------------------------------


def test_a_pass_keeps_each_word_once_across_window_overlaps():
    tl = sing(["alba brio cello dune ember fable gleam harbor isle jade kite lumen mosaic nimbus"], start=14.0)
    reads = full_pass("base0", tl, 60.0)
    words = align.pass_words(reads, "base0")
    assert [w["t0"] for w in words] == [t for t, _ in tl]


def test_context_names_the_hook_word_a_misread_replaced():
    lines = ["alba takka takka takka brio", "cello takka takka takka dune"]
    ref = lyrics(lines)
    tl = sing(lines)
    t = tl[2][0]
    reads = full_pass("base0", tl, 40.0, hear=lambda win, t0, w: ("f***", 0.9) if t0 == t else (w, 0.9))
    al = align.align(ref.tokens, reads, POL, SALT)
    ctx = al.context(t)
    assert ctx.op == "replace" and ctx.hook and ctx.labels == []
    assert al.context(1000.0).op is None and al.context(tl[0][0]).op == "equal"


def test_no_full_pass_means_no_alignment():
    al = align.align(lyrics(["alba f*** brio"]).tokens, [], POL, SALT)
    assert al.primary is None and al.coverage == 0 and al.expected[0].window is None
    assert al.context(1.0).op is None and al.kept == [] and al.dropped == []


# ---- the record store -------------------------------------------------------------------------------------------

SHA = "ab" * 32


def test_records_are_saved_whole_and_read_back(tmp_path):
    st = record.Store(tmp_path / "explicit")
    assert st.load(SHA) is None and st.all() == []
    rec = record.new(SHA, tmp_path / "Glass Heart.mp3")
    st.save(rec)
    assert st.load(SHA)["name"] == "Glass Heart.mp3" and [r["sha"] for r in st.all()] == [SHA]
    st.path(SHA).write_text("{cut off", encoding="utf-8")
    assert st.load(SHA) is None  # a damaged record is scanned afresh
    st.path(SHA).write_text(json.dumps({**rec, "version": 99}), encoding="utf-8")
    assert st.load(SHA) is None


@pytest.mark.parametrize("bad", ["../x", "AB" * 32, "ab" * 31, 5, None])
def test_a_record_is_only_ever_named_by_a_sha(tmp_path, bad):
    with pytest.raises(ValueError):
        record.Store(tmp_path).path(bad)


def test_probe_files_are_plain_names_inside_the_tracks_folder(tmp_path):
    st = record.Store(tmp_path)
    d = st.probes_dir(SHA)
    d.mkdir(parents=True)
    (d / "c1_mute_0.mp3").write_bytes(b"x")
    assert st.probe_file(SHA, "c1_mute_0.mp3") == d / "c1_mute_0.mp3"
    for name in ("../c1.mp3", "c1_mute_0.wav", "missing.mp3", ".hidden.mp3"):
        assert st.probe_file(SHA, name) is None
    st.clear_working(SHA)
    st.clear_working(SHA)
    assert not d.exists()


def _cand(status="confirmed", action="clean", decision=None):
    c = {"id": "c1", "status": status, "action": action, "cls": "strong", "t0": 1.0}
    if decision:
        c["decision"] = {"action": decision}
    return c


@pytest.mark.parametrize(
    "cands, state",
    [
        ([], "clean"),
        ([_cand()], "review"),
        ([_cand(status="dropped")], "clean"),
        ([_cand(action="keep")], "clean"),
        ([_cand(decision="approve")], "approved"),
        ([_cand(decision="not_explicit")], "clean"),
        ([_cand(decision="approve"), _cand(status="suspect")], "review"),
        ([_cand(status="dropped", decision="approve")], "approved"),
    ],
)
def test_the_state_follows_the_candidates_and_their_decisions(tmp_path, cands, state):
    rec = record.new(SHA, tmp_path / "a.mp3")
    rec["state"], rec["candidates"] = "review", cands
    assert record.settle(rec) == state


def test_an_installed_track_stays_installed(tmp_path):
    rec = record.new(SHA, tmp_path / "a.mp3")
    rec["state"] = "installed"
    assert record.settle(rec) == "installed"
