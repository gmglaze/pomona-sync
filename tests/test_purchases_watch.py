"""Store purchases, the part that watches (owner, 17 Dec 2026): where the folders are by default and how they are
chosen, what the cheap deep watch takes and never takes, how fast a look at a big folder is, what a store file says
(read with no network and no real store file), and that a plugin switched off watches nothing."""

from __future__ import annotations

import os
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers_purchases import ARTIST, ffmpeg, settings, store_m4a, store_mp3
from pomona.core.boughtsong import CLEAN, EXPLICIT, NONE, UNKNOWN
from pomona.plugins import registry
from pomona.plugins.purchases import Purchases, deepwatch, folders, reader, state
from pomona.plugins.purchases.deepwatch import DeepWatch

NOW = 1_800_000_000.0


# ---- the folders ---------------------------------------------------------------------------------------------------
def test_the_default_folders_are_itunes_media_in_music_and_downloads(monkeypatch, tmp_path):
    monkeypatch.setattr(folders, "known", lambda name: tmp_path / name)
    assert folders.defaults() == [tmp_path / "Music" / "iTunes" / "iTunes Media", tmp_path / "Downloads"]
    assert folders.default_text().splitlines() == [str(p) for p in folders.defaults()]
    s = next(x for x in Purchases.settings if x.key == "folders")
    assert s.kind == "lines" and s.check(s.default)  # what it starts at is a value the setting takes


def test_without_windows_known_folders_the_fallback_is_under_home(monkeypatch):
    monkeypatch.setattr(folders, "_windows_known", lambda guid: "")
    assert folders.known("Music") == Path.home() / "Music" and folders.known("Downloads") == Path.home() / "Downloads"


def test_windows_known_folders_win_when_windows_says_where(monkeypatch):
    monkeypatch.setattr(folders, "_windows_known", lambda guid: r"D:\Moved\Music")
    assert folders.known("Music") == Path(r"D:\Moved\Music")


def test_a_blank_setting_means_the_defaults_and_a_chosen_one_replaces_them(monkeypatch, tmp_path):
    monkeypatch.setattr(folders, "known", lambda name: tmp_path / name)
    assert folders.chosen("") == folders.defaults() and folders.chosen(None) == folders.defaults()
    got = folders.chosen(f"# my own\n{tmp_path / 'Amazon'}\n\n{tmp_path / 'Amazon'}\n  {tmp_path / 'iTunes'}  \n")
    assert got == [tmp_path / "Amazon", tmp_path / "iTunes"]  # the note and the repeat are left out


# ---- what the watch takes ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name,takes",
    [
        ("01 Song.m4a", True), ("Song.MP3", True), ("a.flac", True), ("album.zip", True), ("a.ogg", True),
        ("Song.m4p", False), ("Song.mp3.part", False), ("Song.crdownload", False), ("x.tmp", False),
        ("song.download", False), (".hidden.mp3", False), ("~$x.mp3", False), ("cover.jpg", False), ("a.txt", False),
    ],
)  # fmt: skip
def test_the_files_the_watch_takes_and_never_takes(name, takes):
    assert deepwatch.takes(name) is takes


def test_the_folders_the_watch_skips():
    assert deepwatch.skips_folder("_to_delete", "x") and deepwatch.skips_folder(".git", "x")
    assert deepwatch.skips_folder("Automatically Add to iTunes", "iTunes Media")
    assert deepwatch.skips_folder("Downloads", "iTunes Media") and not deepwatch.skips_folder("Downloads", "Me")
    assert not deepwatch.skips_folder("Artist", "Music")


def make(path: Path, size=100, when: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    if when is not None:
        os.utime(path, (when, when))
    return path


def settle(w: DeepWatch, now: float) -> list:
    """Two looks far enough apart for a file to count as settled; the second's answer."""
    w.every = 0
    w.look(now)
    return w.look(now + 10)


def test_a_new_file_deep_in_itunes_media_is_found_once_it_has_settled(tmp_path):
    f = make(tmp_path / "Music" / "Artist" / "Album" / "01 Song.m4a")
    w = DeepWatch(tmp_path, since=time.time() - 60, every=0)
    assert w.look(NOW) == []  # seen, not settled yet
    got = w.look(NOW + 10)
    assert [s.path for s in got] == [str(f)] and got[0].root == str(tmp_path) and got[0].size == 100
    assert w.look(NOW + 20) == []  # told once


def test_a_file_that_changes_waits_to_settle_again_and_is_told_again_once(tmp_path):
    f = make(tmp_path / "a.mp3")
    w = DeepWatch(tmp_path, since=time.time() - 60, every=0)
    assert [s.path for s in settle(w, NOW)] == [str(f)]
    f.write_bytes(b"y" * 200)
    assert w.look(NOW + 30) == []
    assert [s.size for s in w.look(NOW + 40)] == [200]


def by_mtime(monkeypatch):
    """The test's own creation times: Windows keeps a file's real creation time, which os.utime can't set back, so the
    tests that make an old library read the modification time (which it can) as when the file appeared."""
    monkeypatch.setattr(deepwatch, "created", lambda st: float(st.st_mtime))


def test_a_file_older_than_the_switch_on_time_is_never_taken(tmp_path, monkeypatch):
    by_mtime(monkeypatch)
    old = time.time() - 3 * 86400
    make(tmp_path / "Artist" / "old.m4a", when=old)
    os.utime(tmp_path / "Artist", (old, old))
    os.utime(tmp_path, (old, old))
    w = DeepWatch(tmp_path, since=time.time() - 3600, every=0)
    assert settle(w, NOW) == [] and w.seen >= 2


@pytest.mark.skipif(sys.platform != "win32", reason="creation times as Windows keeps them")
def test_on_windows_a_file_copied_in_with_an_old_modification_time_is_new(tmp_path):
    old = time.time() - 3 * 86400
    f = make(tmp_path / "Artist" / "copied in.m4a", when=old)  # created now, modified long ago (a copy keeps that)
    w = DeepWatch(tmp_path, since=time.time() - 3600, every=0)
    assert [s.path for s in settle(w, NOW)] == [str(f)]


def test_partials_m4p_and_skipped_folders_are_never_taken(tmp_path):
    for n in (
        "a.mp3.part",
        "b.m4p",
        "c.crdownload",
        "_to_delete/d.mp3",
        "Automatically Add to iTunes/e.m4a",
        ".x/f.mp3",
    ):
        make(tmp_path / n)
    good = make(tmp_path / "ok.mp3")
    w = DeepWatch(tmp_path, since=time.time() - 60, every=0)
    assert [s.path for s in settle(w, NOW)] == [str(good)]


def test_itunes_own_downloads_folder_is_skipped_but_not_other_downloads(tmp_path):
    make(tmp_path / "iTunes Media" / "Downloads" / "waiting.m4a")
    other = make(tmp_path / "Downloads" / "x.m4a")
    w = DeepWatch(tmp_path, since=time.time() - 60, every=0)
    assert [s.path for s in settle(w, NOW)] == [str(other)]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need rights on Windows")
def test_a_link_to_a_folder_is_not_followed(tmp_path):
    real = tmp_path / "elsewhere"
    make(real / "x.mp3")
    watched = tmp_path / "w"
    watched.mkdir()
    (watched / "link").symlink_to(real, target_is_directory=True)
    w = DeepWatch(watched, since=time.time() - 60, every=0)
    assert settle(w, NOW) == []


def test_a_folder_that_is_not_there_is_missing_never_an_error(tmp_path):
    w = DeepWatch(tmp_path / "nope", since=0, every=0)
    assert w.look(NOW) == [] and w.missing is True


def test_a_deep_folder_is_looked_at_no_more_often_than_every(tmp_path):
    here = tmp_path / "watched"
    make(here / "a.mp3")
    w = DeepWatch(here, since=time.time() - 60, every=60)
    w.look(NOW)
    assert w.seen == 1
    make(here / "b.mp3")
    w.look(NOW + 5)  # too soon: not even listed
    assert w.seen == 1
    w.look(NOW + 61)
    assert w.seen == 2


def test_the_deep_watch_stays_quick_on_20000_entries_and_stats_no_old_file(tmp_path, monkeypatch, capsys):
    """An old library: 100 artist folders of 10 albums of 20 songs (20,000 files, 1,100 folders) all older than the
    switch-on time. A look lists the folders and stats no file (only a folder changed since then has its files
    stat'ed)."""
    old = time.time() - 30 * 86400
    root = tmp_path / "iTunes Media"
    for a in range(100):
        for b in range(10):
            d = root / f"Artist {a:03d}" / f"Album {b}"
            d.mkdir(parents=True)
            for n in range(20):
                (d / f"{n:02d} Song.m4a").write_bytes(b"")
                os.utime(d / f"{n:02d} Song.m4a", (old, old))
            os.utime(d, (old, old))
        os.utime(root / f"Artist {a:03d}", (old, old))
    os.utime(root, (old, old))
    w = DeepWatch(root, since=time.time() - 3600, every=0)
    looked: list[int] = []
    monkeypatch.setattr(deepwatch, "created", lambda st: looked.append(1) or float(st.st_mtime))  # see by_mtime
    start = time.perf_counter()
    got = w.look(NOW)
    took = time.perf_counter() - start
    assert got == [] and w.seen >= 20_000
    assert len(looked) == 1101  # a folder's own time each; not one of the 20,000 files was looked at
    assert took < 3.0, f"one look at 20,000 entries took {took:.2f} s"
    print(f"deep watch: one look at {w.seen} entries took {took * 1000:.0f} ms")
    # a new file in one album is found, and only that album's files are stat'ed
    new = root / "Artist 007" / "Album 3" / "99 New.m4a"
    new.write_bytes(b"x")
    w2 = DeepWatch(root, since=time.time() - 3600, every=0)
    w2.look(NOW)
    assert [s.path for s in w2.look(NOW + 10)] == [str(new)]


# ---- reading a store file ------------------------------------------------------------------------------------------
def test_an_amazon_mp3_is_read_by_its_tags_and_comment_and_nothing_of_the_account(tmp_path):
    f = store_mp3(tmp_path / "04 Rude Song [Clean].mp3", title="Rude Song [Clean]", comment="Amazon.com Song ID: 2468")
    got = reader.read(str(f), str(f))
    s = got.song
    assert (s.title, s.artist, s.album, s.track, s.store) == (
        "Rude Song [Clean]",
        ARTIST,
        "Single Version",
        1,
        "amazon",
    )
    assert s.amazon_id == "2468" and s.explicitness == UNKNOWN and abs(s.seconds - 1.5) < 0.1
    assert "buyer-account-id" not in repr(s) and "A Buyer" not in repr(s) and "2026-12-17" not in repr(s)


def test_a_plain_mp3_is_the_other_store_and_its_advisory_tag_is_read(tmp_path):
    from mutagen.id3 import ID3, TXXX

    f = store_mp3(tmp_path / "a.mp3", title="Some Song")
    t = ID3(f)
    t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="1"))
    t.save(f, v2_version=3)
    s = reader.read(str(f), str(f)).song
    assert s.store == "other" and s.explicitness == EXPLICIT


def test_a_file_that_is_no_song_is_not_read(tmp_path):
    f = tmp_path / "notes.mp3"
    f.write_bytes(b"hello" * 50)
    assert reader.read(str(f), str(f)) is None
    assert reader.read_all(f) == ([], 1)


@pytest.mark.skipif(ffmpeg() is None, reason="needs ffmpeg to make a small AAC")
@pytest.mark.parametrize("rating,said", [(2, CLEAN), (1, EXPLICIT), (4, EXPLICIT), (0, NONE)])
def test_an_itunes_purchase_is_read_by_its_apple_ids_and_rating_never_its_account(tmp_path, rating, said):
    f = store_m4a(tmp_path / "01 Song.m4a", rating=rating, track_id=111, album_id=222)
    got = reader.read(str(f), str(f))
    s = got.song
    assert s.store == "itunes" and (s.apple_track, s.apple_album) == (111, 222) and s.explicitness == said
    assert s.title == "Rude Song" and s.album_artist == ARTIST and s.track == 1
    assert got.estimated is False and got.rate > 0 and got.channels > 0
    assert "buyer-account-id" not in repr(got) and "A Buyer" not in repr(got)


@pytest.mark.skipif(ffmpeg() is None, reason="needs ffmpeg to make a small AAC")
def test_an_itunes_purchase_without_ids_is_another_stores(tmp_path):
    f = store_m4a(tmp_path / "x.m4a")
    assert reader.read(str(f), str(f)).song.store == "other"


def test_a_zip_is_read_member_by_member_and_counts_every_audio_file(tmp_path):
    a, b = store_mp3(tmp_path / "a.mp3", title="One"), store_mp3(tmp_path / "b.mp3", title="Two")
    z = tmp_path / "album.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(a, "Album/01 One.mp3")
        zf.write(b, "Album/02 Two.mp3")
        zf.writestr("Album/03 Broken.mp3", b"junk" * 100)
        zf.writestr("Album/folder.jpg", b"x")
        zf.writestr("__MACOSX/Album/._01 One.mp3", b"x")
    got, total = reader.read_all(z)
    assert [r.song.member for r in got] == ["Album/01 One.mp3", "Album/02 Two.mp3"] and total == 3
    assert all(r.song.path == str(z) for r in got)


def test_a_zip_that_is_not_a_zip_gives_nothing(tmp_path):
    f = tmp_path / "x.zip"
    f.write_bytes(b"not a zip")
    assert reader.read_all(f) == ([], 0)


# ---- the plugin: watching, status, and off -------------------------------------------------------------------------
def host(tmp_path, folders_text: str):
    submitted = []
    return SimpleNamespace(
        state_dir=tmp_path / "state",
        settings={"folders": folders_text, "after": "to_delete"},
        submit=lambda fn, key: submitted.append(key) or True,
        submitted=submitted,
    )


def test_the_watch_hands_each_new_settled_file_off_once_and_remembers_what_it_was_asked(tmp_path, monkeypatch):
    dl = tmp_path / "dl"
    make(dl / "Rude Song.mp3")
    h = host(tmp_path, str(dl))
    p = Purchases()
    monkeypatch.setattr(
        deepwatch.DeepWatch, "look", lambda self, now=None: [deepwatch.Seen(str(dl / "x.mp3"), 1, 1.0, str(dl))]
    )
    assert p.watch(h) == [] and len(h.submitted) == 1 and h.submitted[0].startswith("bought|")
    state.mark(h.state_dir, f"{dl / 'x.mp3'}|1|1", "left")
    h.submitted.clear()
    p.watch(h)
    assert h.submitted == []  # a file asked about before is not asked again


def test_since_is_remembered_so_old_files_stay_old_after_a_restart(tmp_path):
    h = host(tmp_path, "")
    first = state.since(h.state_dir, "k", 1000.0)
    assert first == 1000.0 and state.since(h.state_dir, "k", 5000.0) == 1000.0


def test_status_says_what_is_watched_and_what_is_not_found(tmp_path):
    here = tmp_path / "here"
    here.mkdir()
    st = Purchases().status(host(tmp_path, f"{here}\n{tmp_path / 'gone'}"))
    assert str(here) in st.line and f"not found: {tmp_path / 'gone'}" in st.line


def test_a_plugin_switched_off_watches_nothing(tmp_path):
    settings(explicit={})  # Store purchases is not switched on
    assert registry.REGISTRY.get("purchases") is not None
    assert "purchases" not in [p.id for p, _c in registry.enabled()]
    settings(explicit={}, purchases={"folders": str(tmp_path)})
    assert "purchases" in [p.id for p, _c in registry.enabled()]


def test_it_is_hands_off_by_default_and_asks_nothing_unless_a_song_is_unsure():
    from pomona.plugins.registry import config_of

    assert config_of(Purchases()).hands_off is True


def test_the_plugin_describes_itself_and_its_modules_import():
    p = Purchases()
    assert p.id == "purchases" and p.part_of_pomona and p.selfcheck() == []
    assert [s.key for s in p.settings] == ["folders", "after"]
    assert [c[0] for c in next(s for s in p.settings if s.key == "after").choices] == ["to_delete", "leave"]
