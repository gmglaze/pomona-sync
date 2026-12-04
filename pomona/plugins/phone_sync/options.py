"""Phone sync's settings: the folder to copy from, the folders in it each phone keeps, where they go on the phone, and
where adb is. Checked as they are saved and read back (Setting.validate)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..base import Setting

MAX_FOLDERS = 30
_BAD = re.compile(r'[\\:*?"<>|\x00-\x1f]')


def check_folders(v: object) -> str:
    """Names of folders, separated by commas: each a plain name (no path), at most MAX_FOLDERS."""
    if not isinstance(v, str) or len(v) > 600:
        raise ValueError("must be folder names separated by commas")
    names = names_of(v)
    if len(names) > MAX_FOLDERS:
        raise ValueError(f"at most {MAX_FOLDERS} folders")
    for n in names:
        if "/" in n or _BAD.search(n) or n in (".", ".."):
            raise ValueError(f'"{n}" isn\'t a folder name (a name only, no path)')
    return ", ".join(names)


def check_phone_folder(v: object) -> str:
    """A folder in the phone's storage, "/"-separated ("Music/Gym"), or "" to find it on each phone."""
    if not isinstance(v, str) or len(v) > 200:
        raise ValueError("must be a folder on the phone, such as Music/Gym")
    v = v.strip().strip("/")
    if _BAD.search(v) or any(p in (".", "..") for p in v.split("/")) or "//" in v:
        raise ValueError('must be a folder on the phone, such as Music/Gym (with "/", no ".." or \\)')
    return v


def names_of(v: str) -> list[str]:
    out: list[str] = []
    for n in (x.strip() for x in v.split(",")):
        if n and n.casefold() not in {o.casefold() for o in out}:
            out.append(n)
    return out


SETTINGS = (
    Setting(
        "source",
        "Copy from",
        "The folder whose folders go to your phones: your gym music folder, say.",
        "folder",
        "",
    ),
    Setting(
        "folders",
        "Folders each phone keeps",
        "Folders inside Copy from, by name, separated by commas (Spin, Yoga, Boxing). Everything in them goes "
        "to the phones: the music and the covers.",
        "text",
        "",
        validate=check_folders,
    ),
    Setting(
        "phone_folder",
        "Folder on the phone",
        "Where those folders go in each phone's storage, such as Music/Gym. Empty: the folder that already holds them, "
        "found on each phone and confirmed by your first Go.",
        "text",
        "",
        validate=check_phone_folder,
    ),
    Setting(
        "adb_folder",
        "adb folder",
        "The folder holding adb, if Pomona doesn't find it by itself (on PATH, from winget install "
        "Google.PlatformTools, or in Android Studio's platform-tools).",
        "folder",
        "",
    ),
)


@dataclass(frozen=True)
class Options:
    source: Path | None
    folders: tuple[str, ...]
    phone_folder: str
    adb_folder: str

    @property
    def ready(self) -> bool:
        return self.source is not None and bool(self.folders)


def read(settings: Mapping[str, object]) -> Options:
    src = settings.get("source")
    folders = settings.get("folders")
    pf = settings.get("phone_folder")
    af = settings.get("adb_folder")
    return Options(
        Path(src) if isinstance(src, str) and src else None,
        tuple(names_of(folders)) if isinstance(folders, str) else (),
        pf.strip().strip("/") if isinstance(pf, str) else "",
        af if isinstance(af, str) else "",
    )
