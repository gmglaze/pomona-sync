"""The real audio worker's techniques (tools/explicit_worker.py) on synthetic signals: numpy only (the worker's own
lock has it, and so does requirements-dev.txt), no ML, no ffmpeg and no real audio. Each technique is checked for
what defines it: the patch is level-matched, nothing outside the edit's envelope changes, the crossfades sit outside
the window, a reversed window is the time-reverse of the source vocal, muffle removes the high frequencies, duck
lowers the vocal by its setting, a donor splice copies from the donor at the right place; then the donor search, and
the probes and render ops end to end with the decode and the encode stubbed out."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")

ROOT = Path(__file__).resolve().parent.parent
SR = 44100
A, B = 10.0, 20.0  # the stem segment around the word
T0, T1 = 15.0, 15.4  # the word's window
DA, DB = 40.0, 50.0  # a donor's stem segment
STEMS = ("vocals", "drums", "bass", "other")


@pytest.fixture(scope="module")
def wk():
    spec = importlib.util.spec_from_file_location("explicit_worker_audio", ROOT / "tools" / "explicit_worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def no_tuck(wk, monkeypatch):
    """The patch-only limiter out of the way, so a technique's own arithmetic can be checked exactly (the limiter has
    tests of its own below)."""
    monkeypatch.setattr(wk, "_tuck", lambda base, add, ceiling, att: np.ones(len(base), np.float32))


def _sung(n, seed, pitch=220.0):
    """A made-up vocal line: a note every 0.25 s (its pitch changing each time) with a syllable envelope, slightly
    different in each channel, so a reversed or displaced stretch is never the same as the original."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / SR
    notes = pitch * 2 ** (rng.integers(0, 12, int(n / SR / 0.25) + 2) / 12)
    f = notes[(t / 0.25).astype(int)]
    phase = 2 * np.pi * np.cumsum(f) / SR
    env = 0.5 - 0.5 * np.cos(2 * np.pi * (t % 0.25) / 0.25)
    mono = (np.sin(phase) + 0.3 * np.sin(2 * phase)) * env * 0.2
    return np.stack([mono, 0.9 * mono + 0.002 * rng.standard_normal(n)], 1).astype(np.float32)


def song(dur=60.0, seed=1):
    """A synthetic track and the stems of the segments [A, B] and [DA, DB]: x is exactly their sum there (and noise
    elsewhere), as a decode and Demucs' stems of it would be."""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    t = np.arange(n) / SR
    vocals = _sung(n, seed)
    drums = np.zeros((n, 2), np.float32)
    for b in np.arange(0, dur, 0.5):  # a burst on every beat
        i = int(b * SR)
        k = min(n - i, 1500)
        drums[i : i + k] += (rng.standard_normal((k, 1)) * np.linspace(0.25, 0, k)[:, None]).astype(np.float32)
    bass = (0.15 * np.sin(2 * np.pi * 55 * t))[:, None].repeat(2, 1).astype(np.float32)
    other = (0.05 * np.sin(2 * np.pi * 330 * t + 1))[:, None].repeat(2, 1).astype(np.float32)
    x = (0.01 * rng.standard_normal((n, 2))).astype(np.float32)
    stems = {}
    for a, b in ((A, B), (DA, DB)):
        i, j = int(a * SR), int(b * SR)
        st = {"vocals": vocals[i:j], "drums": drums[i:j], "bass": bass[i:j], "other": other[i:j]}
        x[i:j] = sum(st[s] for s in STEMS)
        stems[(a, b)] = st
    return x, stems


@pytest.fixture(scope="module")
def track():
    return song()


def bounds(wk, t0=T0, t1=T1):
    xf, e0, e1 = wk._bounds(t0, t1)
    return xf, e0, e1, round(t0 * SR), round(t1 * SR)


def edit(tech, **k):
    return {"tech": tech, **k}


def run(wk, track, e, t0=T0, t1=T1, opts=None):
    x, stems = track
    donor = (stems[(DA, DB)], DA) if e["tech"] == "donor" else None
    return wk.splice(x, stems[(A, B)], A, t0, t1, e, opts, donor)


def parts(wk, track, t0=T0, t1=T1):
    """The edit's pieces: x, the envelope [e0, e1) and the window [i0, i1] in samples, the envelope's weights w, the
    segment's vocal over the envelope v and the rest of the mix over it; win(y) is an envelope-long y's window."""
    x, stems = track
    xf, e0, e1, i0, i1 = bounds(wk, t0, t1)
    s0 = e0 - round(A * SR)
    v = stems[(A, B)]["vocals"][s0 : s0 + e1 - e0]
    return SimpleNamespace(
        x=x,
        v=v,
        rest=x[e0:e1] - v,
        w=wk._env(xf, e1 - e0)[:, None],
        e0=e0,
        e1=e1,
        i0=i0,
        i1=i1,
        win=lambda y: y[i0 - e0 : i1 - e0 + 1],
    )


def rms(y):
    return float(np.sqrt((y.astype("float64") ** 2).mean()))


def db(a, b):
    return 20 * np.log10(rms(a) / rms(b))


ALL = [
    edit("mute"),
    edit("repeat_prev", D=0.45),
    edit("repeat_next", D=0.6),
    edit("donor", lag=30.25),
    edit("vocal_reverse"),
    edit("muffle"),
    edit("duck"),
    edit("fullmix_reverse"),
]


def test_the_worker_offers_every_technique_but_pitch_shift(wk):
    assert {e["tech"] for e in ALL} == set(wk.TECHS)
    assert not any("pitch" in t for t in wk.TECHS)
    assert wk.options({}) == wk.OPTS and wk.options({"technique": {"duck_db": -12}})["duck_db"] == -12.0


# ---- what every technique shares ----------------------------------------------------------------------------------


@pytest.mark.parametrize("e", ALL, ids=lambda e: e["tech"])
def test_nothing_outside_the_envelope_changes(wk, track, e):
    """Every sample outside [t0 - XF, t1 + XF] is bit-identical to the source: the delta goes only where the edit is."""
    x = track[0]
    y, region, _ = run(wk, track, e)
    _, e0, e1, i0, i1 = bounds(wk)
    assert region == (e0, e1) and e0 == i0 - int(0.010 * SR) and e1 == i1 + int(0.010 * SR)
    assert np.array_equal(y[:e0], x[:e0]) and np.array_equal(y[e1:], x[e1:])
    assert not np.array_equal(y[i0 : i1 + 1], x[i0 : i1 + 1])  # and the window itself did change


def test_the_crossfades_sit_outside_the_window(wk):
    """A constant vocal muted shows the envelope itself: full strength on every sample of [t0, t1], the ramps only in
    the 10 ms margins either side, rising then falling."""
    n = int(30 * SR)
    voc = np.full((n, 2), 0.5, np.float32)
    x = voc + np.float32(0.1)
    y, (e0, e1), _ = wk.splice(x, {"vocals": voc}, 0.0, T0, T1, edit("mute"))
    w = ((x - y) / voc)[:, 0]
    _, _, _, i0, i1 = bounds(wk)
    assert np.allclose(w[i0 : i1 + 1], 1.0, atol=1e-6)  # the whole window at full strength
    assert w[e0] < 1e-6 and np.all(np.diff(w[e0:i0]) >= -1e-6) and np.all(np.diff(w[i1:e1]) <= 1e-6)
    assert np.all(w[e0 : i0 - 1] < 1) and np.all(w[i1 + 2 : e1] < 1)
    assert np.all(w[:e0] == 0) and np.all(w[e1:] == 0)


# ---- each technique's own property ---------------------------------------------------------------------------------


def test_mute_takes_out_the_vocal_and_nothing_else(wk, track):
    p = parts(wk, track)
    y, _, info = run(wk, track, edit("mute"))
    assert np.allclose(y[p.e0 : p.e1], p.x[p.e0 : p.e1] - p.w * p.v, atol=1e-6)
    assert np.allclose(p.win(y[p.e0 : p.e1]), p.win(p.rest), atol=1e-6)  # just the drums, bass and the rest
    assert "donor_db" not in info


@pytest.mark.parametrize("tech, sign, d", [("repeat_prev", -1, 0.45), ("repeat_next", 1, 0.6)])
def test_a_repeat_copies_the_vocal_d_away_level_matched(wk, track, no_tuck, tech, sign, d):
    p = parts(wk, track)
    s0 = p.e0 - round(A * SR)
    src = track[1][(A, B)]["vocals"][s0 + sign * round(d * SR) :][: p.e1 - p.e0]
    y, _, info = run(wk, track, edit(tech, D=d))
    g = rms(p.v) / rms(src)
    want = p.x[p.e0 : p.e1] - p.w * p.v + p.w * (g * src)
    assert np.allclose(y[p.e0 : p.e1], want, atol=1e-5)  # the vocal D away, nothing else
    assert abs(db(g * src, p.v)) < 0.01  # level-matched to the word's own vocal by RMS
    assert info["gain_db"] == round(20 * np.log10(g), 2) and info["donor_db"] == round(-20 * np.log10(g), 2)


def test_a_donor_splice_copies_from_the_donor_at_its_lag(wk, track, no_tuck):
    p = parts(wk, track)
    lag, n = 30.25, p.e1 - p.e0
    src = track[1][(DA, DB)]["vocals"][round((T0 + lag - DA) * SR) - 441 :][:n]  # the donor's vocal at window + lag
    y, _, info = run(wk, track, edit("donor", lag=lag))
    g = rms(p.v) / rms(src)
    assert np.allclose(y[p.e0 : p.e1], p.x[p.e0 : p.e1] - p.w * p.v + p.w * (g * src), atol=1e-5)
    assert abs(db(g * src, p.v)) < 0.01 and info["gain_db"] == round(20 * np.log10(g), 2)


def test_a_donor_splice_needs_its_donor(wk, track):
    x, stems = track
    with pytest.raises(ValueError, match="needs its lag"):
        wk.splice(x, stems[(A, B)], A, T0, T1, edit("donor", lag=30.25))
    with pytest.raises(ValueError, match="outside its stem segment"):
        wk.splice(x, stems[(A, B)], A, T0, T1, edit("donor", lag=50.0), None, (stems[(DA, DB)], DA))


def test_the_reversed_vocal_is_the_time_reverse_of_the_source(wk, track, no_tuck):
    p = parts(wk, track)
    y, _, _ = run(wk, track, edit("vocal_reverse"))
    sung = p.win(y[p.e0 : p.e1]) - p.win(p.rest)
    assert np.allclose(sung, p.win(p.v[::-1]), atol=1e-6)
    assert abs(db(p.v[::-1], p.v)) < 1e-9  # the same energy, so no level-matching to do


def _amp(y, hz):
    t = np.arange(len(y)) / SR
    return abs(np.dot(y.astype("float64"), np.exp(-2j * np.pi * hz * t))) * 2 / len(y)


def _two_tones(n):
    t = np.arange(n) / SR
    mono = 0.2 * np.sin(2 * np.pi * 200 * t) + 0.2 * np.sin(2 * np.pi * 3000 * t)
    return np.stack([mono, mono], 1).astype(np.float32)


@pytest.mark.parametrize("hz, high_kept", [(None, False), (4000, True)])
def test_muffle_takes_the_high_frequencies_out_of_the_window(wk, no_tuck, hz, high_kept):
    n = int(30 * SR)
    voc = _two_tones(n)
    rest = np.float32(0.05) * np.sin(2 * np.pi * 55 * np.arange(n) / SR)[:, None].astype(np.float32)
    x = voc + rest
    opts = {"muffle_hz": hz} if hz else None
    y, (e0, e1), _ = wk.splice(x, {"vocals": voc}, 0.0, T0, T1, edit("muffle"), opts)
    _, _, _, i0, i1 = bounds(wk)
    sung = (y - rest)[i0 : i1 + 1, 0]
    low = 20 * np.log10(_amp(sung, 200) / 0.2)
    high = 20 * np.log10(_amp(sung, 3000) / 0.2 + 1e-12)
    assert abs(low) < 0.1  # the low tone stays as it was
    assert (abs(high) < 0.1) if high_kept else (high < -60)  # the high one is gone (at the default 340 Hz)
    assert np.array_equal(y[:e0], x[:e0]) and np.array_equal(y[e1:], x[e1:])


def test_the_lowpass_is_zero_phase(wk):
    n = SR
    t = np.arange(n) / SR
    y = np.stack([np.sin(2 * np.pi * 100 * t)] * 2, 1).astype(np.float32)
    z = wk.lowpass(y, 340)[5000:-5000, 0]
    assert np.allclose(z, y[5000:-5000, 0], atol=2e-3)  # in the passband: the same signal, not delayed


@pytest.mark.parametrize("duck_db", [None, -12.0])
def test_duck_lowers_the_vocal_by_its_setting(wk, track, no_tuck, duck_db):
    p = parts(wk, track)
    opts = {"duck_db": duck_db} if duck_db else None
    y, _, _ = run(wk, track, edit("duck"), opts=opts)
    sung = p.win(y[p.e0 : p.e1]) - p.win(p.rest)
    assert db(sung, p.win(p.v)) == pytest.approx(duck_db or -24.0, abs=0.01)


def test_the_full_mix_reverse_reverses_everything_in_the_window(wk, track):
    x = track[0]
    y, (e0, e1), info = wk.splice(x, None, A, T0, T1, edit("fullmix_reverse"))
    _, _, _, i0, i1 = bounds(wk)
    assert np.allclose(y[i0 : i1 + 1], x[e0:e1][::-1][i0 - e0 : i1 - e0 + 1], atol=1e-6)
    assert np.array_equal(y[:e0], x[:e0]) and np.array_equal(y[e1:], x[e1:]) and "donor_db" not in info


def test_a_silent_source_is_reported_and_never_raised_past_the_cap(wk, no_tuck):
    n = int(30 * SR)
    voc = _sung(n, 3)
    voc[int(13.5 * SR) : int(15.0 * SR)] *= np.float32(1e-4)  # nothing sung in the bar before the word
    x = voc + np.float32(0.01)
    _, _, info = wk.splice(x, {"vocals": voc}, 0.0, T0, T1, edit("repeat_prev", D=0.6))
    assert info["donor_db"] < -60 and info["gain_db"] == 18.0  # the default max_gain_db
    _, _, info = wk.splice(x, {"vocals": voc}, 0.0, T0, T1, edit("repeat_prev", D=0.6), {"max_gain_db": 6})
    assert info["gain_db"] == 6.0


@pytest.mark.parametrize("bad, why", [(edit("repeat_prev"), "needs its distance"), (edit("pitch"), "unknown")])
def test_an_edit_it_cannot_make_is_refused(wk, track, bad, why):
    with pytest.raises(ValueError, match=why):
        run(wk, track, bad)


# ---- the patch-only limiter ----------------------------------------------------------------------------------------


def test_a_loud_replacement_is_tucked_under_the_windows_own_peak(wk):
    """A source of clicks has the word's RMS once matched but far higher peaks: the limiter tucks just those."""
    n = int(30 * SR)
    t = np.arange(n) / SR
    voc = (0.1 * np.sin(2 * np.pi * 300 * t))[:, None].repeat(2, 1).astype(np.float32)
    i, j = int(14.3 * SR), int(14.95 * SR)
    voc[i:j] = 0
    voc[i:j:441] = 1.0  # the line before the word: a click every 10 ms
    bed = (0.5 * np.sin(2 * np.pi * 300 * t + 0.4))[:, None].repeat(2, 1).astype(np.float32)
    x = voc + bed
    y, (e0, e1), info = wk.splice(x, {"vocals": voc}, 0.0, T0, T1, edit("repeat_prev", D=0.6))
    ceiling = float(np.abs(x[e0:e1]).max())
    assert info["tucked_pct"] > 0 and float(np.abs(y[e0:e1]).max()) <= ceiling + 1e-6
    y, _, info = wk.splice(x, {"vocals": voc}, 0.0, T0, T1, edit("mute"))
    assert info["tucked_pct"] == 0  # silence is never tucked


# ---- the donor search ----------------------------------------------------------------------------------------------


def _chord_song(sections="ABABA", bar=2.0, seed=3):
    """A synthetic arrangement: sections of four bars (a chord per bar, harmonics, a burst on every beat), so a section
    recurs exactly 16 s later."""
    rng = np.random.default_rng(seed)
    roots = {"A": (220, 196, 174.6, 196), "B": (261.6, 293.7, 329.6, 293.7)}
    out = []
    for s in sections:
        for root in roots[s]:
            n = int(bar * SR)
            t = np.arange(n) / SR
            y = sum(np.sin(2 * np.pi * root * m * k * t) / k for m in (1, 1.26, 1.5) for k in (1, 2, 3)) * 0.04
            for b in range(4):
                i = int(b * bar / 4 * SR)
                y[i : i + 2000] += np.random.default_rng(b).standard_normal(2000) * np.linspace(0.3, 0, 2000)
            out.append(y)
    mono = np.concatenate(out)
    return (np.stack([mono, mono], 1) + 0.003 * rng.standard_normal((len(mono), 2))).astype(np.float32)


@pytest.fixture(scope="module")
def chords(wk):
    x = _chord_song()
    return x, wk.donor_features(x)


def test_the_donor_is_where_the_music_around_the_word_recurs(wk, chords):
    x, feat = chords
    dur = len(x) / SR
    got = wk.find_donors(feat, 33.3, 33.8, dur, {}, [])
    assert {round(d["lag"]) for d in got[:2]} == {-16, -32}  # the same place in the earlier A sections
    assert all(abs(d["lag"] - round(d["lag"])) < 0.012 for d in got[:2]) and got[0]["score"] > 0.9
    assert len(got) <= 3 and got == sorted(got, key=lambda d: -d["score"])


def test_a_donor_carrying_a_listed_word_or_too_close_is_passed_over(wk, chords):
    x, feat = chords
    dur = len(x) / SR
    got = wk.find_donors(feat, 33.3, 33.8, dur, {"count": 1}, [[17.5, 17.7]])  # a listed word 16 s before
    assert round(got[0]["lag"]) == -32
    near = wk.find_donors(feat, 33.3, 33.8, dur, {"min_lag_s": 20, "count": 5}, [])
    assert near and all(abs(d["lag"]) >= 20 for d in near)
    end = wk.find_donors(feat, 17.3, 17.8, dur, {"count": 5}, [])
    assert all(17.3 + d["lag"] >= 0 and 17.8 + d["lag"] <= dur for d in end)


def test_noise_has_no_donor_and_silence_matches_nothing(wk):
    rng = np.random.default_rng(5)
    noise = (0.1 * rng.standard_normal((40 * SR, 2))).astype(np.float32)
    assert wk.find_donors(wk.donor_features(noise), 20.0, 20.5, 40.0, {}, []) == []
    quiet = np.zeros((20 * SR, 2), np.float32)
    feat = wk.donor_features(quiet)
    assert not feat.any() and wk.find_donors(feat, 10.0, 10.5, 20.0, {}, []) == []


# ---- the ops, with the decode, the stems and the encode stubbed ------------------------------------------------


@pytest.fixture
def ops(wk, track, monkeypatch, tmp_path):
    """The worker's ops on the synthetic track: full() is the track, stems() its segments, encode() keeps what it was
    given, and the decode of the render is what was encoded."""
    x, stems = track
    encoded = {}
    monkeypatch.setattr(wk, "full", lambda req, path: x)
    monkeypatch.setattr(wk, "stems", lambda req, x_, a, b: stems[(a, b)])
    monkeypatch.setattr(wk, "progress", lambda m: None)

    def encode(req, y, out, level=0):
        encoded[Path(out).name] = np.array(y)
        encoded[f"{Path(out).name} level"] = level
        Path(out).write_bytes(b"ID3 synthetic")

    monkeypatch.setattr(wk, "encode", encode)
    monkeypatch.setattr(wk, "decode", lambda req, path, sr, ch: encoded[Path(path).name])
    monkeypatch.setattr(wk, "decode_errors", lambda req, out: "")
    return encoded


def test_the_probes_op_renders_every_technique_and_the_donor_source(wk, track, ops, tmp_path):
    renders = [{"name": "original", "tech": "original", "offset_ms": 0}]
    renders += [{"name": f"{e['tech']}_0", "offset_ms": 0, **e} for e in ALL]
    next(r for r in renders if r["tech"] == "donor")["dseg"] = [DA, DB]
    renders.append({"name": "donor_source_0", "tech": "donor_source", "offset_ms": 0, "ctx": [39.0, 51.0]})
    item = {"id": "c1", "seg": [A, B], "ctx": [9.0, 21.0], "t0": T0, "t1": T1, "renders": renders}
    ans = wk.op_probes({"file": "x.mp3", "out_dir": str(tmp_path / "p"), "items": [item]})
    probes = {p["name"]: p for p in ans["items"][0]["probes"]}
    assert set(probes) == {r["name"] for r in renders} and all(
        (tmp_path / "p" / p["file"]).is_file() for p in probes.values()
    )
    assert {n for n, p in probes.items() if "donor_db" in p} == {"repeat_prev_0", "repeat_next_0", "donor_0"}
    x = track[0]
    assert np.array_equal(ops["c1_original.mp3"], x[9 * SR : 21 * SR])
    assert np.array_equal(ops["c1_donor_source_0.mp3"], x[39 * SR : 51 * SR])  # the donor as it is, at its place
    assert not np.array_equal(ops["c1_duck_0.mp3"], ops["c1_original.mp3"])
    assert ops["c1_duck_0.mp3 level"] == 2  # a probe is encoded at LAME q2, half the time of q0


def test_a_worker_older_than_the_technique_says_so(wk, ops, tmp_path):
    item = {"id": "c1", "seg": [A, B], "ctx": [9.0, 21.0], "t0": T0, "t1": T1}
    item["renders"] = [{"name": "warble_0", "tech": "warble", "offset_ms": 0}]
    with pytest.raises(ValueError, match="older than Pomona"):
        wk.op_probes({"file": "x.mp3", "out_dir": str(tmp_path), "items": [item]})


def test_the_render_op_keeps_every_sample_outside_the_edits(wk, track, ops, tmp_path):
    """Every technique in one render, each at its own word: the identity check holds, and each edited stretch is what
    the technique makes on its own."""
    x = track[0]
    times = [11.0 + 1.1 * i for i in range(len(ALL))]
    edits = [{**e, "t0": t, "t1": t + 0.4, "seg": [A, B]} for e, t in zip(ALL, times, strict=True)]
    edits[3]["dseg"] = [DA, DB]
    edits[1]["D"], edits[2]["D"] = 0.55, 0.55  # clear of the edits either side
    ans = wk.op_render({"file": "x.mp3", "out": str(tmp_path / "clean.mp3"), "edits": edits})
    v = ans["verify"]
    assert v["identity"] and v["decode_ok"] and v["lag"] == 0 and v["duration_in"] == v["duration_out"]
    assert len(ans["regions"]) == len(ALL) and v["limiter"] == [] and v["techniques"] == sorted(wk.TECHS)
    y = ops["clean.mp3"]
    assert ops["clean.mp3 level"] == 0  # the clean copy at q0
    for e in edits:
        alone, (e0, e1), _ = run(wk, track, e, e["t0"], e["t1"], None)
        assert np.allclose(y[e0:e1], alone[e0:e1], atol=1e-6), e["tech"]
    assert v["edited_fraction"] == pytest.approx(sum(0.42 * SR for _ in ALL) / len(x), rel=0.01)


def test_the_locate_op_finds_donors_when_asked(wk, monkeypatch, tmp_path):
    x = _chord_song()
    voc = np.zeros_like(x)
    monkeypatch.setattr(wk, "full", lambda req, path: x)
    monkeypatch.setattr(wk, "stems", lambda req, x_, a, b: {s: voc[int(a * SR) : int(b * SR)] for s in STEMS})
    monkeypatch.setattr(wk, "progress", lambda m: None)
    item = {"id": "c1", "t0": 33.4, "t1": 33.7, "seg": [23.4, 43.7], "refine": False}
    req = {"file": "x.mp3", "cache": str(tmp_path), "items": [item], "tail_ms": 70}
    assert "donors" not in wk.op_locate(req)["items"][0]  # not asked
    ans = wk.op_locate({**req, "donor": {"avoid": [[17.0, 18.0]], "count": 2}})
    got = ans["items"][0]["donors"]
    assert round(got[0]["lag"]) == -32 and all(not 16.7 < 33.4 + d["lag"] < 18.3 for d in got)  # a listed word at -16
    assert list(tmp_path.glob("donor_features_*.npy"))  # kept for the next run on this track
    assert wk.op_locate({**req, "donor": {"avoid": [[17.0, 18.0]], "count": 2}})["items"][0]["donors"] == got
