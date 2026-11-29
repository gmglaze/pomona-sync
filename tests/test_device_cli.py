"""The command line against the simulated iPod: read the library, list it, and every writing command with --yes
(each ends in PASS, exit code 0); without --yes nothing reaches the iPod."""

import json

import pytest

from pomona import cli, config
from sim import album_folder, jpeg


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def run(capsys, *argv):
    rc = cli.main([str(a) for a in argv])
    return rc, capsys.readouterr().out


def test_read_list_and_status(sim_ipod, capsys):
    sim_ipod.add_album(tracks=["First Song", "Second Song"])
    sim_ipod.add_album(album="Album Two", album_artist="Another Artist", cover=None, tracks=["Opening Number"])
    rc, out = run(capsys, "refresh")
    assert rc == 0 and "3 songs in 2 albums" in out and "-> done PASS" in out, out
    rc, out = run(capsys, "status")
    assert rc == 0 and "iPod: connected" in out and "3 songs, 2 albums, 1 without cover" in out
    rc, out = run(capsys, "list", "--attention")
    assert rc == 0 and "Album Two" in out and "Album One" not in out and "1 albums" in out
    rc, out = run(capsys, "list", "--album", "album one")
    assert rc == 0 and "First Song" in out and "Second Song" in out


def test_writing_commands_need_yes_and_then_pass(sim_ipod, tmp_path, capsys):
    seeded = sim_ipod.add_album(
        tracks=[{"title": "First Song", "plays": 2}, "Second Song", {"title": "First Song", "track": 3}]
    )
    seeded += sim_ipod.add_album(
        album="Album Two", album_artist="Another Artist", cover=None, tracks=["Opening Number", "Loud Song EXPLICIT"]
    )
    assert run(capsys, "refresh")[0] == 0
    # an exact second copy inside an album
    rc, out = run(capsys, "remove-duplicates")
    assert rc == 0 and "would remove extra copy: Album One #03 First Song" in out and len(sim_ipod.tracks()) == 5
    rc, out = run(capsys, "remove-duplicates", "--yes")
    assert rc == 0 and "-> done PASS" in out and sim_ipod.track(seeded[2]["sync_id"]) is None
    # send: a dry run first
    src = album_folder(tmp_path / "Album Three", ["New Song"], album="Album Three")
    rc, out = run(capsys, "send", src)
    assert rc == 0 and "dry run: add --yes to send" in out and not sim_ipod.tracks("Album Three")
    rc, out = run(capsys, "send", src, "--yes")
    assert rc == 0 and "-> done PASS" in out and [t["title"] for t in sim_ipod.tracks("Album Three")] == ["New Song"]
    # one song replaced by album and track number
    new = album_folder(tmp_path / "new", ["Second Song (Live)"], first=2) / "02 Second Song (Live).mp3"
    rc, out = run(capsys, "replace", new, "--album", "Album One", "--track", 2)
    assert rc == 0 and "dry run" in out
    rc, out = run(capsys, "replace", new, "--album", "Album One", "--track", 2, "--yes")
    assert (
        rc == 0
        and "-> done PASS" in out
        and [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Second Song (Live)"]
    )
    # flags, covers and numbers
    rc, out = run(capsys, "flag-explicit")
    assert rc == 0 and "would flag explicit" in out and "add --yes" in out
    rc, out = run(capsys, "flag-explicit", "--yes")
    assert rc == 0 and next(t for t in sim_ipod.tracks() if t["title"] == "Loud Song EXPLICIT")["content_rating"] == 1
    img = tmp_path / "cover.jpg"
    img.write_bytes(jpeg((400, 400), (0, 120, 120)))
    two = sim_ipod.tracks("Album Two")
    rc, out = run(capsys, "set-cover", img, "--id", two[0]["sync_id"])
    assert rc == 0 and "would set the cover of" in out and sim_ipod.cover(two[0]["sync_id"]) != img.read_bytes()
    rc, out = run(capsys, "set-cover", img, "--id", two[0]["sync_id"], "--yes")
    assert rc == 0 and sim_ipod.cover(two[0]["sync_id"]) == img.read_bytes()
    rc, out = run(capsys, "renumber", f"{two[1]['sync_id']}=7")
    assert rc == 0 and "would renumber" in out and sim_ipod.track(two[1]["sync_id"])["track"] != 7
    rc, out = run(capsys, "renumber", f"{two[1]['sync_id']}=7", "--yes")
    assert rc == 0 and sim_ipod.track(two[1]["sync_id"])["track"] == 7
    # remove by album
    rc, out = run(capsys, "remove", "--album", "Album Two")
    assert rc == 0 and "would remove: Album Two" in out and len(sim_ipod.tracks("Album Two")) == 2
    rc, out = run(capsys, "remove", "--album", "Album Two", "--yes")
    assert rc == 0 and sim_ipod.tracks("Album Two") == []
    assert sim_ipod.problems == [] and sim_ipod.ignored == [] and sim_ipod.db_anchor() == sim_ipod.anchor
    assert all(s.result == "finished" for s in sim_ipod.sessions) and len(sim_ipod.sessions) == 7
