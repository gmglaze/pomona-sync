"""A name in the lyrics is not the word (18 Dec 2026): "Dick" and "Cock" written as names (capitalised, not the first
word of a line, not right after a sentence end) are not counted by the lyrics screen, are not entries or expected
words of the explicit pipeline's lyric map, and a heard word where the lyrics have one is dropped, not listed.

Every line here is invented. Nothing is a real song's lyrics."""

import json
import os

import pytest

from helpers_explicit import POL, SALT, lyrics, run, time_of
from pomona.core import pacing
from pomona.plugins.explicit_content import lyricscheck
from pomona.plugins.explicit_content.explicit import reference

# ---- the lyrics screen's scan ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, strong, labels",
    [
        ("Merry Christmas, Tom, Dick and Harry", 0, []),
        ("Merry Christmas, Tom, Dicks and Harry", 0, []),
        ("who killed Cock Robin", 0, []),
        ("hello there, 'Dick, Tom", 0, []),
        ("Dick was here", 1, ["d-word"]),  # the first word of its line
        ("Cock was here", 1, ["cock"]),
        ("a line\nDick was here", 1, ["d-word"]),  # the first word of the second line
        ("Oh no. Dick ran", 1, ["d-word"]),  # right after a sentence end
        ("Oh no! Dick ran", 1, ["d-word"]),
        ('He said "Stop." Dick ran', 1, ["d-word"]),  # a closing quote does not hide the sentence end
        ("Oh no? (Dick ran", 1, ["d-word"]),
        ("tom and dick and harry", 1, ["d-word"]),  # lower case
        ("Tom and DICK and Harry", 1, ["d-word"]),  # all caps
        ("Tom and Dickhead and Harry", 1, ["d-word"]),  # not a plain name
        ("Tom, Dick and a cock", 1, ["cock"]),  # the name is skipped, the other is counted
        ("Tom, Dick\nOh. Dick\nand shit", 2, ["d-word", "s-word"]),  # each line on its own; other words unaffected
    ],
)
def test_scan_counts_a_name_only_when_it_is_written_as_the_word(text, strong, labels):
    got = lyricscheck.scan(text)
    assert (got["strong"], got["labels"]) == (strong, labels)


def test_a_name_in_the_lyrics_does_not_flag_the_song_and_the_text_is_not_kept(tmp_path, monkeypatch):
    clock_t = [1000.0]
    monkeypatch.setattr(lyricscheck, "_spacing", pacing.Spacing(1.0, clock=lambda: clock_t[0], sleep=lambda s: None))
    text = "Merry Christmas, Tom, Dick and Harry\nwho killed Cock Robin"
    row = {"id": 1, "trackName": "T", "albumName": "A", "duration": 100, "plainLyrics": text, "instrumental": False}
    monkeypatch.setattr(lyricscheck, "_get", lambda url, timeout=12: row)
    r = lyricscheck.check("Artist", "T", "A", 100, tmp_path)
    assert (r["found"], r["strong"], r["labels"]) == (True, 0, [])
    stored = next(tmp_path.glob("lyr_*.json")).read_text(encoding="utf-8")
    assert "Robin" not in stored and "Harry" not in stored


# ---- the cache -------------------------------------------------------------------------------------------------


def _lookups(monkeypatch, text):
    calls: list[str] = []

    def get(url, timeout=12):
        calls.append(url)
        return {
            "id": 1,
            "trackName": "T",
            "albumName": "A",
            "duration": 100,
            "plainLyrics": text,
            "instrumental": False,
        }

    monkeypatch.setattr(lyricscheck, "_get", get)
    return calls


def test_an_entry_cached_before_names_were_left_out_is_looked_up_again(tmp_path, monkeypatch):
    old = {"found": True, "instrumental": False, "strong": 1, "mild": 0, "labels": ["d-word"], "match": None}
    f = lyricscheck._entry("Artist", "T", 100, tmp_path)
    f.write_text(json.dumps(old), encoding="utf-8")
    assert lyricscheck.cached("Artist", "T", 100, tmp_path) is None  # the window's song lists follow the same rule
    calls = _lookups(monkeypatch, "Tom, Dick and Harry")
    r = lyricscheck.check("Artist", "T", "A", 100, tmp_path)
    assert len(calls) == 1 and r["strong"] == 0
    assert json.loads(f.read_text(encoding="utf-8"))["v"] == lyricscheck.RESULT_VERSION  # written whole


def test_an_entry_of_this_version_is_used(tmp_path, monkeypatch):
    calls = _lookups(monkeypatch, "Tom, Dick and Harry")
    first = lyricscheck.check("Artist", "T", "A", 100, tmp_path)
    again = lyricscheck.check("Artist", "T", "A", 100, tmp_path)
    assert len(calls) == 1 and again == first
    assert lyricscheck.cached("Artist", "T", 100, tmp_path) == first


def test_the_version_survives_the_age_rule(tmp_path, monkeypatch):
    _lookups(monkeypatch, "a quiet line")
    lyricscheck.check("Artist", "T", "A", 100, tmp_path)
    f = next(tmp_path.glob("lyr_*.json"))
    old = os.stat(f).st_mtime - 31 * 86400
    os.utime(f, (old, old))
    assert lyricscheck.cached("Artist", "T", 100, tmp_path) is None


# ---- the pipeline's lyric map ----------------------------------------------------------------------------------

LINES = ["alba brio Tom, Dick and Harry cello", "Dick was here dune ember", "who killed Cock Robin fable gleam"]


def test_a_name_is_neither_an_entry_nor_in_the_totals_and_is_counted():
    ref = lyrics(LINES)
    assert ref.lyrics["names"] == 2
    assert [(e["label"], e["line"]) for e in ref.lyrics["entries"]] == [("d-word", 2)]  # only the line-start one
    assert ref.lyrics["totals"]["strong"] == 1
    names = [t for t in ref.tokens if t.get("name")]
    assert [t["name"] for t in names] == ["d-word", "ck-word"]
    for t in names:
        assert t["label"] is None and t["cls"] is None and t["m"] is None
    assert names[0]["k"] == "#d-word" and names[1]["k"] == "#ck-word"
    first = next(t for t in ref.tokens if t["line"] == 2 and t["k"] == "#d-word")
    assert first["label"] == "d-word" and "name" not in first


def test_lyrics_without_a_name_have_none_counted_and_a_record_without_the_count_still_loads():
    ref = lyrics(["alba brio cello", "dune f*** ember"])
    assert ref.lyrics["names"] == 0
    old = {k: v for k, v in ref.lyrics.items() if k != "names"}
    assert old.get("names", 0) == 0  # the field is optional


def test_no_expected_word_is_made_of_a_name():
    ref = reference.from_lines(["alba Tom, Dick brio"], POL, SALT)
    assert ref.lyrics["entries"] == [] and ref.lyrics["totals"]["strong"] == 0
    assert not [t for t in ref.tokens if t["label"]]


# ---- reconcile: a heard word where the lyrics have a name ------------------------------------------------------

SONG = [
    "alba brio cello dune ember fable gleam harbor",
    "isle jade Tom, Dick and Harry kite lumen",
    "mosaic nimbus opal prism quill rune sable tidal",
]


def test_a_heard_word_where_the_lyrics_have_a_name_is_dropped():
    cands, unplaced, _ = run(SONG, None, 60)
    assert unplaced == []
    named = [c for c in cands if c["rule"] == "name"]
    assert len(named) == 1
    c = named[0]
    assert c["status"] == "dropped" and c["evidence"]["flags"]["lyric_name"] is True
    assert abs(c["t0"] - time_of(SONG, 1, 3)) < 1.0
    assert not [x for x in cands if x["status"] in ("confirmed", "suspect")]  # nothing listed for listening


def test_the_same_hit_with_no_lyrics_behaves_as_before():
    cands, _, _ = run(SONG, None, 60, lyrics_found=False)
    assert [(c["rule"], c["status"]) for c in cands] == [("heard", "suspect")]  # as before: no lyrics, listed


def test_the_same_hit_where_the_lyrics_have_the_word_not_a_name_is_confirmed():
    song = [SONG[0], "isle jade Tom and dick and Harry kite lumen", SONG[2]]
    cands, _, _ = run(song, None, 60)
    assert [c["rule"] for c in cands] == ["predicted"] and cands[0]["status"] == "confirmed"
    assert not any(c["evidence"]["flags"].get("lyric_name") for c in cands)
