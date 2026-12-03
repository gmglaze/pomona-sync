"""Two small paths of the app layer: the cover file behind /api/art (the cache, the iPod fetch, the list-row thumbnail)
and the device presence that fake mode reports."""

import io

import pytest
from PIL import Image

from pomona import jobs, library, server
from pomona.devices import store
from sim import jpeg


def ART():
    """The shown iPod's covers: the demo mode's iPod here."""
    return store.dirs(store.FAKE).art


class Fetcher:
    """Stands in for library.ArtFetcher: hands out a cover read from the iPod, or None, and records the asks."""

    def __init__(self, covers=None):
        self.covers, self.asked = covers or {}, []

    def get(self, token, rel, udid):
        assert udid == store.FAKE  # the shown iPod's covers
        self.asked.append((token, rel))
        if token not in self.covers:
            return None
        f = ART() / f"{token}.jpg"
        f.write_bytes(self.covers[token])
        return f


@pytest.fixture
def app():
    a = server.App(fake=True, watch=False)
    a.jobs.snapshot = {"art_paths": {"1001": "F01/cover.jpg"}}
    a.jobs.poll_devices()  # the demo mode's iPod is connected
    return a


def side(f):
    return Image.open(io.BytesIO(f.read_bytes())).size


def test_a_cover_in_the_cache_is_served_without_asking_the_ipod(app):
    (ART() / "1001.jpg").write_bytes(jpeg((360, 360), (1, 2, 3)))
    app.fetcher = Fetcher()
    assert app.art_file("1001") == ART() / "1001.jpg" and app.fetcher.asked == []


def test_an_uncached_cover_is_read_from_the_ipod_by_its_path(app):
    app.fetcher = Fetcher({"1001": jpeg((360, 360), (1, 2, 3))})
    assert app.art_file("1001") == ART() / "1001.jpg"
    assert app.fetcher.asked == [("1001", "F01/cover.jpg")]


def test_no_cover_without_a_fetcher_a_device_or_a_cover_on_it(app):
    assert app.art_file("1001") is None  # fake mode has no fetcher
    app.fetcher = Fetcher()
    assert app.art_file("1001") is None and app.fetcher.asked == [("1001", "F01/cover.jpg")]  # the iPod has none
    app.jobs.devices = {}
    assert app.art_file("1001") is None and len(app.fetcher.asked) == 1  # unplugged: not even asked


def test_a_list_row_gets_a_small_square_thumbnail_made_once(app):
    app.fetcher = Fetcher({"1001": jpeg((600, 600), (1, 2, 3))})
    small = app.art_file("1001", size=500)  # sizes are held to 40..120
    assert small == ART() / "1001_s120.jpg" and side(small) == (120, 120)
    small.write_bytes(b"kept")
    assert app.art_file("1001", size=120).read_bytes() == b"kept"  # made once, then served from the cache
    assert app.art_file("1001", size=10) == ART() / "1001_s40.jpg"


def test_a_thumbnail_that_fails_falls_back_to_the_full_cover(app, monkeypatch):
    (ART() / "1001.jpg").write_bytes(jpeg((360, 360), (1, 2, 3)))

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(library, "_thumb", broken)
    assert app.art_file("1001", size=64) == ART() / "1001.jpg"
    assert not (ART() / "1001_s64.jpg").exists()


def test_a_token_cannot_name_a_file_outside_the_cover_cache(app):
    (ART() / "1001.jpg").write_bytes(b"x")
    assert app.art_file("../1001") == ART() / "1001.jpg"
    assert app.art_file("..\\..\\1001") == ART() / "1001.jpg"


def test_fake_mode_reports_a_connected_ipod_named_from_the_snapshot():
    m = jobs.Manager(fake_device=True)
    d = m.poll_device()
    assert d["connected"] is True and d["name"] == "Test iPod" and d["error"] is None and d["checked"]
    m.snapshot = {"device": {"DeviceName": "Example iPod"}}
    assert m.poll_device()["name"] == "Example iPod"
