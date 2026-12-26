"""The explicit-content review workflow: the songs an import's checks flagged as maybe explicit, where each one stands
(the plugin route POST songs, from the records) and a scan of just those songs from the review; filing waiting for them
while the audio scan is on and set up; and EXPLICIT on a song confirmed explicit (Keep explicit, and the original of a
clean version), written with tag backups that restore-tags undoes, and carried to the iPod by the next send. Made-up
songs and masked tokens only."""

import io
import json
import threading
import time
from pathlib import Path

import pytest
from mutagen.id3 import APIC, COMM, ID3, TIT2, TPE1, TRCK, TXXX

from conftest import jpeg, make_track
from helpers_explicit import POL, install_fake_worker
from pomona import config, imports, jobs
from pomona.core import tagclean, tagwriteback
from pomona.jobs import concerns
from pomona.plugins.auto_import import filing
from pomona.plugins.explicit_content import jobs as explicit_kind
from pomona.plugins.explicit_content.explicit import gate, install, mark, pipeline, record, service, worker
from sim import album_folder

NOT_FOUND = {"found": False, "instrumental": False, "strong": 0, "mild": 0, "labels": [], "match": None}
STRONG = {"found": True, "instrumental": False, "strong": 2, "mild": 0, "labels": ["s-word"], "match": {"id": 1}}


def song(folder, name="02 Some Artist - Loud Song.mp3", title="Loud Song", repeat=2, extra=()):
    """A tagged song with a cover (no title frame for title None); repeat gives it audio of its own (a record is named
    by its audio)."""
    frames = [TPE1(text="Some Artist"), TRCK(text="02"), APIC(mime="image/jpeg", type=3, data=jpeg()), *extra]
    if title is not None:
        frames.insert(0, TIT2(text=title))
    return make_track(folder, name, frames, repeat=repeat)


def cand(cid="c1", decision=None, located=True):
    c = {
        "id": cid,
        "t0": 12.5,
        "t1": 12.8,
        "label": "s-word",
        "cls": "strong",
        "masked": "s***",
        "action": "clean",
        "status": "confirmed",
        "rule": "predicted",
        "reason": "heard where the lyrics have it",
        "evidence": {
            "reads_agreeing": 2,
            "reads_run": 6,
            "p_max": 0.7,
            "models": ["base"],
            "lyric": "predicted",
            "flags": {
                "loop": False,
                "tail": False,
                "lyric_predicted": True,
                "near_hook_word": False,
                "sub_gate": False,
            },
            "hits": [],
            "apple": None,
        },
        "window": [12.455, 12.87],
    }
    if located:
        c["locate"] = {
            "seg": [2.5, 22.8],
            "vocal_share": 0.1,
            "shares": {"vocals": 0.1},
            "onset_found": True,
            "onset_shift_ms": 0,
            "t0": 0.2,
            "t1": 0.5,
            "d_prev": None,
            "d_next": None,
            "local_peak": 0.5,
        }
        c["techniques"], c["technique"] = ["mute"], "mute"
    if decision:
        c["decision"] = {"by": "human", "action": decision, "technique": "mute", "offset_ms": 0, "at": 1.0}
    return c


def rec_for(f, state="review", cands=None, marker=None, **extra):
    """A record of the song at f (named by its audio), saved in the data folder's store."""
    r = record.new(tagwriteback.audio_sha(Path(f).read_bytes()), Path(f))
    r["state"], r["stage"] = state, "S7"
    r["candidates"] = [cand()] if cands is None else cands
    r["song"] = {
        "artist": "Some Artist",
        "lead_artist": "Some Artist",
        "title": "Loud Song",
        "version": None,
        "is_remix": False,
        "marker": marker,
        "source": "tags",
        "duration": 1.5,
        "apple": None,
        "apple_note": "the catalogue is switched off",
    }
    r.update(extra)
    service.store().save(r)
    return r


def roots(tmp_path, **rules):
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")], **rules}), encoding="utf-8")


# ---- the marking conventions (install.py) ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "name", "want"),
    [
        ("Loud Song", "", "Loud Song EXPLICIT"),
        ("Loud Song EXPLICIT", "", "Loud Song EXPLICIT"),
        ("Loud Song (Explicit)", "", "Loud Song (Explicit)"),
        (None, "02. Some Artist - Loud Song.mp3", "Loud Song EXPLICIT"),
        ("Loud Song (feat. Guest)", "", "Loud Song (feat. Guest) EXPLICIT"),
    ],
)
def test_the_explicit_title(title, name, want):
    assert install.explicit_title(title, name) == want


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("02 Loud Song.mp3", "02 Loud Song EXPLICIT.mp3"),
        ("02 Loud Song EXPLICIT.mp3", "02 Loud Song EXPLICIT.mp3"),
        ("Some Artist - Loud Song (Kilo Remix).mp3", "Some Artist - Loud Song (Kilo Remix) EXPLICIT.mp3"),
    ],
)
def test_the_explicit_file_name(name, want):
    assert install.explicit_name(name) == want and install.name_marker(want) == "EXPLICIT"


def test_a_clean_version_is_never_marked_explicit():
    with pytest.raises(install.InstallError, match="marked CLEAN"):
        install.explicit_title("Loud Song CLEAN")
    with pytest.raises(install.InstallError, match="named CLEAN"):
        install.explicit_name("02 Loud Song CLEAN.mp3")
    assert install.name_marker("02 Loud Song.mp3") is None and install.name_marker("02 Loud Song CLEAN.mp3") == "CLEAN"


def test_tag_explicit_sets_the_title_and_advisory_and_keeps_everything_else(tmp_path):
    extra = (COMM(encoding=3, lang="eng", desc="", text="a note"), TXXX(desc="iTunesAdvisory", text="0"))
    f = song(tmp_path, extra=extra)
    with open(f, "ab") as fh:  # an ID3v1 block at the end stays where it is
        fh.write(b"TAG" + b"\0" * 125)
    data = f.read_bytes()
    out = install.tag_explicit(data, f.name)
    t = ID3(io.BytesIO(out))
    assert str(t["TIT2"]) == "Loud Song EXPLICIT" and tagclean.advisory(t) == 1
    assert [k for k in t if k.upper() == "TXXX:ITUNESADVISORY"] == ["TXXX:ITUNESADVISORY"]  # one advisory, not two
    assert str(t["TPE1"]) == "Some Artist" and str(t["TRCK"]) == "02" and str(t["COMM::eng"]) == "a note"
    assert t.getall("APIC")[0].data == jpeg() and out.endswith(data[-128:])
    assert tagwriteback.split(out)[1] == tagwriteback.split(data)[1]
    assert install.tag_explicit(out, f.name) == out  # marked already: left as it is


def test_tag_explicit_refuses_a_marking_that_would_change_another_tag(tmp_path, monkeypatch):
    f = song(tmp_path)
    seen = iter([{"TPE1": "Some Artist"}, {"TPE1": "Someone Else"}])
    monkeypatch.setattr(install, "_frames", lambda data: next(seen))
    with pytest.raises(install.InstallError, match="would change its other tags"):
        install.tag_explicit(f.read_bytes(), f.name)


def test_tag_explicit_takes_a_missing_title_from_the_file_name(tmp_path):
    f = song(tmp_path, name="02. Some Artist - Loud Song.mp3", title=None)
    assert str(ID3(io.BytesIO(install.tag_explicit(f.read_bytes(), f.name)))["TIT2"]) == "Loud Song EXPLICIT"


# ---- one file's tags rewritten with a backup (tagwriteback.rewrite) --------------------------------------------------


def test_rewrite_backs_up_swaps_reads_back_and_restore_tags_undoes_it(tmp_path):
    f = song(tmp_path / "Album")
    before = f.read_bytes()
    after = install.tag_explicit(before, f.name)
    target = f.with_name(install.explicit_name(f.name))
    backups = tmp_path / "tag_backups" / "job1"
    entry = tagwriteback.rewrite(backups, f, before, after, target)
    assert not f.exists() and target.read_bytes() == after
    assert entry["renamed_to"] == str(target) and entry["sha256_after"] != entry["sha256_before"]
    entries = tagwriteback.find_entries(backups, backups.parent)
    assert [e["source"] for e in entries] == [str(f)]
    tagwriteback.restore_entries(entries, apply=True, log=lambda m: None)
    assert f.read_bytes() == before and not target.exists()


def test_rewrite_in_place_keeps_the_name(tmp_path):
    f = song(tmp_path / "Album", name="02 Loud Song EXPLICIT.mp3", title="Loud Song")
    before = f.read_bytes()
    entry = tagwriteback.rewrite(tmp_path / "b", f, before, install.tag_explicit(before, f.name))
    assert entry["renamed_to"] is None and str(ID3(f)["TIT2"]) == "Loud Song EXPLICIT"


def test_rewrite_refuses_and_writes_nothing(tmp_path):
    f = song(tmp_path / "Album")
    before = f.read_bytes()
    after = install.tag_explicit(before, f.name)
    target = f.with_name(install.explicit_name(f.name))
    b = tmp_path / "b"
    with pytest.raises(ValueError, match="not beside"):
        tagwriteback.rewrite(b, f, before, after, tmp_path / "elsewhere" / target.name)
    with pytest.raises(ValueError, match="change the audio"):
        tagwriteback.rewrite(b, f, before, after[:-1000], target)
    f.write_bytes(after)  # someone else changed its tags since it was read
    with pytest.raises(ValueError, match="changed since it was read"):
        tagwriteback.rewrite(b, f, before, after, target)
    f.write_bytes(before)
    target.write_bytes(b"someone else's")
    with pytest.raises(FileExistsError, match="already exists"):
        tagwriteback.rewrite(b, f, before, after, target)
    assert f.read_bytes() == before and not b.exists()


# ---- a clean version marks its original EXPLICIT (install.install) --------------------------------------------------


def test_a_clean_version_marks_its_original_explicit_before_it_moves(tmp_path):
    album = tmp_path / "Music" / "Album One"
    f = song(album)
    data = f.read_bytes()
    rendered = make_track(tmp_path / "work", "clean.mp3", repeat=2)
    backups = tmp_path / "tag_backups" / "job1"
    done = install.install(f, rendered, data, "beside", backups)
    moved = tmp_path / "Music" / "_to_delete" / "Album One" / "02 Some Artist - Loud Song EXPLICIT.mp3"
    assert done["moved_to"] == str(moved) and not f.exists()
    t = ID3(moved)
    assert str(t["TIT2"]) == "Loud Song EXPLICIT" and tagclean.advisory(t) == 1
    assert tagwriteback.audio_sha(moved.read_bytes()) == tagwriteback.audio_sha(data)
    c = ID3(album / "02 Some Artist - Loud Song CLEAN.mp3")
    assert str(c["TIT2"]) == "Loud Song CLEAN" and tagclean.advisory(c) == 2
    tagwriteback.restore_entries(tagwriteback.find_entries(backups, backups.parent), apply=True, log=lambda m: None)
    assert f.read_bytes() == data and not moved.exists()  # its old tags and its place back


def test_an_original_named_clean_is_refused_before_anything_is_written(tmp_path):
    f = song(tmp_path / "Album", name="02 Loud Song CLEAN.mp3", title="Loud Song")
    with pytest.raises(install.InstallError):
        install.install(f, make_track(tmp_path / "w", "c.mp3", repeat=2), f.read_bytes(), "beside", tmp_path / "b")
    assert f.exists() and not (tmp_path / "b").exists()


# ---- Keep explicit: the decision -----------------------------------------------------------------------------------


def test_keep_explicit_and_undo(tmp_path):
    f = song(tmp_path / "Album")
    sha = rec_for(f)["sha"]
    view = service.decide({"sha": sha, "action": "keep_explicit"})
    assert view["state"] == "kept" and view["pending"] == 0 and view["kept"]["was"] == "review"
    assert view["kept"]["marked"] is None
    assert service.decide({"sha": sha, "action": "keep_explicit"})["state"] == "kept"  # again: no change
    with pytest.raises(ValueError, match="kept explicit: undo that first"):
        service.decide({"sha": sha, "id": "c1", "action": "not_explicit"})
    view = service.decide({"sha": sha, "action": "undo_keep"})
    assert view["state"] == "review" and view["pending"] == 1 and view["kept"] is None
    approved = rec_for(song(tmp_path / "Album", "03 Other.mp3", repeat=3), "approved", [cand(decision="approve")])
    service.decide({"sha": approved["sha"], "action": "keep_explicit"})
    assert service.decide({"sha": approved["sha"], "action": "undo_keep"})["state"] == "approved"


def test_a_song_the_scan_heard_nothing_in_can_be_marked_explicit_and_undone(tmp_path):
    """8 Dec 2026 (Mark explicit): a chant under the beat that no scan placed; the owner heard it. It is Keep explicit
    on a song settled clean, and its undo puts the clean state back."""
    sha = rec_for(song(tmp_path / "Album"), "clean", [])["sha"]
    view = service.decide({"sha": sha, "action": "keep_explicit"})
    assert view["state"] == "kept" and view["kept"]["was"] == "clean" and view["kept"]["marked"] is None
    assert service.decide({"sha": sha, "action": "undo_keep"})["state"] == "clean"


@pytest.mark.parametrize(
    ("state", "marker", "action", "error"),
    [
        ("installed", None, "keep_explicit", "already installed"),
        ("referenced", None, "keep_explicit", "scan hasn't finished"),
        ("review", "CLEAN", "keep_explicit", "a clean version"),
        ("review", None, "undo_keep", "isn't kept explicit"),
    ],
)
def test_keep_explicit_refusals(tmp_path, state, marker, action, error):
    sha = rec_for(song(tmp_path / "Album"), state, marker=marker)["sha"]
    with pytest.raises(ValueError, match=error):
        service.decide({"sha": sha, "action": action})


def test_a_marked_song_has_no_undo_but_restore_tags(tmp_path):
    kept = {"by": "human", "at": 1.0, "was": "review", "marked": 2.0, "job": "20261201_101500_a1b2c3"}
    sha = rec_for(song(tmp_path / "Album"), "kept", kept=kept)["sha"]
    with pytest.raises(ValueError, match="pomona restore-tags 20261201_101500_a1b2c3"):
        service.decide({"sha": sha, "action": "undo_keep"})
    with pytest.raises(ValueError, match="no such track"):
        service.keep("ef" * 32, True)
    with pytest.raises(ValueError, match="action must be"):
        service.decide({"sha": sha, "action": "forget"})


def test_a_kept_track_stays_kept_and_waits_for_nothing(tmp_path):
    r = rec_for(song(tmp_path / "Album"))
    assert record.waiting(r) == 1
    r["kept"] = {"by": "human", "at": 1.0, "was": "review", "marked": None, "job": None}
    assert record.settle(r) == "kept" and record.waiting(r) == 0
    r2 = rec_for(song(tmp_path / "Album", "03 x.mp3", repeat=3), "installed")
    assert record.settle(r2) == "installed" and record.waiting(r2) == 0


def test_only_a_kept_track_is_marked(tmp_path):
    r = rec_for(song(tmp_path / "Album"))
    with pytest.raises(ValueError, match="is not kept explicit"):
        mark.mark_track(service.store(), r, tmp_path / "b")


def test_a_scan_leaves_a_kept_track_alone(tmp_path):
    f = song(tmp_path / "Album")
    rec_for(f, "kept", kept={"by": "human", "at": 1.0, "was": "review", "marked": None, "job": None})
    ctx = pipeline.Context(
        store=service.store(), pol=POL, worker=None, worker_note=worker.NOT_SET_UP, cache_dir=tmp_path
    )
    assert pipeline.scan_track(ctx, f)["state"] == "kept"


def test_the_queue_lists_a_kept_track_with_the_done_ones(tmp_path):
    rec_for(
        song(tmp_path / "Album"), "kept", kept={"by": "human", "at": 1.0, "was": "review", "marked": 2.0, "job": None}
    )
    rec_for(song(tmp_path / "Album", "03 x.mp3", repeat=3))
    q = service.queue()
    assert [t["state"] for t in q["tracks"]] == ["review", "kept"] and q["tracks"][1]["kept"]["marked"] == 2.0
    from pomona.cleanup import Context
    from pomona.plugins.explicit_content import cleanup as explicit

    assert explicit.state(Context(library=None))["badge"] == 1  # the kept track's word waits for nobody


# ---- Keep explicit: the explicit_mark job ----------------------------------------------------------------------------


def _keep(f):
    sha = rec_for(f)["sha"]
    service.decide({"sha": sha, "action": "keep_explicit"})
    return sha


def _mark(sha, manager=None):
    return (manager or jobs.Manager()).run_now(jobs.Job("explicit_mark", "Mark", {"tracks": [sha]}, device=False))


def test_the_mark_job_marks_a_kept_song_where_it_is(tmp_path):
    f = song(tmp_path / "Music" / "Album One")
    before = f.read_bytes()
    sha = _keep(f)
    j = _mark(sha)
    assert j.state == "done" and j.verdict == "PASS", j.log
    now = f.with_name("02 Some Artist - Loud Song EXPLICIT.mp3")
    t = ID3(now)
    assert not f.exists() and str(t["TIT2"]) == "Loud Song EXPLICIT" and tagclean.advisory(t) == 1
    r = service.store().load(sha)
    assert r["file"] == str(now) and r["name"] == now.name and r["song"]["marker"] == "EXPLICIT"
    assert r["kept"]["marked"] and r["kept"]["job"] == j.uid and r["state"] == "kept"
    assert j.result["marked"] == [{"sha": sha, "file": str(now), "changed": True}] and j.tracks == 1
    assert any(f"pomona restore-tags {j.uid}" in line for line in j.log)
    again = _mark(sha)
    assert again.verdict == "PASS" and any("nothing to mark" in line for line in again.log)
    backups = config.REPORTS / "tag_backups" / j.uid
    tagwriteback.restore_entries(tagwriteback.find_entries(backups, backups.parent), apply=True, log=lambda m: None)
    assert f.read_bytes() == before and not now.exists()


def test_a_kept_song_that_says_explicit_already_is_left_as_it_is(tmp_path):
    f = song(tmp_path / "Album", name="02 Loud Song EXPLICIT.mp3", title="Loud Song EXPLICIT")
    t = ID3(f)
    t.add(TXXX(desc="ITUNESADVISORY", text="1"))
    t.save(f, v2_version=3)
    data = f.read_bytes()
    j = _mark(_keep(f))
    assert j.verdict == "PASS" and j.result["marked"][0]["changed"] is False and j.result["tag_backup"] is None
    assert f.read_bytes() == data and any("carries EXPLICIT already" in line for line in j.log)


def test_the_mark_job_says_what_it_could_not_mark(tmp_path):
    f = song(tmp_path / "Album")
    sha = _keep(f)
    f.write_bytes(f.read_bytes()[:-500])  # the audio changed since the scan
    j = _mark(sha)
    assert j.verdict == "CHECK" and "audio changed" in j.result["failed"][0]["error"]
    assert service.store().load(sha)["note"].startswith("not marked EXPLICIT: ")
    bad = jobs.Manager().run_now(jobs.Job("explicit_mark", "Mark", {"tracks": "all"}, device=False))
    assert bad.state == "failed" and "list of track ids" in bad.error
    gone = jobs.Manager().run_now(jobs.Job("explicit_mark", "Mark", {"tracks": ["ef" * 32]}, device=False))
    assert gone.verdict == "CHECK" and "no such track" in gone.result["failed"][0]["error"]


def test_a_cancelled_mark_job_stops_before_the_next_song(tmp_path):
    j = jobs.Job("explicit_mark", "Mark", {"tracks": [_keep(song(tmp_path / "Album"))]}, device=False)
    j.cancelled = True
    assert explicit_kind.mark(None, j)["marked"] == [] and j.log[-1].endswith("cancelled")


def test_the_mark_job_waits_while_a_send_of_the_same_folder_runs(tmp_path, monkeypatch):
    f = song(tmp_path / "Album")
    sha = _keep(f)
    send = jobs.Job("send", "Send Album", {"folder": str(f.parent)})
    other = jobs.Job("replace", "Replace", {"file": str(tmp_path / "Other" / "x.mp3")})
    send.state = other.state = "running"

    class M:
        def list_jobs(self):
            return [send, other]

    monkeypatch.setattr(explicit_kind, "HOLD_POLL", 0.02)
    threading.Timer(0.2, lambda: setattr(send, "state", "done")).start()
    j = jobs.Job("explicit_mark", "Mark", {"tracks": [sha]}, device=False)
    t0 = time.monotonic()
    out = explicit_kind.mark(M(), j)
    assert time.monotonic() - t0 >= 0.15 and out["marked"][0]["changed"]
    assert any("waiting for Send Album to finish" in line for line in j.log)
    assert explicit_kind._folder_of({}) == ""


def test_the_mark_job_is_the_plugins_and_keeps_its_old_name():
    assert "explicit.mark" in jobs.plugin_kinds() and jobs.canonical("explicit_mark") == "explicit.mark"
    assert jobs.Job("explicit_mark", "Mark", {}, device=False).kind == "explicit.mark"
    assert jobs._songs_in("explicit.mark", {"tracks": ["a", "b"]}) == 2


# ---- the API: Keep explicit and the flagged songs --------------------------------------------------------------------


def _post(req, app, path, body):
    code, _, text = req(
        path, data=json.dumps(body).encode(), headers={"X-Token": app.token, "Content-Type": "application/json"}
    )
    return code, json.loads(text)


def test_keep_explicit_through_the_api_queues_the_mark_job(api, tmp_path, monkeypatch):
    app, _port, req = api
    queued = []
    monkeypatch.setattr(app.jobs, "submit", lambda j: queued.append(j) or j)
    roots(tmp_path)
    f = song(tmp_path / "Music" / "Album One")
    sha = rec_for(f)["sha"]
    code, view = _post(req, app, "/api/plugin/explicit/decide", {"sha": sha, "action": "keep_explicit"})
    assert code == 200 and view["state"] == "kept" and view["job"]["kind"] == "explicit.mark"
    [j] = queued
    assert j.title == f"Mark {f.name} EXPLICIT" and j.params == {"tracks": [sha]} and not j.device
    code, view = _post(req, app, "/api/plugin/explicit/decide", {"sha": sha, "action": "undo_keep"})
    assert code == 200 and view["state"] == "review" and "job" not in view and len(queued) == 1
    outside = rec_for(song(tmp_path / "Elsewhere", repeat=3))
    code, got = _post(req, app, "/api/plugin/explicit/decide", {"sha": outside["sha"], "action": "keep_explicit"})
    assert code == 403 and "outside your music folders" in got["error"]
    assert service.store().load(outside["sha"])["state"] == "review" and len(queued) == 1


def test_where_each_flagged_song_stands(api, tmp_path, monkeypatch):
    app, _port, req = api
    roots(tmp_path)
    album = tmp_path / "Music" / "Album One"
    names, n = {}, 1

    def one(status, state=None, **k):
        nonlocal n
        n += 1
        f = song(album, f"{n:02d} {status}.mp3", repeat=n)
        names[status] = f.name
        if state:
            rec_for(f, state, **k)
        return f

    one("not_scanned")
    one("apple_and_lyrics_only", "needs_worker", cands=[])
    one("failed", "failed", cands=[], note="audio scan stopped after S3: worker gone")
    one("listen", "review")
    one("approved", "approved", cands=[cand(decision="approve")])
    one("nothing", "clean", cands=[])
    one("not_explicit", "clean", cands=[cand(decision="not_explicit")])
    one("installed", "installed")
    one("kept", "kept", kept={"by": "human", "at": 1.0, "was": "review", "marked": None, "job": None})
    clean = song(album, "20 Some Artist - Loud Song CLEAN.mp3", "Loud Song CLEAN", repeat=20)
    named_clean = song(album, "22 Radio Edit CLEAN.mp3", "Radio Edit", repeat=22)  # CLEAN in its name only
    flagged_clean = song(album, "23 Advisory.mp3", "Advisory", repeat=23, extra=[TXXX(desc="ITUNESADVISORY", text="2")])
    renamed = song(album, "21 Kept.mp3", repeat=21)
    rec_for(renamed, "kept", kept={"by": "human", "at": 1.0, "was": "review", "marked": 2.0, "job": None})
    renamed.rename(renamed.with_name("21 Kept EXPLICIT.mp3"))  # marked since the review was made
    asked = [*names.values(), clean.name, "21 Kept.mp3", "30 Gone.mp3", "31 Gone CLEAN.mp3"]
    asked += [named_clean.name, flagged_clean.name]
    code, got = _post(req, app, "/api/plugin/explicit/songs", {"folder": str(album), "files": asked})
    assert code == 200 and got["setup"] == {
        "on": False,
        "ready": False,
        "note": "audio scan not set up: it is switched off in Settings",
    }
    by = {s["file"]: s for s in got["songs"]}
    want = {
        "not_scanned": "not_scanned",
        "apple_and_lyrics_only": "not_scanned",
        "failed": "failed",
        "listen": "listen",
        "approved": "approved",
        "nothing": "nothing",
        "not_explicit": "not_explicit",
        "installed": "cleaned",
        "kept": "kept",
    }
    assert {k: by[names[k]]["status"] for k in want} == want
    assert by[names["listen"]]["pending"] == 1 and by[names["failed"]]["note"].startswith("audio scan stopped")
    assert by[clean.name]["status"] == "cleaned" and by["30 Gone.mp3"]["status"] == "gone"
    assert by["31 Gone CLEAN.mp3"]["status"] == "gone"
    assert by[named_clean.name]["status"] == by[flagged_clean.name]["status"] == "cleaned"
    assert (by["21 Kept.mp3"]["status"], by["21 Kept.mp3"]["now"]) == ("kept", "21 Kept EXPLICIT.mp3")
    assert got["settled"] == 8  # nothing, not explicit, the installed one, the kept two and the three CLEAN files
    queued = jobs.Job("explicit_scan", "Scan", {"folder": str(album), "files": [names["not_scanned"]]}, device=False)
    monkeypatch.setattr(app.jobs, "list_jobs", lambda: [queued])
    _, got = _post(
        req, app, "/api/plugin/explicit/songs", {"folder": str(album), "files": [names["not_scanned"], names["listen"]]}
    )
    assert [s["status"] for s in got["songs"]] == ["scanning", "listen"]


def test_the_flagged_songs_route_checks_what_it_is_given(api, tmp_path):
    app, _port, req = api
    roots(tmp_path)
    album = tmp_path / "Music" / "Album One"
    song(album)
    assert _post(req, app, "/api/plugin/explicit/songs", {"folder": str(album), "files": []})[0] == 400
    assert _post(req, app, "/api/plugin/explicit/songs", {"folder": str(album), "files": ["../x.mp3"]})[0] == 400
    assert _post(req, app, "/api/plugin/explicit/songs", {"folder": str(album)})[0] == 400
    outside = tmp_path / "Elsewhere"
    song(outside)
    code, got = _post(
        req, app, "/api/plugin/explicit/songs", {"folder": str(outside), "files": ["02 Some Artist - Loud Song.mp3"]}
    )
    assert code == 403 and "outside your music folders" in got["error"]


def test_a_record_left_at_an_old_name_is_pointed_at_the_song(tmp_path):
    f = song(tmp_path / "Album")
    r = rec_for(f)
    moved = f.with_name("02 Loud Song EXPLICIT.mp3")  # renamed by a write-back
    f.rename(moved)
    got = service.song(moved)
    assert got["status"] == "listen" and service.store().load(r["sha"])["file"] == str(moved)


def test_each_song_is_read_once_until_it_changes(tmp_path, monkeypatch):
    a, b = song(tmp_path, "02 a.mp3", repeat=2), song(tmp_path, "03 b.mp3", repeat=3)
    reads = []
    real = tagwriteback.audio_sha
    monkeypatch.setattr(service.tagwriteback, "audio_sha", lambda data: reads.append(1) or real(data))
    service.song(a)
    service.song(a)
    assert len(reads) == 1
    monkeypatch.setattr(service, "_SEEN_MAX", 1)  # a full memory starts again
    service.song(b)
    service.song(a)
    assert len(reads) == 3


def test_a_song_that_cant_be_read_is_not_settled(tmp_path, monkeypatch):
    f = song(tmp_path / "Album")

    def locked(path):
        raise PermissionError("in use by another program")

    monkeypatch.setattr(service, "_identity", locked)
    got = service.song(f)
    assert (got["status"], got["note"]) == ("unreadable", "PermissionError")
    install_fake_worker(tmp_path, monkeypatch)
    assert service.unsettled(f.parent, [f.name]).endswith("1 couldn't be read (Cleanup, Explicit content)")


def test_filing_stays_when_the_flagged_songs_cant_be_checked(tmp_path, monkeypatch):
    def broken(folder, names):
        raise OSError("the drive went away")

    monkeypatch.setattr(service, "unsettled", broken)
    assert gate.unsettled(tmp_path, ["a.mp3"]) == "its songs flagged as maybe explicit couldn't be checked (OSError)"
    assert filing.gates(tmp_path, ["a.mp3"]) == "its songs flagged as maybe explicit couldn't be checked (OSError)"


def test_scanning_in_reads_the_scan_jobs(tmp_path):
    a, b = tmp_path / "A", tmp_path / "B"
    since = service.scanning_in([({"folder": str(a), "files": ["x.mp3"]}, 100.0), ({"folder": str(b)}, None)])
    assert since(a / "x.mp3") == 100.0 and since(a / "y.mp3") is None and since(tmp_path / "x.mp3") is None
    assert since(b / "anything.mp3") == float("inf")  # queued: it has tried nothing yet
    both = service.scanning_in([({"folder": str(a)}, 100.0), ({"folder": str(a)}, 200.0)])
    assert both(a / "x.mp3") == 200.0  # the later job will try it again


def test_a_song_its_running_scan_already_stopped_on_is_not_shown_scanning(incoming):
    """3 Dec 2026: a scan of four songs stopped at S6 on the first two and went on with the others; the two kept
    their spinner until the whole job ended. A stop the job made shows at once, with its note; a stop from before the
    job (it will try the song again) and a song it is part way through still show scanning."""
    f = incoming / "02 Loud Song.mp3"
    params = {"folder": str(incoming), "files": [f.name]}
    started = time.time()
    rec = rec_for(f, "failed", cands=[], note="audio scan stopped after S6: ValueError: unknown render")
    assert rec["updated"] >= started
    st = service.song(f, scanning=service.scanning_in([(params, started)]))
    assert (st["status"], st["note"]) == ("failed", "audio scan stopped after S6: ValueError: unknown render")
    assert service.song(f, scanning=service.scanning_in([(params, time.time() + 5)]))["status"] == "scanning"
    assert service.song(f, scanning=service.scanning_in([(params, None)]))["status"] == "scanning"  # queued
    rec_for(f, "needs_worker", cands=[], note="audio scan not set up")
    assert service.song(f, scanning=service.scanning_in([(params, started)]))["status"] == "not_scanned"
    rec_for(f, "referenced", cands=[])  # part way: the job saves its record at S2 and goes on
    assert service.song(f, scanning=service.scanning_in([(params, started)]))["status"] == "scanning"
    assert service.song(f)["status"] == "not_scanned"  # no job: an interrupted scan waits for another


# ---- filing waits for the flagged songs ------------------------------------------------------------------------------


def test_the_flagged_songs_of_the_checks():
    flags = [
        "02 Loud Song: published lyrics have 2 strong word(s) (s-word) but Apple doesn't flag it; run the detector",
        "04 Other: explicit in Apple's original; Apple also sells a clean version, so run the explicit detector",
        "05 Odd: something else entirely",
        "-- Untitled: published lyrics have 1 strong word(s) (s-word) but Apple doesn't flag it; run it",
    ]
    assert concerns.flagged_songs({"flags": flags}) == {2, 4} and concerns.flagged_songs(None) == set()


def test_the_unsettled_songs_in_plain_words(tmp_path, monkeypatch):
    album = tmp_path / "Album"
    a, b, c = song(album, "02 a.mp3", repeat=2), song(album, "03 b.mp3", repeat=3), song(album, "04 c.mp3", repeat=4)
    rec_for(b, "review")
    rec_for(c, "approved", [cand(decision="approve")])
    names = [a.name, b.name, c.name, "09 gone.mp3"]
    assert service.unsettled(album, names) == ""  # the audio scan is off: nothing holds the folder
    install_fake_worker(tmp_path, monkeypatch)
    assert service.unsettled(album, names) == (
        "3 of its songs flagged as maybe explicit aren't settled yet: 1 not scanned, 1 waiting for a listen, "
        "1 approved, no clean version made yet (Cleanup, Explicit content)"
    )
    assert service.unsettled(album, [a.name]) == (
        "1 of its songs flagged as maybe explicit isn't settled yet: 1 not scanned (Cleanup, Explicit content)"
    )
    assert service.unsettled(album, []) == ""


def test_the_blocker_asks_about_the_flagged_songs_last_but_the_done_folder(tmp_path, monkeypatch):
    from test_auto_import_filing import _Job

    a, done = tmp_path / "A", tmp_path / "done"
    a.mkdir()
    done.mkdir()
    (done / "A").mkdir()
    monkeypatch.setattr(gate, "unsettled", lambda f, names: "1 of its songs flagged ...")
    why = filing.blocker(_Job(), a, None, [], done, lambda f: filing.gates(f, ["x.mp3"]))
    assert why == "1 of its songs flagged ..."
    monkeypatch.setattr(gate, "waiting_for_decision", lambda f: 2)  # waiting for a listen comes first
    assert filing.gates(a, ["x.mp3"]) == "2 of its songs wait for an explicit-content decision (Cleanup)"
    assert filing.blocker(_Job(), a, None, [], done) == "A is in the done folder already"


def test_a_gate_that_raises_holds_the_folder(tmp_path, monkeypatch):
    def broken(folder, names):
        raise RuntimeError("a mistake")

    monkeypatch.setattr(gate, "holds", broken)
    assert filing.gates(tmp_path, []) == "Explicit content couldn't check it (RuntimeError)"


@pytest.fixture
def incoming(tmp_path, monkeypatch):
    """Filing on (new and done in the music folder), the lyrics screen on and answering from a stub (strong words in
    "Loud Song"), the catalogue off: an album of two songs with audio of their own, the second one flagged."""
    from pomona.plugins.explicit_content import lyricscheck

    root = tmp_path / "Music"
    (root / "new").mkdir(parents=True)
    (root / "done").mkdir()
    roots(tmp_path, catalog={"enabled": False}, lyrics_check={"enabled": True})
    config.save_settings({"file_done": True, "file_from": str(root / "new"), "file_to": str(root / "done")})
    monkeypatch.setattr(
        lyricscheck, "check", lambda artist, title, *a: dict(STRONG if title == "Loud Song" else NOT_FOUND)
    )
    src = album_folder(root / "new" / "Album One", ["First Song"])
    album_folder(src, ["Loud Song"], first=2, repeat=2)
    return src


def _send(folder, **params):
    return jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(folder), **params}))


def test_a_flagged_song_not_scanned_keeps_the_album_in_new_while_the_scan_is_on(
    incoming, sim_ipod, tmp_path, monkeypatch
):
    install_fake_worker(tmp_path, monkeypatch)
    j = _send(incoming)
    assert j.verdict == "PASS" and incoming.is_dir(), j.log[-4:]
    why = "1 of its songs flagged as maybe explicit isn't settled yet: 1 not scanned (Cleanup, Explicit content)"
    assert j.result["filed"] == {"moved_to": None, "why": why} and j.log[-1].endswith(f"stays in new: {why}")
    assert imports.summary(j.uid, j.view(full=True))["filed"]["why"] == why  # History's line says it too


def test_with_the_scan_off_flagged_songs_dont_hold_the_album(incoming, sim_ipod):
    j = _send(incoming)
    assert j.verdict == "PASS" and j.result["filed"]["moved_to"] and not incoming.exists()


def test_once_its_flagged_songs_are_settled_the_album_sent_again_is_filed(incoming, sim_ipod, tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch)
    assert _send(incoming).result["filed"]["moved_to"] is None
    loud = incoming / "02 Loud Song.mp3"
    rec_for(loud, "clean", cands=[cand(decision="not_explicit")])  # listened to: not explicit, so no marker
    j = _send(incoming)
    assert j.verdict == "PASS" and j.result["filed"]["moved_to"], j.log[-4:]
    assert (tmp_path / "Music" / "done" / "Album One" / "02 Loud Song.mp3").exists()


def test_a_send_names_its_flagged_songs_as_they_are_after_the_write_back(incoming, sim_ipod, monkeypatch):
    got = []
    monkeypatch.setattr(
        filing, "file_album", lambda m, j, folder, wb, flagged=(): got.append(list(flagged)) or filing.Outcome(None, "")
    )
    assert _send(incoming).verdict == "PASS" and got == [["02 Loud Song.mp3"]]


# ---- the next send carries EXPLICIT and the clean version to the iPod ------------------------------------------------


def test_the_next_send_puts_a_kept_songs_explicit_title_and_flag_on_the_ipod(incoming, sim_ipod):
    config.save_settings({"file_done": False})
    assert _send(incoming).verdict == "PASS"
    loud = incoming / "02 Loud Song.mp3"
    sha = _keep(loud)
    assert _mark(sha).verdict == "PASS"
    now = incoming / "02 Loud Song EXPLICIT.mp3"
    assert now.exists() and not loud.exists()
    j = _send(incoming)
    assert j.state == "done" and j.verdict == "PASS", j.log[-6:]
    [act] = [a for a in j.result["plan"]["actions"] if a["n"] == 2]
    assert act["action"] == "update" and set(act["fields"]) == {"title", "content_rating"}
    by = {t["track"]: t for t in sim_ipod.tracks("Album One")}
    assert (by[2]["title"], by[2]["content_rating"]) == ("Loud Song EXPLICIT", 1)
    assert (by[1]["title"], by[1]["content_rating"]) == ("First Song", 0)
    assert now.exists() and str(ID3(now)["TIT2"]) == "Loud Song EXPLICIT"  # the send kept the marker


def test_the_next_send_puts_the_clean_version_on_the_ipod(incoming, sim_ipod, tmp_path, monkeypatch):
    config.save_settings({"file_done": False})
    assert _send(incoming).verdict == "PASS"
    install_fake_worker(tmp_path, monkeypatch)
    loud = incoming / "02 Loud Song.mp3"
    r = rec_for(loud, "approved", [cand(decision="approve")])
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [r["sha"]]}, device=False))
    assert j.verdict == "PASS", j.log
    moved = tmp_path / "Music" / "new" / "_to_delete" / "Album One" / "02 Loud Song EXPLICIT.mp3"
    assert str(ID3(moved)["TIT2"]) == "Loud Song EXPLICIT" and tagclean.advisory(ID3(moved)) == 1
    assert service.song(loud)["status"] == "cleaned"  # the review's name finds the clean version made from it
    sent = _send(incoming)
    assert sent.verdict == "PASS", sent.log[-6:]
    [act] = [a for a in sent.result["plan"]["actions"] if a["n"] == 2]
    assert act["action"] == "replace" and act["reasons"] == ["clean version replaces the explicit one"]
    by = {t["track"]: t for t in sim_ipod.tracks("Album One")}
    assert (by[2]["title"], by[2]["content_rating"]) == ("Loud Song CLEAN", 2)


# ---- the window ----------------------------------------------------------------------------------------------------


def test_the_window_has_the_review_workflow(api):
    app, _port, req = api
    page = req("/")[2]
    assert "flagged.js" not in page and "explicit.js" not in page  # the plugin's, loaded once the window knows it is on
    [own] = [p for p in app.status()["plugins"] if p["id"] == "explicit"]
    assert own["scripts"] == [
        f"/static/plugins/explicit/ui/{f}.js" for f in ("explicit", "flagged", "offers", "unchecked", "songs")
    ]
    assert own["styles"] == ["/static/plugins/explicit/ui/explicit.css"]
    fx = req("/static/plugins/explicit/ui/flagged.js")[2]
    assert 'api("plugin/explicit/songs"' in fx and 'data-fx-act="open">Open in Activity</button>' in fx
    assert 'data-fx-act="settings"' in fx and "The audio scan is off in Settings." in fx
    assert "explicit.scan" not in fx  # scanning is the album tile's, in the album's Activity row (14 Dec 2026)
    app_js = req("/static/app.js")[2]
    assert app_js.count("reviewBlocks(") == 2 and app_js.count("mountReviewBlocks(") == 2  # the sheet
    assert 'reviewBlock("explicit", {html: fxBlock, mount: fxMount, route: fxRoute});' in fx
    act = req("/static/plugins/auto_import/ui/ready.js")[2]
    assert "The folder stayed where it is: ${esc(d.filed.why)}" in act  # a finished import says why, in its words
    assert 'activityPanel("explicit", {' in req("/static/plugins/explicit/ui/explicit.js")[2]  # its panel there
    xp = req("/static/plugins/explicit/ui/explicit.js")[2]
    assert '"keep_explicit"' in xp and '"undo_keep"' in xp and "Keep explicit" in xp and 'kept: ["Kept explicit"' in xp
    # Mark explicit (8 Dec 2026): on a song the scan heard nothing in, only where something already says it may be
    # explicit (its lyrics' strong words or Apple, in the queue; a song found so or strong lyrics, on an album tile)
    assert 't.state !== "clean" || xpSays(t)' in xp and '(t.song || {}).apple === "explicit"' in xp
    assert 'data-xf="mark"' in xp and '["nothing", "not_explicit"].includes(s.status)' in xp
    assert '!a.archive && a.songs.some(s => XF_FOUND.has(s.status) || s.lyrics === "strong")' in xp
    assert "Marked explicit by you (the scan heard nothing)" in xp
    # your music, your devices (9 Dec 2026): Settings, Explicit content says what clean versions are for, first
    assert xp.index('<div class="note xp-yours">Clean versions are for your own listening') < xp.index(
        "Audio scan</h3>"
    )
    assert "Pomona has no way to share them, and it doesn't open copy-protected files." in xp
    from pomona.plugins.explicit_content import ExplicitContent

    assert ExplicitContent.description.endswith("Clean copies are for your own listening, on your own devices.")
    ui = Path(__file__).resolve().parent.parent / "pomona" / "ui"
    for path in (ui / "app.js", ui / "app.css", *(ui.parent / "plugins" / "explicit_content" / "ui").iterdir()):
        text, name = path.read_text(encoding="utf-8"), path.name
        assert chr(0x2014) not in text and chr(0x2013) not in text, name


def test_a_scan_again_shows_each_scanned_song_scanning_until_it_redoes_it(tmp_path):
    """5 Dec 2026: a Scan again of four scanned songs showed a spinner only on the one being worked on, so it looked
    done after the first. Each scanned song a Scan again names now spins from the moment it is queued until the job
    has redone it; a scan that isn't a Scan again leaves scanned songs as they stand, as it doesn't scan them."""
    album = tmp_path / "Music" / "Album One"
    heard = song(album, "02 Heard.mp3", repeat=2)
    rec_for(heard, "review")
    kept = song(album, "03 Kept.mp3", repeat=3)
    rec_for(kept, "kept", kept={"by": "human", "at": 1.0, "was": "review", "marked": None, "job": None})
    names = [heard.name, kept.name]

    def scans(started, rescan=True):
        return service.scanning_in([({"folder": str(album), "files": names, "rescan": rescan}, started)])

    later = time.time() + 5
    assert service.song(heard, scanning=scans(later))["status"] == "scanning"
    assert service.song(heard, scanning=scans(None))["status"] == "scanning"  # queued
    assert service.song(heard, scanning=scans(later, rescan=False))["status"] == "listen"
    assert service.song(heard, scanning=scans(time.time() - 5))["status"] == "listen"  # redone since the job started
    assert service.song(kept, scanning=scans(later))["status"] == "kept"  # a scan never takes a kept song up again
    since = scans(100.0, rescan=False)
    assert since(heard) == 100.0 and since(heard, again=True) is None


def test_a_clean_copy_pomona_made_stands_where_its_song_stands(tmp_path, monkeypatch):
    """5 Dec 2026: a Scan again of a cleaned song found a new word, but its tile still said cleaned, as the file in the
    album is the clean copy: it stands where the song it was made from stands, and Listen opens that song."""
    album = tmp_path / "Music" / "Album One"
    original = song(tmp_path / "Music" / "_to_delete" / "Album One", "07 Loud Song EXPLICIT.mp3", repeat=7)
    copy = song(album, "07 Loud Song CLEAN.mp3", "Loud Song CLEAN", repeat=8)
    own = song(album, "08 Radio Edit CLEAN.mp3", "Radio Edit CLEAN", repeat=9)  # a clean version of the owner's
    made = {"file": str(copy), "original_moved_to": str(original)}
    rec = rec_for(original, "installed", cands=[cand(decision="approve")], output=made)
    got = service.song(copy)
    assert (got["status"], got["sha"], got["pending"]) == ("cleaned", rec["sha"], 0)
    rec["state"], rec["candidates"] = "review", [cand(decision="approve"), cand("c2")]
    service.store().save(rec)
    got = service.song(copy)
    assert (got["status"], got["sha"], got["pending"]) == ("listen", rec["sha"], 1)
    rec["state"] = "approved"
    service.store().save(rec)
    assert service.song(copy)["status"] == "approved"
    rec["state"] = "installed"
    service.store().save(rec)
    again = service.scanning_in([({"folder": str(album), "files": [copy.name], "rescan": True}, time.time() + 5)])
    assert service.song(copy, scanning=again)["status"] == "scanning"
    rec["state"] = "referenced"  # part way through the scan again
    service.store().save(rec)
    assert service.song(copy, scanning=again)["status"] == "scanning"
    assert service.song(own)["status"] == "cleaned" and service.song(own)["sha"] is None
    rec["state"] = "installed"
    service.store().save(rec)
    plain = song(album, "09 Plain.mp3", repeat=10)
    reads = []
    real = pipeline.made_index
    monkeypatch.setattr(pipeline, "made_index", lambda st: reads.append(1) or real(st))
    got = service.songs(album, [copy.name, own.name, plain.name])["songs"]
    assert [s["status"] for s in got] == ["cleaned", "cleaned", "not_scanned"] and len(reads) == 1  # one read
    service.songs(album, [plain.name])
    assert len(reads) == 1  # none for songs with no clean copy among them
