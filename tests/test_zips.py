"""Zips of albums (pomona/zips.py): what a zip holds, read from its directory alone, and its safe extraction: no
path that leaves the folder (zip slip), limits on entries and size (zip bombs), Mac extras skipped, written to a
temporary folder and renamed into place, never over a folder that exists. The zip itself is never touched."""

import os
import stat
import zipfile
from pathlib import Path

import pytest

from pomona import config, zips
from sim import song_bytes

SONG = song_bytes(title="Song", artist="Example Artist", album="Zipped", album_artist="Example Artist", track=1)


def make_zip(path: Path, entries: dict[str, bytes], how=zipfile.ZIP_STORED) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", how) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def names(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)).replace(os.sep, "/") for p in folder.rglob("*") if p.is_file())


# ---- names ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name",
    [
        "/abs/x.mp3",
        "C:/x.mp3",
        "c:x.mp3",
        "../x.mp3",
        "a/../../x.mp3",
        "a\\..\\x.mp3",
        "a/x\x00.mp3",
        "a/CON.mp3",
        "a/nul",
        "a/x?.mp3",
        "a/x:stream",
        "a/trailing. ",
        "a/trail.",
        "",
        "./",
        "x" * 201,
    ],
)
def test_names_that_could_leave_the_folder_or_that_windows_cant_hold_are_refused(name):
    assert zips.safe_parts(name) is None


def test_plain_names_become_their_parts():
    assert zips.safe_parts("Album/01 Song.mp3") == ("Album", "01 Song.mp3")
    assert zips.safe_parts("Album\\Disc 1\\01.mp3") == ("Album", "Disc 1", "01.mp3")
    assert zips.safe_parts("./Album//01.mp3") == ("Album", "01.mp3")


# ---- what a zip holds -------------------------------------------------------------------------------------------
def test_mp3s_at_the_top_make_one_album(tmp_path):
    lk = zips.look(make_zip(tmp_path / "a.zip", {"01 Song.mp3": SONG, "cover.jpg": b"jpg"}))
    assert lk.ok and lk.songs == 1 and lk.albums == [()] and lk.total == len(SONG) + 3


def test_one_top_folder_is_stripped(tmp_path):
    lk = zips.look(make_zip(tmp_path / "a.zip", {"Album/01 Song.mp3": SONG, "Album/02 Song.mp3": SONG}))
    assert lk.albums == [()] and [p for _, p in lk.members] == [("01 Song.mp3",), ("02 Song.mp3",)]


def test_several_album_folders_are_each_an_album_and_an_album_is_never_inside_another(tmp_path):
    lk = zips.look(
        make_zip(
            tmp_path / "a.zip",
            {"Pack/One/01.mp3": SONG, "Pack/Two/01.mp3": SONG, "Pack/Two/Bonus/01.mp3": SONG, "Pack/notes.txt": b"x"},
        )
    )
    assert lk.albums == [("One",), ("Two",)] and lk.songs == 3


def test_mac_extras_folders_links_and_case_twins_are_skipped(tmp_path):
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("01 Song.mp3", SONG)
        f.writestr("01 SONG.mp3", SONG)  # Windows would write it over the first
        f.writestr("__MACOSX/._01 Song.mp3", b"mac")
        f.writestr("._01 Song.mp3", b"mac")
        f.writestr(".DS_Store", b"mac")
        f.writestr("Thumbs.db", b"win")
        f.writestr("sub/", b"")
        link = zipfile.ZipInfo("link.mp3")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        f.writestr(link, "/etc/passwd")
    lk = zips.look(z)
    assert [p for _, p in lk.members] == [("01 Song.mp3",)] and lk.skipped == 7


def test_a_zip_with_no_songs_has_no_album_and_a_broken_one_says_so(tmp_path):
    lk = zips.look(make_zip(tmp_path / "docs.zip", {"readme.txt": b"hello"}))
    assert not lk.ok and lk.albums == [] and lk.why == ""
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"PK not really a zip")
    assert "can't be read as a zip" in zips.look(bad).why
    assert zips.look_cached(tmp_path / "gone.zip").why == "it isn't there any more"


def test_a_slip_entry_refuses_the_whole_zip(tmp_path):
    lk = zips.look(make_zip(tmp_path / "evil.zip", {"01 Song.mp3": SONG, "../../evil.mp3": SONG}))
    assert "won't write" in lk.why
    with pytest.raises(zips.ZipRefused, match="won't write"):
        zips.extract(tmp_path / "evil.zip", tmp_path / "out")
    assert not (tmp_path / "out").exists() and not (tmp_path / "evil.mp3").exists()


def test_limits_on_entries_size_and_ratio(tmp_path, monkeypatch):
    monkeypatch.setattr(zips, "MAX_ENTRIES", 2)
    assert "more than 2 entries" in zips.look(make_zip(tmp_path / "many.zip", {f"{i}.mp3": SONG for i in range(3)})).why
    monkeypatch.setattr(zips, "MAX_ENTRIES", 5000)
    monkeypatch.setattr(zips, "MAX_TOTAL", 10)
    assert "would take more than" in zips.look(make_zip(tmp_path / "big.zip", {"01.mp3": SONG})).why
    monkeypatch.setattr(zips, "MAX_TOTAL", 8 << 30)
    bomb = make_zip(tmp_path / "bomb.zip", {"01.mp3": b"\0" * (3 << 20)}, zipfile.ZIP_DEFLATED)
    assert "zip bomb" in zips.look(bomb).why


def test_a_password_protected_entry_refuses_the_zip(tmp_path):
    z = make_zip(tmp_path / "locked.zip", {"01.mp3": SONG})
    raw = bytearray(z.read_bytes())
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):  # set the encrypted flag in the local and the central header
        at = raw.find(sig)
        off = at + (6 if sig == b"PK\x03\x04" else 8)
        raw[off] |= 1
    z.write_bytes(bytes(raw))
    assert "password-protected" in zips.look(z).why


# ---- extracting -----------------------------------------------------------------------------------------------
def test_extract_makes_a_new_folder_named_after_the_zip_and_keeps_the_zip(tmp_path):
    z = make_zip(
        tmp_path / "src" / "Zipped Album.zip", {"Zipped Album/01 Song.mp3": SONG, "Zipped Album/cover.jpg": b"j"}
    )
    before = z.read_bytes()
    said = []
    out = zips.extract(z, tmp_path / "new", said.append)
    assert out == tmp_path / "new" / "Zipped Album" and names(out) == ["01 Song.mp3", "cover.jpg"]
    assert (out / "01 Song.mp3").read_bytes() == SONG and z.read_bytes() == before
    assert "extracted 2 files (1 songs" in said[-1]
    assert not [p for p in (tmp_path / "new").iterdir() if p.name.startswith(zips.TEMP_PREFIX)]


def test_an_existing_folder_is_never_written_over(tmp_path):
    z = make_zip(tmp_path / "Zipped.zip", {"01 Song.mp3": SONG})
    (tmp_path / "new" / "Zipped").mkdir(parents=True)
    (tmp_path / "new" / "Zipped" / "01 Song.mp3").write_bytes(b"mine")
    out = zips.extract(z, tmp_path / "new")
    assert out.name == "Zipped (2)" and (tmp_path / "new" / "Zipped" / "01 Song.mp3").read_bytes() == b"mine"
    assert zips.extract(z, tmp_path / "new").name == "Zipped (3)"


def test_an_entry_that_holds_more_than_it_declares_is_stopped_and_nothing_is_left(tmp_path, monkeypatch):
    z = make_zip(tmp_path / "liar.zip", {"01.mp3": SONG})
    real = zips.look

    def lying(path):
        lk = real(path)
        for info, _ in lk.members:
            info.file_size = 100  # says 100 bytes, holds more
        return lk

    monkeypatch.setattr(zips, "look", lying)
    with pytest.raises((zips.ZipRefused, zipfile.BadZipFile)):  # zipfile's own check may see it first
        zips.extract(z, tmp_path / "new")
    assert list((tmp_path / "new").iterdir()) == []


def test_extract_refuses_a_zip_without_an_album_a_cancel_and_too_little_room(tmp_path, monkeypatch):
    with pytest.raises(zips.ZipRefused, match="no mp3 album"):
        zips.extract(make_zip(tmp_path / "docs.zip", {"a.txt": b"x"}), tmp_path / "new")
    z = make_zip(tmp_path / "Zipped.zip", {"01.mp3": SONG})
    with pytest.raises(zips.ZipRefused, match="cancelled"):
        zips.extract(z, tmp_path / "new", cancelled=lambda: True)
    assert list((tmp_path / "new").iterdir()) == []
    monkeypatch.setattr(zips.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
    with pytest.raises(zips.ZipRefused, match="not enough free space"):
        zips.extract(z, tmp_path / "new")


def test_a_name_that_appears_meanwhile_is_passed_over(tmp_path, monkeypatch):
    z = make_zip(tmp_path / "Zipped.zip", {"01.mp3": SONG})
    real, calls = os.rename, []

    def racing(a, b):
        calls.append(b)
        if len(calls) == 1:
            os.mkdir(b)  # another program made a folder of that name just now
            raise FileExistsError(b)
        return real(a, b)

    monkeypatch.setattr(zips.os, "rename", racing)
    assert zips.extract(z, tmp_path / "new").name == "Zipped (2)" and len(calls) == 2


def test_folder_names_are_safe_for_windows():
    assert zips.folder_name("C:/x/Best Of: Vol. 2.zip") == "Best Of_ Vol. 2"
    assert zips.folder_name("nul.zip") == "_nul" and zips.folder_name("....zip") == "Unzipped"


def test_a_dropped_zip_goes_to_the_incoming_folder_or_pomonas_own(tmp_path):
    lib = tmp_path / "music"
    (lib / "new").mkdir(parents=True)
    config.RULES.write_text(f'{{"library_roots": ["{lib.as_posix()}"]}}', encoding="utf-8")
    assert zips.destination()[0] == config.UNZIPPED and "set an incoming folder" in zips.destination()[1]
    config.save_settings({"file_from": str(lib / "new")})
    assert zips.destination() == (lib / "new", "the incoming folder")


def test_look_cached_reads_a_zip_again_only_once_it_changes(tmp_path, monkeypatch):
    z = make_zip(tmp_path / "a.zip", {"01.mp3": SONG})
    reads = []
    real = zips.look
    monkeypatch.setattr(zips, "look", lambda p: reads.append(p) or real(p))
    zips.look_cached(z)
    zips.look_cached(z)
    assert len(reads) == 1
    make_zip(z, {"01.mp3": SONG, "02.mp3": SONG})
    os.utime(z, (1, 1))
    assert zips.look_cached(z).songs == 2 and len(reads) == 2


def test_album_dirs_is_the_folder_itself_or_the_album_folders_under_it(tmp_path):
    (tmp_path / "one").mkdir()
    (tmp_path / "one" / "01.mp3").write_bytes(SONG)
    assert zips.album_dirs(tmp_path / "one") == [tmp_path / "one"]
    for n in ("A", "B/C"):
        (tmp_path / "many" / n).mkdir(parents=True)
        (tmp_path / "many" / n / "01.mp3").write_bytes(SONG)
    assert zips.album_dirs(tmp_path / "many") == [tmp_path / "many" / "A", tmp_path / "many" / "B" / "C"]


def test_an_entry_is_written_only_up_to_the_size_it_declares(tmp_path):
    import io

    class Liar:
        def open(self, info):
            return io.BytesIO(b"x" * 50)

    info = zipfile.ZipInfo("a.mp3")
    info.file_size = 10
    with pytest.raises(zips.ZipRefused, match="more than it declares"):
        zips._write_member(Liar(), info, tmp_path / "out" / "a.mp3")
