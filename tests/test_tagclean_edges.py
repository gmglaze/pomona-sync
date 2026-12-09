"""Edges of the tag cleaner (tagclean.py) that tests/test_tag_policy.py doesn't reach: the audio-region finder with
every tag block, the title and filename markers, feat. credits and guests, the album plan's refusals, and the
cleaner's per-album options (title overrides, the explicit list, renaming, a supplied cover, the audio guard)."""

import pytest
from mutagen.id3 import APIC, ID3, TALB, TCON, TIT2, TPE1, TPE2, TRCK, TSOA, TXXX, TYER

from conftest import jpeg, make_track
from helpers_logic import ape, load_make_fixtures
from pomona.core import tagclean

mf = load_make_fixtures()
AUDIO = mf.frame() * 3


# ---- audio_region ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "front, back",
    [
        (b"", b""),
        (mf.id3v2(64), b""),
        (mf.id3v2(64, footer=True, major=4), b""),
        (b"", mf.id3v1()),
        (mf.id3v2(100), mf.id3v1()),
        (b"", ape()),
        (b"", ape(header=True)),
        (mf.id3v2(64), ape(header=True) + mf.id3v1()),
    ],
)
def test_audio_region_strips_every_tag_block(front, back):
    assert tagclean.audio_region(front + AUDIO + back) == AUDIO


def test_an_ape_footer_that_points_outside_the_file_is_ignored():
    bogus = bytearray(ape())
    f = len(bogus) - 32
    bogus[f + 12 : f + 16] = (10**6).to_bytes(4, "little")  # size larger than the file
    assert tagclean.audio_region(AUDIO + bytes(bogus)) == AUDIO + bytes(bogus)
    cut = b"APETAGEX" + bytes(10)  # too short to be a footer
    assert tagclean.audio_region(AUDIO + cut) == AUDIO + cut


# ---- markers and advisories ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, marker",
    [
        ("Song EXPLICIT", "EXPLICIT"),
        ("Song CLEAN", "CLEAN"),
        ("Song CLEAN  ", "CLEAN"),
        ("CLEAN", "CLEAN"),
        ("Song (Explicit)", "EXPLICIT"),
        ("Song [clean]", "CLEAN"),
        ("Song (Explicit) ", "EXPLICIT"),
        ("Song Explicit", None),
        ("Clean", None),
        ("Song EXPLICITLY", None),
        ("Song (Explicit Version)", None),
        ("EXPLICIT Song", None),
        ("", None),
        (None, None),
    ],
)
def test_title_marker(title, marker):
    assert tagclean.title_marker(title) == marker


def _one(tmp_path, name, frames):
    return make_track(tmp_path, name, frames)


def test_marker_order_title_then_filename_then_advisory_then_list(tmp_path):
    base = [TIT2(encoding=3, text="Song"), TRCK(encoding=3, text="4")]
    assert tagclean._marker(_one(tmp_path, "04 Song EXPLICIT.mp3", [TIT2(encoding=3, text="Song CLEAN")])) == "CLEAN"
    assert tagclean._marker(_one(tmp_path, "04 Song CLEAN.mp3", base)) == "CLEAN"
    adv = _one(tmp_path, "04 Song a.mp3", [*base, TXXX(encoding=3, desc="ITUNESADVISORY", text="2")])
    assert tagclean._marker(adv, explicit=[4]) == "CLEAN"
    plain = _one(tmp_path, "04 Song b.mp3", base)
    assert tagclean._marker(plain, explicit=[4]) == "EXPLICIT" and tagclean._marker(plain, explicit=[5]) is None


@pytest.mark.parametrize(
    "desc, text, want",
    [
        ("ITUNESADVISORY", "1", 1),
        ("iTunesAdvisory", " 2 ", 2),
        ("ITUNESADVISORY", "yes", None),
        ("SOMETHINGELSE", "1", None),
    ],
)
def test_advisory(desc, text, want):
    t = ID3()
    t.add(TXXX(encoding=3, desc=desc, text=text))
    assert tagclean.advisory(t) == want
    assert tagclean.advisory(ID3()) is None


@pytest.mark.parametrize(
    "key, optional, allowed",
    [
        ("TIT2", (), True),
        ("APIC:", (), True),
        ("TXXX:ITUNESADVISORY", (), True),
        ("TXXX:itunesadvisory", (), True),
        ("TXXX:Other", (), False),
        ("TXXX", (), False),
        ("USLT::eng", (), False),
        ("USLT::eng", ("lyrics",), True),
        ("TCOM", ("composer",), True),
        ("TSOP", ("sort",), True),
        ("TSOP", ("lyrics",), False),
        ("PRIV:x", tagclean.DEFAULT_OPTIONAL, False),
    ],
)
def test_frame_allowed(key, optional, allowed):
    assert tagclean.frame_allowed(key, tagclean.allowed_frames(optional)) is allowed


def test_allowed_frames_ignores_unknown_options():
    assert tagclean.allowed_frames(None) == tagclean.CORE_FRAMES == tagclean.allowed_frames(["nonsense"])


@pytest.mark.parametrize(
    "stem, want",
    [
        ("05 - Example Artist - Song", {"track": 5, "artist": "Example Artist", "title": "Song"}),
        ("05_Song", {"track": 5, "title": "Song"}),
        ("5) Song", {"track": 5, "title": "Song"}),
        ("  7 Song", {"track": 7, "title": "Song"}),
        ("Song - Part 2", {"artist": "Song", "title": "Part 2"}),
        ("Song", {"title": "Song"}),
        ("1999", {"title": "1999"}),
    ],
)
def test_from_filename_variants(stem, want):
    assert tagclean.from_filename(stem) == want


def test_read_tags_fills_an_untagged_file_from_its_name(tmp_path):
    p = tmp_path / "07. Example Artist - Raw Song.mp3"
    p.write_bytes(AUDIO)
    t = tagclean.read_tags(p)
    assert t._pomona_filled == ["no tag", "title", "artist", "track number"]
    assert (tagclean._txt(t, "TIT2"), tagclean._txt(t, "TPE1"), tagclean._txt(t, "TRCK")) == (
        "Raw Song",
        "Example Artist",
        "07",
    )


# ---- credits and guests ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, artist, aa, seps, want",
    [
        ("Song", "Nova; Guest Star", "Nova", (";",), "Song (feat. Guest Star)"),
        ("Song", "Nova; Guest; Other", "Nova", (";",), "Song (feat. Guest & Other)"),
        ("Song", "nova; Guest", "Nova", (";",), "Song (feat. Guest)"),
        ("Song", "Nova / Guest", "Nova", (";", "/"), "Song (feat. Guest)"),
        ("Song (feat. Guest)", "Nova; Guest", "Nova", (";",), "Song (feat. Guest)"),
        ("Song (with Guest)", "Nova; Guest", "Nova", (";",), "Song (with Guest)"),
        ("Song ft. Guest", "Nova; Guest", "Nova", (";",), "Song ft. Guest"),
        ("Song", "Nova", "Nova", (";",), "Song"),
        ("Song", "Other; Guest", "Nova", (";",), "Song"),  # album artist not among them
        ("Song", "Nova; Guest", "Nova", (",",), "Song"),  # not split by this separator
        ("", "Nova; Guest", "Nova", (";",), ""),
        ("Song", None, "Nova", (";",), "Song"),
    ],
)
def test_feat_title(title, artist, aa, seps, want):
    assert tagclean.feat_title(title, artist, aa, seps) == want


@pytest.mark.parametrize(
    "artist, title, want",
    [
        ("Nova; Guest Star", "Song (feat. Guest Star)", "Nova"),
        ("Nova; Guest; Other", "Song (feat. Guest & Other)", "Nova"),
        ("Nova; Guest; Other", "Song (feat. Guest)", "Nova; Other"),
        ("Nova; Guest", "Song [with guest]", "Nova"),
        ("Nova; Guest", "Song", "Nova; Guest"),
        ("Guest", "Song (feat. Guest)", "Guest"),  # never empties the artist
    ],
)
def test_artist_without_credited_guests(artist, title, want):
    assert tagclean.artist_without_credited_guests(artist, title, "Nova") == want


def test_split_artists():
    assert tagclean.split_artists("A; B;; C ", (";",)) == ["A", "B", "C"]
    assert tagclean.split_artists("A, B & C", (",", "&")) == ["A", "B", "C"] and tagclean.split_artists(None) == []


@pytest.mark.parametrize(
    "names, known, want",
    [
        (["Album", "에스파"], [], True),
        (["Example Group"], ["example group"], True),
        (["Example Group, Other"], ["Other"], True),
        (["Example Group"], ["Other"], False),
        ([None, ""], [], False),
    ],
)
def test_is_korean(names, known, want):
    assert tagclean.is_korean(names, known) is want


# ---- the album plan --------------------------------------------------------------------------------------------


def song(n, title="Song", album="Album One", aa="Example Artist", genre="Pop", extra=()):
    fr = [
        TIT2(encoding=3, text=f"{title} {n}"),
        TPE1(encoding=3, text=aa or "Example Artist"),
        TRCK(encoding=3, text=str(n)),
    ]
    if album:
        fr.append(TALB(encoding=3, text=album))
    if aa:
        fr.append(TPE2(encoding=3, text=aa))
    if genre:
        fr.append(TCON(encoding=3, text=genre))
    return fr + list(extra)


def test_plan_refuses_mixed_albums_and_missing_genres(tmp_path):
    make_track(tmp_path / "a", "01.mp3", song(1, album="Album One", aa="Example Artist", genre=None))
    make_track(tmp_path / "a", "02.mp3", song(2, album="Album Two", aa="Other Artist", genre=None))
    p = tagclean.plan_album(tmp_path / "a")
    assert len(p["issues"]) == 3 and p["album"] is None and p["album_artist"] is None
    with pytest.raises(ValueError, match="album not identical"):
        tagclean.clean_album(tmp_path / "a", tmp_path / "out")
    ok = tagclean.plan_album(tmp_path / "a", {"album": "Album One", "album_artist": "Example Artist", "genre": "Pop"})
    assert ok["issues"] == [] and (ok["album"], ok["album_artist"], ok["genre"]) == (
        "Album One",
        "Example Artist",
        "Pop",
    )


def test_plan_keeps_album_sort_fields_only_when_identical(tmp_path):
    for n in (1, 2):
        make_track(tmp_path / "a", f"0{n}.mp3", song(n, extra=[TSOA(encoding=3, text="Album One, The")]))
    assert tagclean.plan_album(tmp_path / "a")["keep_sort_album"] == "Album One, The"
    make_track(tmp_path / "a", "03.mp3", song(3))
    assert tagclean.plan_album(tmp_path / "a")["keep_sort_album"] is None
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "out", {"keep_optional": ["sort"]})
    assert any("removed TSOA (not identical across album)" in c for c in rep["tracks"][0]["changes"])


# ---- clean_album options ---------------------------------------------------------------------------------------


def test_title_overrides_explicit_list_and_rename(tmp_path):
    src = tmp_path / "a"
    for n in (1, 2, 3):
        make_track(src, f"0{n} Song {n}.mp3", song(n))
    rep = tagclean.clean_album(
        src, tmp_path / "out", {"titles": {1: "Official One", "2": "Official Two"}, "explicit": [2]}
    )
    out = {t["file"]: t["out_file"] for t in rep["tracks"]}
    assert out == {
        "01 Song 1.mp3": "01 Song 1.mp3",
        "02 Song 2.mp3": "02 Song 2 EXPLICIT.mp3",
        "03 Song 3.mp3": "03 Song 3.mp3",
    }
    t1, t2 = ID3(str(tmp_path / "out" / "01 Song 1.mp3")), ID3(str(tmp_path / "out" / "02 Song 2 EXPLICIT.mp3"))
    assert str(t1["TIT2"]) == "Official One" and str(t2["TIT2"]) == "Official Two EXPLICIT"
    assert tagclean.advisory(t2) == 1 and tagclean.advisory(t1) is None


def test_a_marker_without_renaming(tmp_path):
    make_track(tmp_path / "a", "01 Song.mp3", song(1))
    tagclean.clean_album(tmp_path / "a", tmp_path / "out", {"explicit": [1], "rename_marked": False})
    assert str(ID3(str(tmp_path / "out" / "01 Song.mp3"))["TIT2"]) == "Song 1 EXPLICIT"


def test_guest_credit_moves_from_artist_to_title(tmp_path):
    make_track(
        tmp_path / "a", "01.mp3", [*song(1)[:1], TPE1(encoding=3, text="Example Artist; Guest Star"), *song(1)[2:]]
    )
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "out", {})
    t = ID3(str(tmp_path / "out" / "01.mp3"))
    assert str(t["TIT2"]) == "Song 1 (feat. Guest Star)" and str(t["TPE1"]) == "Example Artist"
    assert "artist: 'Example Artist; Guest Star' -> 'Example Artist'" in rep["tracks"][0]["changes"]
    tagclean.clean_album(tmp_path / "a", tmp_path / "keep", {"feat_in_title": False, "guest_out_of_artist": False})
    t = ID3(str(tmp_path / "keep" / "01.mp3"))
    assert str(t["TIT2"]) == "Song 1" and str(t["TPE1"]) == "Example Artist; Guest Star"


def test_an_underscore_for_an_apostrophe_is_fixed_in_titles_only(tmp_path):
    """The contraction rule on a real album: the title gets its apostrophe and the change shows in the report like
    any other fix; other underscores, the album name and an official title are left as they are."""
    src = tmp_path / "a"
    make_track(
        src, "01-some_artist_-_we_ll_go.mp3", [*song(1, album="Don_t Ask")[1:], TIT2(encoding=3, text="We_ll Go")]
    )
    make_track(src, "02.mp3", [*song(2, album="Don_t Ask")[1:], TIT2(encoding=3, text="Some_Name Of_It")])
    make_track(src, "03.mp3", [*song(3, album="Don_t Ask")[1:], TIT2(encoding=3, text="I_m Here EXPLICIT")])
    make_track(src, "04.mp3", [*song(4, album="Don_t Ask")[1:], TIT2(encoding=3, text="Can_t Stop")])
    rep = tagclean.clean_album(src, tmp_path / "out", {"titles": {4: "Can't Stop (feat. Guest Star)"}})
    titles = {t["file"]: str(ID3(str(tmp_path / "out" / t["out_file"]))["TIT2"]) for t in rep["tracks"]}
    assert titles == {
        "01-some_artist_-_we_ll_go.mp3": "We'll Go",
        "02.mp3": "Some_Name Of_It",
        "03.mp3": "I'm Here EXPLICIT",
        "04.mp3": "Can't Stop (feat. Guest Star)",
    }
    changes = {t["file"]: t["changes"] for t in rep["tracks"]}
    assert "title: 'We_ll Go' -> \"We'll Go\"" in changes["01-some_artist_-_we_ll_go.mp3"]
    assert not any(c.startswith("title:") for c in changes["02.mp3"])
    assert rep["album"] == "Don_t Ask" and rep["tracks"][0]["out_file"] == "01-some_artist_-_we_ll_go.mp3"


def test_a_single_track_can_be_renumbered(tmp_path):
    make_track(
        tmp_path / "a",
        "Loose.mp3",
        [
            TIT2(encoding=3, text="Loose"),
            TPE1(encoding=3, text="A"),
            TPE2(encoding=3, text="A"),
            TALB(encoding=3, text="Single"),
            TCON(encoding=3, text="Pop"),
        ],
    )
    tagclean.clean_album(tmp_path / "a", tmp_path / "out")  # no number anywhere: its place by name (7 Dec 2026)
    assert str(ID3(str(tmp_path / "out" / "Loose.mp3"))["TRCK"]) == "01"
    tagclean.clean_album(tmp_path / "a", tmp_path / "out2", {"track_override": "7"})
    assert str(ID3(str(tmp_path / "out2" / "Loose.mp3"))["TRCK"]) == "07"


def test_a_supplied_cover_fills_a_file_without_one(tmp_path):
    make_track(tmp_path / "a", "01.mp3", song(1))
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "out", {"cover_jpeg": jpeg((800, 800))})
    pics = ID3(str(tmp_path / "out" / "01.mp3")).getall("APIC")
    assert len(pics) == 1 and pics[0].type == 3 and any("Apple's cover" in c for c in rep["tracks"][0]["changes"])
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "bare", {})
    assert "WARNING: no cover in file" in rep["tracks"][0]["changes"]


def test_several_pictures_become_one_front_cover(tmp_path):
    back = APIC(encoding=0, mime="image/jpeg", type=4, desc="back", data=jpeg((100, 100), (0, 0, 200)))
    front = APIC(encoding=0, mime="image/jpeg", type=3, desc="front", data=jpeg((100, 100)))
    make_track(tmp_path / "a", "01.mp3", song(1, extra=[back, front]))
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "out", {})
    pics = ID3(str(tmp_path / "out" / "01.mp3")).getall("APIC")
    assert len(pics) == 1 and pics[0].type == 3
    assert any(c.startswith("cover: 2 picture(s)") for c in rep["tracks"][0]["changes"])


def test_year_from_a_v23_tag_and_an_apev2_block_removed(tmp_path):
    from mutagen.apev2 import APEv2

    p = make_track(tmp_path / "a", "01.mp3", song(1, extra=[TYER(encoding=3, text="2019")]), v2_version=3)
    a = APEv2()
    a["Title"] = "Old"
    a.save(str(p))
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "out", {})
    out = (tmp_path / "out" / "01.mp3").read_bytes()
    assert b"APETAGEX" not in out and "removed APEv2 block" in rep["tracks"][0]["changes"]
    assert str(ID3(str(tmp_path / "out" / "01.mp3"))["TDRC"]) == "2019"


def test_cleaning_stops_if_the_audio_would_change(tmp_path, monkeypatch):
    make_track(tmp_path / "a", "01.mp3", song(1))
    real, seen = tagclean.audio_region, []

    def drifting(b):
        seen.append(1)
        return real(b) + (b"x" if len(seen) % 2 == 0 else b"")  # the copy's audio "differs"

    monkeypatch.setattr(tagclean, "audio_region", drifting)
    with pytest.raises(RuntimeError, match="audio changed during tagging"):
        tagclean.clean_album(tmp_path / "a", tmp_path / "out", {})


def test_a_second_id3v1_block_in_front_of_the_last_is_a_tag_not_audio(tmp_path):
    """Seen on 28 Nov in a real file: an empty ID3v1 block, then a full one. The tagger drops only the last, and the
    check counted only one, so the cleaner stopped with "audio changed during tagging" though no audio changed."""
    p = make_track(tmp_path / "a", "01.mp3", song(1), id3v1=True)
    b = p.read_bytes()
    p.write_bytes(b[:-128] + b"TAG" + b"\0" * 125 + b[-128:])  # the empty block goes in front of the full one
    src = p.read_bytes()
    assert tagclean.audio_region(src) == tagclean.audio_region(b)  # both blocks are tags
    rep = tagclean.clean_album(tmp_path / "a", tmp_path / "out", {})
    out = (tmp_path / "out" / "01.mp3").read_bytes()
    assert out[-128:-125] != b"TAG" and tagclean.audio_region(out) == tagclean.audio_region(src)
    assert "removed 1 more ID3v1 block(s)" in rep["tracks"][0]["changes"]


def test_v1_tail_counts_every_block_but_never_past_the_front_tag():
    tag = b"TAG" + b"\0" * 125
    assert tagclean.v1_tail(b"x" * 10 + tag + tag) == 10
    assert tagclean.v1_tail(tag, start=0) == 0 and tagclean.v1_tail(tag, start=1) == 128
    assert tagclean.v1_tail(b"audio") == 5
