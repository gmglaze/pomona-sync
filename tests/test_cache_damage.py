"""A damaged cache entry (a write cut off part-way) is a cache miss, never an error: the catalogue and the lyrics
screen look the answer up again and write the entry whole, through the crash-safe write (contract C1). Before,
a cut-off lyrics entry stopped every send and preview of that song for up to 30 days, until it expired.

The network is the tests' fake (helpers_logic.FakeHTTP) and the clocks are fake, so nothing is sent or slept."""

import json
import logging

import pytest

from helpers_logic import FakeClock, FakeHTTP, fixture_json
from pomona.core import catalog, fsutil, pacing
from pomona.plugins.explicit_content import lyricscheck


@pytest.fixture(autouse=True)
def clocks(monkeypatch):
    for module, gap in ((catalog, catalog.MIN_GAP), (lyricscheck, 1.0)):
        c = FakeClock()
        monkeypatch.setattr(module, "time", c)
        monkeypatch.setattr(module, "_spacing", pacing.Spacing(gap, clock=c.time, sleep=c.sleep))


@pytest.fixture
def writes(monkeypatch):
    """Every file the crash-safe text write writes."""
    seen, real = [], fsutil.atomic_write_text

    def spy(path, text, *a, **k):
        seen.append(path)
        return real(path, text, *a, **k)

    monkeypatch.setattr(fsutil, "atomic_write_text", spy)
    return seen


def cut_off(f):
    """What a write cut off part-way leaves: the start of the entry."""
    data = f.read_bytes()
    f.write_bytes(data[: len(data) // 2])
    with pytest.raises(ValueError):
        json.loads(f.read_text(encoding="utf-8"))


@pytest.mark.explicit_off  # no settings.json beside the cache it reads
@pytest.mark.auto_import_off
def test_a_cut_off_catalogue_entry_is_looked_up_again_and_rewritten(tmp_path, monkeypatch, caplog, writes):
    http = FakeHTTP(lambda url: {"resultCount": 1, "results": [{"n": len(http.calls)}]})
    monkeypatch.setattr(catalog.urllib.request, "urlopen", http)
    url = catalog.API + "/search?term=x"
    assert catalog.get_json(url, tmp_path) == {"resultCount": 1, "results": [{"n": 1}]}
    f = next(tmp_path.glob("*.json"))
    assert writes == [f]  # written through fsutil, so never left half-written
    cut_off(f)
    with caplog.at_level(logging.DEBUG, logger=catalog.__name__):
        assert catalog.get_json(url, tmp_path) == {"resultCount": 1, "results": [{"n": 2}]}
    assert len(http.calls) == 2 and writes == [f, f]
    assert json.loads(f.read_text(encoding="utf-8")) == {"resultCount": 1, "results": [{"n": 2}]}
    assert any("cache entry" in r.getMessage() and r.levelno == logging.DEBUG for r in caplog.records)
    assert catalog.get_json(url, tmp_path)["results"] == [{"n": 2}] and len(http.calls) == 2  # whole again: a hit


def test_a_cut_off_lyrics_entry_does_not_stop_the_check(tmp_path, monkeypatch, caplog, writes):
    http = FakeHTTP(lambda url: fixture_json("lyrics", "get_strong.json") if "/get?" in url else [])
    monkeypatch.setattr(lyricscheck.urllib.request, "urlopen", http)
    first = lyricscheck.check("Example Artist", "Loud Song", "Album One", 200, tmp_path)
    f = next(tmp_path.glob("lyr_*.json"))
    assert first["found"] and writes == [f]
    cut_off(f)
    with caplog.at_level(logging.DEBUG, logger=lyricscheck.__name__):
        again = lyricscheck.check("Example Artist", "Loud Song", "Album One", 200, tmp_path)
    assert again == first and "error" not in again
    assert len(http.calls) == 2 and writes == [f, f]
    assert json.loads(f.read_text(encoding="utf-8")) == first
    assert any("cache entry" in r.getMessage() and r.levelno == logging.DEBUG for r in caplog.records)


def test_an_entry_of_the_wrong_shape_counts_as_damaged_too(tmp_path, monkeypatch):
    http = FakeHTTP(lambda url: [])
    monkeypatch.setattr(lyricscheck.urllib.request, "urlopen", http)
    lyricscheck.check("Example Artist", "Unknown Song", "", 100, tmp_path)
    f = next(tmp_path.glob("lyr_*.json"))
    f.write_text("[]", encoding="utf-8")
    assert lyricscheck.check("Example Artist", "Unknown Song", "", 100, tmp_path)["found"] is False
    assert len(http.calls) == 4 and json.loads(f.read_text(encoding="utf-8"))["found"] is False


@pytest.mark.explicit_off  # no settings.json beside the cache it reads
@pytest.mark.auto_import_off
def test_a_catalogue_entry_of_the_wrong_shape_is_asked_again(tmp_path, monkeypatch):
    http = FakeHTTP(lambda url: {"resultCount": 0, "results": []})
    monkeypatch.setattr(catalog.urllib.request, "urlopen", http)
    url = catalog.API + "/search?term=y"
    catalog.get_json(url, tmp_path)
    f = next(tmp_path.glob("*.json"))
    f.write_text('"cut"', encoding="utf-8")  # valid JSON, but not an answer
    assert catalog.get_json(url, tmp_path) == {"resultCount": 0, "results": []} and len(http.calls) == 2
