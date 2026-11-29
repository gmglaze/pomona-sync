"""fix_covers when no other song on the iPod has the cover: Apple's art for the album, then for the single, against
the simulated iPod. The catalogue and the cover download are stand-ins, so no network is used."""

import io
import json
import urllib.request

import pytest
from PIL import Image

from pomona import config, jobs
from pomona.core import catalog
from sim import jpeg

ALBUM_ART = "https://is1-ssl.mzstatic.com/image/thumb/album/600x600bb.jpg"
SINGLE_ART = "https://is1-ssl.mzstatic.com/image/thumb/single/600x600bb.jpg"


@pytest.fixture(autouse=True)
def apple_switched_on():
    """The catalogue switched on (as it ships): the apple fixture below stands in for it, so still no network."""
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": True}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


@pytest.fixture
def apple(monkeypatch):
    """Apple's catalogue and image server: albums and singles by name, the image bytes by URL, and what was asked."""
    shop = {"albums": {}, "singles": {}, "images": {}, "asked": []}

    def lookup_album(album_artist, album, local, cache_dir, country="us"):
        shop["asked"].append(("album", album))
        return shop["albums"].get(album, {"ok": False, "reason": "no such album"})

    def lookup_tracks(local, cache_dir, country="us"):
        shop["asked"].append(("track", local[0]["title"]))
        hit = shop["singles"].get(local[0]["title"])
        return {"ok": bool(hit), "tracks": {1: hit} if hit else {}}

    class Reply:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.data

    def urlopen(req, timeout=None):
        url = req.full_url
        shop["asked"].append(("image", url))
        if url not in shop["images"]:
            raise OSError(f"no image at {url}")
        return Reply(shop["images"][url])

    monkeypatch.setattr(catalog, "lookup_album", lookup_album)
    monkeypatch.setattr(catalog, "lookup_tracks", lookup_tracks)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return shop


def run(params):
    return jobs.Manager().run_now(jobs.Job("fix_covers", "fix_covers", params))


def size(data):
    return Image.open(io.BytesIO(data)).size


def test_a_song_with_no_cover_anywhere_gets_apples_album_cover(sim_ipod, apple):
    bare = sim_ipod.add_album(album="Album One", cover=None, tracks=["First Song", "Second Song"])
    apple["albums"]["Album One"] = {"ok": True, "collection": {"artwork600": ALBUM_ART, "name": "Album One"}}
    apple["images"][ALBUM_ART] = jpeg((600, 600), (200, 40, 40))
    j = run({})
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    assert j.result == {"fixed": 2, "found": 2, "missing": 2}
    for t in bare:
        assert sim_ipod.track(t["sync_id"])["art"] and size(sim_ipod.cover(t["sync_id"])) == (600, 600)
    assert ("image", ALBUM_ART) in apple["asked"] and not [a for a in apple["asked"] if a[0] == "track"]
    assert any("Apple's cover for 'Album One'" in line for line in j.log)


def test_without_an_album_cover_each_song_gets_its_singles_cover(sim_ipod, apple):
    bare = sim_ipod.add_album(album="Mixed Batch", cover=None, tracks=["First Song", "Second Song"])
    apple["albums"]["Mixed Batch"] = {"ok": True, "collection": {"artwork600": ALBUM_ART, "name": "Mixed Batch"}}
    # the album's image can't be fetched, so each song is looked up as a single; only the first is found
    apple["singles"]["First Song"] = {"artwork600": SINGLE_ART, "album": "First Song - Single"}
    apple["images"][SINGLE_ART] = jpeg((600, 600), (40, 40, 200))
    j = run({})
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])
    assert j.result == {"fixed": 1, "found": 1, "missing": 2}
    first, second = (sim_ipod.track(t["sync_id"]) for t in bare)
    assert first["art"] and not second["art"]
    assert [a for a in apple["asked"] if a[0] == "track"] == [("track", "First Song"), ("track", "Second Song")]
    assert any("could not fetch Apple's cover for 'Mixed Batch'" in line for line in j.log)
    assert any("Apple's cover for 'First Song - Single'" in line for line in j.log)
    assert any("Second Song: no cover found" in line for line in j.log)


def test_a_single_whose_image_cannot_be_fetched_leaves_the_song_as_it_was(sim_ipod, apple):
    bare = sim_ipod.add_album(album="Album Two", cover=None, tracks=["Only Song"])
    apple["singles"]["Only Song"] = {"artwork600": SINGLE_ART, "album": "Only Song - Single"}  # no image behind it
    sessions = len(sim_ipod.sessions)
    j = run({})
    assert j.state == "done" and j.verdict == "CHECK" and j.result == {"fixed": 0, "missing": 1}
    assert not sim_ipod.track(bare[0]["sync_id"])["art"]
    assert len(sim_ipod.sessions) == sessions  # nothing found, so no sync session was opened
    assert ("image", SINGLE_ART) in apple["asked"]


def test_nothing_to_fix_is_a_pass(sim_ipod, apple):
    sim_ipod.add_album(album="Album One", tracks=["First Song"])  # it has its cover
    j = run({})
    assert j.state == "done" and j.verdict == "PASS" and j.result == {"fixed": 0, "missing": 0}
    assert apple["asked"] == []


@pytest.mark.parametrize("switch", ["catalog", "fetch_cover"])
def test_with_apple_switched_off_fix_covers_never_asks_apple(sim_ipod, apple, switch):
    """Asked on 29 Nov: Fix covers looked covers up at Apple even with the Apple catalogue switched off. Off means no
    request to Apple at all; covers from the same song elsewhere on the iPod still count."""
    config.save_rule_switches({switch: False})
    sim_ipod.add_album(album="Album One", cover=None, tracks=["First Song"])
    apple["albums"]["Album One"] = {"ok": True, "collection": {"artwork600": ALBUM_ART, "name": "Album One"}}
    apple["images"][ALBUM_ART] = jpeg((600, 600), (200, 40, 40))
    j = run({})
    assert j.state == "done" and j.verdict == "CHECK" and j.result == {"fixed": 0, "missing": 1}
    assert apple["asked"] == [] and any("not looked up: switched off in Settings" in line for line in j.log)
