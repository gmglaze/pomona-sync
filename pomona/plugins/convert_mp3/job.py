"""convert.convert: a plan's Go. For each album folder of the plan, looked at again now (what is there now is what is
converted), in this order:

  1. everything that would stop it is checked before anything is made, for every album: the MP3 folder, two songs
     that would take one name, a folder that can't move whole, a song mutagen can't read, the room the MP3s need;
  2. each song becomes a 320 kbps MP3 in a temporary folder (core/mp3encode.py), gets its tags and cover (carry.py, the
     folder's image for a song with no cover of its own), and is checked (verify.py); the album's MP3s are copied as
     they are and compared. Cancel is honoured between songs, and leaves the album folder as it was (the MP3s made so
     far are removed with their temporary folder);
  3. once every song is made and checked, the album folder moves whole to _to_delete, and the MP3s' folder takes the
     album's name in the MP3 folder (folders.py);
  4. the new album is sent as Pomona's own import sends a drop (JobContext.send): to the iPod shown when it was
     dropped, its tags cleaned, checked against Apple's catalogue and for explicit songs on the way.

An album folder with MP3s only (one of several in a drop) is sent as it is."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from ...core import cover
from ...core.mp3encode import BITRATE
from . import albums, carry, folders, plan, source, verify

if TYPE_CHECKING:
    from ...core.mp3encode import Converter
    from ..runtime import JobContext

SPARE = 64 << 20  # bytes left free in the MP3 folder after an album's MP3s
PER_SECOND = BITRATE * 1000 // 8  # bytes an MP3 takes for each second of a song


def run(ctx: JobContext, ff: Converter) -> dict[str, object]:
    dest = plan.destination(ctx.settings)
    if dest is None:
        raise ValueError(plan.NO_FOLDER)
    todo = _albums_now(ctx)
    songs = _ready(todo, dest)
    done = []
    for a in todo:
        ctx.check()
        done.append(_convert(ctx, ff, a, songs[a.folder], dest) if a.convert else _as_is(ctx, a))
    return {"albums": done, "songs": sum(len(a.convert) for a in todo)}


def _albums_now(ctx: JobContext) -> list[albums.Album]:
    out = []
    for f in ctx.params.get("albums") or []:
        folder = Path(str(f))
        if not folder.is_dir():
            ctx.say(f"{folder.name} isn't there any more: left out")
            continue
        a = albums.look(folder)
        if a.songs:
            out.append(a)
        else:
            ctx.say(f"{folder.name} has no songs now: left out")
    if not out:
        raise ValueError("none of the plan's album folders has its songs there any more: nothing to convert")
    return out


def _ready(todo: list[albums.Album], dest: Path) -> dict[Path, list[source.Song]]:
    """Whatever would stop an album, found before anything is made (an album sent as it is is never moved): its
    problems (plan.problems), a song that can't be read, and the room for every album's MP3s. Returns each album's
    songs to convert, read."""
    songs: dict[Path, list[source.Song]] = {}
    for a in (a for a in todo if a.convert):
        if why := plan.problems(a, dest):
            raise ValueError(f"{a.name}: {why[0]}. Nothing was converted.")
        songs[a.folder] = [source.read(a.folder / n) for n in a.convert]
    need = sum(int(s.length * PER_SECOND) for got in songs.values() for s in got)
    need += sum((a.folder / n).stat().st_size for a in todo if a.convert for n in a.mp3s)
    free = shutil.disk_usage(dest).free
    if free < need + SPARE:
        raise ValueError(
            f"the MP3s need about {need >> 20} MB, and {dest} has {free >> 20} MB free. Nothing was converted."
        )
    return songs


def _folder_cover(folder: Path) -> source.Picture | None:
    f = cover.folder_image(folder)
    return source.picture_of(f) if f is not None else None


def _make(ctx: JobContext, ff: Converter, a: albums.Album, songs: list[source.Song], tmp: Path) -> None:
    """Each song made, tagged and checked in tmp, and the album's MP3s copied."""
    art = _folder_cover(a.folder)
    for i, song in enumerate(songs, 1):
        ctx.check()
        ctx.say(f"{a.name}: converting {i} of {len(songs)}, {song.path.name}")
        out = tmp / (song.path.stem + ".mp3")
        ff.convert(song.path, out, song.rate, song.channels)
        tags = source.with_cover(song.tags, art)
        carry.write(out, tags)
        verify.check(out, song, tags)
    for name in a.mp3s:
        ctx.check()
        folders.copy_mp3(a.folder / name, tmp)
    ctx.check()


def _convert(
    ctx: JobContext, ff: Converter, a: albums.Album, songs: list[source.Song], dest: Path
) -> dict[str, object]:
    tmp = folders.make_temp(dest)
    try:
        _make(ctx, ff, a, songs, tmp)
        moved = folders.originals_away(a.folder)
    except BaseException:
        folders.drop_temp(tmp)  # the MP3s made so far; the album folder is as it was
        raise
    try:
        final = folders.into_place(tmp, dest, a.name)
    except (OSError, ValueError) as e:
        raise ValueError(
            f"{a.name}: its MP3s are made and checked in {tmp}, but that folder couldn't take the album's name ({e}). "
            f"The originals are in {moved}."
        ) from e
    copied = f" and {plan.songs(len(a.mp3s))} copied" if a.mp3s else ""
    ctx.say(f"{a.name}: {plan.songs(len(songs))} converted to {BITRATE} kbps MP3 and checked{copied}, in {final}")
    ctx.say(f"{a.name}: the originals are in {moved}")
    try:
        sent = ctx.send(final)
    except ValueError as e:
        raise ValueError(f"{a.name}: its MP3s are in {final}, but it couldn't be sent: {e}") from e
    return {
        "folder": str(a.folder),
        "mp3s": str(final),
        "originals": str(moved),
        "songs": len(songs),
        "send": sent["id"],
    }


def _as_is(ctx: JobContext, a: albums.Album) -> dict[str, object]:
    ctx.say(f"{a.name} has MP3s only: sending it as it is")
    sent = ctx.send(a.folder)
    return {"folder": str(a.folder), "songs": 0, "send": sent["id"]}
