"""The MP3s one job works on, each read from disk once (WP15).

A send used to read every MP3 about ten times over: the checks read the tags and walked the audio frames, the
cleaner read the file and then its copy twice more, the plan read the copy again for its cover, the upload read it,
and the write-back read the copy, the source and the written file. Now a job keeps the bytes it has read, and what
it worked out from them (the frame analysis, the front cover), in one TrackFiles for its album, and every step asks
it first:

- the checks read each source once; the cleaner cleans that same copy in memory and hands its result back, so the
  cleaned copy written to the work folder is never read back;
- the plan, the upload and the write-back take the cleaned copies from memory.

What still reads from disk, on purpose: the write-back reads each source again, so a file changed under the job is
caught (its audio must still be the audio that was cleaned), and reads each written file back to check it.

Memory: the bytes are kept only while they fit in `keep` (KEEP, 512 MiB, by default): about one copy of each file of
the album (a source is let go as its cleaned copy comes in), never several. A file that doesn't fit is read again
from disk each time it is needed, as before, and anything worked out from it is still kept."""

import os
from pathlib import Path
from typing import TYPE_CHECKING

from .models import Mp3Info

if TYPE_CHECKING:
    from mutagen.id3 import ID3

KEEP = 512 * 1024 * 1024  # bytes of MP3s a job keeps in memory between its steps
StrPath = str | os.PathLike[str]


def read(path: StrPath) -> bytes:
    """A whole MP3 from disk."""
    return Path(path).read_bytes()


def _key(path: StrPath) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


class TrackFiles:
    """The bytes of an album's MP3s (sources, staging copies, cleaned copies), read once and kept while they fit,
    and the frame analysis and front cover of each, kept for the whole job."""

    def __init__(self, keep: int | None = None) -> None:
        self.keep = KEEP if keep is None else keep  # the most bytes kept at once
        self.held = 0  # bytes kept now
        self._data: dict[str, bytes] = {}
        self._info: dict[str, Mp3Info] = {}
        self._cover: dict[str, bytes | None] = {}

    def _remember(self, k: str, data: bytes) -> bool:
        self._forget(k)
        if self.held + len(data) > self.keep:
            return False
        self._data[k] = data
        self.held += len(data)
        return True

    def _forget(self, k: str) -> None:
        old = self._data.pop(k, None)
        if old is not None:
            self.held -= len(old)

    def kept(self, path: StrPath) -> bytes | None:
        """The file's bytes if they are in memory (nothing is read)."""
        return self._data.get(_key(path))

    def load(self, path: StrPath) -> bytes | None:
        """The file's bytes, read now if they fit in memory and kept for the steps after; None if they don't fit, so
        a caller that needs only the tag reads just the tag from disk."""
        k = _key(path)
        if k in self._data:
            return self._data[k]
        if self.held + os.path.getsize(path) > self.keep:
            return None
        data = read(path)
        self._remember(k, data)
        return data

    def data(self, path: StrPath) -> bytes:
        """The whole file: from memory, or read now (and kept if it fits)."""
        k = _key(path)
        got = self._data.get(k)
        if got is None:
            got = read(path)
            self._remember(k, got)
        return got

    def put(self, path: StrPath, data: bytes) -> None:
        """Bytes this job has just written to path itself (a cleaned or staging copy): kept if they fit, so the copy
        is not read back. What was worked out from an earlier file at path is forgotten; if these bytes don't fit,
        their frame analysis is worked out now instead, while they are at hand."""
        k = _key(path)
        self._info.pop(k, None)
        self._cover.pop(k, None)
        if not self._remember(k, data):
            from .mp3info import analyse

            self._info[k] = analyse(Path(path), data)

    def drop(self, path: StrPath) -> None:
        """Let go of a file's bytes (what was worked out from them stays)."""
        self._forget(_key(path))

    def copy(self, src: StrPath, dst: StrPath) -> None:
        """shutil.copy2 with one read: dst gets src's bytes, permissions and times, and the bytes are kept for dst."""
        import shutil

        data = self.data(src)
        Path(dst).write_bytes(data)
        shutil.copystat(src, dst)
        self.drop(src)
        self.put(dst, data)

    def size(self, path: StrPath) -> int:
        got = self.kept(path)
        return len(got) if got is not None else os.path.getsize(path)

    def info(self, path: StrPath) -> Mp3Info:
        """mp3info.analyse of the file, worked out once."""
        from .mp3info import analyse

        k = _key(path)
        if k not in self._info:
            self._info[k] = analyse(Path(path), self.load(path))
        return self._info[k]

    def cover(self, path: StrPath) -> bytes | None:
        """The file's front cover (cover.front_cover), worked out once; read from the tag alone when the file's
        bytes are not in memory."""
        from .cover import front_cover

        k = _key(path)
        if k not in self._cover:
            got = self.kept(path)
            self._cover[k] = front_cover(got if got is not None else Path(path))
        return self._cover[k]

    def id3(self, path: StrPath) -> "ID3":
        """The file's ID3 tag as mutagen reads it (ID3(path)), from memory when the bytes are kept."""
        import io

        from mutagen.id3 import ID3

        got = self.load(path)
        return ID3(io.BytesIO(got) if got is not None else os.fspath(path))
