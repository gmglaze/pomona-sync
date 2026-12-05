"""The iPod's media file system, in memory, and the AFC service Pomona talks to (the same method names and return
shapes as pymobiledevice3's AfcService). The device's own moves (an upload filed into iTunes_Control/Music, a
deleted track's file) go straight to the Tree; everything Pomona does goes through FakeAfc and is logged, so a test
can tell exactly what the host wrote."""

import datetime
import posixpath

WRITES = ("set_file_contents", "fopen", "fwrite", "makedirs", "rename", "rm")  # "fopen": opened to write
READS = ("get_file_contents", "read_file")  # "read_file": opened to read (fopen "r"), then read a piece at a time


class AfcFileNotFound(FileNotFoundError):
    """What a missing path raises (pymobiledevice3 raises its AfcFileNotFoundError, also an OSError)."""


def norm(path: str) -> str:
    p = posixpath.normpath("/" + str(path).replace("\\", "/")).lstrip("/")
    return "" if p == "." else p


class Tree:
    """Files (path -> bytes) and folders, with a modification time per file and a log of every host call."""

    def __init__(self):
        self.files, self.dirs, self.mtimes, self.log = {}, {""}, {}, []
        self._clock = datetime.datetime(2026, 1, 1, 12, 0, 0)

    def _tick(self):
        self._clock += datetime.timedelta(seconds=1)
        return self._clock

    def makedirs(self, path: str):
        p = norm(path)
        while p not in self.dirs:
            self.dirs.add(p)
            p = posixpath.dirname(p)

    def exists(self, path: str) -> bool:
        p = norm(path)
        return p in self.files or p in self.dirs

    def read(self, path: str) -> bytes:
        p = norm(path)
        if p not in self.files:
            raise AfcFileNotFound(f"No such file on the simulated iPod: {p}")
        return self.files[p]

    def write(self, path: str, data: bytes):
        p = norm(path)
        if posixpath.dirname(p) not in self.dirs:
            raise AfcFileNotFound(f"No such folder on the simulated iPod: {posixpath.dirname(p)}")
        if p in self.dirs:
            raise IsADirectoryError(p)
        self.files[p] = bytes(data)
        self.mtimes[p] = self._tick()

    def remove(self, path: str):
        p = norm(path)
        if p in self.files:
            del self.files[p]
            self.mtimes.pop(p, None)
            return
        if p in self.dirs and not self.listdir(p):
            self.dirs.discard(p)
            return
        raise AfcFileNotFound(p)

    def remove_tree(self, path: str):
        p = norm(path)
        if p not in self.files and p not in self.dirs:
            raise AfcFileNotFound(p)
        for f in [f for f in self.files if f == p or f.startswith(p + "/")]:
            self.remove(f)
        for d in sorted((d for d in self.dirs if d == p or d.startswith(p + "/")), key=len, reverse=True):
            self.dirs.discard(d)

    def rename(self, src: str, dst: str):
        s, d = norm(src), norm(dst)
        if s not in self.files:
            raise AfcFileNotFound(s)
        self.write(d, self.files[s])
        self.remove(s)

    def listdir(self, path: str) -> list:
        p = norm(path)
        if p not in self.dirs:
            raise AfcFileNotFound(p)
        kids = {x for x in list(self.files) + list(self.dirs) if x and posixpath.dirname(x) == p}
        return sorted(posixpath.basename(x) for x in kids)

    def stat(self, path: str) -> dict:
        p = norm(path)
        if p in self.files:
            return {
                "st_ifmt": "S_IFREG",
                "st_size": len(self.files[p]),
                "st_blocks": (len(self.files[p]) + 511) // 512,
                "st_nlink": 1,
                "st_mtime": self.mtimes[p],
                "st_birthtime": self.mtimes[p],
            }
        if p in self.dirs:
            return {
                "st_ifmt": "S_IFDIR",
                "st_size": 0,
                "st_blocks": 0,
                "st_nlink": 2,
                "st_mtime": self._clock,
                "st_birthtime": self._clock,
            }
        raise AfcFileNotFound(p)

    def host_writes(self) -> list:
        """(call, path) for every write Pomona made through AFC."""
        return [(op, p) for op, p in self.log if op in WRITES]


class PieceReads:
    """fopen, fread and fclose over a test double's own get_file_contents, so core/afcread.read_file can read it. Every
    file is there unless the double says otherwise (exists), the optional ones ipodsession.pull asks about too."""

    async def exists(self, path):
        return True

    async def fopen(self, path, mode="r"):
        self._open = getattr(self, "_open", {})
        handle = len(self._open) + 1
        self._open[handle] = [await self.get_file_contents(path), 0]
        return handle

    async def fread(self, handle, sz):
        data, at = self._open[handle]
        piece = data[at : at + sz]
        self._open[handle][1] = at + len(piece)
        return piece

    async def fclose(self, handle):
        self._open.pop(handle, None)


class FakeAfc:
    """One AFC connection to the simulated iPod (pymobiledevice3's AfcService API, async)."""

    def __init__(self, device):
        self.dev, self.tree = device, device.tree
        self.closed = False
        self._handles, self._next = {}, 1  # handle -> path of an open file (fopen), the next handle
        self._read_at: dict = {}  # handle -> how far a file open for reading has been read
        self._writing: set = set()  # handles open for writing

    async def __aenter__(self):
        self.dev.afc_opened += 1
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self):
        if not self.closed:
            self.closed = True
            self.dev.afc_closed += 1

    def _log(self, op, path):
        if self.closed:
            raise ConnectionError("AFC connection to the simulated iPod is closed")
        self.tree.log.append((op, norm(path)))
        if not self.dev.connected():
            raise ConnectionError("the simulated iPod was unplugged")

    async def get_file_contents(self, filename: str) -> bytes:
        self._log("get_file_contents", filename)
        return self.tree.read(filename)

    async def set_file_contents(self, filename: str, data: bytes, progress=None) -> None:
        self._log("set_file_contents", filename)
        self.tree.write(filename, data)

    async def fopen(self, filename: str, mode: str = "r") -> int:
        """Open a file to read it a piece at a time (fread) or to write it (fwrite), then fclose. Like the iPod, "w"
        creates the file (its folder must exist) or empties it, and "r" needs it to exist."""
        self._log("fopen" if mode == "w" else "read_file", filename)
        if mode not in ("r", "w"):
            raise NotImplementedError(f"the simulated iPod opens files to read or write them, not {mode!r}")
        if mode == "w":
            self.tree.write(filename, b"")
        else:
            self.tree.read(filename)  # raises for a missing file
        handle, self._next = self._next, self._next + 1
        self._handles[handle] = filename
        self._read_at[handle] = 0
        if mode == "w":
            self._writing.add(handle)
        return handle

    async def fread(self, handle: int, sz: int) -> bytes:
        """The next sz bytes, or fewer: dev.short_reads caps every answer, as the iPod's answers over Wi-Fi can be."""
        path = self._handles[handle]
        if self.closed:
            raise ConnectionError("AFC connection closed")
        if not self.dev.connected():
            raise ConnectionError("the simulated iPod was unplugged")
        cap = getattr(self.dev, "short_reads", None)
        n = min(sz, cap) if cap else sz
        at = self._read_at[handle]
        piece = self.tree.read(path)[at : at + n]
        self._read_at[handle] = at + len(piece)
        return piece

    async def fwrite(self, handle: int, data: bytes, chunk_size: int = 1 << 30) -> None:
        path = self._handles[handle]
        self._log("fwrite", path)
        self.tree.write(path, self.tree.read(path) + bytes(data))

    async def fclose(self, handle: int) -> None:
        reading = self._read_at.pop(handle, None) is not None and handle not in self._writing
        self._writing.discard(handle)
        path = self._handles.pop(handle)
        if not reading:
            self._log("fclose", path)

    async def exists(self, filename: str) -> bool:
        self._log("exists", filename)
        return self.tree.exists(filename)

    async def listdir(self, filename: str) -> list:
        self._log("listdir", filename)
        return self.tree.listdir(filename)

    async def makedirs(self, filename: str):
        self._log("makedirs", filename)
        self.tree.makedirs(filename)

    async def stat(self, filename: str) -> dict:
        self._log("stat", filename)
        return self.tree.stat(filename)

    async def rename(self, source: str, target: str) -> None:
        self._log("rename", source)
        self.tree.rename(source, target)

    async def rm(self, filename: str, match=None, force: bool = False) -> list:
        """Removes a file or a whole folder; a missing path fails unless force (then it is listed as not removed)."""
        self._log("rm", filename)
        try:
            self.tree.remove_tree(filename)
        except AfcFileNotFound:
            if not force:
                raise
            return [filename]
        return []

    async def isdir(self, filename: str) -> bool:
        self._log("isdir", filename)
        return self.tree.stat(filename)["st_ifmt"] == "S_IFDIR"

    async def get_device_info(self) -> dict:
        self._log("get_device_info", "")
        used = sum(len(b) for b in self.tree.files.values())
        return {
            "Model": self.dev.product_type,
            "FSTotalBytes": str(self.dev.capacity),
            "FSFreeBytes": str(self.dev.capacity - self.dev.used_space - used),
            "FSBlockSize": "4096",
        }
