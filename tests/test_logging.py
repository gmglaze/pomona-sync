"""Logging (WP14): one logger per module under "pomona", every swallowed exception logged or caught by its type,
the app version in each job's report, and no token in any log line."""

import asyncio
import http.client
import importlib
import json
import logging
import pkgutil
import urllib.error

import pytest
from mutagen.id3 import ID3, TXXX

import pomona
from conftest import make_track
from helpers_logic import ape
from pomona import config, jobs, updater
from pomona.core import albumcheck, atcsync, cover, tagclean
from pomona.jobs import kinds
from sim.media import song_frames

# Importing pomona.__main__ would run the command line.
MODULES = sorted(m.name for m in pkgutil.walk_packages(pomona.__path__, "pomona.") if m.name != "pomona.__main__")


def test_each_module_logs_to_its_own_logger_under_pomona():
    """app.log keeps everything: a module's logger has no handler or level of its own, so its records go up through
    "pomona" to the root logger's file handler, with the module's name in the line."""
    seen = []
    for name in MODULES:
        mod = importlib.import_module(name)
        for attr in ("log", "logger"):
            lg = getattr(mod, attr, None)
            if isinstance(lg, logging.Logger):
                seen.append(name)
                assert lg.name == name, f"{name}.{attr} is {lg.name!r}; use logging.getLogger(__name__)"
                assert lg.handlers == [] and lg.level == logging.NOTSET and lg.propagate, name
    assert {"pomona.server", "pomona.jobs.manager", "pomona.updater"} <= set(seen)
    top = logging.getLogger("pomona")
    assert top.handlers == [] and top.propagate


# ---- swallowed errors in the engine: each caught by its type or for a stated reason, logged, and the work goes on ----


def test_an_advisory_without_a_value_is_no_advisory(caplog):
    t = ID3()
    t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text=[]))
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert tagclean.advisory(t) is None
    assert "ITUNESADVISORY ignored: IndexError" in caplog.text


def test_a_damaged_ape_block_is_logged_and_the_copy_still_made(tmp_path, caplog):
    src = tmp_path / "Album One"
    p = make_track(
        src, "01 First Song.mp3", song_frames("First Song", "Example Artist", "Album One", "Example Artist", 1)
    )
    with open(p, "ab") as f:
        f.write(ape(items=b"\xff\x00\x00\x00\x00\x00\x00\x00Title\x00Hello"))  # an item longer than the block
    with caplog.at_level(logging.WARNING, logger="pomona"):
        rep = tagclean.clean_album(src, tmp_path / "out")
    assert [t["out_file"] for t in rep["tracks"]] == ["01 First Song.mp3"] and (
        tmp_path / "out" / "01 First Song.mp3"
    ).exists()
    assert "01 First Song.mp3: the APEv2 block could not be removed: APEBadItemError" in caplog.text


def test_no_ape_block_is_the_usual_case_and_says_nothing(tmp_path, caplog):
    src = tmp_path / "Album One"
    make_track(src, "01 First Song.mp3", song_frames("First Song", "Example Artist", "Album One", "Example Artist", 1))
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        tagclean.clean_album(src, tmp_path / "out")
    assert "APEv2" not in caplog.text


def test_bytes_without_a_tag_have_no_cover(caplog):
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert cover.front_cover(b"not an mp3 at all") is None
    assert "no readable ID3 tag, so no cover" in caplog.text


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("no network"), http.client.IncompleteRead(b"half"), ValueError("unknown url type")],
)
def test_a_cover_that_cannot_be_fetched_is_a_note_whatever_the_fetch_raised(error, caplog):
    def urlopen(req, timeout=None):
        raise error

    f = {"notes": []}
    cat = {"collection": {"name": "Album One", "artwork600": "https://example.com/art/1/600x600bb.jpg"}}
    with caplog.at_level(logging.DEBUG, logger="pomona"), pytest.MonkeyPatch.context() as mp:
        mp.setattr(albumcheck.urllib.request, "urlopen", urlopen)
        albumcheck._fetch_missing_cover(cat, [{"has_cover": False}], {}, f, log=lambda m: None)
    assert "cover_jpeg" not in f and f["notes"][0].startswith("no cover in the files, and Apple's cover could not be")
    assert "Apple's cover for 'Album One' could not be fetched" in caplog.text


def test_a_staging_folder_that_cannot_be_listed_counts_as_not_empty(caplog):
    class Afc:
        async def listdir(self, path):
            raise ConnectionError("the iPod was unplugged")

    s = atcsync.AtcSession(
        None, Afc(), library_id="L", anchor="1", keep_anchor="1", host_name="h", host_version="v", log=lambda m: None
    )
    with caplog.at_level(logging.WARNING, logger="pomona"):
        assert asyncio.run(s.staging_empty()) is False
    assert "could not list the iPod's staging folder: ConnectionError: the iPod was unplugged" in caplog.text


def test_closing_the_sync_service_on_the_way_out_never_raises(caplog):
    class Svc:
        async def close(self):
            raise ConnectionResetError("gone")

    s = atcsync.AtcSession(
        None, None, library_id="L", anchor="1", keep_anchor="1", host_name="h", host_version="v", log=lambda m: None
    )
    s.svc = Svc()
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        asyncio.run(s.__aexit__(None, None, None))
    assert "closing the iPod's sync service: ConnectionResetError: gone" in caplog.text


# ---- the jobs ------------------------------------------------------------------------------------------------------


def _report(job):
    return json.loads((config.REPORTS / f"{job.kind}_{job.uid}.json").read_text(encoding="utf-8"))


def test_a_job_report_records_the_version_that_ran_it(tmp_path):
    (tmp_path / "Album One").mkdir()
    j = jobs.Manager().run_now(jobs.Job("audit", "Check", {"folder": str(tmp_path / "Album One")}, device=False))
    rep = _report(j)
    assert rep["app_version"] == updater.current_version() and rep["app_version"].startswith(pomona.__version__)
    assert {k: v for k, v in rep.items() if k != "app_version"} == json.loads(json.dumps(j.view(full=True)))
    assert "app_version" not in j.view(full=True)  # the API's view of the job doesn't change


def test_a_failed_job_report_records_the_version_too(monkeypatch, caplog):
    monkeypatch.setattr(updater, "current_version", lambda: "9.9.9-rc.1")
    j = jobs.Job("audit", "Check", {"folder": "/no/such/folder"}, device=False)
    with caplog.at_level(logging.INFO, logger="pomona"):
        jobs.Manager().run_now(j)
    assert j.state == "failed" and _report(j)["app_version"] == "9.9.9-rc.1"
    assert f"job {j.uid} (audit) stopped: SyncError: not a folder" in caplog.text  # app.log has it too
    assert "Traceback" not in caplog.text  # a SyncError is a stop the job explains, not a crash


def test_an_unexpected_job_error_goes_to_the_log_with_its_traceback(monkeypatch, caplog):
    def boom(manager, job):
        raise KeyError("folder")

    monkeypatch.setitem(kinds.LOCAL, "audit", boom)
    j = jobs.Job("audit", "Check", {}, device=False)
    with caplog.at_level(logging.INFO, logger="pomona"):
        jobs.Manager().run_now(j)
    assert j.state == "failed" and j.error == "KeyError: 'folder'" and j.log[-1].endswith("STOPPED: KeyError: 'folder'")
    assert "Traceback" in caplog.text and "boom" in caplog.text


def test_no_tasklist_means_itunes_is_not_open(monkeypatch, caplog):
    def run(*a, **k):
        raise FileNotFoundError("tasklist")

    monkeypatch.setattr(jobs, "IS_WINDOWS", True)
    monkeypatch.setattr(jobs.subprocess, "run", run)
    monkeypatch.setitem(jobs._itunes, "at", 0.0)
    with caplog.at_level(logging.WARNING, logger="pomona"):
        assert jobs.itunes_running() is False
    assert "could not ask Windows whether iTunes is open: tasklist" in caplog.text


@pytest.mark.parametrize(
    "kind, params",
    [("send", {}), ("send", {"files": 3}), ("remove", ["not", "a", "dict"]), ("preview", {"folder": None})],
)
def test_params_of_another_shape_get_no_first_song_count(kind, params, caplog):
    with caplog.at_level(logging.DEBUG, logger="pomona"):
        assert jobs._songs_in(kind, params) == 0
    assert f"no first song count for a {kind} job" in caplog.text


def test_a_single_whose_cover_cannot_be_fetched_keeps_none_and_says_why(monkeypatch, caplog):
    from pomona.jobs.kinds import fix_covers

    def fetch(url):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(fix_covers, "_fetch", fetch)
    hit = {"artwork600": "https://example.com/600x600bb.jpg", "album": "First Song - Single"}
    monkeypatch.setattr(fix_covers.catalog, "lookup_tracks", lambda one, cache: {"tracks": {1: hit}})
    fc = fix_covers.FixCovers(None, jobs.Job("fix_covers", "Covers", {}))
    fc.found, fc.why = {}, {}
    with caplog.at_level(logging.WARNING, logger="pomona"):
        asyncio.run(
            fc._single_cover({"sync_id": "7", "title": "First Song", "artist": "Example Artist", "total_time_ms": 1500})
        )
    assert fc.found == {} and fc.why == {}
    assert "could not fetch Apple's cover for 'First Song': URLError" in caplog.text
