"""Zip files of albums: what one holds, read from its directory alone (look), and extracting it safely (extract).

A zip holds an mp3 album when it has mp3s at its top, or in one top folder (stripped on the way out, so the songs
land directly in the folder named after the zip), or in several album folders (each one is an album). It is
extracted into a new folder named after the zip, in the incoming folder (Settings' file_from) or, when that isn't
set, Pomona's own unzipped folder (DATA/unzipped; destination() says which and why). The zip itself is never
changed or removed.

Safety, every entry checked before anything is written:
  - names: no absolute path, drive or UNC prefix, no "..", no characters Windows can't hold in a name, no device names
    (CON, NUL, ...), no name ending in a dot or a space, nothing over 200 characters a part (zip slip);
  - skipped: folders, links, __MACOSX and "._" entries, .DS_Store, Thumbs.db and desktop.ini, and a second entry whose
    name differs only in letter case (Windows would write it over the first);
  - limits: at most MAX_ENTRIES entries and MAX_TOTAL bytes in all, as the directory declares them, no entry that
    claims a compression ratio over MAX_RATIO, and no entry allowed to write more bytes than it declared (zip bombs);
    enough free space for all of it;
  - password-protected entries are refused;
  - written into a hidden temporary folder beside the destination, then renamed into place in one step, and never
    over an existing folder: when the zip's name is taken, the next free "name (2)", "name (3)" is used."""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import stat
import threading
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MAX_ENTRIES = 5000
MAX_TOTAL = 8 << 30  # 8 GiB: a large DJ pack, not a zip bomb
MAX_RATIO = 200  # declared size over compressed size, for entries above RATIO_FROM
RATIO_FROM = 1 << 20
MAX_PART = 200
SPARE = 64 << 20  # free space left over after extracting
CHUNK = 1 << 20
SKIP_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
TEMP_PREFIX = ".pomona-unzip-"


class ZipRefused(ValueError):
    """A zip Pomona won't extract; the message says why, in the user's words."""


@dataclass
class Look:
    """What a zip holds, from its directory: the entries that would be written (each as its parts, with the single
    top folder stripped), how many are songs, the album folders they make (relative parts; () for the top), and the
    bytes they declare. why: the reason it can't be extracted, or that it holds no album ("" when it can)."""

    path: str
    members: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = field(default_factory=list)
    songs: int = 0
    albums: list[tuple[str, ...]] = field(default_factory=list)
    total: int = 0
    skipped: int = 0
    why: str = ""

    @property
    def ok(self) -> bool:
        return not self.why and bool(self.albums)


def safe_parts(name: str) -> tuple[str, ...] | None:
    """An entry's name as path parts, or None when it isn't a plain relative path Windows can hold."""
    n = name.replace("\\", "/")
    if not n or n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = tuple(p for p in n.split("/") if p not in ("", "."))
    if not parts:
        return None
    for p in parts:
        if p == ".." or BAD_CHARS.search(p) or len(p) > MAX_PART or p != p.rstrip(" ."):
            return None
        if p.split(".")[0].lower() in RESERVED:
            return None
    return parts


def _skipped(parts: tuple[str, ...]) -> bool:
    return parts[0] == "__MACOSX" or any(p.startswith("._") for p in parts) or parts[-1].lower() in SKIP_NAMES


def _is_link(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _check(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x1:
        return "it is password-protected"
    if info.file_size > RATIO_FROM and info.file_size > MAX_RATIO * max(info.compress_size, 1):
        return f"{info.filename} claims to grow more than {MAX_RATIO} times: not extracted (it may be a zip bomb)"
    return ""


def _albums(members: list[tuple[zipfile.ZipInfo, tuple[str, ...]]]) -> list[tuple[str, ...]]:
    """The album folders the mp3s make: a folder with mp3s directly in it, never one inside another album."""
    homes = sorted({parts[:-1] for _, parts in members if parts[-1].lower().endswith(".mp3")}, key=len)
    out: list[tuple[str, ...]] = []
    for h in homes:
        if not any(h[: len(a)] == a for a in out):
            out.append(h)
    return sorted(out)


def look(path: str | Path) -> Look:
    """What the zip holds, from its directory only (never its contents). A zip that can't be read, or that breaks a
    rule, has why; one with no songs has no albums."""
    out = Look(str(path))
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
    except (OSError, zipfile.BadZipFile, ValueError) as e:
        out.why = f"it can't be read as a zip ({type(e).__name__})"
        return out
    if len(infos) > MAX_ENTRIES:
        out.why = f"it has more than {MAX_ENTRIES} entries"
        return out
    seen: set[str] = set()
    for info in infos:
        parts = safe_parts(info.filename)
        if info.is_dir() or _is_link(info) or (parts is not None and _skipped(parts)):
            out.skipped += 1
            continue
        if parts is None:
            out.why = f"it has an entry Pomona won't write: {info.filename[:80]!r}"
            return out
        key = "/".join(parts).casefold()
        if key in seen:
            out.skipped += 1
            continue
        seen.add(key)
        if why := _check(info):
            out.why = why
            return out
        out.members.append((info, parts))
        out.total += info.file_size
    _strip_top(out)
    out.songs = sum(1 for _, p in out.members if p[-1].lower().endswith(".mp3"))
    out.albums = _albums(out.members)
    if out.total > MAX_TOTAL:
        out.why = f"it would take more than {MAX_TOTAL >> 30} GB"
    return out


def _strip_top(out: Look) -> None:
    """One top folder holding everything: its contents go straight into the folder named after the zip."""
    tops = {p[0] for _, p in out.members}
    if len(tops) == 1 and all(len(p) > 1 for _, p in out.members):
        out.members = [(i, p[1:]) for i, p in out.members]


def folder_name(zip_path: str | Path) -> str:
    """The folder a zip extracts into: its name without .zip, made safe for Windows."""
    base = Path(zip_path).name
    stem = base[:-4] if base.lower().endswith(".zip") else base
    name = BAD_CHARS.sub("_", stem).rstrip(" .") or "Unzipped"
    if name.split(".")[0].lower() in RESERVED:
        name = f"_{name}"
    return name[:MAX_PART]


_cache: dict[str, tuple[tuple[int, int], Look]] = {}
_lock = threading.Lock()


def look_cached(path: str | Path) -> Look:
    """look(), kept while the zip's size and time stay the same (the New view looks every few seconds)."""
    try:
        st = os.stat(path)
    except OSError:
        return Look(str(path), why="it isn't there any more")
    sig = (st.st_size, st.st_mtime_ns)
    with _lock:
        hit = _cache.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    got = look(path)
    with _lock:
        _cache[str(path)] = (sig, got)
    return got


def destination() -> tuple[Path, str]:
    """Where a dropped zip is extracted, and why there: the incoming folder (Settings' file_from) when it is set and
    there, else Pomona's own unzipped folder (an album needs a home on disk: the tag write-back and filing use it)."""
    from . import config

    inc = str(config.settings().get("file_from") or "")
    if inc and os.path.isdir(inc):
        return Path(inc), "the incoming folder"
    return config.UNZIPPED, "Pomona's unzipped folder (set an incoming folder in Settings to extract zips there)"


def _free_name(parent: Path, name: str) -> Path:
    for i in range(1, 1000):
        cand = parent / (name if i == 1 else f"{name} ({i})")
        if not os.path.lexists(cand):
            return cand
    raise ZipRefused(f"{parent} already has {name} and 998 more of that name")


def extract(
    zip_path: str | Path,
    parent: Path,
    log_line: Callable[[str], object] = print,
    cancelled: Callable[[], bool] = lambda: False,
) -> Path:
    """Extract the zip into a new folder in parent (named after it; the next free name when that is taken). Returns
    the folder. ZipRefused (nothing written) for a zip the rules refuse or that holds no album; OSError if writing
    fails (the temporary folder is removed)."""
    lk = look(zip_path)
    if lk.why:
        raise ZipRefused(f"{Path(zip_path).name}: {lk.why}")
    if not lk.albums:
        raise ZipRefused(f"{Path(zip_path).name} has no mp3 album in it")
    parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(parent).free
    if free < lk.total + SPARE:
        raise ZipRefused(f"not enough free space in {parent}: {lk.total >> 20} MB needed, {free >> 20} MB free")
    tmp = parent / f"{TEMP_PREFIX}{secrets.token_hex(4)}"
    tmp.mkdir()
    try:
        with zipfile.ZipFile(zip_path) as z:
            for i, (info, parts) in enumerate(lk.members):
                if cancelled():
                    raise ZipRefused("cancelled")
                _write_member(z, info, tmp.joinpath(*parts))
                if (i + 1) % 50 == 0:
                    log_line(f"extracted {i + 1} of {len(lk.members)} files")
        final = _rename_into_place(tmp, parent, folder_name(zip_path))
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    log_line(
        f"extracted {len(lk.members)} files ({lk.songs} songs, {lk.total >> 20} MB) into {final}"
        + (f"; {lk.skipped} entries skipped (folders, links, Mac extras)" if lk.skipped else "")
    )
    return final


def _write_member(z: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path) -> None:
    """One entry, written to a new file (never over one), at most the bytes it declared."""
    target.parent.mkdir(parents=True, exist_ok=True)
    left = info.file_size
    with z.open(info) as src, open(target, "xb") as dst:
        while chunk := src.read(min(CHUNK, left + 1)):
            left -= len(chunk)
            if left < 0:
                raise ZipRefused(f"{info.filename} holds more than it declares: stopped (it may be a zip bomb)")
            dst.write(chunk)


def _rename_into_place(tmp: Path, parent: Path, name: str) -> Path:
    for _ in range(5):
        final = _free_name(parent, name)
        try:
            os.rename(tmp, final)  # never os.replace: an existing folder is never written over
            return final
        except FileExistsError:
            continue  # taken meanwhile: the next free name
        except OSError:
            if os.path.lexists(final):
                continue  # Windows says "access denied" for a name that appeared meanwhile
            raise
    raise ZipRefused(f"couldn't find a free folder name for {name} in {parent}")


def album_dirs(root: Path, depth: int = 4) -> list[Path]:
    """The album folders in a folder (an extracted zip, or a folder dropped on the window): itself when it has mp3s
    directly in it, else the album folders under it, to depth levels."""
    from . import incoming

    if incoming._songs(root):
        return [root]
    return incoming.album_folders(root, depth)
