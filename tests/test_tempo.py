"""Tempo detection (pomona/core/tempo.py) on synthetic click and drum patterns at known tempos (tests/sim/beats.py),
offline: the BPM within 0.5 of the true tempo, the half / double question (85 or 170, 64 or 128) settled by a hint
or a range, swing, noise and silence; decoding through ffmpeg (stood in for); and a missing BPM filled through the
cleaner, shown in the review before anything is written, never over a BPM already set."""

import dataclasses
import json
import subprocess
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TBPM, TRCK

from pomona import config, jobs
from pomona.core import albumcheck, tempo
from pomona.core.albumpolicy import AlbumPolicy
from pomona.jobs import album
from sim import album_folder
from sim.beats import RATE, clicks, four, render, rock, wav
from test_device_jobs import passed, run

CASES = [
    ("clicks", clicks(128), {}, 128),
    ("clicks", clicks(85), {}, 85),
    ("clicks, every fourth louder", clicks(85, accent_every=4), {}, 85),
    ("rock", rock(85), {}, 85),
    ("rock", rock(97), {}, 97),
    ("four on the floor", four(128), {}, 128),
    ("four on the floor", four(140), {}, 140),
    ("four on the floor", four(126.5), {}, 126.5),
    ("four on the floor", four(64), {}, 64),
    ("triplet swing", rock(100, swing=2 / 3), {}, 100),
    ("light swing", rock(100, swing=0.6), {}, 100),
    # the half / double question, settled by a hint or a range
    ("clicks", clicks(170), {"hint": 170}, 170),
    ("rock", rock(170), {"hint": 170}, 170),
    ("rock", rock(170), {"lo": 100, "hi": 200}, 170),
    ("rock", rock(85), {"hint": 85}, 85),
    ("four on the floor", four(64), {"hint": 64}, 64),
    ("four on the floor", four(64), {"lo": 50, "hi": 90}, 64),
    ("four on the floor", four(128), {"lo": 50, "hi": 90}, 64),
    ("four on the floor", four(174), {"hint": 174}, 174),
]


@pytest.mark.parametrize("noise", [0.0, 0.15])
@pytest.mark.parametrize(("what", "events", "kw", "want"), CASES)
def test_the_tempo_of_a_pattern_is_within_half_a_bpm(what, events, kw, want, noise):
    bpm, conf = tempo.bpm_of_samples(render(events, noise=noise), RATE, **kw)
    assert abs(bpm - want) <= 0.5, (what, kw, bpm)
    assert conf >= tempo.MIN_CONFIDENCE


def test_85_or_170_without_a_hint_reads_the_one_nearer_120_and_says_it_is_unsure():
    for events in (clicks(170), rock(170)):
        bpm, conf = tempo.bpm_of_samples(render(events), RATE)
        assert abs(bpm - 85) <= 0.5 and conf <= 0.5  # 170 fits as well: halved
    bpm, conf = tempo.bpm_of_samples(render(rock(85)), RATE)
    assert abs(bpm - 85) <= 0.5 and conf > 0.9  # a true 85 has no 170 that fits as well


def test_64_or_128_without_a_hint_reads_128_when_both_fit():
    bpm, conf = tempo.bpm_of_samples(render(clicks(128)), RATE)
    assert abs(bpm - 128) <= 0.5 and conf <= 0.5
    bpm, _ = tempo.bpm_of_samples(render(clicks(128)), RATE, hint=64)
    assert abs(bpm - 64) <= 0.5
    bpm, _ = tempo.bpm_of_samples(render(clicks(128)), RATE, hint=500)  # any hint: the nearest of the two
    assert abs(bpm - 128) <= 0.5


def test_silence_noise_and_too_little_have_no_tempo():
    import array
    import random

    assert tempo.bpm_of_samples(array.array("h", [0] * RATE * 20), RATE) == (0.0, 0.0)
    r = random.Random(3)
    noise = array.array("h", (int(r.gauss(0, 3000)) for _ in range(RATE * 20)))
    assert tempo.bpm_of_samples(noise, RATE)[1] < tempo.MIN_CONFIDENCE
    assert tempo.bpm_of_samples(render(clicks(128), seconds=2), RATE) == (0.0, 0.0)
    assert tempo.bpm_of_envelope([], 100) == (0.0, 0.0)


@pytest.mark.parametrize(
    "kw",
    [{"lo": 0, "hi": 200}, {"lo": 120, "hi": 100}, {"lo": 100, "hi": 110}, {"lo": 60, "hi": 900}, {"hint": 0}],
)
def test_a_bad_range_or_hint_is_refused(kw):
    with pytest.raises(ValueError, match="tempo"):
        tempo.bpm_of_samples(render(clicks(128), seconds=5), RATE, **kw)


def test_a_wav_file_is_read_without_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(tempo.shutil, "which", lambda name: None)
    f = wav(tmp_path / "beat.wav", render(four(128)))
    bpm, conf = tempo.detect_bpm(f)
    assert abs(bpm - 128) <= 0.5 and conf > 0.25
    stereo = wav(tmp_path / "stereo.wav", render(rock(97)), channels=2)
    assert abs(tempo.detect_bpm(stereo)[0] - 97) <= 0.5
    with pytest.raises(OSError, match="ffmpeg not found"):
        tempo.detect_bpm(tmp_path / "song.mp3")


def test_an_mp3_is_decoded_by_ffmpeg_to_8_khz_mono(tmp_path, monkeypatch):
    pcm = render(four(140)).tobytes()
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, pcm + b"x", b"")  # an odd byte at the end is dropped

    monkeypatch.setattr(tempo.subprocess, "run", fake_run)
    bpm, _ = tempo.detect_bpm(tmp_path / "song.mp3", ffmpeg="/opt/ffmpeg/ffmpeg", seconds=30)
    assert abs(bpm - 140) <= 0.5
    cmd, kw = seen[0]
    assert cmd[0] == "/opt/ffmpeg/ffmpeg" and cmd[cmd.index("-ar") + 1] == "8000" and cmd[cmd.index("-ac") + 1] == "1"
    assert cmd[cmd.index("-t") + 1] == "30.0" and cmd[-3:] == ["-f", "s16le", "-"] and kw["timeout"] > 0
    assert "shell" not in kw


def test_ffmpeg_failing_or_hanging_is_an_oserror(tmp_path, monkeypatch):
    monkeypatch.setattr(
        tempo.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, b"", b"x\nInvalid data found")
    )
    with pytest.raises(OSError, match=r"could not decode song\.mp3: Invalid data found"):
        tempo.detect_bpm(tmp_path / "song.mp3", ffmpeg="ffmpeg")

    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(tempo.subprocess, "run", hang)
    with pytest.raises(OSError, match="took over"):
        tempo.detect_bpm(tmp_path / "song.mp3", ffmpeg="ffmpeg")


def test_fill_missing_never_looks_at_a_bpm_already_set():
    said, asked = [], []

    def detect(p):
        asked.append(p.name)
        return {"a.mp3": (127.6, 0.9), "b.mp3": (90.0, 0.1), "c.mp3": (0.0, 0.0)}.get(p.name) or _boom(p)

    files = [(Path(n), None) for n in ("a.mp3", "b.mp3", "c.mp3", "d.mp3")] + [(Path("e.mp3"), 120)]
    got = tempo.fill_missing(files, say=said.append, detect=detect)
    assert got == {"a.mp3": 128} and "e.mp3" not in asked
    assert said == [
        "BPM detected for a.mp3: 128 (confidence 0.90)",
        "BPM not detected for b.mp3: no clear beat",
        "BPM not detected for c.mp3: no clear beat",
        "BPM not detected for d.mp3: ffmpeg could not decode d.mp3",
    ]


def _boom(p):
    raise OSError(f"ffmpeg could not decode {p.name}")


# ---- through the cleaner: shown in the review, written back only after a send ------------------------------------


@pytest.fixture
def detected(monkeypatch):
    """ffmpeg "found", and every song detected at 128 (the detector itself is tested above)."""
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )
    calls = []
    monkeypatch.setattr(album, "ffmpeg_path", lambda: "/opt/ffmpeg/ffmpeg")
    monkeypatch.setattr(album, "_bpm_seen", {})

    def fake(path, lo, hi, hint, ffmpeg):
        calls.append((Path(path).name, lo, hi, hint, ffmpeg))
        return 128.2, 0.8

    monkeypatch.setattr(album.tempo, "detect_bpm", fake)
    return calls


def _batch(tmp_path, bpm_on_first=None):
    src = album_folder(tmp_path / "Batch", ["First Song", "Second Song"], album_artist="Various Artists")
    if bpm_on_first:
        f = src / "01 First Song.mp3"
        t = ID3(str(f))
        t.add(TBPM(encoding=3, text=str(bpm_on_first)))
        t.save(str(f), v2_version=3)
    return src


def test_a_missing_bpm_shows_in_the_review_and_the_file_is_not_touched(sim_ipod, tmp_path, detected):
    src = _batch(tmp_path, bpm_on_first=90)
    before = {f.name: f.read_bytes() for f in src.glob("*.mp3")}
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done", j.error
    changes = {t["n"]: t["changes"] for t in j.result["tracks"]}
    assert "TBPM: None -> '128' (detected)" in changes[2] and not any("TBPM" in c for c in changes[1])
    assert [c[0] for c in detected] == ["02 Second Song.mp3"]  # a song with a BPM is never looked at
    assert detected[0][1:] == (60.0, 200.0, None, "/opt/ffmpeg/ffmpeg")
    assert any("BPM detected for 02 Second Song.mp3: 128" in m for m in j.log)
    assert {f.name: f.read_bytes() for f in src.glob("*.mp3")} == before  # a preview writes nothing


def test_a_send_puts_the_detected_bpm_on_the_ipod_and_then_in_the_file(sim_ipod, tmp_path, detected):
    src = _batch(tmp_path, bpm_on_first=90)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert {t["title"]: t["bpm"] for t in sim_ipod.tracks()} == {"First Song": 90, "Second Song": 128}
    assert ID3(str(src / "02 Second Song.mp3"))["TBPM"].text == ["128"]
    assert ID3(str(src / "01 First Song.mp3"))["TBPM"].text == ["90"]


def test_an_album_outside_the_rules_gets_no_bpm(sim_ipod, tmp_path, detected):
    src = album_folder(tmp_path / "Album One", ["First Song"])
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done" and detected == []


def test_without_ffmpeg_nothing_is_detected_and_that_is_said(sim_ipod, tmp_path, detected, monkeypatch):
    monkeypatch.setattr(album, "ffmpeg_path", lambda: None)
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(_batch(tmp_path))}, device=False))
    assert j.state == "done" and detected == []
    assert any("BPM not detected: ffmpeg not found" in m for m in j.log)


def test_who_gets_a_bpm_detected():
    rules = {"tag_policy": {"bpm_detect": {"album_artists": ["Various Artists"], "album_artist_prefixes": ["Gym "]}}}
    assert albumcheck.bpm_detect(rules, "various artists") == {"lo": 60.0, "hi": 200.0, "hint": None, "hints": {}}
    assert albumcheck.bpm_detect(rules, "Gym Hits") is not None
    assert albumcheck.bpm_detect(rules, "Some Artist") is None and albumcheck.bpm_detect(rules, None) is None
    pol = AlbumPolicy(owner="p", bpm_range=(110, 150), bpm_hint=128)
    assert albumcheck.bpm_detect({}, "Some Artist", pol) == {"lo": 110.0, "hi": 150.0, "hint": 128, "hints": {}}
    assert "a missing BPM detected between 110 and 150" in pol.describe()
    for bad in ({"bpm_range": (150, 110)}, {"bpm_range": (10, 150)}, {"bpm_range": [60, 120]}, {"bpm_hint": 0}):
        with pytest.raises(ValueError, match="bpm"):
            AlbumPolicy(**bad)


# ---- a tempo hint per track number (an album policy's bpm_hints) -----------------------------------------------

PROGRAM_A = AlbumPolicy(owner="p", bpm_range=(60, 200), bpm_hint=120, bpm_hints={3: 90, 1: 150.5})


def test_a_policys_track_hints_are_checked_and_kept_read_only():
    assert dict(PROGRAM_A.bpm_hints) == {1: 150.5, 3: 90.0} and list(PROGRAM_A.bpm_hints) == [1, 3]
    assert all(type(v) is float for v in PROGRAM_A.bpm_hints.values())
    with pytest.raises(TypeError):
        PROGRAM_A.bpm_hints[2] = 100  # type: ignore[index]
    assert AlbumPolicy().bpm_hints == {} and AlbumPolicy().general
    assert not AlbumPolicy(bpm_hints={1: 100}).general
    assert AlbumPolicy(bpm_hints={1: 100}) == AlbumPolicy(bpm_hints={1: 100.0})
    assert AlbumPolicy(bpm_hints={1: 100}) != AlbumPolicy(bpm_hints={1: 101})
    assert hash(PROGRAM_A) == hash(dataclasses.replace(PROGRAM_A))  # still hashable, as a frozen dataclass is
    assert dataclasses.replace(PROGRAM_A, bpm_hint=None).bpm_hints == PROGRAM_A.bpm_hints
    assert json.loads(json.dumps(dict(PROGRAM_A.bpm_hints))) == {"1": 150.5, "3": 90.0}
    assert "a tempo hint of its own for 2 track numbers" in PROGRAM_A.describe()
    one = AlbumPolicy(owner="p", bpm_hints={4: 99})
    assert one.describe() == "p album policy: a tempo hint of its own for 1 track number"


@pytest.mark.parametrize(
    "bad",
    [
        {0: 120},
        {-1: 120},
        {True: 120},
        {"3": 120},
        {1.0: 120},
        {1: 9.9},
        {1: 1000.5},
        {1: True},
        {1: "128"},
        {1: None},
        {1: float("nan")},
        {1: float("inf")},
        [(1, 120)],
        "1:120",
    ],
)
def test_a_track_hint_must_be_a_track_number_and_a_tempo(bad):
    with pytest.raises(ValueError, match="bpm_hints"):
        AlbumPolicy(bpm_hints=bad)


def test_a_tracks_own_hint_wins_then_the_albums_then_none():
    assert [PROGRAM_A.hint_for(n) for n in (1, 2, 3, 4, None)] == [150.5, 120, 90.0, 120, 120]
    no_album_hint = AlbumPolicy(bpm_hints={2: 140})
    assert [no_album_hint.hint_for(n) for n in (1, 2, None)] == [None, 140.0, None]
    assert AlbumPolicy().hint_for(1) is None
    detect = albumcheck.bpm_detect({}, "Some Artist", PROGRAM_A)
    assert detect == {"lo": 60.0, "hi": 200.0, "hint": 120, "hints": {1: 150.5, 3: 90.0}}
    rules = {"tag_policy": {"bpm_detect": {"album_artists": ["Various Artists"]}}}
    no_range = AlbumPolicy(owner="p", bpm_hint=128, bpm_hints={2: 140})
    assert albumcheck.bpm_detect(rules, "Various Artists", no_range) == {
        "lo": 60.0,
        "hi": 200.0,
        "hint": 128,
        "hints": {2: 140.0},
    }


def test_a_send_detects_each_song_with_its_tracks_own_hint(sim_ipod, tmp_path, detected, monkeypatch):
    src = album_folder(tmp_path / "Program A 1", ["First Song", "Second Song", "Third Song", "Fourth Song"])
    f = src / "03 Third Song.mp3"
    t = ID3(str(f))
    t.delall("TRCK")  # the track number from the file name, as the cleaner reads it
    t.save(str(f), v2_version=3)
    monkeypatch.setattr(album, "policy_lookup", lambda folder: lambda album_artist: PROGRAM_A)
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done", j.error
    assert sorted((c[0], c[3]) for c in detected) == [
        ("01 First Song.mp3", 150.5),
        ("02 Second Song.mp3", 120),
        ("03 Third Song.mp3", 90.0),
        ("04 Fourth Song.mp3", 120),
    ]
    assert all(c[1:3] == (60.0, 200.0) for c in detected)


@pytest.mark.parametrize(
    ("name", "trck", "n"),
    [
        ("05 Song.mp3", "03", 3),
        ("05 Song.mp3", "3/12", 3),
        ("05 Song.mp3", " 12 ", 12),
        ("05 Song.mp3", None, 5),
        ("05 Song.mp3", "", 5),
        ("05 Song.mp3", "A1", 5),
        ("Song.mp3", None, None),
    ],
)
def test_a_songs_track_number_for_its_hint(name, trck, n):
    frame = TRCK(encoding=3, text=trck) if trck is not None else None
    assert album.track_of(Path(name), frame) == n


def test_ffmpeg_path_follows_the_setup_rules(monkeypatch, tmp_path):
    folder = tmp_path / "ff"
    folder.mkdir()
    for n in ("ffmpeg", "ffprobe"):
        (folder / n).write_text("")
    stored = config.settings()  # the Explicit content plugin is on, and its ffmpeg folder is one of its settings
    monkeypatch.setattr(config, "settings", lambda: {**stored, "explicit_ffmpeg": str(folder)})
    assert album.ffmpeg_path() == str(folder / "ffmpeg")
    monkeypatch.setattr(config, "settings", lambda: {**stored, "explicit_ffmpeg": str(tmp_path / "none")})
    assert album.ffmpeg_path() is None


# ---- the octave, with and without a hint (3 Dec 2026) -------------------------------------------------------------
def test_with_a_hint_a_half_or_double_that_fits_nearly_as_well_is_chosen_by_the_hint():
    """A gym release's third track read at 65.9: its double, 131.9, scored 0.9 of it (just short of NEAR), and the
    track's hint is 125.5. With the hint, the double is close enough for the hint to choose it."""
    rivals = [(131.9, 0.895)]
    assert tempo._octave(65.9, 1.0, rivals, 125.5) == (131.9, True)
    assert tempo._octave(65.9, 1.0, rivals, None) == (65.9, False)  # no hint: only NEAR counts, as before
    assert tempo._octave(65.9, 1.0, [(131.9, 0.6)], 125.5) == (65.9, False)  # a double that doesn't fit stays out


def test_a_hint_between_two_usual_tempos_leaves_a_half_time_track_alone():
    """A gym program's slow strength track is often half-time (the owner tags some at 72 or 80): its hint, 117.5, is
    the median of two usual tempos, so a double that lands well away from it (145.1, 160.6) isn't taken on the hint's
    word."""
    assert tempo._octave(72.5, 1.0, [(145.1, 0.881)], 117.5)[0] == 72.5
    assert tempo._octave(80.3, 1.0, [(160.6, 0.805)], 117.5)[0] == 80.3
    assert tempo._octave(63.9, 1.0, [(127.7, 0.888)], 117.5)[0] == 127.7  # a double near the hint still wins


def test_a_hint_never_moves_a_tempo_that_is_already_nearest_it():
    assert tempo._octave(93.0, 1.0, [(185.9, 0.85)], 99.0)[0] == 93.0  # a cool-down stays slow
    assert tempo._octave(82.0, 1.0, [(163.9, 0.97)], 99.0)[0] == 82.0
    assert tempo._octave(144.0, 1.0, [(72.0, 0.98)], 136.0)[0] == 144.0
