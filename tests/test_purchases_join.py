"""Store purchases, the part that places a bought clean version (owner, 17 Dec 2026): Explicit content's answer to a
bought song (does an album of mine have an explicit version of it?), the joining (tags, names, replace or keep, records,
offers) and the job that makes the MP3 and moves the store file. Made-up songs; no network."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from mutagen.id3 import ID3
from mutagen.mp3 import MP3

from helpers_purchases import ALBUM, ARTIST, album, record, settings, store_mp3
from pomona.core import tagclean, tagwriteback
from pomona.core.boughtsong import (
    ABSENT,
    CLEAN,
    ELSEWHERE,
    EXPLICIT,
    JOIN,
    PRESENT,
    UNKNOWN,
    BoughtSong,
    BoughtUse,
)
from pomona.plugins import registry
from pomona.plugins.explicit_content import bought, offers


@pytest.fixture(autouse=True)
def on():
    settings(explicit={}, purchases={})


def song(**k) -> BoughtSong:
    base = dict(
        path="/store/Rude Song.m4a", store="itunes", artist=ARTIST, album_artist=ARTIST, album="Single Version",
        title="Rude Song", track=1, seconds=1.5, explicitness=CLEAN,
    )  # fmt: skip
    return BoughtSong(**{**base, **k})


def explicit_file(folder: Path) -> Path:
    return next(folder.glob("04 Rude Song EXPLICIT.mp3"))


def names(folder: Path) -> list[str]:
    return sorted(f.name for f in folder.glob("*.mp3"))


# ---- which song it is ----------------------------------------------------------------------------------------------
def test_an_apple_id_names_the_song_exactly_and_confirms_it_clean(tmp_path):
    folder = album(tmp_path)
    record(folder, apple_track=555)
    use = registry.bought_song(song(apple_track=555, explicitness=UNKNOWN, title="Whatever Apple Calls It", seconds=99))
    assert use.action == JOIN and use.plugin == "explicit" and use.confirmed
    assert use.folder == folder and use.album == ALBUM and use.title == "Rude Song" and use.track == "04"
    assert "Apple's own id" in use.why


def test_a_song_of_the_clean_album_apple_sells_is_found_by_the_albums_id_and_title(tmp_path):
    folder = album(tmp_path)
    record(folder, apple_album=777)
    use = bought.answer(song(apple_album=777, explicitness=UNKNOWN, seconds=99), {})
    assert use.action == JOIN and use.confirmed and use.title == "Rude Song" and "clean album" in use.why
    assert bought.answer(song(apple_album=778, explicitness=UNKNOWN, seconds=99), {}) is None  # another album's id


def test_a_song_rated_clean_with_no_offer_matches_by_artist_title_and_length(tmp_path):
    record(album(tmp_path))
    use = bought.answer(song(apple_track=0, explicitness=CLEAN), {})
    assert use.action == JOIN and use.confirmed and use.why == "the same artist, title and length"


def test_an_amazon_clean_mp3_is_matched_by_look_and_its_bracketed_clean_confirms_it(tmp_path):
    record(album(tmp_path))
    amazon = song(path="/dl/04 Rude Song [Clean].mp3", store="amazon", title="Rude Song [Clean]", explicitness=UNKNOWN)
    use = bought.answer(amazon, {})
    assert use.action == JOIN and use.confirmed and use.title == "Rude Song"


def test_an_unconfirmed_match_is_taken_only_on_the_owners_say(tmp_path):
    record(album(tmp_path))
    use = bought.answer(song(store="other", title="Rude Song", explicitness=UNKNOWN), {})
    assert use.action == JOIN and not use.confirmed


@pytest.mark.parametrize(
    "title,seconds",
    [("Rude Song (Remix)", 1.5), ("Rude Song (Live)", 1.5), ("Rude Song (Acoustic)", 1.5), ("Rude Song", 61.0)],
)
def test_a_remix_or_a_live_or_a_longer_song_is_never_matched(tmp_path, title, seconds):
    record(album(tmp_path))
    assert bought.answer(song(title=title, seconds=seconds), {}) is None


def test_a_song_rated_explicit_is_never_joined(tmp_path):
    record(album(tmp_path), apple_track=555)
    assert bought.answer(song(apple_track=555, explicitness=EXPLICIT), {}) is None
    assert bought.answer(song(title="Rude Song [Explicit]", explicitness=UNKNOWN), {}) is None


def test_another_artist_or_an_unknown_song_is_not_ours(tmp_path):
    record(album(tmp_path))
    assert bought.answer(song(artist="Someone Else", album_artist="Someone Else"), {}) is None
    assert bought.answer(song(title="Nothing Like It"), {}) is None


def test_an_album_only_on_the_nas_is_left_alone(tmp_path, monkeypatch):
    folder = album(tmp_path)
    record(folder)
    from pomona.plugins import registry

    monkeypatch.setattr(registry, "kept", lambda p: True)
    use = bought.answer(song(), {})
    assert use.action == ELSEWHERE and "changes nothing" in use.note


def test_an_album_no_longer_on_this_computer_is_elsewhere(tmp_path):
    folder = album(tmp_path)
    record(folder)
    for f in folder.glob("*.mp3"):
        f.unlink()
    folder.rmdir()
    assert bought.answer(song(), {}).action == ELSEWHERE


def test_an_album_with_no_such_song_any_more_is_absent(tmp_path):
    folder = album(tmp_path)
    record(folder)
    explicit_file(folder).unlink()  # the song is gone from the folder
    use = bought.answer(song(), {})
    assert use.action == ABSENT and "no song like it" in use.note


def test_a_song_the_album_has_that_was_never_explicit_is_present(tmp_path):
    folder = album(tmp_path)
    record(folder)
    explicit_file(folder).unlink()
    from helpers_purchases import SECONDS
    from sim.media import make_track, song_frames

    make_track(folder, "04 Rude Song.mp3", song_frames("Rude Song", ARTIST, ALBUM, ARTIST, 4))
    use = bought.answer(song(seconds=SECONDS), {})
    assert use.action == PRESENT and "has it already" in use.note


def test_a_plain_song_of_the_album_is_not_looked_for(tmp_path):
    record(album(tmp_path))
    assert bought.answer(song(title="Opener"), {}) is None  # only an explicit song of a record is a version of


# ---- joining -------------------------------------------------------------------------------------------------------
def join(folder, mp3, settings_=None, **k):
    use = bought.answer(song(**k), {})
    assert use is not None and use.action == JOIN
    said: list[str] = []
    got = bought.join(song(**k), mp3, use, settings_ or {}, said.append, folder.parent / "tag_backups" / "j1")
    return got, said


def test_the_clean_version_takes_the_explicit_songs_place_with_the_albums_own_tags(tmp_path):
    folder = album(tmp_path)
    record(folder)
    mp3 = store_mp3(tmp_path / "dl" / "Rude Song.mp3", comment="Amazon.com Song ID: 99")
    before = ID3(explicit_file(folder))
    got, _ = join(folder, mp3)
    placed = Path(got["placed"])
    assert placed.parent == folder and placed.name == "04 Rude Song CLEAN.mp3" and got["original"] == "moved"
    t = ID3(placed)
    assert str(t["TIT2"]) == "Rude Song CLEAN" and str(t["TALB"]) == ALBUM and str(t["TRCK"]) == "04"
    assert tagclean.advisory(t) == 2 and not t.getall("TXXX:POMONA_EDIT")
    assert t.getall("APIC")[0].data == before.getall("APIC")[0].data  # the album's cover, not the store's
    assert str(t["TPE1"]) == ARTIST and str(t["TCON"]) == "Pop"  # not "Store Genre"
    everything = " ".join(str(v) for v in t.values()) + " ".join(f.HashKey for f in t.values())
    for leak in ("apID", "ownr", "purd", "buyer-account-id", "A Buyer", "Store Genre", "Amazon.com Song ID"):
        assert leak not in everything
    assert tagwriteback.split(placed.read_bytes())[1] == tagwriteback.split(mp3.read_bytes())[1]  # the store's audio
    assert MP3(str(placed)).info.length > 1.4


def test_replace_moves_the_explicit_song_to_to_delete_marked_explicit_with_a_tag_backup(tmp_path):
    folder = album(tmp_path)
    record(folder)
    data = explicit_file(folder).read_bytes()
    got, said = join(folder, store_mp3(tmp_path / "dl" / "a.mp3"))
    moved = Path(got["original_to"])
    assert (
        "_to_delete" in moved.parts
        and moved.name.endswith("EXPLICIT.mp3")
        and not list(folder.glob("04 Rude Song EXPLICIT.mp3"))
    )
    assert tagwriteback.audio_sha(moved.read_bytes()) == tagwriteback.audio_sha(data)
    assert str(ID3(moved)["TIT2"]).endswith(" EXPLICIT")
    entries = tagwriteback.find_entries(
        tmp_path / "Music" / "done" / "tag_backups" / "j1", folder.parent / "tag_backups"
    )
    assert any(e["renamed_to"] == str(moved) for e in entries)  # restore-tags can put it back
    assert any("moved to _to_delete" in line for line in said)


def test_keep_leaves_the_explicit_song_in_the_album_marked_explicit(tmp_path):
    settings(explicit={"clean_arrives": "keep"}, purchases={})
    folder = album(tmp_path)
    record(folder)
    got, _ = join(folder, store_mp3(tmp_path / "dl" / "a.mp3"), {"clean_arrives": "keep"})
    kept = Path(got["original_to"])
    assert got["original"] == "kept" and kept.parent == folder and kept.name.endswith("EXPLICIT.mp3")
    assert (folder / "04 Rude Song CLEAN.mp3").is_file() and "_to_delete" not in kept.parts
    assert tagclean.advisory(ID3(kept)) == 1


def test_an_official_copy_replaces_pomonas_own_edit_which_is_kept_in_to_delete(tmp_path):
    folder = album(tmp_path)
    record(folder)
    edit = folder / "04 Rude Song CLEAN.mp3"  # Pomona's own clean edit, made earlier, its original in _to_delete
    explicit_file(folder).rename(edit)
    t = ID3(edit)
    t["TIT2"].text = ["Rude Song CLEAN"]
    t.add(__import__("mutagen.id3", fromlist=["TXXX"]).TXXX(encoding=3, desc=tagclean.EDIT_MARK, text="1"))
    t.save(edit, v2_version=3)
    old = edit.read_bytes()
    got, _ = join(folder, store_mp3(tmp_path / "dl" / "a.mp3"))
    assert got["original"] == "gone" and Path(got["edit_to"]).read_bytes() == old
    assert "_to_delete" in Path(got["edit_to"]).parts and "(replaced" in Path(got["edit_to"]).name
    new = ID3(edit)
    assert not new.getall(f"TXXX:{tagclean.EDIT_MARK}") and tagclean.advisory(new) == 2  # it is the official one now


def test_the_albums_offers_are_gone_afterwards_and_not_looked_for_again(tmp_path):
    folder = album(tmp_path)
    record(folder, apple_track=555)
    [rec] = offers.load().values()
    assert rec["next_check"] is not None
    join(folder, store_mp3(tmp_path / "dl" / "a.mp3"), apple_track=555)
    [rec] = offers.load().values()
    assert rec["next_check"] is None
    assert (
        offers.clean_copies(folder).get("Rude Song") == "official" or "official" in offers.clean_copies(folder).values()
    )


def test_a_second_clean_version_finds_the_album_has_one_already(tmp_path):
    folder = album(tmp_path)
    record(folder)
    join(folder, store_mp3(tmp_path / "dl" / "a.mp3"))
    use = bought.answer(song(), {})
    assert use.action == PRESENT and "clean version" in use.note
    got = bought.join(
        song(),
        store_mp3(tmp_path / "dl" / "b.mp3"),
        dataclasses.replace(use, action=JOIN),
        {},
        lambda s: 0,
        tmp_path / "tb",
    )
    assert got["already"] is True and names(folder).count("04 Rude Song CLEAN.mp3") == 1


def test_a_join_refuses_when_the_song_is_not_in_the_album_any_more(tmp_path):
    folder = album(tmp_path)
    record(folder)
    use = bought.answer(song(), {})
    explicit_file(folder).unlink()
    with pytest.raises(ValueError, match="nothing was changed"):
        bought.join(song(), store_mp3(tmp_path / "dl" / "a.mp3"), use, {}, lambda s: 0, tmp_path / "tb")


def test_a_song_the_record_says_pomona_cleaned_no_longer_claims_the_new_file(tmp_path):
    from pomona.plugins.explicit_content.explicit import record as rec_mod
    from pomona.plugins.explicit_content.explicit import service

    folder = album(tmp_path)
    record(folder)
    src = explicit_file(folder)
    sha = tagwriteback.audio_sha(src.read_bytes())
    rec = rec_mod.new(sha, src)
    rec["state"] = "installed"
    service.store().save(rec)
    join(folder, store_mp3(tmp_path / "dl" / "a.mp3"))
    after = service.store().load(sha)
    assert after["bought"]["store"] == "itunes" and after["state"] == "installed" and "_to_delete" in after["file"]


# ---- the hooks -----------------------------------------------------------------------------------------------------
def test_plugin_off_means_nobody_wants_the_song(tmp_path):
    record(album(tmp_path))
    config_path = __import__("pomona").config.SETTINGS
    config_path.write_text(json.dumps({"plugins": {"explicit": {"enabled": False}}}), "utf-8")
    assert registry.bought_song(song()) is None
    use = BoughtUse(JOIN, tmp_path, ALBUM, "Rude Song", "04", plugin="explicit")
    with pytest.raises(ValueError, match="switched off"):
        registry.join_bought(use, song(), tmp_path / "x.mp3", lambda s: 0, tmp_path)


def test_an_external_plugin_may_not_implement_the_bought_hooks():
    from pomona.plugins.base import Plugin

    class Bad(Plugin):
        id, name, description = "bad", "Bad", "A plugin that asks for what only Pomona's own may have."

        def bought_song(self, song, settings):
            return None

    class Greedy(Plugin):
        id, name, description = "greedy", "Greedy", "A plugin that wants to start hands-off."
        hands_off_default = True

    with pytest.raises(ValueError, match="bought_song"):
        registry.Registry().register(Bad(), "/plugins/bad")
    with pytest.raises(ValueError, match="hands-off"):
        registry.Registry().register(Greedy(), "/plugins/greedy")
    registry.Registry().register(Bad())  # Pomona's own may


def test_core_imports_no_plugin():
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import check_code

    problems = check_code.fence_problems(Path(__file__).resolve().parent.parent)
    assert [p for p in problems if "boughtsong" in p or "mp3encode" in p] == []
