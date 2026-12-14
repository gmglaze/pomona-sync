"""The album sync planner's rules (syncplan.py), beyond tests/test_sync_plan.py: the three pairing passes (exact
bytes, then the same audio by title and length, then the same slot) and how ties are broken, renumbering, the
reasons shown for each action, keep and remove, split albums, value comparison, and reading the album's rows off a
database copy (with the database calls replaced, so no device database is needed)."""

import shutil
import sqlite3

import pytest

from pomona import syncplan


def ipod(sid, n, title, size=None, ms=200000, br=320, cr=0, art="tok", plays=3, album_pid=7, **extra):
    return {
        "sync_id": sid,
        "album_pid": album_pid,
        "title": title,
        "track": n,
        "total_time_ms": ms,
        "bit_rate": br,
        "file_size": size or 10_000 + sid,
        "play_count_user": plays,
        "content_rating": cr,
        "artist": "Example Artist",
        "art_token": art,
        "genre": "Pop",
        "year": 2024,
        "bpm": None,
        **extra,
    }


def local(n, title, ms=200000, br=320, cover=True, **extra):
    return {
        "path": f"/f/{n:02d}.mp3",
        "track": n,
        "title": title,
        "total_time_ms": ms,
        "bit_rate": br,
        "artist": "Example Artist",
        "has_cover": cover,
        "genre": "Pop",
        "year": 2024,
        "bpm": None,
        "content_rating": 0,
        **extra,
    }


def run(cleaned, rows, same_bytes=None, remove_missing=False):
    """same_bytes: {local n: iPod file size counted as the same bytes}."""
    sizes = {t["path"]: {(same_bytes or {}).get(t["track"], -t["track"])} for t in cleaned}
    return syncplan.plan_album(cleaned, sizes, rows, remove_missing=remove_missing)


def by_n(plan):
    return {(a["action"], a["n"]): a for a in plan["actions"]}


# ---- pairing ---------------------------------------------------------------------------------------------------


def test_a_new_album_is_all_adds():
    p = run([local(1, "One"), local(2, "Two")], [])
    assert p == {
        "mode": "new",
        "album_id": None,
        "counts": {"add": 2},
        "actions": [
            {"action": "add", "n": 1, "title": "One", "path": "/f/01.mp3", "reasons": ["new album"]},
            {"action": "add", "n": 2, "title": "Two", "path": "/f/02.mp3", "reasons": ["new album"]},
        ],
    }


def test_exact_bytes_pair_wherever_numbered_and_renumber():
    """The folder renumbered the album: each file's bytes are on the iPod under another number."""
    rows = [ipod(11, 1, "Two", size=502), ipod(12, 2, "One", size=501)]
    p = run([local(1, "One"), local(2, "Two")], rows, same_bytes={1: 501, 2: 502})
    a = by_n(p)
    assert a[("update", 1)]["ipod_id"] == 12 and a[("update", 1)]["fields"] == {"track": 1}
    assert a[("update", 1)]["reasons"] == ["track number: 2 -> 1"]
    assert a[("update", 2)]["ipod_id"] == 11 and p["counts"] == {"update": 2}


def test_bytes_win_over_a_same_slot_match():
    rows = [ipod(11, 1, "One"), ipod(12, 5, "One", size=777)]
    a = by_n(run([local(1, "One")], rows, same_bytes={1: 777}))
    assert a[("update", 1)]["ipod_id"] == 12 and a[("keep", 1)]["ipod_id"] == 11
    assert a[("keep", 1)]["reasons"] == ["another copy with a track number the folder uses"]


def test_same_audio_pairs_by_title_and_length_even_renumbered():
    rows = [ipod(11, 4, "First Song (feat. Guest)", ms=200030)]
    a = by_n(run([local(1, "First Song", ms=200000)], rows))
    assert a[("update", 1)]["ipod_id"] == 11 and a[("update", 1)]["fields"] == {"title": "First Song", "track": 1}


@pytest.mark.parametrize(
    "ms, br, paired", [(200060, 320, True), (200061, 320, False), (199940, 320, True), (200000, 256, False)]
)
def test_same_audio_means_length_within_60_ms_and_the_same_bit_rate(ms, br, paired):
    a = by_n(run([local(1, "Song")], [ipod(11, 9, "Song", ms=ms, br=br)]))
    assert (("update", 1) in a) is paired
    assert (("add", 1) in a) is not paired


def test_a_same_slot_with_other_audio_is_replaced_and_says_why():
    a = by_n(run([local(3, "New Song", ms=210000, br=256)], [ipod(11, 3, "Old Song", ms=200000, br=320, plays=None)]))
    r = a[("replace", 3)]
    assert r["reasons"] == ["different audio (3:20 320 kbps on the iPod, 3:30 256 kbps here)"]
    assert r["ipod_id"] == 11 and r["ipod_title"] == "Old Song" and r["plays"] == 0


def test_an_unknown_ipod_bit_rate_is_shown_as_a_question_mark():
    a = by_n(run([local(3, "New Song", ms=210000)], [ipod(11, 3, "Old Song", br=None)]))
    assert "(3:20 ? kbps on the iPod" in a[("replace", 3)]["reasons"][0]


def test_ties_prefer_the_same_number_then_the_closest_length():
    rows = [ipod(11, 2, "Song", ms=200050), ipod(12, 1, "Song", ms=200055), ipod(13, 3, "Song", ms=200001)]
    a = by_n(run([local(1, "Song")], rows))
    assert a[("same", 1)]["ipod_id"] == 12  # same number first, though not the closest
    rows = [ipod(11, 2, "Song", ms=200050), ipod(13, 3, "Song", ms=200001)]
    a = by_n(run([local(1, "Song")], rows))
    assert a[("update", 1)]["ipod_id"] == 13


def test_each_ipod_track_pairs_once():
    rows = [ipod(11, 1, "Song")]
    a = by_n(run([local(1, "Song"), local(2, "Song")], rows))
    assert a[("same", 1)]["ipod_id"] == 11 and a[("add", 2)]["reasons"] == ["not on the iPod"]


def test_tracks_are_planned_in_track_order():
    p = run([local(3, "C"), local(1, "A"), local(2, "B")], [ipod(11, 1, "A")])
    assert [(a["action"], a["n"]) for a in p["actions"]] == [("same", 1), ("add", 2), ("add", 3)]


# ---- what an update sends --------------------------------------------------------------------------------------


def test_every_changed_field_is_listed():
    old = ipod(11, 1, "Song", genre="Rock", year=2019, bpm=None, cr=0, artist="Example Artist")
    new = local(1, "Song", genre="Pop", year=2024, bpm=128, content_rating=1)
    a = by_n(run([new], [old]))[("update", 1)]
    assert a["fields"] == {"genre": "Pop", "year": 2024, "bpm": 128, "content_rating": 1}
    assert a["reasons"] == [
        "genre: 'Rock' -> 'Pop'",
        "year: '2019' -> '2024'",
        "bpm: None -> '128'",
        "content_rating: None -> '1'",
    ]


def test_an_empty_local_value_never_clears_the_ipods():
    a = by_n(run([local(1, "Song", genre=None, year=None, artist="")], [ipod(11, 1, "Song", genre="Rock", year=2019)]))
    assert a[("same", 1)]["fields"] == {} and a[("same", 1)]["reasons"] == []


def test_a_missing_cover_is_an_update_unless_the_folder_has_none():
    assert by_n(run([local(1, "Song")], [ipod(11, 1, "Song", art=None)]))[("update", 1)]["fields"] == {"cover": True}
    assert ("same", 1) in by_n(run([local(1, "Song", cover=False)], [ipod(11, 1, "Song", art=None)]))


@pytest.mark.parametrize(
    "new, old, cr, action, why",
    [
        ("Song CLEAN", "Song", 0, "replace", "clean version replaces the explicit one"),
        ("Song", "Song CLEAN", 0, "replace", "explicit original replaces the clean version"),
        ("Song", "Song", 2, "replace", "explicit original replaces the clean version"),  # the iPod's flag says clean
        ("Song (Clean)", "Song", 0, "replace", "clean version replaces the explicit one"),
        ("Song EXPLICIT", "Song", 0, "update", "title: 'Song' -> 'Song EXPLICIT'"),  # not a clean switch
        ("Song CLEAN", "Song CLEAN", 2, "same", None),
    ],
)
def test_a_switch_between_clean_and_not_clean_is_new_audio(new, old, cr, action, why):
    a = by_n(run([local(1, new)], [ipod(11, 1, old, cr=cr)]))[(action, 1)]
    assert (a["reasons"][0] if a["reasons"] else None) == why


def test_the_same_file_size_never_hides_a_clean_switch():
    """A clean edit re-encoded at the same bit rate can match its explicit original in length AND file size (the
    iPod records nothing more), so a size match must not leave the explicit audio under the CLEAN title."""
    a = by_n(run([local(1, "Song CLEAN")], [ipod(11, 1, "Song EXPLICIT", size=900)], same_bytes={1: 900}))
    assert a[("replace", 1)]["ipod_id"] == 11
    assert a[("replace", 1)]["reasons"] == ["clean version replaces the explicit one"]


def test_the_same_bytes_pair_even_when_the_ipods_length_is_seconds_off():
    """Seen on 28 Nov: songs iTunes synced carry lengths 1.3 to 5 s longer than the file's, with the file size
    identical. A renumber (10 -> 30) must still pair them, keeping plays, not add one copy and remove the other."""
    rows = [ipod(11, 10, "Lose Control", size=8533798, ms=212009, br=0, plays=5)]
    a = by_n(run([local(30, "Lose Control", ms=210689, br=320)], rows, same_bytes={30: 8533798}))
    assert a[("update", 30)]["ipod_id"] == 11 and a[("update", 30)]["fields"] == {"track": 30}
    assert a[("update", 30)]["plays"] == 5 and set(a) == {("update", 30)}


# ---- tracks the folder doesn't have -----------------------------------------------------------------------------


@pytest.mark.parametrize("remove_missing, action", [(False, "keep"), (True, "remove")])
def test_ipod_tracks_not_in_the_folder(remove_missing, action):
    p = run([local(1, "One")], [ipod(11, 1, "One"), ipod(12, 2, "Two", plays=None)], remove_missing=remove_missing)
    a = by_n(p)[(action, 2)]
    assert a == {"action": action, "n": 2, "title": "Two", "ipod_id": 12, "plays": 0, "reasons": ["not in the folder"]}
    assert p["counts"] == {"same": 1, action: 1} and p["ipod_tracks"] == 2


def test_an_album_split_on_the_ipod_has_no_single_album_id():
    p = run([local(1, "One"), local(2, "Two")], [ipod(11, 1, "One", album_pid=7), ipod(12, 2, "Two", album_pid=8)])
    assert p["split_on_ipod"] is True and p["album_id"] is None
    p = run([local(1, "One")], [ipod(11, 1, "One", album_pid=7)])
    assert p["split_on_ipod"] is False and p["album_id"] == 7 and p["mode"] == "update"


# ---- values ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "k, a, b, same",
    [
        ("genre", "Pop", "Pop", True),
        ("genre", "Pop", "pop", False),
        ("artist", "Nova", "NOVA", True),
        ("artist", "Beyoncé", "Beyonce", True),  # accents too (14 Dec 2026): the iPod keeps its "Beyonce"
        ("artist", "Emeli Sandé", "EMELI SANDE", True),
        ("artist", "Nova", "Novak", False),
        ("artist", "Nova", None, False),
        ("artist", None, None, True),
        ("year", 2024, "2024", True),
        ("bpm", 0, None, True),
        ("title", "Song", "Song", True),
        ("title", "Song", "Song ", False),
        ("title", "", None, True),
        ("title", "Song", "song", False),
    ],
)
def test_same_value(k, a, b, same):
    assert syncplan.same_value(k, a, b) is same


@pytest.mark.parametrize(
    "v, norm, shown",
    [
        (None, None, None),
        ("", None, None),
        (0, None, None),
        (" Pop ", "Pop", " Pop "),
        ("Pop", "Pop", "Pop"),
        (2024, "2024", "2024"),
    ],
)
def test_norm_and_shown(v, norm, shown):
    assert syncplan._norm(v) == norm and syncplan._shown(v) == shown


@pytest.mark.parametrize(
    "title, rating, clean",
    [
        ("Song CLEAN", 0, True),
        ("Song [clean]", 0, True),
        ("Song", 2, True),
        ("Song EXPLICIT", 2, False),
        ("Song", 1, False),
        ("Song", None, False),
        ("Clean", 0, False),
    ],
)
def test_is_clean(title, rating, clean):
    assert syncplan._is_clean(title, rating) is clean


@pytest.mark.parametrize(
    "ms, shown", [(None, "0:00"), (0, "0:00"), (999, "0:00"), (61000, "1:01"), (200000, "3:20"), (3599999, "59:59")]
)
def test_mmss(ms, shown):
    assert syncplan._mmss(ms) == shown


# ---- ipod_album: the rows, with the database calls replaced ----------------------------------------------------


@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    """plan.find_items answers from a list; plan.open_copy gives an in-memory database holding only the tables
    ipod_album reads (playback format, genre, year, bpm, rating)."""
    rows = [
        {
            "item_pid": 101,
            "sync_id": 1,
            "title": "One",
            "album": "Album One",
            "album_artist": "Example Artist",
            "track": 1,
        },
        {
            "item_pid": 102,
            "sync_id": 2,
            "title": "Two",
            "album": "Album One",
            "album_artist": "Example Artist",
            "track": 2,
        },
        {
            "item_pid": 201,
            "sync_id": 3,
            "title": "Other",
            "album": "Album Two",
            "album_artist": "Example Artist",
            "track": 1,
        },
    ]
    calls = {"find": [], "open": 0, "tmp": []}

    def find_items(dbdir, album=None, album_artist=None, **k):
        calls["find"].append((album, album_artist))
        return [
            dict(r)
            for r in rows
            if (album is None or r["album"] == album) and (album_artist is None or r["album_artist"] == album_artist)
        ]

    def open_copy(dbdir):
        calls["open"] += 1
        c = sqlite3.connect(":memory:")
        c.executescript("""
            create table item_playback(item_pid integer, bit_rate integer, sample_rate real);
            create table item(item_pid integer, genre_id integer);
            create table item_extra(item_pid integer, year integer, bpm integer, content_rating integer);
            create table genre(genre_id integer, genre text);
            insert into item_playback values (101, 320, 44100), (201, 256, 48000);
            insert into item values (101, 1), (102, 9), (201, 1);
            insert into item_extra values (101, 2024, 128, 1), (102, 2023, null, 0), (201, 2020, null, 2);
            insert into genre values (1, 'Pop');""")
        tmp = tmp_path / f"copy{calls['open']}"
        tmp.mkdir()
        calls["tmp"].append(tmp)
        return c, tmp

    monkeypatch.setattr(syncplan.plan, "find_items", find_items)
    monkeypatch.setattr(syncplan.plan, "open_copy", open_copy)
    return calls


def test_ipod_album_adds_format_and_extras(fake_db):
    got = syncplan.ipod_album("db", "Album One", "Example Artist")
    assert [
        (r["item_pid"], r["bit_rate"], r["sample_rate"], r["genre"], r["year"], r["bpm"], r["content_rating"])
        for r in got
    ] == [(101, 320, 44100.0, "Pop", 2024, 128, 1), (102, None, None, None, 2023, None, 0)]
    assert fake_db["find"] == [("Album One", "Example Artist")] and fake_db["open"] == 1
    assert not any(t.exists() for t in fake_db["tmp"])  # the private copy is removed


def test_ipod_album_falls_back_to_a_case_blind_match(fake_db):
    got = syncplan.ipod_album("db", "ALBUM two", "example ARTIST")
    assert [r["item_pid"] for r in got] == [201] and got[0]["content_rating"] == 2
    assert fake_db["find"] == [("ALBUM two", "example ARTIST"), (None, None)]


def test_ipod_album_with_no_rows_opens_no_copy(fake_db):
    assert syncplan.ipod_album("db", "Album Nine", "Example Artist") == [] and fake_db["open"] == 0


def test_ipod_rows_missing_from_the_extra_table_get_defaults(fake_db, monkeypatch):
    real_open = syncplan.plan.open_copy

    def open_without_extras(dbdir):
        c, tmp = real_open(dbdir)
        c.execute("delete from item_extra")
        return c, tmp

    monkeypatch.setattr(syncplan.plan, "open_copy", open_without_extras)
    got = syncplan.ipod_album("db", "Album One", "Example Artist")
    assert [(r["genre"], r["year"], r["bpm"], r["content_rating"]) for r in got] == [(None, None, None, 0)] * 2
    shutil.rmtree(fake_db["tmp"][0], ignore_errors=True)
