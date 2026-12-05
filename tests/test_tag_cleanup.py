"""Tag cleanup, one of Pomona's own plugins (4 Dec 2026): a title a new import leaves with an underscore Pomona can't
settle on its own (Apple's titles and contractions it settles itself) is listed in the plugin's Cleanup tab with
what it could be, the likeliest first; a pick changes the file (its old tags kept), Keep as is stops asking. Offline:
the catalogue and the lyrics screen are off, the iPod is the simulated one."""

import json
from pathlib import Path

import pytest
from mutagen.id3 import ID3

from pomona import config, jobs
from pomona.core.albumpolicy import AlbumPolicy
from pomona.plugins import registry
from pomona.plugins.tag_cleanup import TagCleanup, found, titles
from pomona.plugins.tag_cleanup import fix as fixjob
from sim import album_folder
from test_explicit_review import _post, roots

ROOT = Path(__file__).resolve().parent.parent


# ---- the rule: what is left, and what it could be ----------------------------------------------------------------


@pytest.mark.parametrize(
    "title, first",
    [
        ("Title_ Subtitle", "Title: Subtitle"),
        ("Why_ Because", "Why? Because"),
        ("What Now_", "What Now?"),
        ("Party Time_", "Party Time!"),
        ("AC_DC Medley", "AC/DC Medley"),
        ("Song A _ Song B", "Song A / Song B"),
        ("Rock_n Roll", "Rock'n Roll"),
    ],
)
def test_the_likeliest_choice_comes_first(title, first):
    got = titles.choices(title)
    assert got[0] == first and title not in got and len(got) == len(set(got)) <= titles.MAX_CHOICES
    assert all("_" not in c for c in got)


def test_only_a_title_with_an_underscore_is_left():
    assert titles.leftover("Title_ Subtitle") and not titles.leftover("We'll Be Ok") and not titles.leftover(None)


def _album(tracks, apple=None, policy=None):
    return {
        "folder": Path("x"),
        "album_artist": "Example Artist",
        "tracks": [
            {"file": f"{n:02d} {t}.mp3", "n": n, "title": t, "artist": "", "duration": 1.0, "has_cover": True}
            for n, t in tracks
        ],
        "policy": policy or AlbumPolicy(),
        "catalog": None,
        "per_track": False,
        "titles": apple or {},
        "explicit": [],
        "flags": [],
        "rules": {},
        "cache_dir": Path("x"),
        "log": print,
    }


def test_the_album_check_lists_what_apple_and_the_contraction_rule_left():
    got = titles.findings(_album([(1, "We'll Be Ok"), (2, "Title_ Subtitle"), (3, "Cafe_")], apple={3: "Cafe!"}))
    assert got["extra"] == {"leftovers": [{"n": 2, "file": "02 Title_ Subtitle.mp3", "title": "Title_ Subtitle"}]}
    [note] = got["notes"]
    assert note.startswith("Tag cleanup: 1 title keeps an underscore") and "02 Title_ Subtitle" in note
    assert "flags" not in got and "mark" not in got  # a note only: an import never stops for it


def test_an_album_a_plugin_owns_or_whose_titles_are_kept_is_left_alone():
    tracks = [(1, "Song A _ Song B")]
    assert titles.findings(_album(tracks, policy=AlbumPolicy(owner="someplugin"))) is None  # its own " / " rule
    assert titles.findings(_album(tracks, policy=AlbumPolicy(keep_titles=True))) is None
    assert titles.findings(_album([(1, "Fine Title")])) is None


# ---- an import, the tab, a pick ------------------------------------------------------------------------------------


def _switch_on():
    s = json.loads(config.SETTINGS.read_text(encoding="utf-8")) if config.SETTINGS.exists() else {}
    s.setdefault("plugins", {})["tags"] = {"enabled": True}
    config.SETTINGS.write_text(json.dumps(s), encoding="utf-8")


@pytest.fixture
def sent(tmp_path, sim_ipod):
    """An album of three songs sent with the plugin on: one title the rule settles, one it leaves, one fine."""
    _switch_on()
    roots(tmp_path, catalog={"enabled": False}, lyrics_check={"enabled": False})
    folder = album_folder(tmp_path / "Music" / "new" / "Album One", ["We_ll Be Ok", "Title_ Subtitle", "Plain"])
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(folder)}))
    assert j.state == "done", j.log[-5:]
    return folder, j


def test_an_import_with_the_plugin_on_keeps_its_findings_and_a_note(sent):
    folder, j = sent
    checks = j.result["checks"]
    assert checks["extra"]["tags"]["leftovers"] == [
        {"n": 2, "file": "02 Title_ Subtitle.mp3", "title": "Title_ Subtitle"}
    ]
    assert any(n.startswith("Tag cleanup: 1 title keeps an underscore") for n in checks["notes"])
    [a] = found.albums()
    assert (a["uid"], a["folder"], a["album"], a["sent"]) == (j.uid, str(folder), "Album One", True)
    [s] = a["songs"]
    assert (s["n"], s["file"], s["title"], s["choices"][0]) == (
        2,
        "02 Title_ Subtitle.mp3",
        "Title_ Subtitle",
        "Title: Subtitle",
    )
    assert found.count() == 1


def test_a_pick_changes_only_the_title_and_keeps_the_old_tags(sent):
    folder, j = sent
    f = folder / "02 Title_ Subtitle.mp3"
    before = {k: repr(v) for k, v in ID3(str(f)).items() if not k.startswith("TIT2")}
    job = jobs.Job("tags.fix", "Fix", {"uid": j.uid, "n": 2, "title": "Title: Subtitle"}, device=False)
    out = fixjob.run(None, job)
    assert out == {
        "file": f.name,
        "was": "Title_ Subtitle",
        "title": "Title: Subtitle",
        "folder": str(folder),
        "sent": True,
    }
    after = ID3(str(f))
    assert str(after["TIT2"].text[0]) == "Title: Subtitle"
    assert {k: repr(v) for k, v in after.items() if not k.startswith("TIT2")} == before
    assert any(jobs.tag_backup_dir(job).rglob("*.tagbak"))  # restore-tags can put it back
    assert found.albums() == [] and found.count() == 0  # fixed: off the list
    with pytest.raises(ValueError, match="no longer waits"):
        fixjob.run(None, jobs.Job("tags.fix", "Fix", {"uid": j.uid, "n": 2, "title": "Again"}, device=False))


def test_keep_as_is_stops_asking_until_the_title_changes(sent):
    [a] = found.albums()
    found.keep(a["folder"], 2, "Title_ Subtitle")
    assert found.albums() == []


@pytest.mark.parametrize("title", ["", "   ", "two\nlines", "x" * 251, 5, None])
def test_a_title_it_cannot_use_is_refused(title):
    with pytest.raises(ValueError, match="1 to 250 characters"):
        fixjob.check_title(title)


def test_the_routes_list_fix_and_keep_by_import_and_number_only(sent, api, monkeypatch):
    folder, j = sent
    app, _port, req = api
    queued = []
    monkeypatch.setattr(app.jobs, "submit", lambda job: queued.append(job) or job)
    code, _h, text = req("/api/plugin/tags/list", headers={"X-Token": app.token})
    assert code == 200 and json.loads(text)["albums"][0]["songs"][0]["n"] == 2
    code, view = _post(req, app, "/api/plugin/tags/fix", {"uid": j.uid, "n": 2, "title": "Title: Subtitle"})
    assert code == 200 and view["kind"] == "tags.fix"
    [q] = queued
    assert (
        q.params == {"uid": j.uid, "n": 2, "title": "Title: Subtitle"} and q.title == "Fix the title of Title_ Subtitle"
    )
    for body in (
        {"uid": j.uid, "n": 9, "title": "X"},  # no such song waiting
        {"uid": "../../x", "n": 2, "title": "X"},
        {"uid": j.uid, "n": "2", "title": "X"},
        {"uid": j.uid, "n": 2, "title": "bad\x00title"},
        {"folder": str(folder), "file": "02 Title_ Subtitle.mp3", "title": "X"},  # a path is never taken
    ):
        code, got = _post(req, app, "/api/plugin/tags/fix", body)
        assert code == 400, body
    assert len(queued) == 1
    code, got = _post(req, app, "/api/plugin/tags/keep", {"uid": j.uid, "n": 2})
    assert code == 200 and got == {"ok": True} and found.albums() == []


# ---- the plugin --------------------------------------------------------------------------------------------------


def test_it_lives_in_cleanup_and_starts_on_where_albums_were_imported(tmp_path):
    p = TagCleanup()
    assert p.place == "cleanup" and [t.id for t in p.cleanup_tools] == ["tags"] and p.part_of_pomona
    assert p.starts_on() == ""
    config.REPORTS.mkdir(parents=True, exist_ok=True)
    (config.REPORTS / "send_20261101_101500_a1b2c3.json").write_text("{}", encoding="utf-8")
    assert p.starts_on() == "it has imported albums before"
    assert "Tag cleanup starts switched on: it has imported albums before" in registry.first_start()


def test_the_tab_is_its_own_script_with_no_inline_handlers():
    own = ROOT / "pomona" / "plugins" / "tag_cleanup" / "ui"
    js = (own / "tags.js").read_text(encoding="utf-8")
    assert 'cleanupUI("tags", {icon: "tag", render: renderTags});' in js
    assert 'api("plugin/tags/fix", {uid, n, title})' in js and 'api("plugin/tags/keep", {uid, n})' in js
    assert 'api("preview", {folder})' in js and "Update the iPod" in js  # a check, then the send sheet
    assert 'jobFinished(["tags.fix"]' in js and "onclick=" not in js.replace(".onclick =", "")
    assert TagCleanup.ui_scripts == ("ui/tags.js",) and TagCleanup.ui_styles == ("ui/tags.css",)
