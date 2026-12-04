"""The page's pictures from the screenshots (tools/site/shoot.py): each PNG as a WebP at the width the page needs, and
the themes strip, a corner of the Albums view in each of Pomona's five themes.

    python tools/site/webp.py <shots folder> site/img [--themes <folder with one sub-folder per theme>]"""

from __future__ import annotations

import argparse
from pathlib import Path

WIDTHS = {"albums": 2200}  # the hero is shown largest; every other shot at 1600
# Where a view's content ends, as a fraction of the window's height: the page shows that much of it (New, Activity
# and Cleanup are mostly empty space below their lists in a fresh library).
KEEP = {"new": 0.42, "activity": 0.58, "cleanup": 0.46, "plugins": 0.68, "album": 0.82}
THEMES = ("midnight", "graphite", "daylight", "aurora", "forest")


def main() -> None:
    from PIL import Image

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("shots", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--themes", type=Path)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for png in sorted(a.shots.glob("*.png")):
        im = Image.open(png).convert("RGB")
        if png.stem in KEEP:
            im = im.crop((0, 0, im.width, round(im.height * KEEP[png.stem])))
        w = WIDTHS.get(png.stem, 1600)
        im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
        dest = a.out / f"{png.stem}.webp"
        im.save(dest, quality=82, method=6)
        print(dest.name, im.size, round(dest.stat().st_size / 1024), "KB")
    if a.themes:
        for t in THEMES:
            im = Image.open(a.themes / t / "albums.png").convert("RGB")
            w, h = im.size
            im = im.crop((0, 0, int(w * 0.58), int(h * 0.62))).resize(
                (760, round(760 * h * 0.62 / (w * 0.58))), Image.LANCZOS
            )
            dest = a.out / f"theme-{t}.webp"
            im.save(dest, quality=82, method=6)
            print(dest.name, im.size, round(dest.stat().st_size / 1024), "KB")


if __name__ == "__main__":
    main()
