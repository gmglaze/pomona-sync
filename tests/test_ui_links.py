"""Every link in the window looks and acts like one (3 Dec 2026: Cleanup's Check now was an <a> with no href and no
style, so it read as plain text and nothing changed on hover)."""

import re
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "pomona" / "ui"


def _css() -> str:
    return (UI / "app.css").read_text(encoding="utf-8")


def _pointer_classes(css: str) -> set[str]:
    """Classes whose own rule (the last compound of a selector) sets cursor:pointer."""
    found = set()
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if "cursor:pointer" not in body.replace(" ", ""):
            continue
        for part in sel.split(","):
            last = part.strip().split()[-1] if part.strip() else ""
            found.update(re.findall(r"\.([\w-]+)", last.split(":")[0]))
    return found


def test_every_anchor_without_an_href_has_a_class_that_shows_a_pointer():
    pointer = _pointer_classes(_css())
    missing = []
    for f in [*sorted(UI.glob("*.js")), UI / "index.html"]:
        for tag in re.findall(r"<a\b[^>]*>", f.read_text(encoding="utf-8")):
            if "href=" in tag or "data-view=" in tag:  # a real link, or a nav item (#nav a has the pointer)
                continue
            classes = set(re.findall(r'class="([^"$]*)', tag)[0].split()) if 'class="' in tag else set()
            if not classes & pointer:
                missing.append(f"{f.name}: {tag}")
    assert not missing, missing


def test_link_buttons_read_as_links_and_change_on_hover():
    css = _css()
    rule = re.search(r"button\.lnk\{([^}]*)\}", css)
    assert rule, "button.lnk is styled"
    body = rule.group(1)
    assert "text-decoration:underline" in body and "color:var(--accent)" in body and "background:none" in body
    hover = re.search(r"button\.lnk:hover\{([^}]*)\}", css)
    assert hover and "color:" in hover.group(1), "a link button changes when the pointer is over it"
    assert "button.lnk:focus-visible" in css  # and shows where the keyboard is


def test_cleanup_check_now_is_a_link_button_wherever_it_is_offered():
    js = (UI / "health.js").read_text(encoding="utf-8")
    # the tab's footer and step 3 of How to remove
    assert js.count('<button class="lnk hl-check">Check now</button>') == 2
    assert "<a id=" not in js
    assert '$$(".hl-check", el).forEach' in js
    assert '$$(".hl-row .hl-btns button", el)' in js  # a link inside How to remove isn't taken for a row's action


def test_the_update_button_brightens_on_hover_as_import_does():
    # 3 Dec 2026: button:hover gave it the dark card colour, so its dark text was hard to read and it looked off
    css = _css()
    upd = re.search(r"\.upd\{([^}]*)\}", css).group(1)
    assert "background:var(--accent)" in upd and "color:var(--onaccent)" in upd  # Import's colours (button.primary)
    assert re.search(r"\.upd:hover\{background:var\(--accent2\)\}", css)  # Import's hover
    assert ".upd.busy,.upd.busy:hover{background:transparent" in css  # a download in progress doesn't light up
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert 'b.classList.toggle("busy", !!(' in js  # toggle(x, undefined) would flip it on every poll
