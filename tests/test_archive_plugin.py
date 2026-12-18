"""Archive (pomona/plugins/archive): where an album goes in the archive (an artist folder that is there, else the genre
map, else it waits; a name taken), the checked copy (put together out of sight, nothing half copied, nothing deleted),
its record of pairs, and its flow through the app: the first copy after a send, clean versions and later changes
mirrored, filing followed, an archive out of reach waited for, and nothing done while it is off or for an album
another plugin owns. Offline: the archive is a folder of the test's own ("offline" is a folder that isn't there),
the iPod is the app's fake one, and the albums are made-up names."""

import os
import shutil
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TIT2

from helpers_plugins import wait
from pomona import config, jobs, server
from pomona.core import fsutil
from pomona.plugins import REGISTRY, registry
from pomona.plugins.archive import Archive, events, look, mirror, place
from pomona.plugins.archive.pairs import FileRec, Pairs
from pomona.plugins.base import JobEnded
from pomona.plugins.runtime import Cancelled
from test_albumcheck import album as make_album

# Pomona's own Explicit content plugin stays off: its checks and filing gate aren't what is tested here
pytestmark = pytest.mark.explicit_off

GENRES = place.genre_map(place.DEFAULT_GENRES)


def _album(folder, artist="Some Artist", genre="House", name="Album One"):
    """An album folder of two songs with tags, and a cover image beside them."""
    make_album(folder, [(1, "First Song", None, None), (2, "Second Song", None, None)], name, artist, genre)
    (folder / "folder.jpg").write_bytes(b"\xff\xd8\xff a picture")
    return folder


def _tree(root):
    """Every file under root, by its path from root with "/"."""
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file())


# ---- where an album goes ------------------------------------------------------------------------------------------
def test_an_album_goes_into_its_artists_folder_in_whatever_category_it_is(tmp_path):
    root = tmp_path / "Archive"
    for f in ("Rap/Some Artist", "Club/Other Artist", "Pop/Other Artist", "Club/Album Named Like It"):
        (root / f).mkdir(parents=True)
    make_album(root / "Pop" / "Lone Artist", [(1, "Song", None, None)])  # an album folder, not an artist's
    a = place.Archive(root)
    spot = place.where(a, "SOME-ARTIST", "House", GENRES)
    assert spot == place.Spot(
        root / "Rap" / "Some Artist", f"SOME-ARTIST has a folder in the archive: {Path('Rap/Some Artist')}"
    )
    assert place.where(a, "some artist feat. Another", "House", GENRES).folder == root / "Rap" / "Some Artist"
    assert place.where(a, "Some Artist & Another", "", GENRES).folder == root / "Rap" / "Some Artist"
    assert place.where(a, "Other Artist", "House", GENRES).folder == root / "Club" / "Other Artist"  # its genre's
    assert place.where(a, "Other Artist", "Jazz", GENRES).folder == root / "Club" / "Other Artist"  # else the first
    lone = place.where(a, "Lone Artist", "Pop", GENRES)
    assert lone.folder == root / "Pop" and "is an album, so directly in it" in lone.why


def test_else_its_genre_names_the_category_and_it_gets_an_artist_folder_of_its_own(tmp_path):
    root = tmp_path / "Archive"
    (root / "club").mkdir(parents=True)
    a = place.Archive(root)
    spot = place.where(a, "New Artist", "Hip Hop", GENRES)
    assert spot.folder == root / "Rap" / "New Artist" and spot.made(root) == ["Rap", str(Path("Rap/New Artist"))]
    assert "Hip Hop goes in Rap (the genre map)" in spot.why
    assert place.where(a, "New Artist", "Dance/Electronic", GENRES).folder == root / "club" / "New Artist"
    assert place.where(a, "AC/DC: Live?", "Rock", GENRES).folder == root / "Rock" / "AC_DC_ Live_"
    assert place.where(a, "", "K-Pop", GENRES).folder == root / "Korean"  # no album artist: directly in it
    wait = place.where(a, "New Artist", "Polka", GENRES)
    assert wait == place.Wait(
        'no category is known for its genre "Polka": add it to the genre map in Settings, Plugins, Archive'
    )
    assert isinstance(place.where(a, "New Artist", "", GENRES), place.Wait)


def test_the_genre_map_is_checked_as_it_is_saved():
    assert place.check_genres(place.DEFAULT_GENRES) == place.DEFAULT_GENRES
    assert place.check_genres("# mine\r\nPolka = Folk\n\n") == "# mine\nPolka = Folk\n\n"
    assert place.genre_map("Polka = Folk\nnot a line\nR&B = R&B") == {"polka": "Folk", "rb": "R&B"}
    for bad, why in (("Polka", 'line 1 isn\'t "Genre = Category"'), ("A = B\n= C", "line 2"), ("A = B/C", "folder")):
        with pytest.raises(ValueError, match=why):
            place.check_genres(bad)
    [s] = [s for s in Archive.settings if s.key == "genres"]
    assert s.kind == "lines" and s.default == place.DEFAULT_GENRES
    with pytest.raises(ValueError, match="line 1"):
        s.check("Polka")
    assert "Hip-Hop = Rap" in place.DEFAULT_GENRES and "K-Pop = Korean" in place.DEFAULT_GENRES


# ---- the checked copy ---------------------------------------------------------------------------------------------
@pytest.fixture
def pc(tmp_path):
    """An album folder on "this PC": songs, a scan in a subfolder, and what is never copied."""
    f = _album(tmp_path / "pc" / "Album One")
    (f / "Scans").mkdir()
    (f / "Scans" / "back.jpg").write_bytes(b"back")
    (f / "desktop.ini").write_text("[x]", encoding="utf-8")
    (f / ".hidden").write_text("x", encoding="utf-8")
    (f / "_to_delete").mkdir()
    (f / "_to_delete" / "old.mp3").write_bytes(b"old")
    return f


ALBUM = ["01 First Song.mp3", "02 Second Song.mp3", "Scans/back.jpg", "folder.jpg"]


def test_a_first_copy_is_put_together_out_of_sight_and_never_goes_over_a_folder(pc, tmp_path):
    artist = tmp_path / "Archive" / "Club" / "Some Artist"
    final, recs = mirror.first(pc, artist, lambda: None, lambda m: None)
    assert final == artist / "Album One" and _tree(final) == ALBUM
    assert recs["folder.jpg"] == FileRec(
        len(b"\xff\xd8\xff a picture"), mirror.sha256(pc / "folder.jpg"), recs["folder.jpg"].mtime_ns
    )
    assert all(mirror.sha256(final / rel) == recs[rel].sha256 for rel in ALBUM)
    again, _ = mirror.first(pc, artist, lambda: None, lambda m: None)
    assert again == artist / "Album One (2)" and _tree(final) == ALBUM  # the first one untouched
    assert sorted(p.name for p in artist.iterdir()) == ["Album One", "Album One (2)"]  # no temporary folder left
    assert _tree(pc) == sorted([*ALBUM, ".hidden", "_to_delete/old.mp3", "desktop.ini"])  # this PC's only read


def test_a_copy_that_doesnt_check_out_or_is_cancelled_leaves_nothing_half_copied(pc, tmp_path, monkeypatch):
    root = tmp_path / "Archive"
    (root / "Club").mkdir(parents=True)
    real = mirror.sha256
    monkeypatch.setattr(
        mirror,
        "sha256",
        lambda p: "0" * 64 if p.name.startswith(mirror.TEMP) or p.parent.name.startswith(mirror.TEMP) else real(p),
    )
    with pytest.raises(mirror.NotCopied, match="didn't read back as the file on this PC"):
        mirror.first(pc, root / "Club" / "Some Artist", lambda: None, lambda m: None)
    assert _tree(root) == [] and sorted(os.listdir(root)) == ["Club"]  # the artist folder made for it went too
    monkeypatch.setattr(mirror, "sha256", real)
    checks = iter([None, None])

    def check():
        if next(checks, "stop") == "stop":
            raise Cancelled("cancelled")

    with pytest.raises(Cancelled):
        mirror.first(pc, root / "Rap" / "Some Artist", check, lambda m: None)
    assert sorted(os.listdir(root)) == ["Club"] and _tree(root) == []


def test_a_sync_mirrors_this_pcs_folder_and_deletes_nothing(pc, tmp_path):
    archive, recs = mirror.first(pc, tmp_path / "Archive" / "Club" / "Some Artist", lambda: None, lambda m: None)
    old_second = (archive / "02 Second Song.mp3").read_bytes()
    clean = pc / "02 Second Song CLEAN.mp3"
    shutil.copy(pc / "02 Second Song.mp3", clean)
    t = ID3(str(clean))
    t.add(TIT2(encoding=3, text="Second Song CLEAN"))
    t.save()
    away = fsutil.to_delete_dir(pc)
    away.mkdir(parents=True)
    os.rename(pc / "02 Second Song.mp3", away / "02 Second Song EXPLICIT.mp3")
    (pc / "folder.jpg").write_bytes(b"\xff\xd8\xff a new picture")
    os.utime(pc / "01 First Song.mp3", ns=(10**9, 10**9))  # only its time changed: not copied again
    done = mirror.sync(pc, archive, recs, lambda: None, lambda m: None, mirror.Synced(files={}))
    assert done.copied == ["02 Second Song CLEAN.mp3", "folder.jpg"]
    bin_ = archive.parent / "_to_delete" / "Album One"
    assert done.moved == {
        "folder.jpg": str(bin_ / "folder.jpg"),
        "02 Second Song.mp3": str(bin_ / "02 Second Song.mp3"),
    }
    assert _tree(archive) == ["01 First Song.mp3", "02 Second Song CLEAN.mp3", "Scans/back.jpg", "folder.jpg"]
    assert (archive / "folder.jpg").read_bytes() == b"\xff\xd8\xff a new picture"
    assert (bin_ / "02 Second Song.mp3").read_bytes() == old_second  # the original kept, under its old name
    assert (bin_ / "folder.jpg").read_bytes() == b"\xff\xd8\xff a picture"
    assert done.files["01 First Song.mp3"].mtime_ns == 10**9 and set(done.files) == set(_tree(archive))
    again = mirror.sync(pc, archive, done.files, lambda: None, lambda m: None, mirror.Synced(files={}))
    assert again.copied == [] and again.moved == {}


# ---- the record ---------------------------------------------------------------------------------------------------
def test_the_record_follows_a_folder_and_is_never_saved_over_when_it_cant_be_read(tmp_path, monkeypatch):
    store = Pairs(tmp_path / "state")
    p = store.add(tmp_path / "new" / "Album One")
    assert store.add(tmp_path / "new" / "Album One") == p and p.want == "first" and p.archive == ""
    store.update(p.id, archive="X", files={"a.mp3": FileRec(1, "ab", 2)})
    assert store.moved(tmp_path / "new" / "Album One", tmp_path / "done" / "Album One")
    assert store.find(tmp_path / "done" / "Album One").files == {"a.mp3": FileRec(1, "ab", 2)}
    before, real = store.file.read_bytes(), fsutil.read_json

    def held(f):
        raise PermissionError("held by another program")

    monkeypatch.setattr(fsutil, "read_json", held)
    with pytest.raises(OSError, match="can't be opened now"):
        store.add(tmp_path / "new" / "Album Two")
    assert store.all() == [] and store.file.read_bytes() == before  # left as it was
    monkeypatch.setattr(fsutil, "read_json", real)
    store.file.write_text("not json", encoding="utf-8")
    assert store.all() == [] and list(store.file.parent.glob("pairs.json.unreadable-*"))


# ---- what a job that ended means ----------------------------------------------------------------------------------
def _ended(kind="send", state="done", verdict="PASS", params=None, result=None):
    return JobEnded.of(kind, state, verdict, {"folder": "/m/new/A"} if params is None else params, result or {})


def test_only_a_send_of_a_whole_album_that_ended_well_and_a_clean_job_mean_something():
    rep = {"tag_report": {"album_artist": "Some Artist"}, "write_back": [{"file": "a", "changed": True}]}
    assert events.sent(_ended(result=rep)) == (Path("/m/new/A"), "Some Artist")
    filed = {**rep, "filed": {"moved_to": "/m/done/A", "why": None}}
    assert events.sent(_ended(result=filed)) == (Path("/m/done/A"), "Some Artist")
    assert events.sent(_ended(result={"album_artist": "Some Artist", "ops": 0})) == (Path("/m/new/A"), "Some Artist")
    for no in (
        _ended(verdict="REVIEW"),
        _ended(verdict="CHECK"),
        _ended(state="failed"),
        _ended(kind="replace"),
        _ended(params={"folder": "/m/new/A", "files": ["01 a.mp3"]}),
        _ended(result={"not_there": True}),
        _ended(result={"write_back": [{"file": "a", "error": "locked"}]}),
    ):
        assert events.sent(no) is None, no
    installed = {
        "installed": [{"file": "/m/new/A/01 a CLEAN.mp3"}, {"file": "/m/new/A/02 b CLEAN.mp3"}, {"file": None}]
    }
    assert events.cleaned(_ended("explicit.clean", result=installed)) == [Path("/m/new/A")]
    assert events.cleaned(_ended("explicit.clean", state="failed", result=installed)) == []


# ---- through the app ----------------------------------------------------------------------------------------------
@pytest.fixture
def archive(places, tmp_path):
    """The archive folder set and the plugin switched on (its switches as they start: all three on)."""
    root = tmp_path / "Archive"
    (root / "Rap").mkdir(parents=True)
    config.save_settings({"archive_folder": str(root), "plugins": {"archive": {"enabled": True}}})
    return root


@pytest.fixture
def new_album(places):
    return _album(places[0] / "new" / "Album One")


def _app():
    return server.App(fake=True, watch=False)


def _send(app, folder):
    job = wait(app.jobs.submit(jobs.Job("send", "Send", {"folder": str(folder)})))
    assert job.verdict == "PASS", job.log[-6:]
    assert app.plugins.settle()
    return job


def _plans(app, state=None):
    return [p for p in app.plugins.store("archive").all() if state is None or p.state == state]


def _go(app, plan):
    prop = app.plugins.go("archive", plan.id)
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.state == "done", job.log[-6:]
    app.plugins.refresh("archive")
    return job


def _pair(folder):
    return Pairs(config.DATA / "plugins" / "archive").find(folder)


def _look(app):
    app.plugins.look("archive")
    assert app.plugins.settle()


def _copied(app, archive, folder):
    """An album sent, its plan's Go, and where its copy went."""
    _send(app, folder)
    [plan] = _plans(app, "waiting")
    _go(app, plan)
    return Path(_pair(folder).archive)


def test_a_sent_album_is_planned_and_on_go_copied_into_the_archive(archive, new_album):
    app = _app()
    _send(app, new_album)
    [plan] = _plans(app)
    dest = archive / "Club" / "Some Artist" / "Album One"
    assert (plan.state, plan.kind, plan.title) == ("waiting", "copy", "Copy Album One to the archive")
    assert [s.action for s in plan.steps] == ["note", "note", "archive", "note"]
    assert plan.steps[0].text == "House goes in Club (the genre map), in a folder for Some Artist"
    assert plan.steps[1].text == f"New in the archive: Club, {Path('Club/Some Artist')}"
    assert (plan.steps[2].src, plan.steps[2].dest) == (str(new_album), str(dest))
    assert not (archive / "Club").exists()  # nothing before Go
    job = _go(app, plan)
    assert job.kind == "archive.copy" and job.result == {"archive": str(dest), "files": 3}
    assert _tree(dest) == ["01 First Song.mp3", "02 Second Song.mp3", "folder.jpg"]
    pair = _pair(new_album)
    assert pair.archive == str(dest) and pair.want == "" and pair.copied > 0
    assert all(pair.files[rel].sha256 == mirror.sha256(new_album / rel) for rel in _tree(dest))
    assert _plans(app)[0].state == "done"
    _look(app)
    assert len(_plans(app)) == 1  # nothing changed since: nothing more to do
    assert not look.due(app.plugins.host(REGISTRY.get("archive")))  # and the watch has nothing to hand on
    [view] = [v for v in app.plugins.view() if v["id"] == "archive"]
    assert view["status"]["line"] == f"Copies each album Pomona imports into {archive}: 1 album copied so far"


def test_hands_off_copies_it_without_waiting_and_a_name_taken_gets_the_next_free_one(archive, new_album):
    (archive / "Club" / "Some Artist" / "Album One").mkdir(parents=True)  # another album's folder
    config.save_settings({"plugins": {"archive": {"hands_off": True}}})
    app = _app()
    _send(app, new_album)
    [plan] = _plans(app)
    assert (
        plan.by == "hands-off"
        and "has another folder named Album One: this one goes in as Album One (2)" in [s.text for s in plan.steps][1]
    )
    wait(app.jobs.get_job(plan.jobs[0]["id"]))
    assert _pair(new_album).archive == str(archive / "Club" / "Some Artist" / "Album One (2)")
    assert list((archive / "Club" / "Some Artist" / "Album One").iterdir()) == []  # never merged into


def _clean(folder, song="02 Second Song"):
    """What Make clean versions leaves: a CLEAN copy beside the original, which moves to _to_delete beside the album
    marked EXPLICIT (a job that installed it, as the plugin hears of it)."""
    clean = folder / f"{song} CLEAN.mp3"
    shutil.copy(folder / f"{song}.mp3", clean)
    t = ID3(str(clean))
    t.add(TIT2(encoding=3, text=f"{song[3:]} CLEAN"))
    t.save()
    away = fsutil.to_delete_dir(folder)
    away.mkdir(parents=True, exist_ok=True)
    os.rename(folder / f"{song}.mp3", away / f"{song} EXPLICIT.mp3")
    job = jobs.Job("explicit.clean", "Make clean versions", {"tracks": ["ab"]}, device=False)
    job.state, job.verdict = "done", "PASS"
    job.result = {"installed": [{"sha": "ab", "file": str(clean), "moved_to": str(away / f"{song} EXPLICIT.mp3")}]}
    return job


def test_clean_versions_are_mirrored_and_the_originals_kept_in_the_archives_to_delete(archive, new_album):
    app = _app()
    dest = _copied(app, archive, new_album)
    original = (dest / "02 Second Song.mp3").read_bytes()
    config.save_settings({"plugins": {"archive": {"settings": {"later_changes": False}}}})  # the clean job's own plan
    app.jobs._ended(_clean(new_album), "done")
    assert app.plugins.settle()
    [plan] = _plans(app, "waiting")
    assert plan.kind == "sync" and plan.title == "Bring Album One up to date in the archive"
    bin_ = archive / "Club" / "Some Artist" / "_to_delete" / "Album One"
    assert [(s.action, s.text) for s in plan.steps] == [
        ("copy", "Copy 02 Second Song CLEAN.mp3 (new)"),
        ("move", "Move 02 Second Song.mp3 to the archive's _to_delete: this PC's folder no longer has it"),
        ("note", "A file it replaces in the archive moves to the archive's _to_delete first: nothing is deleted"),
    ]
    assert plan.steps[1].dest == str(bin_ / "02 Second Song.mp3")
    job = _go(app, plan)
    assert job.result["copied"] == ["02 Second Song CLEAN.mp3"]
    assert _tree(dest) == ["01 First Song.mp3", "02 Second Song CLEAN.mp3", "folder.jpg"]
    assert (bin_ / "02 Second Song.mp3").read_bytes() == original
    assert (dest / "02 Second Song CLEAN.mp3").read_bytes() == (new_album / "02 Second Song CLEAN.mp3").read_bytes()
    assert _pair(new_album).want == "" and sorted(_pair(new_album).files) == _tree(dest)


def test_a_later_change_is_found_by_its_watch_and_mirrored(archive, new_album):
    app = _app()
    dest = _copied(app, archive, new_album)
    t = ID3(str(new_album / "01 First Song.mp3"))
    t.add(TIT2(encoding=3, text="First Song (Fixed)"))
    t.save()
    config.save_settings({"plugins": {"archive": {"settings": {"later_changes": False}}}})
    _look(app)
    assert _plans(app, "waiting") == []  # Copy later changes off: left as it is
    config.save_settings({"plugins": {"archive": {"settings": {"later_changes": True}}}})
    _look(app)
    [plan] = _plans(app, "waiting")
    assert plan.steps[0].text == "Copy 01 First Song.mp3"
    _go(app, plan)
    assert (dest / "01 First Song.mp3").read_bytes() == (new_album / "01 First Song.mp3").read_bytes()
    assert (archive / "Club" / "Some Artist" / "_to_delete" / "Album One" / "01 First Song.mp3").is_file()
    os.utime(new_album / "folder.jpg", ns=(5 * 10**9, 5 * 10**9))  # a new time, the same picture
    _look(app)
    assert _plans(app, "waiting") == [] and _pair(new_album).files["folder.jpg"].mtime_ns == 5 * 10**9


def test_a_copy_gone_from_the_archive_is_planned_again_when_its_album_changes(archive, new_album, tmp_path):
    app = _app()
    dest = _copied(app, archive, new_album)
    dest.rename(tmp_path / "moved away")
    (new_album / "folder.jpg").write_bytes(b"\xff\xd8\xff another picture")
    _look(app)
    [plan] = _plans(app, "waiting")
    assert plan.kind == "copy" and f"Its copy in the archive isn't at {dest} any more: copied again" in [
        s.text for s in plan.steps
    ]
    _go(app, plan)
    assert _tree(dest) == ["01 First Song.mp3", "02 Second Song.mp3", "folder.jpg"]
    assert (dest / "folder.jpg").read_bytes() == b"\xff\xd8\xff another picture"


def test_a_sync_that_stops_part_way_records_what_it_did(archive, new_album, monkeypatch):
    app = _app()
    dest = _copied(app, archive, new_album)
    for name in ("01 First Song.mp3", "02 Second Song.mp3"):
        t = ID3(str(new_album / name))
        t.add(TIT2(encoding=3, text=f"{name[3:-4]} (Fixed)"))
        t.save()
    _look(app)
    [plan] = _plans(app, "waiting")
    real = mirror.copy_in

    def once(src, dest_, first=None):
        if src.name.startswith("02"):
            raise mirror.NotCopied(
                "02 Second Song.mp3: its copy in the archive didn't read back as the file on this PC"
            )
        return real(src, dest_, first)

    monkeypatch.setattr(mirror, "copy_in", once)
    prop = app.plugins.go("archive", plan.id)
    job = wait(app.jobs.get_job(prop.jobs[0]["id"]))
    assert job.state == "failed" and "didn't read back" in job.error
    pair = _pair(new_album)
    assert pair.files["01 First Song.mp3"].sha256 == mirror.sha256(new_album / "01 First Song.mp3")  # done: noted
    assert pair.files["02 Second Song.mp3"].sha256 == mirror.sha256(dest / "02 Second Song.mp3")  # as it still is
    assert sorted(p.name for p in dest.iterdir()) == ["01 First Song.mp3", "02 Second Song.mp3", "folder.jpg"]
    monkeypatch.setattr(mirror, "copy_in", real)
    app.plugins.refresh("archive")
    _go(app, app.plugins.store("archive").get(plan.id))  # Go again: the rest is done
    assert (dest / "02 Second Song.mp3").read_bytes() == (new_album / "02 Second Song.mp3").read_bytes()


def test_filing_moves_the_pair_with_the_folder_and_changes_nothing_in_the_archive(archive, new_album, places):
    app = _app()
    dest = _copied(app, archive, new_album)
    before = _tree(archive)
    done = places[0] / "done"
    done.mkdir()
    config.save_settings({"file_done": True, "file_from": str(places[0] / "new"), "file_to": str(done)})
    job = _send(app, new_album)
    assert job.result["filed"]["moved_to"] == str(done / "Album One") and not new_album.exists()
    pair = _pair(done / "Album One")
    assert pair is not None and pair.archive == str(dest) and _pair(new_album) is None
    assert _tree(archive) == before  # nothing changed there
    _look(app)
    assert _plans(app, "waiting") == []


def test_an_album_whose_genre_isnt_in_the_map_waits_until_it_is(archive, places):
    folder = _album(places[0] / "new" / "Album Two", artist="Folk Artist", genre="Polka", name="Album Two")
    app = _app()
    _send(app, folder)
    assert _plans(app) == []
    why = 'no category is known for its genre "Polka": add it to the genre map in Settings, Plugins, Archive'
    assert _pair(folder).note == why
    [view] = [v for v in app.plugins.view() if v["id"] == "archive"]
    assert f"Album Two waits: {why}." in view["status"]["needs"]
    genres = place.DEFAULT_GENRES + "\nPolka = Folk"
    config.save_settings({"plugins": {"archive": {"settings": {"genres": genres}}}})
    _look(app)
    [plan] = _plans(app, "waiting")
    assert plan.steps[0].text == "Polka goes in Folk (the genre map), in a folder for Folk Artist"
    _go(app, plan)
    assert _tree(archive / "Folk") == [
        "Folk Artist/Album Two/01 First Song.mp3",
        "Folk Artist/Album Two/02 Second Song.mp3",
        "Folk Artist/Album Two/folder.jpg",
    ]
    assert _pair(folder).note == ""


def test_an_archive_out_of_reach_waits_and_is_tried_again(archive, new_album, tmp_path):
    away = tmp_path / "Archive (unplugged)"
    archive.rename(away)  # the NAS offline
    app = _app()
    _send(app, new_album)
    assert _plans(app) == [] and _pair(new_album).want == "first"
    [view] = [v for v in app.plugins.view() if v["id"] == "archive"]
    assert "The archive folder isn't reachable now: 1 album waits, copied once it is back." in view["status"]["needs"]
    away.rename(archive)
    _look(app)
    [plan] = _plans(app, "waiting")
    archive.rename(away)  # gone again before Go
    job = _go(app, plan)
    assert job.result == {"waiting": True} and "isn't reachable now: nothing was copied" in job.log[-1]
    assert _pair(new_album).tries == 1 and not archive.exists()
    away.rename(archive)
    _look(app)
    [again] = _plans(app, "waiting")
    assert again.id != plan.id
    _go(app, again)
    assert _tree(archive / "Club") == [
        "Some Artist/Album One/01 First Song.mp3",
        "Some Artist/Album One/02 Second Song.mp3",
        "Some Artist/Album One/folder.jpg",
    ]


def test_switched_off_it_does_nothing(archive, new_album):
    config.save_settings({"plugins": {"archive": {"enabled": False}}})
    app = _app()
    _send(app, new_album)
    assert (
        app.plugins.store("archive").all() == [] and not (config.DATA / "plugins" / "archive" / "pairs.json").exists()
    )
    assert sorted(os.listdir(archive)) == ["Rap"]


def test_an_album_another_plugin_owns_or_one_in_the_archive_itself_is_left_alone(archive, example, places):
    owned = _album(places[0] / "new" / "Release 1", artist="EX TEST", name="Release 1")  # the Example plugin's
    app = _app()
    _send(app, owned)
    assert _pair(owned) is None and _plans(app) == []
    inside = places[0] / "Archive"
    config.save_settings({"archive_folder": str(inside)})
    there = _album(inside / "Club" / "Some Artist" / "Album One")
    _send(app, there)
    assert _pair(there) is None and _plans(app) == []


def test_the_plugin_says_where_it_writes_and_the_rest_of_pomona_still_only_reads_there(archive):
    js = (Path(server.__file__).parent / "ui" / "settings.js").read_text(encoding="utf-8")
    assert "archive_folder" not in js and "Archive folder" not in js  # the setting is the plugin's now (17 Dec 2026)
    assert registry.kept(archive / "Club" / "x.mp3")  # Explicit content still never writes there
    assert REGISTRY.get("archive") is not None and Archive.part_of_pomona and Archive.claims_drops
    assert [k.lane for k in Archive.jobs] == ["archive", "archive", "archive"]


def test_a_copy_already_in_the_archive_under_its_own_name_is_brought_in_line_not_copied_again(archive, new_album):
    config.save_settings({"plugins": {"archive": {"enabled": False}}})
    app = _app()
    _send(app, new_album)  # its tags cleaned and written back before the plugin was on
    config.save_settings({"plugins": {"archive": {"enabled": True}}})
    there = archive / "Club" / "Some Artist" / "Album One"  # a copy made before Pomona kept a record of it
    there.mkdir(parents=True)
    shutil.copy(new_album / "01 First Song.mp3", there / "01 First Song.mp3")
    shutil.copy(new_album / "02 Second Song.mp3", there / "02 Second Song.mp3")
    os.utime(there / "01 First Song.mp3", ns=(7 * 10**9, 7 * 10**9))
    (there / "folder.jpg").write_bytes(b"an older picture")
    (there / "album.nfo").write_text("from the download", encoding="utf-8")
    _send(app, new_album)
    [plan] = _plans(app, "waiting")
    assert plan.kind == "copy" and plan.title == "Bring Album One in the archive in line with this PC's"
    texts = [s.text for s in plan.steps]
    assert "Album One is in the archive already: brought in line with this PC's, not copied again" in texts
    assert "Moved to the archive's _to_delete, as this PC's folder hasn't them: album.nfo" in texts
    job = _go(app, plan)
    assert job.result["copied"] == ["folder.jpg"] and sorted(job.result["moved"]) == ["album.nfo", "folder.jpg"]
    assert sorted(os.listdir(archive / "Club" / "Some Artist")) == ["Album One", "_to_delete"]  # no "Album One (2)"
    assert _tree(there) == ["01 First Song.mp3", "02 Second Song.mp3", "folder.jpg"]
    assert (there / "01 First Song.mp3").stat().st_mtime_ns == 7 * 10**9  # the same song: left as it was
    assert (there / "folder.jpg").read_bytes() == (new_album / "folder.jpg").read_bytes()
    pair = _pair(new_album)
    assert pair.archive == str(there) and sorted(pair.files) == _tree(there)
    _look(app)
    assert _plans(app, "waiting") == []


def test_a_folder_of_the_same_name_holding_another_album_is_never_adopted():
    mine = {"01 a.mp3": (1, 1), "02 b.mp3": (1, 1), "folder.jpg": (1, 1)}
    assert mirror.same_album(mine, {"01 A.MP3": (2, 2), "09 z.mp3": (2, 2)})  # half its MP3s are the album's
    assert not mirror.same_album(mine, {"01 x.mp3": (1, 1), "02 y.mp3": (1, 1), "03 a.mp3": (1, 1)})
    assert not mirror.same_album(mine, {}) and not mirror.same_album(mine, {"folder.jpg": (1, 1)})


# ---- albums of several discs, compilations (1.12.0-rc.2) ---------------------------------------------------------
def test_a_disc_folder_belongs_to_the_album_above_it_and_a_compilation_is_known_by_its_songs(tmp_path, places):
    root = tmp_path / "Album Two"
    make_album(root / "CD1", [(1, "One", None, None)], "Album Two", "Some Artist", "Pop")
    make_album(root / "Disc 2", [(1, "Two", None, None)], "Album Two", "Some Artist", "Pop")
    assert place.album_root(root / "CD1") == root and place.album_root(root / "Disc 2") == root
    assert place.album_root(root) == root and place.discs(root) == [root / "CD1", root / "Disc 2"]
    titled = tmp_path / "Album Four"
    make_album(titled / "CD1 - The Album", [(1, "One", None, None)], "Album Four", "Some Artist", "Pop")
    make_album(titled / "CD2 - Remixes", [(1, "Two", None, None)], "Album Four", "Some Artist", "Pop")
    assert place.album_root(titled / "CD2 - Remixes") == titled and len(place.songs(titled)) == 2
    assert [Path(p).name for p in place.songs(root)] == ["01 One.mp3", "01 Two.mp3"]
    assert place.summary(root).album_artist == "Some Artist" and place.genre_of(root) == "Pop"
    new = tmp_path / "new"
    lone = make_album(new / "CD1", [(1, "Solo", None, None)])  # a folder named so, beside other albums
    make_album(new / "Album Three", [(1, "Three", None, None)])
    assert place.album_root(lone) == lone
    alone = make_album(places[0] / "CD1", [(1, "Solo", None, None)])  # directly in a music folder
    assert place.album_root(alone) == alone
    assert not place.is_compilation(root, "Some Artist") and not place.is_compilation(root, "Some Artist feat. X")
    va = make_album(
        tmp_path / "Hits",
        [(1, "A", "Act One", None), (2, "B", "Act Two feat. Act One", None), (3, "C", "Chart Name", None)],
        "Hits",
        "Chart Name",
        "K-Pop",
    )
    assert place.is_compilation(va, "Chart Name") and place.is_compilation(va, "")
    a = place.Archive(tmp_path / "Archive")
    spot = place.where(a, "Chart Name", "Asian Music", GENRES, compilation=True)
    assert spot.folder == tmp_path / "Archive" / "Korean" and "a compilation, so directly in it" in spot.why
    for genre, cat in (("Fitness & Workout", "Gym"), ("Meditative", "Gym"), ("Deep House", "Club"), ("80s", "80s")):
        assert place.category_for(genre, GENRES) == cat


def test_an_album_of_several_discs_goes_in_whole_and_a_compilation_directly_in_its_category(archive, places):
    root = places[0] / "new" / "Album Two"
    _album(root / "CD1", name="Album Two")
    _album(root / "CD2", name="Album Two")
    va = make_album(
        places[0] / "new" / "VA - Hits",
        [(1, "A", "Act One", None), (2, "B", "Act Two", None)],
        "VA - Hits",
        "Various Artists",
        "K-Pop",
    )
    app = _app()
    _send(app, root / "CD1")
    _send(app, va)
    plans = {p.title: p for p in _plans(app, "waiting")}
    assert sorted(plans) == ["Copy Album Two to the archive", "Copy VA - Hits to the archive"]
    assert _pair(root) is not None and _pair(root / "CD1") is None
    _go(app, plans["Copy Album Two to the archive"])
    _go(app, plans["Copy VA - Hits to the archive"])
    assert _tree(archive / "Club" / "Some Artist" / "Album Two") == [
        "CD1/01 First Song.mp3",
        "CD1/02 Second Song.mp3",
        "CD1/folder.jpg",
        "CD2/01 First Song.mp3",
        "CD2/02 Second Song.mp3",
        "CD2/folder.jpg",
    ]
    assert _tree(archive / "Korean") == ["VA - Hits/01 A.mp3", "VA - Hits/02 B.mp3"]


def test_a_genre_map_line_with_a_star_takes_any_genre_it_fits_once_no_line_names_the_genre():
    """6 Dec 2026, the owner: any Spanish-language format goes to Espanol ("Alternative and Latin Rock" waited)."""
    assert place.category_for("Alternative and Latin Rock", GENRES) == "Espanol"
    assert (
        place.category_for("Pop Latino", GENRES) == "Espanol"
        and place.category_for("Música Mexicana", GENRES) == "Espanol"
    )
    assert place.category_for("Urbano latino", GENRES) == "Espanol" and place.category_for("Pop", GENRES) == "Pop"
    assert place.category_for("Latin Pop", place.genre_map("*Latin* = Espanol\nLatin Pop = Pop")) == "Pop"  # named
    assert place.category_for("Indie/Latin Rock", place.genre_map("*Latin* = Espanol")) == "Espanol"  # a part fits
    assert place.category_for("Folk", GENRES) is None
    assert place.genre_key("*Latin*") == "*latin*" and place.genre_key("Hip-Hop") == "hiphop"
    assert place.check_genres("*Latin* = Espanol") and place.check_genres(place.DEFAULT_GENRES)
    with pytest.raises(ValueError):
        place.check_genres("* = Espanol")


# ---- chart folders (1.12.0-rc.5) ----------------------------------------------------------------------------------
CHARTS = place.chart_map(place.DEFAULT_CHARTS)


def test_a_chart_goes_to_its_own_place_before_any_artist_folder_or_genre(tmp_path):
    """6 Dec 2026, the owner: weekly charts are their own kind of album, apart from the artists' albums and from
    Various Artists compilations: Billboard and UK in Charts, Melon beside K-pop, the dance charts in Club\\Charts."""
    root = tmp_path / "Archive"
    (root / "Korean" / "melon").mkdir(parents=True)  # a place that is there already is matched as names are
    (root / "Pop" / "Chart Name").mkdir(parents=True)  # an artist folder for the chart's album artist: not used
    a = place.Archive(root)
    hot = "Billboard Hot 100 Singles Chart (06.12.2025) Mp3 320kbps"
    spot = place.where(a, "Chart Name", "Pop", GENRES, True, name=hot, charts=CHARTS)
    assert spot.folder == root / "Charts" / "Billboard Hot 100" and spot.why.startswith("a chart (Billboard Hot 100*)")
    assert spot.made(root) == ["Charts", str(Path("Charts") / "Billboard Hot 100")]
    melon = place.where(
        a, "Chart Name", "K-Pop", GENRES, True, name="Melon Top 100 K-Pop Singles Chart (09-March-2024)", charts=CHARTS
    )
    assert melon.folder == root / "Korean" / "melon"
    assert (
        place.where(a, "Chart Name", "Pop", GENRES, name="Some Album", charts=CHARTS).folder
        == root / "Pop" / "Chart Name"
    )
    for name, parts in (
        ("The Official UK Top 100 Singles Chart (02.01.2026) Mp3 (320kbps) [Hunter]", ["Charts", "UK Top 100"]),
        ("멜론 (Melon) 05월 21일 실시간 TOP 100", ["Korean", "Melon"]),
        ("VA - Tomorrowland 2026 Top 100 EDM HITS (2026.09.04)", ["Club", "Charts", "Tomorrowland"]),
        ("Beatport Top 100 - Mainstage (March 2025)", ["Club", "Charts", "Beatport"]),
        ("Billboard Japan Hot 100 Singles Chart (11-January-2025)", ["Japanese", "Billboard Japan"]),
        ("top 100 djs chart (24-November--2023)", ["Club", "Charts", "Top 100 DJs"]),
    ):
        assert place.chart_for(name, CHARTS)[1] == parts, name
    assert place.chart_for("Beatport VA - The House Shortlist August 2026 MP3", CHARTS) is None
    assert place.chart_for("[2024] Hits", place.chart_map("[2024]* = Charts\\Old")) is not None  # [ is plain text


@pytest.mark.parametrize(
    ("name", "parts"),
    [
        ("NOW UK Top 40 Chart (19-January-2024) Mp3 320kbps", ["Charts", "UK Top 40"]),
        ("The Official UK Top 40 Singles Chart (24.10.2025) Mp3 (320kbps)", ["Charts", "UK Top 40"]),
        ("TikTok Billboard Top 50 Singles Chart (27-July-2024) Mp3 320kbps", ["Charts", "TikTok Billboard Top 50"]),
        ("VA - Billboard Hot 100 - August [2026] [MP3 320]", ["Charts", "Billboard Hot 100"]),
        ("Billboard Japan Hot 100 Singles Chart (19-July-2025)", ["Japanese", "Billboard Japan"]),  # not Hot 100's
        ("VA - Top 100 Italia - 26-06.2026 [MP3 320]", ["Italiano", "Top 100 Italia"]),
        ("MP3 NEW RELEASES 2025 EXTRA PACK WEEK 10", ["Charts", "New Music Releases"]),
        ("VA - Week Single (24.10.2025) Mp3 (320kbps)", ["Charts", "New Music Releases"]),
        ("Various Artists - Beatport Weekend Picks 14 April (2023)", ["Club", "Charts", "Beatport Weekend Picks"]),
        ("Top Songs of 2024 Italy (Mp3 320kbps)", ["Charts", "Top Songs of the Year"]),
    ],
)
def test_the_chart_lines_added_on_14_dec_2026(name, parts):
    """The owner's yes to the lines proposed from the incoming folder's review (14 Dec 2026). The monthly Hot 100
    packs have a line of their own: *Billboard Hot 100* would have sent Billboard Japan's Hot 100 to Charts."""
    assert place.chart_for(name, CHARTS)[1] == parts


@pytest.mark.parametrize(
    "name",
    [
        "Various Artists - Italian Pop Hits Top Charts (2024)",
        "BEATPORT  Warm Up Essentials 2025",
        "Radio Italia Summer Hits",
    ],
)
def test_compilations_with_chart_like_names_are_no_charts(name):
    assert place.chart_for(name, CHARTS) is None


def test_the_chart_folders_setting_is_checked_line_by_line():
    assert place.check_charts(place.DEFAULT_CHARTS) and place.check_charts("Hits* = Charts/Hits")
    for bad in ("Hits*", "= Charts", "Hits* = ", "Hits* = A\\B\\C\\D", "Hits* = Charts\\..", "Hits* = Char:ts"):
        with pytest.raises(ValueError):
            place.check_charts(bad)
    assert place.chart_map("not a line\nHits* = Charts\\Hits") == [("Hits*", ["Charts", "Hits"])]
    assert place.category_for("J-Pop", GENRES) == "Japanese" and place.category_for("Mandopop", GENRES) == "Chinese"


def test_a_chart_sent_is_copied_into_its_place(archive, places):
    chart = make_album(
        places[0] / "new" / "Billboard Hot 100 Singles Chart (06.12.2025) Mp3 320kbps",
        [(1, "A", "Act One", None), (2, "B", "Act Two", None)],
        "Billboard Hot 100",
        "Various Artists",
        "Pop",
    )
    app = _app()
    _send(app, chart)
    [plan] = _plans(app, "waiting")
    _go(app, plan)
    assert _tree(archive / "Charts") == [
        "Billboard Hot 100/Billboard Hot 100 Singles Chart (06.12.2025) Mp3 320kbps/01 A.mp3",
        "Billboard Hot 100/Billboard Hot 100 Singles Chart (06.12.2025) Mp3 320kbps/02 B.mp3",
    ]
