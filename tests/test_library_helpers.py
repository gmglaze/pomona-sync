"""library.py helpers that need no device database: Apple-epoch dates, duplicate copies inside an album, the
snapshot file, cover thumbnails, and the cover fetcher's cache, pause and retry logic with a stand-in for the
iPod's file service (AFC)."""

import asyncio
import io

import pytest

from conftest import jpeg
from pomona import config, library

# ---- dates -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mac, iso",
    [
        (None, None),
        (0, None),
        (86400, "2001-01-02T00:00:00Z"),
        ("86400.7", "2001-01-02T00:00:00Z"),
        (815_000_000, "2026-10-29T20:53:20Z"),
        ("not a number", None),
        (1e20, None),
    ],
)
def test_iso_from_apple_seconds(mac, iso):
    assert library._iso(mac) == iso


# ---- duplicate copies ------------------------------------------------------------------------------------------


def song(i, title="Song", artist="Example Artist", size=1000, ms=200000, plays=0, added="2026-01-01T00:00:00Z"):
    return {"id": str(i), "title": title, "artist": artist, "size": size, "ms": ms, "plays": plays, "added": added}


def test_the_copy_with_most_plays_stays():
    assert library._dupes([song(1, plays=2), song(2, plays=9), song(3, plays=0)]) == ["1", "3"]


def test_equal_plays_keep_the_oldest():
    ts = [song(1, added="2026-03-01T00:00:00Z"), song(2, added="2025-01-01T00:00:00Z"), song(3, added=None)]
    assert library._dupes(ts) == ["2", "1"]  # no date sorts first and stays


@pytest.mark.parametrize(
    "other, dupe",
    [
        (dict(), True),
        (dict(title="song"), True),  # title keys ignore case
        (dict(title="Song (feat. Guest)"), True),  # and the credit
        (dict(ms=201500), True),
        (dict(ms=201501), False),  # within 1.5 s
        (dict(size=1001), False),
        (dict(artist="Somebody Else"), False),
        (dict(title="Other Song"), False),
    ],
)
def test_what_counts_as_a_second_copy(other, dupe):
    assert library._dupes([song(1, plays=5), song(2, **other)]) == (["2"] if dupe else [])


def test_no_duplicates_in_an_ordinary_album():
    assert library._dupes([song(1, "One"), song(2, "Two"), song(3, "Three")]) == []


# ---- the snapshot file -----------------------------------------------------------------------------------------


def test_snapshot_round_trip_without_temp_files():
    assert library.load_snapshot() is None
    snap = {
        "taken": "2026-11-28T10:00:00",
        "songs": [{"id": "1", "title": "Ünïcode Song"}],
        "albums": [],
        "stats": {"songs": 1},
    }
    library.save_snapshot(snap)
    assert library.load_snapshot() == snap
    library.save_snapshot({**snap, "taken": "later"})
    assert library.load_snapshot()["taken"] == "later" and [p.name for p in config.SNAP.iterdir()] == ["library.json"]


# ---- thumbnails ------------------------------------------------------------------------------------------------


def test_thumbnails_fit_in_360_pixels():
    from PIL import Image

    small = library._thumb(jpeg((1200, 800)))
    assert Image.open(io.BytesIO(small)).size == (360, 240)
    assert Image.open(io.BytesIO(library._thumb(jpeg((100, 100))))).size == (100, 100)


def test_a_picture_that_wont_decode_is_kept_as_it_is():
    assert library._thumb(b"not an image") == b"not an image"


# ---- the cover fetcher -----------------------------------------------------------------------------------------


class FakeAfc:
    """The two AFC calls the fetcher makes, over an in-memory file tree. fail: how many reads raise first."""

    def __init__(self, files, fail=0, delay=0.0):
        self.files, self.fail, self.delay, self.reads = files, fail, delay, []

    async def exists(self, p):
        if self.delay:
            await asyncio.sleep(self.delay)
        return p in self.files

    async def get_file_contents(self, p):
        self.reads.append(p)
        if self.fail:
            self.fail -= 1
            raise ConnectionError("cable pulled")
        return self.files[p]


@pytest.fixture
def fetcher():
    """An ArtFetcher whose loop thread is shut down cleanly afterwards: pending fetches cancelled, loop closed."""
    import time

    f = library.ArtFetcher()
    yield f

    async def cancel_pending():
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run_coroutine_threadsafe(cancel_pending(), f.loop).result(5)
    f.loop.call_soon_threadsafe(f.loop.stop)
    for _ in range(200):
        if not f.loop.is_running():
            break
        time.sleep(0.01)
    f.loop.close()


def originals(base_index, rel, data):
    return {f"{library.ART_BASES[base_index]}/{rel}": data}


def test_a_cover_is_read_once_then_served_from_the_cache(fetcher):
    afc = FakeAfc(originals(1, "ab/cd.jpg", jpeg((900, 900))))
    fetcher.afc = afc
    p = fetcher.get("123", "ab/cd.jpg")
    assert p == config.ART / "123.jpg" and p.exists() and fetcher.base == library.ART_BASES[1]
    assert fetcher.cached("123") == p and fetcher.get("123", "ab/cd.jpg") == p
    assert afc.reads == [f"{library.ART_BASES[1]}/ab/cd.jpg"]


def test_the_base_that_worked_is_tried_first(fetcher):
    afc = FakeAfc({**originals(1, "a.jpg", jpeg((50, 50))), **originals(1, "b.jpg", jpeg((50, 50)))})
    fetcher.afc = afc
    fetcher.get("1", "a.jpg")
    fetcher.get("2", "b.jpg")
    assert fetcher.base == library.ART_BASES[1] and len(afc.reads) == 2


def test_a_cover_not_on_the_ipod_is_remembered_as_missing(fetcher):
    fetcher.afc = FakeAfc({})
    assert fetcher.get("404", "zz/none.jpg") is None and "404" in fetcher.missing
    fetcher.afc = FakeAfc(originals(0, "zz/none.jpg", jpeg((50, 50))))
    assert fetcher.get("404", "zz/none.jpg") is None  # not asked again


def test_nothing_is_fetched_while_paused_or_without_a_path(fetcher):
    fetcher.afc = afc = FakeAfc(originals(0, "a.jpg", jpeg((50, 50))))
    fetcher.paused.set()
    assert fetcher.get("1", "a.jpg") is None
    fetcher.paused.clear()
    assert fetcher.get("1", "") is None and afc.reads == []


def test_a_dropped_connection_is_reopened_once(fetcher):
    fetcher.afc = FakeAfc(originals(0, "a.jpg", jpeg((50, 50))), fail=1)
    fresh = FakeAfc(originals(0, "a.jpg", jpeg((50, 50))))

    async def reconnect():
        fetcher.afc = fresh

    fetcher._connect = reconnect
    assert fetcher.get("7", "a.jpg") == config.ART / "7.jpg" and fresh.reads == [f"{library.ART_BASES[0]}/a.jpg"]


def test_no_ipod_means_no_cover(fetcher):
    tries = []

    async def no_device():
        tries.append(1)
        raise RuntimeError("no single USB iPod")

    fetcher._connect = no_device
    assert fetcher.get("8", "a.jpg") is None and len(tries) == 2 and "8" not in fetcher.missing


def test_a_slow_ipod_times_out(fetcher):
    fetcher.afc = FakeAfc(originals(0, "a.jpg", jpeg((50, 50))), delay=0.5)
    assert fetcher.get("9", "a.jpg", timeout=0.05) is None


def test_reset_drops_the_connection(fetcher):
    fetcher.afc = object()
    fetcher.reset()
    assert fetcher.afc is None


@pytest.mark.parametrize(
    "token, name", [("123", "123.jpg"), ("../../evil", "evil.jpg"), ("a b:c", "abc.jpg"), ("x_y-z", "x_y-z.jpg")]
)
def test_cache_file_names_are_sanitised(token, name):
    (config.ART / name).write_bytes(b"x")
    assert library.ArtFetcher.cached(None, token) == config.ART / name
