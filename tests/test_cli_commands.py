"""The command line's pieces (WP13 split main() into one function per subcommand): every subcommand reaches its own
function, and the helpers that pick and print rows behave as `pomona list`, `preview` and `audit --verbose` need."""

import pytest

from pomona import cli

SUBCOMMANDS = {
    "ui": [],
    "serve": [],
    "status": [],
    "refresh": [],
    "list": [],
    "preview": ["/x/Album"],
    "send": ["/x/Album"],
    "replace": ["/x/new.mp3"],
    "remove": [],
    "audit": ["/x/Album"],
    "fix-tags": ["/x/Album"],
    "flag-explicit": [],
    "fix-covers": [],
    "set-cover": ["/x/cover.jpg", "--id", "1"],
    "renumber": ["1=2"],
    "remove-duplicates": [],
    "restore-tags": ["somewhere"],
    "selfcheck": [],
}


@pytest.mark.parametrize("name", sorted(SUBCOMMANDS))
def test_every_subcommand_has_its_own_function(name):
    a = cli._parser().parse_args([name, *SUBCOMMANDS[name]])
    assert a.cmd == name and callable(a.func)
    assert a.func.__name__ == "_cmd_" + name.replace("-", "_") or (name == "fix-tags" and a.func is cli._cmd_audit)


def test_no_subcommand_opens_the_window(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_cmd_ui", lambda a: seen.append(a.cmd) or 5)
    assert cli.main([]) == 5 and seen == [None]


ALBUMS = [
    {"album": "Album One", "album_artist": "Example Artist", "tracks": 9, "missing_art": 0, "duplicate_numbers": []},
    {"album": "Album Two", "album_artist": "Other Artist", "tracks": 3, "missing_art": 2, "duplicate_numbers": []},
    {"album": "Album Three", "album_artist": "Example Artist", "tracks": 4, "missing_art": 0, "duplicate_numbers": [2]},
]


def test_album_rows_search_name_or_artist_without_case():
    assert cli._album_rows(ALBUMS) == ALBUMS
    assert [x["album"] for x in cli._album_rows(ALBUMS, search="album t")] == ["Album Two", "Album Three"]
    assert [x["album"] for x in cli._album_rows(ALBUMS, search="EXAMPLE")] == ["Album One", "Album Three"]
    assert [x["album"] for x in cli._album_rows(ALBUMS, search="artist album")] == []  # name, then artist


def test_album_rows_needing_attention_are_missing_a_cover_or_have_a_number_twice():
    assert [x["album"] for x in cli._album_rows(ALBUMS, attention=True)] == ["Album Two", "Album Three"]
    assert [x["album"] for x in cli._album_rows(ALBUMS, search="other", attention=True)] == ["Album Two"]


def test_album_and_song_lines():
    assert cli._album_line(ALBUMS[0]).endswith("  9 tracks")
    assert cli._album_line(ALBUMS[1]).endswith("  3 tracks  2 without cover")
    assert cli._album_line(ALBUMS[2]).endswith("  4 tracks  duplicate numbers [2]")
    song = {"track": 4, "title": "Intro", "artist": "Example Artist", "ms": 61000, "art": None, "id": "77"}
    line = cli._song_line(song)
    assert line.startswith("  4  Intro") and "1:01" in line and line.endswith("no cover  id 77")
    assert not cli._song_line({**song, "art": "5"}).endswith("no cover  id 77")


def test_a_preview_prints_the_changes_and_flags_only(capsys):
    cli._print_preview(
        {
            "plan": {
                "actions": [
                    {"action": "same", "n": 1, "title": "One"},
                    {"action": "update", "n": 2, "title": "Two", "reasons": ["title: 'a' -> 'b'", "cover"]},
                    {"action": "add", "n": 3, "title": "Three"},
                ]
            },
            "checks": {"flags": ["03 Three: check it"]},
        }
    )
    assert capsys.readouterr().out.splitlines() == [
        "  update   #02 Two  title: 'a' -> 'b'; cover",
        "  add      #03 Three  ",
        "  check: 03 Three: check it",
    ]
    cli._print_preview({"plan": {"actions": []}, "checks": {"flags": None}})
    assert capsys.readouterr().out == ""


def test_tag_changes_print_folder_file_and_changes(capsys):
    cli._print_tag_changes(
        {
            "folders": [
                {"folder": "/x/Album One", "changed": [{"file": "01 One.mp3", "changes": ["TRCK: '1' -> '01'", "a"]}]},
                {"folder": "/x/Album Two", "changed": []},
            ]
        }
    )
    assert capsys.readouterr().out == "    Album One / 01 One.mp3: TRCK: '1' -> '01'; a\n"
