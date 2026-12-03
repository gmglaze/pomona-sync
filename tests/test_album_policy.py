"""Album policies (pomona/core/albumpolicy.py): how the checks, the tag cleaner and Keep explicit treat an album a
plugin owns (here the Example plugin's: no Apple catalogue or lyrics screen, titles and track numbers kept, TIT3 and
the iTunes COMM frames kept, explicit songs marked " (Explicit)" with the file name unchanged), while every other
album keeps Pomona's general rules exactly as before."""

from pathlib import Path

import pytest
from mutagen.id3 import COMM, ID3, TALB, TCON, TIT2, TIT3, TPE1, TPE2, TRCK, TXXX

from conftest import jpeg, make_track
from pomona import config, jobs
from pomona.core import albumcheck, albumpolicy, tagclean
from pomona.core.albumpolicy import GENERAL, AlbumPolicy
from pomona.jobs import album
from pomona.plugins.example import POLICY
from pomona.plugins.explicit_content.explicit import albumchecks

ART = jpeg((600, 600))


def lm_song(folder: Path, name: str, title: str, n: str, artist: str = "EX TEST", explicit: bool = False) -> Path:
    from mutagen.id3 import APIC

    frames = [
        TIT2(encoding=3, text=title),
        TPE1(encoding=3, text="Some Artist; Guest Star"),
        TALB(encoding=3, text="EXAMPLE Release 1"),
        TPE2(encoding=3, text=artist),
        TRCK(encoding=3, text=n),
        TCON(encoding=3, text="Fitness"),
        TIT3(encoding=3, text="Squats 128 BPM"),
        COMM(encoding=3, lang="eng", desc="iTunNORM", text=" 000003E8 000003E8"),
        COMM(encoding=3, lang="eng", desc="iTunSMPB", text=" 00000000 00000210"),
        COMM(encoding=3, lang="eng", desc="", text="ripped by someone"),
        TXXX(encoding=3, desc="Example Tracking", text="0001"),
        APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=ART),
    ]
    if explicit:
        frames.append(TXXX(encoding=3, desc="ITUNESADVISORY", text="1"))
    return make_track(folder, name, frames)


def opts_for(pol: AlbumPolicy) -> dict:
    return albumcheck._cleaner_options(
        {}, {"album_artist": "EX TEST"}, {"titles": {}, "explicit": []}, None, False, pol
    )


def test_the_general_policy_changes_nothing_and_describes_nothing():
    assert GENERAL.general and GENERAL.describe() == ""
    general = albumcheck._cleaner_options({}, {"album_artist": "A"}, {"titles": {}, "explicit": []}, None, False)
    assert opts_for(GENERAL) == general
    assert not {"keep_titles", "keep_track_numbers", "keep_frames", "marker_style"} & set(general)
    with pytest.raises(ValueError, match="marker"):
        AlbumPolicy(marker="loud")
    with pytest.raises(ValueError, match="keep_frames"):
        AlbumPolicy(keep_frames=("",))
    assert "Apple's catalogue and the lyrics screen skipped" in POLICY.describe()
    assert 'explicit songs marked "(Explicit)"' in POLICY.describe() and "file names left alone" in POLICY.describe()


@pytest.mark.parametrize(
    ("key", "keep", "kept"),
    [
        ("TIT3", ("TIT3",), True),
        ("COMM:iTunNORM:eng", ("COMM:iTunNORM",), True),
        ("COMM:itunnorm:eng", ("COMM:iTunNORM",), True),
        ("COMM::eng", ("COMM:iTunNORM",), False),
        ("TXXX:Example", ("TXXX:example",), True),
        ("TXXX:Other", ("TXXX:example",), False),
        ("COMM:anything:eng", ("COMM",), True),
        ("TIT1", ("TIT3",), False),
    ],
)
def test_keep_frames_names_a_frame_or_a_frame_and_its_description(key, keep, kept):
    assert albumpolicy.frame_kept(key, keep) is kept


def test_the_cleaner_keeps_what_the_policy_says_and_marks_explicit_songs_its_way(tmp_path):
    src = tmp_path / "src"
    lm_song(src, "03 Squats.mp3", "BP137_03 Squats", "3")
    lm_song(src, "13 Squats Orig.mp3", "BP137_03_Orig We_ll Squat", "13", explicit=True)
    out = tmp_path / "out"
    rep = tagclean.clean_album(src, out, {**opts_for(POLICY), "genre": "Fitness"})
    by = {t["file"]: t for t in rep["tracks"]}
    assert by["13 Squats Orig.mp3"]["out_file"] == "13 Squats Orig.mp3"  # file name unchanged
    t = ID3(out / "13 Squats Orig.mp3")
    assert str(t["TIT2"]) == "BP137_03_Orig We_ll Squat (Explicit)"  # no apostrophe, no feat. credit
    assert str(t["TRCK"]) == "13" and str(ID3(out / "03 Squats.mp3")["TRCK"]) == "3"
    assert str(t["TIT3"]) == "Squats 128 BPM" and "COMM:iTunNORM:eng" in t and "COMM:iTunSMPB:eng" in t
    assert "COMM::eng" not in t and "TXXX:Example Tracking" not in t  # the rest of the allowlist still applies
    assert str(t["TXXX:ITUNESADVISORY"]) == "1"


def test_a_bare_explicit_marker_becomes_the_bracketed_one(tmp_path):
    src = tmp_path / "src"
    lm_song(src, "01 Song.mp3", "Song EXPLICIT", "01")
    lm_song(src, "02 Song.mp3", "Other (Explicit)", "02")
    rep = tagclean.clean_album(src, tmp_path / "out", {**opts_for(POLICY), "genre": "Fitness"})
    titles = [ID3(tmp_path / "out" / t["out_file"])["TIT2"].text[0] for t in rep["tracks"]]
    assert titles == ["Song (Explicit)", "Other (Explicit)"]


def test_every_other_album_keeps_the_general_rules(tmp_path):
    src = tmp_path / "src"
    lm_song(src, "13 Squats Orig.mp3", "We_ll Squat", "13", artist="Some Artist", explicit=True)
    out = tmp_path / "out"
    opts = albumcheck._cleaner_options({}, {"album_artist": "Some Artist"}, {"titles": {}, "explicit": []}, None, False)
    rep = tagclean.clean_album(src, out, {**opts, "genre": "Fitness"})
    (tr,) = rep["tracks"]
    assert tr["out_file"] == "13 Squats Orig EXPLICIT.mp3"
    t = ID3(out / tr["out_file"])
    assert str(t["TIT2"]) == "We'll Squat (feat. Guest Star) EXPLICIT" and str(t["TRCK"]) == "13"
    assert "TIT3" not in t and "COMM:iTunNORM:eng" not in t


def test_the_checks_skip_apple_and_the_lyrics_for_its_albums(tmp_path, monkeypatch):
    src = tmp_path / "src"
    lm_song(src, "01 Song.mp3", "Song", "01")
    asked = []
    monkeypatch.setattr(albumcheck, "_ask_catalogue", lambda *a: asked.append("apple") or (None, None))
    monkeypatch.setattr(albumchecks, "_lyrics_screen", lambda *a: asked.append("lyrics"))
    said, them = [], album.contributors()
    opts, checks = albumcheck.decide(
        src, config.rules(), cache_dir=tmp_path, log=said.append, policy=lambda aa: POLICY, contributors=them
    )
    assert asked == [] and checks["policy"] == "example" and opts["keep_titles"] and opts["rename_marked"] is False
    assert said[0].startswith("example album policy:")
    _opts, checks = albumcheck.decide(src, config.rules(), cache_dir=tmp_path, log=said.append, contributors=them)
    assert asked == ["apple", "lyrics"] and "policy" not in checks


def test_a_send_of_its_album_asks_for_the_policy_by_folder_and_album_artist(example, places):
    music, _ = places
    folder = music / "own" / "EXAMPLE Release 1"
    lm_song(folder, "01 Squats.mp3", "BP137_01 Squats", "1", explicit=True)
    m = jobs.Manager(fake_device=True)
    j = m.run_now(jobs.Job("send", "Send", {"folder": str(folder)}))
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    assert any(line.endswith("file names left alone") for line in j.log), j.log
    t = ID3(folder / "01 Squats.mp3")  # the cleaned tags written back, its way
    assert str(t["TIT2"]) == "BP137_01 Squats (Explicit)" and str(t["TRCK"]) == "1" and "TIT3" in t
    assert not (folder / "01 Squats EXPLICIT.mp3").exists()
    titles = [s["title"] for s in m.snapshot["songs"] if s["album"] == "EXAMPLE Release 1"]
    assert titles == ["BP137_01 Squats (Explicit)"]
    assert [s["explicit"] for s in m.snapshot["songs"] if s["album"] == "EXAMPLE Release 1"] == [True]


def test_keep_explicit_marks_its_songs_its_way(example, places):
    from pomona.core import tagwriteback
    from pomona.plugins.explicit_content.explicit import mark, record, service

    music, _ = places
    f = lm_song(music / "own" / "EXAMPLE Release 1", "01 Squats.mp3", "BP137_01 Squats", "01")
    rec = record.new(tagwriteback.audio_sha(f.read_bytes()), f)
    rec["state"], rec["kept"] = "kept", {"by": "human", "at": 1.0, "was": "review", "marked": None, "job": None}
    service.store().save(rec)
    out = mark.mark_track(service.store(), rec, config.REPORTS / "tag_backups" / "x")
    assert out == {"file": str(f), "changed": True}  # its file name left alone
    t = ID3(f)
    assert str(t["TIT2"]) == "BP137_01 Squats (Explicit)" and str(t["TXXX:ITUNESADVISORY"]) == "1"
    assert str(t["TIT3"]) == "Squats 128 BPM"  # every other frame as it was
