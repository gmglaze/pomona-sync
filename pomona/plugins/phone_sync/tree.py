"""What is on each side and what to copy: the files of the kept folders on this computer, the folder on a phone that
holds them, and the plan (new and changed files; files only on the phone are listed, never removed). Plain data and
plain functions, no phone and no adb: the copy job and the plan the window shows are both made here.

Paths in a listing are relative to the folder that holds the kept folders, "/"-separated and starting with a kept
folder's name ("Spin/Spin 139/01 First Light.mp3"). A phone's shared storage doesn't tell "Boxing" from
"BOXING", so names are matched without regard to case, and a file goes into the folder the phone already has under
whatever case it has it."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

AUDIO = (".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus")
IMAGES = (".jpg", ".jpeg", ".png")
COPIED = AUDIO + IMAGES  # what goes to a phone: the music and its covers (not booklets, backups or notes)
SAME_TIME = 2.0  # seconds: a phone's file this much older than the computer's, or more, is out of date
STORAGE = "/sdcard"  # a phone's shared storage, as adb names it
DEFAULT_ROOT = "Music/Gym"  # where the folders go on a phone that holds none of them yet


@dataclass(frozen=True)
class FileInfo:
    size: int
    mtime: float


def skipped(name: str) -> bool:
    """A folder or file never copied: hidden ones, and folders Pomona and its plugins keep beside the music
    (_to_delete, _bpm_backup)."""
    return name.startswith((".", "_"))


def local_files(source: Path, folders: Sequence[str]) -> dict[str, FileInfo]:
    """The music and covers in the kept folders under source, by path relative to source. A kept folder that isn't
    there is left out (missing_folders names it)."""
    out: dict[str, FileInfo] = {}
    for folder in folders:
        base = source / folder
        if not base.is_dir():
            continue
        for top, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if not skipped(d))
            here = Path(top).relative_to(source).as_posix()
            for name in files:
                if skipped(name) or not name.lower().endswith(COPIED):
                    continue
                try:
                    st = os.stat(os.path.join(top, name))
                except OSError:
                    continue  # gone since the folder was listed
                out[f"{here}/{name}"] = FileInfo(st.st_size, st.st_mtime)
    return out


def missing_folders(source: Path, folders: Sequence[str]) -> list[str]:
    return [f for f in folders if not (source / f).is_dir()]


@dataclass(frozen=True)
class Root:
    """The folder on a phone that holds the kept folders: its path in the phone's storage ("Music/Gym") and which of
    them it holds already."""

    rel: str
    holds: tuple[str, ...]


def find_root(dirs: Iterable[str], folders: Sequence[str], storage: str = STORAGE) -> Root | None:
    """The folder on the phone that holds the most of the kept folders (the shallowest of equals), from the phone's
    folders (full paths under storage); None when none holds any. The storage itself counts as a folder."""
    want = {f.casefold(): f for f in folders}
    holding: dict[str, set[str]] = {}
    for full in dirs:
        d = full.rstrip("/")
        if not d.startswith(storage + "/"):
            continue
        parent, _, name = d.rpartition("/")
        if name.casefold() in want:
            holding.setdefault(parent, set()).add(want[name.casefold()])
    if not holding:
        return None
    parent = min(holding, key=lambda p: (-len(holding[p]), p.count("/"), p.casefold()))
    rel = parent[len(storage) + 1 :] if parent != storage else ""
    return Root(rel, tuple(f for f in folders if f in holding[parent]))


@dataclass(frozen=True)
class Copy:
    rel: str  # where it comes from, relative to the source
    dest: str  # where it goes, relative to the phone's folder: rel, in the case the phone's folders already have
    size: int
    why: Literal["new", "changed"]


@dataclass
class Plan:
    copies: list[Copy] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)  # files only on the phone (never removed)
    same: int = 0  # files already on the phone as they are here

    @property
    def bytes(self) -> int:
        return sum(c.size for c in self.copies)

    def digest(self) -> str:
        """Names this plan: the same files to copy give the same name, so a plan skipped isn't proposed again until
        something changes."""
        h = hashlib.sha256()
        for c in self.copies:
            h.update(f"{c.rel}\0{c.size}\0".encode())
        return h.hexdigest()[:16]


def _dest(rel: str, have: Mapping[str, str]) -> str:
    """rel with each folder the phone already has spelled as the phone spells it."""
    parts = rel.split("/")
    out: list[str] = []
    for i, part in enumerate(parts[:-1]):
        prefix = "/".join(parts[: i + 1]).casefold()
        out.append(have[prefix].rpartition("/")[2] if prefix in have else part)
    return "/".join([*out, parts[-1]])


def plan(local: Mapping[str, FileInfo], phone: Mapping[str, FileInfo]) -> Plan:
    """What to copy so the phone has every file here: a file it lacks, or has with another size, or older by
    SAME_TIME or more. A file only on the phone stays (Plan.extra)."""
    on_phone = {k.casefold(): v for k, v in phone.items()}
    folders: dict[str, str] = {}  # every folder of the phone's files, by its name in any case
    for k in phone:
        parts = k.split("/")
        for i in range(1, len(parts)):
            folders.setdefault("/".join(parts[:i]).casefold(), "/".join(parts[:i]))
    out = Plan()
    for rel in sorted(local, key=str.casefold):
        info, have = local[rel], on_phone.get(rel.casefold())
        if have is None:
            out.copies.append(Copy(rel, _dest(rel, folders), info.size, "new"))
        elif have.size != info.size or info.mtime >= have.mtime + SAME_TIME:
            out.copies.append(Copy(rel, _dest(rel, folders), info.size, "changed"))
        else:
            out.same += 1
    here = {k.casefold() for k in local}
    out.extra = sorted((k for k in phone if k.casefold() not in here), key=str.casefold)
    return out


def by_album(copies: Iterable[Copy]) -> list[tuple[str, int, int]]:
    """(folder, files, bytes) for each folder the copies go into, in order: an album's folder, as a rule
    ("Spin/Spin 139")."""
    out: dict[str, list[int]] = {}
    for c in copies:
        n = out.setdefault(c.rel.rpartition("/")[0], [0, 0])
        n[0] += 1
        n[1] += c.size
    return [(k, v[0], v[1]) for k, v in out.items()]


def size_text(n: int) -> str:
    """412 MB, 1.2 GB: what the window says."""
    if n >= 10**9:
        return f"{n / 10**9:.1f} GB"
    if n >= 10**6:
        return f"{round(n / 10**6)} MB"
    return f"{max(1, round(n / 1000))} KB" if n else "0 KB"


def files_text(n: int, what: str = "file") -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"
