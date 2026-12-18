"""The Archive plugin's index of the archive folder (pomona/plugins/archive/index.py, tags.py, onipod.py, api.py): its
tag reader that never reads past the start of a file, the index built in pieces and resumed, kept current only where a
folder changed, a folder that is gone dropped, folders left out, an archive that can't be reached keeping what it has,
which of its albums and songs the iPod has, and the routes that give the window all of it. Offline: the archive is a
folder of the test's own, the iPod's library a snapshot written by hand."""

import json
import os
import shutil
import time
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TXXX

from conftest import jpeg, make_track
from pomona import config
from pomona.devices import store
from pomona.plugins import REGISTRY
from pomona.plugins.archive import Archive, index, onipod, tags, worker
from pomona.plugins.archive.pairs import Pairs
from sim.media import song_frames

pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

OUT = index.left_out(index.DEFAULT_LEFT_OUT)


def _album(folder: Path, artist: str, album: str, titles=("One", "Two", "Three"), cover=True, year=2020, genre="Pop"):
    """An album folder of silent songs with tags (and a cover on each)."""
    for n, t in enumerate(titles, 1):
        make_track(
            folder, f"{n:02d} {t}.mp3",
            song_frames(t, artist, album, artist, n, genre=genre, year=year, cover=jpeg((900, 900)) if cover else None),
        )  # fmt: skip
    return folder


@pytest.fixture
def archive(tmp_path):
    """An archive folder with a few albums, one in a folder that is left out, and the index's own folder."""
    root = tmp_path / "nas" / "Music"
    _album(root / "Pop" / "Artist A" / "Album One", "Artist A", "Album One")
    _album(root / "Club" / "Artist B" / "Album Two", "Artist B", "Album Two", ("Alpha", "Beta"), cover=False)
    _album(root / "Pop" / "Artist A" / "Album Three", "Artist A", "Album Three", ("Solo",))
    _album(root / "_new" / "Pending" / "Album New", "Artist N", "Album New")
    _album(root / "e-Books" / "A Book", "Author", "A Book")
    return root, index.Index(tmp_path / "state")


def _titles(idx):
    with idx.connect() as con:
        return sorted(r[0] for r in con.execute("select album from albums"))


class Counting:
    """A stand-in for tags.read that counts which files were read."""

    def __init__(self, monkeypatch):
        self.files: list[str] = []
        real = tags.read

        def read(path, size=None, want_picture=False):
            self.files.append(Path(path).name)
            return real(path, size, want_picture)

        monkeypatch.setattr(tags, "read", read)


# ---- the tag reader ------------------------------------------------------------------------------------------------
def test_a_song_is_read_from_its_tag_and_first_frame_like_mutagen_reads_it(tmp_path):
    from mutagen.mp3 import MP3

    p = make_track(
        tmp_path, "a.mp3", song_frames("Hello", "Someone", "The Album", "Album Artist", 7, genre="Rap", year=2019)
    )
    got = tags.read(p)
    assert (got.title, got.artist, got.album, got.album_artist) == ("Hello", "Someone", "The Album", "Album Artist")
    assert (got.track, got.year, got.genre, got.disc, got.mark) == (7, 2019, "Rap", 0, 0)
    assert abs(got.ms - MP3(p).info.length * 1000) < 60


def test_explicit_and_clean_come_from_the_title_marker_or_itunes_advisory(tmp_path):
    def song(title, adv=None):
        frames = [TIT2(encoding=3, text=title), TPE1(encoding=3, text="A"), TALB(encoding=3, text="B")]
        if adv:
            frames.append(TXXX(encoding=3, desc="ITUNESADVISORY", text=adv))
        return tags.read(make_track(tmp_path, f"{len(title)}{adv}.mp3", frames))

    assert song("Bad Song EXPLICIT").mark == 1 and song("Nice Song CLEAN").mark == 2
    assert song("Plain Song", "1").mark == 1 and song("Plain Song", "2").mark == 2
    assert song("Plain Song", "0").mark == 0


def _v22(path: Path, frames: dict[str, str]) -> Path:
    """The silent song with a hand-made ID3v2.2 tag (three-letter frames), which mutagen can read but not write."""
    body = b""
    for name, text in frames.items():
        data = b"\x00" + text.encode("latin-1")
        body += name.encode() + len(data).to_bytes(3, "big") + data
    size = len(body)
    sync = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
    audio = make_track(path.parent, "plain.mp3").read_bytes()
    start = 10 + ((audio[6] << 21) | (audio[7] << 14) | (audio[8] << 7) | audio[9]) if audio[:3] == b"ID3" else 0
    path.write_bytes(b"ID3\x02\x00\x00" + sync + body + audio[start:])
    return path


def test_tags_the_reader_does_not_follow_are_read_by_mutagen_from_the_tag_region_alone(tmp_path):
    old = _v22(
        tmp_path / "old.mp3",
        {"TT2": "Old Style", "TP1": "Artist", "TAL": "Album", "TP2": "Album Artist", "TRK": "3/9", "TYE": "2001"},
    )
    got = tags.read(old)
    assert (got.title, got.artist, got.album, got.album_artist, got.track, got.year) == (
        "Old Style",
        "Artist",
        "Album",
        "Album Artist",
        3,
        2001,
    )
    assert got.ms > 1000  # its length still from the audio's first frame
    unsync = make_track(tmp_path, "unsync.mp3", song_frames("Whole Tag Unsynchronised", "A", "B", "C", 1))
    raw = bytearray(unsync.read_bytes())
    raw[5] |= 0x80  # the header's unsynchronisation flag: the reader leaves such a tag to mutagen
    unsync.write_bytes(bytes(raw))
    assert tags.read(unsync).title == "Whole Tag Unsynchronised"
    assert tags.read(make_track(tmp_path, "bare.mp3")).title == ""  # no tag at all: no tags, the length alone


class _Counter:
    """A file object that counts the bytes read through it."""

    total = 0

    def __init__(self, path, mode="rb"):
        self.f = open(path, mode)  # noqa: SIM115 - closed by __exit__

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def read(self, n=-1):
        b = self.f.read(n)
        _Counter.total += len(b)
        return b

    def seek(self, *a):
        return self.f.seek(*a)

    def tell(self):
        return self.f.tell()


def test_only_the_start_of_a_file_is_read_never_its_cover_or_audio(tmp_path, monkeypatch):
    big = jpeg((2400, 2400), (10, 200, 30))
    p = make_track(tmp_path, "big.mp3", song_frames("Big", "Artist", "Album", "Album Artist", 1, cover=big), repeat=400)
    assert p.stat().st_size > 1_500_000 and len(big) > 20_000
    monkeypatch.setattr(tags, "OPEN", _Counter)
    _Counter.total = 0
    got = tags.read(p, p.stat().st_size)
    assert got.title == "Big" and got.ms > 1000  # its length from the Xing header just after the tag
    assert _Counter.total < 12_000, f"{_Counter.total} bytes read of {p.stat().st_size}"
    assert got.picture is None  # the cover isn't looked for unless asked
    _Counter.total = 0
    assert tags.read(p, p.stat().st_size, want_picture=True).picture is not None  # where it is: noted, not read
    assert _Counter.total < 12_000
    data = tags.picture(p, tags.read(p, want_picture=True))
    assert data == big  # the cover read only when asked for


# ---- the index: built, resumed, kept current -----------------------------------------------------------------------
def test_the_index_holds_every_album_but_the_folders_left_out(archive):
    root, idx = archive
    assert idx.run(root, OUT) == "done"
    assert _titles(idx) == ["Album One", "Album Three", "Album Two"]  # _new and e-Books are left out
    s = idx.state(str(root))
    assert (s["albums"], s["done"], s["songs"], s["building"], s["reachable"]) == (3, 3, 6, False, True)
    with idx.connect() as con:
        one = con.execute("select * from albums where album='Album One'").fetchone()
        songs = con.execute("select * from songs where album_id=? order by track", (one["id"],)).fetchall()
    assert (one["album_artist"], one["genre"], one["year"], one["tracks"], one["cover"]) == (
        "Artist A",
        "Pop",
        2020,
        3,
        1,
    )
    assert [x["title"] for x in songs] == ["One", "Two", "Three"] and songs[0]["ms"] > 1000 and songs[0]["size"] > 0
    from PIL import Image

    with Image.open(idx.covers / f"{one['id']}.jpg") as im:
        assert max(im.size) <= index.THUMB_PX  # about 300 px, from a 900 px cover
    with idx.connect() as con:
        two = con.execute("select id, cover from albums where album='Album Two'").fetchone()
    assert two["cover"] == 0 and not (idx.covers / f"{two['id']}.jpg").exists()  # no picture in its songs


def test_the_folders_left_out_are_a_setting_checked_as_it_is_saved():
    [s] = [s for s in Archive.settings if s.key == "left_out"]
    assert s.kind == "lines" and s.default == "_new\ne-Books"
    assert s.check("_new\n# a note\n\nBooks") == "_new\n# a note\n\nBooks"
    for bad in ("a/b", "C:\\x", ".."):
        with pytest.raises(ValueError, match="line 1"):
            s.check(bad)
    assert index.left_out("_New\n# note\n e-Books ") == {"_new", "e-books"}


def test_a_folder_left_out_is_matched_by_its_top_level_name_only(archive):
    root, idx = archive
    _album(root / "Pop" / "_new" / "Deeper", "Artist D", "Album Deeper")  # a _new below the top: an ordinary folder
    idx.run(root, OUT)
    assert "Album Deeper" in _titles(idx) and "Album New" not in _titles(idx)
    idx.run(root, index.left_out("Pop"), full=True)  # now Pop is left out, and its albums go
    assert _titles(idx) == ["Album New", "Album Two"] or "Album One" not in _titles(idx)


def test_pimsleur_and_everything_else_are_ordinary_albums(archive):
    root, idx = archive
    _album(root / "Languages" / "Pimsleur" / "Spanish 1", "Pimsleur", "Spanish 1", ("Lesson 01", "Lesson 02"))
    idx.run(root, OUT)
    assert "Spanish 1" in _titles(idx)


def test_an_album_of_discs_is_one_album_with_each_songs_file_from_its_folder(archive):
    root, idx = archive
    _album(root / "Pop" / "Artist A" / "Big Set" / "CD1", "Artist A", "Big Set", ("A1", "A2"))
    _album(root / "Pop" / "Artist A" / "Big Set" / "CD2", "Artist A", "Big Set", ("B1",))
    idx.run(root, OUT)
    with idx.connect() as con:
        a = con.execute("select id, tracks from albums where album='Big Set'").fetchone()
        files = [r[0] for r in con.execute("select file from songs where album_id=?", (a["id"],))]
    assert a["tracks"] == 3 and sorted(files) == ["CD1/01 A1.mp3", "CD1/02 A2.mp3", "CD2/01 B1.mp3"]


def _stop_after(n):
    """A stop that says yes once it has been asked n times."""
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > n

    return stop


def test_a_stopped_pass_is_resumed_and_reads_nothing_twice(archive, monkeypatch):
    root, idx = archive
    read = Counting(monkeypatch)
    assert idx.run(root, OUT, _stop_after(3)) == "stopped"  # while listing
    assert idx.state(str(root))["building"] and idx.state(str(root))["listing"]
    assert idx.run(root, OUT, _stop_after(8)) == "stopped"  # listing done, one album read
    s = idx.state(str(root))
    assert s["building"] and not s["listing"] and 0 < s["done"] < s["albums"] == 3
    first = list(read.files)
    assert idx.run(root, OUT) == "done"  # a restart: where it was
    s = idx.state(str(root))
    assert (s["done"], s["albums"], s["building"]) == (3, 3, False)
    assert not set(first) & set(read.files[len(first) :])  # what was read before the stop was not read again


def test_only_a_folder_whose_files_changed_is_read_again_and_only_its_changed_songs(archive, monkeypatch):
    root, idx = archive
    idx.run(root, OUT)
    read = Counting(monkeypatch)
    later = time.time() + 5 * 3600
    assert idx.run(root, OUT, now=later) == "done"  # nothing changed: a look, no read
    assert read.files == []
    folder = root / "Club" / "Artist B" / "Album Two"
    make_track(folder, "03 Gamma.mp3", song_frames("Gamma", "Artist B", "Album Two", "Artist B", 3))
    now = folder.stat().st_mtime_ns
    os.utime(folder, ns=(now + 10**10, now + 10**10))  # a folder's time moves when a file is added
    assert idx.run(root, OUT, now=later * 2) == "done"
    assert read.files == ["03 Gamma.mp3"]  # the two songs it had are not read again
    with idx.connect() as con:
        assert con.execute("select tracks from albums where album='Album Two'").fetchone()[0] == 3


def test_a_song_changed_in_place_is_found_by_the_full_look(archive, monkeypatch):
    root, idx = archive
    idx.run(root, OUT)
    song = root / "Pop" / "Artist A" / "Album Three" / "01 Solo.mp3"
    t = ID3(song)
    t.add(TIT2(encoding=3, text="Solo (Fixed)"))
    folder_time = song.parent.stat().st_mtime_ns
    t.save(song)
    os.utime(song.parent, ns=(folder_time, folder_time))  # a tag fixed in place: the folder's time stays
    read = Counting(monkeypatch)
    idx.run(root, OUT, now=time.time() + 3600 * 5, full=False)
    assert read.files == []  # the folder says nothing changed
    idx.run(root, OUT, now=time.time() + 3600 * 5, full=True)  # FULL_EVERY: every folder listed
    assert read.files and "01 Solo.mp3" in read.files
    with idx.connect() as con:
        assert con.execute("select title from songs where file='01 Solo.mp3'").fetchone()[0] == "Solo (Fixed)"


def test_a_folder_that_is_gone_is_dropped_with_its_cover(archive):
    root, idx = archive
    idx.run(root, OUT)
    with idx.connect() as con:
        aid = con.execute("select id from albums where album='Album One'").fetchone()[0]
    assert (idx.covers / f"{aid}.jpg").is_file()
    shutil.rmtree(root / "Pop" / "Artist A" / "Album One")
    idx.run(root, OUT, now=time.time() + 3600 * 5)
    assert _titles(idx) == ["Album Three", "Album Two"] and not (idx.covers / f"{aid}.jpg").exists()
    with idx.connect() as con:
        assert con.execute("select count(*) from songs where album_id=?", (aid,)).fetchone()[0] == 0


def test_an_archive_out_of_reach_keeps_what_the_index_has(archive, tmp_path):
    root, idx = archive
    idx.run(root, OUT)
    gone = tmp_path / "nas" / "Music_away"
    root.rename(gone)  # away from home: the share isn't there
    assert idx.run(root, OUT, now=time.time() + 3600 * 5) == "unreachable"
    s = idx.state(str(root))
    assert s["albums"] == 3 and s["done"] == 3 and s["reachable"] is False
    gone.rename(root)
    idx.run(root, OUT, now=time.time() + 3600 * 5)
    assert idx.state(str(root))["reachable"] is True and len(_titles(idx)) == 3


def test_another_archive_folder_starts_a_new_index(archive, tmp_path):
    root, idx = archive
    idx.run(root, OUT)
    other = tmp_path / "other"
    _album(other / "Rock" / "Band" / "Loud", "Band", "Loud")
    idx.run(other, OUT)
    assert _titles(idx) == ["Loud"]


def test_a_copy_just_made_is_looked_at_by_itself(archive, monkeypatch):
    root, idx = archive
    idx.run(root, OUT)
    new = _album(root / "Rock" / "Band" / "Fresh", "Band", "Fresh", ("Hit",))
    read = Counting(monkeypatch)
    index.touch(new)
    assert idx.due(str(root))  # a touched folder makes a pass due at once
    idx.run(root, OUT)  # the folder's parents' times are not looked at again yet: only the album is
    assert "Fresh" in _titles(idx)
    assert sorted(set(read.files)) == ["01 Hit.mp3"]
    index.touch(root / "Pop" / "Artist A" / "Album Three" / "nothing")  # not an album: nothing happens
    idx.run(root, OUT)
    assert "Album Three" in _titles(idx)


def test_the_index_is_due_when_never_looked_when_albums_wait_and_after_a_few_hours(archive):
    root, idx = archive
    assert idx.due(str(root))
    idx.run(root, OUT)
    assert not idx.due(str(root), time.time() + 3600)
    assert idx.due(str(root), time.time() + index.LOOK_EVERY + 10)


# ---- the plugin: status, setting, the worker -----------------------------------------------------------------------
def _enable(root, **settings):
    config.save_settings({"archive_folder": str(root), "plugins": {"archive": {"enabled": True, "settings": settings}}})


def test_the_status_says_how_far_the_index_is(archive, places, api):
    root, _idx = archive
    app, _port, _req = api
    _enable(root)
    plugin = REGISTRY.get("archive")
    host = app.plugins.host(plugin)
    assert plugin.status(host).doing == ""  # nothing indexed yet
    idx = worker.index_of(host)
    idx.run(root, OUT, _stop_after(8))
    done = idx.state(str(root))["done"]
    assert 0 < done < 3
    assert plugin.status(host).doing == f"Archive index: {done:,} of 3 albums"
    idx.run(root, OUT)
    assert plugin.status(host).doing == "Archive index: 3 albums, 6 songs"


def test_the_watch_starts_the_index_on_a_thread_of_its_own_and_a_copy_touches_its_album(archive, places, api):
    root, _idx = archive
    app, _port, _req = api
    _enable(root)
    plugin = REGISTRY.get("archive")
    host = app.plugins.host(plugin)
    plugin.watch(host)
    worker.wait()
    assert worker.index_of(host).state(str(root))["albums"] == 3
    new = _album(root / "Rock" / "Band" / "Fresh", "Band", "Fresh", ("Hit",))
    worker.touch(host, new)
    worker.wait()
    assert worker.index_of(host).state(str(root))["albums"] == 4


def test_no_archive_folder_means_no_index_work(places, api):
    app, _port, _req = api
    config.save_settings({"plugins": {"archive": {"enabled": True}}})
    host = app.plugins.host(REGISTRY.get("archive"))
    assert worker.start(host) is False
    assert REGISTRY.get("archive").status(host).doing == ""


# ---- which of its albums and songs the iPod has --------------------------------------------------------------------
def _song(title, artist, ms, album="X", album_id="1", **k):
    return {
        "title": title,
        "artist": artist,
        "ms": ms,
        "album": album,
        "album_id": album_id,
        "album_artist": artist,
        **k,
    }


def _snap(songs, albums):
    return {"taken": "t", "songs": songs, "albums": albums}


def _ipod_album(name, artist, aid):
    return {"id": aid, "album": name, "album_artist": artist, "tracks": 1}


def _on(idx, state, snap):
    return onipod.compute(idx, state, snap, "U")


def _ids(idx):
    with idx.connect() as con:
        return {r["album"]: r["id"] for r in con.execute("select id, album from albums")}


def test_an_album_is_on_the_ipod_when_its_album_and_album_artist_match_folded(archive, tmp_path):
    root, idx = archive
    idx.run(root, OUT)
    ids = _ids(idx)
    snap = _snap([], [_ipod_album("ALBUM ONE", "artist a", "p1")])  # case folded, as imports fold them
    on = _on(idx, tmp_path / "state", snap)
    assert on.albums == {ids["Album One"]} and on.read
    assert _on(idx, tmp_path / "state", None).albums == frozenset() and not _on(idx, tmp_path / "state", None).read


def test_an_album_is_on_the_ipod_when_its_pair_links_it_to_a_folder_whose_album_is_there(archive, tmp_path):
    root, idx = archive
    pc = _album(tmp_path / "pc" / "Album Three (my copy)", "Artist A", "Album Three Deluxe Remastered Mix")
    idx.run(root, OUT)
    pairs = Pairs(tmp_path / "state")
    pair = pairs.add(pc)
    pairs.update(pair.id, archive=str(root / "Pop" / "Artist A" / "Album Three"))
    snap = _snap([], [_ipod_album("Album Three Deluxe Remastered Mix", "Artist A", "p1")])
    on = _on(idx, tmp_path / "state", snap)
    assert on.albums == {
        _ids(idx)["Album Three"]
    }  # its copy's tags name an album the iPod has; the archive's own tags don't


def test_an_album_is_on_the_ipod_when_most_of_its_songs_are(archive, tmp_path):
    root, idx = archive
    _album(root / "Pop" / "Artist A" / "Five", "Artist A", "Five", ("a", "b", "c", "d", "e"))
    idx.run(root, OUT)
    ids = _ids(idx)

    def ipod(n):
        return _snap(
            [_song(t, "Artist A", 1541, album="Elsewhere") for t in "abcde"[:n]], [_ipod_album("Elsewhere", "Z", "p")]
        )

    assert ids["Five"] in _on(idx, tmp_path / "state", ipod(4)).albums  # 4 of 5 is 80%
    assert ids["Five"] not in _on(idx, tmp_path / "state", ipod(3)).albums


def test_a_song_is_on_the_ipod_by_title_and_artist_and_length_in_any_album(archive, tmp_path):
    root, idx = archive
    idx.run(root, OUT)
    with idx.connect() as con:
        rows = {r["title"]: r["id"] for r in con.execute("select id, title from songs")}
    ipod = _snap(
        [
            _song(
                "Alpha (feat. Someone)", "Artist B", 1541 + 2900, album="A Compilation"
            ),  # marker and feat. don't count
            _song("Beta", "Artist B", 1541 + 3100, album="A Compilation"),  # 3.1 s apart: not the same song
            _song("Solo", "Other Artist", 1541),  # another artist's
        ],
        [_ipod_album("A Compilation", "Various", "c1")],
    )
    on = _on(idx, tmp_path / "state", ipod)
    assert rows["Alpha"] in on.songs and rows["Beta"] not in on.songs and rows["Solo"] not in on.songs


# ---- the routes ----------------------------------------------------------------------------------------------------
def _get(app, req, path):
    code, _h, body = req(path, headers={"X-Token": app.token})
    return code, (json.loads(body) if body.startswith("{") else body)


@pytest.fixture
def served(archive, places, api):
    root, _idx = archive
    app, _port, req = api
    _enable(root)
    plugin = REGISTRY.get("archive")
    worker.index_of(app.plugins.host(plugin)).run(root, OUT)
    ipod = store.dirs(store.FAKE).snapshot
    ipod.mkdir(parents=True, exist_ok=True)
    (ipod / "library.json").write_text(
        json.dumps(
            _snap(
                [_song("Solo", "Artist A", 1541, album="Album Three")], [_ipod_album("Album Three", "Artist A", "p1")]
            )
        ),
        encoding="utf-8",
    )
    return app, req, root


def test_the_items_route_gives_only_what_the_ipod_doesnt_have_compactly(served):
    app, req, _root = served
    code, got = _get(app, req, "/api/plugin/archive/items")
    assert code == 200 and got["read"] is True and got["state"]["albums"] == 3
    cols = got["album_cols"]
    albums = [dict(zip(cols, r, strict=True)) for r in got["albums"]]
    assert sorted(a["album"] for a in albums) == ["Album One", "Album Two"]  # Album Three is on the iPod
    assert all(os.path.isdir(a["folder"]) for a in albums)
    sc = got["song_cols"]
    songs = [dict(zip(sc, r, strict=True)) for r in got["songs"]]
    assert sorted(s["title"] for s in songs) == ["Alpha", "Beta", "One", "Three", "Two"]  # and not its Solo
    assert got["names"][str(songs[0]["album_id"])][0] in ("Album One", "Album Two")
    assert all(isinstance(r, list) for r in got["albums"] + got["songs"])


def test_the_items_route_for_an_ipod_not_read_has_everything_in_the_archive(served):
    app, req, _root = served
    (store.dirs(store.FAKE).snapshot / "library.json").unlink()
    _code, got = _get(app, req, "/api/plugin/archive/items")
    assert got["read"] is False and len(got["albums"]) == 3 and len(got["songs"]) == 6


def test_the_album_route_gives_its_songs_from_the_index_with_which_the_ipod_has(served):
    app, req, _root = served
    _c, items = _get(app, req, "/api/plugin/archive/items")
    three = next(r for r in items["albums"] if r[1] == "Album One")
    code, got = _get(app, req, f"/api/plugin/archive/album?id={three[0]}")
    ix = {c: i for i, c in enumerate(got["song_cols"])}
    assert code == 200 and [s[ix["title"]] for s in got["songs"]] == ["One", "Two", "Three"]
    assert next(s[ix["file"]] for s in got["songs"]) == "01 One.mp3" and not any(s[ix["on"]] for s in got["songs"])
    code, again = _get(app, req, "/api/plugin/archive/album?id=999")
    assert code == 400 and "isn't in the archive's index" in again["error"]


def test_the_cover_route_serves_the_thumbnail_by_id_and_nothing_else(served):
    app, req, _root = served
    _c, items = _get(app, req, "/api/plugin/archive/items")
    one = next(r for r in items["albums"] if r[1] == "Album One")
    code, headers, _body = req(f"/api/plugin/archive/cover/{one[0]}.jpg?t={app.token}")
    assert code == 200 and headers["Content-Type"] == "image/jpeg"
    two = next(r for r in items["albums"] if r[1] == "Album Two")
    assert req(f"/api/plugin/archive/cover/{two[0]}.jpg?t={app.token}")[0] == 404  # no picture in it
    assert req(f"/api/plugin/archive/cover/..%2Fpairs.json?t={app.token}")[0] == 404
    assert req(f"/api/plugin/archive/cover/{one[0]}.jpg")[0] == 403  # the token is needed


def test_the_state_route_says_whether_the_archive_was_reachable_at_the_last_look(served, tmp_path):
    app, req, root = served
    assert _get(app, req, "/api/plugin/archive/state")[1]["reachable"] is True
    root.rename(tmp_path / "away")
    worker.index_of(app.plugins.host(REGISTRY.get("archive"))).run(root, OUT, now=time.time() + 3600 * 5)
    got = _get(app, req, "/api/plugin/archive/state")[1]
    assert got["reachable"] is False and got["albums"] == 3 and got["folder"] == str(root)
    (tmp_path / "away").rename(root)


def test_the_items_are_asked_for_the_ipod_shown(served):
    app, req, _root = served
    other = store.dirs("OTHER-IPOD").snapshot
    other.mkdir(parents=True, exist_ok=True)
    (other / "library.json").write_text(
        json.dumps(_snap([], [_ipod_album("Album Two", "Artist B", "x")])), encoding="utf-8"
    )
    got = _get(app, req, "/api/plugin/archive/items?device=OTHER-IPOD")[1]
    assert sorted(r[1] for r in got["albums"]) == ["Album One", "Album Three"]
    assert _get(app, req, "/api/plugin/archive/items?device=..%2Fx")[0] == 400


def test_with_the_plugin_off_or_no_folder_there_is_nothing_to_read(archive, places, api):
    root, _idx = archive
    app, _port, req = api
    config.save_settings({"archive_folder": str(root), "plugins": {"archive": {"enabled": False}}})
    for name in ("state", "items", "album?id=1"):
        assert req(f"/api/plugin/archive/{name}", headers={"X-Token": app.token})[0] == 404
    status = json.loads(req("/api/status", headers={"X-Token": app.token})[2])
    assert "archive" not in [p["id"] for p in status["plugins"]]  # so the window loads none of its files
    config.save_settings({"archive_folder": "", "plugins": {"archive": {"enabled": True}}})
    code, got = _get(app, req, "/api/plugin/archive/items")
    assert code == 400 and "No archive folder is set" in got["error"]
    status = json.loads(req("/api/status", headers={"X-Token": app.token})[2])
    assert "archive" in [p["id"] for p in status["plugins"]]  # on, but the window's script finds no folder: no switch
