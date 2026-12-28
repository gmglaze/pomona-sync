"""Songs nothing could check for explicit words (26 Dec 2026: an album released the day before went onto the iPod with
no sign that neither Apple nor any published lyrics had been able to say anything about it). They are not flagged and
hold nothing up; the window says "Not checked", and Pomona looks again as Apple and the lyrics catch up.

A song is checked when one of these holds (explicit/albumchecks.py decides at import, look() afterwards): Apple's
match covers it; its lyrics were found (in a language Pomona has words for), or it is instrumental; it is marked
EXPLICIT or CLEAN (title, file name or ITUNESADVISORY); its album policy switches the lyrics check off; or a scan
found an explicit word and it is settled (kept or cleaned). A scan that heard nothing does not count, in any language:
it misses words (French ones in about 1 song of 3, the test of 26 Dec 2026).

Kept in <data>/explicit/unchecked.json (recordstore.py, as offers.py's), a record an album (offers.record_id): its
folder now, the songs not checked, how many songs it has, the import and the iPod it went to, the looks, and what a
look found. Looks are 1, 3, 7, 14, 21, 28, 42 and 56 days after the import, then no more (the record stays), and only
while the catalogue switch in Settings is on; they run one at a time on the plugin runtime's own thread. A song a
look finds explicit, or with strong words in its lyrics, goes under "found", and the plugin proposes sending the album
again (plans()): that import marks or flags it as it does any album, so nothing here writes a tag."""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ... import config
from ...core import albumask, albumcheck, albumfolder, catalog
from ...core.models import JSONObject, LocalTrack
from ..base import MAX_STEPS, MAX_TEXT, ActivityNote, Proposal, Step
from . import cleancheck, lyricscheck, offers, recordstore

if TYPE_CHECKING:
    from ..base import JobEnded
    from ..runtime import Host

log = logging.getLogger(__name__)

DAY = 86400.0
LOOK_DAYS = (1, 3, 7, 14, 21, 28, 42, 56)  # days after the import
MAX_ALBUMS = 500  # the oldest records are let go past this
MARKED = re.compile(r"\b(EXPLICIT|CLEAN)\b")
LINE = "Not checked for explicit words"
_lock = threading.RLock()


def file() -> Path:
    return config.DATA / "explicit" / "unchecked.json"


def load() -> dict[str, JSONObject]:
    """The records by id; {} for none, and for a file that can't be read now (which update() then leaves alone)."""
    got = recordstore.read(file())
    return got if got is not None else {}


def update(change: Any) -> Any:
    return recordstore.update(file(), _lock, MAX_ALBUMS, change)


def next_look(imported: float, now: float) -> float | None:
    """When to look again: the first of LOOK_DAYS after the import still to come, None when they are all past."""
    return next((t for d in LOOK_DAYS if (t := imported + d * DAY) > now), None)


def _key(p: object) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def switched_on() -> bool:
    return bool(config.rule_switches()["catalog"])


# ---- what counts as checked ---------------------------------------------------------------------------------------
def marked(t: LocalTrack) -> bool:
    """Whether a song says for itself whether it is explicit: EXPLICIT or CLEAN in its title or file name, or an
    ITUNESADVISORY of 1 or 2."""
    return bool(MARKED.search(f"{t['title']} {t['file']}")) or t.get("advisory") in (1, 2)


def settled(path: Path) -> bool:
    """Whether a scan of this song ended with an explicit word found and settled: kept explicit, or cleaned."""
    from .explicit import service

    return service.settled_with_words(path)


# ---- after an import ------------------------------------------------------------------------------------------------
def _song(x: Mapping[str, Any]) -> JSONObject:
    n = x.get("n")
    title, name = str(x.get("title") or ""), str(x.get("file") or "")
    out: JSONObject = {"n": n if isinstance(n, int) else None, "title": title, "file": name}
    if x.get("language"):  # its lyrics are in a language Pomona has no words for
        out["language"] = str(x["language"])
    return out


def job_ended(host: Host, job: JobEnded) -> None:
    """A send that ended well: the album's record made or brought up to date with the songs the import's checks
    couldn't check, or removed once a send of the whole album checked them all. A send of some files only changes
    what the record says about those files."""
    if not cleancheck.wants(job):
        return
    folder = cleancheck.folder_of(job)
    checks = job.result.get("checks")
    extra = checks.get("extra") if isinstance(checks, Mapping) else None
    mine = extra.get("explicit") if isinstance(extra, Mapping) else None
    got = mine.get("unchecked") if isinstance(mine, Mapping) else None
    if folder is None or got is None:
        return
    rep = job.result.get("tag_report")
    rep = rep if isinstance(rep, Mapping) else {}
    album = str(rep.get("album") or job.result.get("album") or "")
    album_artist = str(rep.get("album_artist") or job.result.get("album_artist") or "")
    if not album:
        return
    songs = [_song(x) for x in got if isinstance(x, Mapping)]
    params_files = job.params.get("files")
    sent = {Path(str(f)).name for f in params_files} if isinstance(params_files, (list, tuple)) else set()
    total = len(albumfolder.songs(folder)) if sent else len(rep.get("tracks") or ())
    udid = next((j.udid for j in host.runtime.manager.list_jobs() if j.uid == job.uid), "")
    note_import(folder, album, album_artist, songs, total, sent, job.uid, udid, time.time())


def note_import(
    folder: Path,
    album: str,
    album_artist: str,
    songs: list[JSONObject],
    total: int,
    sent: set[str],
    uid: str,
    udid: str,
    now: float,
) -> None:
    """The record after an import. sent: the file names a send of some files covered (empty: the whole album)."""
    rid = offers.record_id(album, album_artist)

    def go(recs: dict[str, JSONObject]) -> None:
        rec = recs.get(rid)
        old = list(rec.get("songs") or []) if rec else []
        keep = [s for s in old if Path(str(s.get("file"))).name not in sent] if sent else []
        merged = sorted([*keep, *songs], key=lambda s: (s["n"] is None, s["n"] or 0, s["file"]))
        if not merged:
            recs.pop(rid, None)
            return
        if rec is None:
            rec = recs[rid] = {"id": rid, "imported": now, "checked": None, "found": [], "error": "", "udid": udid}
            rec["next_check"] = next_look(now, now)
        elif {s["file"] for s in merged} - {s.get("file") for s in old}:  # songs it didn't have: the looks start over
            rec["imported"], rec["next_check"] = now, next_look(now, now)
        files = {s["file"] for s in merged}
        rec.update(
            folder=str(folder),
            album=album,
            album_artist=album_artist,
            songs=merged,
            total=max(total, len(merged)),
            uid=uid,
            udid=rec.get("udid") or udid,  # the iPod the first import went to
            found=[f for f in rec.get("found") or [] if f.get("file") in files and f.get("file") not in sent],
        )

    update(go)


def moved(old: Path, new: Path) -> None:
    """Its albums' folder repointed after filing moved it."""

    def go(recs: dict[str, JSONObject]) -> None:
        for r in recs.values():
            if _key(r.get("folder") or "") == _key(old):
                r["folder"] = str(new)

    update(go)


# ---- a look ---------------------------------------------------------------------------------------------------------
def _tracks(folder: Path) -> list[LocalTrack]:
    """The folder's songs as an import reads them, numbered 1 on when their numbers are missing or repeat."""
    local = albumcheck.local_tracks(folder)
    if any(t["n"] is None for t in local) or len({t["n"] for t in local}) != len(local):
        for i, t in enumerate(local, 1):
            t["n"] = i
    return local


def _find_track(song: Mapping[str, Any], local: list[LocalTrack]) -> LocalTrack | None:
    """The folder's track a record's song is now: by its file name, else by its number and title (a song renamed
    since, with EXPLICIT or CLEAN added)."""
    name = Path(str(song.get("file"))).name
    hit = next((t for t in local if Path(t["file"]).name == name), None)
    title = catalog.title_key(str(song.get("title")))
    return hit or next(
        (t for t in local if catalog.title_key(t["title"]) == title and song.get("n") in (None, t["n"])), None
    )


def look(rid: str, now: float | None = None) -> None:
    """Look at one album's songs not checked again: Apple's catalogue and the lyrics, both asked fresh. A song now
    checked leaves the record (no songs left: the record goes); one that may be explicit is noted under "found". An
    answer that couldn't be had (no network) doesn't use up a look: tried again in a day."""
    now = time.time() if now is None else now
    rec = load().get(rid)
    if rec is None or not rec.get("songs") or not switched_on():
        return
    folder = Path(str(rec.get("folder") or ""))
    if not folder.is_dir():  # skipped, the record kept
        _finish(rid, rec, now, {}, set(), retry=next_look(float(rec.get("imported") or 0), now) is not None)
        return
    try:
        cleared, found, unavailable = _check(folder, rec)
    except Exception as e:  # noqa: BLE001 - a look is optional: a damaged file or anything else is tried again later
        log.warning("%s couldn't be looked at again: %s: %s", folder.name, type(e).__name__, e)
        _finish(rid, rec, now, {}, set(), retry=True, error=f"{type(e).__name__}: {e}"[:300])
        return
    error = "Apple or the lyrics couldn't be reached" if unavailable else ""
    _finish(rid, rec, now, found, cleared, retry=unavailable, error=error)


def _check(folder: Path, rec: Mapping[str, Any]) -> tuple[set[str], dict[str, JSONObject], bool]:
    """(the files now checked, {file: what was found about it}, whether an answer couldn't be had)."""
    policy = _policy(folder, str(rec.get("album_artist") or ""))
    if not policy.lyrics:  # an album whose lyrics check is off is never listed
        return {str(s["file"]) for s in rec["songs"]}, {}, False
    known = {str(f.get("file")) for f in rec.get("found") or []}
    local = _tracks(folder)
    todo: list[tuple[str, LocalTrack]] = []
    cleared: set[str] = set()
    for s in rec["songs"]:
        name = str(s["file"])
        t = _find_track(s, local)
        if name in known or t is None:
            continue
        if marked(t) or settled(folder / t["file"]):
            cleared.add(name)
        else:
            todo.append((name, t))
    if not todo:
        return cleared, {}, False
    album_artist, album = str(rec.get("album_artist") or ""), str(rec.get("album") or "")
    cr = config.rules().get("catalog", {})
    ask = albumask.build(folder.name, album, album_artist, local)
    cat = None
    if ask:
        cat = catalog.lookup_album(
            ask["artist"],
            ask["album"],
            ask["queries"],
            config.CACHE,
            cr.get("country", "us"),
            ask["hints"],
            fresh=True,
        )
    unavailable = cat is not None and catalog.unavailable(cat)
    covered: Mapping[int, Any] = cat["tracks"] if cat and cat["ok"] else {}
    matched = albumcheck.matched_album(cat)
    various = album_artist.casefold() == catalog.VARIOUS_ARTISTS.casefold()
    found: dict[str, JSONObject] = {}
    for name, t in todo:
        e = covered.get(cast("int", t["n"]))  # numbered by _tracks
        r = None
        if config.rule_switches()["lyrics"]:
            artist = albumcheck.first_artist(t["artist"]) if various else album_artist
            r = lyricscheck.check(
                artist or albumcheck.first_artist(t["artist"]),
                e["title"] if e and e.get("title") else t["title"],
                str(matched["name"] or "") if matched else "",
                t["duration"],
                config.CACHE,
                fresh=True,
            )
            unavailable = unavailable or bool(r.get("error"))
        by = "Apple" if e and e.get("explicit_original") else "lyrics" if r and r.get("strong") else ""
        if by:
            found[name] = {"n": t["n"], "title": t["title"], "file": name, "by": by}
        elif e or (r and r.get("found") and not lyricscheck.unknown_words(r)):
            cleared.add(name)
    return cleared, found, unavailable


def _policy(folder: Path, album_artist: str) -> Any:
    """The album's policy as a send sees it."""
    from .. import registry

    return registry.album_policy(folder, album_artist)


def _finish(
    rid: str,
    looked: Mapping[str, Any],
    now: float,
    found: Mapping[str, JSONObject],
    cleared: set[str],
    retry: bool,
    error: str = "",
) -> None:
    """A look's outcome written into the record as it is now (an import may have changed it meanwhile)."""

    def go(recs: dict[str, JSONObject]) -> None:
        rec = recs.get(rid)
        if rec is None:
            return
        rec["songs"] = [s for s in rec.get("songs") or [] if s.get("file") not in cleared]
        files = {s.get("file") for s in rec["songs"]}
        if not files:
            del recs[rid]
            return
        old = [f for f in rec.get("found") or [] if f.get("file") not in found]
        rec["found"] = [f for f in [*old, *found.values()] if f.get("file") in files]
        rec["error"] = error
        if retry:
            rec["next_check"] = now + DAY
        else:
            rec["checked"] = now
            left = files - {f.get("file") for f in rec["found"]}
            rec["next_check"] = next_look(float(rec.get("imported") or 0), now) if left else None

    update(go)


# ---- the watch: looks that are due, and plans for what they found ---------------------------------------------------
def due(recs: Mapping[str, JSONObject], now: float) -> list[str]:
    return [
        k
        for k, r in recs.items()
        if r.get("songs") and isinstance(r.get("next_check"), (int, float)) and r["next_check"] <= now
    ]


def recheck(host: Host) -> None:
    """An album whose look is due is handed to the runtime's own thread, one at a time."""
    if not switched_on():
        return
    recs = load()
    for rid in due(recs, time.time()):
        host.submit(functools.partial(look, rid), f"unchecked|{rid}|{recs[rid]['next_check']}")
        break


def check_now(host: Host, rid: str) -> bool:
    """Check now, asked by the owner for one album: queued like the others."""
    return host.submit(functools.partial(look, rid), f"unchecked-now|{rid}|{int(time.time())}")


def _songs_word(n: int) -> str:
    return f"{n} song{'s' if n != 1 else ''}"


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."


def plans(host: Host) -> list[Proposal]:
    """A plan for each album a look found something in: send its folder again. One plan a finding (the songs found),
    so one skipped is not proposed again."""
    out = []
    for rid, rec in load().items():
        found, folder = rec.get("found") or [], Path(str(rec.get("folder") or ""))
        if not found or not folder.is_dir():
            continue
        digest = hashlib.sha256("|".join(sorted(str(f["file"]) for f in found)).encode()).hexdigest()[:24]
        key = f"recheck|{rid}|{digest}"
        if not host.known(key):
            out.append(_plan(key, rec, folder, found))
    return out


def _plan(key: str, rec: Mapping[str, Any], folder: Path, found: list[JSONObject]) -> Proposal:
    apple = [f for f in found if f.get("by") == "Apple"]
    n = len(apple or found)
    what = f"Apple marks {_songs_word(n)} explicit" if apple else f"{_songs_word(n)} may be explicit"
    steps = [
        Step("note", _clip(f"{f['title']}: {'Apple marks it explicit' if f['by'] == 'Apple' else 'strong lyrics'}"))
        for f in found[: MAX_STEPS - 1]
    ]
    steps.append(
        Step("send", "Send the album again: the import marks them EXPLICIT or flags them for the scan", str(folder))
    )
    return Proposal(
        key=key,
        title=_clip(f"Check {rec.get('album')} again: {what}"),
        summary="It couldn't be checked when it was imported.",
        steps=steps,
        kind="recheck",
        params={"folder": str(folder)},
        udid=str(rec.get("udid") or ""),
    )


# ---- what the window shows ------------------------------------------------------------------------------------------
def activity(host: Host) -> list[ActivityNote]:
    """A line for the import's row in Activity; nothing the owner must do."""
    out = []
    for rec in load().values():
        songs = rec.get("songs") or []
        if not songs or not rec.get("uid"):
            continue
        if all(s.get("language") for s in songs):
            names = " and ".join(sorted({str(s["language"]) for s in songs}))
            line = f"{LINE}: {_songs_word(len(songs))} in {names}, which Pomona doesn't know the words of yet"
        elif len(songs) >= int(rec.get("total") or 0):
            line = f"{LINE}: Apple doesn't list it and no lyrics are published yet"
        else:
            them = "it" if len(songs) == 1 else "them"
            line = f"{LINE}: {_songs_word(len(songs))}, Apple doesn't list {them} and no lyrics are published yet"
        out.append(ActivityNote(str(rec["uid"]), line))
    return out


def _scan_groups(folder: Path, songs: list[JSONObject]) -> list[JSONObject]:
    """The songs as the scan is asked for them: {folder, files} for each folder they are in (disc folders apart)."""
    where = {p.path.name: p.path for p in albumfolder.songs(folder)}
    groups: dict[str, list[str]] = {}
    for s in songs:
        name = Path(str(s.get("file"))).name
        if p := where.get(name):
            groups.setdefault(str(p.parent), []).append(name)
    return [{"folder": f, "files": files} for f, files in groups.items()]


def views() -> list[JSONObject]:
    """The records for the window, the newest import first; next_check None once no more looks are coming."""
    on = switched_on()
    out = []
    for rec in sorted(load().values(), key=lambda r: -float(r.get("imported") or 0)):
        songs = rec.get("songs") or []
        folder = Path(str(rec.get("folder") or ""))
        there = bool(rec.get("folder")) and folder.is_dir()
        out.append(
            {
                "id": rec.get("id"),
                "uid": rec.get("uid"),
                "folder": rec.get("folder"),
                "album": rec.get("album"),
                "album_artist": rec.get("album_artist"),
                "songs": songs,
                "total": rec.get("total") or len(songs),
                "next_check": rec.get("next_check") if on else None,
                "checked": rec.get("checked"),
                "found": rec.get("found") or [],
                "error": rec.get("error") or "",
                "scan": _scan_groups(folder, songs) if there else [],
            }
        )
    return out
