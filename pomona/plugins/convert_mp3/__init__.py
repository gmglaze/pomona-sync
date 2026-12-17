"""Convert to MP3, one of Pomona's own plugins (id "convert"): an album dropped in another format (FLAC, WAV, AIFF,
ALAC or AAC, WMA, Ogg, Opus) becomes a 320 kbps MP3 album in the incoming folder, its originals move to _to_delete,
and it is sent as any dropped album is (5 Dec 2026: Pomona took MP3 albums only, and skipped a FLAC folder as "no mp3
album in it").

  formats.py  the formats it takes, by ending, and which are lossy (a .m4a, .wma or .oga's header says)
  albums.py   the album folders in a drop, as a drop of MP3s finds them, from their listings
  plan.py     the MP3 folder, and the plan (Proposal) a drop makes, waiting for Go
  source.py   a song read with mutagen: its length, rate and channels, and the tags it carries over
  (core/mp3encode.py: ffmpeg, the command for a 320 kbps MP3 and running it, and the check of its audio; moved there
  on 17 Dec 2026 so Store purchases makes the MP3 of a bought song the same way)
  carry.py    the carried tags and cover written as ID3v2.3, and read back
  verify.py   the check of each MP3: every frame, 320 kbps, its rate, its length, its tags and cover
  folders.py  the temporary folder, the MP3s' folder renamed into place, the originals moved to _to_delete
  job.py      its one job, convert.convert

It claims a dropped folder (or a folder of album folders) only when it holds songs to convert: a folder of MP3s
alone goes on to the normal import. A plan waits for Go unless the owner lets its drops go straight through (the
framework's drop setting). Nothing is ever deleted, and ffmpeg is never downloaded: Pomona uses the one it finds."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...core import mp3encode as encode
from ...jobs import mp3tools
from ..base import Drop, DropItem, JobKind, Params, Plugin, Proposal, Setting, Status
from . import albums, plan

if TYPE_CHECKING:
    from ..runtime import Host, JobContext


def _convert(ctx: JobContext) -> dict[str, object]:
    from . import job

    ff = mp3tools.find()
    if ff is None:
        raise ValueError(mp3tools.NO_FFMPEG)
    return job.run(ctx, ff)


def _songs(p: Params) -> int:
    n = p.get("songs")
    return n if isinstance(n, int) and not isinstance(n, bool) else 0


def _ipod(udid: str) -> str:
    from ...devices import main

    return main.label(udid) if udid else "the iPod"


class ConvertMp3(Plugin):
    id = "convert"
    name = "Convert to MP3"
    description = (
        "Albums you drop in other formats (FLAC, WAV, AIFF, ALAC or AAC, WMA, Ogg, Opus) become 320 kbps MP3 albums in "
        "your MP3 folder (the incoming folder, with Auto-import on), tags and cover included, and are sent like any "
        "album. The originals go to _to_delete. "
        "Needs ffmpeg."
    )
    part_of_pomona = True
    claims_drops = True
    # A drop converts straight away (13 Dec 2026): the originals are kept in _to_delete and every MP3 is checked, so
    # there is nothing to approve. Settings, Plugins, Convert to MP3: Act on drops without asking, off to see each plan.
    drop_go_default = True
    settings = (
        Setting(
            "folder",
            "MP3 folder",
            "Where the converted albums go. Empty: the incoming folder, while Auto-import is on (Settings, "
            "Auto-import).",
            "music_folder",
            "",
        ),
    )
    jobs = (JobKind("convert", "Convert to MP3", _convert, lane="convert", songs=_songs),)

    def claim(self, host: Host, drop: Drop) -> list[tuple[DropItem, Proposal | None]]:
        """A dropped folder whose albums have songs to convert, with its plan; anything else goes on."""
        out: list[tuple[DropItem, Proposal | None]] = []
        dest = plan.destination(host.settings)
        for item in drop.items:
            if item.kind != "folder":
                continue
            found = albums.find(Path(item.path))
            if albums.to_convert(found):
                out.append((item, plan.proposal(Path(item.path), found, dest, _ipod(drop.udid))))
        return out

    def status(self, host: Host) -> Status:
        dest = plan.destination(host.settings)
        needs = [plan.SET_FOLDER] if dest is None else []
        if mp3tools.find() is None:
            needs.append(mp3tools.NO_FFMPEG)
        where = f"into {dest}" if dest else "once it has a folder for them"
        return Status(
            line=f"Converts albums dropped in other formats to {encode.BITRATE} kbps MP3, {where}", needs=tuple(needs)
        )
