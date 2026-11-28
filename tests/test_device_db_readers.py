"""Pomona's readers of the iPod's database (pomona/core/plan.py, syncplan.py), on databases the simulated iPod
built and changed itself: what plan.read_db, find_items, broken_artwork, check_album and syncplan.ipod_album see."""

import sim
from pomona import syncplan
from pomona.core import plan


def _copy(dev, d):
    d.mkdir(parents=True, exist_ok=True)
    for n, b in dev.database_files().items():
        (d / f"MediaLibrary.sqlitedb{n}").write_bytes(b)
    return d


def _ops(dev, *ops):
    return [
        {"operation": "update_db_info", "pid": dev.db_pid, "db_info": {"primary_container_pid": dev.container_pid}},
        *ops,
    ]


def test_the_readers_on_a_device_database(tmp_path):
    dev = sim.build_device(tmp_path)
    one = dev.add_album(tracks=["First Song", "Second Song"], year=2021)
    dev.add_album(
        album="Album Two",
        album_artist="Another Artist",
        cover=None,
        tracks=["Bare Song", {"title": "Bought Song", "sync_id": 0}],
    )
    # a new cover id whose image never arrived (the session ended before the cover was sent)
    assert dev.apply(
        _ops(dev, {"operation": "update_track", "pid": one[1]["sync_id"], "item": {"artwork_cache_id": 1_000_555}})
    ) == [(one[1]["sync_id"], 2)]
    d = _copy(dev, tmp_path / "db")
    db = plan.read_db(d)
    assert db["items"] == 4 and db["anchor"] == dev.anchor and len(db["albums"]) == 2
    assert {t["path"].lower() for t in dev.tracks()} == db["locations"] and 1_000_555 in db["art_tokens"]
    assert {t["sync_id"] for t in dev.tracks() if t["sync_id"]} <= db["taken"]
    broken = {b["title"]: (b["token"], b["token_has_image"]) for b in plan.broken_artwork(d)}
    assert broken == {"Second Song": ("1000555", False), "Bare Song": (None, False)}  # the bought song isn't the host's
    chk = plan.check_album(d, "Album One")
    assert (chk["tracks"], chk["albums"], chk["album_artists"]) == (2, 1, ["Example Artist"])
    assert [r["title"] for r in plan.tracks_of_albums(d, "Album%")] == [
        "First Song",
        "Second Song",
        "Bare Song",
        "Bought Song",
    ]
    rows = syncplan.ipod_album(d, "album one", "example artist")  # found without case
    assert [(r["title"], r["year"], r["genre"], r["bit_rate"]) for r in rows] == [
        ("First Song", 2021, "Pop", 64),
        ("Second Song", 2021, "Pop", 64),
    ]
    items = {t["title"]: t for t in plan.find_items(d)}
    assert items["First Song"]["art_token"] and not items["Second Song"]["art_token"]


def test_a_deleted_track_leaves_an_empty_album_record(tmp_path):
    from pomona import library

    dev = sim.build_device(tmp_path)
    t = dev.add_album(tracks=["Only Song"])[0]
    dev.apply(_ops(dev, {"operation": "delete_track", "pid": t["sync_id"]}))
    assert dev.tracks() == [] and not dev.tree.exists(t["path"])
    snap = library.build_snapshot(_copy(dev, tmp_path / "db"))
    assert snap["stats"]["songs"] == 0 and snap["stats"]["empty_album_records"] == 1
