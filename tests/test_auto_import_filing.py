"""Filing (pomona/filing.py): once an album from the incoming folder is on the main iPod, read back and checked, and
its cleaned tags are written back, its folder moves to the done folder under its own name. When something stands in
the way it stays, and Activity says why. Settings: file_done, file_from, file_to."""

import json
import os
from pathlib import Path

import pytest

from pomona import config, jobs
from pomona.jobs.kinds import send as send_mod
from pomona.plugins.auto_import import filing
from sim import album_folder


@pytest.fixture
def library(tmp_path):
    """A music folder with new and done in it, the library root, and filing switched on."""
    root = tmp_path / "music"
    (root / "new").mkdir(parents=True)
    (root / "done").mkdir()
    offline = {"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}  # no network, as in tests elsewhere
    config.RULES.write_text(json.dumps({"library_roots": [str(root)], **offline}), encoding="utf-8")
    config.save_settings({"file_done": True, "file_from": str(root / "new"), "file_to": str(root / "done")})
    return root


def _send(folder, **params):
    return jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(folder), **params}))


# ---- settings -----------------------------------------------------------------------------------------------------
def test_filing_is_off_until_switched_on():
    assert config.settings()["file_done"] is False and filing.folders() is None


def test_the_folders_must_be_inside_the_music_folders(library, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(ValueError, match=r"file_to.*inside one of the music folders"):
        config.save_settings({"file_to": str(tmp_path / "elsewhere")})
    for bad in ("relative/path", str(library / "missing"), 5):
        with pytest.raises(ValueError, match="file_from"):
            config.save_settings({"file_from": bad})
    assert config.save_settings({"file_from": ""})["file_from"] == ""  # empty: filing does nothing


def test_only_a_folder_directly_in_the_incoming_folder_is_filed(library):
    assert filing.applies(library / "new" / "Album")
    assert not filing.applies(library / "new" / "Album" / "CD1")
    assert not filing.applies(library / "done" / "Album")
    config.save_settings({"file_done": False})
    assert not filing.applies(library / "new" / "Album")


# ---- the album is filed -------------------------------------------------------------------------------------------
def test_a_finished_album_moves_to_done(library, sim_ipod):
    src = album_folder(library / "new" / "Album One", ["First Song", "Second Song"])
    j = _send(src)
    assert j.state == "done" and j.verdict == "PASS", j.error
    dest = library / "done" / "Album One"
    assert not src.exists() and len(list(dest.glob("*.mp3"))) == 2
    assert j.result["filed"] == {"moved_to": str(dest), "why": None}
    assert j.log[-1].endswith("filed: moved Album One to done")


def test_a_filed_albums_row_in_activity_still_shows_its_cover(library, sim_ipod):
    """14 Dec 2026: Done rows of albums filed after their import (5 Seconds of Summer, Anitta, Kylie Minogue) showed no
    cover: it was looked for in the incoming folder they had left."""
    from pomona import imports
    from sim.media import jpeg

    src = album_folder(library / "new" / "Album One", ["First Song", "Second Song"])
    (src / "cover.jpg").write_bytes(jpeg((300, 300)))
    j = _send(src)
    assert j.state == "done" and not src.exists(), j.error
    dest = library / "done" / "Album One"
    assert imports.folder_of(jobs.Manager(), j.uid) == str(dest)
    assert imports.cover(Path(imports.folder_of(jobs.Manager(), j.uid) or "")) is not None


def test_an_album_already_on_the_ipod_is_filed_too_with_its_tags_written_back(library, sim_ipod, monkeypatch):
    src = album_folder(library / "new" / "Album One", ["First Song", "Second Song"])
    config.save_settings({"file_done": False})
    assert _send(src).verdict == "PASS"  # on the iPod before filing was switched on
    config.save_settings({"file_done": True})
    wrote = []
    real = send_mod.album.write_back
    monkeypatch.setattr(send_mod.album, "write_back", lambda *a, **k: wrote.append(1) or real(*a, **k))
    j = _send(src)
    assert j.verdict == "PASS" and j.result["ops"] == 0 and wrote == [1]
    assert j.result["filed"]["moved_to"] == str(library / "done" / "Album One")


def test_with_filing_off_the_folder_stays_and_nothing_is_said(library, sim_ipod):
    config.save_settings({"file_done": False})
    src = album_folder(library / "new" / "Album One", ["First Song"])
    j = _send(src)
    assert src.is_dir() and "filed" not in j.result and not any("stays in" in line for line in j.log)


def test_an_album_outside_the_incoming_folder_is_left_alone(library, sim_ipod):
    src = album_folder(library / "elsewhere" / "Album One", ["First Song"])
    j = _send(src)
    assert src.is_dir() and "filed" not in j.result


# ---- what keeps it in the incoming folder -------------------------------------------------------------------------
def test_a_selection_of_songs_stays(library, sim_ipod):
    src = album_folder(library / "new" / "Album One", ["First Song", "Second Song"])
    first = sorted(p.name for p in src.glob("*.mp3"))[0]
    j = _send(src, files=[first])
    assert j.verdict == "PASS" and src.is_dir()
    assert j.result["filed"] == {"moved_to": None, "why": "only some of its songs were sent"}
    assert j.log[-1].endswith("stays in new: only some of its songs were sent")


def test_a_name_already_in_done_stays(library, sim_ipod):
    (library / "done" / "Album One").mkdir()
    src = album_folder(library / "new" / "Album One", ["First Song"])
    j = _send(src)
    assert src.is_dir() and j.result["filed"]["why"] == "Album One is in the done folder already"


def test_a_failed_write_back_stays(library, sim_ipod, monkeypatch):
    src = album_folder(library / "new" / "Album One", ["First Song"])
    monkeypatch.setattr(
        send_mod.album, "write_back", lambda *a, **k: [{"file": "x.mp3", "changed": False, "error": "x"}]
    )
    j = _send(src)
    assert src.is_dir() and j.result["filed"]["why"] == "the tags couldn't be written back to 1 of its songs"


def test_a_folder_that_cant_be_moved_stays_and_says_why(library, sim_ipod, monkeypatch):
    src = album_folder(library / "new" / "Album One", ["First Song"])

    def refuse(*a, **k):
        raise PermissionError("in use by another program")

    monkeypatch.setattr(filing.shutil, "move", refuse)
    j = _send(src)
    assert src.is_dir() and j.result["filed"]["why"] == "it couldn't be moved (PermissionError)"
    assert "in use by another program" in j.log[-1]


def test_an_import_stopped_for_review_isnt_filed(library, sim_ipod, monkeypatch):
    src = album_folder(library / "new" / "Album One", ["First Song"])
    monkeypatch.setattr(send_mod.concerns, "concerns", lambda *a, **k: [{"kind": "x", "reason": "a look is needed"}])
    j = _send(src, auto=True)
    assert j.verdict == "REVIEW" and src.is_dir() and "filed" not in j.result


class _Job:
    def __init__(self, verdict="PASS", params=None, title="Send", state="running"):
        self.verdict, self.params, self.title, self.state = verdict, params or {}, title, state


@pytest.mark.parametrize(
    ("job", "wb", "why"),
    [
        (_Job("CHECK"), None, "the send ended CHECK"),
        (_Job(None), None, "the send ended without a verdict"),
        (_Job(params={"files": ["a.mp3"]}), None, "only some of its songs were sent"),
        (
            _Job(),
            [{"file": "a", "error": "locked"}, {"file": "b", "changed": True}],
            "the tags couldn't be written back to 1 of its songs",
        ),
    ],
)
def test_blockers(tmp_path, job, wb, why):
    (tmp_path / "A").mkdir()
    (tmp_path / "done").mkdir()
    assert filing.blocker(job, tmp_path / "A", wb, [], tmp_path / "done") == why


def test_blockers_about_the_folders_other_jobs_and_decisions(tmp_path):
    a, done, job = tmp_path / "A", tmp_path / "done", _Job()
    assert filing.blocker(job, a, None, [], done) == "the folder is no longer there"
    a.mkdir()
    assert filing.blocker(job, a, None, [], done) == f"the done folder ({done}) isn't there"
    done.mkdir()
    scan = _Job(params={"folder": str(a) + os.sep}, title="Scan A for explicit words", state="queued")
    assert filing.blocker(job, a, None, [job, scan], done) == "another job is using it (Scan A for explicit words)"
    held = "2 of its songs wait for an explicit-content decision (Cleanup)"
    assert filing.blocker(job, a, None, [], done, lambda f: held) == held  # a gate holds it
    assert filing.blocker(job, a, None, [job], done) == ""


# ---- the explicit-content records follow the songs ------------------------------------------------------------------
def _record(sha, file, decided):
    from pomona.plugins.explicit_content.explicit import service

    rec = {
        "version": 1,
        "sha": sha,
        "file": str(file),
        "name": file.name,
        "created": 0.0,
        "updated": 0.0,
        "state": "review",
        "stage": "S7",
        "note": None,
        "candidates": [
            {"action": "clean", "status": "confirmed", **({"decision": {"approve": True}} if decided else {})}
        ],
    }
    service.store().save(rec)
    return rec


def test_songs_waiting_for_an_explicit_decision_keep_the_album_in_new(library, sim_ipod):
    src = album_folder(library / "new" / "Album One", ["First Song"])
    _record("a" * 64, next(src.glob("*.mp3")), decided=False)
    j = _send(src)
    assert src.is_dir() and j.result["filed"]["why"] == "1 of its songs wait for an explicit-content decision (Cleanup)"


def test_the_explicit_records_of_a_filed_album_point_at_its_new_place(library, sim_ipod):
    from pomona.plugins.explicit_content.explicit import service

    src = album_folder(library / "new" / "Album One", ["First Song"])
    song = next(src.glob("*.mp3"))
    _record("b" * 64, song, decided=True)
    _record("c" * 64, library / "new" / "Other" / "x.mp3", decided=True)  # another album's, untouched
    assert _send(src).result["filed"]["moved_to"]
    assert service.store().load("b" * 64)["file"] == str(library / "done" / "Album One" / song.name)
    assert service.store().load("c" * 64)["file"] == str(library / "new" / "Other" / "x.mp3")


# ---- the window -------------------------------------------------------------------------------------------------
def test_the_plugin_has_its_settings_group_and_history_shows_where_the_folder_went(api):
    app, _port, req = api
    h = {"X-Token": app.token}
    got = json.loads(req("/api/settings", headers=h)[2])
    mine = next(p for p in got["plugins"] if p["id"] == "auto_import")
    assert [s["key"] for s in mine["settings"]] == ["file_from", "file_to", "file_done"]  # its own Settings group
    assert (
        "filingSettings" not in req("/static/settings.js")[2] and '<script src="/static/filing.js"' not in req("/")[2]
    )
    js = req("/static/plugins/auto_import/ui/ready.js")[2]
    assert "function aiFiled(r)" in js  # a finished import's row in Activity


def test_a_history_line_carries_the_filing_outcome(library, sim_ipod):
    from pomona import imports

    src = album_folder(library / "new" / "Album One", ["First Song"])
    j = _send(src)
    line = imports.summary(j.uid, j.view(full=True))
    assert line["filed"] == {"moved_to": str(library / "done" / "Album One"), "why": None}
    assert imports.summary("x", {"params": {}, "result": {}})["filed"] is None
