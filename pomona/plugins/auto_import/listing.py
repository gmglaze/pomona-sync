"""What waits in the incoming folder (Settings' file_from, Auto-import's own): the New list behind Activity's Ready to
import (decided 30 Nov 2026: "list them, I click"). The album folders themselves, their summaries and whether an iPod
has them are core's (core/albumfolders.py), which an iPod's keep rules use too.

The list shows the album folders directly in the incoming folder and the albums in each folder of several there (a
two-part album, a discography, a weekly pack: each album in it on its own, its second line naming the folder it is in,
`within`), but not in the owner's working folders (WORKING). The newest arrivals come first (asked for 30 Nov 2026): by
when the folder was added, which is its creation time where the system keeps one (Windows, macOS), not when its songs
were last changed (tagging changes those).

Zips of albums waiting in the incoming folder are listed too (zips_waiting): a zip is how an album often arrives, and
the incoming folder is where a dropped zip is extracted anyway, so listing it there saves a drop. Only a zip whose
directory shows an mp3 album (pomona/zips.py, read from its directory alone and kept until it changes) and that has
no folder of its name beside it yet (extracted already) is listed; Send extracts it beside itself and sends it."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ... import zips
from ...core import albumfolder
from ...core.albumfolders import added_time, library_keys, on_ipod, summary

# a folder in the incoming folder whose name starts so is the owner's own working folder (a cleaning batch, a
# hand-off): the albums in it aren't listed in Ready to import, though one with songs of its own still is, as ever
# (14 Dec 2026, checking the shapes against the owner's incoming folder)
WORKING = "_"


def ready_folders(root: Path) -> list[tuple[Path, str]]:
    """The albums Ready to import lists, each with the name of the folder of several albums it is in ("" for none):
    the album folders directly in root, and the albums in each folder of several there (14 Dec 2026), but not in the
    owner's working folders (WORKING)."""
    out: list[tuple[Path, str]] = []
    for sub in albumfolder.subfolders(root):
        if albumfolder.is_album(sub):
            out.append((sub, ""))
        elif not sub.name.startswith(WORKING):
            out += [(inner, sub.name) for inner in albumfolder.albums_in(sub)]
    return out


def loose_songs(root: Path) -> int:
    """The mp3 files directly in root (not in an album folder)."""
    return len(albumfolder.songs_in(root))


def waiting(root: Path, snapshot: Mapping[str, Any] | None) -> dict[str, Any]:
    """The New list: the album folders directly in root and the albums in its folders of several (ready_folders), the
    most recently added first, each with on_ipod (the main iPod has an album of that name and album artist already),
    how many loose songs sit in root itself, and the zips of albums not extracted yet."""
    keys = library_keys(snapshot)
    albums = [a for a in (summary(f, within) for f, within in ready_folders(root)) if a is not None]
    albums.sort(key=lambda a: (a.added, a.name.lower()), reverse=True)
    return {
        "folder": str(root),
        "albums": [{**a.view(), "on_ipod": on_ipod(a, keys)} for a in albums],
        "loose": loose_songs(root),
        "zips": zips_waiting(root),
    }


def zips_waiting(root: Path) -> list[dict[str, Any]]:
    """The zips directly in root that hold an mp3 album and have no folder of their name beside them, newest first."""
    out = []
    try:
        with os.scandir(root) as it:
            found = [e for e in it if e.is_file() and e.name.lower().endswith(".zip") and not e.name.startswith(".")]
    except OSError:
        return []
    for e in found:
        if (root / zips.folder_name(e.name)).exists():
            continue
        lk = zips.look_cached(e.path)
        if not lk.ok:
            continue
        st = e.stat()
        out.append(
            {
                "path": e.path,
                "name": e.name,
                "size": st.st_size,
                "added": added_time(st),
                "songs": lk.songs,
                "albums": len(lk.albums),
            }
        )
    return sorted(out, key=lambda z: (z["added"], z["name"].lower()), reverse=True)
