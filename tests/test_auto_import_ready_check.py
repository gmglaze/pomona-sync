"""Ready to import offers only albums Apple's catalogue knows (the owner, 14 Dec 2026: "to be offered it needs to be a
real matched album"; anything else is imported by dropping it). pomona/readycheck.py looks each album waiting in the
incoming folder up in the background, as an import would, and keeps the answers by folder."""

import json
import time

import pytest

from pomona import config
from pomona.core import catalog
from pomona.plugins.auto_import import readycheck
from pomona.plugins.auto_import import rows as ready_rows
from sim import album_folder


@pytest.fixture
def music(tmp_path):
    """music/new with two tagged albums and the catalogue on (the tests' lookups are made up: no network)."""
    root = tmp_path / "music"
    new = root / "new"
    album_folder(
        new / "Kylie Minogue - Fever",
        ["More More More", "Love at First Sight"],
        album="Fever",
        album_artist="Kylie Minogue",
    )
    album_folder(new / "Remix Pack", ["Song (Club Mix)"], album="My Remix Pack", album_artist="DJ Someone")
    config.RULES.write_text(json.dumps({"library_roots": [str(root)]}), encoding="utf-8")
    return new


def _albums(new):
    return [
        {
            "path": str(f),
            "name": f.name,
            "songs": 2,
            "changed": 1.0,
            "album": f.name.split(" - ")[-1],
            "album_artist": "x",
        }
        for f in sorted(new.iterdir())
    ]


def _known(folder):
    return (
        {"state": readycheck.FOUND, "name": "Fever"}
        if "Fever" in folder.name
        else {"state": readycheck.NOT_FOUND, "why": "album not found"}
    )


def test_only_albums_apple_knows_are_offered_and_a_note_says_what_waits(music, tmp_path):
    asked = []
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lambda f: asked.append(f.name) or _known(f))
    albums = _albums(music)
    first = rc.mark(albums)
    assert first["checking"] == 2 and [a["apple"] for a in albums] == ["checking", "checking"]
    assert rc.settle()
    albums = _albums(music)
    got = rc.mark(albums)
    assert got == {"checking": 0, "not_offered": 1, "offline": False}
    rows = ready_rows._new_rows({"albums": albums, "apple": got})
    assert [r["title"] for r in rows if r["state"] == "new"] == ["Fever"]
    assert rows[0]["line"] == "2 songs in the incoming folder; on Apple Music"
    note = next(r for r in rows if r["state"] == "note")
    assert note["line"] == "1 album not matched on Apple Music isn't listed: drop one on Pomona to import it."
    assert sorted(asked) == ["Kylie Minogue - Fever", "Remix Pack"]  # once each: the answers are kept
    rc.mark(_albums(music))
    assert rc.settle() and len(asked) == 2


def test_while_albums_are_checked_none_is_offered_yet_and_the_note_says_so(music, tmp_path):
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=_known, busy=lambda: True)  # an import runs: it waits
    albums = _albums(music)
    got = rc.mark(albums)
    rows = ready_rows._new_rows({"albums": albums, "apple": got})
    assert [r["state"] for r in rows] == ["note"]
    assert rows[0]["line"] == "Checking 2 albums against Apple Music."
    assert not rc.settle(0.3)  # still waiting for the import


def test_a_folder_that_changes_is_looked_up_again_and_answers_survive_a_restart(music, tmp_path):
    asked = []
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lambda f: asked.append(f.name) or _known(f))
    rc.mark(_albums(music))
    assert rc.settle()
    again = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lambda f: asked.append(f.name) or _known(f))
    albums = _albums(music)
    albums[0]["changed"] = 2.0  # Fever retagged
    assert again.mark(albums)["checking"] == 1 and again.settle()
    assert asked.count("Kylie Minogue - Fever") == 2 and asked.count("Remix Pack") == 1


def test_albums_apple_couldnt_be_asked_about_wait_and_are_asked_again_later(music, tmp_path, monkeypatch):
    answers = iter(
        [{"state": readycheck.UNAVAILABLE, "why": "no network"}] * 2 + [_known(music / "Kylie Minogue - Fever")] * 2
    )
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lambda f: next(answers))
    rc.mark(_albums(music))
    assert rc.settle()
    albums = _albums(music)
    got = rc.mark(albums)
    assert got["checking"] == 2 and got["offline"] is True and rc.settle()  # not asked again yet
    assert "isn't answering now" in ready_rows._ready_note(got)["line"]
    monkeypatch.setattr(readycheck, "RETRY", 0.0)
    rc.mark(_albums(music))
    assert rc.settle()
    assert rc.mark(_albums(music))["checking"] == 0


def test_with_the_catalogue_off_every_album_is_offered(music, tmp_path):
    config.RULES.write_text(json.dumps({"catalog": {"enabled": False}}), encoding="utf-8")
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lambda f: pytest.fail("asked Apple"))
    albums = _albums(music)
    got = rc.mark(albums)
    rows = ready_rows._new_rows({"albums": albums, "apple": got})
    assert [r["state"] for r in rows] == ["new", "new"]


def test_albums_on_the_ipod_kept_off_or_sending_are_never_looked_up(music, tmp_path):
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lambda f: pytest.fail("asked Apple"))
    albums = _albums(music)
    albums[0]["on_ipod"], albums[1]["kept_off"] = True, "a chart pack"
    assert rc.mark(albums) == {"checking": 0, "not_offered": 0, "offline": False}


def test_answers_for_folders_gone_from_the_incoming_folder_are_forgotten(music, tmp_path):
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=_known)
    rc.mark(_albums(music))
    assert rc.settle()
    rc.forget_gone(_albums(music)[:1])
    assert len(json.loads((tmp_path / "rc.json").read_text(encoding="utf-8"))) == 1


def test_the_lookup_asks_apple_for_the_album_as_an_import_would(music, monkeypatch):
    seen = {}

    def lookup_album(artist, album, local, cache_dir, country):
        seen.update(artist=artist, album=album, n=[t["n"] for t in local])
        return {"ok": True, "reason": None, "collection": {"name": "Fever"}}

    monkeypatch.setattr(catalog, "lookup_album", lookup_album)
    no_e = {"explicit": "", "explicit_songs": 0, "explicit_by": "apple"}
    assert readycheck.look_up(music / "Kylie Minogue - Fever") == {"state": "found", "name": "Fever", **no_e}
    assert seen == {"artist": "Kylie Minogue", "album": "Fever", "n": [1, 2]}
    monkeypatch.setattr(
        catalog, "lookup_album", lambda *a: {"ok": False, "reason": "catalogue lookup unavailable (URLError)"}
    )
    assert readycheck.look_up(music / "Remix Pack")["state"] == "unavailable"
    monkeypatch.setattr(
        catalog, "lookup_album", lambda *a: {"ok": False, "reason": "album not found in Apple's catalogue"}
    )
    assert readycheck.look_up(music / "Remix Pack") == {
        "state": "not_found",
        "why": "album not found in Apple's catalogue",
    }


def test_an_album_without_album_tags_isnt_looked_up(tmp_path, monkeypatch):
    f = album_folder(tmp_path / "Untagged", ["Song"], album="", album_artist="")
    monkeypatch.setattr(catalog, "lookup_album", lambda *a: pytest.fail("asked Apple"))
    assert readycheck.look_up(f)["state"] == "no_tags"


def test_the_app_checks_the_incoming_folder_and_activity_offers_only_what_apple_knows(api, music):
    app, _port, req = api
    config.save_settings({"file_from": str(music)})
    readycheck.checker(app.plugins)._lookup = _known
    req("/api/activity", headers={"X-Token": app.token})
    assert readycheck.checker(app.plugins).settle()
    rows = json.loads(req("/api/activity", headers={"X-Token": app.token})[2])
    ready = [(r["state"], r["title"]) for r in rows if r["group"] == "ready"]
    assert ("new", "Fever") in ready and all(t != "My Remix Pack" for _, t in ready)
    assert any(s == "note" for s, _ in ready)


# ---- E: whether a ready album is explicit (14 Dec 2026) ------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("Fever (Clean)", "clean"),
        ("Album [Explicit Version]", "explicit"),
        ("Song Title EXPLICIT", "explicit"),
        ("Song Title CLEAN", "clean"),
        ("Clean Bandit - What Is Love", ""),  # a name, not a marker
        ("Explicitly Yours", ""),
        ("Fever", ""),
    ],
)
def test_a_clean_or_explicit_marker_is_found_in_a_name(text, said):
    assert readycheck.marker(text) == said


def test_a_marker_in_the_names_overrides_apple_and_the_titles_come_next():
    apple = [True, False]  # each matched song: explicit in the original
    assert readycheck.explicitness("Album (Clean)", "Album", ["A", "B"], apple, True)["explicit"] == "clean"
    assert readycheck.explicitness("Album", "Album (Explicit)", ["A"], [], False)["explicit"] == "explicit"
    by_titles = readycheck.explicitness("Album", "Album", ["A CLEAN", "B EXPLICIT"], [], False)
    assert by_titles == {"explicit": "explicit", "explicit_songs": 0, "explicit_by": "titles"}
    assert readycheck.explicitness("Album", "Album", ["A CLEAN", "B"], apple, True)["explicit"] == "clean"
    by_apple = readycheck.explicitness("Album", "Album", ["A", "B"], apple, True)
    assert by_apple == {"explicit": "explicit", "explicit_songs": 1, "explicit_by": "apple"}
    assert readycheck.explicitness("Album", "Album", ["A"], [False], False)["explicit"] == ""


def test_apples_clean_edition_is_no_sign_of_a_clean_copy():
    """14 Dec 2026: Afrojack's Forget the World and Don Toliver's NITROUS showed Clean. Apple sells an explicit and a
    clean edition with the same titles and lengths, and the match landed on the clean one: its cleaned songs are
    explicit in the original, and an explicit edition makes the album explicit even when no matched song says so."""
    cleaned_edition = [True, False, True]  # explicit_original of the clean edition's songs
    got = readycheck.explicitness("Forget the World", "Forget the World", ["A", "B", "C"], cleaned_edition, True)
    assert got == {"explicit": "explicit", "explicit_songs": 2, "explicit_by": "apple"}
    assert readycheck.explicitness("Album", "Album", ["A"], [False], True)["explicit"] == "explicit"


def test_the_lookup_reads_the_clean_edition_as_explicit(music, monkeypatch):
    def lookup_album(artist, album, local, cache_dir, country):
        tracks = {
            1: {"explicit": "cleaned", "explicit_original": True},
            2: {"explicit": "notExplicit", "explicit_original": False},
        }
        return {
            "ok": True,
            "reason": None,
            "collection": {"name": "Fever", "explicitness": "cleaned"},
            "editions": {"explicit": True, "clean": True},
            "tracks": tracks,
        }

    monkeypatch.setattr(catalog, "lookup_album", lookup_album)
    got = readycheck.look_up(music / "Kylie Minogue - Fever")
    assert got == {
        "state": "found",
        "name": "Fever",
        "explicit": "explicit",
        "explicit_songs": 1,
        "explicit_by": "apple",
    }


def test_the_lookup_says_whether_apple_marks_the_album_explicit(music, monkeypatch):
    def lookup_album(artist, album, local, cache_dir, country):
        tracks = {
            1: {"explicit": "explicit", "explicit_original": True},
            2: {"explicit": "notExplicit", "explicit_original": False},
        }
        return {
            "ok": True,
            "reason": None,
            "collection": {"name": "Fever", "explicitness": "explicit"},
            "editions": {"explicit": True, "clean": False},
            "tracks": tracks,
        }

    monkeypatch.setattr(catalog, "lookup_album", lookup_album)
    got = readycheck.look_up(music / "Kylie Minogue - Fever")
    assert got == {
        "state": "found",
        "name": "Fever",
        "explicit": "explicit",
        "explicit_songs": 1,
        "explicit_by": "apple",
    }


def test_a_ready_album_carries_its_e_and_answers_from_before_it_are_asked_again(music, tmp_path):
    def answer(folder):
        return {
            "state": "found",
            "name": folder.name,
            "explicit": "explicit",
            "explicit_songs": 3,
            "explicit_by": "apple",
        }

    path = tmp_path / "rc.json"
    albums = _albums(music)
    old = {readycheck._key(a["path"]): {"state": "found", "sig": readycheck._sig(a), "at": time.time()} for a in albums}
    path.write_text(json.dumps(old), encoding="utf-8")  # kept by rc.7: no v, no explicit
    rc = readycheck.ReadyCheck(path, lookup=answer)
    assert rc.mark(_albums(music))["checking"] == 2 and rc.settle()
    albums = _albums(music)
    rc.mark(albums)
    rows = ready_rows._new_rows({"albums": albums})
    got = [(r["detail"]["album"]["explicit"], r["detail"]["album"]["explicit_songs"]) for r in rows]
    assert got == [("explicit", 3)] * 2


# ---- a matching plugin that can't decide for a lasting reason is probed with one album (18 Dec 2026) ----------
def _many(new, n):
    for i in range(n):
        album_folder(new / f"Artist {i} - Album {i}", ["One", "Two"], album=f"Album {i}", album_artist=f"Artist {i}")


def _undecided(**more):
    return {
        "state": readycheck.FOUND,
        "name": "x",
        "match": {"decided": False, "why": "no key", "by": "AI album matching", **more},
    }


def _decided():
    return {"state": readycheck.FOUND, "name": "x", "match": {"decided": True, "by": "AI album matching"}}


def _counted(answer):
    """A lookup that counts what it is asked, answers with answer() and waits for gate while that is cleared."""
    import threading

    gate = threading.Event()
    gate.set()
    seen: list[str] = []

    def lookup(folder):
        seen.append(folder.name)
        gate.wait(5)
        return answer()

    return lookup, seen, gate


def test_a_lasting_undecided_answer_is_asked_again_for_one_album_at_a_time_until_it_decides(
    music, tmp_path, monkeypatch
):
    _many(music, 2)  # four albums with the two it has
    current = {"answer": _undecided(lasting=True)}
    lookup, seen, gate = _counted(lambda: current["answer"])
    monkeypatch.setattr(readycheck, "RETRY", 0.2)
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lookup)
    rc.mark(_albums(music))
    assert rc.settle() and len(seen) == 4  # each asked once
    time.sleep(0.3)
    gate.clear()
    rc.mark(_albums(music))  # one probe, held while it is looked up
    time.sleep(0.1)
    assert len(seen) == 5
    time.sleep(0.3)
    rc.mark(_albums(music))  # the probe isn't answered yet: none more, whatever the time
    time.sleep(0.1)
    assert len(seen) == 5
    gate.set()
    assert rc.settle() and len(seen) == 5
    current["answer"] = _decided()  # the owner agreed and added a key
    time.sleep(0.3)
    rc.mark(_albums(music))  # the next probe
    assert rc.settle() and len(seen) == 6
    rc.mark(_albums(music))  # decided: the rest are asked again, those whose answers are old
    assert rc.settle() and len(seen) == 9


@pytest.mark.parametrize("kept", [{}, {"lasting": False}])
def test_undecided_answers_that_are_not_lasting_are_all_asked_again_after_the_retry(music, tmp_path, monkeypatch, kept):
    lookup, seen, _gate = _counted(lambda: _undecided(**kept))
    monkeypatch.setattr(readycheck, "RETRY", 0.2)
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lookup)
    rc.mark(_albums(music))
    assert rc.settle() and len(seen) == 2
    time.sleep(0.3)
    rc.mark(_albums(music))
    assert rc.settle() and len(seen) == 4  # both, as before (a kept answer without lasting counts as not lasting)
