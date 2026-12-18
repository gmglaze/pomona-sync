"""The Archive plugin's look: which albums need a plan, and the plans. It runs from the plugin's watch (every
WATCH_EVERY seconds) and straight after a job it hears of (Plugin.job_ended), in two parts:

  due(host)    cheap, in the watcher's loop: whether a look is needed (a first copy waiting, a sync asked for, or,
               with Copy later changes on, a folder whose files differ from the record by name, size or time). It
               lists folders on this PC only: the archive, which may be a NAS out of reach, isn't touched here.
  plans(host)  the rest, on the runtime's own thread (Host.submit): whether the archive is reachable, each new album
               placed (place.py), each changed one compared with its copy (a file whose time alone changed is noted,
               not copied), and the plans for them (plan.py). Out of reach: no plan, and the next look tries again.

Albums another plugin owns (core/albumpolicy.py: a release that copies itself to the NAS) are left alone, and so is a
pair with a plan of its own waiting or under way. A temporary copy of an album imported from the archive (staged) is
none of that: it is brought in line with its archive folder once its send has passed (never before: the send is still
rewriting its tags), never copied as a new album, whoever owns the album; and each look ends by asking staging.py which
copies can go (due() says a look is needed while one has passed its send)."""

from __future__ import annotations

import functools
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import Proposal
from . import mirror, place, plan, staging
from .pairs import FIRST, SYNC, FileRec, Pair, Pairs

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)

WEEK = 7 * 86400.0  # a temporary copy this old with nothing pending is removed (staging.py)
WATCH_EVERY = 180.0  # seconds between looks (Plugin.watch_every)
KEY = "archive-look"  # Host.submit's key: one look at a time
_out_of_reach: dict[str, float] = {}  # archive folder -> since when the look has found it out of reach
_noted: dict[str, str] = {}  # pair id -> the genre map and its files when it was found waiting for its genre


def out_of_reach(root: Path) -> float:
    """Since when the last look found the archive folder out of reach (0: it didn't)."""
    return _out_of_reach.get(str(root), 0.0)


def _busy(host: Host) -> set[object]:
    """The pairs with a plan waiting for Go or under way."""
    return {p.params.get("pair") for p in host.proposals() if p.state in ("waiting", "approved")}


def _waits(pair: Pair, genres: object) -> bool:
    """Whether an album noted as waiting for its genre still waits: neither the genre map and chart folders (genres)
    nor its files changed since (a new genre tag changes its files' times)."""
    return _noted.get(pair.id) == _sig(genres, Path(pair.pc))


def _sig(genres: object, pc: Path) -> str:
    return f"{genres!r}|{sorted(mirror.listing(pc).items())!r}"


def _wanted(host: Host, pair: Pair, s: dict[str, object], busy: set[object]) -> str:
    """What an album needs a plan for now: FIRST (its first copy), SYNC (its copy brought up to date), or "" (none:
    a plan of its own is waiting or under way, its folder isn't on this PC, it waits for its genre, the switch for it
    is off, or the same plan was made already). Reads only this PC's folders."""
    pc = Path(pair.pc)
    if pair.id in busy or not pc.is_dir() or (pair.staged and not pair.sent):
        return ""
    if not pair.archive:
        waits = bool(pair.note) and _waits(pair, (s.get("genres"), s.get("charts")))
        return FIRST if s.get("after_import") is True and not waits and not host.known(plan.first_key(pair)) else ""
    now = mirror.listing(pc)
    later = s.get("later_changes") is True or pair.staged  # an import from the archive is always brought in line
    asked = pair.want == SYNC or (later and bool(mirror.changed(now, pair.files)))
    return SYNC if asked and not host.known(plan.sync_key(pair, now)) else ""


def due(host: Host) -> bool:
    """Whether a look is needed now (see the module's docstring): an album that needs a plan."""
    s, busy, now = host.settings, _busy(host), time.time()
    return any(
        _wanted(host, pair, s, busy) or (pair.staged and (pair.sent or now - pair.added > WEEK))
        for pair in Pairs(host.state_dir).all()
    )


def start(host: Host) -> bool:
    """A look on the runtime's own thread, unless one is waiting or running already."""
    return host.submit(functools.partial(plans, host), KEY)


def plans(host: Host) -> list[Proposal]:
    """The plans the albums need now (see the module's docstring)."""
    from . import folder_of

    root = folder_of(host.settings)
    if root is None:
        return []
    if not root.is_dir():
        _out_of_reach.setdefault(str(root), time.time())
        log.info("the archive folder %s is out of reach: its albums wait", root)
        return []
    _out_of_reach.pop(str(root), None)
    store, s, busy = Pairs(host.state_dir), host.settings, _busy(host)
    archive, genres = place.Archive(root), place.genre_map(s.get("genres"))
    charts = place.chart_map(s.get("charts"))
    out = []
    for pair in store.all():
        what = _wanted(host, pair, s, busy)
        album = place.summary(Path(pair.pc)) if what else None
        if album is None or (not pair.staged and host.album_policy(pair.pc, album.album_artist).owner):
            continue
        if not pair.staged and (what == FIRST or not Path(pair.archive).is_dir()):  # a copy gone: made again
            got = _first(host, store, pair, archive, genres, album.album_artist, charts)
        else:
            got = _sync(host, store, pair)
        if got is not None:
            out.append(got)
    staging.settle(host, store, busy)
    return out


def _first(
    host: Host,
    store: Pairs,
    pair: Pair,
    archive: place.Archive,
    genres: dict[str, str],
    artist: str,
    charts: list[tuple[str, list[str]]],
) -> Proposal | None:
    """The plan for an album's first copy (or for copying it again), or None: proposed already, or waiting for its
    genre (noted in the pair, which the plugin's status shows)."""
    if host.known(plan.first_key(pair)):
        return None
    pc = Path(pair.pc)
    comp = place.is_compilation(pc, artist)
    spot = place.where(archive, artist, place.genre_of(pc), genres, comp, name=pc.name, charts=charts)
    note = spot.why if isinstance(spot, place.Wait) else ""
    if note != pair.note:
        store.update(pair.id, note=note)
    if isinstance(spot, place.Wait):
        _noted[pair.id] = _sig((host.settings.get("genres"), host.settings.get("charts")), pc)
        return None
    _noted.pop(pair.id, None)
    now, there = mirror.listing(pc), spot.folder / pair.name
    have = mirror.listing(there) if there.is_dir() else {}
    return plan.first(pair, archive.root, spot, now, have if mirror.same_album(now, have) else None)


def differences(store: Pairs, pair: Pair, now: dict[str, tuple[int, int]]) -> tuple[list[str], list[str]]:
    """(the files to copy, the files to move to the archive's _to_delete) to bring an album's copy in the archive in
    line with the folder on this PC (now: its listing): a file new here or changed since the last copy, and a file the
    archive has that this folder hasn't. A file whose time alone changed is noted in the record, not copied. A
    temporary copy of an album imported from the archive holds only the files that were copied from it, so only
    one of those can be gone from it."""
    files = _times_noted(store, pair, now, mirror.changed(now, pair.files))
    have = mirror.listing(Path(pair.archive))
    todo = [rel for rel in sorted(now) if rel not in have or _stale(files.get(rel), now[rel])]
    away = set(have) & set(pair.files) if pair.staged else set(have)
    return todo, sorted(away - set(now))


def _sync(host: Host, store: Pairs, pair: Pair) -> Proposal | None:
    """The plan that brings an album's copy up to date (asked for: _wanted), or None: nothing changed but files'
    times (noted in the record), or proposed already."""
    now = mirror.listing(Path(pair.pc))
    todo, gone = differences(store, pair, now)
    if not todo and not gone:
        if pair.want:
            store.update(pair.id, want="")
        return None
    key = plan.sync_key(pair, now)
    return None if host.known(key) else plan.sync(pair, now, todo, gone)


def _stale(rec: FileRec | None, now: tuple[int, int]) -> bool:
    """Whether a file on this PC isn't the one last copied (by its size and time)."""
    return rec is None or (rec.size, rec.mtime_ns) != now


def _times_noted(store: Pairs, pair: Pair, now: dict[str, tuple[int, int]], differ: list[str]) -> dict[str, FileRec]:
    """The record, with the new time of each file whose content is as last copied (the same size and SHA-256): such
    a file isn't copied again, and its pair's record is saved with its time now."""
    files = dict(pair.files)
    for rel in differ:
        rec = files.get(rel)
        same = rec is not None and rel in now and rec.size == now[rel][0]
        if rec is not None and same and mirror.sha256(Path(pair.pc) / rel) == rec.sha256:
            files[rel] = FileRec(rec.size, rec.sha256, now[rel][1])
    if files != pair.files:
        store.update(pair.id, files=files)
        pair.files = files
    return files
