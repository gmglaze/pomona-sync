"""Every device job end to end against the simulated iPod (tests/sim, contract C7): the app's real jobs, sessions,
signing and checks, a scripted iPod that applies what it is sent, and a read-back that shows the change.
No iPod and no network. The catalogue and lyrics checks are switched off, as they would be offline."""

import hashlib
import json
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TXXX

from pomona import cli, config, jobs
from sim import album_folder, jpeg


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def run(kind, params, title=None):
    m = jobs.Manager()
    j = m.run_now(jobs.Job(kind, title or kind, params))
    return j, m


def passed(j):
    assert j.state == "done", (j.error, j.log[-8:])
    assert j.verdict == "PASS", j.log[-8:]


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def clean_session(dev):
    """The iPod-side invariants after any session: signed, finished, nothing left behind, anchor kept."""
    s = dev.sessions[-1]
    assert s.signature_ok and s.result == "finished" and s.closed, (s.result, s.commands())
    assert s.anchor_sent == dev.anchor == dev.db_anchor()
    assert dev.staging() == [] and dev.airlock() == []
    assert dev.problems == [] and dev.ignored == []


# ---- refresh ---------------------------------------------------------------------------------------------------


def test_refresh_builds_the_snapshot_from_the_device(sim_ipod):
    sim_ipod.add_album(tracks=[{"title": "First Song", "plays": 4}, "Second Song"])
    sim_ipod.add_album(album="Album Two", album_artist="Another Artist", cover=None, tracks=["Loud Song EXPLICIT"])
    j, m = run("refresh", {})
    passed(j)
    st = j.result["stats"]
    assert (st["songs"], st["albums"], st["missing_art"], st["flag_needed"], st["explicit"]) == (3, 2, 1, 1, 1)
    snap = json.loads((sim_ipod.dirs.snapshot / "library.json").read_text(encoding="utf-8"))
    assert snap["device"]["DeviceName"] == sim_ipod.name and snap["anchor"] == sim_ipod.anchor
    assert snap["space"]["total"] == sim_ipod.capacity
    one = next(a for a in snap["albums"] if a["album"] == "Album One")
    assert one["tracks"] == 2 and one["plays"] == 4 and one["art"]
    assert {s["id"] for s in snap["songs"]} == {str(t["sync_id"]) for t in sim_ipod.tracks()}
    assert sim_ipod.tree.host_writes() == [] and sim_ipod.sessions == []  # a read never writes or syncs
    assert m.stamps[sim_ipod.serial] and all(m.stamps[sim_ipod.serial])


# ---- send ------------------------------------------------------------------------------------------------------


def test_send_a_new_album(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song", "Third Song"])
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    got = sim_ipod.tracks("Album One")
    assert [(t["track"], t["title"], t["artist"], t["album_artist"], t["genre"], t["year"]) for t in got] == [
        (n, title, "Example Artist", "Example Artist", "Pop", 2024)
        for n, title in enumerate(["First Song", "Second Song", "Third Song"], 1)
    ]
    assert len({t["album_pid"] for t in got}) == 1
    for t in got:  # each song is a file on the iPod, with its cover
        assert t["has_file"] and t["file_size"] == len(sim_ipod.tree.read(t["path"])) and t["art"]
        assert sim_ipod.cover(t["sync_id"])[:2] == b"\xff\xd8"
        assert t["date_added"].year >= 2026
    s = sim_ipod.sessions[-1]
    assert sorted(s.requested.values()) == [3, 3, 3] and len(s.completed) == 3
    assert [o["operation"] for o in s.ops] == ["update_db_info"] + ["insert_track"] * 3
    clean_session(sim_ipod)
    assert j.result["ops"] == {"insert_track": 3} and j.result["problems"] == []


def test_send_updates_an_album_already_on_the_ipod(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    before = {t["track"]: t for t in sim_ipod.add_album(folder=src)}
    first_bytes = sim_ipod.tree.read(before[1]["path"])
    # the folder changes: track 2 gets a new title, and a third song is added
    album_folder(tmp_path / "Album One", ["Second Song Remastered"], first=2)
    (src / "02 Second Song.mp3").unlink()
    album_folder(tmp_path / "Album One", ["Third Song"], first=3)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    acts = {a["n"]: a["action"] for a in j.result["plan"]["actions"]}
    assert acts == {1: "same", 2: "update", 3: "add"}
    after = {t["track"]: t for t in sim_ipod.tracks("Album One")}
    assert after[1]["sync_id"] == before[1]["sync_id"] and sim_ipod.tree.read(after[1]["path"]) == first_bytes
    assert (
        after[2]["sync_id"] == before[2]["sync_id"] and after[2]["title"] == "Second Song Remastered"
    )  # fixed in place
    assert after[3]["title"] == "Third Song" and after[3]["has_file"] and after[3]["art"]
    assert {t["album_pid"] for t in after.values()} == {before[1]["album_pid"]}
    s = sim_ipod.sessions[-1]
    assert sorted(o["operation"] for o in s.ops[1:]) == ["insert_track", "update_track"]
    assert list(s.requested.values()) == [3]  # only the new song's audio and cover travel
    clean_session(sim_ipod)


def test_send_of_an_unchanged_album_changes_nothing(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    sim_ipod.add_album(folder=src)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["ops"] == 0 and sim_ipod.sessions == [] and sim_ipod.tree.host_writes() == []


def test_write_back_after_send_changes_the_source_and_can_be_restored(sim_ipod, tmp_path, capsys):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"], untidy=True)
    originals = {f.name: sha(f) for f in src.glob("*.mp3")}
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert [w["changed"] for w in j.result["write_back"]] == [True, True]
    for f in src.glob("*.mp3"):  # the source now carries the cleaned tags the iPod got
        t = ID3(str(f))
        assert str(t["TRCK"]) in ("01", "02") and "TPOS" not in t and not t.getall("COMM") and not t.getall("TXXX")
        on_ipod = next(x for x in sim_ipod.tracks() if x["track"] == int(str(t["TRCK"])))
        assert sim_ipod.tree.read(on_ipod["path"]) == f.read_bytes()
    # contract C3: reports/tag_backups/<job uid>/<nn>_<folder>/<file>.tagbak and one manifest
    bdir = config.REPORTS / "tag_backups" / j.uid
    assert sorted(p.relative_to(bdir).as_posix() for p in bdir.rglob("*.tagbak")) == [
        "01_Album One/01 First Song.mp3.tagbak",
        "01_Album One/02 Second Song.mp3.tagbak",
    ]
    manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
    assert {Path(e["source"]).name for e in manifest["files"]} == set(originals)
    assert all(e["sha256_before"] == originals[Path(e["source"]).name] for e in manifest["files"])
    assert all(e["sha256_after"] == sha(e["source"]) for e in manifest["files"])
    assert not (config.WORK / f"send_{j.uid}").exists()  # the cleaned copies are gone once written back
    assert cli.main(["restore-tags", j.uid]) == 0  # a dry run changes nothing
    assert {f.name: sha(f) for f in src.glob("*.mp3")} != originals
    assert cli.main(["restore-tags", j.uid, "--yes"]) == 0
    assert {f.name: sha(f) for f in src.glob("*.mp3")} == originals


# ---- replace, remove, renumber ----------------------------------------------------------------------------------


def test_replace_a_song_keeps_its_slot_plays_and_date(sim_ipod, tmp_path):
    seeded = sim_ipod.add_album(tracks=["First Song", {"title": "Second Song", "plays": 7}, "Third Song"])
    old = sim_ipod.track(seeded[1]["sync_id"])
    new = album_folder(tmp_path / "new", ["Second Song (Radio Edit)"], first=2) / "02 Second Song (Radio Edit).mp3"
    j, _ = run("replace", {"file": str(new), "id": str(old["sync_id"])})
    passed(j)
    assert sim_ipod.track(old["sync_id"]) is None and not sim_ipod.tree.exists(old["path"])
    now = [t for t in sim_ipod.tracks("Album One") if t["track"] == 2]
    assert len(now) == 1 and now[0]["title"] == "Second Song (Radio Edit)" and now[0]["has_file"]
    assert (
        now[0]["album_pid"] == old["album_pid"] and now[0]["plays"] == 7 and now[0]["date_added"] == old["date_added"]
    )
    assert len(sim_ipod.tracks("Album One")) == 3
    assert [o["operation"] for o in sim_ipod.sessions[-1].ops] == ["update_db_info", "delete_track", "insert_track"]
    clean_session(sim_ipod)


def test_remove_songs(sim_ipod):
    seeded = sim_ipod.add_album(tracks=["First Song", "Second Song", "Third Song"])
    gone = [seeded[0], seeded[2]]
    j, _ = run("remove", {"ids": [str(t["sync_id"]) for t in gone]})
    passed(j)
    assert [t["title"] for t in sim_ipod.tracks()] == ["Second Song"]
    assert not any(sim_ipod.tree.exists(t["path"]) for t in gone)
    assert j.result == {"removed": 2}
    clean_session(sim_ipod)


def test_renumber_songs_in_place(sim_ipod):
    seeded = sim_ipod.add_album(tracks=[{"title": "First Song", "track": 3}, {"title": "Second Song", "track": 3}])
    j, _ = run("renumber", {"numbers": {str(seeded[0]["sync_id"]): 1, str(seeded[1]["sync_id"]): 2}})
    passed(j)
    assert [(t["track"], t["title"]) for t in sim_ipod.tracks()] == [(1, "First Song"), (2, "Second Song")]
    assert sim_ipod.sessions[-1].requested == {}  # no audio or cover travels
    clean_session(sim_ipod)


# ---- iPod-only fixes ---------------------------------------------------------------------------------------------


def test_fix_covers_from_the_same_song_elsewhere_on_the_ipod(sim_ipod):
    art = jpeg((500, 500), (10, 160, 60))
    sim_ipod.add_album(album="Album One", tracks=[{"title": "First Song", "cover": art}])
    bare = sim_ipod.add_album(album="Best Of", cover=None, tracks=["First Song", "Unrelated Song"])
    j, _ = run("fix_covers", {"ids": [str(bare[0]["sync_id"])]})
    passed(j)
    fixed = sim_ipod.track(bare[0]["sync_id"])
    assert fixed["art"] and fixed["cover_id"] and int(fixed["cover_id"]) >= 1_000_000
    assert sim_ipod.cover(bare[0]["sync_id"]) == art  # the donor's cover, unchanged (it was small enough)
    assert not sim_ipod.track(bare[1]["sync_id"])["art"]
    assert sim_ipod.sessions[-1].requested == {bare[0]["sync_id"]: 2}
    assert j.result == {"fixed": 1, "found": 1, "missing": 1}
    clean_session(sim_ipod)


def test_set_covers_from_an_image_file(sim_ipod, tmp_path):
    seeded = sim_ipod.add_album(tracks=["First Song", "Second Song"])
    img = tmp_path / "cover.png"
    from PIL import Image

    Image.new("RGB", (900, 900), (90, 20, 140)).save(img)
    olds = {t["sync_id"]: t["art"] for t in sim_ipod.tracks()}
    j, _ = run("fix_covers", {"images": {str(t["sync_id"]): str(img) for t in seeded}})
    passed(j)
    for t in sim_ipod.tracks():
        assert t["art"] and t["art"] != olds[t["sync_id"]]
        import io

        from PIL import Image as I

        assert I.open(io.BytesIO(sim_ipod.cover(t["sync_id"]))).size == (600, 600)  # shrunk to the 600x600 rule
    clean_session(sim_ipod)


def test_flag_explicit_sets_the_ipods_own_flag(sim_ipod):
    seeded = sim_ipod.add_album(
        tracks=[
            "Loud Song EXPLICIT",
            "Loud Song CLEAN",
            "Quiet Song",
            {"title": "Done Song EXPLICIT", "content_rating": 1},
        ]
    )
    j, _ = run("flag_explicit", {})
    passed(j)
    assert {t["title"]: t["content_rating"] for t in sim_ipod.tracks()} == {
        "Loud Song EXPLICIT": 1,
        "Loud Song CLEAN": 2,
        "Quiet Song": 0,
        "Done Song EXPLICIT": 1,
    }
    assert j.result == {"flagged": 2, "of": 2}
    assert len(sim_ipod.sessions[-1].ops) == 3 and seeded
    clean_session(sim_ipod)
    j2, _ = run("flag_explicit", {})  # a second run has nothing to do
    passed(j2)
    assert j2.result == {"flagged": 0} and len(sim_ipod.sessions) == 1


# ---- checks that stop a job before it writes --------------------------------------------------------------------


def _nothing_written(dev, db_before):
    assert dev.tree.host_writes() == []
    assert dev.database_files() == db_before


def test_an_anchor_mismatch_stops_before_any_write(tmp_path, monkeypatch):
    import sim

    dev = sim.plug_in(monkeypatch, sim.build_device(tmp_path, albums=[{"tracks": ["First Song"]}], itunes_anchor=1399))
    src = album_folder(tmp_path / "Album Two", ["Other Song"], album="Album Two")
    db_before = dev.database_files()
    j, _ = run("send", {"folder": str(src)})
    assert j.state == "failed" and "anchor" in j.error
    _nothing_written(dev, db_before)
    assert dev.sessions == []  # not even a sync session was opened
    assert (dev.dirs.backups / f"ipod_backup_{j.uid}" / "MediaLibrary.sqlitedb").exists()  # the backup came first


def test_a_non_empty_staging_folder_stops_before_any_write(sim_ipod, tmp_path):
    sim_ipod.add_album(tracks=["First Song"])
    sim_ipod.leave_in_staging()
    src = album_folder(tmp_path / "Album Two", ["Other Song"], album="Album Two")
    db_before = sim_ipod.database_files()
    j, _ = run("send", {"folder": str(src)})
    assert j.state == "failed" and "staging folder" in j.error
    _nothing_written(sim_ipod, db_before)
    assert sim_ipod.sessions[-1].frames == [] and sim_ipod.staging() == ["Sync_00000000.plist"]
    assert ID3(str(src / "01 Other Song.mp3"))  # the source folder is untouched
    assert not (config.REPORTS / "tag_backups" / j.uid).exists()


# ---- more of what a send can do ------------------------------------------------------------------------------------


def test_send_adds_a_missing_cover_in_place(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    before = sim_ipod.add_album(folder=src, cover=None)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert {a["n"]: a["fields"] for a in j.result["plan"]["actions"]} == {1: {"cover": True}, 2: {"cover": True}}
    after = sim_ipod.tracks("Album One")
    assert [t["sync_id"] for t in after] == [t["sync_id"] for t in before] and all(t["art"] for t in after)
    s = sim_ipod.sessions[-1]
    assert set(s.requested.values()) == {2}  # covers only, no audio re-sent
    assert [p for op, p in sim_ipod.tree.host_writes() if op == "rename"] == []
    clean_session(sim_ipod)


def test_send_replaces_changed_audio_and_removes_what_the_folder_dropped(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song", "Third Song"])
    before = {t["track"]: t for t in sim_ipod.add_album(folder=src)}
    sim_ipod.play(before[2]["sync_id"], 5)
    old2 = sim_ipod.track(before[2]["sync_id"])
    (src / "02 Second Song.mp3").unlink()
    (src / "03 Third Song.mp3").unlink()
    album_folder(src, ["Second Song"], first=2, repeat=2)  # the same song, new (longer) audio
    j, _ = run("send", {"folder": str(src), "remove_missing": True})
    passed(j)
    assert {a["n"]: a["action"] for a in j.result["plan"]["actions"]} == {1: "same", 2: "replace", 3: "remove"}
    after = {t["track"]: t for t in sim_ipod.tracks("Album One")}
    assert sorted(after) == [1, 2] and after[1]["sync_id"] == before[1]["sync_id"]
    new2 = after[2]
    assert new2["sync_id"] != old2["sync_id"] and new2["total_time_ms"] > 3000 and new2["has_file"]
    assert new2["plays"] == 5 and new2["date_added"] == old2["date_added"] and new2["album_pid"] == old2["album_pid"]
    assert not sim_ipod.tree.exists(before[2]["path"]) and not sim_ipod.tree.exists(before[3]["path"])
    clean_session(sim_ipod)


def test_send_rebuilds_an_album_split_on_the_ipod_as_one(sim_ipod, tmp_path):
    a = sim_ipod.add_album(tracks=[{"title": "First Song", "plays": 2}])
    b = sim_ipod.add_album(tracks=[{"title": "Second Song", "track": 2}])
    assert a[0]["album_pid"] != b[0]["album_pid"]
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    after = sim_ipod.tracks("Album One")
    assert [t["title"] for t in after] == ["First Song", "Second Song"] and len({t["album_pid"] for t in after}) == 1
    assert after[0]["plays"] == 2 and {t["sync_id"] for t in after}.isdisjoint({a[0]["sync_id"], b[0]["sync_id"]})
    clean_session(sim_ipod)


def test_send_only_the_selected_songs(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    before = sim_ipod.add_album(folder=src)
    album_folder(src, ["The Third Song", "Fourth"], first=3)  # titles of other lengths: no file the same size
    j, _ = run("send", {"folder": str(src), "files": ["03 The Third Song.mp3"]})
    passed(j)
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Second Song", "The Third Song"]
    assert {t["sync_id"] for t in before} <= {t["sync_id"] for t in sim_ipod.tracks()}
    assert j.result["plan"]["partial"] == 1 and not (config.WORK / "selection" / str(j.id)).exists()
    clean_session(sim_ipod)


@pytest.mark.xfail(
    strict=True,
    reason="the iPod records only a song's file size, so a different song with the same "
    "size, length and bit rate (under another title and number) is still taken for "
    "it; closing this needs a record of the audio each sync id was sent with",
)
def test_a_different_song_of_the_same_file_size_is_not_taken_for_it(sim_ipod, tmp_path):
    from pomona.core.tagclean import audio_region

    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    sim_ipod.add_album(folder=src)
    new = album_folder(src, ["Third Song"], first=3) / "03 Third Song.mp3"
    b = bytearray(new.read_bytes())
    b[-500] ^= 0x55
    new.write_bytes(bytes(b))  # other audio, same length
    first = src / "01 First Song.mp3"
    assert new.stat().st_size == first.stat().st_size and audio_region(new.read_bytes()) != audio_region(
        first.read_bytes()
    )
    j, _ = run("send", {"folder": str(src), "files": ["03 Third Song.mp3"]})
    passed(j)
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Second Song", "Third Song"]


def test_a_folder_without_a_genre_gets_the_artists_usual_genre_from_the_ipod(sim_ipod, tmp_path):
    sim_ipod.add_album(album="Earlier Album", genre="Synthpop", tracks=["Old Song"])
    src = album_folder(tmp_path / "Album One", ["First Song"], genre=None)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert sim_ipod.tracks("Album One")[0]["genre"] == "Synthpop"
    assert ID3(str(src / "01 First Song.mp3"))["TCON"].text == ["Synthpop"]  # and written back to the file


def test_a_failed_write_back_leaves_the_ipod_fine_and_keeps_the_cleaned_copies(sim_ipod, tmp_path, monkeypatch):
    from pomona.core import tagwriteback

    def locked(*a, **k):
        raise PermissionError("the file is open in another program")

    monkeypatch.setattr(tagwriteback, "write_back", locked)
    src = album_folder(tmp_path / "Album One", ["First Song"], untidy=True)
    before = sha(src / "01 First Song.mp3")
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["write_back"] is None and any("write-back failed" in x for x in j.log)
    assert sha(src / "01 First Song.mp3") == before and (config.WORK / f"send_{j.uid}" / "01 First Song.mp3").exists()
    assert sim_ipod.tracks("Album One")[0]["title"] == "First Song"


def test_preview_plans_against_the_latest_backup(sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    sim_ipod.add_album(folder=src)
    backed_up, _ = run("flag_explicit", {})  # any device job leaves a backup
    album_folder(src, ["Third Song"], first=3)
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done" and j.verdict == "READY", j.error
    assert j.result["plan"]["mode"] == "update" and j.result["plan"]["counts"] == {"same": 2, "add": 1}
    assert j.result["snapshot_from"] == f"ipod_backup_{backed_up.uid}" and j.result["cover"].startswith(
        "data:image/jpeg"
    )
    assert sim_ipod.sessions == []


@pytest.mark.parametrize("kind", ["remove", "renumber", "replace", "fix_covers"])
def test_a_job_about_songs_no_longer_on_the_ipod_stops_before_writing(sim_ipod, tmp_path, kind):
    sim_ipod.add_album(tracks=["First Song"])
    song = album_folder(tmp_path / "new", ["Other Song"]) / "01 Other Song.mp3"
    (tmp_path / "cover.jpg").write_bytes(jpeg((300, 300)))
    params = {
        "remove": {"ids": ["12345"]},
        "renumber": {"numbers": {"12345": 2}},
        "replace": {"file": str(song), "id": "12345"},
        "fix_covers": {"images": {"12345": str(tmp_path / "cover.jpg")}},
    }[kind]
    j, _ = run(kind, params)
    assert j.state == "failed" and "no longer on the iPod" in j.error
    assert sim_ipod.sessions == [] and sim_ipod.tree.host_writes() == []


def test_flag_explicit_leaves_songs_the_computer_didnt_sync_alone(sim_ipod):
    """A song with sync id 0 (bought or added on the iPod) can't be addressed by this computer: it is left alone and
    said so, rather than sent as pid 0 (which names no song) and read back as a failure on every run."""
    mine = sim_ipod.add_album(tracks=["Loud Song EXPLICIT"])
    sim_ipod.add_album(album="Bought Album", cover=None, tracks=[{"title": "Bought Song EXPLICIT", "sync_id": 0}])
    j, _ = run("flag_explicit", {})
    assert all(o.get("pid") != 0 for o in sim_ipod.sessions[-1].ops[1:])
    passed(j)
    assert sim_ipod.track(mine[0]["sync_id"])["content_rating"] == 1
    assert j.result == {"flagged": 1, "of": 1}
    assert any("1 songs this computer didn't sync are left alone" in line for line in j.log)


def test_fix_covers_leaves_songs_the_computer_didnt_sync_alone(sim_ipod):
    art = jpeg((500, 500), (10, 160, 60))
    sim_ipod.add_album(album="Album One", tracks=[{"title": "First Song", "cover": art}])
    mine = sim_ipod.add_album(album="Best Of", cover=None, tracks=["First Song"])
    sim_ipod.add_album(album="Bought Album", cover=None, tracks=[{"title": "First Song", "sync_id": 0}])
    j, _ = run("fix_covers", {})
    passed(j)
    assert all(o.get("pid") != 0 for o in sim_ipod.sessions[-1].ops[1:])
    assert sim_ipod.cover(mine[0]["sync_id"]) == art
    assert j.result == {"fixed": 1, "found": 1, "missing": 1}


def _preview(src):
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False))
    assert j.state == "done" and j.verdict == "READY", j.error
    return j


def test_a_preview_straight_after_a_send_sees_what_the_send_did(sim_ipod, tmp_path):
    """Seen on 28 Nov: a preview planned against the backup the send had taken before it, so the album still looked
    unsent. The read after the session is kept (snapshot/db_<uid>) and is the newest copy; only the last one stays."""
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    first, _ = run("send", {"folder": str(src)})
    passed(first)
    j = _preview(src)
    assert j.result["plan"]["mode"] == "update" and j.result["plan"]["counts"] == {"same": 2}
    assert j.result["snapshot_from"] == f"db_{first.uid}"
    album_folder(src, ["Third Song"], first=3)
    second, _ = run("send", {"folder": str(src)})
    passed(second)
    assert [p.name for p in sim_ipod.dirs.snapshot.glob("db_*")] == [f"db_{second.uid}"]
    assert _preview(src).result["plan"]["counts"] == {"same": 3}


def test_a_song_itunes_synced_stays_the_same_bytes_after_its_tags_are_written_back(sim_ipod, tmp_path):
    """Seen on 28 Nov: once Pomona wrote cleaned tags into a file, its size no longer matched the copy iTunes had
    synced, whose length is seconds off the file's, so the next preview called it different audio and would have
    sent it again. The tag backups keep the size the file had, so it still pairs as the same bytes."""
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    for f in src.glob("*.mp3"):  # a hidden tag the cleaner drops, too big for the tag's padding to absorb
        t = ID3(str(f))
        t.add(TXXX(encoding=3, desc="Provider", text="x" * 20000))
        t.save(str(f), v2_version=3)
    before = {f.name: f.stat().st_size for f in src.glob("*.mp3")}
    sim_ipod.add_album(folder=src)  # as iTunes left it: the files' exact bytes...
    with sim_ipod.db.edit() as e:  # ...lengths a few seconds off, and a year the send puts right
        e.c.execute("update item_extra set total_time_ms = total_time_ms + 3000, year = 1999")
    sent, _ = run("send", {"folder": str(src)})
    passed(sent)
    assert sent.result["plan"]["counts"] == {"update": 2} and all(w["changed"] for w in sent.result["write_back"])
    assert all(f.stat().st_size < before[f.name] for f in src.glob("*.mp3"))
    assert sorted(t["file_size"] for t in sim_ipod.tracks("Album One")) == sorted(before.values())
    j = _preview(src)
    assert j.result["plan"]["counts"] == {"same": 2}, j.result["plan"]["actions"]


# ---- the versions a send was proven with (pomona/devices/knowngood.py) -----------------------------------------


def _driver(monkeypatch, **versions):
    from pomona.devices import appledriver

    monkeypatch.setattr(appledriver, "versions", lambda refresh=False: dict(versions))


def test_a_good_send_records_the_ios_and_driver_it_used(sim_ipod, tmp_path, monkeypatch):
    from pomona.devices import appledriver, knowngood

    _driver(monkeypatch, usb="6.0.9999.69", service="20.0.1.47")
    kept = []
    monkeypatch.setattr(appledriver, "keep_copy", lambda dest, found=None, **k: kept.append(found))
    j, _ = run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"]))})
    passed(j)
    rec = knowngood.load(sim_ipod.serial)
    assert rec["good"] == {"ios": "15.8.3 (19H386)", "usb": "6.0.9999.69", "service": "20.0.1.47"}
    assert rec["job"] == j.uid and kept == [{"usb": "6.0.9999.69", "service": "20.0.1.47"}]


def test_a_changed_ios_or_driver_stops_a_send_before_writing_until_trusted(sim_ipod, tmp_path, monkeypatch):
    from pomona.devices import knowngood

    _driver(monkeypatch, usb="6.0.9999.69")
    passed(run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"]))})[0])
    sim_ipod.product_version, sim_ipod.build_version = "15.8.8", "19H412"  # an iOS update
    _driver(monkeypatch, usb="486.0.0.0")  # and a driver update from Windows Update
    src = album_folder(tmp_path / "Album Two", ["Other Song"], album="Album Two")
    db_before, sessions, writes = sim_ipod.database_files(), len(sim_ipod.sessions), len(sim_ipod.tree.host_writes())
    j, _ = run("send", {"folder": str(src)})
    assert j.state == "failed" and "Stopped before writing" in j.error
    assert "iOS 15.8.3 (19H386) to 15.8.8 (19H412)" in j.error
    assert "Apple USB driver 6.0.9999.69 to 486.0.0.0" in j.error
    assert sim_ipod.database_files() == db_before and len(sim_ipod.tree.host_writes()) == writes
    assert len(sim_ipod.sessions) == sessions
    passed(run("refresh", {})[0])  # reading is never stopped
    device = json.loads((sim_ipod.dirs.snapshot / "library.json").read_text(encoding="utf-8"))["device"]
    assert knowngood.view(sim_ipod.serial, device)["changes"]  # the iPod card says what changed
    knowngood.trust(sim_ipod.serial, knowngood.current(device))
    passed(run("send", {"folder": str(src)})[0])
    rec = knowngood.load(sim_ipod.serial)
    assert rec["good"] == {"ios": "15.8.8 (19H412)", "usb": "486.0.0.0"} and "trusted" not in rec
    assert knowngood.view(sim_ipod.serial, device)["changes"] == []


def test_a_version_that_cant_be_read_is_not_taken_for_a_change(sim_ipod, tmp_path, monkeypatch):
    _driver(monkeypatch, usb="6.0.9999.69", service="20.0.1.47")
    passed(run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"]))})[0])
    _driver(monkeypatch, usb="6.0.9999.69")  # the service's version not read this time
    passed(run("send", {"folder": str(album_folder(tmp_path / "Album Two", ["Other"], album="Album Two"))})[0])


def test_trust_versions_from_the_window(sim_ipod, tmp_path, monkeypatch):
    from pomona import server

    _driver(monkeypatch, usb="6.0.9999.69")
    passed(run("send", {"folder": str(album_folder(tmp_path / "Album One", ["First Song"]))})[0])
    _driver(monkeypatch, usb="486.0.0.0")
    app = server.App(watch=False)
    app.jobs.shown = sim_ipod.serial
    app.jobs.snapshot = app.jobs.library_of(sim_ipod.serial)
    assert app.status()["versions"]["changes"] == ["Apple USB driver 6.0.9999.69 to 486.0.0.0"]
    assert app.trust_versions({"device": sim_ipod.serial})["changes"] == []
    assert app.status()["versions"]["changes"] == []
