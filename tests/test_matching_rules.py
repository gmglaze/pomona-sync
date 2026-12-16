"""The matching rules R2 to R5 and R7 (14 Dec 2026) on the recorded cases (tests/fixtures/matching): each case is looked
up in a fake Apple answered from the recorded catalogue (tests/helpers_matching.py; the network is never used), the
way Ready to import asks it (albumask.build, then catalog.lookup_album), and the requests are counted: a new route runs
only after the old ones found nothing, so an album matched before costs no more requests than before and one that
isn't matched costs at most MORE_FOR_A_MISS more. A few cases are also run end to end through readycheck.look_up on
real (silent) files, for what the files and the folder's name add."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from conftest import make_track
from helpers_matching import FakeApple, ask_for, case_tracks, load_cases
from pomona import config
from pomona.core import albumask, albumcheck, catalog, tagclean
from pomona.plugins.auto_import import readycheck
from pomona.plugins.auto_import import rows as ready_rows
from sim.media import song_frames

CASES = {c["id"]: c for c in load_cases()}
MORE_FOR_A_MISS = 5  # the last routes: a name search, a performers search, a Various Artists search, three song lists
# What today's lookup_album costs on the cases (the recorded replay, 14 Dec 2026); a matched album may cost no more
TODAY = {
    "afrojack-forget-the-world": 5,
    "blanche-neige-french": 10,
    "chappell-roan-essentials": 5,
    "bowie-pin-ups": 3,
    "disney-instrumentals": 7,
    "don-toliver-nitrous": 3,
    "fatboy-slim-ya-mama-ep": 11,
    "garbage-copy-paste": 5,
    "folder-and-tags-disagree": 3,
    "little-dragon-remix-ep": 4,
    "madonna-like-a-prayer": 3,
    "metallica-load": 3,
    "mozart-serkin-abbado-15-22": 7,
    "mozart-serkin-abbado-18-24": 7,
    "mozart-serkin-abbado-19-25": 7,
    "mozart-serkin-abbado-20-27": 7,
    "mozart-serkin-abbado-21-23": 7,
    "mozart-serkin-abbado-8-12-16": 7,
    "mozart-serkin-abbado-9-17": 7,
    "seoul-busters-ost": 3,
    "tori-amos-embers-edition": 4,
    "deadpool-wolverine-soundtrack": 5,
    "compilation-100-summer-hits": 9,
}
MATCHED_TODAY = {k for k, c in CASES.items() if (c.get("today") or {}).get("matched")}
STANDARD_OR_EXPANDED = {
    "The Death of Slim Shady (Coup De Grâce)",
    "The Death of Slim Shady (Coup De Grâce): Expanded Mourner\u2019s Edition",
}


@pytest.fixture
def apple(monkeypatch):
    fake = FakeApple()
    monkeypatch.setattr(catalog, "get_json", fake)
    return fake


def lookup(case_id: str, tmp_path: Path):
    ask = ask_for(CASES[case_id])
    assert ask is not None, case_id
    return catalog.lookup_album(ask["artist"], ask["album"], ask["queries"], tmp_path, "us", ask["hints"])


@pytest.mark.parametrize("case_id", sorted(CASES))
def test_every_case_ends_as_expected_within_its_requests(case_id, apple, tmp_path):
    case = CASES[case_id]
    res = lookup(case_id, tmp_path)
    want = case["expect"]["match"]
    got = res["collection"]["name"] if res["ok"] else None
    if case_id == "eminem-slim-shady-untagged":
        assert got in STANDARD_OR_EXPANDED
    elif case_id == "deadpool-wolverine-soundtrack":
        assert got is None, "Apple's US store sells only the score, never this song soundtrack"
    else:
        assert got == want, (case_id, res.get("reason"))
    if case_id in TODAY:
        ceiling = TODAY[case_id] + (0 if case_id in MATCHED_TODAY else MORE_FOR_A_MISS)
        assert apple.count <= ceiling, (case_id, apple.count, ceiling)


@pytest.mark.parametrize("case_id", sorted(MATCHED_TODAY))
def test_an_album_matched_today_is_the_same_album_by_the_same_route(case_id, apple, tmp_path):
    res = lookup(case_id, tmp_path)
    assert res["ok"] and res["collection"]["name"] == CASES[case_id]["today"]["album"]
    assert res["found_by"] in {"album search", "song search", "artist search"}
    assert apple.count == TODAY[case_id] or apple.count < TODAY[case_id]


@pytest.mark.parametrize(
    "case_id", ["chappell-roan-essentials", "fatboy-slim-ya-mama-ep", "compilation-100-summer-hits"]
)
def test_what_is_not_an_album_on_apple_stays_unmatched(case_id, apple, tmp_path):
    res = lookup(case_id, tmp_path)
    assert not res["ok"] and "collection" not in res


@pytest.mark.parametrize("case_id", ["garbage-copy-paste", "blanche-neige-french"])
def test_judgment_calls_are_left_as_they_are(case_id, apple, tmp_path):
    res = lookup(case_id, tmp_path)
    assert not res["ok"] and res["reason"] == CASES[case_id]["today"]["reason"]


# ---- R2: discs numbered separately -------------------------------------------------------------------------------


def test_r2_two_discs_each_numbered_from_one_are_numbered_straight_through(apple, tmp_path):
    case = CASES["tori-amos-embers-edition"]
    ask = ask_for(case)
    assert [q["n"] for q in ask["queries"]] == list(range(1, 35))
    res = catalog.lookup_album(ask["artist"], ask["album"], ask["queries"], tmp_path)
    assert res["ok"] and res["collection"]["name"] == "In Times Of Dragons (Embers Edition)"
    assert len(res["tracks"]) == 34 and res["unmatched"] == []


def test_r2_numbers_start_again_without_disc_tags_are_read_from_the_file_names():
    local = [
        {
            "file": f"{d}-{n:02d} Song.mp3",
            "n": n,
            "disc": 0,
            "tag_disc": 0,
            "title": "t",
            "artist": "a",
            "duration": 1.0,
        }
        for d in (1, 2)
        for n in (1, 2, 3)
    ]
    assert albumask.numbers(local) == [1, 2, 3, 1, 2, 3]  # no disc tag and no number in the names: left to match_tracks
    named = [{**t, "file": f"{i:02d} Song.mp3"} for i, t in enumerate(local, 1)]
    assert albumask.numbers(named) == [1, 2, 3, 4, 5, 6]


def test_r2_match_tracks_keeps_every_song_when_numbers_repeat():
    local = [
        {"n": 1, "title": "Alpha", "artist": "A", "duration": 100.0},
        {"n": 1, "title": "Beta", "artist": "A", "duration": 200.0},
        {"n": 2, "title": "Gamma", "artist": "A", "duration": 300.0},
    ]
    apple = [
        {"trackName": n, "trackTimeMillis": s * 1000, "trackNumber": i}
        for i, (n, s) in enumerate([("Alpha", 100), ("Beta", 200), ("Gamma", 300)], 1)
    ]
    got = catalog.match_tracks(local, apple)
    assert len(got) == 3 and {a["trackName"] for a in got.values()} == {"Alpha", "Beta", "Gamma"}
    assert got[2]["trackName"] == "Beta"  # keyed by the song's place, as its number says nothing


def test_r2_the_import_and_the_straight_through_numbering_agree():
    own = {"a": 1, "b": 2, "c": 1, "d": 2}
    assert tagclean.straight_numbers(own, {"a": 1, "b": 1, "c": 2, "d": 2}, {k: k for k in own}) == (
        {"a": 1, "b": 2, "c": 3, "d": 4},
        "track numbers 1 to 4 straight through, by disc (disc 2 from 3); the disc numbers go",
    )
    assert tagclean.straight_numbers({"a": 1, "b": 2}, {}, {}) == ({}, "")


# ---- retry with fresh answers -------------------------------------------------------------------------------------


class Stale:
    """A catalogue whose kept answers (30 days) say nothing for the Embers Edition, and whose fresh ones do."""

    def __init__(self, fake: FakeApple) -> None:
        self.fake, self.calls = fake, []

    def __call__(self, url, cache_dir, max_age_days=30, timeout=12):
        self.calls.append((url, max_age_days))
        if max_age_days != 0:
            catalog.note_cache_hit(1.0)
            return {"resultCount": 0, "results": []}
        return self.fake(url, cache_dir, max_age_days, timeout)


def test_a_lookup_that_failed_on_kept_answers_asks_again_fresh_once_a_week(monkeypatch, tmp_path):
    stale = Stale(FakeApple())
    monkeypatch.setattr(catalog, "get_json", stale)
    ask = ask_for(CASES["tori-amos-embers-edition"])
    first = catalog.lookup_album(ask["artist"], ask["album"], ask["queries"], tmp_path, "us", ask["hints"])
    assert first["ok"], "the second, fresh round found the album"
    assert any(age == 0 for _u, age in stale.calls) and stale.calls[0][1] != 0
    # a miss again within a week is not asked fresh a second time
    miss = [{"n": 1, "title": "Nothing like it", "artist": "Nobody", "duration": 10.0}]
    stale.calls.clear()
    catalog.lookup_album("Nobody", "No such album", miss, tmp_path)
    fresh_first = sum(age == 0 for _u, age in stale.calls)
    assert fresh_first > 0
    stale.calls.clear()
    catalog.lookup_album("Nobody", "No such album", miss, tmp_path)
    assert all(age != 0 for _u, age in stale.calls)


def test_a_matched_album_and_an_all_fresh_lookup_never_ask_twice(apple, tmp_path):
    res = lookup("madonna-like-a-prayer", tmp_path)
    assert res["ok"] and not apple.fresh_urls
    lookup("compilation-100-summer-hits", tmp_path)  # no kept answer: nothing to ask again fresh
    assert not apple.fresh_urls


# ---- R3: no tags ---------------------------------------------------------------------------------------------------


def test_r3_an_untagged_album_is_read_from_its_folders_name():
    assert albumask.tag_or_folder("Eminem - The Death of Slim Shady (Coup de Grâce) (2026) [Mp3 320kbps]", "", "") == (
        "The Death of Slim Shady (Coup de Grâce)",
        "Eminem",
    )
    assert albumask.tag_or_folder("Some Folder", "", "") == ("Some Folder", "")  # a name with no artist says none
    assert albumask.tag_or_folder("VA - Hits", "", "") == ("Hits", "Various Artists")
    assert albumask.tag_or_folder("Folder - X", "Real Album", "Real Artist") == ("Real Album", "Real Artist")


# ---- R4: classical -------------------------------------------------------------------------------------------------


MOZART_SOLD = {
    "mozart-serkin-abbado-18-24": "Mozart: Piano Concertos No. 18 & 24",
    "mozart-serkin-abbado-21-23": "Mozart, W.A. : Piano Concertos Nos.21 & 23",
}


@pytest.mark.parametrize("case_id", sorted(k for k in CASES if k.startswith("mozart")))
def test_r4_a_classical_album_is_found_under_its_performers_only_where_apple_sells_it(case_id, apple, tmp_path):
    res = lookup(case_id, tmp_path)
    if case_id in MOZART_SOLD:
        assert res["ok"] and res["collection"]["name"] == MOZART_SOLD[case_id]
        assert res["found_by"] == "name search"
        assert res["collection"]["artist"] != "Mozart" and len(res["tracks"]) == 6 and res["missing"] == []
    else:
        assert not res["ok"]


def test_r4_the_performers_come_from_the_folders_name_the_album_name_and_the_conductor_tag():
    local = [{"file": "a.mp3", "n": 1, "title": "t", "artist": "Mozart", "duration": 1.0, "conductor": ""}]
    assert albumask.performers("Mozart- Piano Concerto 18 & 24, Serkin, Abbado, DG", "Piano Concerto", local) == [
        "Serkin",
        "Abbado",
    ]
    assert albumask.performers("x", "Piano Concerto No.18 (Serkin, Abbado)", local) == ["Serkin", "Abbado"]
    local[0]["conductor"] = "Claudio Abbado"
    assert albumask.performers("Artist - Album (Deluxe, 2024)", "Album", local) == ["Claudio Abbado"]
    assert albumask.performers("Artist - Album, Remastered, 2024", "Album", local) == ["Claudio Abbado"]


def test_r4_what_an_import_takes_from_a_match_under_other_artists_is_titles_not_artists(apple, tmp_path):
    res = lookup("mozart-serkin-abbado-18-24", tmp_path)
    local = case_tracks(CASES["mozart-serkin-abbado-18-24"])
    by_n = {t["n"]: t for t in local}
    titles = {n: t["title"] for n, t in res["tracks"].items() if t["title"] != by_n[n]["title"]}
    assert titles  # Apple's own titles would replace the files' (apply_titles), which the report lists
    # no artist or album artist is in what the import takes: the cleaner options carry titles, marks and the genre only
    assert "artist" not in res["tracks"][1] and set(albumcheck.FOUND_BY) >= {"name search"}


# ---- R5: soundtracks and Various Artists ----------------------------------------------------------------------------


def test_r5_a_soundtracks_label_is_read_past_as_an_edition_is():
    for name in (
        "Deadpool & Wolverine (Original Soundtrack)",
        "Deadpool & Wolverine (Original Motion Picture Soundtrack)",
        "Deadpool & Wolverine (Music from the Motion Picture)",
        "Deadpool & Wolverine [OST]",
        "Deadpool & Wolverine OST",
        "Deadpool & Wolverine Original Soundtrack",
    ):
        assert catalog.match_key(name) == "deadpool wolverine", name
    assert catalog.match_key("Soundtrack") == "soundtrack"


def test_r5_songs_by_many_artists_are_told_from_an_artists_own_album():
    assert catalog.many_artists(ask_for(CASES["deadpool-wolverine-soundtrack"])["queries"])
    assert not catalog.many_artists(ask_for(CASES["tori-amos-embers-edition"])["queries"])
    assert not catalog.many_artists(ask_for(CASES["folder-and-tags-disagree"])["queries"])


def test_r5_apples_us_store_sells_the_score_not_this_soundtrack_so_nothing_matches(apple, tmp_path):
    raw = json.loads((Path(__file__).parent / "fixtures" / "matching" / "apple.json").read_text(encoding="utf-8"))
    names = {c["collectionName"] for c in raw["collections"].values() if "Deadpool" in str(c.get("collectionName"))}
    assert "Deadpool & Wolverine (Original Score)" in names
    assert not any("Soundtrack" in n for n in names if n.startswith("Deadpool & Wolverine"))
    res = lookup("deadpool-wolverine-soundtrack", tmp_path)
    assert not res["ok"]
    assert any("Various+Artists" in u for u in apple.urls)  # asked as Various Artists too


# ---- a lookup with no songs ----------------------------------------------------------------------------------------


def test_an_album_apple_lists_no_songs_for_says_so(apple, tmp_path):
    res = lookup("disney-instrumentals", tmp_path)
    assert not res["ok"] and res["reason"] == "Apple lists no songs for it (Disney Instrumentals: Beauty and the Beast)"


# ---- end to end through readycheck.look_up, on silent files ---------------------------------------------------------


def write_case(root: Path, case_id: str) -> Path:
    """The case as a folder of silent MP3s with the case's tags (a song with no tag at all gets no frames)."""
    case = CASES[case_id]
    folder = root / case["folder"]
    for s in case["songs"]:
        tagged = any(s[k] for k in ("title", "artist", "album", "album_artist", "track"))
        frames = (
            song_frames(
                s["title"], s["artist"], s["album"], s["album_artist"], number(s["track"]) or 1, s["genre"] or None
            )
            if tagged
            else ()
        )
        if tagged:
            from mutagen.id3 import TCOM, TPOS

            frames = [f for f in frames if f.FrameID != "TRCK"] + [_trck(s["track"])]
            if s["disc"]:
                frames.append(TPOS(encoding=3, text=s["disc"]))
            if s["composer"]:
                frames.append(TCOM(encoding=3, text=s["composer"]))
        make_track(folder, s["file"], frames)
    return folder


def number(text: object) -> int | None:
    m = re.match(r"\d+", str(text or ""))
    return int(m.group()) if m else None


def _trck(text: str):
    from mutagen.id3 import TRCK

    return TRCK(encoding=3, text=text)


@pytest.fixture
def real_lengths(monkeypatch):
    """The silent files are 1.5 s long: local_tracks reports the recorded length of each song of a case instead."""
    real = albumcheck.local_tracks
    seconds = {s["file"]: s["seconds"] for c in CASES.values() for s in c["songs"]}

    def local_tracks(folder, *a, **k):
        out = real(folder, *a, **k)
        for t in out:
            t["duration"] = seconds.get(Path(t["file"]).name, t["duration"])
        return out

    monkeypatch.setattr(albumcheck, "local_tracks", local_tracks)


def test_r3_an_album_with_no_tags_is_looked_up_from_its_folder(apple, real_lengths, tmp_path):
    folder = write_case(tmp_path, "eminem-slim-shady-untagged")
    ans = readycheck.look_up(folder)
    assert ans["state"] == readycheck.FOUND and ans["name"] in STANDARD_OR_EXPANDED
    assert "folder_artist" not in ans


def test_a_folder_with_no_tags_and_no_artist_in_its_name_is_still_no_tags(apple, tmp_path):
    folder = tmp_path / "Some Folder"
    make_track(folder, "01 a.mp3")
    ans = readycheck.look_up(folder)
    assert ans["state"] == readycheck.NO_TAGS and apple.count == 0


def test_r2_end_to_end_the_embers_edition_matches_34_of_34(apple, real_lengths, tmp_path):
    folder = write_case(tmp_path, "tori-amos-embers-edition")
    ans = readycheck.look_up(folder)
    assert ans["state"] == readycheck.FOUND and ans["name"] == "In Times Of Dragons (Embers Edition)"


def test_r7_a_folder_named_for_another_act_is_recorded(apple, real_lengths, tmp_path):
    folder = write_case(tmp_path, "folder-and-tags-disagree")
    ans = readycheck.look_up(folder)
    assert ans["state"] == readycheck.FOUND and ans["name"] == "Helden X Hymnen"
    assert (ans["folder_artist"], ans["songs_artist"]) == ("Lana Del Rey", "dArtagnan")


@pytest.mark.parametrize("case_id", sorted(set(CASES) - {"folder-and-tags-disagree"}))
def test_r7_no_other_case_disagrees(case_id):
    case = CASES[case_id]
    first = case["songs"][0]
    got = albumask.folder_disagrees(case["folder"], first["album_artist"] or first["artist"], case_tracks(case))
    assert got is None, (case_id, got)


@pytest.mark.parametrize(
    ("folder", "album_artist", "songs", "disagrees"),
    [
        ("Tom & Jerry - Hits", "Tom", ["Tom", "Tom"], False),
        ("Tom x Jerry - Hits", "Jerry", ["Jerry", "Jerry"], False),
        ("Jerry feat. Tom - Hits", "Tom", ["Tom"], False),
        ("Beyoncé - Hits", "Beyonce", ["Beyonce"], False),
        ("BEYONCE - Hits", "Beyoncé", ["Beyoncé"], False),
        ("VA - Hits", "Someone", ["Someone"], False),
        ("Hits (2024)", "Someone", ["Someone"], False),
        ("Lana - Hits", "", ["Other", "Other", "Lana"], True),
    ],
)
def test_r7_the_folders_artist_is_compared_apart_from_case_accents_and_splits(folder, album_artist, songs, disagrees):
    local = [{"file": f"{i}.mp3", "n": i, "title": "t", "artist": a, "duration": 1.0} for i, a in enumerate(songs, 1)]
    assert bool(albumask.folder_disagrees(folder, album_artist, local)) is disagrees


def test_r7_the_ready_row_says_so_in_amber_and_still_offers_the_album(tmp_path):
    albums = [
        {
            "path": str(tmp_path / "Lana Del Rey - Norman Fucking Rockwell! (2026)"),
            "name": "Lana Del Rey - Norman Fucking Rockwell! (2026)",
            "songs": 16,
            "changed": 1.0,
            "album": "Helden X Hymnen",
            "album_artist": "dArtagnan",
            "apple": "found",
            "apple_name": "Helden X Hymnen",
            "folder_artist": "Lana Del Rey",
            "songs_artist": "dArtagnan",
        },
        {
            "path": str(tmp_path / "ok"),
            "name": "ok",
            "songs": 2,
            "changed": 1.0,
            "album": "Ok",
            "album_artist": "x",
            "apple": "found",
        },
    ]
    rows = [r for r in ready_rows._new_rows({"albums": albums, "apple": {}}) if r["state"] == "new"]
    assert rows[0]["tone"] == "amber"
    assert rows[0]["detail"]["warn"] == "The folder says Lana Del Rey; its songs are dArtagnan's"
    assert rows[1]["tone"] == "" and "warn" not in rows[1]["detail"]


def test_r7_the_answer_is_kept_and_marked_on_the_album(tmp_path):
    asked = []

    def lookup_(folder: Path) -> readycheck.Answer:
        asked.append(folder)
        return {"state": readycheck.FOUND, "name": "X", "folder_artist": "Lana Del Rey", "songs_artist": "dArtagnan"}

    config.RULES.write_text(json.dumps({}), encoding="utf-8")
    rc = readycheck.ReadyCheck(tmp_path / "rc.json", lookup=lookup_)
    album = {"path": str(tmp_path / "a"), "name": "a", "songs": 1, "changed": 1.0, "album": "x", "album_artist": "y"}
    rc.mark([album])
    assert rc.settle()
    again: dict[str, Any] = {**album}
    rc.mark([again])
    assert again["folder_artist"] == "Lana Del Rey" and again["songs_artist"] == "dArtagnan"
    plain = {**album, "path": str(tmp_path / "b")}
    rc.mark([plain])
    assert plain["folder_artist"] == ""


def test_the_ready_check_version_was_raised_so_kept_answers_are_asked_again():
    assert readycheck.VERSION >= 4


def test_a_box_set_of_more_than_fifty_songs_matches_past_fifty(apple, tmp_path):
    """Apple lists at most 50 songs of an album unless the lookup says a limit (14 Dec 2026: a 111-song box)."""
    n = 111
    apple.collections[900] = {
        "wrapperType": "collection", "collectionId": 900, "collectionName": "Big Box", "artistName": "Boxer",
        "artistId": 77, "trackCount": n, "collectionExplicitness": "notExplicit", "releaseDate": "2020-01-01T00:00:00Z",
    }  # fmt: skip
    ids = []
    for i in range(1, n + 1):
        apple.tracks[9000 + i] = {
            "wrapperType": "track", "kind": "song", "trackId": 9000 + i, "collectionId": 900, "trackNumber": i,
            "trackName": f"Song number {i} of the box", "artistName": "Boxer", "trackTimeMillis": 180000 + i * 1000,
            "trackExplicitness": "notExplicit", "discNumber": 1,
        }  # fmt: skip
        ids.append(9000 + i)
    apple.songs[900] = ids
    local = [
        {"n": i, "title": f"Song number {i} of the box", "artist": "Boxer", "duration": 180.0 + i}
        for i in range(1, n + 1)
    ]
    res = catalog.lookup_album("Boxer", "Big Box", local, tmp_path)
    assert res["ok"] and len(res["tracks"]) == n and res["collection"]["songs"] == n
    assert any("entity=song" in u and "limit=200" in u for u in apple.urls)
