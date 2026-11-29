"""The simulator itself (tests/sim): built from the real schema, read by Pomona's own readers, as strict as an iPod
about signatures, and honest about what it doesn't know. If these fail, the device job tests prove nothing."""

import random
import re
import sqlite3

import pytest

import sim
from pomona.core import atcsync, grappa, plan
from sim.medialib import SCHEMA, OpError, schema_sql


def test_the_schema_fixture_is_ddl_only():
    """The export from a real iPod must carry no rows (no library contents in a public repo)."""
    text = SCHEMA.read_text(encoding="utf-8")
    lines = [x for x in text.splitlines() if x.strip() and not x.startswith("--")]
    assert all(
        re.match(r"(CREATE (TABLE|VIRTUAL TABLE|INDEX|UNIQUE INDEX|TRIGGER)|PRAGMA user_version) ", x) for x in lines
    )
    c = sqlite3.connect(":memory:")
    try:
        c.executescript(schema_sql())
        tables = [n for (n,) in c.execute("select name from sqlite_master where type='table'")]
        assert all(c.execute(f'select count(*) from "{n}"').fetchone() == (0,) for n in tables)
    finally:
        c.close()


def test_the_database_has_the_exported_schema(tmp_path):
    dev = sim.build_device(tmp_path)
    names = dict(dev.query("select name, type from sqlite_master where name not like 'sqlite_%'"))
    want = set(re.findall(r'CREATE (?:VIRTUAL )?TABLE "?(\w+)"?', schema_sql()))
    assert want <= set(names) and len([n for n, t in names.items() if t == "table"]) == len(want) == 42
    assert len([t for t in names.values() if t == "trigger"]) == 5
    assert len([t for t in names.values() if t == "index"]) == 53
    assert dev.query("pragma user_version") == [(1950040,)]


def test_the_database_is_in_wal_mode_with_its_changes_in_the_wal(tmp_path):
    dev = sim.build_device(tmp_path, albums=[{"tracks": ["First Song", "Second Song"]}])
    files = dev.database_files()
    assert files["-wal"] and files["-shm"] == b""
    only_main = tmp_path / "main_only.sqlitedb"
    only_main.write_bytes(files[""])
    c = sqlite3.connect(str(only_main))
    try:
        assert c.execute("select count(*) from item").fetchone() == (0,)  # a copy without the WAL misses the songs
    finally:
        c.close()
    assert len(dev.tracks()) == 2
    merged = sim.build_device(tmp_path / "merged", albums=[{"tracks": ["First Song"]}], wal=False)
    assert merged.database_files()["-wal"] == b"" and len(merged.tracks()) == 1


@pytest.mark.parametrize("compressed", [True, False])
def test_pomonas_readers_accept_the_device_files(tmp_path, compressed):
    dev = sim.build_device(tmp_path, anchor=812, itunes_anchor=811, compressed_cdb=compressed)
    cdb = atcsync.itunescdb_info(dev.tree.read("iTunes_Control/iTunes/iTunesCDB"))
    assert (
        cdb["anchors"] == {"Media": 811, "Ringtone": 0, "VoiceMemo": 1, "Book": 0}
        and cdb["library_pid"] == dev.library_pid
    )
    assert atcsync.library_id_from_prefs(dev.tree.read("iTunes_Control/iTunes/iTunesPrefs")) == dev.library_id
    d = tmp_path / "copy"
    d.mkdir()
    for n, b in dev.database_files().items():
        (d / f"MediaLibrary.sqlitedb{n}").write_bytes(b)
    db = plan.read_db(d)
    assert db["anchor"] == "812" == dev.db_anchor() and db["db_pid"] == dev.db_pid and db["items"] == 0


def test_the_device_side_signature_matches_pomonas_signing():
    rng = random.Random(3)
    for _ in range(5):
        g = sim.atc.Grappa(rng)
        assert len(g.blob) == 83
        op = rng.randbytes(rng.randrange(1, 3000))
        assert grappa.FixedHostSession(g.blob).sign(op) == g.expected(op)


def test_an_op_file_signed_wrongly_is_refused(sim_ipod, tmp_path, monkeypatch):
    import json

    from pomona import config, jobs

    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )
    real = grappa.FixedHostSession.sign
    monkeypatch.setattr(grappa.FixedHostSession, "sign", lambda self, op: real(self, op + b"x"))
    src = sim.album_folder(tmp_path / "Album One", ["First Song"])
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(src)}))
    assert j.state == "failed" and "signature" in j.error
    assert sim_ipod.sessions[-1].signature_ok is False and sim_ipod.tracks() == []


def _op(dev, *ops):
    return [
        {"operation": "update_db_info", "pid": dev.db_pid, "db_info": {"primary_container_pid": dev.container_pid}},
        *ops,
    ]


def test_the_device_records_what_it_doesnt_know_and_refuses_what_it_cant_do(tmp_path):
    dev = sim.build_device(tmp_path)
    t = dev.add_album(tracks=["First Song"])[0]
    assert (
        dev.apply(
            _op(dev, {"operation": "update_track", "pid": t["sync_id"], "item": {"title": "New Title", "mood": "calm"}})
        )
        == []
    )
    assert dev.track(t["sync_id"])["title"] == "New Title" and dev.ignored == ["update_track: mood"]
    dev.apply(_op(dev, {"operation": "delete_track", "pid": 12345}))
    assert dev.problems == ["delete_track: no track with sync id 12345"]
    for bad in (
        [{"operation": "insert_track", "pid": 1, "item": {}}],  # no update_db_info first
        _op(dev, {"operation": "move_track", "pid": t["sync_id"]}),
        _op(dev, {"operation": "insert_track", "pid": t["sync_id"], "item": {"title": "x"}}),
    ):
        with pytest.raises(OpError):
            dev.apply(bad)
    wrong_db = [{"operation": "update_db_info", "pid": dev.db_pid + 1, "db_info": {}}]
    with pytest.raises(OpError):
        dev.apply(wrong_db)
    assert [x["title"] for x in dev.tracks()] == ["New Title"]  # a refused session changes nothing


def test_track_artists_are_filed_case_blind_like_the_ipod(tmp_path):
    dev = sim.build_device(tmp_path)
    dev.add_album(album_artist="Nova Mckay", tracks=["First Song"])
    t = dev.add_album(album="Album Two", album_artist="Nova McKay", tracks=["Second Song"])[0]
    assert dev.track(t["sync_id"])["artist"] == "Nova Mckay"
    assert dev.query("select count(*) from album_artist") == [(1,)] and dev.query("select count(*) from album") == [
        (2,)
    ]


def test_a_session_stages_a_signed_op_file_that_the_device_consumes(sim_ipod, tmp_path):
    import asyncio

    from pomona.core import ipodsession

    t = sim_ipod.add_album(tracks=["First Song"])[0]

    async def session():
        async with ipodsession.Ipod(tmp_path / "backup", log=lambda m: None) as ip:
            return await ip.run(
                [plan.db_info_op(ip.db), {"operation": "update_track", "pid": t["sync_id"], "item": {"bpm": 128}}], {}
            )

    assert asyncio.run(session()) == {"uploaded": [], "art": [], "refused": [], "manifest": None}
    s = sim_ipod.sessions[-1]
    assert s.signature_ok and s.revision == int(sim_ipod.anchor) + 1 and s.ops[1]["item"] == {"bpm": 128}
    staged = [p for op, p in sim_ipod.tree.host_writes()]
    assert staged == [
        "iTunes_Control/Sync/Media/Sync_00000000.plist",
        "iTunes_Control/Sync/Media/Sync_00000000.plist.cig",
    ]
    assert sim_ipod.track(t["sync_id"])["bpm"] == 128 and sim_ipod.staging() == []
    assert (
        s.commands()
        == [
            "Ping",
            "Ping",
            "SyncAllowed",
            "Pong",
            "RequestingSync",
            "ReadyForSync",
            "FinishedSyncingMetadata",
            "SyncFinished",
        ]
        and s.pongs == 1
    )


def test_the_afc_service_behaves_like_the_ipods(tmp_path):
    import asyncio

    dev = sim.build_device(tmp_path)

    async def go():
        async with dev.afc_service() as afc:
            with pytest.raises(FileNotFoundError):
                await afc.set_file_contents("Airlock/Media/Artwork/1", b"x")  # its folder doesn't exist yet
            await afc.makedirs("Airlock/Media/Artwork")
            await afc.set_file_contents("Airlock/Media/Artwork/1", b"cover")
            assert await afc.listdir("Airlock/Media") == ["Artwork"] and await afc.isdir("Airlock/Media/Artwork")
            st = await afc.stat("Airlock/Media/Artwork/1")
            assert st["st_size"] == 5 and st["st_ifmt"] == "S_IFREG"
            await afc.rename("Airlock/Media/Artwork/1", "Airlock/Media/2")
            assert await afc.get_file_contents("Airlock/Media/2") == b"cover"
            assert await afc.rm("Airlock/Media") == [] and not await afc.exists("Airlock/Media/2")
            assert await afc.rm("Airlock/Media", force=True) == ["Airlock/Media"]
            with pytest.raises(FileNotFoundError):
                await afc.get_file_contents("nowhere")
            info = await afc.get_device_info()
            assert int(info["FSTotalBytes"]) > int(info["FSFreeBytes"]) > 0
        with pytest.raises(ConnectionError):
            await afc.exists("Airlock")  # closed
        return afc

    asyncio.run(go())
    assert dev.afc_opened == dev.afc_closed == 1
    assert ("rename", "Airlock/Media/Artwork/1") in dev.tree.host_writes()
