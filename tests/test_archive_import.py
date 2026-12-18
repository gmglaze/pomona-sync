"""Archive plugin, imports from the archive (17 Dec 2026): a folder or songs dropped from the archive folder are taken
by the plugin (never imported straight from the share), copied to the plugin's own temporary folder on this PC (checked,
timed, never in new or done), imported there as any local album is, what the import changed written back over the
archive's files (the old ones in its _to_delete; nothing changed, nothing written), and the copy removed once nothing
needs it. Offline: the archive is a folder of the test's own and the iPod is the app's fake one."""

import os
import shutil
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import config, jobs
from pomona.plugins import REGISTRY, registry
from pomona.plugins.archive import fetch, mirror, staging
from pomona.plugins.archive.pairs import FileRec, Pairs
from pomona.plugins.base import JobEnded
from pomona.server import PathRefused
from test_albumcheck import album as make_album
from test_archive_plugin import _album, _app, _look, _plans, _tree

# Pomona's own Explicit content plugin stays off: its gate is stood in for where a test needs one
pytestmark = pytest.mark.explicit_off


def STATE():
    return config.DATA / "plugins" / "archive"


SONGS = ["01 Fresh One First.mp3", "02 Fresh One Second.mp3"]


def _fresh(folder, name="Fresh One", artist="Some Artist"):
    """An album folder of two songs with titles of its own (the simulated iPod matches an album by its songs, so
    albums sharing song titles would be one album to it), tags that cleanup changes, and a cover image."""
    make_album(folder, [(1, f"{name} First", None, None), (2, f"{name} Second", None, None)], name, artist, "House")
    (folder / "folder.jpg").write_bytes(b"\xff\xd8\xff a picture")
    return folder


@pytest.fixture
def arch(places, tmp_path):
    """An archive folder holding Club/Some Artist/Fresh One, the plugin on (plans wait for Go)."""
    root = tmp_path / "Archive"
    _fresh(root / "Club" / "Some Artist" / "Fresh One")
    config.save_settings({"archive_folder": str(root), "plugins": {"archive": {"enabled": True}}})
    return root


@pytest.fixture
def album(arch):
    return arch / "Club" / "Some Artist" / "Fresh One"


def _hands_off(on=True):
    config.save_settings({"plugins": {"archive": {"hands_off": on}}})


def _plugin():
    return REGISTRY.get("archive")


def _idle(app, rounds=8):
    """Every job run to its end, the plugin's looks made, until nothing more starts."""
    seen = -1
    for _ in range(rounds):
        for j in app.jobs.list_jobs():
            wait(j)
        assert app.plugins.settle()
        app.plugins.refresh("archive")
        _look(app)
        for j in app.jobs.list_jobs():
            wait(j)
        app.plugins.refresh("archive")
        if len(app.jobs.list_jobs()) == seen:
            return
        seen = len(app.jobs.list_jobs())


def _drop(app, *paths):
    out = app.drop({"paths": [str(p) for p in paths]})
    assert app.plugins.settle()
    return out


def _kinds(app):
    return [j.kind for j in app.jobs.list_jobs()]


def _pairs():
    return Pairs(STATE()).all()


def _stat(root):
    return {rel: (os.stat(Path(root) / rel).st_size, os.stat(Path(root) / rel).st_mtime_ns) for rel in _tree(root)}


def _on_ipod(app):
    """The albums of this test's names on the iPod (the simulated one holds others of its own), with their songs."""
    lib = app.jobs.library_of(app.jobs.target())
    return sorted((a["album"], a["tracks"]) for a in (lib or {}).get("albums", []) if a["album"].startswith("Fresh"))


def _job(app, kind, n=0):
    """The nth job of a kind, waited for."""
    return wait([j for j in app.jobs.list_jobs() if j.kind == kind][n])


def _notes(app):
    return {n.uid: n for n in _plugin().activity(app.plugins.host(_plugin()))}


def _new_app():
    return _app()


# ---- the claim ----------------------------------------------------------------------------------------------------
def test_a_drop_from_the_archive_is_taken_by_the_plugin_and_planned_not_imported_straight(arch, album, places):
    app = _new_app()
    before = _stat(arch)
    out = _drop(app, album)
    assert out["jobs"] == [] and out["skipped"] == []
    [c] = out["claimed"]
    assert (c["plugin"], c["name"]) == ("archive", "Fresh One")
    assert _kinds(app) == []  # no import, preview or send of the share's own folder
    [plan] = _plans(app, "waiting")
    assert plan.kind == "import" and plan.title == "Import Fresh One from the archive"
    assert plan.params == {"folder": str(album), "files": []} and plan.origin == "found"
    assert [s.action for s in plan.steps] == ["copy", "send", "note", "note"]
    assert plan.steps[0].src == str(album) and plan.steps[0].dest == str(STATE() / "staging")
    assert plan.summary.startswith("2 songs, ") and "Fresh One" in plan.steps[0].text
    assert _stat(arch) == before and not (STATE() / "staging").exists()  # nothing before Go
    # a local folder is not the plugin's: the generic import takes it as ever
    local = _album(places[0] / "new" / "Local Album", name="Local Album")
    out = _drop(app, local)
    assert out["claimed"] == [] and [j["kind"] for j in out["jobs"]] == ["send"]


def test_a_folder_of_albums_and_chosen_songs_are_planned_one_album_each(arch, album, places):
    other = _fresh(arch / "Pop" / "Other Artist" / "Fresh Two", "Fresh Two", "Other Artist")
    app = _new_app()
    _drop(app, arch / "Club", other / "01 Fresh Two First.mp3", other / "02 Fresh Two Second.mp3")
    titles = sorted(p.title for p in _plans(app, "waiting"))
    assert titles == ["Import 2 songs of Fresh Two from the archive", "Import Fresh One from the archive"]
    [songs] = [p for p in _plans(app) if p.params["files"]]
    assert songs.params == {"folder": str(other), "files": ["01 Fresh Two First.mp3", "02 Fresh Two Second.mp3"]}
    # the archive folder itself holds thousands of albums: taken and left alone
    out = _drop(app, arch)
    assert [c["plugin"] for c in out["claimed"]] == ["archive"] and len(_plans(app)) == 2


def test_with_the_plugin_off_nothing_is_taken(arch, album):
    config.save_settings({"plugins": {"archive": {"enabled": False}}})
    app = _new_app()
    out = _drop(app, album)
    assert out["claimed"] == [] and len(out["jobs"]) == 1


# ---- the copy, the import and the write-back ---------------------------------------------------------------------
def test_an_album_is_copied_checked_imported_and_what_the_import_changed_goes_back_to_the_archive(arch, album, places):
    app = _new_app()
    original = {rel: (album / rel).read_bytes() for rel in _tree(album)}
    _drop(app, album)
    [plan] = _plans(app, "waiting")
    done = places[0] / "done"
    done.mkdir()
    config.save_settings({"file_done": True, "file_from": str(places[0] / "new"), "file_to": str(done)})
    app.plugins.go("archive", plan.id)
    imp = _job(app, "archive.import")
    assert imp.kind == "archive.import" and imp.state == "done"
    assert any(
        line.endswith("each file checked against the archive's") and "copied 2 songs" in line for line in imp.log
    )
    [pair] = _pairs()
    copy = Path(pair.pc)
    assert pair.staged and pair.archive == str(album) and copy.name == "Fresh One"
    assert staging.root_of(STATE()) in copy.parents  # the plugin's own temporary folder, never new or done
    app.check_paths([str(copy), str(copy / SONGS[0])])  # an import may use it, as it does the unzipped folder...
    for elsewhere in (STATE() / "pairs.json", STATE(), config.DATA):
        with pytest.raises(PathRefused):
            app.check_paths([str(elsewhere)])  # ...and nothing else of the plugin's or the app's
    assert sorted(pair.files) == _tree(album) and all(
        pair.files[rel].sha256 == mirror.sha256(album / rel) for rel in pair.files
    )
    send = _job(app, "send")
    assert send.kind == "send" and send.verdict == "PASS" and send.params["folder"] == str(copy)
    assert _on_ipod(app) == [("Fresh One", 2)]
    # core never writes the archive: until the plugin's own sync, it holds every file as it was
    assert {rel: (album / rel).read_bytes() for rel in _tree(album)} == original
    assert _tree(places[0] / "new") == [] and _tree(done) == []  # never in new or done, and filing left it alone
    assert app.plugins.settle()
    _look(app)
    [sync] = _plans(app, "waiting")  # the cleaned tags, to be written over the archive's: it waits for Go
    assert sync.kind == "sync" and [p.kind for p in _plans(app)] == ["import", "sync"]  # never a "copy" of a new album
    assert copy.is_dir()  # kept until the archive has it
    app.plugins.go("archive", sync.id)
    _idle(app)
    assert _tree(album) == sorted(original)
    changed = [rel for rel in SONGS if (album / rel).read_bytes() != original[rel]]
    assert changed == SONGS  # their tags were cleaned
    away = arch / "Club" / "Some Artist" / "_to_delete" / "Fresh One"
    assert sorted(_tree(away)) == SONGS and all((away / rel).read_bytes() == original[rel] for rel in SONGS)
    assert (album / "folder.jpg").read_bytes() == original["folder.jpg"]
    assert not copy.exists() and not Path(pair.staged).exists()
    assert _pairs() == []
    assert _notes(app)[send.uid].line == "Imported Fresh One from the archive: 2 files updated in the archive"


def test_an_import_from_the_archive_writes_back_even_with_copy_later_changes_off(arch, album):
    """Copy later changes is about albums kept on this PC: an import from the archive always brings the archive's album
    in line with what the import made of it (owner, 17 Dec 2026)."""
    config.save_settings({"plugins": {"archive": {"hands_off": True, "settings": {"later_changes": False}}}})
    app = _new_app()
    original = {rel: (album / rel).read_bytes() for rel in _tree(album)}
    _drop(app, album)
    _idle(app)
    assert [rel for rel in SONGS if (album / rel).read_bytes() != original[rel]] == SONGS  # cleaned tags written back
    away = arch / "Club" / "Some Artist" / "_to_delete" / "Fresh One"
    assert sorted(_tree(away)) == SONGS and _pairs() == []


def test_importing_again_changes_nothing_in_the_archive_and_the_album_on_the_ipod_is_updated_in_place(arch, album):
    _hands_off()
    app = _new_app()
    _drop(app, album)
    _idle(app)
    assert _on_ipod(app) == [("Fresh One", 2)] and _pairs() == []
    before, bin_ = _stat(arch), _tree(arch / "Club" / "Some Artist" / "_to_delete")
    _drop(app, album)
    _idle(app)
    assert _stat(arch) == before and _tree(arch / "Club" / "Some Artist" / "_to_delete") == bin_  # nothing written
    assert _on_ipod(app) == [("Fresh One", 2)]  # the album already there, not added twice
    sends = [j for j in app.jobs.list_jobs() if j.kind == "send"]
    assert len(sends) == 2 and all(j.verdict == "PASS" for j in sends)
    assert _plans(app)[-1].kind == "import" and [p.kind for p in _plans(app)].count("sync") == 1
    assert not (STATE() / "staging").exists() or _tree(STATE() / "staging") == []
    assert _notes(app)[sends[1].uid].line == "Imported Fresh One from the archive: nothing changed in the archive"
    assert all(not p.staged for p in _pairs())


def test_the_route_imports_chosen_songs_only_and_leaves_the_albums_other_songs_alone(arch, album):
    _hands_off()
    app = _new_app()
    original = {rel: (album / rel).read_bytes() for rel in _tree(album)}
    p, r = _plugin(), _plugin().routes[0]
    out = app.plugins.run_route(p, r, {"folder": str(album), "files": ["02 Fresh One Second.mp3"]})
    [job] = out["jobs"]
    wait(app.jobs.get_job(job["id"]))
    [pair] = _pairs()
    assert sorted(pair.files) == ["02 Fresh One Second.mp3", "folder.jpg"]  # just that song, and the cover
    assert _tree(Path(pair.pc)) == ["02 Fresh One Second.mp3", "folder.jpg"]
    send = _job(app, "send")
    assert send.params["files"] == ["02 Fresh One Second.mp3"] and send.verdict == "PASS"
    assert _on_ipod(app) == [("Fresh One", 1)]
    assert app.plugins.settle()
    _idle(app)
    assert (album / "01 Fresh One First.mp3").read_bytes() == original["01 Fresh One First.mp3"]
    assert (album / "02 Fresh One Second.mp3").read_bytes() != original["02 Fresh One Second.mp3"]
    away = arch / "Club" / "Some Artist" / "_to_delete" / "Fresh One"
    assert _tree(away) == ["02 Fresh One Second.mp3"]  # only the song that was imported; the other is not "gone"
    assert _pairs() == []


def test_a_song_the_import_renamed_is_renamed_in_the_archive_and_the_old_file_moved_aside(arch, album, monkeypatch):
    real = staging.send_ended

    def renamed(host, store, job):
        got = real(host, store, job)
        pair = store.find(job.params["folder"])
        if got and pair is not None:  # what Explicit content does to a song it marks: EXPLICIT in the name
            copy = Path(pair.pc)
            os.rename(copy / "02 Fresh One Second.mp3", copy / "02 Fresh One Second EXPLICIT.mp3")
        return got

    monkeypatch.setattr(staging, "send_ended", renamed)
    _hands_off()
    app = _new_app()
    _drop(app, album)
    _idle(app)
    assert _tree(album) == ["01 Fresh One First.mp3", "02 Fresh One Second EXPLICIT.mp3", "folder.jpg"]
    away = arch / "Club" / "Some Artist" / "_to_delete" / "Fresh One"
    assert "02 Fresh One Second.mp3" in _tree(away) and _pairs() == []


def test_the_copy_stays_while_a_flagged_song_waits_and_goes_after(arch, album, monkeypatch):
    waiting = ["2 of its songs wait for an explicit-content decision (Cleanup)"]
    monkeypatch.setattr(registry, "holds_folder", lambda folder, flagged: waiting[0] if waiting else "")
    _hands_off()
    app = _new_app()
    _drop(app, album)
    _idle(app)
    [pair] = _pairs()
    assert Path(pair.pc).is_dir() and pair.sent > 0 and _tree(album)  # the archive has it, the copy is kept
    assert pair.line == (
        "Imported Fresh One from the archive: waiting for its explicit songs "
        "(2 of its songs wait for an explicit-content decision (Cleanup))"
    )
    note = _notes(app)[pair.send_uid]
    assert "waiting for its explicit songs" in note.line and not note.need
    [view] = [v for v in app.plugins.view() if v["id"] == "archive"]
    assert view["status"]["line"].endswith("1 album being imported from it")
    waiting.clear()  # settled: the scan, the owner's decision, the clean copies
    _idle(app)
    assert _pairs() == [] and not Path(pair.pc).exists()
    assert _notes(app)[pair.send_uid].line == "Imported Fresh One from the archive: 2 files updated in the archive"


def test_a_clean_copy_made_while_it_waits_reaches_the_archive_too(arch, album, monkeypatch):
    waiting = ["1 of its songs wait for an explicit-content decision (Cleanup)"]
    monkeypatch.setattr(registry, "holds_folder", lambda folder, flagged: waiting[0] if waiting else "")
    _hands_off()
    app = _new_app()
    _drop(app, album)
    _idle(app)
    [pair] = _pairs()
    copy = Path(pair.pc)
    shutil.copy(
        copy / "02 Fresh One Second.mp3", copy / "02 Fresh One Second CLEAN.mp3"
    )  # what Make clean versions leaves
    waiting.clear()
    _idle(app)
    assert (album / "02 Fresh One Second CLEAN.mp3").is_file() and _pairs() == [] and not copy.exists()


# ---- failures keep the copy -------------------------------------------------------------------------------------
def test_a_send_whose_tags_couldnt_be_written_back_keeps_the_copy_and_says_why(arch, album, monkeypatch):
    from pomona.jobs import album as jobs_album

    monkeypatch.setattr(jobs_album, "write_back", lambda *a, **k: [{"file": "x.mp3", "error": "locked"}])
    _hands_off()
    app = _new_app()
    before = _stat(arch)
    _drop(app, album)
    _idle(app)
    [pair] = _pairs()
    why = "its cleaned tags couldn't all be written to the temporary copy, which is kept"
    assert Path(pair.pc).is_dir() and pair.note == why and not pair.sent
    assert _stat(arch) == before  # nothing written to the archive
    [view] = [v for v in app.plugins.view() if v["id"] == "archive"]
    assert f"Fresh One, imported from the archive: {why}." in view["status"]["needs"]
    note = _notes(app)[pair.send_uid]
    assert note.need and note.line == f"Imported Fresh One from the archive: {why}"
    # a week on, with nothing pending, it is cleaned up
    Pairs(STATE()).update(pair.id, added=pair.added - 8 * 86400)
    _look(app)
    assert _pairs() == [] and not Path(pair.pc).exists()
    assert "not finished within a week" in _notes(app)[pair.send_uid].line


def test_a_copy_that_cant_be_removed_stays_and_says_why(arch, album, monkeypatch):
    def refuse(state, folder):
        raise PermissionError("in use")

    monkeypatch.setattr(staging, "remove", refuse)
    _hands_off()
    app = _new_app()
    _drop(app, album)
    _idle(app)
    [pair] = _pairs()
    assert pair.note.startswith("its temporary copy couldn't be removed (PermissionError: in use)")
    assert Path(pair.pc).is_dir() and "couldn't be removed" in _notes(app)[pair.send_uid].line


def test_a_failed_copy_leaves_nothing_behind_and_a_failed_send_keeps_the_copy(arch, album, monkeypatch):
    real = mirror.copy_in
    calls = []

    def flaky(src, dest, first=None):
        calls.append(src.name)
        if len(calls) == 2:
            raise mirror.NotCopied("02 Second Song.mp3: its copy didn't read back as the file it came from")
        return real(src, dest, first)

    monkeypatch.setattr(mirror, "copy_in", flaky)
    _hands_off()
    app = _new_app()
    _drop(app, album)
    _idle(app)
    imp = _job(app, "archive.import")
    assert imp.state == "failed" and "didn't read back" in imp.error
    assert (_pairs() == [] and not (STATE() / "staging").exists()) or _tree(STATE() / "staging") == []
    assert _kinds(app) == ["archive.import"]  # no send of half an album
    assert _plans(app)[0].state == "failed"


def test_a_cancelled_send_keeps_the_copy(arch, album):
    app = _new_app()
    _drop(app, album)
    [plan] = _plans(app, "waiting")
    app.plugins.go("archive", plan.id)
    _job(app, "archive.import")
    _job(app, "send")
    [pair] = _pairs()
    ended = JobEnded.of("send", "cancelled", None, {"folder": pair.pc}, {}, "uid1", "Import")
    store = Pairs(STATE())
    assert staging.send_ended(app.plugins.host(_plugin()), store, ended) is False
    assert "the send cancelled; its temporary copy is kept" in store.find(pair.pc).note


# ---- the route ---------------------------------------------------------------------------------------------------
def test_the_route_refuses_what_is_outside_the_archive_and_an_archive_out_of_reach(arch, album, places, tmp_path):
    app = _new_app()
    p, r = _plugin(), _plugin().routes[0]
    assert (r.name, r.method) == ("import", "POST")
    local = _album(places[0] / "new" / "Local Album", name="Local Album")
    for outside in (local, arch, arch.parent, album / ".." / ".." / "..", tmp_path / "Archive2" / "Album"):
        with pytest.raises(ValueError, match="is not inside the archive folder"):
            app.plugins.run_route(p, r, {"folder": str(outside)})
    for bad in ({}, {"folder": 5}, {"folder": str(album), "files": "x"}, {"folder": str(album), "files": [3]}):
        with pytest.raises(ValueError):
            app.plugins.run_route(p, r, bad)
    with pytest.raises(ValueError, match=r"02 Nope\.mp3 is not in Fresh One in the archive"):
        app.plugins.run_route(p, r, {"folder": str(album), "files": ["02 Nope.mp3"]})
    away = tmp_path / "Archive (unplugged)"
    arch.rename(away)  # the NAS offline
    with pytest.raises(ValueError, match="The archive isn't reachable now: nothing was queued"):
        app.plugins.run_route(p, r, {"folder": str(album)})
    away.rename(arch)
    assert app.jobs.list_jobs() == [] and _pairs() == []
    config.save_settings({"archive_folder": ""})
    with pytest.raises(ValueError, match="No archive folder is set"):
        app.plugins.run_route(p, r, {"folder": str(album)})


def test_the_route_queues_each_album_of_a_folder_for_the_ipod_shown(arch, album):
    other = _fresh(arch / "Club" / "Some Artist" / "Fresh Two", "Fresh Two")
    app = _new_app()
    p, r = _plugin(), _plugin().routes[0]
    out = app.plugins.run_route(p, r, {"folder": str(arch / "Club" / "Some Artist")})
    assert [j["title"] for j in out["jobs"]] == [
        "Import Fresh One from the archive",
        "Import Fresh Two from the archive",
    ]
    _idle(app)
    sends = [j for j in app.jobs.list_jobs() if j.kind == "send"]
    assert [j.udid for j in sends] == [app.jobs.target()] * 2 and other.is_dir()
    assert _on_ipod(app) == [("Fresh One", 2), ("Fresh Two", 2)]
    with pytest.raises(ValueError, match="doesn't know an iPod"):
        app.plugins.run_route(p, r, {"folder": str(album), "device": "NOT-AN-IPOD"})


def test_several_albums_are_queued_and_copied_one_after_the_next(arch, album):
    for n in ("Fresh Two", "Fresh Three"):
        _fresh(arch / "Club" / "Some Artist" / n, n)
    _hands_off()
    app = _new_app()
    _drop(app, arch / "Club" / "Some Artist")
    _idle(app)
    imports = [j for j in app.jobs.list_jobs() if j.kind == "archive.import"]
    assert [j.title.split(": ", 1)[1] for j in imports] == [
        f"Import {n} from the archive" for n in ("Fresh One", "Fresh Three", "Fresh Two")
    ]
    assert all(j.state == "done" for j in imports) and imports[0].finished <= imports[1].started
    assert _on_ipod(app) == [("Fresh One", 2), ("Fresh Three", 2), ("Fresh Two", 2)]
    assert _pairs() == []


# ---- the pieces --------------------------------------------------------------------------------------------------
def test_the_copy_takes_songs_and_small_files_only_and_says_how_fast(album, tmp_path, monkeypatch):
    (album / "booklet.pdf").write_bytes(b"x" * 50)
    (album / "Masterclass.m4v").write_bytes(b"x" * 5000)
    monkeypatch.setattr(fetch, "SMALL", 1000)
    assert sorted(fetch.wanted(album)) == [
        "01 Fresh One First.mp3",
        "02 Fresh One Second.mp3",
        "booklet.pdf",
        "folder.jpg",
    ]
    assert sorted(fetch.wanted(album, ["02 fresh one second.MP3"])) == [
        "02 Fresh One Second.mp3",
        "booklet.pdf",
        "folder.jpg",
    ]
    with pytest.raises(ValueError, match=r"03 Nope\.mp3 is not in Fresh One"):
        fetch.wanted(album, ["03 Nope.mp3"])
    with pytest.raises(ValueError, match=r"folder\.jpg is not in Fresh One"):
        fetch.wanted(album, ["folder.jpg"])
    said = []
    dest = tmp_path / "copy" / "Fresh One"
    recs = fetch.copy_album(album, dest, fetch.wanted(album), lambda: None, said.append)
    assert _tree(dest) == ["01 Fresh One First.mp3", "02 Fresh One Second.mp3", "booklet.pdf", "folder.jpg"]
    assert said[-1].startswith("copied 2 songs, ") and " s, " in said[-1] and "MB/s" in said[-1]
    for rel, rec in recs.items():
        st = os.stat(dest / rel)
        assert rec == FileRec(st.st_size, mirror.sha256(album / rel), st.st_mtime_ns)
        assert st.st_mtime_ns == mirror.listing(album)[rel][1]  # the archive's time kept
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="no MP3s"):
        fetch.wanted(tmp_path / "empty")


def test_a_copy_that_doesnt_check_out_or_is_cancelled_is_removed(album, tmp_path, monkeypatch):
    dest = tmp_path / "copy" / "Fresh One"
    real = mirror.sha256
    monkeypatch.setattr(
        mirror,
        "sha256",
        lambda p: "0" * 64 if p.parent.name.startswith(mirror.TEMP) or p.name.startswith(mirror.TEMP) else real(p),
    )
    with pytest.raises(mirror.NotCopied):
        fetch.copy_album(album, dest, fetch.wanted(album), lambda: None, lambda m: None)
    assert not dest.exists()
    monkeypatch.setattr(mirror, "sha256", real)
    n = []

    def check():
        n.append(1)
        if len(n) > 1:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError):
        fetch.copy_album(album, dest, fetch.wanted(album), check, lambda m: None)
    assert not dest.exists()
    monkeypatch.setattr(fetch, "SPARE", 10**18)
    with pytest.raises(fetch.NotEnoughRoom, match="not enough free space"):
        fetch.copy_album(album, dest, fetch.wanted(album), lambda: None, lambda m: None)


def test_a_sync_of_a_copy_moves_only_the_files_it_was_given(album, tmp_path):
    copy = tmp_path / "copy"
    recs = fetch.copy_album(album, copy, fetch.wanted(album, ["01 Fresh One First.mp3"]), lambda: None, lambda m: None)
    (copy / "01 Fresh One First.mp3").write_bytes(b"changed")
    done = mirror.Synced(files={})
    mirror.sync(copy, album, recs, lambda: None, lambda m: None, done, only_recorded=True)
    assert done.copied == ["01 Fresh One First.mp3"] and list(done.moved) == ["01 Fresh One First.mp3"]
    assert (album / "02 Fresh One Second.mp3").is_file()  # never copied here: not "gone"
    again = mirror.Synced(files={})
    mirror.sync(copy, album, recs, lambda: None, lambda m: None, again)  # an album's own sync would have moved it
    assert not (album / "02 Fresh One Second.mp3").exists()


def test_only_the_plugins_own_staging_folder_is_ever_removed(tmp_path):
    state = tmp_path / "state"
    mine = staging.root_of(state) / "uid1"
    (mine / "Album").mkdir(parents=True)
    other = tmp_path / "owners"
    other.mkdir()
    for bad in (other, staging.root_of(state), state, tmp_path):
        with pytest.raises(ValueError, match="not one of the archive plugin's temporary copies"):
            staging.remove(state, bad)
    assert other.is_dir() and state.is_dir()
    staging.remove(state, mine)
    assert not mine.exists()
    staging.remove(state, mine)  # already gone: nothing to do


def test_housekeeping_removes_a_leftover_copy_nothing_names_after_a_week(arch, album):
    state = STATE()
    old, young = staging.root_of(state) / "old", staging.root_of(state) / "young"
    for d in (old, young):
        (d / "Album").mkdir(parents=True)
        (d / "Album" / "x.mp3").write_bytes(b"x")
    t = os.stat(old).st_mtime - 9 * 86400
    os.utime(old, (t, t))
    _plugin().housekeeping(os.stat(young).st_mtime + 1, {})
    assert not old.exists() and young.is_dir()


def test_an_album_another_plugin_owns_still_comes_back_from_the_archive_changed(arch, example, places):
    owned = _fresh(arch / "Club" / "Ex" / "Release 1", "Release 1", "EX TEST")
    _hands_off()
    app = _new_app()
    original = (owned / "01 Release 1 First.mp3").read_bytes()
    _drop(app, owned)
    _idle(app)
    assert (
        owned / "01 Release 1 First.mp3"
    ).read_bytes() != original and _pairs() == []  # no special case for any album
    assert [p.kind for p in _plans(app)] == ["import", "sync"]


def test_the_plugin_declares_what_it_adds():
    from pomona.plugins.archive import Archive

    assert Archive.claims_drops and [k.name for k in Archive.jobs] == ["copy", "sync", "import"]
    assert {k.lane for k in Archive.jobs} == {"archive"} and [r.name for r in Archive.routes] == [
        "import",
        "state",
        "items",
        "album",
        "cover",
    ]


def test_a_send_of_chosen_songs_counts_for_a_copy_only_when_asked():
    from pomona.plugins.archive import events

    ended = JobEnded.of(
        "send", "done", "PASS", {"folder": "/s/Album", "files": ["01 a.mp3"]}, {"tag_report": {"album_artist": "A"}}
    )
    assert events.sent(ended) is None and events.sent(ended, songs=True) == (Path("/s/Album"), "A")


# ---- importing the same album again (18 Dec 2026) ---------------------------------------------------------------
def _hold_the_ipod(monkeypatch, app, held):
    """The iPod "not connected" while held[0] is set: a send then waits in the queue."""
    real = type(app.jobs)._device_ready

    def ready(self, job, poll=True):
        return (False, "the iPod isn't connected") if held[0] else real(self, job, poll)

    monkeypatch.setattr(type(app.jobs), "_device_ready", ready)
    monkeypatch.setattr(app.jobs, "wait_for_device", True)


def _import(app, album, files=None):
    p, r = _plugin(), _plugin().routes[0]
    body = {"folder": str(album)}
    if files:
        body["files"] = files
    [job] = app.plugins.run_route(p, r, body)["jobs"]
    return wait(app.jobs.get_job(job["id"]))


def _loud(monkeypatch, title):
    """The lyrics screen on, and strong words found in the song of this title (no network)."""
    import json

    from pomona.plugins.explicit_content import lyricscheck

    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": True}}), encoding="utf-8"
    )
    found = {"found": True, "instrumental": False, "strong": 2, "mild": 0, "labels": ["s-word"], "match": {"id": 1}}
    quiet = {"found": False, "instrumental": False, "strong": 0, "mild": 0, "labels": [], "match": None}
    monkeypatch.setattr(lyricscheck, "check", lambda artist, t, *a: dict(found if t == title else quiet))


def test_a_second_import_while_the_first_send_waits_for_the_ipod_queues_no_second_send(arch, album, monkeypatch):
    _hands_off()
    app = _new_app()
    held = [True]
    _hold_the_ipod(monkeypatch, app, held)
    first = _import(app, album)
    [send] = [j for j in app.jobs.list_jobs() if j.kind == "send"]
    assert first.state == "done" and send.state == "waiting"
    again = _import(app, album)
    assert again.state == "done" and again.result["already"] is True and again.result["send"] == send.id
    assert again.result["files"] == 0 and again.result["copy"] == first.result["copy"]
    assert any("Fresh One is being imported already: its send waits for " in line for line in again.log)
    assert [j.kind for j in app.jobs.list_jobs()].count("send") == 1  # nothing queued twice
    assert len(_pairs()) == 1 and len(_tree(STATE() / "staging")) == len(_tree(Path(first.result["copy"]).parent))
    held[0] = False
    _idle(app)
    assert _on_ipod(app) == [("Fresh One", 2)] and _pairs() == []


def test_importing_again_after_a_stop_for_review_reuses_the_copy_and_needs_you_once(arch, album, monkeypatch):
    from pomona import imports

    _loud(monkeypatch, "Fresh One Second")
    config.save_settings({"plugins": {"explicit": {"enabled": True}}})  # its lyrics screen stops the send
    _hands_off()
    app = _new_app()
    first = _import(app, album)
    send1 = wait(next(j for j in app.jobs.list_jobs() if j.kind == "send"))
    assert (send1.state, send1.verdict) == ("done", "REVIEW")
    assert imports.attention(app.jobs) == 1
    [pair1] = _pairs()
    second = _import(app, album)
    assert (
        second.result["copy"] == first.result["copy"] and second.result["files"] == 0 and "already" not in second.result
    )
    assert any(
        line.endswith("Fresh One: using the copy already on this PC from the earlier import") for line in second.log
    )
    send2 = wait([j for j in app.jobs.list_jobs() if j.kind == "send"][1])
    assert send2.params["folder"] == send1.params["folder"] and send2.verdict == "REVIEW"
    [pair2] = _pairs()
    assert pair2.id == pair1.id and pair2.send_uid == send2.uid  # one pair, one copy, the newer send
    assert len(_tree(STATE() / "staging")) == len(_tree(Path(pair1.pc).parent))
    rows = [e for e in imports.entries(app.jobs) if e["attention"]]
    assert [e["uid"] for e in rows] == [send2.uid] and imports.attention(app.jobs) == 1  # needs you: once


def test_an_import_wanting_a_song_the_waiting_copy_lacks_makes_a_fresh_copy(arch, album, monkeypatch):
    _hands_off()
    app = _new_app()
    held = [True]
    _hold_the_ipod(monkeypatch, app, held)
    first = _import(app, album, ["02 Fresh One Second.mp3"])
    assert sorted(_pairs()[0].files) == ["02 Fresh One Second.mp3", "folder.jpg"]
    whole = _import(app, album)  # the whole album: the first copy has no first song
    assert whole.result["copy"] != first.result["copy"] and whole.result["files"] == 3 and "already" not in whole.result
    assert len(_pairs()) == 2
    # the other way round: a selection of what a waiting copy holds takes that copy
    part = _import(app, album, ["01 Fresh One First.mp3"])
    assert part.result["copy"] == whole.result["copy"] and part.result["files"] == 0
    held[0] = False


def test_a_never_sent_older_copy_is_removed_when_a_newer_one_is_reused(arch, album, monkeypatch):
    _hands_off()
    app = _new_app()
    held = [True]
    _hold_the_ipod(monkeypatch, app, held)

    def cancel_sends():
        for j in app.jobs.list_jobs():
            if j.kind == "send" and j.state in jobs.ACTIVE:
                app.jobs.cancel(j.id)
                wait(j)

    part = _import(app, album, ["02 Fresh One Second.mp3"])
    cancel_sends()  # its send never passed: the copy stays, never sent
    whole = _import(app, album)  # the first copy lacks a song: a copy of its own
    cancel_sends()
    assert whole.result["copy"] != part.result["copy"] and len(_pairs()) == 2
    older = Path(part.result["copy"]).parent
    again = _import(app, album)
    assert again.result["copy"] == whole.result["copy"] and again.result["files"] == 0
    assert not older.exists() and Path(whole.result["copy"]).is_dir()  # the older, never-sent copy is gone
    assert [Path(p.pc) for p in _pairs()] == [Path(whole.result["copy"])]
    held[0] = False
    _idle(app)
    assert _on_ipod(app) == [("Fresh One", 2)]
