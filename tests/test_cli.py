"""The command line: every read-only command, and every writing command's dry run (no --yes: nothing is sent).
No device: a small library snapshot is written to the private data folder, and the device check is stubbed."""

import pytest

from pomona import cli, jobs, library


def _dirs():
    """The main iPod's folders (a made-up UDID): the command line shows the main iPod's library."""
    from conftest import TEST_UDID
    from pomona.devices import main, store

    main.adopt(TEST_UDID, "Test iPod")
    return store.dirs(TEST_UDID)


def _snapshot():
    songs = [
        {
            "id": "11",
            "pid": "1",
            "title": "One",
            "artist": "Example Artist",
            "album": "Example Album",
            "album_id": "7",
            "album_artist": "Example Artist",
            "genre": "Pop",
            "year": 2026,
            "track": 1,
            "ms": 200000,
            "size": 1,
            "added": None,
            "plays": 2,
            "bpm": None,
            "cr": 0,
            "art": "5",
            "path": "x",
            "kind": "music",
            "played": None,
            "disc": 1,
            "explicit": False,
            "clean": False,
            "flag": 0,
        },
        {
            "id": "12",
            "pid": "2",
            "title": "Two",
            "artist": "Example Artist",
            "album": "Example Album",
            "album_id": "7",
            "album_artist": "Example Artist",
            "genre": "Pop",
            "year": 2026,
            "track": 1,
            "ms": 210000,
            "size": 1,
            "added": None,
            "plays": 0,
            "bpm": None,
            "cr": 0,
            "art": None,
            "path": "y",
            "kind": "music",
            "played": None,
            "disc": 1,
            "explicit": False,
            "clean": False,
            "flag": 0,
        },
    ]
    albums = [
        {
            "id": "7",
            "album": "Example Album",
            "album_artist": "Example Artist",
            "tracks": 2,
            "missing_art": 1,
            "duplicate_numbers": [1],
            "dupes": ["12"],
            "discs": 1,
        }
    ]
    library.save_snapshot(
        {
            "taken": "2026-11-28T01:00:00",
            "device": {},
            "space": {},
            "anchor": "1",
            "songs": songs,
            "albums": albums,
            "stats": {"songs": 2, "albums": 1, "missing_art": 1, "empty_album_records": 0},
        },
        _dirs(),
    )


@pytest.fixture(autouse=True)
def no_device(monkeypatch):
    monkeypatch.setattr(jobs.Manager, "poll_device", lambda self: {"connected": False, "error": None})
    monkeypatch.setattr(jobs.Manager, "poll_devices", lambda self: {})
    monkeypatch.setattr(jobs.Manager, "_device_ready", lambda *a, **k: (False, "the iPod isn't plugged in"))


def run(capsys, *argv):
    rc = cli.main(list(argv))
    return rc, capsys.readouterr().out


def test_status_without_a_snapshot(capsys):
    rc, out = run(capsys, "status")
    assert rc == 0 and "not connected" in out


def test_status_and_list(capsys):
    _snapshot()
    rc, out = run(capsys, "status")
    assert rc == 0 and "2 songs, 1 albums" in out
    rc, out = run(capsys, "list")
    assert rc == 0 and "Example Album" in out and "duplicate numbers [1]" in out and "1 albums" in out
    rc, out = run(capsys, "list", "--album", "example album")
    assert rc == 0 and "One" in out and "no cover" in out
    rc, out = run(capsys, "list", "--search", "nothing like it")
    assert "0 albums" in out
    rc, out = run(capsys, "list", "--attention")
    assert "Example Album" in out


def test_list_without_a_snapshot(capsys):
    rc, out = run(capsys, "list")
    assert rc == 1 and "refresh" in out


@pytest.mark.parametrize(
    "argv", [["remove", "--album", "Example Album"], ["remove", "--id", "11"], ["remove-duplicates"]]
)
def test_removals_are_dry_runs_without_yes(capsys, argv):
    _snapshot()
    rc, out = run(capsys, *argv)
    assert rc == 0 and "would remove" in out and "dry run" in out


def test_remove_needs_a_target_and_a_match(capsys):
    _snapshot()
    assert run(capsys, "remove")[0] == 1
    rc, out = run(capsys, "remove", "--title", "no such song")
    assert rc == 1 and "nothing matches" in out


def test_replace_dry_run_and_lookup(capsys, tmp_path):
    _snapshot()
    rc, out = run(capsys, "replace", str(tmp_path / "new.mp3"), "--album", "Example Album", "--track", "1")
    assert rc == 1 and "expected one track" in out  # two songs share #1 in the snapshot
    rc, out = run(capsys, "replace", str(tmp_path / "new.mp3"), "--id", "11")
    assert rc == 0 and "dry run" in out


def test_device_commands_fail_cleanly_without_an_ipod(capsys):
    rc, out = run(capsys, "renumber", "11=3", "--yes")
    assert rc == 1 and "plugged in" in out
    rc, out = run(capsys, "refresh")
    assert rc == 1 and "failed" in out


def test_send_without_yes_is_a_preview(capsys, tmp_path):
    from mutagen.id3 import TALB, TCON, TIT2, TPE1, TPE2, TRCK

    from conftest import make_track

    make_track(
        tmp_path / "Album",
        "01 One.mp3",
        [
            TIT2(encoding=3, text="One"),
            TPE1(encoding=3, text="Example Artist"),
            TPE2(encoding=3, text="Example Artist"),
            TALB(encoding=3, text="Example Album"),
            TRCK(encoding=3, text="1"),
            TCON(encoding=3, text="Pop"),
        ],
    )
    _rc, out = run(capsys, "send", str(tmp_path / "Album"))
    assert "dry run: add --yes to send" in out


def test_audit_reports_and_fix_tags_without_yes_changes_nothing(capsys, tmp_path):
    from mutagen.id3 import ID3, TALB, TIT2, TPE1

    from conftest import make_track

    f = make_track(
        tmp_path / "Album",
        "01 One.mp3",
        [TIT2(encoding=3, text="One"), TPE1(encoding=3, text="A"), TALB(encoding=3, text="Album")],
    )
    before = f.read_bytes()
    _rc, out = run(capsys, "audit", str(tmp_path / "Album"), "--verbose")
    assert "songs need changes" in out
    _rc, out = run(capsys, "fix-tags", str(tmp_path / "Album"))
    assert "dry run" in out and f.read_bytes() == before
    assert str(ID3(str(f))["TIT2"]) == "One"


def test_selfcheck_writes_its_report(capsys, tmp_path):
    out = tmp_path / "selfcheck.txt"
    cli.main(["selfcheck", "--out", str(out)])
    text = out.read_text(encoding="utf-8")
    assert "selfcheck" in text and "modules ok" in text
    assert not [line for line in text.splitlines() if line.startswith("FAIL pomona")]  # every app module imports


# ---- the four iPod fixes are dry runs without --yes (decided 28 Nov, like send, replace and remove) ----------------


def _snapshot_with(**over):
    _snapshot()
    from pomona import library

    snap = library.load_snapshot(_dirs())
    for k, v in over.items():
        snap["songs"][0][k] = v
    library.save_snapshot(snap, _dirs())


@pytest.mark.parametrize(
    "argv, lines",
    [
        (["flag-explicit"], ["would flag explicit: Example Album #01 One"]),
        (["fix-covers"], ["would look for a cover for: Example Album #01 Two"]),
        (["fix-covers", "--id", "11"], []),
        (
            ["set-cover", "cover.jpg", "--id", "11", "99"],
            ["would set the cover of: Example Album #01 One from cover.jpg", "id 99: not in the last read of the iPod"],
        ),
        (
            ["renumber", "11=3", "99=4"],
            ["would renumber: Example Album #01 One -> #03", "id 99: not in the last read of the iPod"],
        ),
    ],
)
def test_the_ipod_fixes_only_show_what_they_would_do_without_yes(capsys, monkeypatch, argv, lines):
    _snapshot_with(flag=1)
    ran = []
    monkeypatch.setattr(cli, "_run", lambda m, job: ran.append(job.kind) or 0)
    rc, out = run(capsys, *argv)
    assert rc == 0 and ran == [] and "add --yes to" in out and "from the iPod as read at" in out
    for line in lines:
        assert line in out, out
    rc, out = run(capsys, *argv, "--yes")
    assert rc == 0 and len(ran) == 1


def test_selfcheck_arms_a_hang_watchdog_and_leaves_no_stacks_file_when_it_finishes(monkeypatch, tmp_path):
    import faulthandler

    armed, cancelled = [], []
    monkeypatch.setattr(faulthandler, "dump_traceback_later", lambda t, exit, file: armed.append((t, exit, file.name)))
    monkeypatch.setattr(faulthandler, "cancel_dump_traceback_later", lambda: cancelled.append(True))
    out = tmp_path / "selfcheck.txt"
    cli.main(["selfcheck", "--out", str(out)])
    assert armed == [(cli.SELFCHECK_HANG_AFTER, True, str(out) + ".stacks")] and cancelled == [True]
    assert out.is_file() and not (tmp_path / "selfcheck.txt.stacks").exists()
