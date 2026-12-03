"""The explicit pipeline end to end on temp files, with a fake audio worker (no ML): a scan without the worker stops
after S2; with it, S3 to S7 fill the record; a listener's approval and the clean job then install a CLEAN copy
(title, ITUNESADVISORY 2, file name) and move the original into _to_delete, with a tag backup restore-tags undoes.
Made-up songs and masked tokens only."""

import json
import time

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


def requests(log):
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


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
    again = pipeline.scan_track(ctx, album, rescan=True)
    assert again["candidates"][0]["decision"]["offset_ms"] == -20 and len(requests(log)) == 8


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
    assert rec["note"] == "cancelled after S2"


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
    rec = record.new("ab" * 32, __import__("pathlib").Path("/x/a.mp3"))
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
    root = album.anchor and __import__("pathlib").Path(album.anchor)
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
        kind, "clean", lambda mgr, job: seen.append(__import__("threading").current_thread().name) or {}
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
