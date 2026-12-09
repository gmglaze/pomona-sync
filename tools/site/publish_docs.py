"""Publish the developer docs on the website: copy docs/*.html into site/docs/, which Cloudflare Pages serves at
/docs/ (from stage on the staging site, from main on the production one), so a link to a page opens the page
instead of its source, as github.com shows a .html file.

    python tools/site/publish_docs.py          # copy, and remove a page no longer in docs/
    python tools/site/publish_docs.py --check  # say what differs, change nothing (exit 1 if anything does)

docs/ is where the pages are written; site/docs/ is only ever this copy. tests/test_docs.py fails while the two
differ, so a change to a page and its published copy go in the same commit. Each page is complete on its own (one
inline style block, no file loaded from elsewhere, links between pages relative), so the copy is byte for byte."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
OUT = ROOT / "site" / "docs"


def differences(docs: Path = DOCS, out: Path = OUT) -> list[str]:
    """What differs between docs/ and its copy: a page missing or changed there, or a file there no page is."""
    pages = {p.name: p for p in docs.glob("*.html")}
    there = {p.name: p for p in out.glob("*")} if out.is_dir() else {}
    found = [f"{n}: not published" for n in sorted(pages) if n not in there]
    found += [f"{n}: changed" for n in sorted(pages) if n in there and there[n].read_bytes() != pages[n].read_bytes()]
    found += [f"{n}: no such page in docs/" for n in sorted(there) if n not in pages]
    return found


def publish(docs: Path = DOCS, out: Path = OUT) -> list[str]:
    """Make site/docs/ the copy of docs/; what it did, one line a file."""
    out.mkdir(parents=True, exist_ok=True)
    done = []
    for line in differences(docs, out):
        name = line.split(":", 1)[0]
        if line.endswith("no such page in docs/"):
            (out / name).unlink()
            done.append(f"removed {name}")
        else:
            (out / name).write_bytes((docs / name).read_bytes())
            done.append(f"copied {name}")
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="say what differs, change nothing")
    a = ap.parse_args(argv)
    if a.check:
        found = differences()
        print("\n".join(found) or "site/docs/ is the same as docs/")
        return 1 if found else 0
    print("\n".join(publish()) or "site/docs/ was the same as docs/ already")
    return 0


if __name__ == "__main__":
    sys.exit(main())
