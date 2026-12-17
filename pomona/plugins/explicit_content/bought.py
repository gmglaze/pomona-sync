"""Clean versions the owner buys (17 Dec 2026, owner: "He clicks the $, buys it in iTunes (or on Amazon or another
store), and the clean song should then replace the explicit one in its album and on the iPod by itself"): this
plugin's answer to Store purchases' two hooks (Plugin.bought_song and join_bought; core/boughtsong.py). Store
purchases watches the folders, reads the store file, makes the MP3 and moves the store file afterwards; everything
about clean versions is here: matching against the records (offers.py), the tags, the names, the setting "When a clean
version arrives", the records and the offers.

answer (bought_song)  Is this bought song a version of an explicit song of an album the owner has? Cheap; it writes
  nothing.
  - rated explicit (Apple's rtng 1 or 4, or "[Explicit]" in its title or name): never taken;
  - an Apple purchase whose track id (cnID) is a stored offer's track id is that offer's song, exactly; one whose album
    id (plID) is a stored album offer's collection id is that clean album, and each of its songs is looked for in the
    album by title;
  - any other (an iTunes song rated clean with no stored offer, another store's song): matched to an explicit song of a
    recorded album by the rules of stores/matching.py: the same artist, the title without its EXPLICIT/CLEAN marker,
    feat. credit and edit labels, a length within its tolerance, and never a remix, live, acoustic, karaoke or cover
    version;
  - confirmed clean: the exact offer, a clean album's song, Apple's rtng 2, or the store's own marker in the title or
    the file name ("[Clean]", "(Clean)", "Clean Version", "Radio Edit"). A song that matches without being confirmed is
    taken only on the owner's say (BoughtUse.confirmed False).
  - only an album on this computer is changed: one only on the NAS (the archive folder), or no longer anywhere here, is
    left alone and the row says so. Pomona never changes anything on the NAS by itself.
join (join_bought)  Place the MP3 Store purchases made and checked, then the setting:
  - its tags are the album song's own, as tag_clean_copy takes them (install.tag_official_copy): " CLEAN",
    ITUNESADVISORY 2 and no POMONA_EDIT, the store file's tags and account fields never carried;
  - its name is a clean copy's name (install.clean_name), written crash-safe (.part, read back, renamed into place, read
    back again), and never over a file except Pomona's own clean edit, which is kept in _to_delete first (an official
    copy always replaces Pomona's own edit: two clean copies serve no purpose);
  - "replace" (the default): the explicit original moves to _to_delete marked EXPLICIT, as a clean edit's does, with its
    tags backed up; "keep": it stays, marked EXPLICIT (setting "When a clean version arrives");
  - the plugin's records: the song's track record no longer says a clean copy of Pomona's is at that path (the copy is
    in _to_delete now), and the album's offers stop showing (an official copy is in the folder) and are not looked
    for again."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ... import config
from ...core import catalog, fsutil, tagclean, tagwriteback
from ...core.boughtsong import ABSENT, ELSEWHERE, JOIN, PRESENT, BoughtSong, BoughtUse
from . import offers
from .explicit import install, pipeline, service
from .stores import matching

log = logging.getLogger(__name__)

# The store's own words for the cut, checked on the title and on the file's name. A bare word "clean" is a title's, so
# only a bracketed one, "Clean Version", "Radio Edit", or Pomona's own " CLEAN" in capitals at the end counts.
CLEAN_WORDS = re.compile(r"[\(\[]\s*(?:clean|radio edit|clean version)\s*[\)\]]|\bclean version\b|\bradio edit\b", re.I)
CLEAN_CAPS = re.compile(r"\sCLEAN$")
EXPLICIT_WORDS = re.compile(r"[\(\[]\s*explicit\s*[\)\]]|\bexplicit version\b", re.I)
EXPLICIT_CAPS = re.compile(r"\sEXPLICIT$")


def _texts(song: BoughtSong) -> tuple[str, str]:
    return song.title, Path(song.name).stem


def marked_explicit(song: BoughtSong) -> bool:
    """A song the store rates explicit (Apple's rtng 1 or 4), or that says so in its title or name: never joined."""
    return song.explicitness == "explicit" or any(
        EXPLICIT_WORDS.search(t) or EXPLICIT_CAPS.search(t) for t in _texts(song)
    )


def marked_clean(song: BoughtSong) -> bool:
    """A song the store marks clean: Apple's rtng 2, or its own marker in the title or the file's name."""
    return song.explicitness == "clean" or any(CLEAN_WORDS.search(t) or CLEAN_CAPS.search(t) for t in _texts(song))


# ---- an album's songs as its folder has them now ---------------------------------------------------------------------
@dataclass(frozen=True)
class AlbumSong:
    """A song file of an album folder: its title as tagged and without markers (base), its length and track, whether it
    is an explicit original, a clean copy, and whose: ours (Pomona's own edit) or official (a store's)."""

    file: Path
    title: str
    base: str
    seconds: float
    track: str
    explicit: bool
    clean: bool
    ours: bool

    @property
    def official(self) -> bool:
        return self.clean and not self.ours


def album_songs(folder: Path) -> list[AlbumSong]:
    """The songs of an album folder now (not in a _to_delete folder), from their tags: nothing is written."""
    from mutagen.id3 import ID3
    from mutagen.mp3 import MP3

    made: set[str] | None = None
    out: list[AlbumSong] = []
    try:
        files = sorted(f for f in folder.rglob("*.mp3") if fsutil.TO_DELETE not in f.relative_to(folder).parts)
    except OSError:
        return []
    for f in files:
        try:
            m = MP3(str(f), ID3=ID3)
        except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a damaged file; it is left out
            log.debug("tags of %s not read: %s", f.name, e)
            continue
        tags: Any = m.tags or {}
        title = str(tags["TIT2"].text[0]) if "TIT2" in tags and tags["TIT2"].text else ""
        adv = [str(x.text[0]) for x in tags.getall("TXXX:ITUNESADVISORY") if x.text] if hasattr(tags, "getall") else []
        clean = title.endswith(" CLEAN") or "2" in adv
        explicit = not clean and (title.endswith(" EXPLICIT") or "1" in adv)
        ours = False
        if clean:
            if made is None:
                made = _made_here()
            ours = bool(tags.getall(f"TXXX:{tagclean.EDIT_MARK}")) or pipeline.path_key(f) in made
        track = str(tags["TRCK"].text[0]) if "TRCK" in tags and tags["TRCK"].text else ""
        out.append(
            AlbumSong(
                f,
                title,
                matching.base_title(title),
                float(getattr(m.info, "length", 0) or 0),
                track.split("/")[0],
                explicit,
                clean,
                ours,
            )
        )
    return out


def _made_here() -> set[str]:
    """The paths of the clean copies the plugin's own records say it made."""
    try:
        return set(pipeline.made_index(service.store()))
    except Exception as e:  # noqa: BLE001 - an unreadable record folder must not hide a copy; the POMONA_EDIT mark tells
        log.debug("the plugin's records not read: %s", e)
        return set()


# ---- which album song it is ------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Hit:
    """A recorded album a bought song belongs to: its record, the song's base title, why, and whether the store's own
    ids say so (exact), and whether that makes it a confirmed clean version."""

    rec: Mapping[str, Any]
    base: str
    why: str
    exact: bool


def _num(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _by_apple(song: BoughtSong, recs: Mapping[str, Mapping[str, Any]]) -> Hit | None:
    """An iTunes purchase named by its Apple ids: a stored song offer's track id (cnID), or a stored album offer's
    collection id (plID)."""
    if song.store != "itunes" or not (song.apple_track or song.apple_album):
        return None
    for rec in recs.values():
        for o in rec.get("offers") or []:
            ids = o.get("ids") or {}
            if o.get("store") != "apple":
                continue
            if song.apple_track and o.get("kind") == "song" and _num(ids.get("track_id")) == song.apple_track:
                base = matching.base_title(str(o.get("song") or ""))
                return Hit(rec, base, f"Apple's own id for the clean version of {o.get('song')}", True)
    for rec in recs.values():
        if not song.apple_album:
            break
        ids = [
            _num((o.get("ids") or {}).get("collection_id")) for o in rec.get("offers") or [] if o.get("kind") == "album"
        ]
        if song.apple_album in ids:
            return Hit(
                rec,
                matching.base_title(song.title),
                f"a song of the clean album Apple sells ({rec.get('album')})",
                True,
            )
    return None


def _artist_ok(rec: Mapping[str, Any], song: BoughtSong) -> bool:
    mine = [str(rec.get("artist") or ""), str(rec.get("album_artist") or "")]
    theirs = [song.artist, song.album_artist]
    return any(catalog.artist_ok(a, b) for a in mine for b in theirs if a and b)


def _by_look(song: BoughtSong, recs: Mapping[str, Mapping[str, Any]]) -> Hit | None:
    """Any other song (rated clean without a stored offer, or from another store): the same artist, title and length as
    an explicit song of a recorded album, and not another cut of it (a remix, a live, acoustic or instrumental version,
    a karaoke or cover version). The album named like the bought song's wins."""
    base = matching.base_title(song.title)
    if not base or not song.seconds or catalog.COVER_VERSION.search(f"{song.title} {song.album}"):
        return None
    found: list[Hit] = []
    for rec in recs.values():
        if not _artist_ok(rec, song) or matching.other_edition(song.album, str(rec.get("album") or "")):
            continue
        for s in rec.get("explicit") or []:
            title = str(s.get("title") or "")
            if (
                matching.base_title(title) != base
                or abs(float(s.get("seconds") or 0) - song.seconds) > matching.TOLERANCE
            ):
                continue
            if matching.OTHER_EDITION.search(song.title) and not matching.OTHER_EDITION.search(title):
                continue
            found.append(Hit(rec, base, "the same artist, title and length", False))
    named = catalog.match_key(song.album)
    found.sort(key=lambda h: catalog.match_key(str(h.rec.get("album"))) != named)
    return found[0] if found else None


def find(song: BoughtSong, recs: Mapping[str, Mapping[str, Any]]) -> Hit | None:
    """The album a bought song belongs to, or None (a song rated explicit never does)."""
    if marked_explicit(song):
        return None
    return _by_apple(song, recs) or _by_look(song, recs)


def answer(song: BoughtSong, settings: Mapping[str, object]) -> BoughtUse | None:
    """Plugin.bought_song: whether the song is a version of one of the owner's explicit songs, and what joining does."""
    hit = find(song, offers.load())
    if hit is None:
        return None
    rec = hit.rec
    folder, album = Path(str(rec.get("folder") or "")), str(rec.get("album") or "")
    confirmed = hit.exact or marked_clean(song)

    def use(action: str, title: str, track: str = "", note: str = "") -> BoughtUse:
        return BoughtUse(action, folder, album, title, track, hit.why, confirmed, note)

    if not str(rec.get("folder") or "") or not folder.is_dir() or config.in_archive(folder):
        where = "only in the archive folder (the NAS, say)" if folder.is_dir() else "not on this computer"
        return use(
            ELSEWHERE, song.title, note=f"{album} is {where}, where Pomona changes nothing: the file was left alone"
        )
    mine = [s for s in album_songs(folder) if s.base == hit.base]
    if any(s.official for s in mine):
        return use(PRESENT, mine[0].title, mine[0].track, f"{album} has a clean version of it already")
    source = _source(mine)
    if source is None:
        if mine:  # a song of the album that was never explicit: the album has it
            return use(PRESENT, mine[0].title, mine[0].track, f"{album} has it already")
        return use(ABSENT, song.title, note=f"{album} has no song like it, so it was left where it is")
    return use(JOIN, catalog.MARKER.sub("", source.title).strip(), source.track)


def _source(mine: Iterable[AlbumSong]) -> AlbumSong | None:
    """The song whose tags the official copy takes: the explicit original while it is in the album, else Pomona's own
    clean edit of it."""
    mine = list(mine)
    for s in mine:
        if s.explicit:
            return s
    return next((s for s in mine if s.clean), None)


# ---- joining ---------------------------------------------------------------------------------------------------------
def _folder_key(p: object) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def join(
    song: BoughtSong,
    mp3: Path,
    use: BoughtUse,
    settings: Mapping[str, object],
    say: Callable[[str], object],
    backup_dir: Path,
) -> dict[str, object]:
    """Plugin.join_bought: see the module's docstring. ValueError, with nothing changed, when the album is not as the
    answer said (the song moved, an official copy arrived meanwhile)."""
    keep = settings.get("clean_arrives") == "keep"
    folder = Path(use.folder)
    base = matching.base_title(use.title)
    mine = [s for s in album_songs(folder) if s.base == base]
    if any(s.official for s in mine):
        say(f"{use.title}: the album has a clean version of it already")
        return {"placed": None, "already": True, "folder": str(folder), "album": use.album, "title": use.title}
    source = _source(mine)
    if source is None:
        raise ValueError(f"{use.title} is not in {folder.name} any more: nothing was changed")
    original = next((s for s in mine if s.explicit), None)
    edit = next((s for s in mine if s.clean and s.ours), None)
    where = service.policy().to_delete
    src_bytes = source.file.read_bytes()
    sha = tagwriteback.audio_sha(original.file.read_bytes()) if original else ""
    tagged = install.tag_official_copy(src_bytes, Path(mp3).read_bytes(), source.file.name)
    dst = (original.file if original else source.file).with_name(install.clean_name((original or source).file.name))
    if dst.exists() and (edit is None or _folder_key(dst) != _folder_key(edit.file)):
        raise ValueError(f"{dst.name} is in {folder.name} already: nothing was changed")
    edit_to = _write(dst, tagged, edit.file if edit else None, where, say)
    say(f"{use.title}: placed {dst.name}")
    original_to = ""
    if original is not None:
        original_to = _original(original.file, keep, where, backup_dir, say)
    elif edit is not None:
        say(f"{use.title}: its explicit original is in _to_delete already")
    _records(dst, sha, edit, edit_to, original_to, song)
    _offers(folder)
    return {
        "placed": str(dst),
        "folder": str(folder),
        "album": use.album,
        "title": use.title,
        "track": source.track,
        "original": ("kept" if keep else "moved") if original else "gone",
        "original_to": original_to,
        "edit_to": edit_to,
        "store": song.store,
    }


def _write(dst: Path, tagged: bytes, edit: Path | None, where: str, say: Callable[[str], object]) -> str:
    """The official copy written crash-safe: to <name>.part, read back, renamed into place, read back again. Pomona's
    own clean edit at that name is kept in _to_delete first (as replace_clean keeps a replaced copy); the returned path
    is where it went ("" when there was none)."""
    kept = ""
    part = dst.with_name(dst.name + ".part")
    try:
        fsutil.atomic_write_bytes(part, tagged)
        if not install.reads_back(part, tagged):
            raise ValueError(f"{part.name} does not read back as written")
        if edit is not None:
            old = edit.read_bytes()
            to = install.replaced_name(dst, where)
            to.parent.mkdir(parents=True, exist_ok=True)
            fsutil.atomic_write_bytes(to, old)
            if not install.reads_back(to, old):
                raise ValueError(f"{to.name} does not read back as the copy it keeps")
            kept = str(to)
            say(f"{dst.name}: Pomona's own clean edit is in _to_delete")
        fsutil.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)
    if not install.reads_back(dst, tagged):
        raise ValueError(f"{dst.name} does not read back as written")
    return kept


def _original(src: Path, keep: bool, where: str, backup_dir: Path, say: Callable[[str], object]) -> str:
    """The explicit original: moved to _to_delete marked EXPLICIT, or (Keep both) marked EXPLICIT where it is. Where it
    is now."""
    data = src.read_bytes()
    marked = install.tag_explicit(data, src.name)
    name = install.explicit_name(src.name)
    if keep:
        target = src.with_name(name)
        install.mark_in_place(src, data, marked, target, backup_dir)
        say(f"{src.name}: kept in the album, marked EXPLICIT")
        return str(target)
    moved = install.to_delete_dir(src.parent, where) / name
    if moved.exists():
        raise ValueError(f"{moved} exists already: the explicit song was not moved")
    install.move_away(src, data, marked, moved, backup_dir)
    say(f"{src.name}: moved to _to_delete, marked EXPLICIT")
    return str(moved)


def _records(dst: Path, sha: str, edit: AlbumSong | None, edit_to: str, original_to: str, song: BoughtSong) -> None:
    """The track records: one that says Pomona made a clean copy at the path the official copy now has is pointed at
    where that copy went (so it no longer claims the new file), and the song's record (by its audio's SHA-256, sha: the
    original's) says where the original is now (kept in the album, or in _to_delete) and that a clean version bought
    from a store took its place."""
    st = service.store()
    found: dict[str, Any] = {}
    if edit is not None and (rec := pipeline.made_index(st).get(pipeline.path_key(edit.file))) is not None:
        found[rec["sha"]] = rec
    if sha and (rec := st.load(sha)) is not None:
        found[rec["sha"]] = rec
    for rec in found.values():
        out = rec.get("output")
        if out and pipeline.path_key(out["file"]) == pipeline.path_key(dst) and edit_to:
            out["file"] = edit_to
        if original_to:
            rec["file"], rec["name"] = original_to, Path(original_to).name
            if out:
                out["original_moved_to"] = original_to
        rec["bought"] = {"store": song.store, "file": str(dst), "at": time.time()}
        rec["state"], rec["note"] = "installed", f"a clean version bought from {song.store} took its place"
        st.save(rec)


def _offers(folder: Path) -> None:
    """The album's offers stop showing (an official copy is in its folder) and it is not looked for again once every
    explicit song of it has one."""

    def done(recs: dict[str, Any]) -> None:
        have = {t for t, how in offers.clean_copies(folder).items() if how == "official"}
        for r in recs.values():
            if _folder_key(r.get("folder") or "") == _folder_key(folder) and offers.covered(r, have):
                r["next_check"] = None

    offers.update(done)
