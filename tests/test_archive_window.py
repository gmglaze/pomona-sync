"""The archive in the window (pomona/ui/app.js viewScope, the Archive plugin's ui/archive.js and archive.css): the
core's extension point is generic and documented, the plugin fills it, with the plugin off the views are what they were,
and the Albums grid draws only the tiles on screen yet lists, filters, sorts and opens as before.

The first tests read the files. The rest drive the real window in Chrome through Playwright against the real local API
(fake iPod, a made-up archive folder); they are skipped where Playwright or Chrome isn't installed."""

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from conftest import jpeg, make_track
from pomona import config
from pomona.devices import store
from pomona.plugins import REGISTRY
from pomona.plugins.archive import index, worker
from sim.media import song_frames

pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]

UI = Path(__file__).resolve().parent.parent / "pomona" / "ui"
PLUGIN_UI = Path(__file__).resolve().parent.parent / "pomona" / "plugins" / "archive" / "ui"


def _js() -> str:
    return (UI / "app.js").read_text(encoding="utf-8")


# ---- the files -----------------------------------------------------------------------------------------------------
def test_the_extension_point_is_generic_and_documented_in_app_js():
    js = _js()
    assert "function viewScope(id, v)" in js and "scopes: new Map()" in js
    doc = js[: js.index("const PLUGIN_UI = {")]
    for word in (
        "viewScope(id,",
        "shown()",
        "items(",
        "tile(album)",
        "row(song)",
        "data-xact",
        "find(id)",
        "open(album)",
        "note()",
    ):
        assert word in doc, word
    core = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
    assert "archive" not in core.lower().replace("archive: '<svg", "")  # the core never names the archive


def test_each_theme_has_an_archive_colour_and_the_blue_accent_theme_a_different_one():
    css = (UI / "app.css").read_text(encoding="utf-8")
    blocks = re.findall(r'(?::root,)?\[data-theme="(\w+)"\]\{(.*?)\n\}', css, re.S)
    colours = {name: re.search(r"--archive:(#[0-9A-Fa-f]{6})", body).group(1) for name, body in blocks}
    assert set(colours) == {"midnight", "graphite", "daylight", "aurora", "forest"}
    accent = {name: re.search(r"--accent:(#[0-9A-Fa-f]{6})", body).group(1) for name, body in blocks}
    blue_accent = [n for n, a in accent.items() if int(a[5:7], 16) > max(int(a[1:3], 16), int(a[3:5], 16)) + 60]
    assert blue_accent == ["graphite"]
    assert all(colours["graphite"] != c for n, c in colours.items() if n != "graphite")  # not a blue like the others'
    assert not (blue_accent and colours["graphite"].lower() == accent["graphite"].lower())


def test_the_button_is_muted_until_hover_or_focus_and_greyed_when_the_archive_is_out_of_reach():
    css = (PLUGIN_UI / "archive.css").read_text(encoding="utf-8")
    assert re.search(r"\.xbtn\{[^}]*opacity:\.7", css)
    assert re.search(r"\.xbtn:hover,\.xbtn:focus-visible\{[^}]*background:var\(--accent\)[^}]*opacity:1", css)
    assert ".xbtn.off" in css
    js = (PLUGIN_UI / "archive.js").read_text(encoding="utf-8")
    assert "The archive isn't reachable" in js and "Import from the archive to ${arDevice()}" in js
    assert "plugin/archive/import" in js  # Part 2's route
    assert not re.search(r"\bon(click|mouseover|load)\s*=\s*\"", js)  # no inline handlers: the page's CSP allows none


def test_the_albums_grid_is_virtual_and_keeps_its_markup():
    js = _js()
    body = js[js.index("function renderAlbums(el, recent)") : js.index("/* An album a scope adds")]
    assert 'class="vgrid"' in body and "translateY" in body and "el.onscroll" in body and "ResizeObserver" in body
    assert "tileHtml" in js and 'class="alb' in js and 'class="t" title=' in js  # the tile as it was
    assert "content-visibility" not in (UI / "app.css").read_text(encoding="utf-8")  # no longer needed


def test_no_dashes_in_the_new_window_text():
    for f in (UI / "app.js", UI / "app.css", PLUGIN_UI / "archive.js", PLUGIN_UI / "archive.css"):
        assert "\u2014" not in f.read_text(encoding="utf-8"), f


# ---- the window in a browser ---------------------------------------------------------------------------------------
def _chrome() -> str | None:
    for c in (os.environ.get("POMONA_TEST_CHROME"), shutil.which("google-chrome"), shutil.which("chromium")):
        if c and Path(c).is_file():
            return c
    return None


@pytest.fixture
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = _chrome()
    if exe is None:
        pytest.skip("no Chrome to drive")
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe, args=["--no-sandbox"])
        yield b
        b.close()


def _open(browser, api):
    app, port, _req = api
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"http://127.0.0.1:{port}/#t={app.token}")
    page.wait_for_function("() => typeof render === 'function' && S.status !== null")
    return page, errors


def _fill(page, n):
    """n albums on the window's iPod, as the library read would have them."""
    page.evaluate(
        """n => {
          const one = i => ({id: "a" + i, album: "Album " + String(i).padStart(4, "0"),
            album_artist: "Artist " + (i % 40), genre: "Pop", year: 2000 + i % 20, tracks: 1, ms: 1000, size: 1,
            added: "2026-01-01T00:00:00Z", plays: i % 7, art: null, missing_art: 0});
          S.lib = {songs: [], albums: Array.from({length: n}, (_, i) => one(i))};
          S.byAlbum = new Map(); S.view = "albums"; S.q = ""; S.sort = "album"; render();
        }""",
        n,
    )


def test_the_grid_draws_only_the_tiles_on_screen_and_lists_them_all(browser, api, places):
    page, errors = _open(browser, api)
    _fill(page, 2500)
    drawn = page.locator("#view .alb").count()
    assert 6 <= drawn < 150, drawn  # a screenful and a margin, not 2,500
    assert page.evaluate("albumRows(false).length") == 2500
    first = page.locator("#view .alb .t span").first.inner_text()
    assert first == "Album 0000"
    page.evaluate("document.querySelector('#view').scrollTop = document.querySelector('#view').scrollHeight")
    page.wait_for_timeout(300)
    assert page.locator("#view .alb .t span").last.inner_text() == "Album 2499"  # the last one is reached, and drawn
    assert page.locator("#view .alb").count() < 150
    height = page.evaluate("document.querySelector('.vgrid').offsetHeight")
    assert height > 2500 / 8 * 200  # the scroll area is as tall as all the rows
    page.evaluate("document.querySelector('#view').scrollTop = 0")
    page.fill("#q", "Album 01")
    page.wait_for_timeout(500)
    assert page.evaluate("albumRows(false).length") == 100 and 6 <= page.locator("#view .alb").count() < 100
    page.fill("#q", "Artist 7")  # filters by album artist too
    page.wait_for_timeout(500)
    assert page.evaluate("albumRows(false).length") == 63
    page.fill("#q", "nothing like this")
    page.wait_for_timeout(500)
    assert "Nothing matches" in page.locator("#view").inner_text()
    assert errors == []


def test_the_grid_sorts_and_a_click_opens_the_album_as_before(browser, api, places):
    page, errors = _open(browser, api)
    _fill(page, 300)
    page.select_option("#sort", "artist")
    page.wait_for_timeout(300)
    assert page.locator("#view .alb .a").first.inner_text() == "Artist 0"
    page.select_option("#sort", "plays")
    page.wait_for_timeout(300)
    assert page.evaluate("albumRows(false)[0].plays") == 6
    want = page.evaluate("albumRows(false)[2].id")
    page.locator("#view .alb").nth(2).click()
    page.wait_for_timeout(300)
    assert page.evaluate("S.view") == "album" and page.evaluate("S.album") == want
    assert errors == []


def test_with_the_plugin_off_the_window_has_no_switch_and_the_views_are_as_they_were(browser, api, places, tmp_path):
    root = tmp_path / "nas" / "Music"
    make_track(root / "Pop" / "A" / "B", "01 X.mp3", song_frames("X", "A", "B", "A", 1))
    config.save_settings({"archive_folder": str(root), "plugins": {"archive": {"enabled": False}}})
    page, errors = _open(browser, api)
    _fill(page, 50)
    page.wait_for_timeout(500)
    assert page.locator("#scope").evaluate("e => e.classList.contains('hidden')")
    assert page.locator("link[data-plugin]").count() == 0 and page.locator("#view .alb.xtra").count() == 0
    assert page.evaluate("scopeList().length") == 0 and page.evaluate("albumRows(false).length") == 50
    assert errors == []


def _archive(tmp_path, api):
    """A made-up archive of three albums (one the fake iPod has) with the plugin on, and its index built."""
    app, _port, _req = api
    root = tmp_path / "nas" / "Music"
    for artist, album, titles in (
        ("Artist A", "Album One", ("One", "Two", "Three")),
        ("Artist B", "Album Two", ("Alpha", "Beta")),
        ("Artist C", "On The Ipod", ("Solo",)),
    ):
        for n, t in enumerate(titles, 1):
            make_track(
                root / "Pop" / artist / album,
                f"{n:02d} {t}.mp3",
                song_frames(t, artist, album, artist, n, cover=jpeg((600, 600))),
            )
    config.save_settings({"archive_folder": str(root), "plugins": {"archive": {"enabled": True}}})
    host = app.plugins.host(REGISTRY.get("archive"))
    worker.index_of(host).run(root, index.left_out(index.DEFAULT_LEFT_OUT))
    snap = store.dirs(store.FAKE).snapshot
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "library.json").write_text(
        json.dumps(
            {
                "taken": "t",
                "songs": [],
                "albums": [{"id": "p", "album": "On The Ipod", "album_artist": "Artist C", "tracks": 1}],
            }
        ),
        encoding="utf-8",
    )
    return root


def test_the_switch_adds_the_archives_faded_tiles_each_with_its_button(browser, api, places, tmp_path):
    _archive(tmp_path, api)
    page, errors = _open(browser, api)
    _fill(page, 5)
    page.wait_for_function("() => typeof AR !== 'undefined' && AR.has === true")
    assert (
        page.locator("#scope button").count() == 3
        and page.locator("#scope button[aria-pressed=true]").inner_text() == "iPod"
    )
    assert page.locator("#view .alb.xtra").count() == 0  # the default: the iPod's own
    page.click('#scope button[data-mode="1"]')
    page.wait_for_function("() => document.querySelectorAll('#view .alb.xtra').length === 2")
    assert (
        page.locator("#view .alb").count() == 7
    )  # five of the iPod's, two of the archive's (the third is on the iPod)
    tile = page.locator("#view .alb.xtra").first
    assert tile.locator(".t").evaluate("e => getComputedStyle(e).color") != page.locator(
        "#view .alb:not(.xtra) .t"
    ).first.evaluate("e => getComputedStyle(e).color")
    assert float(tile.locator(".cover img").evaluate("e => getComputedStyle(e).opacity")) == pytest.approx(0.5)
    btn = tile.locator(".xbtn")
    muted = float(btn.evaluate("e => getComputedStyle(e).opacity"))
    btn.hover()
    page.wait_for_timeout(300)
    assert muted < float(btn.evaluate("e => getComputedStyle(e).opacity")) == 1.0  # lit by hover
    assert "Import from the archive to" in btn.get_attribute("title")
    page.click('#scope button[data-mode="2"]')
    page.wait_for_function("() => document.querySelectorAll('#view .alb:not(.xtra)').length === 0")
    assert page.locator("#view .alb").count() == 2
    page.fill("#q", "Alpha")  # search covers the archive's songs too
    page.wait_for_timeout(400)
    assert page.locator("#view .alb").count() == 1
    assert errors == []


def test_the_button_asks_for_the_import_and_a_greyed_one_does_nothing(browser, api, places, tmp_path):
    _archive(tmp_path, api)
    page, errors = _open(browser, api)
    page.wait_for_function("() => typeof AR !== 'undefined' && AR.has === true")
    asked: list[dict] = []

    def route(r):
        asked.append(json.loads(r.request.post_data or "{}"))
        r.fulfill(status=200, content_type="application/json", body='{"message": "Importing from the archive"}')

    page.route("**/api/plugin/archive/import", route)
    page.click('#scope button[data-mode="2"]')
    page.wait_for_function("() => document.querySelectorAll('#view .alb.xtra').length === 2")
    page.locator("#view .alb.xtra .xbtn").first.click()
    page.wait_for_function("() => document.querySelector('#toasts').innerText.includes('Importing from the archive')")
    assert len(asked) == 1 and asked[0]["folder"].endswith("Album One") and "files" not in asked[0]
    assert page.evaluate("S.view") == "albums"  # the click on the button didn't open the album
    page.evaluate("AR.state.reachable = false; redrawScope()")
    page.wait_for_timeout(300)
    off = page.locator("#view .alb.xtra .xbtn").first
    assert off.get_attribute("title") == "The archive isn't reachable" and off.get_attribute("aria-disabled") == "true"
    off.click(force=True)
    page.wait_for_timeout(300)
    assert len(asked) == 1 and page.evaluate("S.view") == "albums"
    assert errors == []


def test_an_archive_album_opens_with_its_songs_each_with_a_button_that_sends_that_song(browser, api, places, tmp_path):
    _archive(tmp_path, api)
    page, errors = _open(browser, api)
    page.wait_for_function("() => typeof AR !== 'undefined' && AR.has === true")
    asked: list[dict] = []
    page.route(
        "**/api/plugin/archive/import",
        lambda r: (
            asked.append(json.loads(r.request.post_data or "{}")),
            r.fulfill(status=200, content_type="application/json", body="{}"),
        ),
    )
    page.click('#scope button[data-mode="2"]')
    page.wait_for_function("() => document.querySelectorAll('#view .alb.xtra').length === 2")
    page.locator("#view .alb.xtra .t").first.click()
    page.wait_for_function("() => S.view === 'album'")
    assert page.locator("#view .tracks tbody tr").count() == 3 and page.locator("#view .tracks .xbtn").count() == 3
    page.locator("#view .tracks .xbtn").nth(1).click()
    page.wait_for_function("() => document.querySelector('#toasts').innerText.length > 0")
    assert asked[-1]["files"] == ["02 Two.mp3"] and asked[-1]["folder"].endswith("Album One")
    page.click("#nav a[data-view=songs]")
    page.wait_for_function("() => document.querySelectorAll('#view .vt-row.xtra').length === 6")
    assert page.locator("#view .vt-row.xtra .xbtn").count() == 6
    assert errors == []
