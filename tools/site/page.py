"""What site/index.html takes from the tools: the credits for the music in its pictures and video (between
<!-- credits --> and <!-- /credits -->, from tools/site/demo_library.json: each album's licence and source page), and
the tour's chapter times (each data-ch="<id>" element's data-t, and its time label, from site/media/pomona-tour.json,
which tools/site/record.py writes).

    python tools/site/page.py"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE = HERE.parent.parent / "site" / "index.html"
NAMES = {
    "publicdomain/zero/1.0": "CC0 1.0",
    "publicdomain/mark/1.0": "Public Domain Mark 1.0",
}


def licence_name(url: str) -> str:
    m = re.search(r"creativecommons\.org/(licenses/([a-z-]+)/([\d.]+)|publicdomain/[a-z]+/[\d.]+)", url)
    if not m:
        return url
    if m.group(2):
        return f"CC {m.group(2).upper()} {m.group(3)}"
    return NAMES.get(m.group(1), m.group(1))


def items() -> str:
    lib = json.loads((HERE / "demo_library.json").read_text(encoding="utf-8"))
    out = []
    for a in sorted(lib, key=lambda x: (x["album_artist"].casefold(), x["album"].casefold())):
        e = html.escape
        out.append(
            f"      <li><b>{e(a['album'])}</b>, {e(a['album_artist'])} ({a['year']}). "
            f'<a href="{e(a["license"])}">{e(licence_name(a["license"]))}</a>, '
            f'<a href="{e(a["source"])}">Internet Archive</a></li>'
        )
    return "\n".join(out)


def chapters(page: str) -> str:
    """data-t="<seconds>" on every element naming a chapter (data-ch), and the m:ss in its .t-time."""
    marks = {
        c["id"]: c["at"] for c in json.loads((PAGE.parent / "media" / "pomona-tour.json").read_text(encoding="utf-8"))
    }

    def one(m: re.Match) -> str:
        at = marks[m.group(2)]
        tag = re.sub(r' data-t="[^"]*"', "", m.group(1)) + f' data-t="{at:.1f}"'
        return tag + m.group(3)

    page = re.sub(r'(<[a-z]+[^>]*? data-ch="([a-z]+)"[^>]*?)(>)', one, page)
    return re.sub(
        r'(data-t="([\d.]+)"[^>]*>(?:(?!</button>).)*?<span class="t-time">)[^<]*(</span>)',
        lambda m: m.group(1) + f"{int(float(m.group(2)) // 60)}:{int(float(m.group(2)) % 60):02d}" + m.group(3),
        page,
        flags=re.S,
    )


def main() -> None:
    page = chapters(PAGE.read_text(encoding="utf-8"))
    new = re.sub(
        r"(<!-- credits -->).*?(<!-- /credits -->)",
        lambda m: m.group(1) + "\n" + items() + "\n" + m.group(2),
        page,
        flags=re.S,
    )
    if new == page and "<!-- credits -->" not in page:
        raise SystemExit("site/index.html has no <!-- credits --> markers")
    PAGE.write_text(new, encoding="utf-8")
    print("credits:", items().count("<li>"), "albums")


if __name__ == "__main__":
    main()
