"""Local file safety (WP2): atomic writes, unique per-job paths, tag backups that are never overwritten and restore
exactly, a write-back that stops cleanly part-way, and a rules.json that is never lost."""

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TRCK

from conftest import make_track
from pomona import config
from pomona.core import fsutil, tagwriteback


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---- fsutil ---------------------------------------------------------------------------------------------------


def test_atomic_write_replaces_whole_file(tmp_path):
    tmp_path = tmp_path / "w"
    tmp_path.mkdir()
    f = tmp_path / "a.json"
    fsutil.atomic_write_json(f, {"x": 1})
    fsutil.atomic_write_json(f, {"x": 2})
    assert json.loads(f.read_text()) == {"x": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["a.json"]  # no temp file left behind


def test_a_failed_swap_leaves_the_original_intact(tmp_path, monkeypatch):
    tmp_path = tmp_path / "w"
    tmp_path.mkdir()
    f = tmp_path / "song.mp3"
    f.write_bytes(b"original")

    def boom(src, dst):
        raise OSError("disk pulled")

    monkeypatch.setattr(fsutil.os, "replace", boom)
    with pytest.raises(OSError):
        fsutil.atomic_write_bytes(f, b"new content")
    assert f.read_bytes() == b"original"
    assert [p.name for p in tmp_path.iterdir()] == ["song.mp3"]


def test_a_locked_file_is_retried(tmp_path, monkeypatch):
    f = tmp_path / "x"
    f.write_bytes(b"old")
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("in use by another process")
        real(src, dst)

    monkeypatch.setattr(fsutil.os, "replace", flaky)
    monkeypatch.setattr(fsutil, "RETRY_DELAY", 0)
    fsutil.atomic_write_bytes(f, b"new")
    assert f.read_bytes() == b"new" and len(calls) == 3


def test_two_threads_writing_one_file_at_once_never_collide(tmp_path, monkeypatch):
    """1 Dec 2026, seen in CI on Windows: two job managers in one process saved queue.json at once through the same
    temporary name, and the second found it gone. Each thread now writes through its own. Made deterministic: one
    write waits just before its swap while another one runs from start to end."""
    import threading

    (tmp_path / "w").mkdir()
    f, errors = tmp_path / "w" / "queue.json", []
    real, waiting, other_done = fsutil.replace, threading.Event(), threading.Event()

    def replace(src, dst, *a, **k):
        if threading.current_thread().name == "first":
            waiting.set()
            assert other_done.wait(5)
        real(src, dst, *a, **k)

    monkeypatch.setattr(fsutil, "replace", replace)

    def first():
        try:
            fsutil.atomic_write_json(f, {"by": "first"})
        except OSError as e:
            errors.append(e)

    t = threading.Thread(target=first, name="first")
    t.start()
    assert waiting.wait(5)
    fsutil.atomic_write_json(f, {"by": "second"})  # all of it, while the first waits with its temporary file written
    other_done.set()
    t.join(5)
    assert errors == [] and json.loads(f.read_text()) == {"by": "first"}
    assert [x.name for x in f.parent.iterdir()] == ["queue.json"]  # no temporary file left behind


def test_write_new_never_overwrites(tmp_path):
    f = tmp_path / "b.tagbak"
    fsutil.write_new(f, b"first")
    with pytest.raises(FileExistsError):
        fsutil.write_new(f, b"second")
    assert f.read_bytes() == b"first"


# ---- write-back and restore -----------------------------------------------------------------------------------


def _album(folder, n=3, title="Song"):
    for i in range(1, n + 1):
        make_track(
            folder,
            f"{i:02d} {title} {i}.mp3",
            [
                TIT2(encoding=3, text=f"{title} {i} original"),
                TPE1(encoding=3, text="A"),
                TALB(encoding=3, text=folder.name),
                TRCK(encoding=3, text=str(i)),
            ],
        )
    return folder


def _cleaned(src, root, rename=None):
    out = root / (src.name + "_clean")
    out.mkdir()
    for f in sorted(src.glob("*.mp3")):
        dst = out / (rename(f.name) if rename else f.name)
        shutil.copy(f, dst)
        t = ID3(str(dst))
        t.setall("TIT2", [TIT2(encoding=3, text=str(t["TIT2"]).replace("original", "cleaned"))])
        t.save()
    return out


def test_round_trip_restores_every_file_byte_for_byte(tmp_path):
    src = _album(tmp_path / "Album")
    before = {f.name: _sha(f) for f in src.glob("*.mp3")}
    bk = tmp_path / "tag_backups" / "20261128_010000_abc123"
    done = tagwriteback.write_back(_cleaned(src, tmp_path), src, bk, log=lambda m: None)
    assert sum(d["changed"] for d in done) == 3
    assert all(str(ID3(str(f))["TIT2"]).endswith("cleaned") for f in src.glob("*.mp3"))
    m = json.loads((bk / "manifest.json").read_text())
    assert len(m["files"]) == 3 and all(e["sha256_before"] == before[Path(e["source"]).name] for e in m["files"])
    dry = tagwriteback.restore_entries(tagwriteback.find_entries(bk, bk.parent), log=lambda m: None)
    assert [r["action"] for r in dry] == ["would restore"] * 3
    assert all(str(ID3(str(f))["TIT2"]).endswith("cleaned") for f in src.glob("*.mp3"))  # a dry run changes nothing
    tagwriteback.restore_entries(tagwriteback.find_entries(bk.name, bk.parent), apply=True, log=lambda m: None)
    assert {f.name: _sha(f) for f in src.glob("*.mp3")} == before


def test_restore_by_music_folder_and_renamed_files(tmp_path):
    src = _album(tmp_path / "Album", n=2)
    before = {f.name: _sha(f) for f in src.glob("*.mp3")}

    def ren(n):
        return n.replace(".mp3", " EXPLICIT.mp3")

    cleaned = _cleaned(src, tmp_path, rename=ren)
    names = {ren(f.name): f.name for f in src.glob("*.mp3")}
    tagwriteback.write_back(cleaned, src, tmp_path / "tag_backups" / "j1", names=names, log=lambda m: None)
    assert sorted(f.name for f in src.glob("*.mp3")) == sorted(names)
    tagwriteback.restore_entries(
        tagwriteback.find_entries(src, tmp_path / "tag_backups"), apply=True, log=lambda m: None
    )
    assert {f.name: _sha(f) for f in src.glob("*.mp3")} == before


def test_restore_refuses_a_file_changed_since(tmp_path):
    src = _album(tmp_path / "Album", n=1)
    bk = tmp_path / "tag_backups" / "j1"
    tagwriteback.write_back(_cleaned(src, tmp_path), src, bk, log=lambda m: None)
    f = next(src.glob("*.mp3"))
    t = ID3(str(f))
    t.setall("TIT2", [TIT2(encoding=3, text="edited by hand")])
    t.save()
    out = tagwriteback.restore_entries(tagwriteback.find_entries(bk, bk.parent), apply=True, log=lambda m: None)
    assert out[0]["action"] == "skip" and str(ID3(str(f))["TIT2"]) == "edited by hand"


def test_a_failure_part_way_stops_cleanly_and_says_what_was_done(tmp_path, monkeypatch):
    src = _album(tmp_path / "Album", n=10)
    before = {f.name: _sha(f) for f in src.glob("*.mp3")}
    cleaned = _cleaned(src, tmp_path)
    real, n = fsutil.atomic_write_bytes, []

    def third_fails(path, data):
        if str(path).endswith(".mp3"):  # the songs, not the manifest
            n.append(1)
            if len(n) == 3:
                raise PermissionError("locked by another program")
        real(path, data)

    monkeypatch.setattr(tagwriteback.fsutil, "atomic_write_bytes", third_fails)
    bk = tmp_path / "tag_backups" / "j1"
    with pytest.raises(tagwriteback.WriteBackError) as e:
        tagwriteback.write_back(cleaned, src, bk, log=lambda m: None)
    done = e.value.done
    assert [d["changed"] for d in done] == [True, True, False] and "error" in done[2]
    files = sorted(src.glob("*.mp3"))
    assert all(_sha(f) == before[f.name] for f in files[2:])  # the 3rd and later are untouched
    monkeypatch.undo()
    tagwriteback.restore_entries(tagwriteback.find_entries(bk, bk.parent), apply=True, log=lambda m: None)
    assert {f.name: _sha(f) for f in src.glob("*.mp3")} == before


def test_read_backup_rejects_other_files():
    with pytest.raises(ValueError):
        tagwriteback.read_backup(b"not a backup at all")


def test_restore_tags_command_is_a_dry_run_by_default(tmp_path, capsys):
    from pomona import cli, config

    src = _album(tmp_path / "Album", n=2)
    bk = config.REPORTS / "tag_backups" / "20261128_010203_a1b2c3"
    tagwriteback.write_back(_cleaned(src, tmp_path), src, bk, log=lambda m: None)
    assert cli.main(["restore-tags", bk.name]) == 0
    assert "would restore 2 of 2" in capsys.readouterr().out
    assert all(str(ID3(str(f))["TIT2"]).endswith("cleaned") for f in src.glob("*.mp3"))
    assert cli.main(["restore-tags", str(src), "--yes"]) == 0
    assert all(str(ID3(str(f))["TIT2"]).endswith("original") for f in src.glob("*.mp3"))
    assert cli.main(["restore-tags", str(tmp_path / "nowhere")]) == 1


# ---- per-job paths and config files ---------------------------------------------------------------------------


def test_reports_of_same_second_jobs_do_not_collide():
    from pomona import config, jobs

    a, b = jobs.Job("send", "A", {}), jobs.Job("send", "B", {})
    a.report()
    b.report()
    assert len(list(config.REPORTS.glob("send_*.json"))) == 2
    assert jobs.tag_backup_dir(a) != jobs.tag_backup_dir(b)


def test_good_rules_clear_a_reported_problem():
    from pomona import config

    config.RULES.write_text("{bad", encoding="utf-8")
    assert config.rules_problem()
    config.RULES.write_text('{"catalog": {"country": "gb"}}', encoding="utf-8")
    assert config.rules_problem() is None and config.rules()["catalog"]["country"] == "gb"
    config.save_rule_switches({"lyrics": False})
    r = json.loads(config.RULES.read_text(encoding="utf-8"))
    assert r["catalog"]["country"] == "gb" and r["lyrics_check"]["enabled"] is False


def test_settings_with_unreadable_rules_reports_the_problem_through_the_api():
    from pomona import config, server

    config.RULES.write_text("{bad", encoding="utf-8")
    app = server.App(fake=True, watch=False)
    assert app.status()["rules_problem"]


def test_a_backup_from_before_manifests_restores_into_its_folder(tmp_path):
    """reports/tag_backup_<time>/ folders written by 1.0.0 have no manifest: --into names their music folder."""
    from pomona import cli

    src = _album(tmp_path / "Album", n=2)
    before = {f.name: _sha(f) for f in src.glob("*.mp3")}
    old = tmp_path / "tag_backup_20261127_232656"
    old.mkdir()
    cleaned = _cleaned(src, tmp_path)
    for f in sorted(src.glob("*.mp3")):  # what 1.0.0 did: a flat folder of .tagbak files
        (old / (f.name + ".tagbak")).write_bytes(tagwriteback.make_backup(f.read_bytes(), f.name))
        shutil.copyfile(cleaned / f.name, f)
    assert cli.main(["restore-tags", str(old), "--into", str(src), "--yes"]) == 0
    assert {f.name: _sha(f) for f in src.glob("*.mp3")} == before


def test_within_keeps_a_built_path_inside_its_folder(tmp_path):
    """Each path builder fed by a request value (an import's id, a track's key, a probe's name) checks on its own."""
    from pomona.core import fsutil

    assert fsutil.within(tmp_path, "send_20261129_210000_abcdef.json") == tmp_path / "send_20261129_210000_abcdef.json"
    assert (
        fsutil.within(tmp_path, "tag_backups", "20261129_210000_abcdef")
        == tmp_path / "tag_backups" / "20261129_210000_abcdef"
    )
    for bad in ("..", "../x.json", "a/../../x", "/etc/passwd", "", "."):
        with pytest.raises(ValueError, match="not a name inside"):
            fsutil.within(tmp_path, bad)
    with pytest.raises(ValueError):
        fsutil.within(tmp_path, "probes", "..", "..", "x.mp3")


def test_import_and_record_paths_refuse_names_that_leave_their_folder(tmp_path, monkeypatch):
    from pomona import config, imports
    from pomona.plugins.explicit_content.explicit import record

    monkeypatch.setattr(config, "REPORTS", tmp_path / "reports")
    assert imports.report_path("20261129_210000_abcdef").parent == tmp_path / "reports"
    with pytest.raises(ValueError):
        imports.backups_dir("../../x")
    st = record.Store(tmp_path / "explicit")
    with pytest.raises(ValueError):
        st.path("../" + "a" * 61)  # not a sha: refused before any path is made
    assert st.probe_file("a" * 64, "../x.mp3") is None  # not a probe name


# ---- settings.json that can't be read for a moment (code review, 5 Dec 2026) ----------------------------------------
def _hold(monkeypatch, path):
    """path can't be opened (another program has it, as an antivirus scan does) until the returned switch is off."""
    real = fsutil.read_text
    busy = {"on": True}

    def locked(p, *a, **k):
        if Path(p) == Path(path) and busy["on"]:
            raise PermissionError("in use by another program")
        return real(p, *a, **k)

    monkeypatch.setattr(fsutil, "read_text", locked)
    return busy


def test_settings_that_cant_be_opened_for_a_moment_are_never_saved_over(monkeypatch, caplog):
    """An antivirus scan holding settings.json made Pomona read the defaults (Import without review on), and the
    next save, which the watcher can make on its own, wrote them over the owner's settings."""
    config.save_settings({"import_without_review": False, "theme": "forest"})
    before = config.SETTINGS.read_text(encoding="utf-8")
    busy = _hold(monkeypatch, config.SETTINGS)
    s = config.settings()
    assert (s["import_without_review"], s["theme"]) == (False, "forest")  # the settings last read, not the defaults
    assert "the settings last read are used" in caplog.text
    with pytest.raises(config.SettingsBusy, match="nothing was saved"):
        config.save_settings({"shown_device": "0000"})
    assert config.SETTINGS.read_text(encoding="utf-8") == before
    busy["on"] = False
    s = config.save_settings({"auto_refresh_minutes": 10})
    assert (s["import_without_review"], s["theme"], s["auto_refresh_minutes"]) == (False, "forest", 10)


def test_settings_that_arent_settings_are_kept_aside_and_the_last_read_carry_on(caplog):
    config.save_settings({"theme": "forest"})
    config.SETTINGS.write_text("[1, 2", encoding="utf-8")  # not JSON any more
    assert config.settings()["theme"] == "forest"  # read earlier this run
    assert config.save_settings({"auto_refresh_minutes": 10})["theme"] == "forest"
    kept = list(config.SETTINGS.parent.glob("settings.json.unreadable-*"))
    assert [k.read_text(encoding="utf-8") for k in kept] == ["[1, 2"] and "can't be used" in caplog.text
    assert json.loads(config.SETTINGS.read_text(encoding="utf-8"))["auto_refresh_minutes"] == 10


def test_settings_unreadable_before_any_read_are_the_defaults_and_still_not_saved_over(monkeypatch):
    config.SETTINGS.write_text(json.dumps({"theme": "forest"}), encoding="utf-8")
    config._last_good.clear()  # a new run: nothing read yet
    _hold(monkeypatch, config.SETTINGS)
    assert config.settings()["theme"] == config.DEFAULTS["theme"]
    with pytest.raises(config.SettingsBusy):
        config.save_settings({"theme": "daylight"})
    assert json.loads(config.SETTINGS.read_text(encoding="utf-8")) == {"theme": "forest"}
