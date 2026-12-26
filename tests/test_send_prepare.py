"""A send prepares its album before the device session opens (WP11): the catalogue and lyrics checks and the tag
cleaning no longer hold the iPod's connection. The plan is still made against the session's fresh backup, and a
folder without a genre still gets the artist's usual genre as the iPod's library has it now."""

import json

import pytest

from pomona import config, jobs
from pomona.core import albumcheck, tagclean
from sim import album_folder


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


@pytest.fixture
def watched(monkeypatch, sim_ipod):
    """Record, each time the album checks or the tag cleaner run, whether the iPod's connection is open and
    whether a backup of its database has been taken."""
    seen = []

    def watch(name, real):
        def run(*a, **k):
            seen.append(
                (
                    name,
                    sim_ipod.afc_opened - sim_ipod.afc_closed,
                    sorted(p.name for p in sim_ipod.dirs.backups.iterdir()),
                )
            )
            return real(*a, **k)

        return run

    monkeypatch.setattr(albumcheck, "decide", watch("decide", albumcheck.decide))
    monkeypatch.setattr(tagclean, "clean_album", watch("clean_album", tagclean.clean_album))
    return seen


def send(params):
    return jobs.Manager().run_now(jobs.Job("send", "Send", params))


def said(j, start):
    return [x.split(" ", 1)[1] for x in j.log if x.split(" ", 1)[1].startswith(start)]


def test_the_checks_and_the_tag_cleaning_run_before_the_session_opens(watched, sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song", "Second Song"])
    j = send({"folder": str(src)})
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    assert watched == [("decide", 0, []), ("clean_album", 0, [])]  # no connection open, no backup yet
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == ["First Song", "Second Song"]
    first = [x.split(" ", 1)[1] for x in j.log]
    assert first.index(said(j, "explicit:")[0]) < first.index(f"backup saved to ipod_backup_{j.uid}")


def test_a_selection_naming_a_missing_file_stops_before_the_session_opens(watched, sim_ipod, tmp_path):
    src = album_folder(tmp_path / "Album One", ["First Song"])
    j = send({"folder": str(src), "files": ["02 Not There.mp3"]})
    assert j.state == "failed" and j.error == "SyncError: not found in Album One: 02 Not There.mp3"
    assert sim_ipod.afc_opened == 0 and sim_ipod.sessions == [] and list(sim_ipod.dirs.backups.iterdir()) == []


def test_the_usual_genre_from_a_backup_that_still_holds_is_used_without_asking_again(watched, sim_ipod, tmp_path):
    sim_ipod.add_album(album="Earlier Album", genre="Synthpop", tracks=["Old Song EXPLICIT"])
    jobs.Manager().run_now(jobs.Job("flag_explicit", "Flag", {}))  # leaves a backup that knows the artist's genre
    watched.clear()
    src = album_folder(tmp_path / "Album One", ["First Song"], genre=None)
    j = send({"folder": str(src)})
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    assert [w[0] for w in watched] == ["decide", "clean_album"]  # prepared once, before the session
    assert sim_ipod.tracks("Album One")[0]["genre"] == "Synthpop"
    genre = said(j, "genre missing in the files")
    assert len(genre) == 1 and "Synthpop" in genre[0]
    # the genre line is held back until the session's own backup confirms it, so it follows the session's lines
    lines = [x.split(" ", 1)[1] for x in j.log]
    assert lines.index(f"backup saved to ipod_backup_{j.uid}") < lines.index(genre[0])


def test_a_genre_the_ipods_library_now_answers_differently_prepares_the_album_again(watched, sim_ipod, tmp_path):
    sim_ipod.add_album(album="Earlier Album", genre="Synthpop", tracks=["Old Song"])  # no backup knows it yet
    src = album_folder(tmp_path / "Album One", ["First Song"], genre=None)
    j = send({"folder": str(src)})
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    assert [(w[0], w[1] > 0) for w in watched] == [
        ("decide", False),
        ("clean_album", False),
        ("decide", True),  # again, in the session, from its fresh backup
        ("clean_album", True),
    ]
    assert sim_ipod.tracks("Album One")[0]["genre"] == "Synthpop"
    genre = said(j, "genre missing in the files")
    assert len(genre) == 1 and "Synthpop" in genre[0]  # the first answer's line is never said
    assert len(said(j, "explicit: EXPLICIT added")) == 1  # nor are the checks' other lines said twice
