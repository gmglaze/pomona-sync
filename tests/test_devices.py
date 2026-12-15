"""Several iPods (decided 30 Nov 2026): each iPod has its own library, backups, covers and cover-id mark in its own
folder (devices/store.py), Pomona remembers every iPod it has opened (devices/registry.py), every device job names its
iPod and a job waiting for one never holds up another's, the window shows one iPod at a time and switches to one that
is plugged in unless the shown one is in use, and drops go to the iPod shown."""

import json
import time
from pathlib import Path

import pytest

from pomona import config, jobs, library, server
from pomona.core import fsutil
from pomona.devices import main, registry, store
from pomona.plugins.auto_import import filing
from sim import album_folder, build_device, plug_in_many
from sim.device import MuxDevice

A, B = "00008030-AAAAAAAAAAAAAAAA", "00008030-BBBBBBBBBBBBBBBB"


@pytest.fixture
def two(tmp_path, monkeypatch):
    """Two simulated iPods connected at once, A and B, each with an album of its own."""
    a = build_device(tmp_path / "a", albums=[{"album": "Album A", "tracks": ["First Song"]}], name="iPod A", serial=A)
    b = build_device(tmp_path / "b", albums=[{"album": "Album B", "tracks": ["Other Song"]}], name="iPod B", serial=B)
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )
    plug_in_many(monkeypatch, a, b)
    return a, b


def _read(m, udid):
    j = m.run_now(jobs.Job("refresh", "Read", {}, udid=udid))
    assert j.state == "done" and j.verdict == "PASS", j.error
    return j


# ---- each iPod's folder -------------------------------------------------------------------------------------------
def test_each_ipod_has_its_own_folders():
    d = store.dirs(A)
    assert d.root == config.DATA / "devices" / A
    assert d.snapshot.is_dir() and d.backups.is_dir() and d.art.is_dir() and d.state == d.root / "state.json"
    assert store.known() == [A]


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "x" * 65, None, 5])
def test_a_folder_is_only_ever_named_by_a_udid(bad):
    with pytest.raises(ValueError, match="UDID"):
        store.dirs(bad)


def test_the_old_shared_folders_move_into_the_main_ipods_once(tmp_path):
    for name in ("snapshot", "backups", "art"):
        (config.DATA / name).mkdir(exist_ok=True)
    (config.DATA / "snapshot" / "library.json").write_text("{}", encoding="utf-8")
    (config.DATA / "backups" / "ipod_backup_1").mkdir()
    (config.DATA / "state.json").write_text("{}", encoding="utf-8")
    # art/ is empty: nothing to move
    assert store.migrate(A) == ["snapshot", "backups", "state.json"]
    d = store.dirs(A)
    assert (d.snapshot / "library.json").exists() and (d.backups / "ipod_backup_1").is_dir() and d.state.exists()
    assert not (config.DATA / "snapshot").exists() and not (config.DATA / "state.json").exists()
    assert store.migrate(A) == []  # nothing left to move


def test_a_part_the_ipod_already_has_is_left_where_it_is():
    d = store.dirs(A)
    (d.snapshot / "library.json").write_text('{"mine": 1}', encoding="utf-8")
    (config.DATA / "snapshot").mkdir(exist_ok=True)
    (config.DATA / "snapshot" / "library.json").write_text('{"old": 1}', encoding="utf-8")
    assert store.migrate(A) == []
    assert json.loads((d.snapshot / "library.json").read_text()) == {"mine": 1}


def test_the_app_moves_the_old_folders_when_it_starts_with_a_main_ipod():
    main.adopt(A, "iPod A")
    (config.DATA / "snapshot").mkdir(exist_ok=True)
    (config.DATA / "snapshot" / "library.json").write_text(
        json.dumps({"songs": [], "albums": [], "stats": {"songs": 7}})
    )
    m = jobs.Manager()
    assert m.shown == A and m.snapshot["stats"]["songs"] == 7 and (store.dirs(A).snapshot / "library.json").exists()


def test_the_old_folders_move_into_the_first_main_ipod_when_it_is_adopted(two, tmp_path):
    (config.DATA / "snapshot").mkdir(exist_ok=True)
    (config.DATA / "snapshot" / "library.json").write_text("{}", encoding="utf-8")
    _read(jobs.Manager(), A)
    assert main.main()[0] == A and not (config.DATA / "snapshot").exists()


def test_backups_are_pruned_per_ipod():
    d = store.dirs(A)
    for i in range(12):
        (d.backups / f"ipod_backup_{i:02d}").mkdir()
    (store.dirs(B).backups / "ipod_backup_00").mkdir()
    store.prune_backups(d, keep=10)
    assert sorted(p.name for p in d.backups.iterdir())[0] == "ipod_backup_02"
    assert (store.dirs(B).backups / "ipod_backup_00").exists()


# ---- the iPods Pomona knows ---------------------------------------------------------------------------------------
def test_an_ipod_is_recorded_when_first_opened_and_kept_current():
    assert registry.seen(A, "iPod\x07 A", "iPod9,1", "15.8.8", "USB") is True
    first = registry.get(A)["first_seen"]
    time.sleep(0.01)
    assert registry.seen(A, "Renamed", "iPod9,1", "15.8.9", "Wi-Fi") is False
    rec = registry.get(A)
    assert rec["name"] == "Renamed" and rec["ios"] == "15.8.9" and rec["via"] == "Wi-Fi" and rec["first_seen"] == first
    assert registry.name_of(B) == "iPod" and registry.seen(A, "", via="carrier pigeon") is False
    assert registry.get(A)["name"] == "iPod" and registry.get(A)["via"] == "USB"


def test_a_registry_that_cant_be_read_counts_as_none():
    (config.DATA / "devices.json").write_text("{not json", encoding="utf-8")
    assert registry.all_devices() == {}
    (config.DATA / "devices.json").write_text(json.dumps({"devices": {"../x": {}, A: {"name": "ok"}}}))
    assert list(registry.all_devices()) == [A]


def test_a_read_refused_for_a_moment_is_tried_again(tmp_path, monkeypatch):
    """On Windows a file being saved or scanned can't be opened for a moment (2 Dec 2026: about twenty times in an
    evening for devices.json): the read waits and tries again."""
    f = tmp_path / "x.json"
    f.write_text("{}", encoding="utf-8")
    real, tries = Path.read_bytes, []

    def refused_twice(self):
        tries.append(self)
        if len(tries) < 3:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", refused_twice)
    assert fsutil.read_text(f, delay=0) == "{}" and len(tries) == 3
    tries.clear()
    with pytest.raises(PermissionError):
        fsutil.read_text(f, retries=2, delay=0)
    with pytest.raises(FileNotFoundError):
        fsutil.read_text(tmp_path / "missing.json", delay=0)


def test_the_ipod_list_is_never_saved_over_from_a_read_that_failed(monkeypatch, caplog):
    """A list that can't be read now is left as it is: the iPod being opened isn't recorded this time, rather than
    saved alone over every other iPod in it."""
    registry.seen(A, "iPod A")
    registry.seen(B, "iPod B")
    f = config.DATA / "devices.json"
    before = f.read_bytes()

    def refused(path, *a, **k):
        raise PermissionError(13, "Permission denied", str(path))

    real = fsutil.read_text
    monkeypatch.setattr(fsutil, "read_text", refused)
    assert registry.all_devices() == {} and "can't be read" in caplog.text
    with pytest.raises(OSError, match="left as it is"):
        registry.seen(B, "iPod B renamed")
    assert f.read_bytes() == before
    monkeypatch.setattr(fsutil, "read_text", real)  # not undo(): that would also undo the test's own data folder
    assert {A, B} <= set(registry.all_devices()) and registry.name_of(B) == "iPod B"


def test_a_list_that_isnt_one_is_kept_aside_before_a_new_one_starts():
    f = config.DATA / "devices.json"
    f.write_text("{not json", encoding="utf-8")
    assert registry.seen(A, "iPod A") is True
    assert A in registry.all_devices()
    kept = list(config.DATA.glob("devices.json.unreadable-*"))  # A only: the old list said nothing usable
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"


def test_a_session_goes_on_when_the_ipod_list_cant_be_read(two, monkeypatch, caplog):
    def refused(path, *a, **k):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(fsutil, "read_text", refused)
    _read(jobs.Manager(), A)  # opened and read; only its record waits for the next time
    assert "the iPod was not recorded" in caplog.text


# ---- two iPods side by side ---------------------------------------------------------------------------------------
def test_two_ipods_keep_their_libraries_apart(two):
    m = jobs.Manager()
    _read(m, A)
    _read(m, B)
    assert [x["album"] for x in m.library_of(A)["albums"]] == ["Album A"]
    assert [x["album"] for x in m.library_of(B)["albums"]] == ["Album B"]
    assert library.load_snapshot(store.dirs(B))["albums"][0]["album"] == "Album B"
    assert main.main()[0] == A and set(registry.all_devices()) == {A, B}


def test_a_send_to_one_ipod_leaves_the_other_alone(two, tmp_path):
    a, b = two
    m = jobs.Manager()
    _read(m, A)
    src = album_folder(tmp_path / "New Album", ["Song One"], album="New Album")
    j = m.run_now(jobs.Job("send", "Send", {"folder": str(src)}, udid=B))
    assert j.state == "done" and j.verdict == "PASS", j.error
    assert "New Album" in {t["album"] for t in b.tracks()} and "New Album" not in {t["album"] for t in a.tracks()}
    assert [x["album"] for x in m.library_of(A)["albums"]] == ["Album A"]  # A's library as it was
    assert {x["album"] for x in m.library_of(B)["albums"]} == {"Album B", "New Album"}
    assert list(store.dirs(B).backups.iterdir()) and not list(store.dirs(A).backups.iterdir())
    assert a.sessions == [] and len(b.sessions) == 1


def test_a_preview_plans_against_its_own_ipods_database(two, tmp_path):
    m = jobs.Manager()
    _read(m, A)
    _read(m, B)
    src = album_folder(tmp_path / "Album B", ["Other Song"], album="Album B")
    on_b = m.run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False, udid=B))
    on_a = m.run_now(jobs.Job("preview", "Check", {"folder": str(src)}, device=False, udid=A))
    assert on_b.result["plan"]["mode"] == "update" and on_a.result["plan"]["mode"] == "new"


def test_filing_follows_sends_to_the_main_ipod_only(two, tmp_path):
    root = tmp_path / "music"
    (root / "new").mkdir(parents=True)
    (root / "done").mkdir()
    rules = json.loads(config.RULES.read_text())
    config.RULES.write_text(json.dumps({**rules, "library_roots": [str(root)]}), encoding="utf-8")
    config.save_settings({"file_done": True, "file_from": str(root / "new"), "file_to": str(root / "done")})
    m = jobs.Manager()
    _read(m, A)  # A is the main iPod
    src = album_folder(root / "new" / "For B", ["Song One"], album="For B")
    j = m.run_now(jobs.Job("send", "Send", {"folder": str(src)}, udid=B))
    assert j.verdict == "PASS" and src.is_dir() and "filed" not in j.result
    j = m.run_now(jobs.Job("send", "Send", {"folder": str(src)}, udid=A))
    assert j.verdict == "PASS" and not src.exists() and j.result["filed"]["moved_to"]
    assert filing.applies(root / "new" / "x")


def test_a_job_waiting_for_one_ipod_doesnt_hold_up_another(two):
    _, b = two
    b.unplug()
    registry.seen(B, "iPod B")
    m = jobs.Manager(wait_for_device=True)
    first = m.submit(jobs.Job("refresh", "Read B", {}, udid=B))
    second = m.submit(jobs.Job("refresh", "Read A", {}, udid=A))
    end = time.time() + 10
    while second.state != "done" and time.time() < end:
        time.sleep(0.05)
    assert second.state == "done" and first.state == "waiting"
    assert any("waiting: iPod B isn't connected" in line for line in first.log)
    b.plug()
    while first.state != "done" and time.time() < end:
        time.sleep(0.05)
    assert first.state == "done" and m.library_of(B)["albums"][0]["album"] == "Album B"


def test_the_saved_queue_keeps_each_jobs_ipod(two):
    _, b = two
    b.unplug()
    registry.seen(B, "iPod B")
    m = jobs.Manager(wait_for_device=True, keep_queue=True)
    j = m.submit(jobs.Job("renumber", "Fix", {"numbers": {"1": 2}}, udid=B))
    end = time.time() + 5
    while j.state != "waiting" and time.time() < end:
        time.sleep(0.05)
    saved = json.loads((config.DATA / "queue.json").read_text())
    assert [x["ipod"] for x in saved] == [B]
    m.cancel(j.id)
    (config.DATA / "queue.json").write_text(json.dumps([{**saved[0], "ipod": "../bad"}, saved[0]]))
    m2 = jobs.Manager(keep_queue=True)
    back = [x for x in m2.list_jobs() if x.kind == "renumber"]
    assert back[0].udid in ("", A) and back[1].udid == B  # a bad UDID is dropped: the job takes the default iPod
    for x in back:
        m2.cancel(x.id)


# ---- what the window sees -----------------------------------------------------------------------------------------
def test_the_switcher_lists_every_ipod_the_main_one_first(two):
    _, b = two
    m = jobs.Manager()
    _read(m, B)  # B is read first, so it is the main iPod
    _read(m, A)
    m.poll_devices()
    got = m.known_devices()
    assert [(d["udid"], d["name"], d["main"], d["connected"], d["songs"]) for d in got] == [
        (B, "iPod B", True, True, 1),
        (A, "iPod A", False, True, 1),
    ]
    b.unplug()
    m.poll_devices()
    assert [d["connected"] for d in m.known_devices()] == [False, True]


def test_an_ipod_never_opened_is_listed_as_new(two):
    m = jobs.Manager()
    _read(m, A)
    m.poll_devices()
    assert m.devices[B]["name"] == "New iPod" and m.devices[A]["name"] == "iPod A"


def test_the_window_shows_one_ipod_and_its_library(two):
    m = jobs.Manager()
    _read(m, A)
    _read(m, B)
    m.show(B)
    assert m.snapshot["albums"][0]["album"] == "Album B" and m.device["name"] == "iPod B"
    m.show(A)
    assert m.snapshot["albums"][0]["album"] == "Album A"
    with pytest.raises(ValueError):
        m.show("../x")


def test_a_newly_connected_ipod_is_read_and_shown(two, monkeypatch):
    _, b = two
    m = jobs.Manager()
    _read(m, A)
    m.shown_at = 0.0  # A was chosen long ago
    b.unplug()
    queued = []
    monkeypatch.setattr(m, "submit", lambda j: queued.append((j.kind, j.udid)))
    st = {"was": set(), "last_check": {}}
    m.watch_step(st)
    assert m.shown == A
    b.plug()
    m.watch_step(st)
    assert ("refresh", B) in queued and m.shown == B


def test_the_shown_ipod_isnt_switched_away_from_while_in_use(two, monkeypatch):
    _, b = two
    m = jobs.Manager()
    _read(m, A)
    m.show(A)  # just chosen by the owner
    b.unplug()
    monkeypatch.setattr(m, "submit", lambda j: None)
    st = {"was": set(), "last_check": {}}
    m.watch_step(st)
    b.plug()
    m.watch_step(st)
    assert m.shown == A
    m.shown_at = 0.0  # long ago now; but a job for A waits
    m._register(waiting := jobs.Job("renumber", "Fix", {}, udid=A))
    waiting.state = "waiting"
    b.unplug()
    m.watch_step(st)
    b.plug()
    m.watch_step(st)
    assert m.shown == A
    waiting.state = "cancelled"
    b.unplug()
    m.watch_step(st)
    b.plug()
    m.watch_step(st)
    assert m.shown == B


def test_the_window_opens_on_the_ipod_it_showed_last(two):
    main.adopt(A, "iPod A")
    m = jobs.Manager()
    _read(m, A), _read(m, B)
    m.show(B)
    assert config.settings()["shown_device"] == B
    again = jobs.Manager()  # Pomona closed and opened again, both iPods still connected
    assert again.shown == B
    st: dict = {"was": set(), "last_check": {}}
    again.watch_step(st, auto_refresh=False)  # both are there at the start: neither plugged in, neither takes over
    assert again.shown == B
    config.save_settings({"shown_device": "00008030-0000000000000000"})  # an iPod Pomona no longer knows
    assert jobs.Manager().shown == A


def test_an_ipod_turning_up_on_wifi_doesnt_take_the_window_but_one_plugged_in_does(two, monkeypatch):
    _, b = two
    main.adopt(A, "iPod A")
    m = jobs.Manager()
    _read(m, B)
    m.show(A)
    m.shown_at = 0.0  # chosen long ago
    monkeypatch.setattr(m, "submit", lambda j: None)
    config.save_settings({"wifi_sync": True})
    b.wifi_sync, b.on_wifi = True, False
    b.unplug()
    st: dict = {"was": set(), "last_check": {}}
    m.watch_step(st)
    b.on_wifi = True  # B wakes up on the home Wi-Fi
    m.watch_step(st)
    assert B in m.devices and m.devices[B]["via"] == "Wi-Fi" and m.shown == A
    b.plug()  # and now its cable goes in
    m.watch_step(st)
    assert m.shown == B


def test_the_ipod_shown_last_gets_a_minute_to_be_found_at_the_start(two):
    _, b = two
    main.adopt(A, "iPod A")
    m = jobs.Manager()
    _read(m, B)
    m.show(B)
    b.unplug()
    m = jobs.Manager()  # opened again with only A connected
    st: dict = {"was": set(), "last_check": {}}
    m.watch_step(st, auto_refresh=False)  # no library reads: one still running would hold the next look back
    assert m.shown == B  # the window waits for it
    m._hold_until = 0.0  # a minute later, still not found
    m.watch_step(st, auto_refresh=False)
    assert m.shown == A


def test_the_test_mode_never_notes_the_ipod_shown():
    m = jobs.Manager(fake_device=True)
    m.show(store.FAKE)
    assert not config.settings().get("shown_device")


def test_a_known_ipod_over_wifi_is_reached_but_never_a_new_one():
    main.adopt(A, "iPod A")
    registry.seen(B, "iPod B")
    listed = [MuxDevice(A, "USB"), MuxDevice(B, "Network"), MuxDevice("00008030-CCCCCCCCCCCCCCCC", "Network")]
    assert [d.serial for d in main.reachable(listed, wifi=True)] == [A, B]
    assert [d.serial for d in main.reachable(listed, wifi=False)] == [A]


# ---- the API ------------------------------------------------------------------------------------------------------
def test_drops_go_to_the_ipod_shown_and_scripts_to_the_main_one(two, tmp_path):
    app = server.App(watch=False)
    _read(app.jobs, A)
    _read(app.jobs, B)
    app.jobs.show(B)
    src = album_folder(tmp_path / "Album", ["Song"])
    held = []
    app.jobs.submit = lambda j: held.append(j) or j
    app.submit("send", {"folder": str(src)})
    app.submit("send", {"folder": str(src)}, source="automation")
    app.submit("send", {"folder": str(src), "device": B}, source="automation")
    app.submit("import", {"folder": str(src)})
    assert [j.udid for j in held] == [B, A, B, B]
    with pytest.raises(ValueError, match="doesn't know"):
        app.submit("send", {"folder": str(src), "device": "00008030-CCCCCCCCCCCCCCCC"})
    with pytest.raises(ValueError, match="UDID"):
        app.submit("send", {"folder": str(src), "device": "../x"})


def test_the_status_lists_the_ipods_and_show_switches(two):
    app = server.App(watch=False)
    _read(app.jobs, A)
    _read(app.jobs, B)
    app.jobs.poll_devices()
    st = app.status()
    assert st["shown"] == A and [d["udid"] for d in st["devices"]] == [A, B]
    out = app.show({"device": B})
    assert out["shown"] == B and app.jobs.shown == B and app.library()["albums"][0]["album"] == "Album B"
    assert app.status()["snapshot"]["device"]["DeviceName"] == "iPod B"


def test_covers_come_from_the_shown_ipods_own_folder(two):
    app = server.App(watch=False)
    _read(app.jobs, A)
    _read(app.jobs, B)
    (store.dirs(A).art / "77.jpg").write_bytes(b"a's cover")
    app.jobs.show(A)
    assert app.art_file("77") == store.dirs(A).art / "77.jpg"
    app.jobs.show(B)
    assert app.art_file("77") is None  # B's library is another iPod's: its covers are its own


def test_the_window_has_the_switcher(api):
    req = api[2]
    js = req("/static/devices.js")[2]
    assert "function renderDevices" in js and 'api("show"' in js
    # a dropdown opened from the device panel, not a list always on screen (30 Nov 2026)
    assert 'aria-haspopup", "listbox"' in js and "function pickOpen" in js and 'role="option"' in js
    assert '<script src="/static/devices.js"></script>' in req("/")[2]


# ---- an iPod that hasn't trusted this PC (2 Dec 2026) ------------------------------------------------------------
def test_an_ipod_that_hasnt_trusted_this_pc_says_so_and_is_read_once_it_has(two):
    """Plugged in with its Trust prompt unanswered (or the trust gone): the iPod is listed but can't be opened.
    Pomona never asks for the trust itself; it names what to do in the window and in the job, and looks again."""
    a, _ = two
    a.trusted = False
    registry.seen(A, "iPod A")  # opened before: the trust was lost since
    m = jobs.Manager()
    m.RETRY_PAUSE, m.TRUST_EVERY = 0, 0
    m.show(A)
    m.poll_devices()
    j = m.run_now(jobs.Job("refresh", "Read", {}, udid=A))
    assert j.state == "failed" and "tap Trust" in j.error and "plug it back in" in j.error, j.error
    assert A in m.untrusted and "iPod A hasn't trusted this computer yet" in m.poll_device()["trust"]
    assert next(d for d in m.known_devices() if d["udid"] == A)["trusted"] is False
    assert next(d for d in m.known_devices() if d["udid"] == B)["trusted"] is True

    m.show(B)
    assert m.poll_device()["trust"] is None  # B trusts this PC: nothing to say
    m.show(A)
    a.trusted = True  # Trust tapped
    assert m.trusted_now(A) is True and A not in m.untrusted and m.poll_device()["trust"] is None
    _read(m, A)


def test_a_job_waits_for_the_trust_and_runs_once_it_is_given(two):
    a, _ = two
    a.trusted = False
    m = jobs.Manager(wait_for_device=True)
    m.RETRY_PAUSE, m.TRUST_EVERY = 0, 0
    m.poll_devices()
    j = m.submit(jobs.Job("refresh", "Read", {}, udid=A))
    deadline = time.time() + 10
    while time.time() < deadline and not (j.state == "waiting" and "tap Trust" in str(j.waiting_for)):
        time.sleep(0.05)
    assert j.state == "waiting" and "tap Trust" in str(j.waiting_for), (j.state, j.waiting_for, j.log)
    a.trusted = True
    while time.time() < deadline and j.state not in ("done", "failed"):
        time.sleep(0.05)
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log)


def test_unplugging_an_ipod_that_hadnt_trusted_this_pc_forgets_it(two):
    a, _ = two
    a.trusted = False
    m = jobs.Manager()
    m.stamps[A] = "read before"
    assert m.light_check(A) is False and A in m.untrusted  # the regular look notices it too
    a.plugged = False
    m.poll_devices()
    assert A not in m.untrusted


def test_the_window_names_the_trust_it_waits_for(api):
    js = (Path(server.__file__).parent / "ui" / "app.js").read_text(encoding="utf-8")
    assert "d.trust" in js
    assert "waiting for Trust" in (Path(server.__file__).parent / "ui" / "devices.js").read_text(encoding="utf-8")
