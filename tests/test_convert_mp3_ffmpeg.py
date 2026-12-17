"""Convert to MP3 through the app: a drop claimed and planned, Go, the job, and the sends it queues for the iPod the
drop was for (a stand-in for ffmpeg); then the same with the real ffmpeg on tiny songs made here (a WAV from the wave
module, made into FLAC, ALAC, AAC and Opus by ffmpeg), skipped where ffmpeg isn't installed."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from helpers_convert import FakeFfmpeg, mp3_bytes, wav
from helpers_plugins import wait
from pomona import config, programs, server
from pomona.core import mp3encode as encode
from pomona.core import mp3info
from pomona.devices import store
from pomona.plugins.base import DropItem
from pomona.plugins.convert_mp3 import carry
from sim.media import jpeg

pytestmark = pytest.mark.explicit_off  # Pomona's own Explicit content plugin stays off: only this one is on

FFMPEG = programs.ffmpeg()
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg isn't installed here")


@pytest.fixture
def on(places):
    """The plugin switched on, with the incoming folder (music/new) set, and drops waiting for Go (its setting off), so
    a test can look at the plan before it runs."""
    music, _downloads = places
    config.save_settings({"file_from": str(music / "new"), "plugins": {"convert": {"enabled": True, "drop_go": False}}})
    return music / "new"


def _album(folder: Path) -> Path:
    from mutagen.id3 import TALB, TIT2, TPE1, TPE2, TRCK

    for n, title in ((1, "First Song"), (2, "Second Song")):
        frames = [
            TIT2(encoding=3, text=title),
            TPE1(encoding=3, text="Example Artist"),
            TALB(encoding=3, text=folder.name),
        ]
        frames += [TPE2(encoding=3, text="Example Artist"), TRCK(encoding=3, text=str(n))]
        wav(folder / f"0{n} {title}.wav", frames=frames)
    (folder / "cover.jpg").write_bytes(jpeg((60, 60)))
    return folder


def test_a_drop_is_planned_waits_for_go_converts_and_sends_to_the_ipod_it_was_for(places, on, monkeypatch):
    downloads = places[1]
    monkeypatch.setattr(encode, "find", FakeFfmpeg)
    album = _album(downloads / "Album One")
    mp3s = downloads / "Album Two"
    (mp3s).mkdir()
    (mp3s / "01 A.mp3").write_bytes(mp3_bytes(1.0))
    app = server.App(fake=True, watch=False)
    out = app.drop({"paths": [str(album), str(mp3s)]})  # for the iPod shown: the simulated one
    assert [c["plugin"] for c in out["claimed"]] == ["convert"] and out["claimed"][0]["path"] == str(album)
    assert [j["kind"] for j in out["jobs"]] == ["send"]  # the MP3 album went on to the normal import
    plan = out["claimed"][0]["proposal"]
    assert plan["state"] == "waiting" and plan["title"] == "Convert 2 songs of Album One to 320 kbps MP3"
    assert [s["action"] for s in plan["steps"]] == ["convert", "move", "send"] and plan["ipod"] == store.FAKE
    prop = app.plugins.go("convert", plan["id"])
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.kind == "convert.convert" and job.state == "done" and job.verdict == "PASS", job.log
    assert job.title == "Convert to MP3: Convert 2 songs of Album One to 320 kbps MP3" and job.tracks == 2
    dest = on / "Album One"
    assert sorted(p.name for p in dest.glob("*.mp3")) == ["01 First Song.mp3", "02 Second Song.mp3"]
    assert (downloads / "_to_delete" / "Album One" / "cover.jpg").is_file() and not album.exists()
    send = wait(app.jobs.get_job(job.result["albums"][0]["send"]))
    assert send.kind == "send" and send.udid == store.FAKE and send.params["plugin"] == "convert"
    assert send.params["folder"] == str(dest) and send.params["auto"] is True
    app.plugins.refresh("convert")
    after = app.plugins.store("convert").get(plan["id"])
    assert after.state == "done", (after.note, send.state, send.error, send.log[-5:])
    assert [j["kind"] for j in after.jobs] == ["convert.convert", "send"]


def test_a_drop_goes_straight_through_unless_its_setting_says_wait(places, monkeypatch):
    music, downloads = places
    monkeypatch.setattr(encode, "find", FakeFfmpeg)
    config.save_settings({"file_from": str(music / "new"), "plugins": {"convert": {"enabled": True}}})  # as it ships
    album = _album(downloads / "Album One")
    app = server.App(fake=True, watch=False)
    plan = app.plugins.claim([DropItem(str(album), "folder")], store.FAKE)[0][0]["proposal"]
    assert plan["state"] == "approved" and plan["by"] == "drop"
    job = wait(app.jobs.get_job(plan["jobs"][0]["id"]))
    assert job.state == "done", job.log
    wait(app.jobs.get_job(job.result["albums"][0]["send"]))


def test_off_it_claims_nothing(places, monkeypatch):
    music, downloads = places
    config.save_settings({"file_from": str(music / "new")})
    album = _album(downloads / "Album One")
    app = server.App(fake=True, watch=False)
    out = app.drop({"paths": [str(album)]})
    assert out["claimed"] == [] and out["skipped"][0]["why"] == "no songs in it, or in album folders under it"


# ---- with the real ffmpeg -----------------------------------------------------------------------------------------
def _ffmpeg(src: Path, out: Path, *args: str) -> Path:
    subprocess.run([str(FFMPEG), "-nostdin", "-v", "error", "-y", "-i", str(src), *args, str(out)], check=True)
    return out


def _flac(src: Path, out: Path, n: int, title: str, cover: bytes | None = None, *args: str) -> Path:
    from mutagen.flac import FLAC, Picture

    _ffmpeg(src, out, *args, "-c:a", "flac")
    f = FLAC(str(out))
    f.update({"TITLE": title, "ARTIST": "Example Artist", "ALBUM": "Album One", "ALBUMARTIST": "Example Artist"})
    f.update({"TRACKNUMBER": str(n), "TRACKTOTAL": "2", "DATE": "2024", "GENRE": "Pop", "ITUNESADVISORY": "1"})
    if cover:
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/png", cover
        f.add_picture(pic)
    f.save()
    return out


def _m4a(src: Path, out: Path, codec: str, title: str, album: str) -> Path:
    from mutagen.mp4 import MP4, MP4Cover

    _ffmpeg(src, out, "-c:a", codec)
    f = MP4(str(out))
    f.update({"\xa9nam": [title], "\xa9ART": ["Example Artist"], "\xa9alb": [album], "trkn": [(1, 1)]})
    f["aART"] = ["Example Artist"]
    f["rtng"] = [1]
    f["covr"] = [MP4Cover(jpeg((20, 20)), MP4Cover.FORMAT_JPEG)]
    f.save()
    return out


@needs_ffmpeg
def test_real_ffmpeg_converts_each_format_and_the_mp3s_carry_their_tags_and_covers(places, on, tmp_path):
    from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2
    from mutagen.oggopus import OggOpus
    from PIL import Image

    downloads = places[1]
    tone = wav(tmp_path / "tone.wav", seconds=1.5)
    png = tmp_path / "front.png"
    Image.new("RGB", (16, 16), (10, 120, 200)).save(png)
    box = downloads / "Box Set"
    one, two, three = box / "Album One", box / "Album Two", box / "Album Three"
    for d in (one, two, three):
        d.mkdir(parents=True)
    _flac(tone, one / "01 First Song.flac", 1, "First Song", png.read_bytes())
    _flac(tone, one / "02 Hi Res.flac", 2, "Hi Res", None, "-ar", "96000", "-sample_fmt", "s32")
    (one / "folder.jpg").write_bytes(jpeg((30, 30)))
    _m4a(tone, two / "01 Third Song.m4a", "aac", "Third Song", "Album Two")
    opus = OggOpus(str(_ffmpeg(tone, two / "02 Fourth Song.opus", "-c:a", "libopus")))
    opus.update({"TITLE": "Fourth Song", "ARTIST": "Example Artist", "ALBUM": "Album Two", "TRACKNUMBER": "2"})
    opus["ALBUMARTIST"] = "Example Artist"
    opus.save()
    fifth = two / "03 Fifth Song.mp3"
    fifth.write_bytes(mp3_bytes(1.0))
    ID3().save(str(fifth))  # an empty tag first, then the frames
    tag = ID3(str(fifth))
    tag.add(TIT2(encoding=3, text="Fifth Song"))
    tag.add(TPE1(encoding=3, text="Example Artist"))
    tag.add(TALB(encoding=3, text="Album Two"))
    tag.add(TPE2(encoding=3, text="Example Artist"))
    tag.save(str(fifth), v2_version=3)
    _m4a(tone, three / "01 Lossless.m4a", "alac", "Lossless", "Album Three")

    app = server.App(fake=True, watch=False)
    plan = app.plugins.claim([DropItem(str(box), "folder")], store.FAKE)[0][0]["proposal"]
    assert plan["title"] == "Convert 5 songs of Box Set to 320 kbps MP3"
    texts = [s["text"] for s in plan["steps"]]
    assert texts[0].startswith("AAC and Opus are lossy formats: 320 kbps MP3 keeps everything these songs have")
    assert texts[1].startswith("Album One: 2 songs (FLAC) to 320 kbps MP3")
    assert texts[3].startswith("Album Three: 1 song (ALAC) to 320 kbps MP3")  # an .m4a's header says ALAC
    assert texts[5].startswith("Album Two: 2 songs (AAC and Opus) to 320 kbps MP3")
    prop = app.plugins.go("convert", plan["id"])
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]), timeout=120)
    assert job.state == "done" and job.verdict == "PASS", job.log

    rates = {}
    for f in sorted(on.rglob("*.mp3")):
        info = mp3info.analyse(f)
        assert info["bit_rate"] == 320 and not info["vbr_header"], f.name
        assert abs(info["total_time_ms"] / 1000 - (1.0 if f.name.startswith("03 Fifth") else 1.5)) < 0.2, f.name
        rates[f.name] = info["sample_rate"]
    assert rates == {
        "01 First Song.mp3": 44100,
        "02 Hi Res.mp3": 48000,  # 96 kHz made 48
        "01 Third Song.mp3": 44100,
        "02 Fourth Song.mp3": 48000,  # Opus decodes at 48 kHz
        "03 Fifth Song.mp3": 44100,  # copied as it was
        "01 Lossless.mp3": 44100,
    }
    first = carry.read_back(on / "Album One" / "01 First Song.mp3")
    assert (first.title, first.artist, first.album_artist, first.track, first.year, first.genre, first.advisory) == (
        "First Song",
        "Example Artist",
        "Example Artist",
        "1/2",
        "2024",
        "Pop",
        "1",
    )
    assert first.cover is not None and first.cover.data == png.read_bytes() and first.cover.mime == "image/png"
    hires = carry.read_back(on / "Album One" / "02 Hi Res.mp3")
    assert (
        hires.cover is not None
        and hires.cover.data == (downloads / "Box Set" / "_to_delete" / "Album One" / "folder.jpg").read_bytes()
    )
    aac = carry.read_back(on / "Album Two" / "01 Third Song.mp3")
    assert (aac.title, aac.track, aac.advisory, aac.cover.mime) == ("Third Song", "1/1", "1", "image/jpeg")
    assert (on / "Album Two" / "03 Fifth Song.mp3").read_bytes() == (
        box / "_to_delete" / "Album Two" / fifth.name
    ).read_bytes()
    assert sorted(p.name for p in (box / "_to_delete").iterdir()) == ["Album One", "Album Three", "Album Two"]
    sends = [app.jobs.get_job(a["send"]) for a in job.result["albums"]]
    assert [s.params["folder"] for s in sends] == [str(on / n) for n in ("Album One", "Album Three", "Album Two")]
    for s in sends:
        wait(s, timeout=60)
        assert s.state == "done", (s.error, s.log[-5:])
