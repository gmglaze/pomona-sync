"""The explicit pipeline end to end on temp files, with a fake audio worker (no ML): a scan without the worker stops
after S2; with it, S3 to S7 fill the record; a listener's approval and the clean job then install a CLEAN copy
(title, ITUNESADVISORY 2, file name) and move the original into _to_delete, with a tag backup restore-tags undoes.
Made-up songs and masked tokens only."""

import json
import time
from pathlib import Path

import pytest
from mutagen.id3 import APIC, ID3, TIT2, TPE1, TRCK, TXXX

from conftest import jpeg, make_track
from helpers_explicit import POL, SALT, WORDS, full_pass, install_fake_worker, sing, window_reads
from pomona import config, jobs
from pomona.core import tagclean, tagwriteback
from pomona.plugins.explicit_content.explicit import install, pipeline, policy, record, service, worker

LINES = ["alba brio cello dune", "ember fable gleam harbor", "isle jade f*** lumen", "mosaic nimbus opal prism"]
DUR = 31.346
NAME = "03. Nova Bright - Glass Heart EXPLICIT.mp3"


def original(folder, name=NAME, title="Glass Heart EXPLICIT", repeat=20):
    frames = [TIT2(text=title), TPE1(text="Nova Bright"), TRCK(text="03"), APIC(mime="image/jpeg", type=3, data=jpeg())]
    f = make_track(folder, name, frames, repeat=repeat)
    t = ID3(f)
    t.add(TXXX(desc="ITUNESADVISORY", text="1"))
    t.save(f, v2_version=3)
    return f


def reads_for(lines, heard=None):
    tl = sing(lines, start=2.0)
    hear = heard or (lambda win, t0, w: (w, 0.9))
    out = full_pass("base0", tl, DUR, hear=hear) + full_pass("base8", tl, DUR, 8, hear=hear)
    return out + window_reads([[2.0, 18.0], [6.0, 22.0], [8.0, 16.0]], tl, hear=hear)


@pytest.fixture
def album(tmp_path):
    folder = tmp_path / "Music" / "Nova Bright - Glass Album"
    return original(folder)


def ctx_for(tmp_path, w=None, note="", lines=LINES, pol=POL, cancelled=lambda: False):
    return pipeline.Context(
        store=record.Store(tmp_path / "data" / "explicit"),
        pol=pol,
        worker=w,
        worker_note=note,
        cache_dir=tmp_path / "cache",
        catalog_on=False,
        lyrics_on=True,
        say=lambda m: None,
        cancelled=cancelled,
        fetch_lyrics=lambda *a: {"found": True, "instrumental": False, "lines": lines},
        salt=lambda: SALT,
    )


def fake(tmp_path, monkeypatch, lines=LINES, heard=None, **k):
    log = install_fake_worker(tmp_path, monkeypatch, data={"reads": reads_for(lines, heard), "duration": DUR, **k})
    w, why = worker.setup(config.settings())
    assert w is not None, why
    return w, log


def requests(log, language=False):
    """What the worker was asked; the question of a song's language (test_explicit_languages.py) only when wanted."""
    got = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return [r for r in got if language or r["op"] != "language"]


# ---- the scan ------------------------------------------------------------------------------------------------------


def test_without_the_worker_the_scan_stops_after_s2(tmp_path, album):
    rec = pipeline.scan_track(ctx_for(tmp_path, note=worker.NOT_SET_UP), album)
    assert rec["state"] == "needs_worker" and rec["stage"] == "S2" and rec["note"] == worker.NOT_SET_UP
    assert rec["song"]["title"] == "Glass Heart" and rec["song"]["marker"] == "EXPLICIT"
    assert rec["lyrics"]["totals"]["strong"] == 1 and rec["candidates"] == []
    assert rec["sha"] == tagwriteback.audio_sha(album.read_bytes())


def test_with_the_worker_s3_to_s7_fill_the_record(tmp_path, monkeypatch, album):
    w, log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    assert rec["state"] == "review" and rec["stage"] == "S7"
    [c] = rec["candidates"]
    assert (c["masked"], c["status"], c["action"], c["rule"]) == ("f***", "confirmed", "clean", "predicted")
    assert c["locate"]["t0"] == round(c["t0"] - 0.2, 3) and c["locate"]["vocal_share"] == 0.1
    assert c["technique"] == "mute" and "repeat_prev" in c["techniques"] and c["auto"]["eligible"]
    names = {p["name"] for p in c["probes"]}
    assert {"original", "winchk_0", "winchk_m20", "mute_0", "mute_m20", "repeat_prev_0"} <= names
    assert all(ctx.store.probe_file(rec["sha"], p["file"]) for p in c["probes"])
    asked = requests(log)
    assert [r["op"] for r in asked] == ["asr", "asr", "locate", "probes"]
    assert [p["name"] for p in asked[0]["passes"]] == ["base0", "base8"] and asked[0]["salt"] == SALT
    assert asked[1]["passes"][0]["model"] == "small" and asked[1]["passes"][0]["windows"]
    assert rec["asr"]["passes"] == {"base0": 2, "base8": 2, "small": 3} and rec["lyrics"]["coverage"] > 0.9
    text = ctx.store.path(rec["sha"]).read_text(encoding="utf-8")
    assert not any(word in text for word in WORDS[:20])  # no lyric or transcript word is kept


def test_a_scanned_track_is_left_alone_unless_scanned_again(tmp_path, monkeypatch, album):
    w, log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    first = pipeline.scan_track(ctx, album)
    service_decide(ctx, first, "approve", offset_ms=-20)
    assert pipeline.scan_track(ctx, album)["state"] == "approved" and len(requests(log)) == 4
    again = pipeline.scan_track(ctx, album, rescan=True)  # nothing new heard: only the full passes run again
    assert again["candidates"][0]["decision"]["offset_ms"] == -20 and len(requests(log)) == 5


def service_decide(ctx, rec, action, **k):
    c = rec["candidates"][0]
    c["decision"] = {"by": "human", "action": action, "technique": k.get("technique", "mute")}
    c["decision"] |= {"offset_ms": k.get("offset_ms", 0), "at": time.time()}
    record.settle(rec)
    ctx.store.save(rec)


def test_a_worker_that_fails_leaves_the_track_failed_with_why(tmp_path, monkeypatch, album):
    install_fake_worker(tmp_path, monkeypatch, mode="error")
    w, _ = worker.setup(config.settings())
    rec = pipeline.scan_track(ctx_for(tmp_path, w), album)
    assert rec["state"] == "failed" and "stopped after S2" in rec["note"] and "no faster-whisper" in rec["note"]


def test_a_cancelled_scan_stops_its_worker_and_says_where(tmp_path, monkeypatch, album):
    install_fake_worker(tmp_path, monkeypatch, mode="slow")
    w, _ = worker.setup(config.settings())
    t0 = time.monotonic()
    ctx = ctx_for(tmp_path, w, cancelled=lambda: time.monotonic() - t0 > 0.3)
    with pytest.raises(worker.WorkerCancelled):
        pipeline.scan_track(ctx, album)
    rec = ctx.store.all()[0]
    assert rec["note"] == "cancelled after S1"  # stopped while the worker told the song's language


def test_nothing_to_clean_means_no_stems_and_no_probes(tmp_path, monkeypatch, album):
    clean = ["alba brio cello dune", "ember fable gleam harbor"]
    w, log = fake(tmp_path, monkeypatch, lines=clean)
    rec = pipeline.scan_track(ctx_for(tmp_path, w, lines=clean), album)
    assert rec["state"] == "clean" and rec["candidates"] == [] and [r["op"] for r in requests(log)] == ["asr"]


def test_auto_approve_when_switched_on_approves_for_a_spot_check(tmp_path, monkeypatch, album):
    w, _ = fake(tmp_path, monkeypatch)
    pol = policy.load({"explicit_pipeline": {"auto_approve": {"enabled": True}}})
    rec = pipeline.scan_track(ctx_for(tmp_path, w, pol=pol), album)
    d = rec["candidates"][0]["decision"]
    assert rec["state"] == "approved" and d["by"] == "auto" and d["spot_check"] and d["technique"] == "mute"


def test_a_loud_vocal_defaults_to_a_repeat_and_is_not_auto_approved(tmp_path, monkeypatch, album):
    w, _ = fake(tmp_path, monkeypatch, vocal_share=0.64)
    rec = pipeline.scan_track(ctx_for(tmp_path, w), album)
    c = rec["candidates"][0]
    assert c["technique"] in ("repeat_next", "repeat_prev") and not c["auto"]["eligible"]
    assert "vocal share not under 20%" in c["auto"]["why_not"]


# ---- the edits of an approved track ----------------------------------------------------------------------------


def _approved(*cands):
    rec = record.new("ab" * 32, Path("/x/a.mp3"))
    rec["candidates"] = list(cands)
    return rec


def _c(cid, t0, t1, tech="mute", offset=0, d_prev=0.5, d_next=None, located=True):
    c = {"id": cid, "t0": t0, "t1": t1, "masked": "f***", "action": "clean", "status": "confirmed"}
    c["decision"] = {"by": "human", "action": "approve", "technique": tech, "offset_ms": offset, "at": 0}
    if located:
        c["locate"] = {"t0": t0, "t1": t1, "seg": [t0 - 10, t1 + 10], "d_prev": d_prev, "d_next": d_next}
    return c


def test_edits_are_in_order_with_the_listeners_offset_and_overlapping_mutes_joined():
    got = pipeline.edits(
        _approved(_c("c2", 20.0, 20.4, "repeat_prev"), _c("c1", 5.0, 5.4, offset=-20), _c("c3", 5.3, 5.8))
    )
    assert [(e["t0"], e["t1"], e["tech"]) for e in got] == [(4.98, 5.8, "mute"), (20.0, 20.4, "repeat_prev")]
    assert got[1]["D"] == 0.5 and got[0]["seg"] == [-5.0, 15.8]


@pytest.mark.parametrize(
    "cands, why",
    [
        ([_c("c1", 5.0, 5.4, located=False)], "no located window"),
        ([_c("c1", 5.0, 5.4, "repeat_next")], "no donor for repeat_next"),
        ([_c("c1", 5.0, 5.4), _c("c2", 5.3, 5.8, "repeat_prev")], "overlaps the edit before it"),
        ([], "no approved edits"),
    ],
)
def test_edits_that_cannot_be_rendered_are_refused(cands, why):
    with pytest.raises(ValueError, match=why):
        pipeline.edits(_approved(*cands))


# ---- S9: the install on temp files ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, clean",
    [
        ("Glass Heart EXPLICIT", "Glass Heart CLEAN"),
        ("Glass Heart (Explicit)", "Glass Heart CLEAN"),
        ("Glass Heart", "Glass Heart CLEAN"),
        (None, "CLEAN"),
    ],
)
def test_the_clean_title(title, clean):
    assert install.clean_title(title) == clean


@pytest.mark.parametrize(
    "name, clean",
    [
        ("03. Nova - Glass Heart EXPLICIT.mp3", "03. Nova - Glass Heart CLEAN.mp3"),
        ("03. Nova - Glass Heart (Explicit).mp3", "03. Nova - Glass Heart CLEAN.mp3"),
        ("03. Nova - Glass Heart.mp3", "03. Nova - Glass Heart CLEAN.mp3"),
        ("Nova - Glass Heart (Kilo Remix) EXPLICIT.mp3", "Nova - Glass Heart (Kilo Remix) CLEAN.mp3"),
    ],
)
def test_the_clean_file_name(name, clean):
    assert install.clean_name(name) == clean


def test_to_delete_is_beside_the_album_or_inside_it(tmp_path):
    album = tmp_path / "Music" / "Glass Album"
    assert install.to_delete_dir(album, "beside") == tmp_path / "Music" / "_to_delete" / "Glass Album"
    assert install.to_delete_dir(album, "inside") == album / "_to_delete"
    root = album.anchor and Path(album.anchor)
    assert install.to_delete_dir(root, "beside") == root / "_to_delete"


def rendered_copy(tmp_path, repeat=20):
    """What the worker renders: the same audio, no tags."""
    return make_track(tmp_path / "work", "clean.mp3", repeat=repeat)


def test_install_puts_a_tagged_clean_copy_beside_and_moves_the_original(tmp_path, album):
    data = album.read_bytes()
    backups = tmp_path / "tag_backups" / "job1"
    done = install.install(album, rendered_copy(tmp_path), data, "beside", backups)
    dst = album.with_name("03. Nova Bright - Glass Heart CLEAN.mp3")
    moved = album.parent.parent / "_to_delete" / album.parent.name / album.name
    assert done["file"] == str(dst) and done["moved_to"] == str(moved)
    assert not album.exists() and moved.read_bytes() == data  # moved unchanged: EXPLICIT and ITUNESADVISORY 1 stay
    t = ID3(dst)
    assert str(t["TIT2"]) == "Glass Heart CLEAN" and tagclean.advisory(t) == 2
    assert str(t["TPE1"]) == "Nova Bright" and str(t["TRCK"]) == "03" and t.getall("APIC")[0].data == jpeg()
    assert tagwriteback.audio_sha(dst.read_bytes()) == tagwriteback.audio_sha(data)  # the fake render's audio
    assert not list(album.parent.glob("*.part"))
    entries = tagwriteback.find_entries(backups, backups.parent)
    assert [e["renamed_to"] for e in entries] == [str(moved)]
    tagwriteback.restore_entries(entries, apply=True, log=lambda m: None)  # restore-tags moves the original back
    assert album.read_bytes() == data and not moved.exists()


def test_install_inside_the_album_folder(tmp_path, album):
    install.install(album, rendered_copy(tmp_path), album.read_bytes(), "inside", tmp_path / "b")
    assert (album.parent / "_to_delete" / album.name).exists()


def test_install_never_replaces_a_file(tmp_path, album):
    clean = album.with_name("03. Nova Bright - Glass Heart CLEAN.mp3")
    clean.write_bytes(b"already here")
    with pytest.raises(install.InstallError, match="already exists"):
        install.install(album, rendered_copy(tmp_path), album.read_bytes(), "beside", tmp_path / "b")
    assert clean.read_bytes() == b"already here" and album.exists()


def test_install_refuses_an_original_that_changed_or_a_render_of_another_length(tmp_path, album):
    data = album.read_bytes()
    with pytest.raises(install.InstallError, match="longer or shorter"):
        install.install(album, rendered_copy(tmp_path, repeat=5), data, "beside", tmp_path / "b")
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"\x00" * 4000)
    with pytest.raises(install.InstallError, match="not MPEG audio"):
        install.install(album, junk, data, "beside", tmp_path / "b")
    with pytest.raises(install.InstallError, match="changed since it was checked"):
        install.install(album, rendered_copy(tmp_path), data + b"x", "beside", tmp_path / "b")
    assert album.read_bytes() == data and not list(album.parent.glob("*CLEAN*"))


def test_a_title_missing_from_the_tags_comes_from_the_file_name(tmp_path):
    f = make_track(tmp_path / "a", "03. Nova Bright - Glass Heart EXPLICIT.mp3", repeat=20)
    out = install.tag_clean_copy(f.read_bytes(), rendered_copy(tmp_path).read_bytes(), f.name)
    assert str(ID3(__import__("io").BytesIO(out))["TIT2"]) == "Glass Heart CLEAN"


# ---- the two job kinds ----------------------------------------------------------------------------------------------


def _roots(tmp_path):
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path / "Music")], "catalog": {"enabled": False}}))


def test_the_scan_job_without_the_worker_reports_s2_for_every_song(tmp_path, monkeypatch, album):
    _roots(tmp_path)
    monkeypatch.setattr(
        "pomona.plugins.explicit_content.lyricscheck.lines",
        lambda *a, **k: {"found": False, "instrumental": False, "lines": []},
    )
    original(album.parent, "04. Nova Bright - Second Song.mp3", "Second Song")
    j = jobs.Manager().run_now(jobs.Job("explicit_scan", "Scan", {"folder": str(album.parent)}, device=False))
    assert j.state == "done" and j.verdict == "PASS" and j.tracks == 2
    assert [t["state"] for t in j.result["tracks"]] == ["needs_worker", "needs_worker"]
    assert any("audio scan not set up" in line for line in j.log)


def test_the_scan_job_with_the_worker_leaves_words_to_listen_to(tmp_path, monkeypatch, album):
    _roots(tmp_path)
    fake(tmp_path, monkeypatch)
    monkeypatch.setattr(service.pipeline.secrets, "token_hex", lambda n: SALT)
    monkeypatch.setattr(
        "pomona.plugins.explicit_content.lyricscheck.lines",
        lambda *a, **k: {"found": True, "instrumental": False, "lines": LINES},
    )
    j = jobs.Manager().run_now(
        jobs.Job("explicit_scan", "Scan", {"folder": str(album.parent), "files": [album.name]}, device=False)
    )
    assert j.state == "done" and j.verdict == "READY" and j.result["to_review"] == 1 and j.result["audio_scan"]
    assert any("1 to listen to (f***" in line for line in j.log)


@pytest.mark.parametrize(
    "params, error",
    [({"folder": "/no/such/folder"}, "not a folder"), ({"files": ["missing.mp3"]}, "not in")],
)
def test_the_scan_job_stops_on_a_folder_or_song_that_is_not_there(tmp_path, album, params, error):
    params = {"folder": str(album.parent), **params}
    j = jobs.Manager().run_now(jobs.Job("explicit_scan", "Scan", params, device=False))
    assert j.state == "failed" and error in j.error


def test_the_clean_job_needs_the_worker(tmp_path):
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {}, device=False))
    assert j.state == "failed" and "not set up" in j.error


def test_the_clean_job_with_nothing_approved_does_nothing(tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch)
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {}, device=False))
    assert j.state == "done" and j.verdict == "PASS" and j.result == {"installed": [], "failed": []}


def test_approve_then_clean_installs_the_clean_copy(tmp_path, monkeypatch, album):
    _roots(tmp_path)
    w, log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    ctx.store = service.store()
    rec = pipeline.scan_track(ctx, album)
    view = service.decide({"sha": rec["sha"], "id": "c1", "action": "approve", "offset_ms": -20})
    assert view["state"] == "approved" and view["pending"] == 0
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [rec["sha"]]}, device=False))
    assert j.state == "done" and j.verdict == "PASS", j.log
    after = service.store().load(rec["sha"])
    clean = album.with_name("03. Nova Bright - Glass Heart CLEAN.mp3")
    assert after["state"] == "installed" and after["output"]["file"] == str(clean) and clean.exists()
    assert after["file"] == after["output"]["original_moved_to"] and not album.exists()
    render = requests(log)[-1]
    assert render["op"] == "render" and render["edits"][0]["t0"] == round(
        rec["candidates"][0]["locate"]["t0"] - 0.02, 3
    )
    assert not service.store().probes_dir(rec["sha"]).exists()  # probes go once installed
    assert (config.REPORTS / "tag_backups" / j.uid / "manifest.json").exists()


def test_a_render_that_fails_its_checks_installs_nothing(tmp_path, monkeypatch, album):
    _roots(tmp_path)
    w, _ = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    ctx.store = service.store()
    rec = pipeline.scan_track(ctx, album)
    service.decide({"sha": rec["sha"], "id": "c1", "action": "approve"})
    monkeypatch.setenv("FAKE_WORKER_MODE", "bad_render")
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {}, device=False))
    assert j.verdict == "CHECK" and "audio outside the edits changed" in j.result["failed"][0]["error"]
    assert album.exists() and service.store().load(rec["sha"])["state"] == "approved"


def test_a_running_explicit_job_can_be_cancelled(tmp_path, monkeypatch, album):
    install_fake_worker(tmp_path, monkeypatch, mode="slow")
    monkeypatch.setattr(
        "pomona.plugins.explicit_content.lyricscheck.lines",
        lambda *a, **k: {"found": False, "instrumental": False, "lines": []},
    )
    m = jobs.Manager()
    j = m.submit(jobs.Job("explicit_scan", "Scan", {"folder": str(album.parent)}, device=False))
    end = time.time() + 10
    while j.state != "running" and time.time() < end:
        time.sleep(0.05)
    time.sleep(0.3)
    assert m.cancel(j.id)
    while j.state == "running" and time.time() < end:
        time.sleep(0.05)
    assert j.state == "cancelled" and any("worker was stopped" in line for line in j.log)


def test_explicit_jobs_run_one_at_a_time_on_their_own_thread(monkeypatch):
    from pomona.plugins.explicit_content import jobs as kind

    m = jobs.Manager()
    seen = []
    monkeypatch.setattr(
        kind, "clean", lambda mgr, job, settings=None: seen.append(__import__("threading").current_thread().name) or {}
    )
    j = m.submit(jobs.Job("explicit_clean", "Clean", {}, device=False))  # its old name still queues it
    end = time.time() + 5
    while j.state != "done" and time.time() < end:
        time.sleep(0.05)
    assert j.kind == "explicit.clean" and seen and seen[0].startswith("plugin-explicit.audio")  # the plugin's lane
    assert jobs._songs_in("explicit.clean", {"tracks": ["a", "b"]}) == 2


# ---- refusals and failures along the way ----------------------------------------------------------------------------


def test_a_track_scanned_before_is_found_at_its_new_place(tmp_path, monkeypatch, album):
    ctx = ctx_for(tmp_path, note=worker.NOT_SET_UP)
    rec = pipeline.scan_track(ctx, album)
    rec["state"] = "clean"
    ctx.store.save(rec)
    moved = album.with_name("Glass Heart.mp3")
    album.rename(moved)
    again = pipeline.scan_track(ctx, moved)
    assert again["file"] == str(moved) and again["name"] == "Glass Heart.mp3" and again["state"] == "clean"


def test_clean_track_refuses_what_is_not_ready(tmp_path, monkeypatch, album):
    w, _ = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    with pytest.raises(ValueError, match="not approved"):
        pipeline.clean_track(ctx, rec, tmp_path / "b")
    rec["state"] = "approved"
    with pytest.raises(ValueError, match="waiting for a listen"):
        pipeline.clean_track(ctx, rec, tmp_path / "b")
    service_decide(ctx, rec, "approve")
    album.write_bytes(album.read_bytes()[:-2000])  # the audio changed since the scan
    with pytest.raises(ValueError, match="changed since it was scanned"):
        pipeline.clean_track(ctx, rec, tmp_path / "b")
    with pytest.raises(worker.WorkerError, match="not set up"):
        pipeline._call(ctx_for(tmp_path, note="not set up"), "ping", {}, rec["sha"])


def test_a_worker_that_skips_a_word_stops_the_scan_there(tmp_path, monkeypatch, album):
    w, _ = fake(tmp_path, monkeypatch)
    monkeypatch.setattr(worker, "located", lambda ans, ids: {})
    rec = pipeline.scan_track(ctx_for(tmp_path, w), album)
    assert rec["state"] == "failed" and "did not locate c1" in rec["note"]


def test_test_worker_reports_a_worker_that_fails(tmp_path, monkeypatch):
    install_fake_worker(tmp_path, monkeypatch, mode="crash")
    got = service.ping()
    assert got["ok"] is False and "exit code 3" in got["error"]


def test_the_scan_job_says_what_happened_to_each_song(tmp_path, monkeypatch, album):
    second = original(album.parent, "04. Nova Bright - Second Song.mp3", "Second Song")
    third = original(album.parent, "05. Nova Bright - Third Song.mp3", "Third Song")
    states = {album.name: "failed", second.name: "clean"}

    def scan(ctx, f, rescan=False):
        if f == third:
            raise OSError("the file is locked")
        rec = record.new("ab" * 32, f)
        rec["state"], rec["note"] = states[f.name], "audio scan stopped after S3: worker gone"
        return rec

    monkeypatch.setattr(pipeline, "scan_track", scan)
    config.RULES.write_text(json.dumps({"explicit_pipeline": {"asr": {"gate": 9}}}), encoding="utf-8")
    j = jobs.Manager().run_now(jobs.Job("explicit_scan", "Scan", {"folder": str(album.parent)}, device=False))
    assert j.verdict == "CHECK" and j.result["failed"] == 2
    text = "\n".join(j.log)
    assert "rules: explicit_pipeline.asr.gate must be a number" in text and "Third Song.mp3: OSError" in text
    assert "Second Song.mp3: clean" in text and "audio scan stopped after S3" in text


def test_a_cancelled_job_stops_before_the_next_song(tmp_path, monkeypatch, album):
    install_fake_worker(tmp_path, monkeypatch)
    j = jobs.Job("explicit_scan", "Scan", {"folder": str(album.parent)}, device=False)
    j.cancelled = True
    from pomona.plugins.explicit_content import jobs as kind

    assert kind.scan(None, j)["tracks"] == [] and j.log[-1].endswith("cancelled")
    rec = record.new("ab" * 32, album)
    rec["state"] = "approved"
    service.store().save(rec)
    c = jobs.Job("explicit_clean", "Clean", {}, device=False)
    c.cancelled = True
    assert kind.clean(None, c)["installed"] == [] and c.log[-1].endswith("cancelled")


def test_a_clean_job_cancelled_while_rendering_stops_its_worker(tmp_path, monkeypatch, album):
    install_fake_worker(tmp_path, monkeypatch)
    rec = record.new("ab" * 32, album)
    rec["state"] = "approved"
    service.store().save(rec)

    def cancelled(ctx, r, backup):
        raise worker.WorkerCancelled("cancelled")

    monkeypatch.setattr(pipeline, "clean_track", cancelled)
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {}, device=False))
    assert any("worker was stopped" in line for line in j.log) and j.result["installed"] == []


# ---- scan again: a song cleaned before (5 Dec 2026) ---------------------------------------------------------------
# A song was cleaned, then the scan learnt new words: Scan again listens to its original (in _to_delete) with every
# decision carried over. Nothing new keeps the clean copy as it is; a new word waits for a listen, and Clean then makes
# the copy again from the original and replaces it, keeping the old one in _to_delete.

MORE = ["alba brio cello dune", "ember fable gleam harbor", "isle jade f*** lumen", "mosaic s*** opal prism"]


def _cleaned(tmp_path, monkeypatch, album):
    """The album's song scanned, its word approved and cleaned: (ctx, its record, the clean copy)."""
    _roots(tmp_path)
    w, _ = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    ctx.store = service.store()
    rec = pipeline.scan_track(ctx, album)
    service.decide({"sha": rec["sha"], "id": "c1", "action": "approve"})
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [rec["sha"]]}, device=False))
    assert j.state == "done" and j.verdict == "PASS", j.log
    rec = service.store().load(rec["sha"])
    return ctx, rec, Path(rec["output"]["file"])


def test_scan_again_with_nothing_new_keeps_a_cleaned_songs_copy(tmp_path, monkeypatch, album):
    ctx, rec, copy = _cleaned(tmp_path, monkeypatch, album)
    before = copy.read_bytes()
    _, log = fake(tmp_path, monkeypatch)
    n = len(requests(log))
    again = pipeline.scan_track(ctx, copy, rescan=True)  # the window names the song by its clean copy
    assert again["sha"] == rec["sha"] and again["state"] == "installed" and again["note"] is None
    assert again["output"]["file"] == str(copy) and copy.read_bytes() == before
    asked = requests(log)[n:]
    assert asked[0]["op"] == "asr" and asked[0]["file"] == rec["output"]["original_moved_to"]  # its original
    assert again["candidates"][0]["decision"]["action"] == "approve"


def test_a_new_word_in_a_cleaned_song_waits_then_clean_makes_its_copy_again(tmp_path, monkeypatch, album):
    ctx, rec, copy = _cleaned(tmp_path, monkeypatch, album)
    old_copy = copy.read_bytes()
    w, log = fake(tmp_path, monkeypatch, lines=MORE)
    ctx = ctx_for(tmp_path, w, lines=MORE)
    ctx.store = service.store()
    again = pipeline.scan_track(ctx, copy, rescan=True)
    assert again["state"] == "review" and "doesn't cover" in again["note"]
    new = [c for c in again["candidates"] if not c.get("decision")]
    assert [c["masked"] for c in new] == ["s***"]
    assert [c["masked"] for c in again["candidates"] if c.get("decision")] == ["f***"]  # kept from before
    assert again["output"]["file"] == str(copy) and copy.read_bytes() == old_copy  # nothing changed yet
    view = service.decide({"sha": rec["sha"], "id": new[0]["id"], "action": "approve"})
    assert view["state"] == "approved"
    j = jobs.Manager().run_now(jobs.Job("explicit_clean", "Clean", {"tracks": [rec["sha"]]}, device=False))
    assert j.state == "done" and j.verdict == "PASS", j.log
    assert any("made" in line and "again" in line for line in j.log)
    after = service.store().load(rec["sha"])
    assert after["state"] == "installed" and after["file"] == rec["output"]["original_moved_to"]
    assert Path(after["file"]).exists() and not album.exists()  # the original stayed put
    assert after["output"]["file"] == str(copy) and after["output"]["sha256"]
    [kept] = after["output"]["replaced"]
    assert kept.endswith(" (replaced " + time.strftime("%Y%m%d") + ").mp3")
    assert Path(kept).read_bytes() == old_copy  # the old copy is kept in _to_delete
    render = requests(log)[-1]
    assert render["op"] == "render" and render["file"] == rec["output"]["original_moved_to"]
    assert len(render["edits"]) == 2  # the word approved before and the new one
    t = ID3(copy)
    assert str(t["TIT2"]) == "Glass Heart CLEAN" and tagclean.advisory(t) == 2


def test_a_clean_copy_is_never_scanned_as_a_song_of_its_own(tmp_path, monkeypatch, album):
    ctx, rec, copy = _cleaned(tmp_path, monkeypatch, album)
    head, audio, tail = tagwriteback.split(copy.read_bytes())  # a real clean copy's audio differs from its original's
    copy.write_bytes(head + audio[:-1] + bytes([audio[-1] ^ 1]) + tail)
    stray = record.new(tagwriteback.audio_sha(copy.read_bytes()), copy)  # what a folder scan made of it before
    stray["state"] = "review"
    ctx.store.save(stray)
    _, log = fake(tmp_path, monkeypatch)
    n = len(requests(log))
    got = pipeline.scan_track(ctx, copy)
    assert got["sha"] == rec["sha"] and got["state"] == "installed" and requests(log)[n:] == []
    settled = ctx.store.load(stray["sha"])
    assert settled["state"] == "clean" and "clean copy Pomona made" in settled["note"]


def test_a_scan_again_that_stops_leaves_a_cleaned_song_as_it_was(tmp_path, monkeypatch, album):
    ctx, rec, copy = _cleaned(tmp_path, monkeypatch, album)
    before = copy.read_bytes()
    fake(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_WORKER_MODE", "error")
    again = pipeline.scan_track(ctx, copy, rescan=True)
    assert again["state"] == "installed" and "scan again stopped" in again["note"]
    assert again["output"] == rec["output"] and copy.read_bytes() == before


def test_a_cleaned_song_left_part_way_through_a_scan_again_is_put_back(tmp_path, monkeypatch, album):
    """Pomona closed during a scan again: the song's record is left part way (referenced). The next scan of its clean
    copy puts it back as cleaned, so its tile doesn't ask for a scan that would never come."""
    ctx, rec, copy = _cleaned(tmp_path, monkeypatch, album)
    rec["state"] = "referenced"
    ctx.store.save(rec)
    got = pipeline.scan_track(ctx, copy)
    assert got["state"] == "installed" and "stopped part way" in got["note"]
    assert service.song(copy)["status"] == "cleaned"


# ---- Scan again keeps what nothing new was heard against (5 Dec 2026: 3 to 7 minutes a song) ----------------------
def test_scan_again_hearing_nothing_new_runs_only_the_full_passes_and_keeps_what_was_found(
    tmp_path, monkeypatch, album
):
    w, log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    said = []
    ctx.say = said.append
    first = pipeline.scan_track(ctx, album)
    service_decide(ctx, first, "approve", technique="reverse", offset_ms=10)
    kept = ctx.store.load(first["sha"])
    n = len(requests(log))
    again = pipeline.scan_track(ctx, album, rescan=True)
    asked = requests(log)[n:]
    assert [r["op"] for r in asked] == ["asr"] and [p["name"] for p in asked[0]["passes"]] == ["base0", "base8"]
    assert again["state"] == "approved" and again["candidates"] == kept["candidates"]  # edits and excerpts too
    assert again["asr"] == kept["asr"] and any("nothing new heard" in m for m in said)
    assert again["asr"]["listed"] == pipeline.listed(ctx.pol)


def test_scan_again_runs_whole_for_an_older_record_or_a_word_whose_class_changed(tmp_path, monkeypatch, album):
    w, log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    for change in ("older", "class"):
        r = ctx.store.load(rec["sha"])
        if change == "older":
            del r["asr"]["listed"]  # scanned before Pomona noted the words it listened for
        else:
            label = r["candidates"][0]["label"]
            r["asr"]["listed"][label] = ["mild_keep", "keep"]  # the policy cleans it now: its class changed
        ctx.store.save(r)
        n = len(requests(log))
        pipeline.scan_track(ctx, album, rescan=True)
        assert len(requests(log)) - n == 4, change  # full passes, small re-reads, stems, excerpts


def test_nothing_new_needs_every_full_pass_hit_heard_before_and_the_same_lyrics(tmp_path, monkeypatch, album):
    w, _log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    now = pipeline.listed(ctx.pol)
    hit = rec["asr"]["hits"][0]
    word = {"label": hit["label"], "t0": hit["t0"], "t1": hit["t1"], "p": 0.9, "m": hit["masked"], "w": "x"}
    reads = [{"pass": "base0", "model": "base", "win": [0, 20], "words": [word]}]
    assert pipeline.nothing_new(rec, reads, rec["lyrics"], now, ctx.pol)
    moved = [{**reads[0], "words": [{**word, "t0": hit["t0"] + 5, "t1": hit["t1"] + 5}]}]
    assert not pipeline.nothing_new(rec, moved, rec["lyrics"], now, ctx.pol)  # heard somewhere new
    assert not pipeline.nothing_new(rec, reads, {**rec["lyrics"], "totals": {"strong": 9}}, now, ctx.pol)
    assert not pipeline.nothing_new({**rec, "state": "failed"}, reads, rec["lyrics"], now, ctx.pol)
    assert not pipeline.nothing_new(None, reads, rec["lyrics"], now, ctx.pol)


def test_scan_again_re_reads_when_this_scan_would_and_the_last_one_did_not(tmp_path, monkeypatch, album):
    """8 Dec 2026: As Your Friend's last scan heard the same two sub-gate words and re-read nothing, so a Scan again
    kept "clean" without the small model ever looking."""
    w, _log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    rec = pipeline.scan_track(ctx, album)
    assert rec["asr"]["passes"].get("small")  # this scan re-read its words
    now = pipeline.listed(ctx.pol)
    hit = rec["asr"]["hits"][0]
    word = {"label": hit["label"], "t0": hit["t0"], "t1": hit["t1"], "p": 0.9, "m": hit["masked"], "w": "x"}
    reads = [{"pass": "base0", "model": "base", "win": [0, 20], "words": [word]}]
    assert pipeline.nothing_new(rec, reads, rec["lyrics"], now, ctx.pol, rereads=True)
    looked_not = {**rec, "asr": {**rec["asr"], "passes": {"base0": 19, "base8": 18}}}
    assert pipeline.nothing_new(looked_not, reads, rec["lyrics"], now, ctx.pol)  # this scan wouldn't either
    assert not pipeline.nothing_new(looked_not, reads, rec["lyrics"], now, ctx.pol, rereads=True)


def test_a_scan_tells_its_progress_stage_by_stage(tmp_path, monkeypatch, album):
    """8 Dec 2026: Activity's % for a scan (explicit/progress.py); each worker request's stage, from its start to its
    end, in the order a scan runs them."""
    w, _log = fake(tmp_path, monkeypatch)
    ctx = ctx_for(tmp_path, w)
    told = []
    ctx.progress = lambda stage, f: told.append((stage, f))
    pipeline.scan_track(ctx, album)
    order = [s for n, (s, _) in enumerate(told) if n == 0 or told[n - 1][0] != s]
    assert order == ["passes", "rereads", "locate", "probes"]
    for stage in order:
        fs = [f for s, f in told if s == stage]
        assert fs[0] == 0.0 and fs[-1] == 1.0


def test_the_scan_job_reports_its_progress_to_the_end(tmp_path, monkeypatch, album):
    """8 Dec 2026: Activity's % for a scan, from the job itself: it moves with the stages and reaches 100%."""
    _roots(tmp_path)
    fake(tmp_path, monkeypatch)
    monkeypatch.setattr(service.pipeline.secrets, "token_hex", lambda n: SALT)
    monkeypatch.setattr(
        "pomona.plugins.explicit_content.lyricscheck.lines",
        lambda *a, **k: {"found": True, "instrumental": False, "lines": LINES},
    )
    seen = []
    job = jobs.Job("explicit_scan", "Scan", {"folder": str(album.parent), "files": [album.name]}, device=False)
    real = job.set_progress
    job.set_progress = lambda f, *a: (seen.append((f, job.state, job.view().get("progress"))), real(f, *a))[1]
    j = jobs.Manager().run_now(job)
    assert j.state == "done" and seen and seen[-1][0] == 1.0
    assert [f for f, _, _ in seen] == sorted(f for f, _, _ in seen) and len({f for f, _, _ in seen}) > 3
    # the song it is on, by its file name, for that song's own Scanning chip
    views = [v for _, _, v in seen if v]
    assert views and all(v["item"] == album.name for v in views) and views[-1]["item_pct"] >= 90
