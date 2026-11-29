"""Counting how often a job reads each MP3 (WP15): every file the app opens through Python's open() (which
Path.read_bytes, mutagen and shutil all use) is wrapped, and the bytes each handle reads are added up per file.

A handle that reads at least half of its file is one full read (read_bytes, mp3info.analyse, a copy, mutagen moving
the audio when a tag changes size, an upload, a write-back's checks). A handle that reads less is a tag read (mutagen
loading or saving a tag in place). Reads are counted per track, by file name: a source file, its staging copy and its
cleaned copy all count for the same track.

So that every read goes through Python where it can be counted, shutil's kernel-side copy (os.sendfile on Linux) is
switched off while counting: such a copy reads the whole file all the same, just without Python seeing it. (On
Windows shutil.copy2 copies with CopyFile2, which can't be counted; the jobs copy no MP3 with shutil any more.)"""

import builtins
import io
import os
import shutil
from collections import defaultdict
from pathlib import Path


class _Handle:
    """A file object that counts what is read through it, passing everything else straight on."""

    def __init__(self, f, name: str, size: int, counter: "ReadCounter"):
        self._f, self._name, self._size, self._counter, self._got = f, name, size, counter, 0
        counter._open.append(self)

    def _add(self, n):
        self._got += n or 0

    def read(self, *a):
        b = self._f.read(*a)
        self._add(len(b))
        return b

    def read1(self, *a):
        b = self._f.read1(*a)
        self._add(len(b))
        return b

    def readinto(self, buf):
        n = self._f.readinto(buf)
        self._add(n)
        return n

    def readinto1(self, buf):
        n = self._f.readinto1(buf)
        self._add(n)
        return n

    def readline(self, *a):
        b = self._f.readline(*a)
        self._add(len(b))
        return b

    def close(self):
        self._counter._done(self)
        return self._f.close()

    def __enter__(self):
        self._f.__enter__()
        return self

    def __exit__(self, *exc):
        self._counter._done(self)
        return self._f.__exit__(*exc)

    def __iter__(self):
        return iter(self.readline, b"")

    def __getattr__(self, name):
        return getattr(self._f, name)


class ReadCounter:
    """Install with start(monkeypatch); full[track] and tag[track] hold the counts, by file name."""

    def __init__(self):
        self.full: dict[str, int] = defaultdict(int)
        self.tag: dict[str, int] = defaultdict(int)
        self.bytes: dict[str, int] = defaultdict(int)
        self._open: list[_Handle] = []
        self._seen: set[int] = set()

    def start(self, monkeypatch):
        real = builtins.open

        def counted_open(file, mode="r", *a, **k):
            f = real(file, mode, *a, **k)
            if not isinstance(file, (str, bytes, os.PathLike)) or ("r" not in mode and "+" not in mode):
                return f
            p = Path(os.fsdecode(file))
            if p.suffix.lower() != ".mp3" or "b" not in mode:
                return f
            try:
                size = os.fstat(f.fileno()).st_size
            except OSError:
                size = 0
            return _Handle(f, p.name, size, self)

        monkeypatch.setattr(builtins, "open", counted_open)
        monkeypatch.setattr(io, "open", counted_open)
        monkeypatch.setattr(shutil, "_USE_CP_SENDFILE", False, raising=False)
        monkeypatch.setattr(shutil, "_USE_CP_COPY_FILE_RANGE", False, raising=False)
        return self

    def _done(self, h: _Handle):
        if id(h) in self._seen:
            return
        self._seen.add(id(h))
        self.bytes[h._name] += h._got
        if h._size and h._got * 2 >= h._size:
            self.full[h._name] += 1
        elif h._got:
            self.tag[h._name] += 1

    def finish(self):
        for h in list(self._open):
            self._done(h)
        return self
