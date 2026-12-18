"""The Archive plugin's jobs, on its own lane (a long copy to a NAS holds up no other plugin's job). Each looks at the
album again when it runs: what is there then is what it copies.

  archive.copy  a plan's Go for an album's first copy: placed again now (place.py), put together in a temporary folder
                and renamed into place (mirror.first), and the pair recorded with each file's size and SHA-256; a copy
                of it found there already under its own name (mirror.same_album) is brought in line instead
  archive.sync  a plan's Go for an album copied before: brought in line with this PC's folder (mirror.sync), the
                record kept as it goes, so one that stops part way records what it did

  archive.import  an album (or chosen songs) of the archive imported: copied to this PC's temporary folder (fetch.py),
                  recorded as a pair, and its send queued as a local album folder's would be (the rest follows the
                  send: staging.py); the lane is free for the next album's copy while that one sends. An album that
                  is still waiting on this PC from an earlier import (its copy there, every file this import wants in
                  it) is not copied again (18 Dec 2026): its send is still queued, so nothing is queued; else the copy
                  is sent again, and each older copy of the album that never sent is removed

Both wait while a send or a replace of the album's folder runs (its write-back rewrites the same files). When the
archive folder is out of reach (a NAS offline, away from home) a job copies nothing and fails nothing: it says so,
and the pair's tries are counted, so the look makes its plan again once the archive is back."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ... import jobs
from ...devices import main
from . import fetch, mirror, place, staging
from .pairs import Pair, Pairs, key, under

if TYPE_CHECKING:
    from ..runtime import JobContext

log = logging.getLogger(__name__)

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
    if pair.staged:
        raise ValueError(f"{pair.name} was imported from the archive: it is never copied to the archive as a new album")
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
        mirror.sync(pc, archive, pair.files, ctx.check, ctx.say, done, only_recorded=bool(pair.staged))
    except BaseException:
        kept = {**pair.files, **done.files}  # what it did before it stopped, recorded
        store.update(pair.id, files={k: v for k, v in kept.items() if k in done.files or k not in done.moved})
        raise
    store.update(
        pair.id, files=done.files, copied=time.time(), want="", note="", updated=pair.updated + len(done.copied)
    )
    if not done.copied and not done.moved:
        ctx.say(f"{pair.name}: its copy in the archive matches this PC's already")
    else:
        ctx.say(
            f"{pair.name}: {len(done.copied)} files copied and {len(done.moved)} moved to the archive's _to_delete; "
            "its copy in the archive matches this PC's"
        )
    return {"archive": str(archive), "copied": done.copied, "moved": done.moved}


def _reusable(store: Pairs, album: Path, wanted: dict[str, tuple[int, int]]) -> Pair | None:
    """The newest pair of this archive album that is still a temporary copy holding every file this import wants
    (recorded in the pair and on disk), or None."""
    best: Pair | None = None
    for p in store.all():
        if not p.staged or key(p.archive) != key(album) or not Path(p.pc).is_dir():
            continue
        if not all(rel in p.files and (Path(p.pc) / rel).is_file() for rel in wanted):
            continue
        if best is None or p.added > best.added:
            best = p
    return best


def _send_of(ctx: JobContext, pair: Pair) -> jobs.Job | None:
    """The queued, waiting or running send of the pair's copy, if there is one."""
    for j in ctx.runtime.manager.list_jobs():
        if j.kind == "send" and j.state in jobs.ACTIVE and key(str(j.params.get("folder") or "")) == key(pair.pc):
            return j
    return None


def _drop_older(ctx: JobContext, store: Pairs, keep: Pair) -> None:
    """Every other copy of the same archive album that never sent and that nothing needs removed: nothing of it
    reached the iPod or the archive, and the newer import carries the album on."""
    for p in store.all():
        if p.id == keep.id or not p.staged or key(p.archive) != key(keep.archive) or p.sent:
            continue
        if staging.pending(ctx.host, p):
            continue
        try:
            staging.remove(ctx.host.state_dir, p.staged)
        except OSError as e:
            log.warning(
                "%s: an older temporary copy couldn't be removed (%s: %s); it is kept", p.name, type(e).__name__, e
            )
            continue
        store.remove(p.id)
        log.info("%s: an older temporary copy of the album, never sent, was removed (%s)", p.name, p.staged)


def import_(ctx: JobContext) -> dict[str, object]:
    """archive.import: an album of the archive (params "folder", and "files": songs of it, by name) copied to a
    temporary folder on this PC and sent to the iPod the plan names. The copy is the plugin's own (fetch.py); the send
    is the normal import of a local folder, so its checks, cleanups and other plugins' hooks all run (nothing is special
    for any album); what it changes is written back to the copy, and from there to the archive (look.py, staging.py)."""
    from . import folder_of

    store = Pairs(ctx.host.state_dir)
    root, album = folder_of(ctx.settings), Path(str(ctx.params.get("folder") or ""))
    songs = [str(f) for f in ctx.params.get("files") or []]
    if root is None:
        raise ValueError("No archive folder is set: set it in the Archive plugin's settings")
    if key(album) == key(root) or not under(album, root):
        raise ValueError(f"{album} is not inside the archive folder: only the archive's albums are imported here")
    if not root.is_dir() or not album.is_dir():
        raise ValueError(f"the archive isn't reachable now ({album} can't be read): nothing was copied")
    wanted = fetch.wanted(album, songs)
    title = f"Import {album.name} from the archive"
    have = _reusable(store, album, wanted)
    if have is not None:
        queued = _send_of(ctx, have)
        if queued is not None:
            now = "is sending now" if queued.state == "running" else f"its send waits for {main.label(queued.udid)}"
            ctx.say(f"{album.name} is being imported already: {now}")
            return {"copy": have.pc, "files": 0, "send": queued.id, "already": True}
        ctx.say(f"{album.name}: using the copy already on this PC from the earlier import")
        sent = ctx.send(have.pc, files=songs or None, title=title)
        uid = getattr(ctx.runtime.manager.get_job(int(str(sent.get("id")))), "uid", "")
        store.update(
            have.id,
            send_uid=uid,
            note="",
            line=f"Imported {have.name} from the archive: using the copy on this PC, now sending",
        )
        _drop_older(ctx, store, have)
        return {"copy": have.pc, "files": 0, "send": sent.get("id"), "reused": True}
    ctx.say(f"Importing {album.name} from the archive: copying it to this PC first")
    where = fetch.staging_dir(ctx.host.state_dir, ctx.job.uid)
    pc = where / album.name
    recs = fetch.copy_album(album, pc, wanted, ctx.check, ctx.say)
    try:
        pair = store.add_staged(pc, str(album), recs, str(where))
    except BaseException:
        staging.remove(ctx.host.state_dir, where)  # nothing is recorded: the copy is of no use
        raise
    try:
        sent = ctx.send(pc, files=songs or None, title=title)
    except BaseException:
        store.remove(pair.id)
        staging.remove(ctx.host.state_dir, where)  # nothing was sent: the copy is of no use
        raise
    uid = getattr(ctx.runtime.manager.get_job(int(str(sent.get("id")))), "uid", "")
    store.update(pair.id, send_uid=uid, line=f"Imported {pair.name} from the archive: copied to this PC, now sending")
    return {"copy": str(pc), "files": len(recs), "send": sent.get("id")}
