"""Kept folders (17 Dec 2026): the Archive plugin's own setting taken over from the core's old key, the rule the core
and the plugins ask (registry.kept), and the write-back that never writes into a kept folder."""

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import config, jobs, server
from pomona.plugins import REGISTRY, registry
from pomona.plugins.archive import Archive
from pomona.plugins.base import Plugin
from test_archive_plugin import _album, _app, _tree

# Pomona's own Explicit content plugin stays off, as in the Archive plugin's tests; pomona/core importing no plugin is
# test_purchases_join.test_core_imports_no_plugin
pytestmark = pytest.mark.explicit_off


def _stored():
    return json.loads(config.SETTINGS.read_text(encoding="utf-8"))


# ---- the setting ---------------------------------------------------------------------------------------------------
def test_the_old_core_setting_is_the_plugins_folder_kept_where_it_was(places, tmp_path):
    root = tmp_path / "Archive"
    root.mkdir()
    config.SETTINGS.write_text(json.dumps({"archive_folder": str(root)}), encoding="utf-8")  # an install from before
    got = registry.config_of(REGISTRY.get("archive")).settings
    assert got["folder"] == str(root)
    assert "archive_folder" not in config.DEFAULTS


def test_the_plugins_folder_saves_at_the_old_key_once_and_is_checked(places, tmp_path):
    root = tmp_path / "Archive"
    root.mkdir()
    config.save_settings({"plugins": {"archive": {"settings": {"folder": str(root)}}}})
    saved = _stored()
    assert saved["archive_folder"] == str(root)
    assert "folder" not in (saved.get("plugins", {}).get("archive", {}).get("settings") or {})  # not kept twice
    config.save_settings({"archive_folder": str(root / "x")})  # the old key still saves, to the same place
    assert registry.config_of(REGISTRY.get("archive")).settings["folder"] == str(root / "x")
    for bad in ("relative/path", "x" * 2000, 5):
        with pytest.raises(ValueError):
            config.save_settings({"archive_folder": bad})
    config.save_settings({"archive_folder": str(tmp_path / "offline")})  # a share that is offline may be set


def test_settings_import_and_filing_no_longer_has_the_archive_row():
    js = (Path(server.__file__).parent / "ui" / "settings.js").read_text(encoding="utf-8")
    assert "archive_folder" not in js and "fl-arch" not in js and "Archive folder" not in js
    assert any(s.key == "folder" and s.label == "Archive folder" and s.kind == "path" for s in Archive.settings)


# ---- the rule ------------------------------------------------------------------------------------------------------
@pytest.fixture
def nas(places, tmp_path):
    root = tmp_path / "nas" / "Music"
    (root / "Pop" / "Album").mkdir(parents=True)
    return root


def _on(root, enabled=True):
    config.save_settings({"archive_folder": str(root) if root else "", "plugins": {"archive": {"enabled": enabled}}})


def test_nothing_is_kept_with_the_plugin_off_or_no_folder_set(nas):
    _on(nas, enabled=False)
    assert registry.kept_folders() == [] and not registry.kept(nas / "Pop" / "Album")
    _on(None)
    assert registry.kept_folders() == [] and not registry.kept(nas / "Pop" / "Album")


def test_a_folder_inside_the_archive_is_kept_and_one_outside_is_not(nas, places):
    _on(nas)
    music = places[0]
    assert registry.kept_folders() == [nas]
    assert registry.kept(nas) and registry.kept(nas / "Pop" / "Album" / "01 x.mp3") and registry.kept(str(nas / "Pop"))
    assert not registry.kept(music / "new" / "A") and not registry.kept(nas.parent / "Music2" / "A")
    assert not registry.kept(nas.parent)


def test_the_music_folders_are_never_kept_even_when_the_archive_folder_holds_them(places):
    music = places[0]
    _on(music.parent)  # the archive folder is above the music folders
    assert registry.kept(music.parent / "elsewhere" / "A") and not registry.kept(music / "new" / "A")


def test_paths_are_compared_as_the_platform_compares_them(nas):
    _on(nas)
    other = str(nas).upper() + os.sep + "Pop"
    assert registry.kept(other) == (os.name == "nt")  # Windows folds case; elsewhere a different case is another folder
    assert registry.kept(str(nas) + os.sep + "Pop" + os.sep + ".." + os.sep + "Pop" + os.sep)  # normalised
    if os.name == "nt":
        assert registry.kept(str(nas).replace("\\", "/") + "/Pop")


def test_a_plugin_that_raises_or_names_a_relative_folder_keeps_nothing(nas, monkeypatch, caplog):
    _on(nas)
    monkeypatch.setattr(Archive, "kept_folders", lambda self, s: ["relative"])
    assert registry.kept_folders() == []
    monkeypatch.setattr(Archive, "kept_folders", lambda self, s: 1 / 0)
    assert registry.kept_folders() == [] and not registry.kept(nas)


def test_an_external_plugin_may_not_name_kept_folders():
    class Bad(Plugin):
        id, name, description = "bad_kept", "Bad", "A plugin that wants to keep a folder."

        def kept_folders(self, settings):
            return []

    with pytest.raises(ValueError, match="kept_folders"):
        registry.Registry().register(Bad(), "/plugins/bad")
    registry.Registry().register(Bad())  # Pomona's own may


# ---- the write-back ------------------------------------------------------------------------------------------------
def _files(root):
    return {p: p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}


def _dirty(folder):
    """The album's songs given a track number as "n/total": the cleaner fixes it, and a write-back would write it."""
    from mutagen.id3 import ID3

    for f in sorted(folder.glob("*.mp3")):
        t = ID3(f)
        t["TRCK"].text = [f"{int(str(t['TRCK'].text[0]).split('/')[0])}/2"]
        t.save(f)


@pytest.fixture
def archive(places, tmp_path):
    root = tmp_path / "Archive"
    (root / "Club").mkdir(parents=True)
    _on(root)
    return root


def _send(app, folder):
    job = wait(app.jobs.submit(jobs.Job("send", "Send", {"folder": str(folder)})))
    assert app.plugins.settle()
    return job


def test_a_send_from_outside_the_archive_still_writes_its_tags_back(archive, places):
    folder = _album(places[0] / "new" / "Album One")
    _dirty(folder)
    before = _files(folder)
    job = _send(_app(), folder)
    assert job.verdict == "PASS", job.log[-6:]
    assert _files(folder) != before  # the control: the cleaned tags reached the source
    assert not job.result.get("write_back_skipped")


def test_a_send_from_an_album_in_the_archive_updates_the_ipod_and_writes_nothing_there(archive):
    folder = _album(archive / "Club" / "Some Artist" / "Album One")
    _dirty(folder)
    before, tree = _files(folder), _tree(archive)
    app = _app()
    job = _send(app, folder)
    assert job.verdict == "PASS", job.log[-6:]  # the iPod is updated from the cleaned copies
    assert _files(folder) == before and _tree(archive) == tree  # nothing written, renamed or added there
    assert job.result["write_back"] is None and job.result["write_back_skipped"].startswith(
        "Its folder is in the archive"
    )
    assert any("Pomona doesn't write there; the Archive plugin keeps it" in line for line in job.log)
    assert job.state == "done" and not any("failed" in line for line in job.log)
    assert app.plugins.store("archive").all() == []  # no second archiving of an album already there


def test_with_the_plugin_off_a_folder_there_is_written_to_as_any_other(archive):
    config.save_settings({"plugins": {"archive": {"enabled": False}}})
    folder = _album(archive / "Club" / "Some Artist" / "Album One")
    _dirty(folder)
    before = _files(folder)
    job = _send(_app(), folder)
    assert job.verdict == "PASS" and _files(folder) != before


def test_the_audit_and_a_title_fix_leave_a_kept_folder_alone(archive):
    from pomona.jobs import album

    folder = _album(archive / "Club" / "Some Artist" / "Album One")
    job = jobs.Job("audit", "Audit", {})
    assert album.kept_skip(job, folder).startswith("Its folder is in the archive")
    assert any("Archive plugin keeps it" in line for line in job.log)
    outside = archive.parent / "elsewhere"
    assert album.kept_skip(jobs.Job("audit", "Audit", {}), outside) == ""
    shutil.rmtree(outside, ignore_errors=True)


def test_filing_never_moves_a_folder_out_of_a_kept_folder(archive, tmp_path):
    from pomona.plugins.auto_import import filing

    folder = archive / "Club" / "A"
    folder.mkdir(parents=True)
    job = jobs.Job("send", "Send", {})
    job.verdict = "PASS"
    why = filing.blocker(job, folder, None, [], tmp_path)
    assert "archive" in why
