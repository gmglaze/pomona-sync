"""Findings from bandit (the security lint in CI) that were fixed in the code rather than skipped.
Each test pins the behaviour the fix must keep, or the one it adds. Names are made up."""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from pomona.core import catalog

ART_HTTPS = "https://is1-ssl.mzstatic.com/image/thumb/Music/ab/cd/source/100x100bb.jpg"


def fake_catalogue(art_url):
    """Stand-in for catalog.get_json: one album by Example Artist with two songs, its cover at art_url."""
    album = {
        "wrapperType": "collection",
        "collectionId": 101,
        "artistId": 7,
        "artistName": "Example Artist",
        "collectionName": "Album One",
        "trackCount": 2,
        "artworkUrl100": art_url,
    }
    songs = [
        {
            "wrapperType": "track",
            "kind": "song",
            "artistName": "Example Artist",
            "collectionName": "Album One",
            "trackNumber": n,
            "trackName": t,
            "trackTimeMillis": 1500,
            "trackExplicitness": "notExplicit",
            "artworkUrl100": art_url,
        }
        for n, t in ((1, "First Song"), (2, "Second Song"))
    ]

    def get_json(url, cache_dir, *a, **k):
        q = parse_qs(urlparse(url).query)
        if q.get("entity") == ["song"] and "id" in q:
            return {"results": songs}
        if q.get("entity") == ["song"]:
            return {"results": [s for s in songs if s["trackName"].lower() in q["term"][0].lower()]}
        if "id" in q:
            return {"results": []}  # the artist's own album list
        return {"results": [album]}

    return get_json


LOCAL = [
    {"n": 1, "title": "First Song", "artist": "Example Artist", "duration": 1.5},
    {"n": 2, "title": "Second Song", "artist": "Example Artist", "duration": 1.5},
]


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/win.ini",
        "ftp://example.invalid/100x100bb.jpg",
        "http://example.invalid/100x100bb.jpg",
        "data:image/jpeg;base64,AAAA",
    ],
)
def test_a_cover_url_that_is_not_https_is_never_offered(monkeypatch, tmp_path, url):
    # bandit B310: the cover URL comes from Apple's answer (or the cache folder) and is later opened with urlopen,
    # which would just as happily read a local file. Only https covers are offered.
    monkeypatch.setattr(catalog, "get_json", fake_catalogue(url))
    album = catalog.lookup_album("Example Artist", "Album One", LOCAL, tmp_path)
    assert album["ok"] and album["collection"]["artwork600"] is None
    tracks = catalog.lookup_tracks(LOCAL, tmp_path)
    assert tracks["ok"] and all(t["artwork600"] is None for t in tracks["tracks"].values())


def test_an_https_cover_still_gets_the_600_pixel_url(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog, "get_json", fake_catalogue(ART_HTTPS))
    want = ART_HTTPS.replace("100x100bb", "600x600bb")
    assert catalog.lookup_album("Example Artist", "Album One", LOCAL, tmp_path)["collection"]["artwork600"] == want
    assert {t["artwork600"] for t in catalog.lookup_tracks(LOCAL, tmp_path)["tracks"].values()} == {want}


def test_a_catalogue_answer_cached_before_the_hash_change_is_still_found(tmp_path):
    # bandit B324: the cache file name is a SHA-1 of the URL. Marking it usedforsecurity=False must not change the
    # name, or every cached answer would be fetched again.
    import hashlib

    url = f"{catalog.API}/search?term=Example+Artist+Album+One"
    (tmp_path / (hashlib.sha1(url.encode()).hexdigest()[:20] + ".json")).write_text(json.dumps({"results": ["cached"]}))
    assert catalog.get_json(url, tmp_path) == {"results": ["cached"]}  # no network: conftest refuses it


def test_a_lyrics_answer_cached_before_the_hash_change_is_still_found(tmp_path):
    import hashlib

    from pomona.plugins.explicit_content import lyricscheck

    key = hashlib.sha1(b"example artist|first song|2").hexdigest()[:20]
    cached = {"found": True, "instrumental": False, "strong": 0, "mild": 0, "labels": [], "match": "cached", "v": 2}
    (tmp_path / f"lyr_{key}.json").write_text(json.dumps(cached))
    assert lyricscheck.check("Example Artist", "First Song", "Album One", 1.5, tmp_path) == cached


def test_ipod_album_reads_each_tracks_format_and_extras_from_the_database(monkeypatch, tmp_path):
    # bandit B608: these two queries built their IN (...) list into the SQL text. The ids now go in as one bound
    # parameter; ids at both ends of SQLite's 64-bit range must still match exactly.
    import sqlite3

    from pomona import syncplan
    from pomona.core import plan

    big, neg, plain, other = 2**63 - 25, -(2**62) - 3, 4242, 777
    db = sqlite3.connect(tmp_path / "MediaLibrary.sqlitedb")
    db.executescript("""
        create table item (item_pid integer primary key, genre_id integer);
        create table item_extra (item_pid integer primary key, year integer, bpm integer, content_rating integer);
        create table item_playback (item_pid integer primary key, bit_rate integer, sample_rate real);
        create table genre (genre_id integer primary key, genre text);
        insert into genre values (1, 'Example Genre');
    """)
    db.executemany("insert into item values (?, ?)", [(big, 1), (neg, None), (plain, 1), (other, 1)])
    db.executemany(
        "insert into item_extra values (?, ?, ?, ?)",
        [(big, 2026, 128, 1), (neg, 1999, 0, 0), (plain, 2001, 90, 2), (other, 1980, 60, 0)],
    )
    db.executemany(
        "insert into item_playback values (?, ?, ?)", [(big, 320, 44100.0), (neg, 128, 48000.0), (other, 96, 22050.0)]
    )
    db.commit()
    db.close()
    rows = [
        {"item_pid": p, "sync_id": n, "album": "Album One", "album_artist": "Example Artist"}
        for n, p in enumerate((big, neg, plain), 1)
    ]
    monkeypatch.setattr(plan, "find_items", lambda dbdir, album=None, album_artist=None: [dict(r) for r in rows])

    got = {r["item_pid"]: r for r in syncplan.ipod_album(tmp_path, "Album One", "Example Artist")}
    assert set(got) == {big, neg, plain}
    pick = lambda r: (r["bit_rate"], r["sample_rate"], r["genre"], r["year"], r["bpm"], r["content_rating"])  # noqa: E731
    assert pick(got[big]) == (320, 44100.0, "Example Genre", 2026, 128, 1)
    assert pick(got[neg]) == (128, 48000.0, None, 1999, 0, 0)
    assert pick(got[plain]) == (None, None, "Example Genre", 2001, 90, 2)  # no playback row: format unknown
