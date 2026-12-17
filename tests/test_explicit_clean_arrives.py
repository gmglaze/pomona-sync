"""The Explicit content setting "When a clean version arrives" (owner, 17 Dec 2026: replace or keep the explicit song
when a clean version of it arrives; the default is to replace). It applies to the clean copies Pomona makes (here) and
to the clean versions the owner buys (test_purchases_join.py). Made-up songs only."""

import json
import time
from pathlib import Path

import pytest
from mutagen.id3 import ID3

from pomona import config, jobs
from pomona.core import tagclean, tagwriteback
from pomona.plugins.explicit_content import ExplicitContent
from pomona.plugins.explicit_content.explicit import install, pipeline, service
from pomona.plugins.registry import REGISTRY
from test_explicit_pipeline import _roots, album, fake, original, rendered_copy  # noqa: F401 - album is a fixture


def _setting(value):
    config.SETTINGS.write_text(
        json.dumps({"plugins": {"explicit": {"enabled": True, "settings": {"clean_arrives": value}}}}), "utf-8"
    )


def test_the_setting_is_a_choice_that_starts_at_replace():
    s = next(x for x in ExplicitContent.settings if x.key == "clean_arrives")
    assert s.kind == "choice" and s.default == "replace"
    assert [c[0] for c in s.choices] == ["replace", "keep"]
    assert [c[1] for c in s.choices] == ["Replace the explicit song", "Keep both"]
    assert REGISTRY.get("explicit") is not None
    assert s.check("keep") == "keep"
    with pytest.raises(ValueError):
        s.check("delete")


def test_install_replaces_by_default_the_original_goes_to_to_delete(tmp_path, album):  # noqa: F811
    data = album.read_bytes()
    done = install.install(album, rendered_copy(tmp_path), data, "beside", tmp_path / "tag_backups" / "j1")
    moved = Path(done["moved_to"])
    assert not album.exists() and moved.is_file() and "_to_delete" in moved.parts
    assert Path(done["file"]).is_file()


def test_install_keep_leaves_the_original_in_the_album_marked_explicit(tmp_path):
    plain = original(tmp_path / "Music" / "Album", "03. Nova Bright - Glass Heart.mp3", "Glass Heart")  # not yet marked
    data = plain.read_bytes()
    backups = tmp_path / "tag_backups" / "j1"
    done = install.install(plain, rendered_copy(tmp_path), data, "beside", backups, keep=True)
    kept, clean = Path(done["moved_to"]), Path(done["file"])
    assert kept.parent == plain.parent and "_to_delete" not in kept.parts and clean.parent == plain.parent
    assert kept.name.endswith("EXPLICIT.mp3") and clean.name.endswith("CLEAN.mp3") and not plain.exists()
    t = ID3(kept)
    assert str(t["TIT2"]).endswith(" EXPLICIT") and tagclean.advisory(t) == 1
    assert tagwriteback.audio_sha(kept.read_bytes()) == tagwriteback.audio_sha(data)  # the audio is untouched
    assert tagclean.advisory(ID3(clean)) == 2
    entries = tagwriteback.find_entries(backups, backups.parent)  # the tag change has its backup, as a move has
    assert [e["renamed_to"] for e in entries] == [str(kept)]
    tagwriteback.restore_entries(entries, apply=True, log=lambda m: None)
    assert plain.read_bytes() == data and not kept.exists()  # restore-tags puts the song back as it was


def test_install_keep_of_an_original_already_marked_writes_nothing_to_it(tmp_path, album):  # noqa: F811
    data = album.read_bytes()
    done = install.install(album, rendered_copy(tmp_path), data, "beside", tmp_path / "tb" / "j1", keep=True)
    assert Path(done["moved_to"]) == album and Path(done["tag_backup"] or "x").name != "never"
    assert tagclean.advisory(ID3(album)) == 1 and Path(done["file"]).is_file()


def test_a_clean_job_keeps_both_when_the_setting_says_so_and_scan_again_still_works(tmp_path, monkeypatch, album):  # noqa: F811
    _roots(tmp_path)
    _setting("keep")
    w, _ = fake(tmp_path, monkeypatch)
    from test_explicit_pipeline import ctx_for

    ctx = ctx_for(tmp_path, w)
    ctx.store = service.store()
    rec = pipeline.scan_track(ctx, album)
    service.decide({"sha": rec["sha"], "id": "c1", "action": "approve"})
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [rec["sha"]]}, device=False))
    assert j.state == "done" and j.verdict == "PASS", j.log
    assert any("stays in the album" in line for line in j.log)
    after = service.store().load(rec["sha"])
    copy, kept = Path(after["output"]["file"]), Path(after["output"]["original_moved_to"])
    assert copy.is_file() and kept.is_file() and kept.parent == copy.parent and after["output"]["original_kept"] is True
    assert str(ID3(kept)["TIT2"]).endswith(" EXPLICIT") and "_to_delete" not in kept.parts
    again = pipeline.scan_track(ctx, copy, rescan=True)  # Scan again on the clean copy still finds its original
    assert again["sha"] == rec["sha"] and again["state"] == "installed"


def test_a_clean_job_replaces_when_the_setting_says_replace(tmp_path, monkeypatch, album):  # noqa: F811
    from test_explicit_pipeline import ctx_for

    _roots(tmp_path)
    _setting("replace")
    w, _ = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    ctx.store = service.store()
    rec = pipeline.scan_track(ctx, album)
    service.decide({"sha": rec["sha"], "id": "c1", "action": "approve"})
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [rec["sha"]]}, device=False))
    assert j.state == "done", j.log
    out = service.store().load(rec["sha"])["output"]
    assert "_to_delete" in Path(out["original_moved_to"]).parts and not out.get("original_kept")
    assert any("is in _to_delete" in line for line in j.log)


def test_a_song_a_store_clean_version_replaced_is_not_cleaned_again(tmp_path, monkeypatch, album):  # noqa: F811
    w, _ = fake(tmp_path, monkeypatch)
    from test_explicit_pipeline import ctx_for

    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    service.store().save(rec)
    service.decide({"sha": rec["sha"], "id": "c1", "action": "approve"})
    rec = service.store().load(rec["sha"])
    rec["bought"] = {"store": "itunes", "file": "x", "at": time.time()}
    with pytest.raises(ValueError, match="bought from a store"):
        pipeline.clean_track(ctx, rec, tmp_path / "b")
