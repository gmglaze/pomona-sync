"""The clean-up techniques on Pomona's side, no audio: the policy's settings and order, which techniques a word is
offered and which one is picked for it (the owner's vocal-share table), repeat and donor sources kept clear of every
listed word, the probe asked for each technique, a silent source dropped once it is heard, the edits a render is
asked for, the listening queue's view and decisions, and the worker's answers checked. The fake worker stands in for
the real one (tests/test_explicit_worker_audio.py checks the real worker's audio). Masked tokens only."""

import json
import re
from pathlib import Path

import pytest

from helpers_explicit import POL, full_pass, word
from pomona import config, jobs
from pomona.plugins.explicit_content.explicit import pipeline, policy, reconcile, record, service, worker
from test_explicit_pipeline import ctx_for, fake, original, requests

ALL = list(POL.technique_order)
ROOT = Path(__file__).resolve().parent.parent
DONOR = {"lag": 12.0, "score": 0.91}

# ---- the policy ----------------------------------------------------------------------------------------------------


def test_the_technique_settings_and_the_donor_search_can_be_overridden():
    p = policy.load(
        {
            "explicit_pipeline": {
                "technique_order": ["donor", "mute", "duck"],
                "techniques": {"muffle_hz": 500, "duck_db": -12},
                "donor": {"min_lag_s": 4, "min_score": 0.8},
            }
        }
    )
    assert p.problems == () and p.technique_order == ("donor", "mute", "duck")
    assert p.technique_settings() == {"muffle_hz": 500, "duck_db": -12, "max_gain_db": 18}
    assert (p.donor_min_lag_s, p.donor_min_score, p.donor_context_s) == (4, 0.8, 1.0)


@pytest.mark.parametrize(
    "over, field, default",
    [
        ({"techniques": {"muffle_hz": 20}}, "muffle_hz", 340),
        ({"techniques": {"duck_db": 6}}, "duck_db", -24),
        ({"techniques": {"max_gain_db": "loud"}}, "max_gain_db", 18),
        ({"donor": {"min_score": 2}}, "donor_min_score", 0.6),
        ({"donor": {"segment_s": 0}}, "donor_segment_s", 3.0),
        ({"technique_order": ["pitch_shift"]}, "technique_order", policy.TECHNIQUES),
        ({"technique_order": ["mute", "mute"]}, "technique_order", policy.TECHNIQUES),
    ],
)
def test_a_technique_setting_it_cannot_use_falls_back_and_says_so(over, field, default):
    p = policy.load({"explicit_pipeline": over})
    assert getattr(p, field) == default and len(p.problems) == 1


# ---- which techniques a word is offered, and which is picked -----------------------------------------------------


def cand(share=0.1, d_prev=0.42, d_next=0.6, donor=True, cid="c1", t0=20.0, t1=20.4, status="confirmed", cls="strong"):
    """A candidate located by S6: its vocal share and the sources its replacements have (None: no source)."""
    c = {"id": cid, "t0": t0, "t1": t1, "masked": "f***", "cls": cls, "status": status}
    c["action"] = "keep" if cls == "mild_keep" else "clean"
    c["window"] = reconcile.edit_window(t0, t1, POL)
    c["locate"] = {
        "seg": [t0 - 10, t1 + 10],
        "vocal_share": share,
        "shares": {"vocals": share or 0},
        "onset_found": True,
        "onset_shift_ms": -50,
        "local_peak": 0.6,
        "t0": round(t0 - 0.05, 3),
        "t1": round(t1 + 0.07, 3),
        "d_prev": d_prev,
        "d_next": d_next,
        "donor": {"lag": 12.0, "t0": t0 + 12, "t1": t1 + 12, "score": 0.91, "seg": [t0 + 9, t1 + 15]}
        if donor
        else None,
    }
    return c


@pytest.mark.parametrize(
    "share, d_prev, d_next, donor, order, want",
    [
        (0.10, 0.42, 0.6, True, None, "mute"),  # the instrumental covers the gap
        (0.19, None, None, False, None, "mute"),
        (0.20, 0.42, 0.6, True, None, "repeat_prev"),  # borderline: the strong default
        (0.35, 0.42, 0.6, True, None, "repeat_prev"),
        (0.72, 0.42, 0.6, True, None, "repeat_prev"),  # the vocal is exposed: never mute
        (0.35, None, 0.6, True, None, "donor"),  # no bar before to repeat: a donor splice
        (0.72, None, 0.6, False, None, "repeat_next"),
        (0.35, None, None, False, None, "mute"),  # borderline, nothing to put in its place
        (0.72, None, None, False, None, "vocal_reverse"),  # exposed and nothing to put in: keep the energy
        (None, 0.42, 0.6, True, None, "repeat_prev"),  # an unknown share is not a low one
        (None, None, None, False, None, "mute"),
        (0.10, 0.42, 0.6, True, ["repeat_prev", "vocal_reverse"], "repeat_prev"),  # mute not offered
        (0.72, None, None, False, ["muffle", "mute", "duck"], "muffle"),
        (0.72, 0.42, 0.6, True, ["repeat_next", "repeat_prev", "mute"], "repeat_next"),  # the owner's order
    ],
)
def test_the_default_follows_the_vocal_share_table(share, d_prev, d_next, donor, order, want):
    pol = policy.load({"explicit_pipeline": {"technique_order": order}} if order else {})
    c = cand(share, d_prev, d_next, donor)
    c["techniques"] = reconcile.techniques(c, pol)
    assert reconcile.default_technique(c, pol) == want


def test_every_technique_with_a_source_is_offered_in_the_policys_order():
    assert reconcile.techniques(cand(), POL) == ALL
    no_sources = reconcile.techniques(cand(d_prev=None, d_next=None, donor=False), POL)
    assert no_sources == ["mute", "vocal_reverse", "muffle", "duck", "fullmix_reverse"]
    c = cand()
    del c["locate"]
    assert reconcile.techniques(c, POL) == ["mute"]
    assert reconcile.techniques(cand(), policy.load({"explicit_pipeline": {"technique_order": ["donor"]}})) == ["donor"]
    assert reconcile.techniques(
        cand(donor=False), policy.load({"explicit_pipeline": {"technique_order": ["donor"]}})
    ) == ["mute"]


# ---- sources: clear of every listed word ---------------------------------------------------------------------------


def test_a_repeat_source_is_kept_clear_of_any_listed_word_even_one_the_policy_keeps():
    target = cand()
    kept = cand(cid="c2", t0=19.5, t1=19.8, cls="mild_keep")  # a word the policy keeps, just before
    dropped = cand(cid="c3", t0=19.5, t1=19.8, status="dropped")
    starts = [18.9, 19.5, 20.0, 20.8]
    seg = target["locate"]["seg"]
    assert reconcile.avoid_windows([target, kept, dropped], but=target) == [kept["window"]]
    assert reconcile.repeat_distances(20.0, 20.4, starts, [], seg) == (0.5, 0.8)
    assert reconcile.repeat_distances(20.0, 20.4, starts, [kept["window"]], seg) == (1.1, 0.8)  # one word further back


def test_the_donor_search_avoids_every_listed_word_heard_and_every_window():
    tl = [(10.0, "alba"), (12.0, "f***"), (14.0, "s***"), (16.0, "brio")]
    reads = full_pass("base0", tl, 30.0)
    reads[0]["words"][2] = word(14.0, "s***", p=0.2)  # under the gate: still a listed word
    cands = [cand(t0=12.0, t1=12.3), cand(cid="c2", t0=25.0, t1=25.3, status="dropped")]
    got = reconcile.donor_search(reads, cands, POL)
    assert got["avoid"] == [cands[0]["window"], [14.0, 14.3], cands[1]["window"]]  # overlapping ones joined
    assert cands[0]["window"] == [11.955, 12.37]
    assert (got["min_lag_s"], got["context_s"], got["min_score"], got["margin_s"], got["count"]) == (2, 1, 0.6, 0.3, 3)


def test_the_workers_donors_are_checked_again_before_one_is_picked():
    search = reconcile.donor_search([], [], POL) | {"avoid": [[30.0, 30.5]]}
    found = [
        {"lag": -1.0, "score": 0.99},  # too near the word
        {"lag": 10.2, "score": 0.95},  # on a listed word
        {"lag": -25.0, "score": 0.93},  # before the track starts
        {"lag": 19.8, "score": 0.92},  # past its end
        {"lag": 6.0, "score": 0.5},  # the music hardly recurs there
        {"lag": -12.0, "score": 0.88},
    ]
    got = reconcile.pick_donor(20.0, 20.4, found, search, POL, 40.0)
    assert got == {"lag": -12.0, "t0": 8.0, "t1": 8.4, "score": 0.88, "seg": [5.0, 11.4]}
    assert reconcile.pick_donor(20.0, 20.4, found[:5], search, POL, 40.0) is None


# ---- the probes asked for, and what hearing them changes ------------------------------------------------------------


def test_every_offered_technique_gets_a_probe_with_what_it_needs():
    c = cand()
    c["techniques"] = reconcile.techniques(c, POL)
    got = {r["name"]: r for r in reconcile.renders(c, POL, 60.0)}
    assert list(got) == [
        "original",
        "winchk_0",
        "winchk_m20",
        "mute_0",
        "mute_m20",
        "repeat_prev_0",
        "donor_0",
        "repeat_next_0",
        "vocal_reverse_0",
        "muffle_0",
        "duck_0",
        "fullmix_reverse_0",
        "donor_source_0",
    ]
    assert got["repeat_prev_0"]["D"] == 0.42 and got["repeat_next_0"]["D"] == 0.6
    assert (got["donor_0"]["lag"], got["donor_0"]["dseg"]) == (12.0, [29.0, 35.4])
    assert got["donor_source_0"]["ctx"] == [26.2, 38.2]  # the donor as it is, 12 s around it
    assert all(r["offset_ms"] == 0 for n, r in got.items() if n not in ("winchk_m20", "mute_m20"))
    c = cand(d_prev=None, donor=False)
    c["techniques"] = ALL  # a list that still names them: no source, no probe
    names = [r["name"] for r in reconcile.renders(c, POL)]
    assert "repeat_prev_0" not in names and "donor_0" not in names and "donor_source_0" not in names
    assert "repeat_next_0" in names and "duck_0" in names
    del c["locate"]
    assert [r["name"] for r in reconcile.renders(c, POL)] == [
        "original",
        "winchk_0",
        "winchk_m20",
        "mute_0",
        "mute_m20",
    ]


def _probe(tech, donor_db=None):
    p = {"name": f"{tech}_0", "file": f"c1_{tech}_0.mp3", "tech": tech, "offset_ms": 0, "over": False, "peak": 0.5}
    return p | ({"donor_db": donor_db} if donor_db is not None else {})


def test_a_source_heard_to_be_silent_is_no_longer_offered():
    c = cand(share=0.72)
    c["techniques"] = reconcile.techniques(c, POL)
    probes = [_probe("original"), _probe("repeat_prev", -30.0), _probe("donor", -4.0), _probe("donor_source")]
    probes += [_probe("repeat_next", -2.0), _probe("mute")]
    reconcile.heard_probes(c, probes, POL)
    assert "repeat_prev" not in c["techniques"] and c["technique"] == "donor"  # nothing sung in the bar before
    assert [p["tech"] for p in c["probes"]] == ["original", "donor", "donor_source", "repeat_next", "mute"]
    reconcile.heard_probes(c, [_probe("donor", -19.0), _probe("donor_source"), _probe("repeat_next", -17.9)], POL)
    assert c["technique"] == "repeat_next" and [p["tech"] for p in c["probes"]] == ["repeat_next"]


@pytest.mark.parametrize("tech, kept", [("repeat_prev", False), ("donor", True), ("mute", True)])
def test_a_carried_approval_of_a_technique_heard_silent_is_cleared(tech, kept):
    c = cand(share=0.72)
    c["techniques"] = reconcile.techniques(c, POL)
    c["decision"] = {"by": "human", "action": "approve", "technique": tech, "offset_ms": 0, "at": 0}
    reconcile.heard_probes(c, [_probe("repeat_prev", -40.0), _probe("donor", -1.0)], POL)
    assert (c["decision"] is not None) == kept
    c["decision"] = {"by": "human", "action": "not_explicit", "technique": None, "offset_ms": 0, "at": 0}
    reconcile.heard_probes(c, [_probe("repeat_prev", -40.0)], POL)
    assert c["decision"]["action"] == "not_explicit"  # only an approval names a technique


# ---- the scan, with the fake worker ----------------------------------------------------------------------------------


@pytest.fixture
def album(tmp_path):
    return original(tmp_path / "Music" / "Nova Bright - Glass Album")


def test_a_scan_offers_every_technique_with_a_probe_and_shows_the_donor(tmp_path, monkeypatch, album):
    w, log = fake(tmp_path, monkeypatch, donors=[DONOR])
    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    [c] = rec["candidates"]
    assert c["locate"]["donor"] == {"lag": 12.0, "t0": 18.8, "t1": 19.37, "score": 0.91, "seg": [15.8, 22.37]}
    assert c["techniques"] == ALL and c["technique"] == "mute"  # the fake worker's vocal share is 10%
    names = {p["name"] for p in c["probes"]}
    assert {f"{t}_0" for t in ALL} | {"donor_source_0", "mute_m20", "winchk_0"} <= names
    asked = {r["op"]: r for r in requests(log)}
    assert asked["locate"]["donor"]["avoid"] == [[6.955, 7.37]]  # the word heard, and its window
    assert asked["locate"]["donor"]["min_lag_s"] == 2.0
    assert asked["probes"]["technique"] == {"muffle_hz": 340, "duck_db": -24, "max_gain_db": 18}
    plan = {r["name"]: r for r in asked["probes"]["items"][0]["renders"]}
    assert plan["donor_0"]["lag"] == 12.0 and plan["donor_0"]["dseg"] == [15.8, 22.37]
    assert plan["donor_source_0"]["ctx"] == [13.085, 25.085]
    view = service.track_view(rec)["candidates"][0]
    assert view["donor"] == {"t0": 18.8, "t1": 19.37, "score": 0.91} and view["techniques"] == ALL


def test_a_loud_word_after_a_silent_bar_gets_a_donor_splice(tmp_path, monkeypatch, album):
    w, _ = fake(tmp_path, monkeypatch, vocal_share=0.64, donors=[DONOR], donor_db={"repeat_prev": -30.0})
    rec = pipeline.scan_track(ctx_for(tmp_path, w), album)
    [c] = rec["candidates"]
    assert c["technique"] == "donor" and "repeat_prev" not in c["techniques"] and not c["auto"]["eligible"]
    assert not any(p["tech"] == "repeat_prev" for p in c["probes"])


def test_a_policy_without_the_donor_does_not_look_for_one(tmp_path, monkeypatch, album):
    w, log = fake(tmp_path, monkeypatch, donors=[DONOR])
    pol = policy.load({"explicit_pipeline": {"technique_order": ["repeat_prev", "mute", "duck"]}})
    rec = pipeline.scan_track(ctx_for(tmp_path, w, pol=pol), album)
    [c] = rec["candidates"]
    asked = {r["op"]: r for r in requests(log)}
    assert "donor" not in asked["locate"] and c["locate"]["donor"] is None
    assert c["techniques"] == ["repeat_prev", "mute", "duck"]
    assert {p["name"] for p in c["probes"]} == {"original", "winchk_0", "winchk_m20", "mute_0", "mute_m20"} | {
        "repeat_prev_0",
        "duck_0",
    }


def test_a_donor_splice_picked_by_ear_is_what_gets_rendered(tmp_path, monkeypatch, album):
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")]}), encoding="utf-8")
    w, log = fake(tmp_path, monkeypatch, donors=[DONOR])
    ctx = ctx_for(tmp_path, w)
    ctx.store = service.store()
    rec = pipeline.scan_track(ctx, album)
    view = service.decide({"sha": rec["sha"], "id": "c1", "action": "approve", "technique": "donor"})
    assert view["candidates"][0]["decision"]["technique"] == "donor"
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [rec["sha"]]}, device=False))
    assert j.state == "done" and j.verdict == "PASS", j.log
    render = requests(log)[-1]
    assert render["op"] == "render" and render["technique"] == POL.technique_settings()
    [e] = render["edits"]
    assert (e["tech"], e["lag"], e["dseg"], e["t0"]) == ("donor", 12.0, [15.8, 22.37], 6.8)


# ---- the edits a render is asked for --------------------------------------------------------------------------------


def _approved(c, tech, offset=0):
    c["techniques"] = reconcile.techniques(c, POL)
    c["decision"] = {"by": "human", "action": "approve", "technique": tech, "offset_ms": offset, "at": 0}
    rec = record.new("ab" * 32, Path("/x/a.mp3"))
    rec["candidates"] = [c]
    return rec


@pytest.mark.parametrize(
    "tech, extra",
    [
        ("mute", {}),
        ("repeat_prev", {"D": 0.42}),
        ("repeat_next", {"D": 0.6}),
        ("donor", {"lag": 12.0, "dseg": [29.0, 35.4]}),
        ("vocal_reverse", {}),
        ("muffle", {}),
        ("duck", {}),
        ("fullmix_reverse", {}),
    ],
)
def test_each_technique_is_rendered_with_what_it_needs(tech, extra):
    [e] = pipeline.edits(_approved(cand(), tech, offset=-20))
    assert e == {"t0": 19.93, "t1": 20.47, "tech": tech, "seg": [10.0, 30.4], **extra}


@pytest.mark.parametrize(
    "c, tech, why",
    [
        (cand(donor=False), "donor", "not offered"),
        (cand(), "pitch_shift", "not offered"),
    ],
)
def test_a_technique_without_its_source_is_refused(c, tech, why):
    with pytest.raises(ValueError, match=why):
        pipeline.edits(_approved(c, tech))


def test_a_carried_decision_whose_source_went_silent_is_refused():
    rec = _approved(cand(), "repeat_prev")
    rec["candidates"][0]["techniques"].remove("repeat_prev")  # heard silent in a rescan
    with pytest.raises(ValueError, match="not offered for it any more"):
        pipeline.edits(rec)
    rec["candidates"][0]["techniques"].append("repeat_prev")
    rec["candidates"][0]["locate"]["d_prev"] = None
    with pytest.raises(ValueError, match="no donor for repeat_prev"):
        pipeline.edits(rec)
    rec = _approved(cand(), "donor")
    rec["candidates"][0]["locate"]["donor"] = None
    with pytest.raises(ValueError, match="no donor for a splice"):
        pipeline.edits(rec)


def test_only_mutes_may_overlap():
    a, b = cand(), cand(cid="c2", t0=20.3, t1=20.7)
    rec = _approved(a, "mute")
    b["techniques"] = reconcile.techniques(b, POL)
    b["decision"] = {"by": "human", "action": "approve", "technique": "duck", "offset_ms": 0, "at": 0}
    rec["candidates"].append(b)
    with pytest.raises(ValueError, match="overlaps the edit before it"):
        pipeline.edits(rec)


# ---- the listening queue ---------------------------------------------------------------------------------------------


def _stored(c):
    rec = record.new("cd" * 32, Path("/x/Glass Heart EXPLICIT.mp3"))
    c |= {"label": "f-word", "rule": "predicted", "reason": "heard where the lyrics have it"}
    c["evidence"] = {"reads_agreeing": 2, "reads_run": 4, "p_max": 0.9, "models": ["base"], "lyric": "predicted"}
    c["evidence"] |= {"flags": {}, "hits": [], "apple": None}
    c["techniques"] = reconcile.techniques(c, POL)
    c["technique"] = reconcile.default_technique(c, POL)
    rec["candidates"], rec["state"] = [c], "review"
    service.store().save(rec)
    return rec


def test_the_listener_can_pick_any_offered_technique():
    rec = _stored(cand(donor=False))
    view = service.decide({"sha": rec["sha"], "id": "c1", "action": "approve", "technique": "muffle"})
    c = view["candidates"][0]
    assert c["decision"]["technique"] == "muffle" and c["donor"] is None and view["state"] == "approved"
    with pytest.raises(ValueError, match="technique must be one of"):
        service.decide({"sha": rec["sha"], "id": "c1", "action": "approve", "technique": "donor"})


# ---- the worker's answers, checked ---------------------------------------------------------------------------------


def test_located_donors_are_numbers_and_anything_else_is_left_out():
    item = {"id": "c1", "t0": 1.0, "t1": 1.4}
    raw = [{"lag": "x", "score": 0.9}, {"lag": 1, "score": 2}, {"lag": 5000, "score": 0.5}, "x"]
    raw.append({"lag": -3.21234, "score": 0.876})
    got = worker.located({"items": [item | {"donors": raw}]}, ["c1"])
    assert got["c1"]["donors"] == [{"lag": -3.212, "score": 0.876}]
    assert worker.located({"items": [item]}, ["c1"])["c1"]["donors"] == []


def test_a_probes_source_level_is_kept(tmp_path):
    (tmp_path / "c1_repeat_prev_0.mp3").write_bytes(b"x")
    p = {"name": "repeat_prev_0", "file": "c1_repeat_prev_0.mp3", "peak": 0.5, "donor_db": -3.456, "gain_db": 3.456}
    [got] = worker.probes({"items": [{"id": "c1", "probes": [p]}]}, ["c1"], tmp_path)["c1"]
    assert (got["donor_db"], got["gain_db"]) == (-3.46, 3.46)
    [got] = worker.probes({"items": [{"id": "c1", "probes": [p | {"donor_db": "x"}]}]}, ["c1"], tmp_path)["c1"]
    assert "donor_db" not in got


def test_a_render_from_a_worker_that_does_not_know_a_technique_is_refused(tmp_path):
    """A worker script from before these techniques rendered any of them as a repeat at no distance: the word left
    in place, every check passed. A render that uses one must say it made it."""
    out = tmp_path / "clean.mp3"
    out.write_bytes(b"x")
    ok = {"identity": True, "decode_ok": True, "lag": 0, "duration_in": 30.0, "duration_out": 30.0}
    assert worker.rendered({"verify": ok}, out, {"mute", "repeat_prev"})["identity"]  # an old worker knew those
    with pytest.raises(worker.WorkerError, match="did not say it made duck, muffle; the worker script is older"):
        worker.rendered({"verify": ok}, out, {"mute", "duck", "muffle"})
    assert worker.rendered({"verify": ok | {"techniques": ["duck", "mute"]}}, out, {"mute", "duck"})["lag"] == 0


def test_a_worker_too_old_for_a_technique_is_told_how_to_update():
    ans = {"protocol": 1, "op": "probes", "ok": False, "error": "ValueError: unknown render donor"}
    with pytest.raises(worker.WorkerError, match="older than Pomona: press Set up audio scan"):
        worker._answer("probes", json.dumps(ans).encode(), 1, [])


def test_the_listening_queue_names_every_technique():
    js = (ROOT / "pomona" / "plugins" / "explicit_content" / "ui" / "explicit.js").read_text(encoding="utf-8")
    names = re.search(r"const XP_TECH = \{(.*?)\};", js, re.S)
    titles = re.search(r"const XP_TECH_TITLE = \{(.*?)\};", js, re.S)
    assert names and titles
    for t in policy.TECHNIQUES:
        assert re.search(rf"\b{t}:", names.group(1)) and re.search(rf"\b{t}:", titles.group(1)), t
    assert "donor_source" in js and "(suggested)" in js


def test_pomona_itself_never_imports_the_workers_libraries():
    """The worker's numpy, torch, Demucs and faster-whisper are its own: numpy is in the test environment (for the
    worker's audio tests), so an import of it in the app would pass the tests and fail in the installed app."""
    app = ROOT / "pomona"
    heavy = re.compile(r"^\s*(import|from)\s+(numpy|scipy|torch|torchaudio|demucs|faster_whisper|librosa)\b", re.M)
    assert [str(f.relative_to(app)) for f in app.rglob("*.py") if heavy.search(f.read_text(encoding="utf-8"))] == []


def test_the_worker_script_knows_the_same_techniques_and_defaults():
    import importlib.util

    spec = importlib.util.spec_from_file_location("explicit_worker_names", ROOT / "tools" / "explicit_worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # its heavy imports are inside the ops, so this needs none of them
    assert set(mod.TECHS) == set(policy.TECHNIQUES) and set(mod.MATCHED) == set(policy.SUBSTITUTES)
    assert POL.technique_settings() == mod.OPTS and mod.XF == reconcile.XF_S
