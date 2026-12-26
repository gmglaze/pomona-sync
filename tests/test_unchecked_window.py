"""Songs nothing could check, in the window (pomona/ui/app.js viewFilter, explicit_content/ui/unchecked.js): the chip
beside the album's name, "not checked" in the Explicit column, the toggle that lists only those, the section in Cleanup
and the line on the import's row in Activity (26 Dec 2026).

The first tests read the files. The last drives the real window in Chrome through Playwright against the real local API
(a simulated iPod, made-up answers for Apple and the lyrics); skipped where Playwright or Chrome isn't installed."""

import re
from pathlib import Path

import pytest

from helpers_plugins import wait
from pomona import jobs, server
from sim import album_folder
from test_archive_window import browser as chrome_browser
from test_unchecked import ARTIST, TITLES
from test_unchecked import world as made_up_world

browser, world = chrome_browser, made_up_world  # the fixtures: Chrome, and the made-up Apple and lyrics

pytestmark = pytest.mark.auto_import_off

ROOT = Path(__file__).resolve().parent.parent / "pomona"
SCRIPT = ROOT / "plugins" / "explicit_content" / "ui" / "unchecked.js"


# ---- the files -----------------------------------------------------------------------------------------------------
def test_the_filter_is_a_generic_extension_point_documented_in_app_js():
    js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    assert "function viewFilter(id, f)" in js
    assert "viewFilter(id," in js[: js.index("const PLUGIN_UI = {")]
    assert "unchecked" not in js.lower() and "Not checked" not in js  # the core never names the plugin's filter


def test_the_script_has_no_inline_handlers_and_no_dashes():
    js = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"\bon(click|change|load|error)\s*=\s*\"", js)  # the page's CSP allows none
    assert "\u2014" not in js and "\u2013" not in js


# ---- the window in a browser ---------------------------------------------------------------------------------------
@pytest.fixture
def window(sim_ipod):
    """The app on the simulated iPod, served: (app, port)."""
    app = server.App(fake=False, watch=False)
    httpd = server.serve(app, 0)
    yield app, httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _send(app, folder):
    j = jobs.Job("send", "Send", {"folder": str(folder), "auto": True, "remove_missing": True})
    wait(app.plugins.manager.submit(j))
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-8:])
    assert app.plugins.settle()


def test_the_window_says_what_was_not_checked(browser, window, tmp_path, world):
    app, port = window
    music = tmp_path / "Music"
    _send(app, album_folder(music / "Album One", TITLES, album="Album One", album_artist=ARTIST))
    world.apple = {"Other Song": "notExplicit"}
    _send(app, album_folder(music / "Album Two", ["Other Song"], album="Album Two", album_artist=ARTIST, repeat=2))
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"http://127.0.0.1:{port}/#t={app.token}")
    page.wait_for_function("() => typeof XU !== 'undefined' && XU.albums.length === 1 && S.lib && S.lib.albums.length")
    page.evaluate("setView('albums')")
    toggle = page.locator("#vfilter button")
    assert toggle.inner_text() == "Not checked (1)" and page.locator("#view .alb").count() == 2
    toggle.click()
    assert page.locator("#view .alb").count() == 1
    page.fill("#q", "Two")  # works with the search box
    page.wait_for_function("() => document.querySelectorAll('#view .alb').length === 0")
    page.fill("#q", "")
    page.wait_for_function("() => document.querySelectorAll('#view .alb').length === 1")
    page.evaluate("setView('songs')")
    page.wait_for_function("() => document.querySelectorAll('#view .chip.xe.amber').length === 3")
    page.locator("#vfilter button").click()
    page.wait_for_function("() => document.querySelectorAll('#view .chip.xe.amber').length === 3")
    page.evaluate("setView('album', S.lib.albums.find(a => a.album === 'Album One').id)")
    chip = page.locator("#view .hero .xu-chip")
    assert chip.inner_text() == "Not checked" and "Pomona looks again on" in chip.get_attribute("title")
    page.evaluate("setView('cleanup')")
    page.get_by_text("Explicit content").first.click()
    row = page.locator(".xu-row")
    row.wait_for()
    assert "3 of 3 songs not checked" in row.inner_text() and row.locator("button").count() == 2
    page.evaluate("setView('activity')")
    page.locator("details.act-sec.done summary").click()
    page.get_by_text("Not checked for explicit words", exact=False).first.wait_for()
    assert errors == []
