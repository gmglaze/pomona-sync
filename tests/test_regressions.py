"""One test per verified defect from the 27 Nov 2026 code review (Pomona code review 2026-11-27, Verified defects).

Each test states the behaviour the fix must deliver. Until its fix lands it is marked
xfail(strict=True): CI stays green, and the fix's own change must remove the marker (a fix that makes a test pass
while the marker is still there fails CI, so the tracker can't drift from the code).

No device and no network: a fake iPod, the silent fixture and a private data folder (conftest)."""
import json, shutil, threading, time, urllib.error, urllib.request
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TCON, TIT2, TPE1, TPE2, TRCK

from conftest import make_track


# ---- helpers ---------------------------------------------------------------------------------------------------

def _album(folder: Path, album: str, title: str):
    return make_track(folder, "01 Intro.mp3", [TIT2(encoding=3, text=title), TPE1(encoding=3, text=album + " Artist"),
                                               TPE2(encoding=3, text=album + " Artist"), TALB(encoding=3, text=album),
                                               TRCK(encoding=3, text="1/10"), TCON(encoding=3, text="Pop")])


def _cleaned_copy(src: Path, root: Path, new_title: str) -> Path:
    clean = root / (src.name + "_clean"); clean.mkdir()
    shutil.copy(src / "01 Intro.mp3", clean / "01 Intro.mp3")
    t = ID3(str(clean / "01 Intro.mp3")); t.setall("TIT2", [TIT2(encoding=3, text=new_title)]); t.save()
    return clean


@pytest.fixture
def api():
    """A real local API on a random port (fake device, no watcher), and a small HTTP client for it."""
    from pomona import server
    app = server.App(fake=True, watch=False)
    httpd = server.serve(app, 0)
    port = httpd.server_address[1]

    def req(path, data=None, headers=None, method=None):
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers or {},
                                   method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")
    yield app, port, req
    httpd.shutdown(); httpd.server_close()


# ---- 1. tag backups overwrite each other ----------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 1, fixed by WP2")
def test_defect_1_tag_backups_never_overwrite(tmp_path):
    """Two folders written back by one job, each holding '01 Intro.mp3': both old tag sets are kept, and each
    restores its own file."""
    import pomona  # noqa: F401  (puts the core modules on the path)
    import tagwriteback
    bk = tmp_path / "backups_of_one_job"
    srcs = {}
    for alb in ("AlbumA", "AlbumB"):
        src = tmp_path / alb; _album(src, alb, f"{alb} original"); srcs[alb] = src
        tagwriteback.write_back(_cleaned_copy(src, tmp_path, f"{alb} cleaned"), src, bk, log=lambda m: None)
    blobs = sorted(bk.rglob("*.tagbak"))
    assert len(blobs) == 2, [p.relative_to(bk) for p in blobs]
    for alb, src in srcs.items():
        mine = [b for b in blobs
                if tagwriteback.read_backup(b.read_bytes())[0].get("source", "").replace("\\", "/").endswith(f"{alb}/01 Intro.mp3")]
        assert len(mine) == 1, f"{alb}: no backup of its own"
        fixed = tagwriteback.restore(mine[0].read_bytes(), (src / "01 Intro.mp3").read_bytes())
        out = tmp_path / f"{alb}_restored.mp3"; out.write_bytes(fixed)
        assert str(ID3(str(out))["TIT2"]) == f"{alb} original"


@pytest.mark.xfail(strict=True, reason="defect 1, fixed by WP2")
def test_defect_1_fix_tags_recursive_keeps_one_backup_per_rewritten_song(tmp_path):
    from pomona import config, jobs
    lib = tmp_path / "Music"
    for alb in ("Album One", "Album Two"):
        make_track(lib / alb, "01 Intro.mp3", [TIT2(encoding=3, text="Intro"), TPE1(encoding=3, text=alb + " Artist"),
                                               TPE2(encoding=3, text=alb + " Artist"), TALB(encoding=3, text=alb),
                                               TRCK(encoding=3, text="1/10"), TCON(encoding=3, text="Pop")])
    m = jobs.Manager(fake_device=True)
    j = jobs.Job("audit", "Fix tags", {"folder": str(lib), "recursive": True, "write": True}, device=False)
    m.run_now(j)
    assert j.state == "done", j.error
    written = j.result["totals"]["written"]
    assert written == 2
    assert len(list(config.REPORTS.rglob("*.tagbak"))) == written


# ---- 2. the API token is served to anyone, and any Host is accepted -------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 2, fixed by WP3")
def test_defect_2_foreign_host_is_refused(api):
    app, port, req = api
    code, _, body = req("/", headers={"Host": f"attacker.example:{port}"})
    assert code in (403, 421), code
    assert app.token not in body
    code, _, _ = req("/api/status", headers={"Host": f"attacker.example:{port}", "X-Token": app.token})
    assert code in (403, 421), code


@pytest.mark.xfail(strict=True, reason="defect 2, fixed by WP3")
def test_defect_2_foreign_origin_cannot_post(api):
    app, port, req = api
    code, _, _ = req("/api/refresh", data=b"{}", headers={"X-Token": app.token, "Content-Type": "application/json",
                                                          "Origin": "http://attacker.example"})
    assert code == 403, code


# ---- 3. one bad queued job kills the job worker ---------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 3, fixed by WP4")
def test_defect_3_bad_queued_kind_does_not_kill_the_worker():
    from pomona import config, jobs
    (config.DATA / "queue.json").write_text(json.dumps([{"kind": "bogus", "title": "x", "params": {}}]), encoding="utf-8")
    m = jobs.Manager(fake_device=True, wait_for_device=True, keep_queue=True)
    time.sleep(0.3)
    assert any(t.name == "jobs" and t.is_alive() for t in threading.enumerate())
    j = m.submit(jobs.Job("refresh", "Read", {}))
    t0 = time.time()
    while j.state in jobs.ACTIVE and time.time() - t0 < 10: time.sleep(0.05)
    assert j.state not in jobs.ACTIVE, "a later job must still run"
    with pytest.raises(ValueError):
        m.submit(jobs.Job("bogus", "x", {}))


# ---- 4. stored HTML injection through settings ----------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 4, fixed by WP3")
def test_defect_4_theme_is_validated_and_never_written_raw(api):
    app, port, req = api
    payload = '"><img src=x onerror=alert(1)><x y="'
    code, _, _ = req("/api/settings", data=json.dumps({"settings": {"theme": payload}}).encode(),
                     headers={"X-Token": app.token, "Content-Type": "application/json"})
    assert code == 400, code
    _, _, html = req("/")
    assert payload not in html


# ---- 5. a rules.json typo is ignored, then erased -------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 5, fixed by WP2")
def test_defect_5_unreadable_rules_are_kept_and_reported():
    from pomona import config
    typo = '{"catalog": {"country": "gb"}, }'
    config.RULES.write_text(typo, encoding="utf-8")
    config.rules()
    assert config.rules_problem(), "a rules.json that doesn't parse must be reported"
    with pytest.raises(Exception):
        config.save_rule_switches({"lyrics": False})       # must refuse to write over a file it couldn't read
    kept = [p.read_text(encoding="utf-8") for p in (config.RULES, config.RULES.with_name("rules.json.bad")) if p.exists()]
    assert typo in kept, "the user's own rules file must not be lost"


# ---- 6. same-second jobs share backup folders -----------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 6, fixed by WP2")
def test_defect_6_jobs_created_together_get_their_own_paths():
    from pomona import jobs
    a, b = jobs.Job("send", "Send A", {}), jobs.Job("send", "Send B", {})
    assert a.uid != b.uid
    assert a.uid[:15] == a.stamp and len(a.uid) > len(a.stamp)     # still sorts by time


# ---- 7. no security headers -----------------------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 7, fixed by WP3")
def test_defect_7_security_headers(api):
    app, port, req = api
    for path, hdr in (("/", {}), ("/api/status", {"X-Token": app.token})):
        _, h, _ = req(path, headers=hdr)
        h = {k.lower(): v for k, v in h.items()}
        assert h.get("x-content-type-options") == "nosniff", path
        assert "frame-ancestors 'none'" in h.get("content-security-policy", ""), path
        assert h.get("referrer-policy") == "no-referrer", path


# ---- 8. race on the jobs dict ---------------------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="defect 8, fixed by WP4")
def test_defect_8_status_while_jobs_are_submitted():
    """App.status() iterates the jobs while another thread submits: it must never raise."""
    from pomona import jobs, server
    app = server.App(fake=True, watch=False)
    app.jobs.previews.submit = lambda *a, **k: None          # keep the registry growing without running anything
    errors, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                app.status()
            except RuntimeError as e:
                errors.append(str(e)); stop.set()

    def writer():
        t0 = time.time()
        while not stop.is_set() and time.time() - t0 < 4:
            app.jobs.submit(jobs.Job("preview", "x", {}, device=False))
    ts = [threading.Thread(target=reader, daemon=True), threading.Thread(target=writer, daemon=True)]
    [t.start() for t in ts]; [t.join(10) for t in ts]; stop.set()
    assert not errors, errors[0]
