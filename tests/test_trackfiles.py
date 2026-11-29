"""The job's store of MP3s (core/trackfiles.py, WP15): each file read once and kept while it fits in the budget, what
is worked out from it kept for the whole job, and the write-back taking the cleaned copies from it while still
reading every source from disk."""

import os

import pytest

from pomona.core import mp3info, tagwriteback, trackfiles
from pomona.core.trackfiles import TrackFiles
from sim import album_folder, jpeg


@pytest.fixture
def reads(monkeypatch):
    """Every whole-file read the store makes, by file name."""
    seen, real = [], trackfiles.read

    def counted(path):
        seen.append(os.path.basename(path))
        return real(path)

    monkeypatch.setattr(trackfiles, "read", counted)
    return seen


@pytest.fixture
def two(tmp_path):
    folder = album_folder(tmp_path / "Album One", ["First Song", "Second Song"], cover=jpeg((60, 60)))
    return sorted(folder.glob("*.mp3"))


def test_a_file_is_read_once_and_what_is_worked_out_from_it_is_kept(two, reads):
    a, _ = two
    files = TrackFiles()
    assert files.data(a) == a.read_bytes() and files.load(a) is files.data(a)
    assert files.info(a) == mp3info.analyse(a) and files.cover(a) == jpeg((60, 60))
    assert str(files.id3(a)["TIT2"]) == "First Song" and files.size(a) == a.stat().st_size
    assert reads == [a.name] and files.held == a.stat().st_size


def test_a_file_that_does_not_fit_is_read_each_time_but_never_kept(two, reads):
    a, b = two
    files = TrackFiles(keep=a.stat().st_size)
    files.data(a)
    assert files.load(b) is None and files.kept(b) is None  # no room: a tag reader reads just the tag itself
    assert files.data(b) == b.read_bytes() and files.data(b) == b.read_bytes()
    assert files.cover(b) == jpeg((60, 60))  # from the tag on disk
    assert reads == [a.name, b.name, b.name] and files.held == a.stat().st_size
    files.drop(a)
    assert files.held == 0 and files.load(b) is not None


def test_bytes_the_job_wrote_are_kept_and_replace_what_was_worked_out_before(two, tmp_path, reads):
    a, b = two
    files = TrackFiles()
    out = tmp_path / "out.mp3"
    out.write_bytes(a.read_bytes())
    assert files.info(out) == mp3info.analyse(a)
    out.write_bytes(b.read_bytes())
    files.put(out, b.read_bytes())
    assert files.info(out) == mp3info.analyse(b) and files.kept(out) == b.read_bytes()
    none = TrackFiles(keep=0)
    none.put(out, b.read_bytes())  # no room: its analysis is worked out at once instead
    assert none.kept(out) is None and none.info(out) == mp3info.analyse(b)
    assert reads == [out.name]  # only the first analysis read a file


def test_a_copy_reads_its_source_once_and_keeps_its_times(two, tmp_path, reads):
    a, _ = two
    os.utime(a, (1_700_000_000, 1_700_000_000))
    files = TrackFiles()
    dst = tmp_path / "stage" / a.name
    dst.parent.mkdir()
    files.copy(a, dst)
    assert dst.read_bytes() == a.read_bytes() and dst.stat().st_mtime == a.stat().st_mtime
    assert files.kept(a) is None and files.kept(dst) == a.read_bytes() and reads == [a.name]


def _write_back_setup(tmp_path, untidy=True):
    from pomona.core import albumcheck, tagclean

    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"], untidy=untidy)
    files = TrackFiles()
    rules = {"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}
    opts, _ = albumcheck.decide(src, rules, cache_dir=tmp_path / "cache", log=lambda m: None, store=files)
    rep = tagclean.clean_album(src, tmp_path / "work", opts, files)
    return src, tmp_path / "work", files, {t["out_file"]: t["file"] for t in rep["tracks"]}


def test_the_write_back_takes_the_cleaned_copies_from_memory_and_the_sources_from_disk(tmp_path, reads):
    src, work, files, names = _write_back_setup(tmp_path)
    assert reads == ["01 First Song.mp3", "02 Second Song.mp3"]  # the checks' reads; the cleaner read nothing
    reads.clear()
    done = tagwriteback.write_back(work, src, tmp_path / "bk", names=names, log=lambda m: None, files=files)
    assert [d["verified"] for d in done] == [True, True]
    assert reads == ["01 First Song.mp3", "02 Second Song.mp3"]  # each source, from disk
    assert [p.read_bytes() for p in sorted(src.glob("*.mp3"))] == [p.read_bytes() for p in sorted(work.glob("*.mp3"))]


def test_a_cleaned_copy_not_in_memory_is_read_again_and_must_be_the_one_checked(tmp_path, monkeypatch):
    src, work, _files, names = _write_back_setup(tmp_path)
    real = tagwriteback._album_dir

    def then_change(backup_dir, source_dir):  # runs after every file is checked, before any is written
        f = work / "02 Second Song.mp3"
        f.write_bytes(f.read_bytes() + b"\0")
        return real(backup_dir, source_dir)

    monkeypatch.setattr(tagwriteback, "_album_dir", then_change)
    before = {p.name: p.read_bytes() for p in src.glob("*.mp3")}
    with pytest.raises(tagwriteback.WriteBackError, match="the cleaned copy changed after it was checked") as e:
        tagwriteback.write_back(work, src, tmp_path / "bk", names=names, log=lambda m: None, files=TrackFiles(keep=0))
    assert [(d["file"], d["changed"]) for d in e.value.done] == [
        ("01 First Song.mp3", True),
        ("02 Second Song.mp3", False),
    ]
    assert (src / "02 Second Song.mp3").read_bytes() == before["02 Second Song.mp3"]
