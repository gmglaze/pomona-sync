"""The docs pages (docs/*.html) stay healthy: each parses with every tag closed and nested properly, every internal
link lands on a page and an id that exist, every page carries the nav bar to all the pages and the same style block
as the others, nothing is loaded from elsewhere, and no page holds an em dash or an en dash. README.md's links point
at files that exist. The pages are plain HTML with no build step, so nothing else checks them."""

import re
from functools import cache
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
PAGES = sorted(p.name for p in DOCS.glob("*.html"))
SITE_DOCS = "https://pomona-sync.pages.dev/docs/"  # where the website serves them (tools/site/publish_docs.py)
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# A <p> can't hold these: a browser would close the paragraph before each, and the </p> after it would be a stray.
BLOCKS = {"address", "blockquote", "details", "div", "dl", "fieldset", "figure", "footer", "form", "header", "hr"}
BLOCKS |= {"h1", "h2", "h3", "h4", "h5", "h6", "main", "nav", "ol", "p", "pre", "section", "table", "ul"}
NOT_SELF_CONTAINED = {"script", "link", "img", "iframe", "object", "embed"}
DASHES = (chr(0x2014), chr(0x2013), "&mdash;", "&ndash;", "&#8212;", "&#8211;", "&#x2014;", "&#x2013;")  # em, en


class Page(HTMLParser):
    """One page, parsed: what is wrong with its markup, its ids, its links, its nav bar's links and its style."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[tuple[str, int]] = []  # (tag, line) of every element not closed yet
        self.problems: list[str] = []
        self.ids: list[str] = []
        self.links: list[str] = []
        self.nav: list[tuple[str, bool]] = []  # (href, marked as the current page) in the nav bar
        self.styles: list[str] = []
        self.foreign: list[str] = []  # elements that would load something from elsewhere
        self._nav_at: int | None = None  # depth of the open nav bar
        self.feed(text)
        self.close()
        self.problems += [f"<{tag}> on line {line} is never closed" for tag, line in self.open]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._element(tag, dict(attrs))
        if tag in VOID:
            return
        if tag == "nav" and "topnav" in (dict(attrs).get("class") or "").split():
            self._nav_at = len(self.open)
        self.open.append((tag, self.getpos()[0]))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._element(tag, dict(attrs))

    def _element(self, tag: str, a: dict[str, str | None]) -> None:
        line, inside = self.getpos()[0], {t for t, _ in self.open}
        if tag in BLOCKS and "p" in inside:
            self.problems.append(f"<{tag}> on line {line} is inside a <p>")
        if tag == "a" and "a" in inside:
            self.problems.append(f"<a> on line {line} is inside another <a>")
        if tag in NOT_SELF_CONTAINED:
            self.foreign.append(f"<{tag}> on line {line}")
        if a.get("id"):
            self.ids.append(str(a["id"]))
        if tag == "a" and a.get("href"):
            self.links.append(str(a["href"]))
            if self._nav_at is not None:
                self.nav.append((str(a["href"]), a.get("aria-current") == "page"))

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        line = self.getpos()[0]
        if not any(t == tag for t, _ in self.open):
            self.problems.append(f"</{tag}> on line {line} closes nothing open")
            return
        if self.open[-1][0] != tag:
            inner, at = self.open[-1]
            self.problems.append(f"</{tag}> on line {line} comes before </{inner}> (opened on line {at})")
            while self.open[-1][0] != tag:  # carry on from where the tag was opened
                self.open.pop()
        self.open.pop()
        if tag == "nav" and self._nav_at == len(self.open):
            self._nav_at = None

    def handle_data(self, data: str) -> None:
        if self.open and self.open[-1][0] == "style":
            self.styles.append(data)


@cache
def page(name: str) -> Page:
    return Page((DOCS / name).read_text(encoding="utf-8"))


def text_of(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def test_the_docs_are_html_pages():
    assert "index.html" in PAGES and len(PAGES) > 1
    assert not list(DOCS.glob("*.md")), "the docs are HTML now: convert a Markdown page, or link to its HTML page"


@pytest.mark.parametrize("name", PAGES)
def test_every_tag_is_closed_and_nested_properly(name):
    assert page(name).problems == []


@pytest.mark.parametrize("name", PAGES)
def test_ids_are_unique_on_each_page(name):
    ids = page(name).ids
    assert sorted({i for i in ids if ids.count(i) > 1}) == []


def _broken(name: str, href: str) -> str | None:
    """Why an internal link from page name doesn't land, or None when it does (or is external)."""
    if re.match(r"^[a-z][a-z0-9+.-]*:", href):  # https:, mailto: and the like
        return None
    path, _, anchor = href.partition("#")
    target = (DOCS / path).resolve() if path else DOCS / name
    if not target.exists():
        return f"{href}: no file {path}"
    if anchor and target.suffix == ".html" and target.parent == DOCS and anchor not in page(target.name).ids:
        return f"{href}: no id {anchor!r} on {target.name}"
    return None


@pytest.mark.parametrize("name", PAGES)
def test_every_internal_link_lands(name):
    assert [why for href in page(name).links if (why := _broken(name, href))] == []


@pytest.mark.parametrize("name", PAGES)
def test_every_page_has_the_nav_bar_to_every_page(name):
    nav = page(name).nav
    assert {href for href, _ in nav} == set(PAGES)
    assert [href for href, current in nav if current] == [name], "the nav bar marks this page, and only it, as current"


@pytest.mark.parametrize("name", PAGES)
def test_every_page_has_the_same_style_block(name):
    styles = page(name).styles
    assert len(styles) == 1, "one <style> block, inline, so the page looks right opened on its own"
    first = page(PAGES[0]).styles
    assert styles[0].replace("\r\n", "\n") == first[0].replace("\r\n", "\n"), f"differs from {PAGES[0]}"


@pytest.mark.parametrize("name", PAGES)
def test_every_page_is_self_contained(name):
    assert page(name).foreign == []
    assert "url(" not in page(name).styles[0] and "@import" not in page(name).styles[0]


@pytest.mark.parametrize("name", PAGES)
def test_no_page_holds_an_em_or_en_dash(name):
    text = text_of(name)
    assert [d for d in DASHES if d in text] == []


def test_every_link_in_the_readme_points_at_a_file_that_exists():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    targets = re.findall(r"\]\(([^)\s]+)\)", readme)
    local = [t.partition("#")[0] for t in targets if not re.match(r"^[a-z][a-z0-9+.-]*:", t) and t.partition("#")[0]]
    assert local, "README links the docs pages"
    assert [t for t in local if not (ROOT / t).exists()] == []
    # the pages as the website serves them (9 Dec 2026: github.com showed the local links as HTML source)
    assert {f"{SITE_DOCS}{p}" for p in PAGES} <= set(targets), "README's Docs list links every page on the website"


def test_the_website_serves_the_docs_as_they_are():
    """site/docs/ is the copy of docs/ that tools/site/publish_docs.py makes; Cloudflare Pages serves it at /docs/."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("publish_docs", ROOT / "tools" / "site" / "publish_docs.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.differences() == [], "run python tools/site/publish_docs.py and commit site/docs/ with the change"


def test_publishing_copies_changed_pages_and_removes_old_ones(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("publish_docs", ROOT / "tools" / "site" / "publish_docs.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    docs, out = tmp_path / "docs", tmp_path / "site" / "docs"
    docs.mkdir()
    (docs / "a.html").write_text("a")
    (docs / "b.html").write_text("b")
    out.mkdir(parents=True)
    (out / "b.html").write_text("old b")
    (out / "gone.html").write_text("gone")
    assert mod.differences(docs, out) == [
        "a.html: not published",
        "b.html: changed",
        "gone.html: no such page in docs/",
    ]
    assert mod.publish(docs, out) == ["copied a.html", "copied b.html", "removed gone.html"]
    assert mod.differences(docs, out) == [] and (out / "b.html").read_text() == "b"
