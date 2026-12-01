"""An album renamed since the iPod got it (syncplan.renamed_album): a send finds it on the iPod by its songs, or by
the name its songs had before a write-back (the tag backups), and renames it there in one session, each song keeping
its date added and its plays, rather than putting a second copy on the iPod under the new name. Against the
simulated iPod (tests/sim), offline."""

import json

import pytest
from mutagen.id3 import ID3, TALB

from pomona import config, imports, jobs, syncplan
from pomona.core import tagwriteback
from sim import album_folder
from test_device_jobs import clean_session, passed, run

SONGS = ["First Song", "Second Song", "Third Song"]


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def retag(folder, album):
    """The owner renames the album in the folder's tags."""
    for f in sorted(folder.glob("*.mp3")):
        t = ID3(str(f))
        t["TALB"] = TALB(encoding=3, text=album)
        t.save(str(f), v2_version=3)


def albums(sim):
    return sorted({t["album"] for t in sim.tracks()})


def sent_then_played(sim, folder):
    """The folder sent as it is, then its songs played on the iPod: (sync id, plays, date added) by title."""
    j, _ = run("send", {"folder": str(folder)})
    passed(j)
    for n, t in enumerate(sim.tracks(), 1):
        sim.play(t["sync_id"], n)
    return {t["title"]: (t["sync_id"], t["plays"], t["date_added"]) for t in sim.tracks()}


def test_a_renamed_album_is_renamed_on_the_ipod_keeping_each_songs_plays_and_date(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS)
    before = sent_then_played(sim_ipod, src)
    retag(src, "A Much Longer Album Name")
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert albums(sim_ipod) == ["A Much Longer Album Name"]  # one album, with the new name
    after = sim_ipod.tracks("A Much Longer Album Name")
    assert [t["title"] for t in after] == SONGS and len({t["album_pid"] for t in after}) == 1
    assert {t["title"]: (t["plays"], t["date_added"]) for t in after} == {k: v[1:] for k, v in before.items()}
    assert [p for _, p, _ in before.values()] == [1, 2, 3]
    pl = j.result["plan"]
    assert pl["renamed_from"] == {"album": "Album One", "album_artist": "Example Artist"}
    assert pl["counts"] == {"update": 3}
    assert all(a["reasons"][0] == "album renamed from 'Album One'" for a in pl["actions"])
    assert any("renaming 'Album One' to 'A Much Longer Album Name' on the iPod (3 songs)" in m for m in j.log)
    clean_session(sim_ipod)
    # a third send finds the album by its new name: nothing to change
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["ops"] == 0 and albums(sim_ipod) == ["A Much Longer Album Name"]


def test_the_review_and_the_history_say_renamed_from(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS)
    sent_then_played(sim_ipod, src)
    retag(src, "Second Name")
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done", (j.error, j.log[-6:])
    assert j.verdict == "READY" and j.result["plan"]["renamed_from"]["album"] == "Album One"
    assert any("renamed from 'Album One' on the iPod" in m for m in j.log)
    j, _ = run("send", {"folder": str(src), "auto": True})
    passed(j)
    view = j.view(full=True)
    assert imports.outcome(view) == "renamed"
    entry = imports.summary(j.uid, view)
    assert entry["renamed_from"] == "Album One" and entry["counts"] == {"update": 3}


def test_songs_of_the_old_album_the_folder_lacks_stay_unless_the_send_removes_them(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS)
    before = sent_then_played(sim_ipod, src)
    (src / "03 Third Song.mp3").unlink()
    retag(src, "New Name")
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert [t["title"] for t in sim_ipod.tracks("New Name")] == SONGS[:2]
    kept = sim_ipod.tracks("Album One")  # nothing is removed without the rules saying so
    assert [(t["sync_id"], t["plays"]) for t in kept] == [before["Third Song"][:2]]
    assert [a["action"] for a in j.result["plan"]["actions"]] == ["update", "update", "keep"]
    # renamed once more: the two songs are the album "New Name"; the old one's last song is another album now
    retag(src, "Newer Name")
    j, _ = run("send", {"folder": str(src), "remove_missing": True})
    passed(j)
    assert j.result["plan"]["renamed_from"]["album"] == "New Name"
    assert albums(sim_ipod) == ["Album One", "Newer Name"]


def test_a_renamed_send_that_removes_missing_songs_removes_the_old_albums_others(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS)
    before = sent_then_played(sim_ipod, src)
    (src / "03 Third Song.mp3").unlink()
    retag(src, "New Name")
    j, _ = run("send", {"folder": str(src), "remove_missing": True})
    passed(j)
    assert [a["action"] for a in j.result["plan"]["actions"]] == ["update", "update", "remove"]
    assert albums(sim_ipod) == ["New Name"] and sim_ipod.track(before["Third Song"][0]) is None
    assert [t["plays"] for t in sim_ipod.tracks()] == [1, 2]
    clean_session(sim_ipod)


def test_an_old_album_is_found_by_its_songs_audio_when_the_retag_changed_every_file_size(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS)
    sim_ipod.add_album(album="Old Name", tracks=[{"title": s, "plays": 2} for s in SONGS])  # other bytes, same audio
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["plan"]["renamed_from"]["album"] == "Old Name"
    assert albums(sim_ipod) == ["Album One"], (j.result["plan"]["actions"], j.log[-5:])
    assert [t["plays"] for t in sim_ipod.tracks()] == [2, 2, 2]


def test_an_album_sharing_only_some_songs_is_not_taken_for_it(sim_ipod, tmp_path):
    sim_ipod.add_album(album="Best Of", tracks=[*SONGS[:2], "Song Four", "Song Five", "Song Six"])
    sim_ipod.add_album(album="Other", tracks=SONGS[:2])  # every iPod track pairs, but not every folder song
    src = album_folder(tmp_path / "Album One", SONGS)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["plan"]["mode"] == "new" and "renamed_from" not in j.result["plan"]
    assert albums(sim_ipod) == ["Album One", "Best Of", "Other"]
    assert len(sim_ipod.tracks("Best Of")) == 5 and len(sim_ipod.tracks("Other")) == 2


def test_two_albums_that_fit_as_well_are_neither_unless_the_tag_backups_name_one(sim_ipod, tmp_path):
    for name in ("Copy A", "Copy B"):
        sim_ipod.add_album(album=name, tracks=SONGS)
    src = album_folder(tmp_path / "Album One", SONGS)
    rows, sizes = _rows(src)
    db = _db(sim_ipod)
    assert syncplan.renamed_album(db, rows, sizes) is None
    found = syncplan.renamed_album(db, rows, sizes, {("Copy B", "Example Artist")})
    assert found is not None and found[1] == {"album": "Copy B", "album_artist": "Example Artist"}
    assert {t["album"] for t in found[0]} == {"Copy B"} and all(t["bit_rate"] for t in found[0])


def test_the_tag_backups_give_the_names_an_album_had_before(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS, untidy=True)  # the first send writes its tags back
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    retag(src, "Second Name")
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    shas = [tagwriteback.audio_sha(f.read_bytes()) for f in sorted(src.glob("*.mp3"))]
    names = tagwriteback.albums_before(config.REPORTS / "tag_backups", shas)
    assert ("Album One", "Example Artist") in names and ("Second Name", "Example Artist") in names
    assert tagwriteback.albums_before(config.REPORTS / "tag_backups", ["0" * 64]) == set()
    assert tagwriteback.albums_before(config.REPORTS / "tag_backups", []) == set()
    assert albums(sim_ipod) == ["Second Name"]


def test_a_selection_is_never_taken_for_a_renamed_album(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", SONGS)
    sent_then_played(sim_ipod, src)
    retag(src, "New Name")
    j, _ = run("send", {"folder": str(src), "files": ["01 First Song.mp3"]})
    passed(j)
    assert "renamed_from" not in j.result["plan"] and j.result["plan"]["mode"] == "new"


def _db(sim):
    j, _ = run("refresh", {})
    passed(j)
    return jobs.latest_db(sim.serial)


def _rows(folder):
    from pomona.core import plan

    rows = [{**r, "has_cover": True} for r in plan.read_album_folder(folder)]
    return rows, {r["path"]: {folder.joinpath(r["path"]).stat().st_size} for r in rows}
