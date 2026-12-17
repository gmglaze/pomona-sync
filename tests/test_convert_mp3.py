"""Convert to MP3 (pomona/plugins/convert_mp3): what a drop it claims and doesn't, the plan's text, the tags and cover
it carries over from each format, the check of each MP3, the folders (the temporary one, the name it takes, the
originals moved to _to_delete), and its job against a stand-in for ffmpeg: Cancel, a song that fails, ffmpeg
missing, and the send. tests/test_convert_mp3_ffmpeg.py runs it through the app, and with the real ffmpeg."""

from __future__ import annotations

import base64
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TXXX, USLT

from helpers_convert import Ctx, FakeFfmpeg, Host, mp3_bytes, wav
from pomona import config
from pomona.core import fsutil
from pomona.core import mp3encode as encode
from pomona.jobs import mp3tools
from pomona.plugins.base import Drop, DropItem
from pomona.plugins.convert_mp3 import ConvertMp3, albums, carry, folders, formats, job, plan, source, verify
from pomona.plugins.runtime import Cancelled
from sim.media import jpeg

PNG = b"\x89PNG\r\n\x1a\n" + b"a small picture"


@pytest.fixture
def new(places):
    """The incoming folder (music/new) set in Settings: where the MP3s go."""
    music, _downloads = places
    config.save_settings({"file_from": str(music / "new")})
    return music / "new"


def song_frames(title, n, cover=None):
    out = [
        TIT2(encoding=3, text=title),
        TPE1(encoding=3, text="Example Artist"),
        TALB(encoding=3, text="Album One"),
        TPE2(encoding=3, text="Example Artist"),
        TRCK(encoding=3, text=f"{n}/2"),
        TPOS(encoding=3, text="1/1"),
        TDRC(encoding=3, text="2021"),
        TCON(encoding=3, text="Pop"),
        USLT(encoding=3, lang="eng", desc="", text="la la la"),
        TXXX(encoding=3, desc="ITUNESADVISORY", text="1"),
    ]
    if cover:
        out.append(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=cover))
    return out


@pytest.fixture
def album(places):
    """downloads/Album One: two tagged WAV songs, a cover image, a log and a cue sheet."""
    downloads = places[1]
    a = downloads / "Album One"
    wav(a / "01 First Song.wav", frames=song_frames("First Song", 1))
    wav(a / "02 Second Song.wav", frames=song_frames("Second Song", 2))
    (a / "folder.jpg").write_bytes(jpeg((40, 40)))
    (a / "rip.log").write_text("ripped", encoding="utf-8")
    (a / "Album One.cue").write_text("FILE x", encoding="utf-8")
    return a


def _touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---- formats ------------------------------------------------------------------------------------------------------
def test_the_formats_it_takes_and_which_are_lossy(tmp_path):
    assert formats.converted("01 Song.FLAC") and formats.converted("x.opus") and formats.converted("x.aiff")
    assert not formats.converted("01 Song.mp3") and not formats.converted("._01 Song.flac")
    assert not formats.converted("cover.jpg") and not formats.converted("x.cue")
    assert formats.is_mp3("01 Song.MP3") and not formats.is_mp3("._01 Song.mp3")
    assert formats.of(tmp_path / "x.flac") == formats.FLAC and formats.of(tmp_path / "x.txt") is None
    assert [formats.of(tmp_path / f"x{e}").lossy for e in (".wav", ".aif", ".aac", ".ogg", ".opus")] == [
        False,
        False,
        True,
        True,
        True,
    ]


def test_an_ambiguous_ending_is_read_from_the_files_header(tmp_path):
    assert formats.of(_touch(tmp_path / "a.oga", b"OggS\x00\x02" + b"\x00" * 22 + b"\x7fFLAC")) == formats.FLAC
    assert formats.of(_touch(tmp_path / "b.oga", b"OggS" + b"\x00" * 24 + b"OpusHead")) == formats.OPUS
    assert formats.of(_touch(tmp_path / "c.oga", b"OggS" + b"\x00" * 24 + b"\x01vorbis")) == formats.VORBIS
    # a header that can't be read is the lossy one, so a plan never claims more than a song has
    assert formats.of(_touch(tmp_path / "d.m4a", b"not an mp4")) == formats.AAC
    assert formats.of(_touch(tmp_path / "e.wma", b"not asf")) == formats.WMA
    assert formats.of(tmp_path / "missing.oga") == formats.VORBIS


# ---- what it claims -----------------------------------------------------------------------------------------------
def test_a_folder_of_other_formats_is_claimed_and_mp3s_alone_never_are(places, new):
    downloads = places[1]
    flac = downloads / "Album One"
    _touch(flac / "01 A.flac")
    _touch(flac / "02 B.flac")
    mp3s = downloads / "Album Two"
    _touch(mp3s / "01 A.mp3")
    empty = downloads / "Nothing"
    empty.mkdir()
    loose = _touch(downloads / "Loose.flac")
    items = (
        DropItem(str(flac), "folder"),
        DropItem(str(mp3s), "folder"),
        DropItem(str(empty), "folder"),
        DropItem(str(loose), "other"),
    )
    got = ConvertMp3().claim(Host({"folder": ""}), Drop(items, "TEST-IPOD"))
    assert [item.path for item, _ in got] == [str(flac)]
    prop = got[0][1]
    assert (
        prop is not None
        and prop.kind == "convert"
        and prop.params
        == {
            "folder": str(flac),
            "albums": [str(flac)],
            "songs": 2,
        }
    )


def test_a_mixed_folder_converts_the_others_and_copies_its_mp3s(places):
    downloads = places[1]
    a = downloads / "Mixed"
    for n in ("01 A.flac", "02 B.mp3", "03 C.m4a", "._04 D.flac", "cover.jpg"):
        _touch(a / n)
    (a / "Scans").mkdir()
    _touch(a / "Bonus" / "01 Live.flac")
    _touch(a / "Bonus" / "02 Live.mp3")
    [got] = albums.find(a)
    assert got.convert == ("01 A.flac", "03 C.m4a") and got.mp3s == ("02 B.mp3",)
    assert got.formats == ("FLAC", "AAC") and got.lossy == ("AAC",)
    assert got.nested == (("Bonus", 2),) and got.clashes == () and got.songs == 3


def test_a_folder_of_album_folders_is_each_of_them_as_a_drop_finds_them(places):
    downloads = places[1]
    box = downloads / "Box Set"
    _touch(box / "CD1" / "01 A.flac")
    _touch(box / "CD2" / "01 B.wav")
    _touch(box / "Extras" / "Live" / "01 C.mp3")  # two levels down
    _touch(box / "_to_delete" / "Old" / "01 D.flac")  # Pomona's own: never an album
    _touch(box / "Artwork" / "front.jpg")
    found = albums.find(box)
    assert [a.folder for a in found] == [box / "CD1", box / "CD2", box / "Extras" / "Live"]
    assert albums.to_convert(found) and not albums.to_convert(found[2:])


def test_two_songs_that_would_take_one_name_are_found(places):
    downloads = places[1]
    a = downloads / "Twice"
    for n in ("01 Song.flac", "01 song.mp3", "02 Other.flac", "02 Other.wav"):
        _touch(a / n)
    assert albums.look(a).clashes == (
        "01 song.mp3 and 01 Song.flac would both be 01 Song.mp3",
        "02 Other.flac and 02 Other.wav would both be 02 Other.mp3",
    )


# ---- the plan -----------------------------------------------------------------------------------------------------
def test_the_plan_for_one_album(places, new):
    downloads = places[1]
    a = downloads / "Album One"
    for n in ("01 A.flac", "02 B.flac", "03 C.mp3"):
        _touch(a / n)
    prop = plan.proposal(a, albums.find(a), plan.destination({}), "Test iPod")
    assert prop.title == "Convert 2 songs of Album One to 320 kbps MP3"
    assert prop.summary == (
        f"FLAC to 320 kbps MP3, into {new / 'Album One'}. The originals move to _to_delete once the MP3s are checked; "
        "then it is sent to Test iPod."
    )
    assert [(s.action, s.src, s.dest) for s in prop.steps] == [
        ("convert", str(a), str(new / "Album One")),
        ("move", str(a), str(downloads / "_to_delete" / "Album One")),
        ("send", "", ""),
    ]
    assert prop.steps[0].text == (
        "Album One: 2 songs (FLAC) to 320 kbps MP3, tags and cover carried over; 1 song already MP3, copied as it is"
    )
    assert "nothing is deleted" in prop.steps[1].text
    assert prop.steps[2].text.startswith("Send Album One to Test iPod: Pomona's import cleans the tags")
    assert prop.key == f"convert|{a}" and not prop.owner_only


@pytest.mark.parametrize(
    ("names", "said"),
    [
        (
            ["01 A.m4a"],
            "AAC is a lossy format: 320 kbps MP3 keeps everything these songs have, but can't bring back what AAC "
            "already lost.",
        ),
        (
            ["01 A.wma", "02 B.opus", "03 C.flac"],
            "WMA and Opus are lossy formats: 320 kbps MP3 keeps everything these songs have, but can't bring back "
            "what those formats already lost.",
        ),
    ],
)
def test_a_lossy_source_is_said_plainly(places, new, names, said):
    downloads = places[1]
    a = downloads / "Lossy"
    for n in names:
        _touch(a / n)
    prop = plan.proposal(a, albums.find(a), new, "Test iPod")
    assert prop.steps[0] == plan.Step("note", said)
    assert not any(s.action == "note" for s in plan.proposal(a, [albums.look(a)], new, "x").steps[1:])


def test_the_plan_says_what_would_stop_it(places):
    music, downloads = places
    a = downloads / "Album One"
    for n in ("01 A.flac", "01 A.wav"):
        _touch(a / n)
    _touch(a / "MP3" / "01 A.mp3")
    prop = plan.proposal(a, albums.find(a), None, "Test iPod")  # no MP3 folder set
    assert [s.action for s in prop.steps] == ["note", "note", "convert", "move", "send"]
    assert prop.steps[0].text == plan.NO_FOLDER and prop.steps[2].dest == ""
    assert prop.steps[1].text == (
        "Album One: 01 A.flac and 01 A.wav would both be 01 A.mp3: keep one of them; MP3 in it holds 1 song: they go "
        "to _to_delete with it, not converted."
    )
    assert "into the MP3 folder" in prop.summary
    _touch(music / "01 X.flac")  # songs directly in a music folder: that folder can't move whole
    assert plan.problems(albums.look(music), music / "new") == [
        "it can't go to _to_delete whole (music is one of your music folders): put its songs in a folder of their "
        "own and drop that"
    ]


def test_a_folder_of_albums_plans_each_and_sends_its_mp3_albums_as_they_are(places, new, monkeypatch):
    downloads = places[1]
    box = downloads / "Box Set"
    _touch(box / "CD1" / "01 A.flac")
    _touch(box / "CD2" / "01 B.flac")
    _touch(box / "Bonus" / "01 C.mp3")
    (new / "CD1").mkdir()  # taken: CD1's MP3s take "CD1 (2)"
    prop = plan.proposal(box, albums.find(box), new, "Test iPod")
    assert prop.title == "Convert 2 songs of Box Set to 320 kbps MP3"
    assert [(s.action, s.dest) for s in prop.steps] == [
        ("convert", str(new / "CD1 (2)")),
        ("move", str(box / "_to_delete" / "CD1")),
        ("convert", str(new / "CD2")),
        ("move", str(box / "_to_delete" / "CD2")),
        ("send", ""),
        ("send", ""),
    ]
    assert prop.steps[4].text == "Bonus has MP3s only: sent as it is" and prop.steps[4].src == str(box / "Bonus")
    assert prop.steps[5].text.startswith("Send each album to Test iPod once its MP3s are in place")
    assert prop.params["albums"] == [str(box / "CD1"), str(box / "CD2"), str(box / "Bonus")]
    assert f"into {new}." in prop.summary and "each album is sent" in prop.summary
    monkeypatch.setattr(albums, "MAX_ALBUMS", 1)
    monkeypatch.setattr(plan, "MAX_ALBUMS", 1)
    small = plan.proposal(box, albums.find(box), new, "Test iPod")
    assert small.params["albums"] == [str(box / "CD1")]
    assert small.steps[-2].text == "2 more album folders in it are left as they are: drop them after these."


def test_an_album_in_the_mp3_folder_keeps_its_name(places, new):
    a = new / "Album One"  # dropped from the incoming folder itself: it moves out of the way first
    _touch(a / "01 A.flac")
    assert folders.planned(new, a) == a
    prop = plan.proposal(a, albums.find(a), new, "Test iPod")
    assert prop.steps[0].dest == str(a) and prop.steps[1].dest == str(new / "_to_delete" / "Album One")


def test_the_destination_is_the_plugins_folder_else_the_incoming_folder(places, new):
    music, _downloads = places
    assert plan.destination({"folder": ""}) == new
    assert plan.destination({"folder": str(music / "own")}) == music / "own"
    assert plan.destination({"folder": str(music / "gone")}) == new
    config.save_settings({"file_from": ""})
    assert plan.destination({}) is None
    assert ConvertMp3.settings[0].check(str(music / "own")) == str(music / "own")
    with pytest.raises(ValueError, match="inside one of the music folders"):
        ConvertMp3.settings[0].check(str(places[1]))


def test_texts_read_plainly():
    assert plan.songs(1) == "1 song" and plan.songs(3) == "3 songs"
    assert plan.listed(["FLAC"]) == "FLAC" and plan.listed(["FLAC", "WAV", "FLAC", "AAC"]) == "FLAC, WAV and AAC"
    assert plan.listed([]) == "" and len(plan.cut("x" * 400)) == 300 and plan.cut("short") == "short"


# ---- tags and covers ----------------------------------------------------------------------------------------------
def test_vorbis_comments_carry_over():
    got = source.from_vorbis(
        {
            "title": ["First Song"],
            "artist": ["Example Artist", "Guest Artist"],
            "album": ["Album One"],
            "album artist": ["Example Artist"],
            "tracknumber": ["3"],
            "totaltracks": ["12"],
            "discnumber": ["1/2"],
            "disctotal": ["2"],
            "date": ["2019-05-03"],
            "genre": ["Pop"],
            "composer": ["A Writer"],
            "unsyncedlyrics": ["la la"],
            "itunesadvisory": ["1"],
        },
        [(4, source.Picture(b"back", "image/jpeg")), (3, source.Picture(b"front", "image/png"))],
    )
    assert got == source.Carried(
        title="First Song",
        artist="Example Artist; Guest Artist",
        album="Album One",
        album_artist="Example Artist",
        track="3/12",
        disc="1/2",
        year="2019-05-03",
        genre="Pop",
        composer="A Writer",
        lyrics="la la",
        advisory="1",
        cover=source.Picture(b"front", "image/png"),
    )
    plain = source.from_vorbis({"tracknumber": ["7"], "itunesadvisory": ["0"]}, [(0, source.Picture(b"p", "x"))])
    assert (plain.track, plain.advisory, plain.cover) == ("7", "", source.Picture(b"p", "x"))
    assert source.from_vorbis({}) == source.Carried()


def test_mp4_atoms_carry_over():
    from mutagen.mp4 import MP4Cover, MP4FreeForm

    tags = {
        "\xa9nam": ["First Song"],
        "\xa9ART": ["Example Artist"],
        "\xa9alb": ["Album One"],
        "aART": ["Example Artist"],
        "trkn": [(3, 12)],
        "disk": [(1, 0)],
        "\xa9day": ["2019"],
        "\xa9gen": ["Pop"],
        "\xa9wrt": ["A Writer"],
        "\xa9lyr": ["la la"],
        "rtng": [4],
        "covr": [MP4Cover(PNG, MP4Cover.FORMAT_PNG)],
    }
    got = source.from_mp4(tags)
    assert (got.title, got.track, got.disc, got.year, got.advisory) == ("First Song", "3/12", "1", "2019", "1")
    assert got.cover == source.Picture(PNG, "image/png")
    assert source.from_mp4({"rtng": [2]}).advisory == "2" and source.from_mp4({"rtng": [0]}).advisory == ""
    free = {"----:com.apple.iTunes:ITUNESADVISORY": [MP4FreeForm(b"2")], "rtng": [1], "trkn": [(0, 0)]}
    assert (source.from_mp4(free).advisory, source.from_mp4(free).track) == ("2", "")
    assert source.from_mp4({"covr": [MP4Cover(b"GIF89a", MP4Cover.FORMAT_JPEG)]}).cover is None


def _wm_picture(kind: int, mime: str, data: bytes) -> bytes:
    text = (mime.encode("utf-16-le") + b"\x00\x00") + ("a cover".encode("utf-16-le") + b"\x00\x00")
    return bytes([kind]) + struct.pack("<I", len(data)) + text + data


def test_asf_attributes_carry_over():
    from mutagen.asf import ASFByteArrayAttribute, ASFDWordAttribute, ASFUnicodeAttribute

    tags = {
        "Title": [ASFUnicodeAttribute("First Song")],
        "Author": [ASFUnicodeAttribute("Example Artist")],
        "WM/AlbumTitle": [ASFUnicodeAttribute("Album One")],
        "WM/AlbumArtist": [ASFUnicodeAttribute("Example Artist")],
        "WM/TrackNumber": [ASFDWordAttribute(3)],
        "WM/PartOfSet": [ASFUnicodeAttribute("1/1")],
        "WM/Year": [ASFUnicodeAttribute("2019")],
        "WM/Genre": [ASFUnicodeAttribute("Pop")],
        "WM/Picture": [
            ASFByteArrayAttribute(_wm_picture(4, "image/jpeg", b"\xff\xd8back")),
            ASFByteArrayAttribute(_wm_picture(3, "image/png", PNG)),
        ],
    }
    got = source.from_asf(tags)
    assert (got.title, got.artist, got.album, got.track, got.disc) == (
        "First Song",
        "Example Artist",
        "Album One",
        "3",
        "1/1",
    )
    assert got.cover == source.Picture(PNG, "image/png")
    assert source.from_asf({"WM/Track": [ASFDWordAttribute(2)]}).track == "3"  # the old one counts from 0
    broken = {"WM/Picture": [ASFByteArrayAttribute(b"\x03\x05\x00\x00\x00i\x00")]}  # its text never ends
    assert source.from_asf(broken).cover is None
    assert source.from_asf({"WM/Picture": [ASFByteArrayAttribute(b"")]}).cover is None


def test_an_ogg_songs_picture_is_read_from_its_comments():
    from mutagen.flac import Picture

    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", b"\xff\xd8front"
    b64 = base64.b64encode(pic.write()).decode("ascii")
    got = source._ogg_pictures({"metadata_block_picture": [b64, "not base64 at all!"]})
    assert got == [(3, source.Picture(b"\xff\xd8front", "image/jpeg"))]


def test_a_wavs_id3_tags_are_read_and_written_into_the_mp3_and_read_back(tmp_path):
    cover = jpeg((30, 30))
    song = source.read(wav(tmp_path / "01 First Song.wav", frames=song_frames("First Song", 1, cover)))
    assert (song.rate, song.channels, song.estimated) == (44100, 2, False) and abs(song.length - 1.5) < 0.01
    want = source.Carried(
        title="First Song",
        artist="Example Artist",
        album="Album One",
        album_artist="Example Artist",
        track="1/2",
        disc="1/1",
        year="2021",
        genre="Pop",
        lyrics="la la la",
        advisory="1",
        cover=source.Picture(cover, "image/jpeg"),
    )
    assert song.tags == want
    mp3 = tmp_path / "out.mp3"
    mp3.write_bytes(mp3_bytes(1.5))
    carry.write(mp3, want)
    assert ID3(str(mp3)).version == (2, 3, 0)
    assert carry.read_back(mp3) == want and carry.differences(want, carry.read_back(mp3)) == []
    assert mp3.read_bytes()[-128:-125] != b"TAG"  # no ID3v1
    assert carry.differences(want, source.Carried(title="First Song")) == [
        "artist",
        "album",
        "album artist",
        "track",
        "disc",
        "lyrics",
        "advisory",
        "cover",
    ]


def test_a_song_without_a_cover_takes_the_folders_image_and_the_front_one_wins(tmp_path):
    from mutagen.id3 import ID3 as Tag

    t = Tag()
    t.add(APIC(encoding=0, mime="image/jpeg", type=0, desc="other", data=b"\xff\xd8other"))
    t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=b"\xff\xd8front"))
    assert source.from_id3(t).cover == source.Picture(b"\xff\xd8front", "image/jpeg")
    art = source.Picture(b"\xff\xd8folder", "image/jpeg")
    assert source.with_cover(source.Carried(), art).cover == art
    assert source.with_cover(source.from_id3(t), art).cover.data == b"\xff\xd8front"
    assert source.picture_of(_touch(tmp_path / "a.png", PNG)) == source.Picture(PNG, "image/png")
    assert source.picture_of(_touch(tmp_path / "a.jpg", b"GIF89a")) is None


def test_a_file_that_isnt_a_song_is_refused_plainly(tmp_path):
    with pytest.raises(ValueError, match="isn't in a format Pomona can read"):
        source.read(_touch(tmp_path / "x.song", b"plain text"))
    with pytest.raises(ValueError, match=r"^x\.flac can't be read as a song \(FLACNoHeaderError"):
        source.read(_touch(tmp_path / "x.flac", b"plain text"))
    with pytest.raises(ValueError, match="can't be read as a song"):
        source.read(_touch(tmp_path / "y.wav", b"RIFF\x10\x00\x00\x00WAVEjunk"))
    with pytest.raises(ValueError, match=r"can't be read as a song|isn't in a format"):
        source.read(tmp_path / "missing.flac")


# ---- the encoder --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("rate", "out"),
    [
        *((r, r) for r in (44100, 48000, 0)),
        *((r, 44100) for r in (88200, 176400, 32000, 22050)),
        *((r, 48000) for r in (96000, 192000, 64000)),
    ],
)
def test_the_mp3s_sample_rate(rate, out):
    assert encode.rate_for(rate) == out


def test_the_ffmpeg_command(tmp_path):
    src, out = tmp_path / "01 A.flac", tmp_path / "01 A.mp3"
    cmd = encode.command("ffmpeg", src, out, 44100, 2)
    assert cmd[:7] == ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", str(src)]
    assert cmd[cmd.index("-c:a") : cmd.index("-c:a") + 4] == ["-c:a", "libmp3lame", "-b:a", "320k"]
    assert "-ar" not in cmd and "-ac" not in cmd and cmd[-3:] == ["-f", "mp3", str(out)]
    assert cmd[cmd.index("-map_metadata") : cmd.index("-map_metadata") + 2] == ["-map_metadata", "-1"]
    assert cmd[-7:-3] == ["-id3v2_version", "0", "-write_id3v1", "0"]
    hires = encode.command("ffmpeg", src, out, 96000, 6)
    assert hires[hires.index("-ar") + 1] == "48000" and hires[hires.index("-ac") + 1] == "2"


def test_ffmpeg_that_fails_or_takes_too_long_says_why(tmp_path, monkeypatch):
    src = wav(tmp_path / "01 A.wav")
    ff = encode.Ffmpeg(sys.executable)  # a program that refuses these arguments, on every system
    with pytest.raises(ValueError, match=r"^01 A\.wav: ffmpeg couldn't convert it: ."):
        ff.convert(src, tmp_path / "01 A.mp3", 44100, 2)
    seen = {}

    def slow(cmd, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(encode.subprocess, "run", slow)
    with pytest.raises(ValueError, match="took over 30 minutes, so it was stopped"):
        ff.convert(src, tmp_path / "01 A.mp3", 44100, 2)
    assert seen["creationflags"] == encode.NO_WINDOW and seen["stdin"] is subprocess.DEVNULL
    monkeypatch.setattr(encode.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, b"", b""))
    with pytest.raises(ValueError, match="ended with code 0"):  # it said it was done, but no MP3 is there
        ff.convert(src, tmp_path / "none.mp3", 44100, 2)


def test_ffmpeg_is_found_as_pomona_finds_it(monkeypatch):
    from pomona.jobs import album

    monkeypatch.setattr(album, "ffmpeg_path", lambda: None)
    assert mp3tools.find() is None
    monkeypatch.setattr(album, "ffmpeg_path", lambda: "/opt/ffmpeg/ffmpeg")
    assert mp3tools.find().exe == "/opt/ffmpeg/ffmpeg"
    assert "winget install --id Gyan.FFmpeg -e --source winget" in mp3tools.NO_FFMPEG


# ---- the check of each MP3 ----------------------------------------------------------------------------------------
A_TITLE = source.Carried(title="A")


def _checked(tmp_path, data, rate=44100, length=1.5, estimated=False, tags=A_TITLE):
    mp3 = _touch(tmp_path / "out.mp3", data)
    carry.write(mp3, tags)
    song = source.Song(tmp_path / "01 A.flac", length, rate, 2, estimated, tags)
    verify.check(mp3, song, tags)


def test_a_whole_mp3_passes_its_check(tmp_path):
    _checked(tmp_path, mp3_bytes(1.5))
    _checked(tmp_path, mp3_bytes(1.5, 48000), rate=96000)  # resampled to 48 kHz
    _checked(tmp_path, mp3_bytes(1.5, 48000), rate=0)  # Opus: the rate ffmpeg chose
    _checked(tmp_path, mp3_bytes(20.0), length=19.2, estimated=True)  # a raw AAC's length is an estimate


@pytest.mark.parametrize(
    ("data", "rate", "length", "why"),
    [
        (mp3_bytes(0.7), 44100, 1.5, r"01 A\.flac: its MP3 is 0\.7 s long, the song 1\.5 s"),
        (mp3_bytes(1.5, kbps=128), 44100, 1.5, "isn't a constant 320 kbps"),
        (mp3_bytes(1.5, 48000), 44100, 1.5, "is at 48000 Hz, not 44100 Hz"),
        (mp3_bytes(1.5, 32000), 0, 1.5, "is at 32000 Hz, not 44100 or 48000 Hz"),
        (b"\x00" * 4000, 44100, 1.5, "its MP3 can't be read back"),
    ],
)
def test_a_wrong_mp3_fails_its_check(tmp_path, data, rate, length, why):
    with pytest.raises(ValueError, match=why):
        _checked(tmp_path, data, rate=rate, length=length)


def test_tags_that_dont_read_back_fail_the_check(tmp_path, monkeypatch):
    tags = source.Carried(title="A", cover=source.Picture(b"\xff\xd8x", "image/jpeg"))
    monkeypatch.setattr(carry, "read_back", lambda mp3: source.Carried(title="B"))
    with pytest.raises(ValueError, match="its MP3's title, cover didn't read back as written"):
        _checked(tmp_path, mp3_bytes(1.5), tags=tags)

    def unreadable(mp3):
        raise ValueError("no tag")

    monkeypatch.setattr(carry, "read_back", unreadable)
    with pytest.raises(ValueError, match="its MP3's tag can't be read back"):
        _checked(tmp_path, mp3_bytes(1.5))


# ---- folders ------------------------------------------------------------------------------------------------------
def test_a_folder_that_would_take_more_than_an_album_isnt_moved(places, monkeypatch, tmp_path):
    music, downloads = places
    assert folders.why_not_movable(downloads / "Album One", music / "new") == ""
    assert "one of your music folders" in folders.why_not_movable(music, music / "new")
    assert "holds the folder the MP3s go to" in folders.why_not_movable(downloads, downloads / "mp3s" / "new")
    assert "top of a drive" in folders.why_not_movable(Path(Path.cwd().anchor), None)
    config.save_settings({"file_from": str(music / "new"), "file_to": str(music / "own")})
    assert folders.why_not_movable(music / "own", None) == "own is your incoming or done folder"
    assert folders.why_not_movable(music / "new", downloads) == "new is your incoming or done folder"
    monkeypatch.setattr(folders.Path, "home", classmethod(lambda cls: tmp_path))
    assert "your user folder or one directly in it" in folders.why_not_movable(tmp_path / "Downloads", None)
    assert "your user folder" in folders.why_not_movable(tmp_path, None)


def test_originals_move_whole_to_to_delete_under_a_free_name(places, album):
    downloads = places[1]
    _touch(downloads / "_to_delete" / "Album One" / "old.flac")  # an earlier one: kept, never merged into
    moved = folders.originals_away(album)
    assert moved == downloads / "_to_delete" / "Album One (2)" and not album.exists()
    assert sorted(p.name for p in moved.iterdir()) == [
        "01 First Song.wav",
        "02 Second Song.wav",
        "Album One.cue",
        "folder.jpg",
        "rip.log",
    ]
    assert (downloads / "_to_delete" / "Album One" / "old.flac").read_bytes() == b"x"
    assert fsutil.to_delete_dir(album) == downloads / "_to_delete" / "Album One"
    assert fsutil.to_delete_dir(album, "inside") == album / "_to_delete"


def test_a_folder_that_cant_move_says_so_and_nothing_moves(album, monkeypatch):
    def locked(a, b):
        raise PermissionError(13, "in use by another program")

    monkeypatch.setattr(fsutil.os, "rename", locked)
    with pytest.raises(ValueError, match=r"Album One couldn't move to _to_delete .*close any program using its files"):
        folders.originals_away(album)
    assert (album / "01 First Song.wav").is_file()


def test_the_temporary_folder_takes_the_albums_name_or_the_next_free_one(new):
    tmp = folders.make_temp(new)
    assert tmp.parent == new and tmp.name.startswith(".pomona-convert-")
    (new / "Album One").mkdir()
    assert folders.into_place(tmp, new, "Album One") == new / "Album One (2)"
    other = folders.make_temp(new)
    _touch(other / "x.mp3")
    folders.drop_temp(other)
    assert not other.exists()
    folders.drop_temp(new / "Album One")  # only ever a folder make_temp made
    assert (new / "Album One").is_dir()
    assert fsutil.free_name(new, "Fresh") == new / "Fresh"


def test_a_free_name_is_never_one_that_is_there(tmp_path, monkeypatch):
    real = os.path.lexists
    monkeypatch.setattr(fsutil.os.path, "lexists", lambda p: True)
    with pytest.raises(ValueError, match="already has Album and 998 more of that name"):
        fsutil.free_name(tmp_path, "Album")
    monkeypatch.setattr(fsutil.os.path, "lexists", real)

    def taken(a, b):
        raise FileExistsError(b)  # another program takes each name just before it

    monkeypatch.setattr(fsutil.os, "rename", taken)
    with pytest.raises(ValueError, match="couldn't find a free folder name for Album in"):
        fsutil.rename_new(tmp_path / "x", tmp_path, "Album")


def test_an_mp3_is_copied_and_compared(tmp_path, monkeypatch):
    src = _touch(tmp_path / "a" / "02 B.mp3", mp3_bytes(1.0))
    (tmp_path / "b").mkdir()
    assert folders.copy_mp3(src, tmp_path / "b").read_bytes() == src.read_bytes()
    monkeypatch.setattr(folders.filecmp, "cmp", lambda a, b, shallow: False)
    with pytest.raises(ValueError, match="its copy doesn't read back as the original"):
        folders.copy_mp3(src, tmp_path / "b")


# ---- the job ------------------------------------------------------------------------------------------------------
def _ctx(a: Path, **kw):
    return Ctx({"folder": str(a), "albums": [str(a)], "songs": 2}, **kw)


def test_go_converts_checks_moves_the_originals_and_sends(places, new, album):
    downloads = places[1]
    ff, ctx = FakeFfmpeg(), _ctx(album)
    got = job.run(ctx, ff)
    dest = new / "Album One"
    moved = downloads / "_to_delete" / "Album One"
    assert got == {
        "albums": [{"folder": str(album), "mp3s": str(dest), "originals": str(moved), "songs": 2, "send": 1}],
        "songs": 2,
    }
    assert sorted(p.name for p in dest.iterdir()) == ["01 First Song.mp3", "02 Second Song.mp3"]
    assert ff.calls == [("01 First Song.wav", 44100, 2), ("02 Second Song.wav", 44100, 2)]
    back = carry.read_back(dest / "01 First Song.mp3")
    assert (back.title, back.track, back.advisory, back.lyrics) == ("First Song", "1/2", "1", "la la la")
    assert back.cover == source.Picture((moved / "folder.jpg").read_bytes(), "image/jpeg")  # the folder's image
    assert not album.exists() and (moved / "rip.log").is_file() and (moved / "Album One.cue").is_file()
    assert ctx.sent == [dest]
    assert ctx.lines == [
        "Album One: converting 1 of 2, 01 First Song.wav",
        "Album One: converting 2 of 2, 02 Second Song.wav",
        f"Album One: 2 songs converted to 320 kbps MP3 and checked, in {dest}",
        f"Album One: the originals are in {moved}",
    ]
    assert not [p for p in new.iterdir() if p.name.startswith(".")]


def test_a_mixed_folders_mp3s_are_copied_as_they_are(new, album):
    mp3 = _touch(album / "03 Third Song.mp3", mp3_bytes(1.0))
    data = mp3.read_bytes()
    ctx = _ctx(album)
    job.run(ctx, FakeFfmpeg())
    dest = new / "Album One"
    assert (dest / "03 Third Song.mp3").read_bytes() == data
    assert ctx.lines[2].endswith(f"checked and 1 song copied, in {dest}")


def test_cancel_between_songs_leaves_the_album_as_it_was(new, album):
    before = sorted(p.name for p in album.iterdir())
    ctx = _ctx(album)
    ctx.cancel_after = 2  # the job's first check, the first song's, then Cancel
    ff = FakeFfmpeg()
    with pytest.raises(Cancelled):
        job.run(ctx, ff)
    assert len(ff.calls) == 1 and sorted(p.name for p in album.iterdir()) == before
    assert list(new.iterdir()) == [] and ctx.sent == []


@pytest.mark.parametrize(
    ("ff", "why"),
    [
        (FakeFfmpeg(fail={"02 Second Song.wav"}), "02 Second Song.wav: ffmpeg couldn't convert it"),
        (FakeFfmpeg(short={"02 Second Song.wav"}), r"02 Second Song\.wav: its MP3 is 0\.\d s long, the song 1\.5 s"),
    ],
)
def test_a_song_that_fails_stops_the_album_before_anything_moves(new, album, ff, why):
    ctx = _ctx(album)
    with pytest.raises(ValueError, match=why):
        job.run(ctx, ff)
    assert (album / "01 First Song.wav").is_file() and list(new.iterdir()) == [] and ctx.sent == []


def test_what_would_stop_it_is_found_before_anything_is_made(places, new, album, monkeypatch):
    ff = FakeFfmpeg()
    _touch(album / "01 First Song.flac")
    with pytest.raises(ValueError, match=r"would both be 01 First Song\.mp3: keep one of them\. Nothing was converted"):
        job.run(_ctx(album), ff)
    (album / "01 First Song.flac").unlink()
    _touch(album / "03 Broken.wav", b"not a wav")
    with pytest.raises(ValueError, match=r"03 Broken\.wav"):
        job.run(_ctx(album), ff)
    (album / "03 Broken.wav").unlink()
    monkeypatch.setattr(job.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    with pytest.raises(ValueError, match=r"^the MP3s need about 0 MB, and .* has 0 MB free\. Nothing was converted"):
        job.run(_ctx(album), ff)
    assert ff.calls == [] and list(new.iterdir()) == []
    config.save_settings({"file_from": ""})
    with pytest.raises(ValueError, match="No folder for the MP3s yet"):
        job.run(_ctx(album), ff)


def test_a_broken_song_in_a_later_album_stops_the_plan_before_the_first_is_converted(places, new):
    downloads = places[1]
    box = downloads / "Box Set"
    wav(box / "CD1" / "01 A.wav")
    _touch(box / "CD2" / "01 Broken.flac", b"not a flac")
    ff, ctx = FakeFfmpeg(), Ctx({"albums": [str(box / "CD1"), str(box / "CD2")]})
    with pytest.raises(ValueError, match=r"^01 Broken\.flac can't be read as a song"):
        job.run(ctx, ff)
    assert ff.calls == [] and (box / "CD1" / "01 A.wav").is_file() and list(new.iterdir()) == []


def test_album_folders_gone_since_the_plan_are_left_out(places, new, album):
    downloads = places[1]
    ctx = Ctx({"albums": [str(downloads / "Gone"), str(album)]})
    job.run(ctx, FakeFfmpeg())
    assert ctx.lines[0] == "Gone isn't there any more: left out" and ctx.sent == [new / "Album One"]
    (downloads / "Empty").mkdir()
    ctx = Ctx({"albums": [str(album), str(downloads / "Empty")]})  # album went to _to_delete with the first Go
    with pytest.raises(ValueError, match="none of the plan's album folders has its songs there any more"):
        job.run(ctx, FakeFfmpeg())
    assert ctx.lines == ["Album One isn't there any more: left out", "Empty has no songs now: left out"]


def test_a_name_taken_in_the_mp3_folder_gets_the_next_free_one_and_its_own_name_is_kept(new, album):
    (new / "Album One").mkdir()
    ctx = _ctx(album)
    job.run(ctx, FakeFfmpeg())
    assert ctx.sent == [new / "Album One (2)"] and list((new / "Album One").iterdir()) == []
    inside = new / "Album Two"  # an album dropped from the incoming folder keeps its name there
    wav(inside / "01 A.wav")
    ctx = _ctx(inside)
    job.run(ctx, FakeFfmpeg())
    assert ctx.sent == [inside] and (inside / "01 A.mp3").is_file()
    assert (new / "_to_delete" / "Album Two" / "01 A.wav").is_file()


def test_a_folder_that_cant_move_stops_before_anything_changes(new, album, monkeypatch):
    real = os.rename

    def rename(a, b):
        if Path(a) == album:
            raise PermissionError(13, "in use")
        return real(a, b)

    monkeypatch.setattr(fsutil.os, "rename", rename)
    with pytest.raises(ValueError, match="couldn't move to _to_delete"):
        job.run(_ctx(album), FakeFfmpeg())
    assert (album / "01 First Song.wav").is_file() and list(new.iterdir()) == []


def test_mp3s_that_cant_take_their_name_are_left_where_they_say(new, album, monkeypatch):
    monkeypatch.setattr(folders, "into_place", lambda tmp, dest, name: (_ for _ in ()).throw(OSError("disk gone")))
    with pytest.raises(ValueError, match=r"its MP3s are made and checked in .*\.pomona-convert-.*The originals are in"):
        job.run(_ctx(album), FakeFfmpeg())
    [tmp] = list(new.iterdir())
    assert sorted(p.name for p in tmp.iterdir()) == ["01 First Song.mp3", "02 Second Song.mp3"]  # kept, not removed


def test_a_send_that_cant_be_queued_says_where_the_mp3s_are(new, album):
    ctx = _ctx(album)
    ctx.send_error = "Pomona doesn't know a main iPod yet: plug it in once, then try again"
    with pytest.raises(
        ValueError, match=f"Album One: its MP3s are in .*{'Album One'}, but it couldn't be sent: Pomona"
    ):
        job.run(ctx, FakeFfmpeg())
    assert (new / "Album One" / "01 First Song.mp3").is_file()


def test_an_mp3_album_of_a_box_is_sent_as_it_is(places, new):
    downloads = places[1]
    box = downloads / "Box Set"
    wav(box / "CD1" / "01 A.wav")
    _touch(box / "Bonus" / "01 B.mp3", mp3_bytes(1.0))
    ctx = Ctx({"albums": [str(box / "CD1"), str(box / "Bonus")]})
    got = job.run(ctx, FakeFfmpeg())
    assert ctx.sent == [new / "CD1", box / "Bonus"] and got["songs"] == 1
    assert got["albums"][1] == {"folder": str(box / "Bonus"), "songs": 0, "send": 2}
    assert "Bonus has MP3s only: sending it as it is" in ctx.lines


def test_only_an_album_it_converts_must_be_able_to_move(places, new, monkeypatch):
    downloads = places[1]
    box = downloads / "Box Set"
    _touch(box / "Bonus" / "01 B.mp3", mp3_bytes(1.0))
    wav(box / "CD1" / "01 A.wav")
    monkeypatch.setattr(folders, "why_not_movable", lambda album, dest: "it is busy" if album.name == "CD1" else "")
    with pytest.raises(ValueError, match=r"^CD1: it can't go to _to_delete whole \(it is busy\)"):
        job.run(Ctx({"albums": [str(box / "Bonus"), str(box / "CD1")]}), FakeFfmpeg())
    monkeypatch.setattr(folders, "why_not_movable", lambda album, dest: "it is busy")  # an MP3 album never moves
    ctx = Ctx({"albums": [str(box / "Bonus")]})
    job.run(ctx, FakeFfmpeg())
    assert ctx.sent == [box / "Bonus"]


def test_without_ffmpeg_the_job_fails_saying_how_to_get_it(new, album, monkeypatch):
    from pomona.plugins import convert_mp3

    monkeypatch.setattr(mp3tools, "find", lambda: None)
    with pytest.raises(ValueError, match="ffmpeg isn't installed, and it makes the MP3s: run winget install"):
        convert_mp3._convert(_ctx(album))
    monkeypatch.setattr(mp3tools, "find", FakeFfmpeg)
    assert convert_mp3._convert(_ctx(album))["songs"] == 2


# ---- the plugin ---------------------------------------------------------------------------------------------------
def test_it_describes_itself_and_says_what_it_needs(places, new, monkeypatch):
    from pomona.plugins import BUILTIN, base

    base.check_plugin(ConvertMp3)
    assert ConvertMp3 in BUILTIN and ConvertMp3.claims_drops and ConvertMp3.drop_go_default  # drops go straight on
    assert [k.name for k in ConvertMp3.jobs] == ["convert"] and ConvertMp3.jobs[0].lane == "convert"
    assert ConvertMp3.jobs[0].songs({"songs": 12}) == 12 and ConvertMp3.jobs[0].songs({"songs": True}) == 0
    p = ConvertMp3()
    monkeypatch.setattr(mp3tools, "find", FakeFfmpeg)
    st = p.status(Host({"folder": ""}))
    assert st.line == f"Converts albums dropped in other formats to 320 kbps MP3, into {new}" and st.needs == ()
    monkeypatch.setattr(mp3tools, "find", lambda: None)
    config.save_settings({"file_from": ""})
    st = p.status(Host({"folder": ""}))
    assert st.needs == (plan.SET_FOLDER, mp3tools.NO_FFMPEG) and "once it has a folder for them" in st.line
    assert json.dumps(p.claim(Host({}), Drop((), ""))) == "[]"
