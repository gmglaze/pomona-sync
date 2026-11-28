"""The album sync planner: matching a folder to the iPod and choosing same / update / replace / add / keep."""

import pomona  # noqa: F401
from pomona import syncplan


def ipod(n, title, cr=0, size=1000, ms=200000, artist="Example Artist"):
    return {
        "sync_id": n,
        "album_pid": 7,
        "title": title,
        "track": n,
        "total_time_ms": ms,
        "bit_rate": 320,
        "file_size": size,
        "play_count_user": 3,
        "content_rating": cr,
        "artist": artist,
        "art_token": "x",
    }


def local(n, title, size=2000, ms=200000, artist="Example Artist"):
    cr = 2 if title.endswith("CLEAN") else 1 if title.endswith("EXPLICIT") else 0
    return {
        "path": f"/f/{n}.mp3",
        "track": n,
        "title": title,
        "total_time_ms": ms,
        "bit_rate": 320,
        "artist": artist,
        "has_cover": True,
        "content_rating": cr,
    }


def plan(cleaned, ipod_rows, identical=()):
    sizes = {c["path"]: ({1000} if c["track"] in identical else {c["path"].__hash__()}) for c in cleaned}
    return {a["n"]: a for a in syncplan.plan_album(cleaned, sizes, ipod_rows)["actions"]}


def test_clean_edit_replaces_audio_even_at_same_length():
    a = plan([local(1, "First Song CLEAN")], [ipod(1, "First Song EXPLICIT", cr=1)])
    assert a[1]["action"] == "replace" and "clean version" in a[1]["reasons"][0]


def test_explicit_original_replaces_clean():
    a = plan([local(1, "Come Back EXPLICIT")], [ipod(1, "Come Back CLEAN", cr=2)])
    assert a[1]["action"] == "replace"


def test_same_audio_retag_is_an_update_not_a_resend():
    a = plan([local(1, "Logic (feat. X)")], [ipod(1, "Logic")])
    assert a[1]["action"] == "update" and a[1]["fields"]["title"] == "Logic (feat. X)"


def test_the_same_size_with_a_new_clean_marker_is_new_audio():
    """The iPod knows only the file size, which a clean edit can share with its original: a CLEAN switch re-sends."""
    a = plan([local(5, "Lace CLEAN")], [ipod(5, "Lace")], identical={5})
    assert a[5]["action"] == "replace"


def test_renumber_in_place():
    a = plan([local(9, "APOLOGY")], [ipod(1, "APOLOGY")])
    assert a[9]["action"] == "update" and a[9]["fields"]["track"] == 9


def test_artist_case_only_change_is_not_sent():
    a = plan([local(1, "Fast Car", artist="Nova McKay")], [ipod(1, "Fast Car", artist="Nova Mckay")])
    assert a[1]["action"] == "same"


def test_new_song_added_and_missing_kept():
    a = plan([local(1, "one"), local(2, "two")], [ipod(1, "one"), ipod(3, "three")])
    assert a[2]["action"] == "add" and a[3]["action"] == "keep"


def test_remove_missing_only_when_asked():
    rows = syncplan.plan_album(
        [local(1, "one")], {"/f/1.mp3": {1}}, [ipod(1, "one"), ipod(3, "three")], remove_missing=True
    )
    assert {a["n"]: a["action"] for a in rows["actions"]}[3] == "remove"


def test_a_title_that_only_lost_a_trailing_space_is_updated():
    """The iPod kept 'Second Song ' (with the space); the folder's cleaned title is trimmed. It must be an update,
    or the after-send check sees a different title and reports CHECK while nothing was sent."""
    a = plan([local(2, "Second Song")], [ipod(2, "Second Song ")])
    assert a[2]["action"] == "update" and a[2]["fields"]["title"] == "Second Song"
    assert syncplan.same_value("title", "Second Song", "Second Song")
    assert not syncplan.same_value("title", "Second Song", "Second Song ")


def test_other_fields_still_ignore_surrounding_spaces():
    assert syncplan.same_value("genre", "Pop ", "Pop") and syncplan.same_value("artist", "Nova McKay ", "nova mckay")
    assert syncplan.same_value("title", None, "") and syncplan.same_value("year", 2026, "2026")
