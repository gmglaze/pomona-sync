"""The Archive plugin's jobs, on its own lane (a long copy to a NAS holds up no other plugin's job). Each looks at the
album again when it runs: what is there then is what it copies.

  archive.copy  a plan's Go for an album's first copy: placed again now (place.py), put together in a temporary folder
                and renamed into place (mirror.first), and the pair recorded with each file's size and SHA-256; a copy
                of it found there already under its own name (mirror.same_album) is brought in line instead
  archive.sync  a plan's Go for an album copied before: brought in line with this PC's folder (mirror.sync), the
                record kept as it goes, so one that stops part way records what it did

Both wait while a send or a replace of the album's folder runs (its write-back rewrites the same files). When the
archive folder is out of reach (a NAS offline, away from home) a job copies nothing and fails nothing: it says so,
and the pair's tries are counted, so the look makes its plan again once the archive is back."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import mirror, place
from .pairs import Pair, Pairs, key, under

if TYPE_CHECKING:
    from ..runtime import JobContext

HOLD_POLL = 2.0  # seconds between looks at a send of the same folder


def _pair(ctx: JobContext, store: Pairs) -> Pair:
    pair = store.get(ctx.params.get("pair"))
    if pair is None:
        raise ValueError("Pomona doesn't look after that album for the archive any more: nothing to do")
    return pair


def _archive(ctx: JobContext, store: Pairs, pair: Pair) -> Path | None:
    """The archive folder, or None when it is out of reach now (said, and the pair's tries counted)."""
    from . import folder_of

    root = folder_of(ctx.settings)
    if root is None:
        raise ValueError("No archive folder is set: set it in the Archive plugin's settings, then press Go again")
    if under(pair.pc, root):
        raise ValueError(f"{pair.name} is in the archive folder itself: nothing to copy")
    if root.is_dir():
        return root
    store.update(pair.id, tries=pair.tries + 1)
    ctx.say(f"the archive folder ({root}) isn't reachable now: nothing was copied, and the plan comes back once it is")
    return None


def _folder_of(params: dict[str, object]) -> str:
    """The album folder a send (its folder) or a replace (its file's folder) writes to: the album's, for one disc of
    an album of several."""
    if params.get("folder"):
        return str(place.album_root(str(params["folder"])))
    return str(place.album_root(Path(str(params["file"])).parent)) if params.get("file") else ""


def _hold_for_sends(ctx: JobContext, folder: Path) -> None:
    """Wait while a send or replace of this folder runs: its write-back rewrites the files this job reads."""
    said = False
    while True:
        busy = [
            j
            for j in ctx.runtime.manager.list_jobs()
            if j.kind in ("send", "replace") and j.state == "running" and key(_folder_of(j.params)) == key(folder)
        ]
        if not busy:
            return
        if not said:
            ctx.say(f"waiting for {busy[0].title} to finish: it writes to the same folder")
            said = True
        ctx.check()
        time.sleep(HOLD_POLL)


def first(ctx: JobContext) -> dict[str, object]:
    """archive.copy: an album's first copy into the archive."""
    store = Pairs(ctx.host.state_dir)
    pair = _pair(ctx, store)
    root = _archive(ctx, store, pair)
    if root is None:
        return {"waiting": True}
    if pair.archive and Path(pair.archive).is_dir():
        ctx.say(f"{pair.name} is in the archive already, at {pair.archive}: nothing to copy")
        return {"archive": pair.archive, "files": 0}
    pc = Path(pair.pc)
    album = place.summary(pc)
    if album is None:
        raise ValueError(f"{pc} has no MP3s now (or isn't there any more): nothing was copied")
    _hold_for_sends(ctx, pc)
    genres = place.genre_map(ctx.settings.get("genres"))
    comp = place.is_compilation(pc, album.album_artist)
    charts = place.chart_map(ctx.settings.get("charts"))
    spot = place.where(place.Archive(root), album.album_artist, place.genre_of(pc), genres, comp, pc.name, charts)
    if isinstance(spot, place.Wait):
        store.update(pair.id, note=spot.why)
        raise ValueError(f"{pair.name} waits: {spot.why}")
    ctx.say(spot.why[:1].upper() + spot.why[1:])
    there = spot.folder / pc.name
    if there.is_dir() and mirror.same_album(mirror.listing(pc), mirror.listing(there)):
        ctx.say(f"{pair.name} is in the archive already, at {there}: brought in line with this PC's, not copied again")
        adopted = store.update(pair.id, archive=str(there), files={})
        return _bring(ctx, store, adopted or pair, pc, there)
    final, files = mirror.first(pc, spot.folder, ctx.check, ctx.say)
    store.update(pair.id, archive=str(final), files=files, copied=time.time(), want="", note="")
    ctx.say(f"{pair.name}: {len(files)} files copied to {final}, each checked against this PC's")
    return {"archive": str(final), "files": len(files)}


def sync(ctx: JobContext) -> dict[str, object]:
    """archive.sync: an album's copy in the archive brought in line with this PC's folder."""
    store = Pairs(ctx.host.state_dir)
    pair = _pair(ctx, store)
    root = _archive(ctx, store, pair)
    if root is None:
        return {"waiting": True}
    archive, pc = Path(pair.archive), Path(pair.pc)
    if not pair.archive or not archive.is_dir():
        raise ValueError(f"{pair.name}'s copy isn't in the archive at {pair.archive} any more: nothing was changed")
    if not place.songs(pc):
        raise ValueError(f"{pc} has no MP3s now (or isn't there any more): the archive's copy is left as it is")
    _hold_for_sends(ctx, pc)
    return _bring(ctx, store, pair, pc, archive)


def _bring(ctx: JobContext, store: Pairs, pair: Pair, pc: Path, archive: Path) -> dict[str, object]:
    """The archive's copy (archive) brought in line with the album folder on this PC (mirror.sync), the record kept
    as it goes: one that stops part way records what it did."""
    done = mirror.Synced(files={})
    try:
        mirror.sync(pc, archive, pair.files, ctx.check, ctx.say, done)
    except BaseException:
        kept = {**pair.files, **done.files}  # what it did before it stopped, recorded
        store.update(pair.id, files={k: v for k, v in kept.items() if k in done.files or k not in done.moved})
        raise
    store.update(pair.id, files=done.files, copied=time.time(), want="", note="")
    if not done.copied and not done.moved:
        ctx.say(f"{pair.name}: its copy in the archive matches this PC's already")
    else:
        ctx.say(
            f"{pair.name}: {len(done.copied)} files copied and {len(done.moved)} moved to the archive's _to_delete; "
            "its copy in the archive matches this PC's"
        )
    return {"archive": str(archive), "copied": done.copied, "moved": done.moved}
