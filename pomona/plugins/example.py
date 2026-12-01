"""Example: the small built-in plugin the tests use, so the framework is tested end to end before any real plugin
exists. It is not registered in a normal run (set POMONA_EXAMPLE_PLUGIN=1 to see it in the window).

It owns albums named EXAMPLE: a zip or a folder whose name starts with EXAMPLE, dropped on the window or settling in
its watched folder, is planned (extract or copy into its music folder, keep its tags its own way, send), and on Go
filed and sent. Its albums (album artist "EX TEST", or anything under its music folder) get its album policy: no
Apple catalogue or lyrics screen, titles, track numbers, TIT3 and the iTunes COMM frames kept, explicit songs marked
" (Explicit)" in the title with the file name unchanged. Every hook is used once, the simplest way."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from .. import zips
from ..core.albumpolicy import AlbumPolicy
from .base import Drop, DropItem, JobKind, Plugin, Proposal, Setting, Status, Step

if TYPE_CHECKING:
    from .runtime import Host, JobContext

PREFIX = "EXAMPLE"
KEEP_FRAMES = ("TIT3", "COMM:iTunNORM", "COMM:iTunSMPB", "COMM:iTunPGAP")
POLICY = AlbumPolicy(
    owner="example",
    catalog=False,
    lyrics=False,
    keep_titles=True,
    keep_track_numbers=True,
    keep_frames=KEEP_FRAMES,
    marker="bracket",
    rename_marked=False,
)


def _under(folder: Path, top: str) -> bool:
    if not top:
        return False
    a, b = os.path.normcase(os.path.abspath(folder)), os.path.normcase(os.path.abspath(top))
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _file(ctx: JobContext) -> dict[str, object]:
    """File and send: the zip extracted (or the folder copied) into the music folder, then sent."""
    music = str(ctx.settings.get("music") or "")
    if not music:
        raise ValueError("set Example's music folder in Settings first")
    src = Path(str(ctx.params["src"]))
    ctx.check()
    if src.is_dir():
        dest = Path(music) / src.name
        if dest.exists():
            raise ValueError(f"{dest} is there already: nothing was copied")
        shutil.copytree(src, dest)
        ctx.say(f"copied {src.name} into {music}")
    else:
        dest = zips.extract(src, Path(music), ctx.say, cancelled=lambda: ctx.cancelled)
    ctx.check()
    sent = ctx.send(dest)
    return {"folder": str(dest), "send": sent["id"]}


class Example(Plugin):
    id = "example"
    name = "Example"
    description = "Files albums named EXAMPLE into its own music folder and sends them (a plugin for tests)."
    settings = (
        Setting("watch", "Folder to watch", "Zips named EXAMPLE that settle here are planned.", "folder", ""),
        Setting("music", "Music folder", "Where its albums go: inside your music folders.", "music_folder", ""),
        Setting("album_artist", "Album artist", "Albums by this album artist are its own.", "text", "EX TEST"),
    )
    jobs = (JobKind("file", "File and send", _file),)
    watch_every = 30.0
    claims_drops = True

    def _plan(self, host: Host, path: str, is_dir: bool, key: str) -> Proposal:
        music = str(host.settings.get("music") or "") or "its music folder (set it in Settings)"
        name = Path(path).name if is_dir else zips.folder_name(path)
        dest = str(Path(music) / name) if host.settings.get("music") else music
        first = (
            Step("copy", f"Copy the folder {name}", path, dest)
            if is_dir
            else Step("extract", f"Extract {Path(path).name}", path, dest)
        )
        return Proposal(
            key=key,
            title=name,
            summary=f"{name}: filed into {music} and sent",
            steps=[
                first,
                Step("tag", "Keep its titles, track numbers and loudness frames; explicit songs get (Explicit)"),
                Step("send", "Send it to the iPod"),
            ],
            kind="file",
            params={"src": path},
        )

    def claim(self, host: Host, drop: Drop) -> list[tuple[DropItem, Proposal | None]]:
        out: list[tuple[DropItem, Proposal | None]] = []
        for it in drop.items:
            if it.kind in ("zip", "folder") and it.name.upper().startswith(PREFIX):
                out.append((it, self._plan(host, it.path, it.kind == "folder", f"drop|{it.path}")))
        return out

    def watch(self, host: Host) -> list[Proposal]:
        folder = str(host.settings.get("watch") or "")
        if not folder:
            return []
        out = []
        for seen in host.folder_watch("watch", folder, ("example*.zip",)).look():
            if not host.known(seen.key):
                out.append(self._plan(host, seen.path, False, seen.key))
        return out

    def album_policy(
        self, folder: Path, album_artist: str | None, settings: Mapping[str, object]
    ) -> AlbumPolicy | None:
        mine = album_artist is not None and album_artist == settings.get("album_artist")
        return POLICY if mine or _under(folder, str(settings.get("music") or "")) else None

    def status(self, host: Host) -> Status:
        folder = str(host.settings.get("watch") or "")
        needs = () if host.settings.get("music") else ("Set its music folder in Settings, Example.",)
        return Status(line=f"Watching {folder}" if folder else "Not watching a folder", needs=needs)
