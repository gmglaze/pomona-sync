"""Pomona running against a pretend iPod that holds the site's demo library, for the download page's screenshots
and video (tools/site/shoot.py drives it). Run from a source checkout:

    python tools/site/demo.py [--port 8765] [--covers DIR]

It makes a fresh data folder in the temp folder, puts the albums of tools/site/demo_library.json on the simulated
iPod (tests/sim: Pomona's own code runs against it unchanged), and serves the window's page. The address with its
token is printed on one line ("URL http://127.0.0.1:PORT/#t=TOKEN"), and written to url.txt in the data folder. Paths
written to drop.txt in the data folder (one a line) are handed to the window as if dropped on it.

Every album in the library was released under a free licence (Creative Commons or public domain); the manifest keeps
each one's licence and source page, and the page credits them. Covers are fetched from each album's Internet Archive
page the first time and kept in --covers (default: tools/site/.covers, which git ignores)."""

from __future__ import annotations

import argparse
import datetime
import io
import json
import os
import random
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
LIBRARY = HERE / "demo_library.json"
COVER_PX = 600  # what Pomona puts on an iPod


def cover_bytes(album: dict, folder: Path, px: int = COVER_PX) -> bytes:
    """The album's cover as a px-square JPEG, fetched from its archive page once (album["cover_url"])."""
    from PIL import Image

    dest = folder / f"{album['id']}_{px}.jpg"
    if not dest.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(album["cover_url"], timeout=60) as r:  # the manifest's own https links
            raw = r.read()
        im = Image.open(io.BytesIO(raw))
        im.seek(0)  # an animated cover: its first frame
        im = im.convert("RGB")
        if "crop" in album:  # a booklet spread: the front cover's square
            im = im.crop(_box(album["crop"], im.size))
        im.resize((px, px), Image.LANCZOS).save(dest, quality=90)
    return dest.read_bytes()


def _box(where: str, size: tuple[int, int]) -> tuple[int, int, int, int]:
    w, h = size
    s = min(w, h)
    return {
        "left": (0, 0, s, s),
        "right": (w - s, 0, w, s),
        "centre": ((w - s) // 2, (h - s) // 2, (w + s) // 2, (h + s) // 2),
    }[where]


def albums_for_sim(library: list[dict], covers: Path) -> list[dict]:
    """SimDevice.add_album arguments for each album: plays and when it was added vary, as in a library in use."""
    rng = random.Random(7)
    out = []
    start = datetime.datetime(2026, 11, 30, 18, 0, 0)
    for n, a in enumerate(library):
        if a.get("place") == "new":
            continue  # waits in the incoming folder instead (new_folders)
        art = None if a.get("place") == "ipod-no-covers" else cover_bytes(a, covers)
        tracks = []
        for t in a["tracks"]:
            plays = rng.choice((0, 0, 1, 2, 3, 5, 8, 12, 20)) if n % 3 else rng.choice((0, 1, 2))
            tracks.append({"title": t["title"], "artist": t["artist"], "track": t["track"], "plays": plays})
        out.append(
            {
                "album": a["album"],
                "album_artist": a["album_artist"],
                "genre": a["genre"],
                "year": a["year"],
                "cover": art,
                "tracks": tracks,
                "date_added": start - datetime.timedelta(days=3 * n, hours=n),
            }
        )
    return out


def new_folders(library: list[dict], covers: Path, incoming: Path) -> list[Path]:
    """The albums marked "new" as folders in the incoming folder, tagged as albums often arrive: track numbers with
    totals, a disc number, a comment and a hidden tracking frame, a full date for the year, and a 1400 px cover, so the
    send sheet has fixes to show."""
    from tests.sim.media import album_folder

    out = []
    for a in library:
        if a.get("place") != "new":
            continue
        folder = incoming / f"{a['album_artist']} - {a['album']} ({a['year']})".replace("!", "").replace("?", "")
        titles = [t["title"].replace("/", "-") for t in a["tracks"]]
        album_folder(
            folder,
            titles=titles,
            album=a["album"],
            album_artist=a["album_artist"],
            genre=a["genre"],
            year=f"{a['year']}-03-14T08:00:00Z",
            cover=cover_bytes(a, covers, 1400),
            untidy=True,
        )
        untidy(folder, a)
        out.append(folder)
    return out


def untidy(folder: Path, album: dict) -> None:
    """The simulator's untidy frames name it as a test; these say what a download from the archive carries."""
    from mutagen.id3 import COMM, ID3, TXXX

    for f in sorted(folder.glob("*.mp3")):
        tags = ID3(f)
        tags.delall("COMM")
        tags.delall("TXXX")
        tags.add(COMM(encoding=3, lang="eng", desc="", text="Free download from the Internet Archive"))
        tags.add(TXXX(encoding=3, desc="SOURCE", text=album["source"]))
        tags.save(f)


def set_lengths(dev, library: list[dict]) -> None:
    """The songs' own lengths and sizes: the simulator's audio is a short silent clip, so they'd all be the same."""
    seconds = {(a["album"], t["title"]): t["seconds"] for a in library for t in a["tracks"]}
    with dev.db.edit() as e:
        rows = e.c.execute(
            "select e.item_pid, e.title, a.album from item_extra e join item i on i.item_pid = e.item_pid "
            "join album a on a.album_pid = i.album_pid"
        ).fetchall()
        for pid, title, album in rows:
            s = seconds.get((album, title))
            if s:
                size = s * 40_000 + 60_000  # 320 kbps and a 600 px cover
                e.c.execute(
                    "update item_extra set total_time_ms = ?, file_size = ? where item_pid = ?", (s * 1000.0, size, pid)
                )


def fill_covers(app, dev, wait: float = 120.0) -> int:
    """Put each cover where Pomona's cover fetcher would (the shown iPod's art folder, 360 px): in test mode there is no
    fetcher, as it reads covers over USB. Waits up to wait seconds for Pomona's first read of the iPod; a cover already
    there is left. Returns how many it wrote."""
    from pomona import library
    from pomona.devices import store
    from tests.sim.atc import artwork_path

    end = time.time() + wait
    while time.time() < end and not ((app.jobs.snapshot or {}).get("art_paths") and app.jobs.shown):
        time.sleep(0.5)
    snap, udid = app.jobs.snapshot or {}, app.jobs.shown
    if not udid:
        return 0
    art = store.dirs(udid).art
    art.mkdir(parents=True, exist_ok=True)
    n = 0
    for token, rel in (snap.get("art_paths") or {}).items():
        if (art / f"{token}.jpg").is_file():
            continue
        try:
            data = dev.tree.read(artwork_path(rel))
        except FileNotFoundError, KeyError:
            continue
        (art / f"{token}.jpg").write_bytes(library._thumb(data, 360, quality=90))
        n += 1
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--covers", type=Path, default=HERE / ".covers")
    ap.add_argument("--name", default="Alex's iPod")
    ap.add_argument("--theme", default="midnight")
    a = ap.parse_args()
    data = Path(tempfile.mkdtemp(prefix="pomona-demo-"))
    os.environ["POMONA_DATA"] = str(data)
    os.environ["POMONA_FAKE"] = "1"
    sys.path.insert(0, str(ROOT))
    from pomona import config, fakeipod

    incoming, done = data / "Music" / "New", data / "Music" / "Done"
    done.mkdir(parents=True, exist_ok=True)
    incoming.mkdir(parents=True, exist_ok=True)
    # Apple's catalogue off: the demo's albums are free releases Apple doesn't sell, so Ready to import offers every
    # album (as it does whenever the catalogue is switched off) instead of checking them against Apple
    rules = {"library_roots": [str(data / "Music")], "catalog": {"enabled": False}}
    config.RULES.write_text(json.dumps(rules), encoding="utf-8")
    config.save_settings(
        {
            "file_from": str(incoming),
            "file_to": str(done),
            "theme": a.theme,
            "show_plays": True,
            "plugins": {"auto_import": {"enabled": True}},
        }
    )

    sim = fakeipod.simulator()
    if sim is None:
        sys.exit("the device simulator (tests/sim) is needed: run this from a source checkout")
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    new_folders(library, a.covers, incoming)
    dev = sim.build_device(config.WORK, albums=albums_for_sim(library, a.covers), name=a.name)
    dev.capacity, dev.used_space = 128 * 1024**3, 41 * 1024**3
    set_lengths(dev, library)
    fakeipod._devices[str(config.DATA)] = dev  # this data folder's simulated iPod: the demo library
    from pomona.core import catalog
    from pomona.server import App, serve

    catalog.API = "http://127.0.0.1:9"  # Apple's catalogue refuses this sandbox (with retries): fail at once instead

    app = App(fake=True)
    httpd = serve(app, a.port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/#t={app.token}"
    (data / "url.txt").write_text(url, encoding="utf-8")
    print(f"COVERS {fill_covers(app, dev)}", flush=True)
    print(f"URL {url}", flush=True)
    print(f"DATA {data}", flush=True)
    drop = data / "drop.txt"  # the shoot script writes paths here: handed to the window as a drop would be
    while True:
        if drop.is_file():
            paths = [x for x in drop.read_text(encoding="utf-8").splitlines() if x.strip()]
            drop.unlink()
            print(f"DROPPED {app.hand_in(paths)}", flush=True)
        fill_covers(app, dev, wait=0)  # covers of songs sent since
        time.sleep(0.5)


if __name__ == "__main__":
    main()
