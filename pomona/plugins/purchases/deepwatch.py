"""The look at the folders a store saves to, cheap enough to repeat (17 Dec 2026).

Runtime's FolderWatch looks one level down; iTunes puts a purchase three levels down (Music/<artist>/<album>/NN
Title.m4a), and Downloads holds every file the owner ever fetched. This watch lists folders and stats files, never
reads a file, so a look at a big library is a listing:

  - only songs that appeared after `since` (the plugin's switch-on time, kept in its state folder): a file counts by
    when it was created on Windows (st_birthtime, else st_ctime there), else by its modification time. An existing
    iTunes library or Downloads folder is never swept;
  - the audio it takes: SONGS' endings and .zip files (Bandcamp, Qobuz and Amazon albums). Never .m4p (Apple Music's
    copy-protected files) or anything else;
  - what it skips: partial downloads (.part, .crdownload, .tmp, .download), iTunes' own Downloads folder (where a
    purchase waits until it is whole), _to_delete folders, "Automatically Add to iTunes" (and to Music), anything
    hidden, and links to folders;
  - a file waits to settle: the same size and time at two looks at least `settle` seconds apart, then it is reported
    once (again only if it changes);
  - a folder's own times say whether anything in it was added or taken out since `since` (an hour's slack, as some
    file systems are late with them): when they are older, its files are not even stat'ed (their times can't be new).
    Its subfolders are still listed, as a new file can be deep in one;
  - a deep folder is looked at no more often than `every` seconds (a minute), however often it is asked.

A folder that isn't there is `missing` (the plugin's status says "not found: ..."), never an error."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

SONGS = (".m4a", ".mp3", ".flac", ".wav", ".aif", ".aiff", ".ogg", ".opus", ".oga", ".wma")  # what Convert to MP3 takes
ZIP = ".zip"
PARTIAL = (".part", ".crdownload", ".tmp", ".download", ".partial", ".opdownload")
SKIPPED_FOLDERS = ("_to_delete", "automatically add to itunes", "automatically add to music")
MAX_DEPTH = 8  # folders deep (iTunes Media puts a song three below it)
MAX_ENTRIES = 400_000  # entries one look reads at most; the rest is read at the next look
EVERY = 60.0  # seconds between looks at a folder
SLACK = 3600.0  # seconds: a folder's own times may lag the change on some file systems, so only older ones are trusted


def created(st: os.stat_result) -> float:
    """When a file appeared in its folder: its creation time on Windows (a file copied in or downloaded has a new one
    though its modification time is old), else its modification time."""
    birth = getattr(st, "st_birthtime", None)
    if birth:
        return float(birth)
    return float(st.st_ctime if sys.platform == "win32" else st.st_mtime)


def takes(name: str) -> bool:
    """Whether a file's name is one the watch reports: a song of a format it takes, or a zip; never a partial download,
    a hidden file or an .m4p."""
    low = name.lower()
    if name.startswith((".", "~$")) or low.endswith(PARTIAL):
        return False
    return low.endswith((*SONGS, ZIP))


def skips_folder(name: str, parent: str) -> bool:
    """Whether a folder isn't looked in: hidden, _to_delete, iTunes' "Automatically Add" folders, and iTunes Media's own
    Downloads folder (a purchase waits there until it is whole, and is moved out)."""
    low = name.lower()
    if name.startswith(".") or low in SKIPPED_FOLDERS:
        return True
    return low == "downloads" and parent.lower() == "itunes media"


@dataclass(frozen=True)
class Seen:
    """A file that has settled: its path, size, modification time, and the watched folder it was found under."""

    path: str
    size: int
    mtime: float
    root: str

    @property
    def key(self) -> str:
        """What it is, as a plan's key: the same name, size and time is the same file found again."""
        return f"{self.path}|{self.size}|{int(self.mtime)}"


class DeepWatch:
    """The new songs and zips under one folder (see the module's docstring). since: when the plugin was switched on, as
    time.time() says."""

    def __init__(self, folder: str | Path, since: float, settle: float = 2.0, every: float = EVERY) -> None:
        self.folder, self.since, self.settle, self.every = Path(folder), since, settle, every
        self._last: dict[str, tuple[tuple[int, int], float]] = {}  # path -> (size and time, first seen so)
        self._told: dict[str, tuple[int, int]] = {}  # path -> the size and time reported
        self._at = 0.0
        self.missing = False
        self.seen = 0  # entries the last look read

    def look(self, now: float | None = None) -> list[Seen]:
        """One look: the files that have settled since the last (none when the last look was less than `every` seconds
        ago)."""
        now = time.time() if now is None else now
        if self._at and now - self._at < self.every:
            return []
        self._at = now
        self.missing = not self.folder.is_dir()
        if self.missing:
            return []
        found: dict[str, tuple[int, int]] = {}
        self.seen = 0
        stack: list[tuple[Path, int]] = [(self.folder, 0)]
        while stack and self.seen < MAX_ENTRIES:
            folder, depth = stack.pop()
            self._list(folder, depth, stack, found)
        out: list[Seen] = []
        for path, sig in found.items():
            was = self._last.get(path)
            if was is None or was[0] != sig:
                self._last[path] = (sig, now)
                continue
            if now - was[1] >= self.settle and self._told.get(path) != sig:
                self._told[path] = sig
                out.append(Seen(path, sig[0], sig[1] / 1e9, str(self.folder)))
        for gone in set(self._last) - set(found):  # vanished: forgotten, so a file back again is looked at anew
            self._last.pop(gone, None)
            self._told.pop(gone, None)
        return out

    def _list(self, folder: Path, depth: int, stack: list[tuple[Path, int]], found: dict[str, tuple[int, int]]) -> None:
        """One folder's entries: its subfolders onto the stack, and its new files into found. Its files are only
        stat'ed when the folder itself changed since `since` (a file added or taken out changes its folder's time)."""
        try:
            own = folder.stat()
            fresh = max(own.st_mtime, created(own)) >= self.since - SLACK
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            return
        self.seen += len(entries)
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < MAX_DEPTH and not skips_folder(e.name, folder.name):
                        stack.append((Path(e.path), depth + 1))
                elif fresh and takes(e.name) and e.is_file(follow_symlinks=False):
                    st = e.stat()
                    if created(st) >= self.since:
                        found[e.path] = (st.st_size, st.st_mtime_ns)
            except OSError:
                continue
