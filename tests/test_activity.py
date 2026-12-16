"""Activity (pomona/activity.py): one row for each thing Pomona is doing, from every source (the owner's decision, 13
Dec 2026). A plan that converts a download and sends it, and the import its send made, are one row through every
stage; a plugin's plan about the folder an import worked on, and what a plugin says about an import, join that
import's row; the new albums wait in Ready to import; what needs the owner is counted for Activity's badge from every
source, and is still there after a restart (it comes from the reports and the plans' store)."""

import json
import time
from pathlib import Path

import pytest

from pomona import activity, config, jobs, server
from pomona.plugins import REGISTRY
from pomona.plugins.auto_import import routes as new_routes
from pomona.plugins.auto_import import rows as new_rows
from pomona.plugins.base import ActivityNote, Plugin, Proposal, Step
from pomona.plugins.example import Example
from pomona.plugins.runtime import Runtime

UID_A = "20261213_101500_aaaaaa"
UID_B = "20261213_101600_bbbbbb"


def report(uid, folder, *, verdict="PASS", state="done", when=None, reasons=(), plugin="", album="Fever XXV", **extra):
    """An import's report on disk, as a send that ended leaves it (send_<uid>.json)."""
    when = time.time() if when is None else when
    result = {"tag_report": {"album": album, "album_artist": "Kylie Minogue"}}
    if verdict == "PASS":
        result.update(ops=2, plan={"mode": "new", "counts": {"add": 2}})
    if verdict == "REVIEW":
        result["concerns"] = [{"code": "flag", "reason": r} for r in reasons]
    view = {
        "state": state,
        "verdict": verdict,
        "created": when - 5,
        "finished": when,
        "params": {"folder": str(folder), "auto": True, **({"plugin": plugin} if plugin else {})},
        "result": result,
        **extra,
    }
    (config.REPORTS / f"send_{uid}.json").write_text(json.dumps(view), encoding="utf-8")


def held(m, kind, title, params, device=False, state="queued", log=()):
    """A job this run holds in a given state, without running it."""
    j = jobs.Job(kind, title, params, device=device)
    j.state = state
    j.log.extend(log)
    m._register(j)
    return j


P1, P2 = "p_20261213_120000_aaaaaa", "p_20261213_120100_bbbbbb"  # as Runtime makes them (PROPOSAL_ID)


def plan(rt, pid=P1, title="Convert Fever XXV to MP3", state="waiting", folder="", jobs_=(), created=None):
    p = Proposal(
        key=pid,
        title=title,
        summary="17 FLAC files become MP3, then it goes onto the iPod",
        steps=[Step("convert", "Convert 17 songs"), Step("send", "Send it to the iPod")],
        kind="file",
        params={"folder": folder} if folder else {},
        id=pid,
        plugin="example",
        state=state,
        created=time.time() if created is None else created,
        jobs=list(jobs_),
    )
    return rt.store("example").add(p)


def rec(j):
    return {"id": j.id, "uid": j.uid, "kind": j.kind, "title": j.title}


@pytest.fixture
def world(example):
    m = jobs.Manager()
    return m, Runtime(m)


def by_id(rows):
    return {r["id"]: r for r in rows}


def test_a_flac_drop_is_one_row_from_its_plan_through_its_import(world, tmp_path):
    m, rt = world
    folder = tmp_path / "Fever XXV"
    folder.mkdir()
    p = plan(rt)
    (row,) = activity.rows(m, rt)
    assert (row["id"], row["group"], row["line"]) == (f"plan:example:{P1}", "need", p.summary)
    assert [a["id"] for a in row["actions"]] == ["go", "skip"] and row["actions"][0]["primary"]

    convert = held(
        m, "example.file", "Convert", {"folder": str(folder)}, state="running", log=["12:00:01 converting 9 of 17"]
    )
    convert.set_progress(9 / 17)
    p.state, p.jobs = "approved", [rec(convert)]
    (row,) = activity.rows(m, rt)
    assert (row["group"], row["line"], row["progress"]["pct"]) == ("running", "Converting 9 of 17", 52)
    assert [a["id"] for a in row["actions"]] == ["cancel"]

    convert.state = "done"
    send = held(m, "send", "Send Fever XXV", {"folder": str(folder), "auto": True, "plugin": "example"}, device=True)
    p.jobs.append(rec(send))
    (row,) = activity.rows(m, rt)
    assert (row["id"], row["group"], row["state"], row["line"]) == (
        f"plan:example:{P1}",
        "running",
        "waiting",
        "Queued",
    )
    assert row["links"]["import"] == send.uid and row["links"]["plan"] == {"plugin": "example", "id": P1}
    assert row["cover"] == f"/api/imports/{send.uid}/art"
    assert [s["text"] for s in row["detail"]["steps"]] == ["Convert 17 songs", "Send it to the iPod"]

    send.state = "running"
    send.log.append("12:01:00 writing 17 songs")
    (row,) = activity.rows(m, rt)
    assert (row["state"], row["line"]) == ("running", "Writing 17 songs")

    send.state = "done"
    report(send.uid, folder, verdict="REVIEW", reasons=["$.H.I.T: may be explicit"], plugin="example")
    rt.refresh("example")
    (row,) = activity.rows(m, rt)
    assert (row["id"], row["group"], row["label"], row["line"]) == (
        f"plan:example:{P1}",
        "need",
        "Needs you",
        "$.H.I.T: may be explicit",
    )
    assert [a["id"] for a in row["actions"]] == ["review", "dismiss"]
    assert activity.summary(m, rt) == {"need": 1, "running": 0}

    report(send.uid, folder, plugin="example")  # the owner reviewed it and it went on
    (row,) = activity.rows(m, rt)
    assert (row["group"], row["label"], row["line"]) == ("done", "Added", "On the iPod: 2 songs")
    assert row["detail"]["changes"] == send.uid  # expanding it shows the per-song changes, as History's did


def test_an_import_stopped_for_explicit_content_needs_the_owner_and_opens_that_plugins_panel(
    world, tmp_path, monkeypatch
):
    m, rt = world
    report(UID_A, tmp_path / "Album", verdict="REVIEW", reasons=["02 Loud Song: may be explicit"])
    report(UID_B, tmp_path / "Other")
    notes = [("explicit", ActivityNote(UID_A, "Flagged as maybe explicit: 1 to listen to", need=True, panel=True))]
    monkeypatch.setattr(rt, "notes", lambda *a, **k: notes)
    rows = by_id(activity.rows(m, rt))
    need = rows[f"import:{UID_A}"]
    assert (need["group"], need["line"], need["detail"]["panel"]) == (
        "need",
        "02 Loud Song: may be explicit",
        "explicit",
    )
    assert rows[f"import:{UID_B}"]["group"] == "done"

    # dismissed (sent without the flagged songs), the review of those songs still needs the owner, on the same row
    report(
        UID_A, tmp_path / "Album", verdict="REVIEW", reasons=["02 Loud Song: may be explicit"], dismissed=time.time()
    )
    need = by_id(activity.rows(m, rt))[f"import:{UID_A}"]
    assert (need["group"], need["line"], need["source"]["id"]) == ("need", notes[0][1].line, "explicit")
    assert activity.counts([need]) == {"need": 1, "running": 0}

    notes[:] = [("explicit", ActivityNote(UID_A, "Scanning 1 flagged song", busy=True, panel=True))]
    assert by_id(activity.rows(m, rt))[f"import:{UID_A}"]["group"] == "running"


def test_a_plan_about_an_imports_folder_joins_its_row(world, tmp_path):
    m, rt = world
    folder = tmp_path / "Album"
    report(UID_A, folder, when=time.time() - 60)
    plan(rt, title="Scan 2 flagged songs", folder=str(folder))
    (row,) = activity.rows(m, rt)
    assert (row["id"], row["group"], row["line"]) == (f"import:{UID_A}", "need", "Example: Scan 2 flagged songs")
    assert [a["id"] for a in row["actions"]] == ["go", "skip"]
    assert row["detail"]["plans"][0]["title"] == "Scan 2 flagged songs"

    other = tmp_path / "Never imported"
    plan(rt, pid=P2, title="Scan another", folder=str(other))
    assert {r["id"] for r in activity.rows(m, rt)} == {f"import:{UID_A}", f"plan:example:{P2}"}


def test_a_plan_that_sent_several_albums_leaves_a_row_for_each_import(world, tmp_path):
    m, rt = world
    a = held(m, "send", "Send A", {"folder": str(tmp_path / "A"), "auto": True}, device=True, state="done")
    b = held(m, "send", "Send B", {"folder": str(tmp_path / "B"), "auto": True}, device=True, state="done")
    report(a.uid, tmp_path / "A", album="A")
    report(b.uid, tmp_path / "B", album="B")
    plan(rt, state="done", jobs_=[rec(a), rec(b)])
    rows = by_id(activity.rows(m, rt))
    assert set(rows) == {f"plan:example:{P1}", f"import:{a.uid}", f"import:{b.uid}"}
    assert rows[f"import:{a.uid}"]["links"]["plan"] == {"plugin": "example", "id": P1}
    assert rows[f"import:{a.uid}"]["plugin"] == "example"


def test_jobs_nobody_else_shows_have_rows_and_a_preview_opens_its_review(world):
    m, rt = world
    held(m, "refresh", "Read the iPod's library", {}, device=True, state="running", log=["12:00:00 reading songs"])
    pre = held(m, "preview", "Check Album", {"folder": "x"}, state="done")
    pre.verdict = "READY"
    rows = activity.rows(m, rt)
    assert [r["group"] for r in rows] == ["running", "done"]
    assert rows[0]["line"] == "Reading songs" and rows[0]["source"]["name"] == "Pomona"
    assert [a["id"] for a in rows[1]["actions"]] == ["review"]
    assert activity.summary(m, rt) == {"need": 0, "running": 1}


def test_new_albums_wait_in_ready_to_send_and_the_badge_never_counts_them(world):
    incoming = {
        "albums": [
            {"path": "C:/in/New One", "name": "New One", "songs": 9, "album": "New One", "album_artist": "X"},
            {"path": "C:/in/Have", "name": "Have", "songs": 3, "on_ipod": True},
            {"path": "C:/in/Going", "name": "Going", "songs": 3, "sending": "running"},
        ],
        "zips": [{"path": "C:/in/a.zip", "name": "a.zip", "songs": 20, "albums": 2}],
    }
    rows = new_rows._new_rows(incoming)
    assert [(r["group"], r["title"], r["line"]) for r in rows] == [
        ("ready", "New One", "9 songs in the incoming folder"),
        ("ready", "a.zip", "20 songs in 2 albums, not extracted yet"),
    ]
    assert rows[0]["cover"] == f"/api/plugin/auto_import/art/{new_rows.new_key('C:/in/New One')}"
    assert "C:/in" not in rows[0]["id"]
    assert [a["id"] for a in rows[0]["actions"]] == ["import"] and rows[1]["actions"][0]["id"] == "unzip"
    assert rows[0]["actions"][0]["label"] == "Import" and rows[1]["actions"][0]["label"] == "Extract and import"
    assert activity.counts(rows) == {"need": 0, "running": 0}


def test_what_needs_the_owner_is_counted_from_every_source_and_survives_a_restart(world, tmp_path):
    m, rt = world
    report(UID_A, tmp_path / "Stopped", verdict="REVIEW", reasons=["needs a look"])
    report(UID_B, tmp_path / "Broke", verdict=None, state="failed", error="SendError: the iPod went away")
    plan(rt)
    held(m, "refresh", "Read", {}, device=True, state="running")
    assert activity.summary(m, rt) == {"need": 3, "running": 1}
    m2 = jobs.Manager()  # Pomona started again: no job of the last run held
    rows = activity.rows(m2, Runtime(m2))
    assert sorted(r["id"] for r in rows if r["group"] == "need") == sorted(
        [f"plan:example:{P1}", f"import:{UID_A}", f"import:{UID_B}"]
    )
    broke = next(r for r in rows if r["id"] == f"import:{UID_B}")
    assert [a["id"] for a in broke["actions"]] == ["retry", "dismiss"]


def test_need_first_then_running_ready_and_done_each_newest_first(world, tmp_path, monkeypatch):
    m, rt = world
    now = time.time()
    report("20261213_090000_000001", tmp_path / "old", when=now - 100)
    report("20261213_090000_000002", tmp_path / "new", when=now - 10)
    report("20261213_090000_000003", tmp_path / "rv", verdict="REVIEW", reasons=["x"], when=now - 200)
    held(m, "refresh", "Read", {}, device=True, state="queued")
    held(m, "refresh", "Read now", {}, device=True, state="running")
    monkeypatch.setattr(
        new_routes, "incoming", lambda host, body=None: {"albums": [{"path": "p", "name": "p", "songs": 1}]}
    )
    rows = activity.rows(m, rt, True)
    assert [r["group"] for r in rows] == ["need", "running", "running", "ready", "done", "done"]
    assert [r["state"] for r in rows[1:3]] == ["running", "queued"]
    assert rows[4]["links"]["folder"].endswith("new")


def test_runtime_notes_ask_own_plugins_and_keep_only_good_ones(world, monkeypatch):
    _m, rt = world
    asked = []

    def notes(self, host):
        asked.append(1)
        return [ActivityNote(UID_A, "x" * 500, need=True), ActivityNote(UID_A, "again"), ActivityNote("nope"), "no"]

    monkeypatch.setattr(Example, "activity", notes)
    got = [(pid, n) for pid, n in rt.notes(0) if pid == "example"]
    assert [(n.uid, n.need, len(n.line)) for _, n in got] == [(UID_A, True, 300)]
    rt.notes(60)
    assert len(asked) == 1  # the status poll reads what the watcher's look asked last


def test_only_pomonas_own_plugins_may_say_things_about_imports():
    class Outside(Plugin):
        id, name, description = "outside", "Outside", "Says things about imports"

        def activity(self, host):
            return []

    with pytest.raises(ValueError, match="activity hook"):
        REGISTRY.register(Outside(), source="C:/plugins/outside")
    assert "outside" not in {p.id for p in REGISTRY.plugins()}


def test_an_album_a_plugin_keeps_off_the_ipod_isnt_ready_to_send(world):
    """14 Dec 2026: 311 albums were ready to import, most of them weekly chart packs kept in the incoming folder for
    remixes (the owner: leave chart packs out)."""
    albums = [
        {"path": "C:/new/Fever", "name": "Fever", "songs": 23},
        {"path": "C:/new/Chart", "name": "Chart", "songs": 100, "kept_off": "a chart pack"},
    ]
    assert [r["title"] for r in new_rows._new_rows({"albums": albums}) if r["group"] == "ready"] == ["Fever"]


def test_runtime_asks_own_plugins_what_isnt_for_the_ipod_and_keeps_only_good_answers(world, monkeypatch, tmp_path):
    _m, rt = world
    a, b = tmp_path / "Billboard Hot 100 (13-December-2026)", tmp_path / "Fever"

    def keeps_off(self, host, folders):
        return {str(a): "a chart pack", str(tmp_path / "Not asked"): "x", str(b): 3}

    monkeypatch.setattr(Example, "keeps_off", keeps_off)
    import os

    assert rt.kept_off([a, b]) == {os.path.normcase(str(a)): "a chart pack"}

    def broken(self, host, folders):
        raise RuntimeError("boom")

    monkeypatch.setattr(Example, "keeps_off", broken)
    assert rt.kept_off([a, b]) == {}  # the plugin's problem, never Ready to import's


def test_only_pomonas_own_plugins_may_keep_albums_off_the_ipod():
    class Outside(Plugin):
        id, name, description = "outside", "Outside", "Hides albums"

        def keeps_off(self, host, folders):
            return {}

    with pytest.raises(ValueError, match="keeps_off hook"):
        REGISTRY.register(Outside(), source="C:/plugins/outside")


def test_the_api_serves_activity_and_the_status_poll_carries_its_badge(api, tmp_path):
    app, _port, req = api
    report(UID_A, tmp_path / "Stopped", verdict="REVIEW", reasons=["needs a look"])
    s, _h, body = req(f"/api/activity?t={app.token}")
    rows = json.loads(body)
    assert s == 200 and [r["id"] for r in rows if r["group"] == "need"] == [f"import:{UID_A}"]
    st = app.status()
    assert st["activity"]["need"] == 1 and "attention" not in st


def test_a_new_albums_cover_is_found_by_its_key_never_a_path(monkeypatch, tmp_path):
    from conftest import jpeg

    app = server.App(fake=True, watch=False)
    folder = tmp_path / "in" / "Fever XXV"
    folder.mkdir(parents=True)
    (folder / "cover.jpg").write_bytes(jpeg())
    monkeypatch.setattr(
        new_routes, "incoming", lambda host, body=None: {"albums": [{"path": str(folder), "name": folder.name}]}
    )
    host = app.plugins.host(REGISTRY.get("auto_import"), owner=True)
    got = new_routes.art(host, {"parts": [new_rows.new_key(folder)], "s": "60"})
    assert isinstance(got, Path) and host.state_dir in got.parents  # served from the plugin's own folder
    assert new_routes.art(host, {"parts": ["0" * 16]}) is None


@pytest.mark.parametrize(
    ("name", "artist", "album", "said"),
    [
        ("Mira Vale - Night Train", "Mira Vale", "Night Train", "Mira Vale"),
        ("Komiku - Poupi's Incredible Adventures (2018)", "Komiku", "Poupi\u2019s Incredible Adventures!", "Komiku"),
        (
            "JADE \u2013 THAT\u2019S SHOWBIZ BABY! THE ENCORE  (2025) 320kbps",
            "JADE",
            "THAT'S SHOWBIZ BABY! THE ENCORE",
            "JADE",
        ),
        (
            "Lana Del Rey - Norman Rockwell (2026)",
            "dArtagnan",
            "Helden X Hymnen",
            "dArtagnan · Lana Del Rey - Norman Rockwell (2026)",
        ),
        ("_003", "Destiny's Child", "Destiny Fulfilled", "Destiny's Child · _003"),
    ],
)
def test_a_ready_albums_second_line_shows_its_folder_only_when_it_says_more(name, artist, album, said):
    """14 Dec 2026: the folder's name repeated the artist whenever it carried a year or a download's notes."""
    assert new_rows._new_sub({"name": name, "album_artist": artist, "album": album}) == said
