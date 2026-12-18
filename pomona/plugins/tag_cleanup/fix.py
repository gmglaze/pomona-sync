"""Tag cleanup's one job, tags.fix: a listed song's title made what the owner picked (or typed) in the plugin's
Cleanup tab. The song is found again from its import and number (found.song), never from a path in the job's params;
only its title changes, every other frame, the cover and the audio checked unchanged, and the file is rewritten the
way the explicit pipeline marks a song (core/tagwriteback.rewrite: old tags backed up first under this job, so
`pomona restore-tags <job uid>` puts the old title back, the file swapped in atomically and read back). An album on
the iPod gets the new title with its next send: the tab offers Update the iPod (4 Dec 2026)."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from . import found, titles

if TYPE_CHECKING:
    from ...jobs import Job, Manager

MAX_TITLE = 250


def check_title(v: object) -> str:
    """A title the owner may give: text, 1 to MAX_TITLE characters, no control characters."""
    t = v.strip() if isinstance(v, str) else ""
    if not t or len(t) > MAX_TITLE or any(ord(c) < 32 for c in t):
        raise ValueError(f"the title must be 1 to {MAX_TITLE} characters, on one line")
    return t


def retitle(data: bytes, title: str) -> bytes:
    """The song's bytes with this title (TIT2), every other frame, the cover and the audio as they were (checked)."""
    from mutagen.id3 import ID3, TIT2, ID3NoHeaderError

    from ...core import tagclean, tagwriteback

    try:
        t = ID3(io.BytesIO(data))
    except ID3NoHeaderError:
        t = ID3()
    before = {k: repr(v) for k, v in t.items() if not k.startswith("TIT2")}
    t.setall("TIT2", [TIT2(encoding=3, text=title)])
    _, audio, tail = tagwriteback.split(data)
    buf = io.BytesIO(audio)
    tagclean._save_v23(t, buf, {k[:4] for k in t})
    out = buf.getvalue() + tail
    back = ID3(io.BytesIO(out))
    if tagclean._txt(back, "TIT2") != title:
        raise ValueError("the new title did not read back")
    if {k: repr(v) for k, v in back.items() if not k.startswith("TIT2")} != before:
        raise ValueError("changing the title would change its other tags")
    if tagwriteback.split(out)[1] != audio:
        raise ValueError("changing the title would change its audio")
    return out


def busy(manager: Manager | None, folder: str) -> bool:
    """Whether an import or a check of this folder is queued or running (it reads the songs the fix would write)."""
    import os

    from ... import jobs

    if manager is None:
        return False
    key = os.path.normcase(os.path.normpath(folder))
    for j in manager.list_jobs():
        f = str((j.params or {}).get("folder") or "")
        if (
            j.kind in ("send", "preview")
            and j.state in jobs.ACTIVE
            and f
            and os.path.normcase(os.path.normpath(f)) == key
        ):
            return True
    return False


def run(manager: Manager | None, job: Job) -> dict[str, object]:
    from ... import jobs
    from ...core import tagwriteback

    p = job.params
    uid, n, title = str(p.get("uid") or ""), p.get("n"), check_title(p.get("title"))
    got = found.song(uid, n) if isinstance(n, int) else None
    if got is None:
        raise ValueError("that song no longer waits for a title (fixed or kept already, or gone from its folder)")
    album, song, f = got
    from ..registry import kept

    if kept(f):
        raise ValueError("that song is in the archive: Pomona doesn't write there; the Archive plugin keeps it")
    if busy(manager, album["folder"]):
        raise ValueError("an import of this album is under way; try again once it has finished")
    job.tracks = 1
    data = f.read_bytes()
    after = retitle(data, title)
    tagwriteback.rewrite(jobs.tag_backup_dir(job), f, data, after)
    job.say(f"{f.name}: title {song['title']!r} -> {title!r}")
    if titles.leftover(title):
        job.say("the new title still has an underscore")
    return {"file": f.name, "was": song["title"], "title": title, "folder": album["folder"], "sent": album["sent"]}
