"""Keep explicit: a song the listener decided stays explicit, with no clean version, is marked EXPLICIT where it is.

The owner's tagging rule: an explicit track carries EXPLICIT at the end of its title and in its file name, and
ITUNESADVISORY = 1 (a CLEAN version carries " CLEAN" and 2; any other track none). Two places mark a song:

  - Keep explicit in the listening queue (service.decide records it, the explicit_mark job calls mark_track): the
    song's title and name get EXPLICIT and its advisory 1 (install.tag_explicit, install.explicit_name), written with
    tagwriteback.rewrite: the old tags backed up in the job's tag backup folder, the file swapped in atomically and
    read back, so `pomona restore-tags <job uid>` puts the old tags and name back;
  - a clean version made (install.install): the original is marked the same way before it moves to _to_delete.

A song whose words were all decided Not explicit gets no marker. Marking changes only tags, so the record (named by
the audio's SHA-256) stays the song's, and it is pointed at the new name. The next send of the album puts the new
title on the iPod and sets the iPod's own explicit flag from it (plan.content_rating, an in-place update)."""

import time
from pathlib import Path
from typing import TypedDict

from ..core import tagwriteback
from . import install
from .record import Store, TrackRecord


class Marked(TypedDict):
    file: str  # where the song is now
    changed: bool  # False: it carried EXPLICIT and ITUNESADVISORY 1 already


def mark_track(store: Store, rec: TrackRecord, backup_dir: Path, job: str | None = None) -> Marked:
    """Mark a track kept explicit: its file checked against the record (the same audio), then its tags and name
    rewritten, and its record pointed at the new name and saved. job: the uid of the job whose tag backup folder
    backup_dir is. Raises ValueError, install.InstallError or OSError, with nothing written, for one it can't mark."""
    kept = rec.get("kept")
    if rec["state"] != "kept" or kept is None:
        raise ValueError(f"{rec['name']} is not kept explicit")
    src = Path(rec["file"])
    data = src.read_bytes()
    if tagwriteback.audio_sha(data) != rec["sha"]:
        raise ValueError(f"{src.name}'s audio changed since it was scanned; scan it again")
    after = install.tag_explicit(data, src.name)
    target = src.with_name(install.explicit_name(src.name))
    changed = after != data or target != src
    if changed:
        tagwriteback.rewrite(backup_dir, src, data, after, target)
    kept["marked"], kept["job"] = time.time(), job if changed else kept.get("job")
    rec.update({"file": str(target), "name": target.name, "note": None})
    if song := rec.get("song"):
        song["marker"] = "EXPLICIT"
    store.save(rec)
    return {"file": str(target), "changed": changed}
