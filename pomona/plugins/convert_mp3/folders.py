"""Where things go, and moving them, the way Pomona does elsewhere (pomona/core/fsutil.py):

  - the MP3s are made in a temporary folder in the MP3 folder (its name starts with a dot, so Activity's new albums
    leave it out), a sibling of the album folder they become, renamed into place in one step only once every song is
    made and checked. It never goes over a folder that
    is there: the next free "name (2)" is taken, as an extracted zip does (fsutil.rename_new);
  - the album folder the songs came from then moves whole (its songs and its other files: cue sheets, logs, scans)
    into _to_delete beside it (fsutil.to_delete_dir: <its parent>/_to_delete/<its name>), never deleted, again under
    the next free name when that is taken.

A folder that can't move whole without taking more than an album with it is refused before anything is made: the top
of a drive, the user's own folder or one directly in it (Downloads, Music), one of the music folders, the incoming
and done folders, and any folder holding the MP3 folder."""

from __future__ import annotations

import filecmp
import os
import secrets
import shutil
from pathlib import Path

from ... import config
from ...core import fsutil

TEMP_PREFIX = ".pomona-convert-"


def _key(p: Path) -> str:
    return os.path.normcase(os.path.abspath(p))


def _within(inner: Path, outer: Path) -> bool:
    a, b = _key(inner), _key(outer)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def why_not_movable(album: Path, dest: Path | None) -> str:
    """Why the album folder can't move to _to_delete whole ("" when it can): it would take more than an album."""
    home = Path.home()
    if album.parent == album:
        return f"{album} is the top of a drive"
    if _key(album) == _key(home) or _key(album.parent) == _key(home):
        return f"{album.name} is your user folder or one directly in it"
    if any(_key(album) == _key(r) for r in config.library_roots()):
        return f"{album.name} is one of your music folders"
    s = config.settings()
    if any(isinstance(f, str) and f and _key(album) == _key(Path(f)) for f in (s.get("file_from"), s.get("file_to"))):
        return f"{album.name} is your incoming or done folder"
    if dest is not None and _within(dest, album):
        return f"{album.name} holds the folder the MP3s go to"
    return ""


def planned(dest: Path, album: Path) -> Path:
    """Where the album's MP3s will be: dest/<its name>, or the next free "name (2)" when another folder has that name
    (the album folder itself, when it sits in dest, moves out of the way first)."""
    want = dest / album.name
    if not os.path.lexists(want) or _key(want) == _key(album):
        return want
    return fsutil.free_name(dest, album.name)


def make_temp(dest: Path) -> Path:
    """A new hidden folder in dest for an album's MP3s while they are made."""
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / f"{TEMP_PREFIX}{secrets.token_hex(4)}"
    tmp.mkdir()
    return tmp


def drop_temp(tmp: Path) -> None:
    """The temporary folder removed, with the MP3s made so far: only ever a folder make_temp made, never the songs'."""
    if tmp.name.startswith(TEMP_PREFIX):
        shutil.rmtree(tmp, ignore_errors=True)


def copy_mp3(src: Path, dest_folder: Path) -> Path:
    """An MP3 of the album copied as it is, and compared byte for byte. ValueError when the copy differs."""
    out = dest_folder / src.name
    shutil.copy2(src, out)
    if not filecmp.cmp(src, out, shallow=False):
        raise ValueError(f"{src.name}: its copy doesn't read back as the original")
    return out


def originals_away(album: Path) -> Path:
    """The album folder moved whole into _to_delete beside it (the next free name when that is taken). Returns where
    it went. ValueError when it can't move (a song open in another program, say): nothing has moved then."""
    bin_ = fsutil.to_delete_dir(album).parent
    made = not bin_.exists()
    try:
        bin_.mkdir(exist_ok=True)
        return fsutil.rename_new(album, bin_, album.name)
    except OSError as e:
        if made and bin_.is_dir() and not any(bin_.iterdir()):
            bin_.rmdir()  # the empty _to_delete it made just now: nothing has changed
        raise ValueError(
            f"{album.name} couldn't move to _to_delete ({type(e).__name__}: {e}): close any program using its files, "
            "then press Go again. Nothing was changed."
        ) from e


def into_place(tmp: Path, dest: Path, name: str) -> Path:
    """The finished MP3s' folder, renamed from its temporary name to the album's (or the next free one)."""
    return fsutil.rename_new(tmp, dest, name)
