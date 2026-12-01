"""The tag cleaner's steps one by one (WP13 split clean_album into them). clean_album's own tests (test_tag_policy,
test_tagclean_edges) check the whole album; these pin each step's rule and the change line it reports, on a tag in
memory, so a later change to one step shows which rule moved."""

import pytest
from mutagen.id3 import APIC, COMM, ID3, PRIV, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK, TSO2, TSOA, TXXX, TYER

from conftest import jpeg, make_track
from pomona.core import tagclean


def tag(*frames):
    t = ID3()
    for f in frames:
        t.add(f)
    return t


def album_plan(**over):
    p = {
        "album": "Album One",
        "album_artist": "Nova",
        "genre": "Pop",
        "genre_fill": "Pop",
        "mixed_genres": False,
        "year": "2024",
        "keep_sort_album": None,
        "keep_sort_aa": None,
    }
    p.update(over)
    return p


def test_filled_note_names_the_fields_taken_from_the_filename():
    assert tagclean._filled_note([]) == []
    assert tagclean._filled_note(["no tag"]) == []
    assert tagclean._filled_note(["title", "artist"]) == ["from the filename: title, artist"]
    assert tagclean._filled_note(["no tag", "title"]) == ["no tag in file; from the filename: title"]


def test_frames_off_the_allowlist_go_hidden_ones_without_their_content():
    t = tag(
        TIT2(encoding=3, text="One"),
        TXXX(encoding=3, desc="Example Tracking", text="0001"),
        TXXX(encoding=3, desc="ITUNESADVISORY", text="1"),
        COMM(encoding=3, lang="eng", desc="", text="a comment"),
        PRIV(owner="example", data=b"\x01"),
    )
    changes = tagclean._drop_unlisted(t, tagclean.allowed_frames())
    assert changes[:2] == ["removed TXXX:Example Tracking (0001)", "removed COMM::eng (a comment)"]
    assert len(changes) == 3 and changes[2].startswith("removed PRIV:example")  # no " (content)" after the key
    assert sorted(t.keys()) == ["TIT2", "TXXX:ITUNESADVISORY"]


def test_album_values_are_set_and_a_mixed_album_keeps_the_tracks_genre():
    t = tag(TALB(encoding=3, text="Album One"), TCON(encoding=3, text="Rock"))
    assert tagclean._set_album_values(t, album_plan()) == ["TPE2: None -> 'Nova'", "TCON: 'Rock' -> 'Pop'"]
    assert str(t["TPE2"]) == "Nova" and str(t["TCON"]) == "Pop"
    t = tag(TALB(encoding=3, text="Album One"), TPE2(encoding=3, text="Nova"), TCON(encoding=3, text="Rock"))
    assert tagclean._set_album_values(t, album_plan(genre=None, mixed_genres=True)) == []
    t = tag(TALB(encoding=3, text="Album One"), TPE2(encoding=3, text="Nova"))
    assert tagclean._set_album_values(t, album_plan(genre=None, mixed_genres=True, genre_fill="Dance")) == [
        "TCON: None -> 'Dance'"
    ]


@pytest.mark.parametrize(
    "frames, album_year, want, change",
    [
        ([TDRC(encoding=3, text="2024-05-01")], None, "2024", ["year: '2024-05-01' -> '2024'"]),
        ([TYER(encoding=3, text="2023")], "2024", "2023", []),
        ([], "2024", "2024", ["year: None -> '2024'"]),
        ([], None, None, []),
    ],
)
def test_the_year_is_four_digits_in_tyer(frames, album_year, want, change):
    t = tag(*frames)
    assert tagclean._set_year(t, album_year) == change
    assert "TDRC" not in t and (str(t["TYER"]) if "TYER" in t else None) == want


def test_the_track_number_is_its_leading_digits_or_the_override():
    assert tagclean._track_number(tag(TRCK(encoding=3, text="3/9")), "a.mp3", {}, 2) == ("3/9", 3)
    assert tagclean._track_number(tag(TRCK(encoding=3, text="3")), "a.mp3", {"track_override": "7"}, 1) == ("3", 7)
    assert tagclean._track_number(tag(TRCK(encoding=3, text="3")), "a.mp3", {"track_override": 7}, 2) == ("3", 3)
    assert tagclean._track_number(tag(), "a.mp3", {"track_override": 5}, 1) == (None, 5)
    with pytest.raises(ValueError, match=r"^b\.mp3: no track number$"):
        tagclean._track_number(tag(TRCK(encoding=3, text="x")), "b.mp3", {}, 1)


def test_the_new_title_takes_the_official_title_the_guest_and_the_marker():
    t = tag(TIT2(encoding=3, text="Song EXPLICIT"), TPE1(encoding=3, text="Nova; Guest Star"))
    assert tagclean._new_title(t, 1, "EXPLICIT", "Nova", {}) == ("Song EXPLICIT", "Song (feat. Guest Star) EXPLICIT")
    assert tagclean._new_title(t, 1, None, "Nova", {"feat_in_title": False}) == ("Song EXPLICIT", "Song")
    assert tagclean._new_title(t, 2, "CLEAN", "Nova", {"titles": {"2": "Official"}})[1] == (
        "Official (feat. Guest Star) CLEAN"
    )
    t = tag(TIT2(encoding=3, text="Song (Clean)"))
    assert tagclean._new_title(t, 1, "CLEAN", "Nova", {}) == ("Song (Clean)", "Song (Clean)")  # marked already


@pytest.mark.parametrize(
    "raw, fixed",
    [
        ("We_ll Be Ok", "We'll Be Ok"),
        ("Don_t Stop", "Don't Stop"),
        ("Can_t, Won_t, Ain_t", "Can't, Won't, Ain't"),
        ("Mama_s Song", "Mama's Song"),
        ("You_re Here", "You're Here"),
        ("I_ve Been", "I've Been"),
        ("They_d Go", "They'd Go"),
        ("I_m Here", "I'm Here"),
        ("WE_LL GO", "WE'LL GO"),  # the ending in the word's case
        ("I_M HERE", "I'M HERE"),
        ("(Don_t Go)", "(Don't Go)"),  # bracketed
        ("Song_s End.", "Song's End."),
        ("Café_s Song", "Café's Song"),  # any letters before it
        ("we_ll_be_ok", "we_ll_be_ok"),  # underscores for spaces: left alone
        ("Some_Song", "Some_Song"),  # not an ending
        ("Mix_D", "Mix_D"),  # an ending in another case than its word
        ("We_LL Go", "We_LL Go"),
        ("Song_t", "Song_t"),  # 't only after n
        ("Am_m", "Am_m"),  # 'm only after I
        ("Track_01", "Track_01"),
        ("A_s_d", "A_s_d"),
        ("Don_ts", "Don_ts"),
        ("Rock_n_Roll", "Rock_n_Roll"),
        ("_s Song", "_s Song"),  # nothing before it
        ("It_s'", "It_s'"),
        ("", ""),
        (None, None),
    ],
)
def test_an_underscore_for_an_apostrophe_becomes_one(raw, fixed):
    assert tagclean.fix_contractions(raw) == fixed


def test_the_new_title_fixes_contractions_but_not_an_official_title():
    t = tag(TIT2(encoding=3, text="We_ll Go EXPLICIT"), TPE1(encoding=3, text="Nova; Guest Star"))
    assert tagclean._new_title(t, 1, "EXPLICIT", "Nova", {}) == (
        "We_ll Go EXPLICIT",
        "We'll Go (feat. Guest Star) EXPLICIT",
    )
    assert tagclean._new_title(t, 1, None, "Nova", {"titles": {1: "Official_s"}})[1] == "Official_s (feat. Guest Star)"


@pytest.mark.parametrize(
    "marker, have, change, left",
    [
        ("EXPLICIT", None, ["explicit flag: ITUNESADVISORY = 1 (explicit)"], "1"),
        ("CLEAN", "1", ["explicit flag: ITUNESADVISORY = 2 (clean)"], "2"),
        ("EXPLICIT", "1", [], "1"),
        (None, "2", ["removed ITUNESADVISORY (no EXPLICIT/CLEAN marker)"], None),
        (None, "x", ["removed ITUNESADVISORY (no EXPLICIT/CLEAN marker)"], None),  # unreadable still goes
        (None, None, [], None),
    ],
)
def test_the_advisory_flag_follows_the_marker(marker, have, change, left):
    t = tag(*([TXXX(encoding=3, desc="ITUNESADVISORY", text=have)] if have else []))
    assert tagclean._set_advisory(t, marker) == change
    got = t.getall("TXXX:ITUNESADVISORY")
    assert (str(got[0].text[0]) if got else None) == left


def test_title_artist_and_track_report_only_what_changed():
    t = tag(TIT2(encoding=3, text="Song"), TPE1(encoding=3, text="Nova; Guest Star"), TRCK(encoding=3, text="1"))
    assert tagclean._set_title(t, "Song", "Song") == []
    assert tagclean._set_title(t, "Song", "Song (feat. Guest Star)") == ["title: 'Song' -> 'Song (feat. Guest Star)'"]
    assert tagclean._set_artist(t, "Song (feat. Guest Star)", "Nova", {"guest_out_of_artist": False}) == []
    assert tagclean._set_artist(t, "Song (feat. Guest Star)", "Nova", {}) == ["artist: 'Nova; Guest Star' -> 'Nova'"]
    assert tagclean._set_track(t, "1", "01") == ["TRCK: '1' -> '01'"] and str(t["TRCK"]) == "01"
    assert tagclean._set_track(t, "01", "01") == []


def test_album_sort_fields_stay_only_when_shared():
    t = tag(TSOA(encoding=3, text="Album One"), TSO2(encoding=3, text="Nova"))
    assert tagclean._drop_unshared_sort(t, album_plan(keep_sort_aa="Nova")) == [
        "removed TSOA (not identical across album)"
    ]
    assert "TSOA" not in t and "TSO2" in t


def test_the_cover_is_the_files_own_then_apples_then_the_albums():
    small, big = jpeg((60, 60)), jpeg((700, 700))
    t = tag(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=small))
    assert tagclean._set_cover(t, {}, None) == []  # one baseline JPEG within 600x600: left as it is
    t = tag(
        APIC(encoding=0, mime="image/jpeg", type=0, desc="back", data=small),
        APIC(encoding=0, mime="image/jpeg", type=3, desc="front", data=big),
    )
    [said] = tagclean._set_cover(t, {}, None)
    assert said.startswith("cover: 2 picture(s), JPEG (700, 700) ") and " -> one JPEG (600, 600) " in said
    [pic] = t.getall("APIC")
    assert pic.type == 3 and pic.desc == "" and pic.data != big
    t = tag()
    assert tagclean._set_cover(t, {"cover_jpeg": small}, (b"album", "01 a.mp3")) == [
        "cover: none in file -> Apple's cover, JPEG (60, 60)"
    ]
    t = tag()
    assert tagclean._set_cover(t, {}, (b"album", "01 a.mp3")) == [
        "cover: none in file -> the album's cover (from 01 a.mp3)"
    ]
    assert t.getall("APIC")[0].data == b"album"
    assert tagclean._set_cover(tag(), {}, None) == ["WARNING: no cover in file"]


def test_the_album_cover_is_the_first_files_front_cover(tmp_path):
    front, back = jpeg((60, 60), (1, 2, 3)), jpeg((60, 60), (200, 0, 0))
    a = make_track(tmp_path, "01 a.mp3", [TIT2(encoding=3, text="a")])
    b = make_track(
        tmp_path,
        "02 b.mp3",
        [
            APIC(encoding=0, mime="image/jpeg", type=0, desc="back", data=back),
            APIC(encoding=0, mime="image/jpeg", type=3, desc="front", data=front),
        ],
    )
    assert tagclean._album_cover([a, b]) == (front, "02 b.mp3")
    assert tagclean._album_cover([a]) is None


def test_every_id3v1_block_at_the_end_goes(tmp_path):
    f = make_track(tmp_path, "01 a.mp3", [TIT2(encoding=3, text="a")], id3v1=True)
    with open(f, "ab") as fh:
        fh.write(b"TAG" + b"\0" * 125)
    src = f.read_bytes()
    dst = tmp_path / "out.mp3"
    dst.write_bytes(src[:-128])  # what save(v1=0) leaves: the last block gone, the one before it still there
    assert tagclean._strip_ape_and_v1(dst, src) == ["removed ID3v1 block", "removed 1 more ID3v1 block(s)"]
    assert dst.read_bytes() == src[:-256]
    plain = make_track(tmp_path, "02 b.mp3", [TIT2(encoding=3, text="b")])
    assert tagclean._strip_ape_and_v1(plain, plain.read_bytes()) == []


def test_an_apev2_block_goes(tmp_path):
    from mutagen.apev2 import APEv2

    f = make_track(tmp_path, "01 a.mp3", [TIT2(encoding=3, text="a")])
    ape = APEv2()
    ape["Title"] = "a"
    ape.save(str(f))
    assert tagclean._strip_ape_and_v1(f, f.read_bytes()) == ["removed APEv2 block"]
    assert b"APETAGEX" not in f.read_bytes()


def test_saved_as_v23_without_v1_keeping_the_sort_frames(tmp_path):
    f = make_track(tmp_path, "01 a.mp3", [TIT2(encoding=3, text="a")], v2_version=4)
    t = ID3(str(f))
    t.add(TSOA(encoding=3, text="Album One"))
    tagclean._save_v23(t, f, tagclean.allowed_frames())
    back = ID3(str(f))
    assert back.version[:2] == (2, 3) and str(back["TSOA"]) == "Album One"
    assert not f.read_bytes()[-128:].startswith(b"TAG")
    tagclean._save_v23(ID3(str(f)), f, tagclean.allowed_frames(("lyrics",)))  # sort fields not kept: not carried
    assert "TSOA" not in ID3(str(f))


# ---- the album-level values (plan_album's helpers) ---------------------------------------------------------------


def test_only_and_shared_values():
    assert tagclean._only({"a"}) == "a" and tagclean._only(set()) is None and tagclean._only({"a", "b"}) is None
    one, two = tag(TSOA(encoding=3, text="Album One")), tag(TSOA(encoding=3, text="Album One"))
    assert tagclean._values({1: one, 2: two, 3: tag()}, "TSOA") == {"Album One"}
    assert tagclean._shared({1: one, 2: two}, "TSOA") == "Album One"
    assert tagclean._shared({1: one, 2: two, 3: tag()}, "TSOA") is None  # one track without it
    assert tagclean._shared({1: one, 2: tag(TSOA(encoding=3, text="Other"))}, "TSOA") is None
    assert tagclean._shared({}, "TSOA") is None


def test_album_genre_given_shared_or_mixed():
    from collections import Counter

    assert tagclean._album_genre(Counter({"Pop": 3}), 3, None) == ("Pop", "Pop")
    assert tagclean._album_genre(Counter({"Pop": 2}), 3, None) == (None, "Pop")  # one track has none: filled
    assert tagclean._album_genre(Counter({"Pop": 1, "Rock": 2}), 3, None) == (None, "Rock")  # mixed: most common
    assert tagclean._album_genre(Counter({"Pop": 1, "Rock": 2}), 3, "Dance") == ("Dance", "Dance")
    assert tagclean._album_genre(Counter(), 3, None) == (None, None)
