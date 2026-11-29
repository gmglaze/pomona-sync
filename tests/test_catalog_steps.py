"""The album lookup's steps (WP13 split catalog.lookup_album into them), on made-up catalogue answers: which albums
count as candidates, how they are scored, which one is taken, and what is read from it. test_catalog.py checks
lookup_album end to end against recorded answers."""

from urllib.parse import parse_qs, urlparse

from pomona.core import catalog


def album(cid, name, artist="Example Artist", explicitness="explicit", tracks=2, artist_id=9, **k):
    return {
        "wrapperType": "collection",
        "collectionId": cid,
        "collectionName": name,
        "artistName": artist,
        "artistId": artist_id,
        "collectionExplicitness": explicitness,
        "trackCount": tracks,
        **k,
    }


def song(n, name, explicitness="notExplicit", ms=1500):
    return {
        "wrapperType": "track",
        "kind": "song",
        "trackNumber": n,
        "trackName": name,
        "trackExplicitness": explicitness,
        "trackTimeMillis": ms,
    }


LOCAL = [
    {"n": 1, "title": "First Song", "artist": "Example Artist", "duration": 1.5},
    {"n": 2, "title": "Second Song", "artist": "Example Artist", "duration": 1.5},
]


def test_albums_of_keeps_only_this_artists_albums():
    results = [
        album(1, "Album One"),
        album(2, "Album One", artist="Someone Else"),
        album(3, "Album One", artist="Example Artist & Friend"),
        {"wrapperType": "artist", "artistName": "Example Artist"},
    ]
    assert [c["collectionId"] for c in catalog._albums_of(results, "Example Artist")] == [1, 3]


def test_the_search_tries_the_artist_and_name_then_the_name_alone(monkeypatch):
    asked = []

    def get_json(url, cache_dir):
        term = parse_qs(urlparse(url).query)["term"][0]
        asked.append(term)
        return {"results": [album(5, "Album One")] if term == "Album One (Deluxe Edition)" else []}

    monkeypatch.setattr(catalog, "get_json", get_json)
    cands = catalog._search_albums("Example Artist", "Album One (Deluxe Edition)", "cache", "us")
    assert asked == ["Example Artist album one", "Album One (Deluxe Edition)"] and list(cands) == [5]


def test_the_artists_own_list_adds_editions_without_replacing_any(monkeypatch):
    found = album(5, "Album One", explicitness="notExplicit")
    monkeypatch.setattr(
        catalog,
        "get_json",
        lambda url, cache_dir: {"results": [album(5, "Album One", note="from the list"), album(6, "Album One")]},
    )
    cands = {5: found}
    catalog._add_artist_albums(cands, "Example Artist", "cache", "us")
    assert list(cands) == [5, 6] and cands[5] is found


def test_scores_need_alike_names_and_put_an_exact_name_then_the_track_count_first():
    cands = {
        1: album(1, "Album One (Deluxe)", tracks=2),
        2: album(2, "Album One", tracks=9),
        3: album(3, "Completely Different", tracks=2),
        4: album(4, "Album One", tracks=2),
    }
    scored = catalog._score_albums(cands, "Album One", 2)
    assert [c["collectionId"] for _, c in scored] == [4, 2, 1]


def test_on_a_tie_the_explicit_edition_comes_first():
    cands = {1: album(1, "Album One", explicitness="notExplicit"), 2: album(2, "Album One", explicitness="explicit")}
    assert [c["collectionId"] for _, c in catalog._score_albums(cands, "Album One", 2)] == [2, 1]


def _songs_by_album(table):
    def get_json(url, cache_dir):
        cid = int(parse_qs(urlparse(url).query)["id"][0])
        return {"results": [album(cid, "x"), *table[cid]]}

    return get_json


def test_the_best_album_matches_the_most_tracks_and_stops_at_a_full_match(monkeypatch):
    table = {
        1: [song(1, "First Song")],
        2: [song(1, "First Song"), song(2, "Second Song")],
        3: [song(1, "First Song"), song(2, "Second Song")],
    }
    asked = []
    get = _songs_by_album(table)
    monkeypatch.setattr(catalog, "get_json", lambda url, c: asked.append(url) or get(url, c))
    scored = [(0.9, album(1, "a")), (0.8, album(2, "b")), (0.7, album(3, "c"))]
    c, songs, m = catalog._best_album(scored, LOCAL, "cache", "us")
    assert c["collectionId"] == 2 and len(songs) == 2 and sorted(m) == [1, 2]
    assert len(asked) == 2  # the third was never asked for


def test_only_the_top_three_are_tried_and_an_equal_count_keeps_the_better_score(monkeypatch):
    table = {i: [song(1, "First Song")] for i in range(1, 5)}
    monkeypatch.setattr(catalog, "get_json", _songs_by_album(table))
    scored = [(0.9 - i / 10, album(i, "x")) for i in range(1, 5)]
    c, _songs, m = catalog._best_album(scored, LOCAL, "cache", "us")
    assert c["collectionId"] == 1 and list(m) == [1]


def test_the_result_reads_both_editions_titles_and_what_is_missing():
    c = album(
        2,
        "Album One",
        primaryGenreName="Pop",
        releaseDate="2024-03-01T00:00:00Z",
        artworkUrl100="https://example.invalid/100x100bb.jpg",
    )
    songs = [song(1, "First Song [feat. Guest]", "explicit", ms=1540), song(2, "Second Song"), song(3, "Bonus")]
    m = {1: songs[0], 2: songs[1]}
    scored = [(1.0, c), (0.9, album(7, "Album One (Clean)", explicitness="cleaned")), (0.8, album(8, "Album Two"))]
    r = catalog._album_result(c, songs, m, scored, [*LOCAL, {"n": 4, "title": "x"}])
    assert r["collection"] == {
        "id": 2,
        "name": "Album One",
        "artist": "Example Artist",
        "genre": "Pop",
        "year": "2024",
        "explicitness": "explicit",
        "songs": 3,
        "url": None,
        "artwork600": "https://example.invalid/600x600bb.jpg",
    }
    assert r["editions"] == {"explicit": True, "clean": True}  # the clean one is another album of the same name
    assert r["tracks"][1] == {
        "apple_number": 1,
        "apple_title": "First Song [feat. Guest]",
        "title": "First Song (feat. Guest)",
        "explicit": "explicit",
        "explicit_original": True,
        "duration": 1.5,
    }
    assert r["unmatched"] == [4] and r["missing"] == ["03. Bonus"]
    r = catalog._album_result(c, [*songs, song(4, "x", "cleaned")], m, scored[:1], LOCAL)
    assert r["editions"] == {"explicit": True, "clean": True}  # a cleaned song says so too
    r = catalog._album_result(c, songs, m, scored[:1], LOCAL)
    assert r["editions"] == {"explicit": True, "clean": False}


def test_pair_score_weighs_title_then_length_number_and_guest():
    from pytest import approx

    lt = {"n": 1, "title": "First Song", "duration": 1.5}
    assert catalog._pair_score(lt, set(), song(1, "First Song"), False) == approx(0.55 + 0.25 + 0.1)
    assert catalog._pair_score(lt, set(), song(1, "First Song"), True) == approx(0.55 + 0.25)  # numbers mean nothing
    assert catalog._pair_score(lt, set(), song(2, "First Song", ms=5000), False) == approx(0.55 + 0.125)
    assert catalog._pair_score(lt, set(), song(2, "First Song", ms=9000), False) == approx(0.55)
    guest = catalog._pair_score(lt, {"guest star"}, song(2, "First Song (feat. Guest Star)", ms=99000), False)
    assert guest == approx(0.55 + 0.1)
    assert catalog._pair_score(lt, set(), song(1, "Something Else Entirely", ms=99000), False) is None
    # a title only 0.7 alike needs the length too, and a track without a length never has it
    assert catalog._pair_score(lt, set(), song(5, "First Tune"), False) == approx(0.7 * 0.55 + 0.25)
    assert catalog._pair_score({**lt, "duration": None}, set(), song(5, "First Tune"), False) is None
