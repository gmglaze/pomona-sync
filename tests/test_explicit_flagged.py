"""Explicit content in Cleanup, on its own (3 Dec 2026): the songs an import flagged as maybe explicit and left in its
folder unscanned become a plan in the plugin's Cleanup tab, one per import, to scan just those songs; with the
plugin's hands-off on the scan starts as soon as the plan is found. imports.flagged finds them: from an import stopped
for review (its review), and from one sent but kept in its folder by filing (its checks and tag report). Offline,
with the fake worker and a stubbed lyrics screen."""

import time
from pathlib import Path

import pytest

from helpers_explicit import install_fake_worker
from pomona import cleanup, config, imports, jobs, server
from pomona.plugins.explicit_content import ExplicitContent
from pomona.plugins.explicit_content.explicit import service
from test_explicit_review import _send, incoming, rec_for  # noqa: F401 - incoming is a fixture

LOUD = "02 Loud Song.mp3"


def _app():
    return server.App(fake=True, watch=False)


def _plans(app):
    return list(app.plugins.store("explicit").all())


def test_the_plugin_lives_in_cleanup_and_looks_for_flagged_songs():
    assert ExplicitContent.place == "cleanup" and ExplicitContent.watch_every >= 5
    assert ExplicitContent.cleanup_tools[0].replaces == ("flags",)


def test_a_send_kept_in_its_folder_names_its_flagged_songs_and_their_reasons(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    j = _send(incoming)
    assert j.verdict == "PASS" and incoming.is_dir()  # sent, and kept in new: its flagged song isn't settled
    [got] = imports.flagged(jobs.Manager())
    assert got["uid"] == j.uid and got["folder"] == str(incoming) and got["files"] == [LOUD]
    assert got["album"] == "Album One" and any("Loud Song" in r for r in got["reasons"])
    assert got["review"] is False  # sent: nothing to send, its folder waits to be filed


def test_an_import_stopped_for_review_names_its_flagged_songs_from_its_review(incoming, sim_ipod):  # noqa: F811
    j = _send(incoming, auto=True)
    assert j.verdict == "REVIEW"
    [got] = imports.flagged(jobs.Manager())
    assert got["uid"] == j.uid and got["files"] == [LOUD] and any("Loud Song" in r for r in got["reasons"])


def test_a_dismissed_import_a_folder_gone_and_a_later_import_of_the_folder_count_as_settled(incoming, sim_ipod):  # noqa: F811
    first = _send(incoming, auto=True)
    m = jobs.Manager()
    assert [x["uid"] for x in imports.flagged(m)] == [first.uid]
    assert imports.dismiss(m, first.uid)
    assert imports.flagged(m) == []  # dismissed
    second = _send(incoming, auto=True)
    assert [x["uid"] for x in imports.flagged(m)] == [second.uid]  # the latest import of the folder counts
    incoming.rename(incoming.with_name("Moved Away"))
    assert imports.flagged(m) == []  # its folder is gone


def test_a_flagged_song_not_scanned_becomes_one_plan_that_waits_for_go(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    app = _app()
    assert app.plugins.look("explicit") == 1
    [plan] = _plans(app)
    assert plan.state == "waiting" and plan.kind == "scan" and plan.origin == "found"
    assert plan.params == {"folder": str(incoming), "files": [LOUD]}
    assert plan.title.startswith("Scan 1 flagged song of ") and plan.title.endswith("Album One")
    assert "Loud Song" in plan.summary and app.jobs.list_jobs() == []
    assert app.plugins.look("explicit") == 0  # the same songs are never proposed twice
    [st] = [p for p in app.plugins.status() if p["id"] == "explicit"]
    assert st["waiting"] == 1 and st["place"] == "cleanup"
    tool = cleanup.view(server._cleanup_context(app))[0]
    assert tool["id"] == "explicit" and tool["plugin"] == "explicit"
    assert tool["badge"] == 1  # the plan waiting for Go, in the tab's badge (no word to listen to, no song to flag)


def test_with_hands_off_the_scan_starts_on_its_own_and_its_results_wait_in_the_queue(
    incoming,  # noqa: F811
    sim_ipod,
    tmp_path,
    monkeypatch,
):
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    config.save_settings({"plugins": {"explicit": {"enabled": True, "hands_off": True}}})
    app = _app()
    assert app.plugins.look("explicit") == 1
    [plan] = _plans(app)
    assert plan.state == "approved" and plan.by == "hands-off"
    job = app.jobs.get_job(plan.jobs[0]["id"])
    end = time.time() + 30
    while job.state in jobs.ACTIVE and time.time() < end:
        time.sleep(0.05)
    assert job.kind == "explicit.scan" and job.state == "done", job.log[-5:]
    assert job.params["files"] == [LOUD]
    status = service.songs(incoming, [LOUD])["songs"][0]["status"]
    assert status != "not_scanned"  # scanned: what the scan found is in the listening queue
    assert app.plugins.look("explicit") == 0  # and nothing more to propose


def test_no_plan_while_the_audio_scan_is_off_or_not_set_up(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch, on=False)
    _send(incoming, auto=True)
    app = _app()
    assert app.plugins.look("explicit") == 0  # off: a scan would check Apple's flag and the lyrics again only
    config.save_settings({"explicit_scan": True, "explicit_worker": str(tmp_path / "nowhere.py")})
    assert app.plugins.look("explicit") == 0  # on, but no worker


def test_a_song_scanned_already_or_being_scanned_is_not_proposed(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    rec_for(incoming / LOUD, "clean")
    assert _app().plugins.look("explicit") == 0


def test_with_the_plugin_off_nothing_looks(incoming, sim_ipod, tmp_path, monkeypatch):  # noqa: F811
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming)
    config.save_settings({"plugins": {"explicit": {"enabled": False}}})
    app = _app()
    with pytest.raises(ValueError):
        app.plugins.look("explicit")
    assert all(p["id"] != "explicit" for p in app.plugins.status())


def test_the_settings_group_has_the_switch_that_starts_scans_on_their_own():
    ui = Path(__file__).resolve().parent.parent / "pomona" / "plugins" / "explicit_content" / "ui"
    js = (ui / "explicit.js").read_text(encoding="utf-8")
    assert 'id="xp-auto"' in js and "Scan flagged songs on their own" in js
    assert "setSave({plugins: {explicit: {hands_off: e.target.checked}}})" in js
    assert "Songs an import flags as maybe explicit show up here to scan." in js


# ---- the album tiles: GET /api/plugin/explicit/flagged and an import's cover (3 Dec 2026) ----------------------------
def _cover_in(folder):
    from mutagen.id3 import APIC, ID3

    from conftest import jpeg

    for f in folder.glob("*.mp3"):
        t = ID3(str(f))
        t.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=jpeg()))
        t.save(str(f))


def test_an_imports_folder_cover_is_its_first_songs_front_cover_else_an_image_in_the_folder(incoming, sim_ipod):  # noqa: F811
    j = _send(incoming, auto=True)
    m = jobs.Manager()
    assert imports.folder_of(m, j.uid) == str(incoming) and imports.folder_of(m, "20990101_000000_abcdef") is None
    for f in incoming.glob("*.mp3"):  # no cover in the tags
        from mutagen.id3 import ID3

        t = ID3(str(f))
        t.delall("APIC")
        t.save(str(f))
    assert imports.cover(incoming) is None
    (incoming / "scan.png").write_bytes(b"\x89PNG small")
    (incoming / "Cover.jpg").write_bytes(b"\xff\xd8 the cover")
    assert imports.cover(incoming)[0] == b"\xff\xd8 the cover"  # cover, folder or front first
    _cover_in(incoming)
    data, _when = imports.cover(incoming)
    assert data.startswith(b"\xff\xd8") and data != b"\xff\xd8 the cover"  # the songs' own cover comes first


def test_the_cover_route_serves_an_imports_cover_by_its_uid_and_nothing_else(incoming, sim_ipod, api):  # noqa: F811
    app, _port, req = api
    _cover_in(incoming)
    j = _send(incoming, auto=True)
    code, headers, _ = req(f"/api/imports/{j.uid}/art?s=64", headers={"X-Token": app.token})
    assert code == 200 and headers["Content-Type"] == "image/jpeg"
    [kept] = (config.CACHE / "import_art").glob("*_64.jpg")  # made small once, kept under a name from its folder
    assert j.uid not in kept.name
    assert req(f"/api/imports/{j.uid}/art")[0] == 403  # the token, as for every route
    for bad in ("20990101_000000_abcdef", "../../etc", "x" * 30):
        assert req(f"/api/imports/{bad}/art", headers={"X-Token": app.token})[0] == 404


def test_the_tab_gets_each_flagged_album_with_its_songs_where_they_stand_and_what_the_scan_heard(
    incoming,  # noqa: F811
    sim_ipod,
    tmp_path,
    monkeypatch,
    api,
):
    import json

    from test_explicit_review import cand

    app, _port, req = api
    install_fake_worker(tmp_path, monkeypatch)
    j = _send(incoming, auto=True)

    def got():
        code, _h, text = req("/api/plugin/explicit/flagged", headers={"X-Token": app.token})
        assert code == 200
        return json.loads(text)

    d = got()
    assert d["ready"] is True and d["hands_off"] is False and d["other"] == []
    [a] = d["albums"]
    assert a["uid"] == j.uid and a["folder"] == str(incoming) and a["album"] == "Album One" and a["plan"] is None
    [s] = a["songs"]
    assert (s["file"], s["n"], s["title"], s["status"], s["scanned"], s["words"], s["p"]) == (
        LOUD,
        2,
        "Loud Song",
        "not_scanned",
        False,
        0,
        None,
    )
    assert "lyrics" in s["why"] and "may be explicit" not in s["why"]  # the reason, without the song's name
    assert app.plugins.look("explicit") == 1
    plan = got()["albums"][0]["plan"]
    assert plan["state"] == "waiting" and plan["id"]  # Scan and Skip on the tile are its Go and Skip
    c1, c2 = cand("c1"), cand("c2")
    c1["evidence"]["p_max"], c2["evidence"]["p_max"], c2["masked"] = 0.62, 0.931, "f***"  # where a scan keeps it
    c2["evidence"]["reads_agreeing"], c2["evidence"]["reads_run"] = 5, 5
    rec_for(incoming / LOUD, "review", cands=[c1, c2])
    [s] = got()["albums"][0]["songs"]
    assert (s["status"], s["scanned"], s["words"], s["masked"]) == ("listen", True, 2, ["s***", "f***"])
    assert (s["p"], s["reads"]) == (0.93, [5, 5])  # the surest word's probability and how many reads heard it
    c3 = cand("c3")
    c3["status"], c3["masked"], c3["evidence"]["p_max"] = "dropped", "b****", 0.988  # a misread the scan threw out
    c4 = cand("c4")
    c4["status"], c4["evidence"]["p_max"] = "expected-unlocated", 0.99  # in the lyrics, never placed in the audio
    rec_for(incoming / LOUD, "review", cands=[c1, c3, c4])
    [s] = got()["albums"][0]["songs"]
    assert (s["words"], s["masked"], s["p"], s["reads"]) == (1, ["s***"], 0.62, [2, 6])  # only what the scan kept
    assert s["sha"] and s["pending"] >= 1  # its record: Listen goes to it in the queue
    assert imports.dismiss(app.jobs, j.uid)  # the album no longer waits: its plan stays in sight, plainly
    d = got()
    assert d["albums"] == [] and [p["id"] for p in d["other"]] == [plan["id"]]


def test_review_goes_to_the_album_tile_first_then_a_fresh_check_and_the_sheet():
    """3 Dec 2026: History's Review opened the send sheet, with its own copy of the flagged songs, while the work on
    them is in the album's tile. Now Review (and the toast of an import that stopped for review) goes to the tile
    while a flagged song waits; once they are settled the tile and Review check the folder again (it has clean
    versions now, and the check takes Apple's titles) and open the sheet on that check. The sheet's part is one line
    with Open in Activity. 14 Dec 2026: the tile is the panel of the album's row in Activity, whose cover comes from
    the folder when the album isn't on the iPod yet."""
    root = Path(__file__).resolve().parent.parent / "pomona"
    app_js = (root / "ui" / "app.js").read_text(encoding="utf-8")
    own = root / "plugins" / "explicit_content" / "ui"
    fx, xp = (own / "flagged.js").read_text(encoding="utf-8"), (own / "explicit.js").read_text(encoding="utf-8")
    assert "async function openReview(review, uid) {" in app_js and "if (await b.route(review, uid)) return;" in app_js
    act = (root / "ui" / "activity.js").read_text(encoding="utf-8")
    assert "if (d.review) openReview(d.review, a.uid);" in act  # the row's Review
    # the toast of an import that stopped for review opens its row in Activity (decided 13 Dec 2026)
    assert (
        "const row = () => openActivity({import: j.uid});" in act
        and '|| "have a look"}. Click to see it.`, "warn", row);' in act
    )
    assert (
        "openSheet(d.review)" not in app_js + act and "r.review && openSheet(" not in app_js + act
    )  # through openReview
    assert '"cover": f"/api/imports/{e[\'uid\']}/art"' in (root / "activity.py").read_text(encoding="utf-8")
    route = fx[fx.index("async function fxRoute(") :]
    assert "!FX_DONE.has(x.status))) { XP.data = null; xfOpen(uid, r.folder); return true; }" in route
    assert "await xfCheck(r.folder, r.files);" in route
    assert 'api("preview", {folder, ...(files && files.length ? {files} : {})})' in xp  # a check, never a send
    assert 'data-xf="send" data-uid="${esc(a.uid)}"' in xp and "Review and send</button>" in xp
    assert 'else if (what === "send") { await xfCheck(' in xp
    assert "function xfOpen(uid, folder) { openActivity({import: uid || null, folder: folder || null}); }" in xp
    assert "Stopped for review: sent when you say so" in xp and "Sent: its folder is filed once these are settled" in xp


def test_the_tab_says_which_albums_wait_for_a_send(incoming, sim_ipod, tmp_path, monkeypatch, api):  # noqa: F811
    import json

    app, _port, req = api
    install_fake_worker(tmp_path, monkeypatch)
    _send(incoming, auto=True)
    [imp] = imports.flagged(app.jobs)
    assert imp["review"] is True  # stopped for review: waits for the owner to send it
    code, _h, text = req("/api/plugin/explicit/flagged", headers={"X-Token": app.token})
    assert code == 200 and json.loads(text)["albums"][0]["review"] is True


def test_the_tab_draws_album_tiles_where_the_cleanup_view_puts_its_plans():
    ui = Path(__file__).resolve().parent.parent / "pomona"
    js = (ui / "plugins" / "explicit_content" / "ui" / "explicit.js").read_text(encoding="utf-8")
    pl = (ui / "ui" / "plugins.js").read_text(encoding="utf-8")
    assert 'cleanupUI("explicit", {icon: "ear", render: renderExplicit, plans: xfPlans});' in js
    assert 'if (mod && typeof mod.plans === "function") return mod.plans(el, force);' in pl
    assert "/api/imports/${encodeURIComponent(a.uid)}/art?s=160" in js  # the album's cover
    assert "% sure</b>" in js and 'data-xf="listen" data-sha=' in js and ".xp-track[data-sha=" in js
    assert 'api("plugin_job", {kind: "explicit.scan", folder: a.folder, files})' in js
    assert 's.status === "failed" && s.note ? `<small class="red">${esc(xpSentence(s.note))}</small>`' in js  # why
    assert "heard in ${s.reads[0]} of ${s.reads[1]} reads" in js
