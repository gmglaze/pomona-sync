"""The tag policy (allowlist, 27 Nov 2026): what survives, what is removed, what gets filled,
and that it is idempotent."""

from mutagen.id3 import (
    APIC,
    COMM,
    GEOB,
    ID3,
    POPM,
    PRIV,
    TALB,
    TBPM,
    TCAT,
    TCMP,
    TCOM,
    TCON,
    TCOP,
    TDES,
    TDRC,
    TGID,
    TIPL,
    TIT1,
    TIT2,
    TLEN,
    TPE1,
    TPE2,
    TPOS,
    TPUB,
    TRCK,
    TSOP,
    TSRC,
    TXXX,
    USLT,
    WOAR,
)

from conftest import jpeg, make_track
from pomona.core import tagclean


def JUNK():
    return [
        TPUB(encoding=3, text="Label"),
        TSRC(encoding=3, text="USABC2400001"),
        TCOP(encoding=3, text="(c) Label"),
        TLEN(encoding=3, text="999999"),
        TIPL(encoding=3, people=[["producer", "X"]]),
        TXXX(encoding=3, desc="P.M.E.D.I.A", text="x"),
        TXXX(encoding=3, desc="Torrent Download", text="y"),
        COMM(encoding=3, lang="eng", desc="", text="ripped by"),
        PRIV(owner="Amazon", data=b"abc"),
        WOAR(url="http://x"),
        TPOS(encoding=3, text="1/2"),
        TCMP(encoding=3, text="1"),
        TIT1(encoding=3, text="grp"),
        TCAT(encoding=3, text="podcast"),
        TDES(encoding=3, text="d"),
        TGID(encoding=3, text="id"),
        GEOB(encoding=0, mime="application/x", filename="", desc="c2pa manifest store", data=b"z"),
        POPM(email="a@b", rating=255, count=3),
    ]


def core(title, n, cover=True):
    fr = [
        TIT2(encoding=3, text=title),
        TPE1(encoding=3, text="Some Artist"),
        TPE2(encoding=3, text="Some Artist"),
        TALB(encoding=3, text="Test Album"),
        TRCK(encoding=3, text=f"{n}/9"),
        TCON(encoding=3, text="Pop"),
        TDRC(encoding=3, text="2024-05-01"),
    ]
    if cover:
        fr.append(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpeg()))
    return fr


def album(tmp_path):
    src = tmp_path / "src"
    make_track(
        src,
        "01. Some Artist - Loaded.mp3",
        core("Loaded", 1)
        + JUNK()
        + [
            TCOM(encoding=3, text="A Writer"),
            USLT(encoding=3, lang="eng", desc="", text="la"),
            TSOP(encoding=3, text="Artist, Some"),
            TBPM(encoding=3, text="128"),
        ],
        v2_version=4,
        id3v1=True,
    )
    make_track(src, "02. Some Artist - No Tag Song.mp3")  # no tag at all
    return src


def keys(p):
    return {k.split(":")[0] for k in ID3(str(p)).keys()}


def test_allowlist_removes_everything_unsupported(tmp_path):
    src = album(tmp_path)
    rep = tagclean.clean_album(src, tmp_path / "out", {"keep_optional": ["lyrics", "composer", "sort"]})
    k = keys(tmp_path / "out" / "01. Some Artist - Loaded.mp3")
    assert k == {"TIT2", "TPE1", "TPE2", "TALB", "TRCK", "TCON", "TDRC", "APIC", "TBPM", "TCOM", "USLT", "TSOP"}
    changes = "; ".join(rep["tracks"][0]["changes"])
    for gone in (
        "TPUB",
        "TSRC",
        "TCOP",
        "TLEN",
        "TIPL",
        "P.M.E.D.I.A",
        "Torrent Download",
        "COMM",
        "PRIV",
        "WOAR",
        "TPOS",
        "TCMP",
        "TIT1",
        "TCAT",
        "TDES",
        "TGID",
        "GEOB",
        "POPM",
        "ID3v1",
    ):
        assert gone in changes, gone


def test_strict_policy_keeps_only_core(tmp_path):
    src = album(tmp_path)
    tagclean.clean_album(src, tmp_path / "out", {"keep_optional": []})
    assert keys(tmp_path / "out" / "01. Some Artist - Loaded.mp3") == {
        "TIT2",
        "TPE1",
        "TPE2",
        "TALB",
        "TRCK",
        "TCON",
        "TDRC",
        "APIC",
        "TBPM",
    }


def test_output_is_id3v23_without_id3v1_and_audio_untouched(tmp_path):
    src = album(tmp_path)
    tagclean.clean_album(src, tmp_path / "out", {})
    out = tmp_path / "out" / "01. Some Artist - Loaded.mp3"
    assert ID3(str(out)).version == (2, 3, 0)
    data = out.read_bytes()
    assert data[-128:-125] != b"TAG"
    assert tagclean.audio_region(data) == tagclean.audio_region((src / "01. Some Artist - Loaded.mp3").read_bytes())


def test_values_normalised(tmp_path):
    src = album(tmp_path)
    tagclean.clean_album(src, tmp_path / "out", {})
    t = ID3(str(tmp_path / "out" / "01. Some Artist - Loaded.mp3"))
    assert str(t["TRCK"]) == "01" and str(t["TDRC"]) == "2024"
    import io

    from PIL import Image

    assert max(Image.open(io.BytesIO(t.getall("APIC")[0].data)).size) <= 600


def test_untagged_file_filled_from_filename_and_album(tmp_path):
    src = album(tmp_path)
    rep = tagclean.clean_album(src, tmp_path / "out", {})
    t = ID3(str(tmp_path / "out" / "02. Some Artist - No Tag Song.mp3"))
    assert str(t["TIT2"]) == "No Tag Song" and str(t["TPE1"]) == "Some Artist" and str(t["TRCK"]) == "02"
    assert str(t["TALB"]) == "Test Album" and str(t["TPE2"]) == "Some Artist" and str(t["TCON"]) == "Pop"
    assert t.getall("APIC"), "an album track without a cover gets the album's cover"
    assert any("from the filename" in c for c in rep["tracks"][1]["changes"])


def test_download_batches_do_not_share_covers(tmp_path):
    src = album(tmp_path)
    tagclean.clean_album(src, tmp_path / "out", {"share_cover": False})
    assert not ID3(str(tmp_path / "out" / "02. Some Artist - No Tag Song.mp3")).getall("APIC")


def test_explicit_flag_follows_title_marker(tmp_path):
    src = tmp_path / "src"
    make_track(
        src, "01. A - Song EXPLICIT.mp3", core("Song EXPLICIT", 1) + [TXXX(encoding=3, desc="ITUNESADVISORY", text="0")]
    )
    make_track(src, "02. A - Other CLEAN.mp3", core("Other CLEAN", 2))
    make_track(src, "03. A - Flagged.mp3", core("Flagged", 3) + [TXXX(encoding=3, desc="ITUNESADVISORY", text="1")])
    make_track(src, "04. A - Plain.mp3", core("Plain", 4) + [TXXX(encoding=3, desc="ITUNESADVISORY", text="0")])
    tagclean.clean_album(src, tmp_path / "out", {})
    adv = {p.name: tagclean.advisory(ID3(str(p))) for p in (tmp_path / "out").glob("*.mp3")}
    # a file flagged explicit only by its advisory tag counts as explicit: EXPLICIT goes into its title and filename
    assert adv == {
        "01. A - Song EXPLICIT.mp3": 1,
        "02. A - Other CLEAN.mp3": 2,
        "03. A - Flagged EXPLICIT.mp3": 1,
        "04. A - Plain.mp3": None,
    }
    assert str(ID3(str(tmp_path / "out" / "03. A - Flagged EXPLICIT.mp3"))["TIT2"]) == "Flagged EXPLICIT"


def test_idempotent(tmp_path):
    src = album(tmp_path)
    tagclean.clean_album(src, tmp_path / "once", {"keep_optional": ["lyrics", "composer", "sort"]})
    rep = tagclean.clean_album(tmp_path / "once", tmp_path / "twice", {"keep_optional": ["lyrics", "composer", "sort"]})
    assert all(not [c for c in t["changes"] if not c.startswith("WARNING")] for t in rep["tracks"]), rep["tracks"]


def test_from_filename():
    assert tagclean.from_filename("05. Some Artist - Title (feat. X)") == {
        "track": 5,
        "artist": "Some Artist",
        "title": "Title (feat. X)",
    }
    assert tagclean.from_filename("Artist - Song") == {"artist": "Artist", "title": "Song"}
    assert tagclean.from_filename("12 Song Only") == {"track": 12, "title": "Song Only"}
