"""An upload to the iPod (AtcSession.upload, WP15): a file the job already holds in memory is sent from there, any
other is streamed from disk a piece at a time, never read whole. The iPod gets the same bytes either way."""

import asyncio

from pomona.core import atcsync


def test_a_streamed_upload_sends_the_file_in_pieces(sim_ipod, tmp_path, monkeypatch):
    local = tmp_path / "song.mp3"
    local.write_bytes(bytes(range(256)) * 50)
    monkeypatch.setattr(atcsync, "CHUNK", 1000)

    async def go():
        async with sim_ipod.afc_service() as afc:
            s = atcsync.AtcSession(
                None, afc, library_id="", anchor="", keep_anchor="", host_name="", host_version="", log=print
            )
            await afc.makedirs("Airlock/Media")
            streamed = await s.upload("Airlock/Media/1.mp3", str(local))
            held = await s.upload("Airlock/Media/2.mp3", str(tmp_path / "not read"), data=b"in memory")
            return streamed, held

    assert asyncio.run(go()) == (12800, 9)
    assert sim_ipod.tree.read("Airlock/Media/1.mp3") == local.read_bytes()
    assert sim_ipod.tree.read("Airlock/Media/2.mp3") == b"in memory"
    ops = [op for op, p in sim_ipod.tree.log if p == "Airlock/Media/1.mp3"]
    assert ops == ["fopen"] + ["fwrite"] * 13 + ["fclose"]
