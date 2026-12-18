"""What a job that ended (Plugin.job_ended, API 3) means for the archive, read from its params and result alone:

sent     a send that put a whole album folder on an iPod and checked it (PASS, not a selection of its songs, not an
         update that found nothing to update) with its cleaned tags written back without a failure: the folder, where
         it is now (filing may have moved it to the done folder as the send ended), and its album artist (a send of
         chosen songs counts too when asked: an import from the archive sends its temporary copy that way)
cleaned  Make clean versions (explicit.clean) that installed CLEAN copies: the album folders it changed"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ..base import JobEnded

CLEAN = "explicit.clean"


def _map(v: object) -> Mapping[str, object]:
    return v if isinstance(v, Mapping) else {}


def _seq(v: object) -> tuple[object, ...]:
    return tuple(v) if isinstance(v, (list, tuple)) else ()


def sent(job: JobEnded, songs: bool = False) -> tuple[Path, str] | None:
    """(the album folder, its album artist) of a send of a whole album folder that ended well; None for any other.
    songs: a send of chosen songs of a folder counts too (the temporary copy of an import of chosen songs from the
    archive is sent that way, 17 Dec 2026)."""
    p, r = job.params, job.result
    if job.kind != "send" or job.state != "done" or job.verdict != "PASS":
        return None
    if (p.get("files") and not songs) or r.get("not_there") or not isinstance(p.get("folder"), str):
        return None
    if any(_map(w).get("error") for w in _seq(r.get("write_back"))):
        return None  # its tags aren't all written back: the folder isn't what was sent
    moved = _map(r.get("filed")).get("moved_to")
    folder = Path(moved if isinstance(moved, str) and moved else str(p["folder"]))
    rep = _map(r.get("tag_report")) or r
    artist = rep.get("album_artist")
    return folder, artist if isinstance(artist, str) else ""


def cleaned(job: JobEnded) -> list[Path]:
    """The album folders a Make clean versions job put CLEAN copies in (it ended done, any verdict)."""
    if job.kind != CLEAN or job.state != "done":
        return []
    out: dict[str, Path] = {}
    for x in _seq(job.result.get("installed")):
        f = _map(x).get("file")
        if isinstance(f, str) and f:
            out.setdefault(str(Path(f).parent), Path(f).parent)
    return list(out.values())
