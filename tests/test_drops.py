"""Drops (pomona/drops.py, POST /api/drop): each dropped path classified by the file system, not by its name; a
folder of album folders imports each one; songs are grouped by their folder; a zip is extracted (the unzip job) and
each album in it imported; what is skipped is said, with why; plugins see the items first. And zips waiting in the
incoming folder, listed in the New view."""

import json
import zipfile
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import config, drops, jobs, server
from pomona.devices import store
from pomona.plugins.auto_import import listing
from sim import album_folder


def _zip(path: Path, entries: dict[str, Path]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, f in entries.items():
            z.write(f, name)
    return path


def _post(req, app, body):
    code, _, out = req(
        "/api/drop", data=json.dumps(body).encode(), headers={"X-Token": app.token, "Content-Type": "application/json"}
    )
    return code, json.loads(out)


# ---- classify, by the file system -----------------------------------------------------------------------------
def test_a_path_is_what_the_file_system_says_it_is(places):
    music, _ = places
    vol = album_folder(music / "Best Of, Vol. 2", ["Song"])  # a folder whose name looks like a file
    song = next(vol.glob("*.mp3"))
    real_zip = _zip(music / "album.zip", {"01.mp3": song})
    fake_zip = music / "notes.zip"
    fake_zip.write_text("not a zip", encoding="utf-8")
    (music / "cover.jpg").write_bytes(b"j")
    got = {Path(p).name: drops.classify(str(p)).kind for p in (vol, song, real_zip, fake_zip, music / "cover.jpg")}
    assert got == {vol.name: "folder", song.name: "mp3", "album.zip": "zip", "notes.zip": "other", "cover.jpg": "other"}
    assert drops.classify(str(music / "gone")).kind == "missing"


def test_a_folder_of_albums_imports_each_and_songs_are_grouped_by_their_folder(places):
    music, _ = places
    a = album_folder(music / "Collection" / "Album A", ["One"], album="Album A")
    b = album_folder(music / "Collection" / "Artist" / "Album B", ["One"], album="Album B")
    c = album_folder(music / "Album C", ["One", "Two", "Three"], album="Album C")
    (music / "Empty").mkdir()
    songs = sorted(c.glob("*.mp3"))
    items = [
        drops.classify(str(p)) for p in (music / "Collection", songs[0], songs[2], music / "Empty", music / "x.txt")
    ]
    p = drops.plan(items)
    assert p.imports == [
        {"folder": str(a)},
        {"folder": str(b)},
        {"folder": str(c), "files": [songs[0].name, songs[2].name]},
    ]
    assert [(s["name"], s["why"]) for s in p.skipped] == [
        ("Empty", "no songs in it, or in album folders under it"),
        ("x.txt", "not there any more"),
    ]


def test_a_drop_makes_at_most_max_albums_imports(places, monkeypatch):
    music, _ = places
    monkeypatch.setattr(drops, "MAX_ALBUMS", 2)
    for n in "ABC":
        album_folder(music / "Many" / n, ["One"], album=n)
    p = drops.plan([drops.classify(str(music / "Many"))])
    assert len(p.imports) == 2 and "more than 2 albums" in p.skipped[0]["why"]


def test_zips_with_an_album_are_extracted_and_others_skipped_with_why(places):
    music, _ = places
    song = next(album_folder(music / "src", ["One"]).glob("*.mp3"))
    good = _zip(music / "good.zip", {"Album/01 One.mp3": song})
    docs = music / "docs.zip"
    with zipfile.ZipFile(docs, "w") as z:
        z.writestr("readme.txt", "hi")
    evil = _zip(music / "evil.zip", {"../01 One.mp3": song})
    p = drops.plan([drops.classify(str(x)) for x in (good, docs, evil)])
    assert p.zips == [str(good)] and p.imports == []
    assert [(s["name"], s["why"][:20]) for s in p.skipped] == [
        ("docs.zip", "no mp3 album in it"),
        ("evil.zip", "it has an entry Pomo"),
    ]


# ---- POST /api/drop ---------------------------------------------------------------------------------------------
@pytest.fixture
def quiet(api, monkeypatch):
    """The API, with jobs queued but never run (each is only recorded)."""
    app, _port, _req = api
    app.jobs.previews.submit = lambda *a, **k: None
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))
    return api


def test_a_mixed_drop_queues_one_import_per_album_and_one_unzip_per_zip(quiet, places):
    app, _port, req = quiet
    music, _ = places
    a = album_folder(music / "Drop" / "Album A", ["One"], album="Album A")
    b = album_folder(music / "Drop" / "Album B", ["One", "Two"], album="Album B")
    song = sorted(b.glob("*.mp3"))[1]
    z = _zip(music / "Zipped.zip", {"01 One.mp3": next(a.glob("*.mp3"))})
    code, out = _post(req, app, {"paths": [str(music / "Drop"), str(song), str(z), str(music / "nope.flac")]})
    assert code == 200, out
    kinds = [(j["kind"], j["title"]) for j in out["jobs"]]
    assert kinds == [
        ("send", "Import Album A"),
        ("send", "Import Album B"),
        ("send", "Import 1 song from Album B"),
        ("unzip", "Unzip Zipped.zip"),
    ]
    assert [s["name"] for s in out["skipped"]] == ["nope.flac"] and out["claimed"] == []
    sends = [j for j in app.jobs.list_jobs() if j.kind == "send"]
    assert all(j.params["auto"] is True for j in sends) and sends[2].params["files"] == [song.name]
    assert sends[2].params["remove_missing"] is False and sends[0].params["remove_missing"] is True


def test_with_review_on_a_drop_makes_checks(quiet, places):
    app, _port, req = quiet
    music, _ = places
    config.save_settings({"import_without_review": False})
    album_folder(music / "Album A", ["One"])
    code, out = _post(req, app, {"paths": [str(music / "Album A")]})
    assert code == 200 and [j["kind"] for j in out["jobs"]] == ["preview"]


def test_one_song_dropped_on_a_row_is_a_replace_for_the_window_to_confirm(quiet, places):
    app, _port, req = quiet
    music, _ = places
    song = next(album_folder(music / "Album A", ["One"]).glob("*.mp3"))
    code, out = _post(req, app, {"paths": [str(song)], "row": True})
    assert code == 200 and out["replace"] == str(song) and app.jobs.list_jobs() == []
    code, out = _post(req, app, {"paths": [str(song), str(music / "Album A")], "row": True})
    assert "replace" not in out and len(out["jobs"]) == 2  # more than one song: imports


@pytest.mark.parametrize("bad", [{}, {"paths": []}, {"paths": "C:/x"}, {"paths": ["x"] * 501}, {"paths": [5]}])
def test_a_drop_without_proper_paths_is_refused(quiet, bad):
    app, _port, req = quiet
    code, _out = _post(req, app, bad)
    assert code == 400 and app.jobs.list_jobs() == []


def test_a_drop_outside_the_music_folders_is_refused_unless_it_was_dropped_this_run(quiet, places):
    app, _port, req = quiet
    _, downloads = places
    album_folder(downloads / "Album", ["One"])
    code, out = _post(req, app, {"paths": [str(downloads / "Album")]})
    assert code == 403 and str(downloads / "Album") in out["error"] and app.jobs.list_jobs() == []
    app.allow([str(downloads / "Album")])  # what the window's drop does
    assert _post(req, app, {"paths": [str(downloads / "Album")]})[0] == 200


def test_the_plugins_see_a_drop_first(example, quiet, places):
    app, _port, req = quiet
    music, _ = places
    mine = album_folder(music / "new" / "EXAMPLE Release 2", ["One"], album="EXAMPLE Release 2", album_artist="EX TEST")
    other = album_folder(music / "new" / "Album A", ["One"])
    code, out = _post(req, app, {"paths": [str(mine), str(other)]})
    assert code == 200 and [j["title"] for j in out["jobs"]] == ["Import Album A"]
    (c,) = out["claimed"]
    assert c["plugin"] == "example" and c["proposal"]["steps"][0]["action"] == "copy"


# ---- the unzip job ----------------------------------------------------------------------------------------------
def test_a_dropped_zip_is_extracted_into_the_incoming_folder_and_each_album_imported(places):
    music, _ = places
    config.save_settings({"file_from": str(music / "new")})
    a = album_folder(music / "src" / "A", ["One"], album="Pack A")
    b = album_folder(music / "src" / "B", ["One"], album="Pack B")
    z = _zip(
        music / "Pack.zip", {"Pack/A/01 One.mp3": next(a.glob("*.mp3")), "Pack/B/01 One.mp3": next(b.glob("*.mp3"))}
    )
    m = jobs.Manager(fake_device=True)
    held = []
    m.submit = lambda j: held.append(j) or j
    job = m.run_now(jobs.Job("unzip", "Unzip Pack.zip", {"zip": str(z), "udid": store.FAKE}, device=False))
    assert job.state == "done" and job.verdict == "PASS", job.error
    dest = music / "new" / "Pack"
    assert job.result["folder"] == str(dest) and job.result["albums"] == [str(dest / "A"), str(dest / "B")]
    assert [(j.kind, j.title, j.udid, j.params["folder"]) for j in held] == [
        ("send", "Import A", store.FAKE, str(dest / "A")),
        ("send", "Import B", store.FAKE, str(dest / "B")),
    ]
    assert z.exists()


def test_without_an_incoming_folder_a_zip_goes_to_pomonas_own_and_the_api_may_use_it(api, places):
    app, _port, _req = api
    music, _ = places
    a = album_folder(music / "src" / "A", ["One"], album="Alone")
    z = _zip(music / "Alone.zip", {"01 One.mp3": next(a.glob("*.mp3"))})
    m = jobs.Manager(fake_device=True)
    m.submit = lambda j: j
    job = m.run_now(jobs.Job("unzip", "Unzip", {"zip": str(z)}, device=False))
    assert job.result["folder"] == str(config.UNZIPPED / "Alone") and "Pomona's unzipped folder" in job.log[0]
    app.check_paths([str(config.UNZIPPED / "Alone" / "01 One.mp3")])  # allowed: Pomona made it


def test_an_unzip_that_finds_nothing_fails_and_says_why(places):
    music, _ = places
    z = music / "docs.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("readme.txt", "hi")
    job = jobs.Manager(fake_device=True).run_now(jobs.Job("unzip", "Unzip", {"zip": str(z)}, device=False))
    assert job.state == "failed" and "has no mp3 album" in job.error


def test_a_drop_of_a_zip_end_to_end_lands_on_the_ipod(api, places):
    app, _port, req = api
    music, _ = places
    config.save_settings({"file_from": str(music / "new")})
    a = album_folder(music / "src" / "Zipped", ["One", "Two"], album="Zipped Album")
    z = _zip(music / "Zipped.zip", {f.name: f for f in sorted(a.glob("*.mp3"))})
    code, out = _post(req, app, {"paths": [str(z)]})
    assert code == 200 and [j["kind"] for j in out["jobs"]] == ["unzip"]
    un = wait(app.jobs.get_job(out["jobs"][0]["id"]))
    assert un.state == "done", un.error
    send = wait(app.jobs.get_job(un.result["jobs"][0]), timeout=60)
    assert send.state == "done" and send.verdict == "PASS", (send.error, send.log[-5:])
    assert send.params["folder"] == str(music / "new" / "Zipped")


# ---- the New view lists zips waiting in the incoming folder ------------------------------------------------------
def test_the_new_view_lists_zips_of_albums_not_extracted_yet(places):
    music, _ = places
    new = music / "new"
    a = album_folder(music / "src" / "A", ["One"])
    _zip(new / "Waiting.zip", {"01 One.mp3": next(a.glob("*.mp3"))})
    _zip(new / "Done Already.zip", {"01 One.mp3": next(a.glob("*.mp3"))})
    (new / "Done Already").mkdir()
    with zipfile.ZipFile(new / "docs.zip", "w") as f:
        f.writestr("readme.txt", "hi")
    (new / ".hidden.zip").write_bytes(b"x")
    zs = listing.waiting(new, None)["zips"]
    assert [(z["name"], z["songs"], z["albums"]) for z in zs] == [("Waiting.zip", 1, 1)]
    assert listing.zips_waiting(music / "missing") == []


def test_the_new_view_says_which_zip_is_being_extracted(api, places, monkeypatch):
    app, _port, req = api
    music, _ = places
    config.save_settings({"file_from": str(music / "new")})
    a = album_folder(music / "src" / "A", ["One"])
    z = _zip(music / "new" / "Waiting.zip", {"01 One.mp3": next(a.glob("*.mp3"))})
    app.jobs.previews.submit = lambda *a, **k: None
    app.jobs.submit(jobs.Job("unzip", "Unzip", {"zip": str(z)}, device=False))
    out = json.loads(req("/api/plugin/auto_import/incoming", headers={"X-Token": app.token})[2])
    assert out["zips"][0]["unzipping"] is True


def test_the_window_sends_drops_to_the_server_and_follows_unzips():
    js = (Path(server.UI) / "app.js").read_text(encoding="utf-8")
    assert "dirs = paths.filter" not in js  # no more guessing a folder by its name
    assert (
        'api("drop", {paths, row: !!target' in js and "if (r.replace) return confirmReplace(target, r.replace);" in js
    )
    assert 'if (full.kind === "unzip") return unzipFinished(full);' in js and "function dropSaid(r)" in js
    assert (
        "p => handlePaths([p])" not in js and "handlePaths([p]);" in js
    )  # Import, Album folder: a folder of albums too
    # a zip waiting in the incoming folder: Ready to import in Activity, extracted and sent as a drop of it would be
    act = (Path(server.UI).parent / "plugins" / "auto_import" / "ui" / "ready.js").read_text(encoding="utf-8")
    assert 'else if (a.id === "unzip") await handlePaths([r.links.zip], null, a.device || undefined);' in act
    assert '"Extract and import"' in (Path(server.__file__).parent / "plugins" / "auto_import" / "rows.py").read_text(
        encoding="utf-8"
    )
