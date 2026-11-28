"""The MPEG audio frame walker (mp3info.py): what insert_track says about an MP3 (format code, sample rate, channels,
frames, coded samples, total time, bit rate), on synthetic files written frame by frame by tools/make_fixtures.py.

Expected values are worked out by hand from the frames each fixture holds, following Apple's rule as rustunes
documents it: an Info (CBR) header frame is counted, a Xing or VBRI header frame is not; total time is
floor(frames * samples per frame * 1000 / sample rate); the bit rate is the first frame's, or with a Xing or VBRI
header the average over the counted frames."""

import pytest

from helpers_logic import load_make_fixtures
from pomona.core import mp3info

mf = load_make_fixtures()


@pytest.fixture(scope="session")
def mp3s(tmp_path_factory):
    """Every fixture, built once per session (the privacy scan keeps .mp3 files out of the repo)."""
    return mf.build_all(tmp_path_factory.mktemp("mp3"))


# name: audio_format, sample_rate, channels, frames, samples, total_time_ms, bit_rate, vbr_header, skipped_bytes
EXPECTED = {
    # 1 Info frame + 37 frames of 417 bytes, all counted
    "cbr_128_info": (301, 44100, 2, 38, 38 * 1152, 992, 128, False, 0),
    # ID3v2 in front, ID3v1 at the end, padded and unpadded frames
    "cbr_128_plain_tags": (301, 44100, 2, 20, 20 * 1152, 522, 128, False, 0),
    # an ID3v2.4 tag with a footer (10 more bytes to skip), 48 kHz
    "cbr_320_48k_footer": (301, 48000, 2, 12, 12 * 1152, 288, 320, False, 0),
    # Xing frame not counted; 20 frames, 10,856 bytes in 522 ms -> 166 kb/s
    "vbr_xing": (301, 44100, 2, 20, 20 * 1152, 522, 166, True, 0),
    # VBRI frame not counted; 15 frames, 8,095 bytes in 391 ms -> 165 kb/s
    "vbr_vbri": (301, 44100, 2, 15, 15 * 1152, 391, 165, True, 0),
    # mono MPEG-1: the Xing tag sits after 17 bytes of side info, not 32; 3,126 bytes in 313 ms
    "mono_xing": (301, 44100, 1, 12, 12 * 1152, 313, 79, True, 0),
    "mono_cbr_32k": (301, 32000, 1, 15, 15 * 1152, 540, 48, False, 0),
    # MPEG-2: 576 samples a frame, format 302
    "mpeg2_22k": (302, 22050, 2, 30, 30 * 576, 783, 64, False, 0),
    # MPEG-2 mono: 9 bytes of side info; 2,160 bytes in 360 ms
    "mpeg2_mono_xing": (302, 24000, 1, 15, 15 * 576, 360, 48, True, 0),
    # MPEG-2.5, format 303
    "mpeg25_8k": (303, 8000, 1, 25, 25 * 576, 1800, 16, False, 0),
    # 78 bytes of junk (no 0xFF) between the tag and the first frame are skipped and counted
    "junk_before": (301, 44100, 2, 8, 8 * 1152, 208, 128, False, 78),
    # an APEv2 tag and an ID3v1 tag after the audio are not frames
    "apev2_tail": (301, 44100, 2, 6, 6 * 1152, 156, 128, False, 0),
    # a last frame cut 10 bytes short is not counted
    "truncated_last": (301, 44100, 2, 5, 5 * 1152, 130, 128, False, 0),
}
KEYS = (
    "audio_format",
    "sample_rate",
    "channels",
    "frames",
    "samples",
    "total_time_ms",
    "bit_rate",
    "vbr_header",
    "skipped_bytes",
)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_analyse_known_answers(mp3s, name):
    got = mp3info.analyse(mp3s[name]["path"])
    assert {k: got[k] for k in KEYS} == dict(zip(KEYS, EXPECTED[name], strict=True))


@pytest.mark.parametrize("name", ["vbr_xing", "vbr_vbri", "mono_xing", "mpeg2_mono_xing"])
def test_vbr_bit_rate_is_the_average_over_counted_frames(mp3s, name):
    b = mp3s[name]
    got = mp3info.analyse(b["path"])
    assert got["frames"] == b["audio_frames"]  # the header frame is not counted
    assert got["bit_rate"] == b["audio_bytes"] * 8 // got["total_time_ms"]


def test_info_frame_is_counted_but_xing_is_not(mp3s):
    info, xing = mp3s["cbr_128_info"], mp3s["vbr_xing"]
    assert mp3info.analyse(info["path"])["frames"] == info["audio_frames"] + 1
    assert mp3info.analyse(xing["path"])["frames"] == xing["audio_frames"]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_generated_files_are_valid_mpeg_for_mutagen(mp3s, name):
    """An independent reader agrees on the format, so the fixtures (not only the walker) are right."""
    from mutagen.mp3 import MP3

    got = mp3info.analyse(mp3s[name]["path"])
    info = MP3(str(mp3s[name]["path"])).info
    assert (info.sample_rate, info.channels) == (got["sample_rate"], got["channels"])
    assert {1: 301, 2: 302, 2.5: 303}[info.version] == got["audio_format"] and info.layer == 3


@pytest.mark.parametrize("name", ["layer2_only", "xing_only"])
def test_no_counted_layer3_frame_is_an_error(mp3s, name):
    with pytest.raises(ValueError, match="no MPEG Layer III frames"):
        mp3info.analyse(mp3s[name]["path"])


def test_tag_only_and_empty_files_are_errors(tmp_path):
    (tmp_path / "empty.mp3").write_bytes(b"")
    (tmp_path / "tag.mp3").write_bytes(mf.id3v2(64) + mf.id3v1())
    for n in ("empty.mp3", "tag.mp3"):
        with pytest.raises(ValueError):
            mp3info.analyse(tmp_path / n)


def test_a_single_frame_file_is_one_frame(tmp_path):
    p = tmp_path / "one.mp3"
    p.write_bytes(mf.frame(1, 128, 44100))
    got = mp3info.analyse(p)
    assert (got["frames"], got["samples"], got["total_time_ms"]) == (1, 1152, 26)


def test_a_false_sync_in_junk_before_the_audio_is_not_a_frame(mp3s):
    """Junk holding a valid-looking MPEG-2 mono header just before the real 44.1 kHz stereo frames: the walker only
    locks on where a second header follows, so the junk is skipped instead of setting the format (and swallowing
    the first real frame)."""
    b = mp3s["false_sync_before"]
    got = mp3info.analyse(b["path"])
    assert (got["audio_format"], got["sample_rate"], got["channels"], got["bit_rate"]) == (301, 44100, 2, 128)
    assert got["frames"] == 8 and got["skipped_bytes"] == len(b["spec"]["junk"])


# ---- the header parser -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "version, kbps, rate, pad, length",
    [
        (1, 128, 44100, 0, 417),
        (1, 128, 44100, 1, 418),
        (1, 320, 48000, 0, 960),
        (1, 32, 32000, 0, 144),
        (2, 64, 22050, 0, 208),
        (2, 8, 16000, 1, 37),
        (2.5, 16, 8000, 0, 144),
        (2.5, 160, 11025, 0, 1044),
    ],
)
def test_frame_length(version, kbps, rate, pad, length):
    h = mp3info._hdr(mf.header(version, kbps, rate, pad), 0)
    assert h["len"] == length == mf.frame_length(version, kbps, rate, pad)
    assert h["br"] == kbps and h["sr"] == rate and h["spf"] == (1152 if version == 1 else 576)


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfb\x90",  # too short
        b"\xff\x0b\x90\x44",  # no frame sync
        b"\xff\xeb\x90\x44",  # reserved MPEG version (01)
        b"\xff\xfd\x90\x44",  # Layer II
        b"\xff\xff\x90\x44",  # Layer I
        b"\xff\xfb\x00\x44",  # free-format bit rate
        b"\xff\xfb\xf0\x44",  # bad bit rate index 15
        b"\xff\xfb\x9c\x44",  # reserved sample rate index 3
    ],
)
def test_invalid_headers_are_refused(raw):
    assert mp3info._hdr(raw, 0) is None


def test_mono_flag_and_mpeg_versions():
    assert mp3info._hdr(mf.header(1, 128, 44100, mode="mono"), 0)["mono"] is True
    assert mp3info._hdr(mf.header(1, 128, 44100, mode="dual"), 0)["mono"] is False
    assert [mp3info._hdr(mf.header(v, 32, mf.RATES[v][0]), 0)["ver"] for v in (1, 2, 2.5)] == [3, 2, 0]


@pytest.mark.parametrize("body, footer, end", [(0, False, 10), (64, False, 74), (300, False, 310), (64, True, 84)])
def test_id3v2_size_is_syncsafe_and_counts_the_footer(body, footer, end):
    tag = mf.id3v2(body, footer, 4) if body else b"ID3\x03\x00\x00\x00\x00\x00\x00"
    assert mp3info._id3_end(tag + b"\xff") == end


def test_no_id3v2_tag_starts_at_zero():
    assert mp3info._id3_end(mf.frame()) == 0
