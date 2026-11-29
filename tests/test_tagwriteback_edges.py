"""Edges of tag write-back and restore (tagwriteback.py) beyond tests/test_file_safety.py: APEv2 and ID3v1 tails kept
byte for byte, files that are only a tag, every refusal before anything is written, the read-back check, backup
folder numbering, old backups, and each reason a restore skips a file."""

import hashlib
import json
import runpy
import shutil
import sys

import pytest
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TRCK

from conftest import make_track
from helpers_logic import ape, load_make_fixtures
from pomona.core import fsutil, tagclean, tagwriteback

mf = load_make_fixtures()
AUDIO = mf.frame() * 4
quiet = dict(log=lambda m: None)


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def ape_tail():
    return ape(header=True)


def _song(folder, name, title, tails=b""):
    """A source MP3: an ID3v2 tag, silent frames, and optional tail blocks (APEv2, ID3v1) after the audio."""
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(AUDIO)
    t = ID3()
    t.add(TIT2(encoding=3, text=title))
    t.add(TPE1(encoding=3, text="Example Artist"))
    t.add(TRCK(encoding=3, text="1"))
    t.save(str(p), v2_version=3)
    if tails:
        with open(p, "ab") as f:
            f.write(tails)
    return p


def _clean_copy(src_file, out_dir, title, name=None):
    """What the cleaner leaves: the same audio, a new ID3v2 tag and no tail blocks."""
    out_dir.mkdir(parents=True, exist_ok=True)
    head, audio, _ = tagwriteback.split(src_file.read_bytes())
    p = out_dir / (name or src_file.name)
    p.write_bytes(head + audio)
    t = ID3(str(p))
    t.setall("TIT2", [TIT2(encoding=3, text=title)])
    t.save(str(p), v2_version=3)
    return p


# ---- split, backup and restore of a single file ----------------------------------------------------------------


@pytest.mark.parametrize(
    "front, back",
    [
        (b"", b""),
        (mf.id3v2(64), b""),
        (b"", mf.id3v1()),
        (mf.id3v2(64), mf.id3v1()),
        (mf.id3v2(64), "ape"),
        (mf.id3v2(64), "ape+v1"),
    ],
)
def test_split_takes_every_tag_block_apart(front, back):
    back = {"ape": ape_tail(), "ape+v1": ape_tail() + mf.id3v1()}.get(back, back)
    head, audio, tail = tagwriteback.split(front + AUDIO + back)
    assert (head, audio, tail) == (front, AUDIO, back)


def test_a_file_that_is_only_a_tag_splits_into_its_head():
    tag = mf.id3v2(64)
    assert tagwriteback.split(tag) == (tag, b"", b"")


def test_backup_and_restore_keep_apev2_and_id3v1_tails(tmp_path):
    src = _song(tmp_path / "Album", "01 Song.mp3", "old title", tails=ape_tail() + mf.id3v1())
    original = src.read_bytes()
    blob = tagwriteback.make_backup(original, src.name, source=str(src))
    meta, _head, tail = tagwriteback.read_backup(blob)
    assert meta["tail"] == len(ape_tail()) + 128 and tail.endswith(
        b"TAG" + b"Example Title".ljust(30, b"\0") + bytes(95)
    )
    assert meta["sha256"] == _sha(original) and meta["source"] == str(src)
    cleaned = _clean_copy(src, tmp_path / "clean", "new title").read_bytes()
    assert tagwriteback.restore(blob, cleaned) == original


def test_restore_refuses_other_audio_and_a_tampered_backup():
    src = mf.id3v2(64) + AUDIO + mf.id3v1()
    blob = tagwriteback.make_backup(src, "01 Song.mp3")
    with pytest.raises(ValueError, match="audio changed since the backup"):
        tagwriteback.restore(blob, mf.id3v2(64) + mf.frame() * 5)
    tampered = blob.replace(b"Example Title", b"Exemple Title")
    with pytest.raises(ValueError, match="does not match the original hash"):
        tagwriteback.restore(tampered, src)


def test_backups_from_before_the_rename_still_read():
    blob = tagwriteback.make_backup(mf.id3v2(64) + AUDIO, "01 Song.mp3")
    old = tagwriteback.OLD_MAGICS[0] + blob[len(tagwriteback.MAGIC) :]
    assert tagwriteback.read_backup(old)[0]["file"] == "01 Song.mp3"


@pytest.mark.parametrize(
    "name, safe",
    [
        ("Album One", "Album One"),
        ('A<b>:c"d/e\\f|g?h*', "A_b__c_d_e_f_g_h_"),
        (" trailing dots. ", "trailing dots"),
        ("...", "folder"),
        ("", "folder"),
        ("tab\there", "tab_here"),
    ],
)
def test_backup_folder_names_are_safe_on_windows(name, safe):
    assert tagwriteback._safe(name) == safe


def test_album_folders_are_numbered_past_any_taken_number(tmp_path):
    bk = tmp_path / "job"
    (bk / "02_Album").mkdir(parents=True)
    (bk / "manifest.json").write_text("{}")
    assert tagwriteback._album_dir(bk, tmp_path / "Album").name == "03_Album"  # 02 is taken: skip it
    assert tagwriteback._album_dir(bk, tmp_path / "Album").name == "04_Album"


# ---- write_back refusals: nothing is written --------------------------------------------------------------------


def _album(root, n=3):
    src = root / "Album"
    for i in range(1, n + 1):
        _song(src, f"0{i} Song.mp3", f"old {i}")
    clean = root / "clean"
    for f in sorted(src.glob("*.mp3")):
        _clean_copy(f, clean, f"new {f.name[:2]}")
    return src, clean


def _state(folder):
    return {p.name: _sha(p.read_bytes()) for p in sorted(folder.glob("*.mp3"))}


def test_a_missing_source_stops_before_any_write(tmp_path):
    src, clean = _album(tmp_path)
    before = _state(src)
    (src / "03 Song.mp3").unlink()
    before.pop("03 Song.mp3")
    with pytest.raises(FileNotFoundError, match=r"no source file for 03 Song\.mp3"):
        tagwriteback.write_back(clean, src, tmp_path / "bk", **quiet)
    assert _state(src) == before and not (tmp_path / "bk").exists()


def test_different_audio_stops_before_any_write(tmp_path):
    src, clean = _album(tmp_path)
    before = _state(src)
    p = clean / "03 Song.mp3"
    head, _, _ = tagwriteback.split(p.read_bytes())
    p.write_bytes(head + mf.frame() * 2)
    with pytest.raises(ValueError, match="audio differs"):
        tagwriteback.write_back(clean, src, tmp_path / "bk", **quiet)
    assert _state(src) == before and not (tmp_path / "bk").exists()


def test_a_rename_onto_an_existing_file_is_refused(tmp_path):
    src, clean = _album(tmp_path, n=1)
    (clean / "01 Song.mp3").rename(clean / "01 Song EXPLICIT.mp3")
    shutil.copy(src / "01 Song.mp3", src / "01 Song EXPLICIT.mp3")  # already there beside it
    before = _state(src)
    with pytest.raises(FileExistsError, match="already exists beside"):
        tagwriteback.write_back(clean, src, tmp_path / "bk", names={"01 Song EXPLICIT.mp3": "01 Song.mp3"}, **quiet)
    assert _state(src) == before


def test_unchanged_files_make_no_backup(tmp_path):
    src = tmp_path / "Album"
    _song(src, "01 Song.mp3", "same")
    clean = tmp_path / "clean"
    clean.mkdir()
    shutil.copy(src / "01 Song.mp3", clean / "01 Song.mp3")
    lines = []
    done = tagwriteback.write_back(clean, src, tmp_path / "bk", log=lines.append)
    assert done == [{"file": "01 Song.mp3", "changed": False}] and not (tmp_path / "bk").exists()
    assert lines == ["tags written back to 0 of 1 source files"]


def test_a_write_that_reads_back_wrong_stops_with_what_was_done(tmp_path, monkeypatch):
    src, clean = _album(tmp_path, n=2)
    real = fsutil.atomic_write_bytes

    def corrupt(path, data):
        real(path, data[:-1] + b"\x01" if str(path).endswith("02 Song.mp3") else data)

    monkeypatch.setattr(tagwriteback.fsutil, "atomic_write_bytes", corrupt)
    with pytest.raises(tagwriteback.WriteBackError, match="does not read back") as e:
        tagwriteback.write_back(clean, src, tmp_path / "bk", **quiet)
    assert [(d["file"], d["changed"]) for d in e.value.done] == [("01 Song.mp3", True), ("02 Song.mp3", False)]
    assert len(json.loads((tmp_path / "bk" / "manifest.json").read_text())["files"]) == 2  # both restorable


def test_renamed_files_are_reported(tmp_path):
    src, clean = _album(tmp_path, n=2)
    (clean / "02 Song.mp3").rename(clean / "02 Song EXPLICIT.mp3")
    lines = []
    done = tagwriteback.write_back(
        clean, src, tmp_path / "bk", names={"02 Song EXPLICIT.mp3": "02 Song.mp3"}, log=lines.append
    )
    assert [d.get("renamed_to") for d in done] == [None, "02 Song EXPLICIT.mp3"]
    assert sorted(p.name for p in src.glob("*.mp3")) == ["01 Song.mp3", "02 Song EXPLICIT.mp3"]
    assert "2 of 2 source files, 1 renamed (02 Song EXPLICIT.mp3); old tags saved in" in lines[0]
    m = json.loads((tmp_path / "bk" / "manifest.json").read_text())
    assert m["version"] == 1 and m["files"][1]["renamed_to"].endswith("02 Song EXPLICIT.mp3")
    assert m["files"][0]["tagbak"].replace("\\", "/") == "01_Album/01 Song.mp3.tagbak"


# ---- finding and restoring --------------------------------------------------------------------------------------


def test_find_entries_by_uid_folder_or_music_folder(tmp_path):
    src, clean = _album(tmp_path, n=2)
    root = tmp_path / "tag_backups"
    tagwriteback.write_back(clean, src, root / "20261128_010000_aaaaaa", **quiet)
    for f in sorted(clean.glob("*.mp3")):  # a second job later on the same files
        t = ID3(str(f))
        t.setall("TALB", [TALB(encoding=3, text="Album One")])
        t.save(str(f), v2_version=3)
    tagwriteback.write_back(clean, src, root / "20261128_020000_bbbbbb", **quiet)
    assert len(tagwriteback.find_entries("20261128_010000_aaaaaa", root)) == 2
    newest = tagwriteback.find_entries(src, root)
    assert {e["job"] for e in newest} == {"20261128_020000_bbbbbb"} and len(newest) == 2
    (tmp_path / "Empty").mkdir()
    assert tagwriteback.find_entries(tmp_path / "Empty", root) == []  # a folder never written back
    with pytest.raises(FileNotFoundError):
        tagwriteback.find_entries(tmp_path / "nowhere", root)
    assert tagwriteback._entries(tmp_path) == []


def test_restore_only_one_file(tmp_path):
    src, clean = _album(tmp_path)
    before = _state(src)
    bk = tmp_path / "bk"
    tagwriteback.write_back(clean, src, bk, **quiet)
    out = tagwriteback.restore_entries(tagwriteback.find_entries(bk, tmp_path), only="02 Song.mp3", apply=True, **quiet)
    assert [r["action"] for r in out] == ["restore"]
    now = _state(src)
    assert now["02 Song.mp3"] == before["02 Song.mp3"] and now["01 Song.mp3"] != before["01 Song.mp3"]


def test_restore_skips_missing_files_and_backups_that_dont_rebuild(tmp_path):
    src, clean = _album(tmp_path, n=2)
    bk = tmp_path / "bk"
    tagwriteback.write_back(clean, src, bk, **quiet)
    (src / "01 Song.mp3").unlink()
    entries = tagwriteback.find_entries(bk, tmp_path)
    entries[1]["sha256_before"] = "0" * 64  # a manifest that disagrees with the backup
    lines = []
    out = tagwriteback.restore_entries(entries, apply=True, log=lines.append)
    assert [(r["action"], r["why"]) for r in out] == [
        ("skip", "the file isn't there any more"),
        ("skip", "the backup doesn't rebuild the file as it was"),
    ]
    assert lines == ["restored 0 of 2 file(s)"]


def test_restore_wont_rename_back_over_a_new_file(tmp_path):
    src, clean = _album(tmp_path, n=1)
    (clean / "01 Song.mp3").rename(clean / "01 Song EXPLICIT.mp3")
    bk = tmp_path / "bk"
    tagwriteback.write_back(clean, src, bk, names={"01 Song EXPLICIT.mp3": "01 Song.mp3"}, **quiet)
    _song(src, "01 Song.mp3", "a new file with the old name")
    with pytest.raises(FileExistsError, match="exists again beside"):
        tagwriteback.restore_entries(tagwriteback.find_entries(bk, tmp_path), apply=True, **quiet)


def test_legacy_backups_restore_renamed_files_too(tmp_path):
    src = tmp_path / "Album"
    f = _song(src, "01 Song.mp3", "old")
    original = f.read_bytes()
    old = tmp_path / "tag_backup_20261127_000000"
    old.mkdir()
    (old / "01 Song.mp3.tagbak").write_bytes(
        tagwriteback.make_backup(original, "01 Song.mp3", renamed_to="01 Song EXPLICIT.mp3")
    )
    cleaned = _clean_copy(f, tmp_path / "clean", "new").read_bytes()
    f.unlink()
    (src / "01 Song EXPLICIT.mp3").write_bytes(cleaned)
    entries = tagwriteback.legacy_entries(old, src)
    assert entries[0]["renamed_to"].endswith("01 Song EXPLICIT.mp3") and entries[0]["sha256_after"] is None
    out = tagwriteback.restore_entries(entries, apply=True, **quiet)
    assert out[0]["action"] == "restore" and (src / "01 Song.mp3").read_bytes() == original
    assert not (src / "01 Song EXPLICIT.mp3").exists()


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_command_line_entry_point(tmp_path, monkeypatch, capsys):
    src, clean = _album(tmp_path, n=1)
    monkeypatch.setattr(sys, "argv", ["tagwriteback", str(clean), str(src), str(tmp_path / "bk")])
    runpy.run_module("pomona.core.tagwriteback", run_name="__main__")
    assert "tags written back to 1 of 1 source files" in capsys.readouterr().out
    assert str(ID3(str(src / "01 Song.mp3"))["TIT2"]) == "new 01"


def test_split_agrees_with_the_cleaners_audio_region():
    b = mf.id3v2(64) + AUDIO + ape_tail() + mf.id3v1()
    assert tagwriteback.split(b)[1] == tagclean.audio_region(b) == AUDIO


def test_make_track_files_round_trip(tmp_path):
    """The suite's silent fixture (an ID3v2.4 file with an ID3v1 tail) round-trips through backup and restore."""
    p = make_track(tmp_path / "a", "01.mp3", [TIT2(encoding=3, text="x")], v2_version=4, id3v1=True)
    b = p.read_bytes()
    assert tagwriteback.restore(tagwriteback.make_backup(b, p.name), b) == b


def test_a_file_with_two_id3v1_blocks_round_trips(tmp_path):
    p = make_track(tmp_path / "a", "01.mp3", [TIT2(encoding=3, text="x")], v2_version=3, id3v1=True)
    b = p.read_bytes()
    b = b[:-128] + b"TAG" + b"\0" * 125 + b[-128:]
    head, audio, tail = tagwriteback.split(b)
    assert len(tail) == 256 and audio == tagclean.audio_region(b)
    assert tagwriteback.restore(tagwriteback.make_backup(b, p.name), head + audio) == b  # tags gone, audio kept


# ---- sizes before a write-back (tagwriteback.sizes_before) -------------------------------------------------------


def _backup(root, uid, name, src):
    d = root / uid / "01_Album"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.tagbak").write_bytes(tagwriteback.make_backup(src, name))


def test_sizes_before_maps_the_audio_to_each_size_the_file_had(tmp_path):
    p = _song(tmp_path / "src", "01 One.mp3", "One")
    first = p.read_bytes()
    t = ID3(str(p))
    t.add(TALB(encoding=3, text="A much longer album name than before"))
    t.save(str(p), v2_version=3)
    second = p.read_bytes()
    root = tmp_path / "tag_backups"
    _backup(root, "20261128_1", "01 One.mp3", first)
    _backup(root, "20261128_2", "01 One.mp3", second)
    (root / "20261128_2" / "01_Album" / "junk.tagbak").write_bytes(b"not a backup")
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    audio = tagwriteback.audio_sha(first)
    assert audio == tagwriteback.audio_sha(second) == _sha(AUDIO)
    assert tagwriteback.sizes_before(root) == {audio: {len(first), len(second)}}
    assert tagwriteback.sizes_before(tmp_path / "none yet") == {}


def test_sizes_before_reads_old_and_long_headers_and_sees_a_changed_backup(tmp_path):
    root = tmp_path / "tag_backups"
    p = _song(tmp_path / "src", "01 One.mp3", "One")
    src = p.read_bytes()
    blob = tagwriteback.make_backup(src, "x" * 9000 + ".mp3")  # a header past the first read
    old = tagwriteback.OLD_MAGICS[0] + blob[len(tagwriteback.MAGIC) :]
    (root / "u1" / "01_A").mkdir(parents=True)
    (root / "u1" / "01_A" / "long.tagbak").write_bytes(blob)
    (root / "u1" / "01_A" / "old.tagbak").write_bytes(old)
    assert tagwriteback.sizes_before(root) == {_sha(AUDIO): {len(src)}}
    other = AUDIO + mf.frame()
    (root / "u1" / "01_A" / "old.tagbak").write_bytes(tagwriteback.make_backup(b"ID3" + bytes(7) + other, "b.mp3"))
    got = tagwriteback.sizes_before(root)
    assert got == {_sha(AUDIO): {len(src)}, _sha(other): {10 + len(other)}}
    (root / "u1" / "01_A" / "long.tagbak").write_bytes(tagwriteback.MAGIC + b"{broken")
    assert tagwriteback.sizes_before(root) == {_sha(other): {10 + len(other)}}
    assert tagwriteback.read_meta(root / "missing.tagbak") is None
