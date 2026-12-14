"""A scan job's progress (8 Dec 2026): the worker's lines read as how far a request is, the songs and stages weighed
into one fraction that never goes back, the job's % and time left, and the window drawing them."""

import time
from pathlib import Path

import pytest

from pomona.jobs.model import Job
from pomona.plugins.explicit_content.explicit import progress
from pomona.plugins.explicit_content.explicit.progress import ScanProgress

ROOT = Path(__file__).resolve().parent.parent


# ---- the worker's lines --------------------------------------------------------------------------------------------


def test_the_stage_a_request_is():
    full = {"passes": [{"name": "base0"}, {"name": "base8"}]}
    assert progress.stage_of("asr", full) == "passes"
    assert progress.stage_of("asr", {"passes": [{"name": "small"}]}) == "rereads"
    assert progress.stage_of("locate", {}) == "locate" and progress.stage_of("probes", {}) == "probes"
    assert progress.stage_of("render", {}) is None and progress.stage_of("ping", {}) is None


def test_two_full_passes_count_together_and_a_window_counts_once_it_is_done():
    read = progress.reader("asr", {"passes": [{"name": "base0"}, {"name": "base8"}]})
    assert read("base0: window 1 of 10") == 0.0  # said as it starts
    assert read("base0: window 6 of 10") == pytest.approx(5 / 20)  # the second pass, not started: as long
    assert read("base8: window 1 of 9") == pytest.approx(10 / 19)  # now its length is known
    assert read("base8: window 9 of 9") == pytest.approx(18 / 19)
    assert read("asr started") is None and read("this step runs on this PC") is None


def test_re_reads_words_and_excerpts():
    small = progress.reader("asr", {"passes": [{"name": "small", "windows": [[0, 16]] * 4}]})
    assert small("small: window 3 of 4") == pytest.approx(0.5)
    locate = progress.reader("locate", {"items": [{}] * 4})
    assert locate("locate: word 1 of 4") == 0.0 and locate("locate: word 4 of 4") == pytest.approx(0.75)
    probes = progress.reader("probes", {"items": [{}, {}]})
    assert probes("probes: c1 done") == 0.5 and probes("probes: c2 done") == 1.0  # said once done
    assert progress.reader("probes", {})("probes: c1 done") is None  # no items to count by


# ---- songs and stages weighed into one fraction -------------------------------------------------------------------


def test_songs_count_by_their_length_and_stages_by_their_share():
    got = []
    sp = ScanProgress([300.0, 100.0], got.append)
    sp.song_start(0)
    sp.stage("passes", 1.0)
    assert sp.value() == pytest.approx(0.75 * 0.45)
    sp.stage("rereads", 0.5)
    assert sp.value() == pytest.approx(0.75 * (0.45 + 0.125))
    sp.song_done(0)
    assert sp.value() == pytest.approx(0.75)
    sp.song_start(1)
    sp.stage("locate", 0.0)  # nothing to re-read: it jumps ahead
    assert sp.value() == pytest.approx(0.75 + 0.25 * 0.70)
    sp.song_done(1)
    assert sp.value() == 1.0 and got == sorted(got) and got[-1] == 1.0  # it never went back


def test_it_never_goes_back_within_a_song_and_ignores_stages_it_does_not_know():
    sp = ScanProgress([200.0], lambda f: None)
    sp.song_start(0)
    sp.stage("rereads", 1.0)
    sp.stage("passes", 0.5)  # an earlier stage's late line
    sp.stage("render", 1.0)
    assert sp.value() == pytest.approx(0.70)


def test_songs_whose_lengths_are_not_known():
    assert ScanProgress([0.0, 0.0], lambda f: None).weights == [0.5, 0.5]
    assert ScanProgress([300.0, 0.0], lambda f: None).weights == [0.5, 0.5]  # a typical song: as long as the others
    assert ScanProgress([], lambda f: None).value() == 0.0


# ---- the job's % and time left ------------------------------------------------------------------------------------


def _running(started_ago: float) -> Job:
    j = Job("preview", "A job", {"folder": "C:/Music/Album"}, device=False)
    j.state, j.started = "running", time.time() - started_ago
    return j


def test_a_job_says_how_far_along_it_is_and_never_goes_back():
    j = _running(5)
    assert j.progress_view() is None and "progress" not in j.view()
    j.set_progress(0.05)
    assert j.view()["progress"] == {"pct": 5, "left_s": None}  # too early to say how long is left
    j.set_progress(0.02)
    assert j.progress == 0.05
    j.set_progress(7)
    assert j.progress == 1.0


def test_the_time_left_comes_once_it_is_a_tenth_along_and_twenty_seconds_in():
    j = _running(100)
    j.set_progress(0.25)
    assert j.progress_view(now=j.started + 100) == {"pct": 25, "left_s": 300}
    j2 = _running(10)
    j2.set_progress(0.5)
    assert j2.progress_view(now=j2.started + 10)["left_s"] is None
    j.state = "done"
    assert j.progress_view() is None  # a finished job shows no bar


def test_a_job_says_which_item_it_is_on_and_how_far_through_it():
    """8 Dec 2026: a Scan again of one song showed its row's Scanning with no %; the song's own % goes beside it."""
    j = _running(5)
    j.set_progress(0.3)
    assert "item" not in j.progress_view()  # a job that names no item shows the % only
    j.set_progress(0.55, "02 Song.mp3", 0.1)
    assert j.progress_view() == {"pct": 55, "left_s": None, "item": "02 Song.mp3", "item_pct": 10}
    j.set_progress(0.6, "03 Next.mp3", 7)
    assert j.progress_view()["item"] == "03 Next.mp3" and j.progress_view()["item_pct"] == 100


def test_a_job_view_names_the_folder_it_works_on():
    assert Job("preview", "A job", {"folder": "C:/Music/Album"}, device=False).view()["folder"] == "C:/Music/Album"
    assert "folder" not in Job("refresh", "Read", {}, device=True).view()


# ---- the window ---------------------------------------------------------------------------------------------------


def test_activity_draws_the_bar_and_an_album_tile_its_scans_percent():
    act = (ROOT / "pomona" / "ui" / "activity.js").read_text(encoding="utf-8")
    assert "${actProgress(r)}" in act and "% done" in act and 'left` : ""}</small>' in act
    css = (ROOT / "pomona" / "ui" / "app.css").read_text(encoding="utf-8")
    assert ".jprog{" in css
    xp = (ROOT / "pomona" / "plugins" / "explicit_content" / "ui" / "explicit.js").read_text(encoding="utf-8")
    assert "Scanning${xfPct(a)}" in xp and 'j.kind === "explicit.scan" && j.state === "running"' in xp
    assert "${j.id}:${j.progress.pct}:${j.progress.item_pct}" in xp  # the tile is drawn again as its scan's % moves
    # the song it is on: its row's chip in the tile, and its entry in the list below, show that song's own %
    assert (
        's.status === "scanning" ? pct || ""' in xp
        and "xfSongPct(a, s)" in xp
        and "[s.now, s.file].includes(p.item)" in xp
    )
    assert 't.state === "referenced" ? xpPct(t)' in xp and "pcts !== XP.pcts" in xp
