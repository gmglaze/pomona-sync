"""Stand-ins for Set up audio scan's seams (pomona/plugins/explicit_content/workersetup/seams.py), so its tests run no
installer, reach no network and download nothing: FakeRun answers for the programs setup runs (a Python's probe, venv,
pip, the Python install manager) and does to disk what they would; FakeNet serves made-up files by URL, with ranges,
cut-offs and errors on request; tiny_pins() makes a models table of small made-up files."""

import hashlib
import io
import json
import urllib.error
from email.message import Message
from pathlib import Path

from pomona.plugins.explicit_content.workersetup import layout, models, seams

PY314 = {"version": [3, 14, 10], "bits": 64, "machine": "AMD64", "free_threaded": False}
READY = {
    "ok": True,
    "ready": True,
    "worker": "1.0",
    "python": "3.14.10",
    "packages": {"numpy": "2.5.5", "faster-whisper": "1.2.1", "torch": "2.15.0+cpu", "demucs": "4.1.0"},
    "ffmpeg": True,
    "models": {"faster-whisper-base": True, "faster-whisper-small": True, "demucs": True},
    "missing": [],
}


class FakeRun:
    """seams.run for the programs setup runs. pythons maps a python's path to what it says about itself (its probe);
    a venv made by one is a 3.14 too; pip prints pip_lines and exits pip_code; the install manager unpacks a 3.14
    into its --target (or exits manager_code)."""

    def __init__(self, lay: layout.Layout, pythons=None):
        self.lay = lay
        self.pythons = {str(k): v for k, v in (pythons or {}).items()}
        self.calls: list[list[str]] = []
        self.envs: list[dict] = []
        self.pip_code, self.pip_lines = 0, ["Downloading torch-2.15.0+cpu-cp314-cp314-win_amd64.whl (122.7 MB)"]
        self.pip_lines += ["Installing collected packages: numpy, torch", "Successfully installed numpy torch"]
        self.venv_code, self.manager_code, self.manager_unpacks = 0, 0, dict(PY314)
        self.pip_cache = True
        self.on_call = None  # called with argv before each answer (a test's cancel, say)

    def add_python(self, path: Path, info=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#! a python", encoding="utf-8")
        self.pythons[str(path)] = {**PY314, "base": str(path), **(info or {})}
        return path

    def __call__(self, argv, *, timeout, cancelled, env=None, on_line=None):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        self.envs.append(dict(env or {}))
        if self.on_call:
            self.on_call(argv)
        if cancelled():
            raise seams.Cancelled()
        if argv[1:3] == ["-I", "-c"]:
            info = self.pythons.get(argv[0])
            return seams.Ran(0, ["some banner", json.dumps(info)]) if info else seams.Ran(1, ["not a python"])
        if argv[1:4] == ["-I", "-m", "venv"]:
            if self.venv_code:
                return seams.Ran(self.venv_code, ["Error: venv said no"])
            self.add_python(self.lay.venv_python)
            return seams.Ran(0, [])
        if argv[1:5] == ["-I", "-u", "-m", "pip"]:
            if self.pip_cache:
                (self.lay.cache / "pip").mkdir(parents=True, exist_ok=True)  # pip's downloads, as it would keep them
            for line in self.pip_lines:
                if on_line:
                    on_line(line)
            return seams.Ran(self.pip_code, list(self.pip_lines))
        if argv[1] == "install" and argv[2].startswith("--target="):
            if self.manager_code:
                return seams.Ran(self.manager_code, ["Could not reach the index"])
            self.add_python(Path(argv[2][len("--target=") :]) / "python.exe", self.manager_unpacks)
            self.pythons[str(self.lay.runtime_python)] = self.pythons[
                str(Path(argv[2][len("--target=") :]) / "python.exe")
            ]
            return seams.Ran(0, ["Extracting..."])
        raise AssertionError(f"setup ran something unexpected: {argv}")

    def ran(self, what: str) -> list[list[str]]:
        """The calls of one kind: probe, venv, pip or manager."""
        test = {
            "probe": lambda a: a[1:3] == ["-I", "-c"],
            "venv": lambda a: a[1:4] == ["-I", "-m", "venv"],
            "pip": lambda a: a[1:5] == ["-I", "-u", "-m", "pip"],
            "manager": lambda a: a[1:2] == ["install"],
        }[what]
        return [a for a in self.calls if test(a)]


class Response:
    """A response as urllib's opener gives one: status, headers, read(n), a context manager."""

    def __init__(self, body: bytes, status=200, headers=None, cut=None):
        self.status, self._body = status, io.BytesIO(body[:cut] if cut is not None else body)
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v

    def read(self, n=-1, /):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


class FakeNet:
    """seams.open_url over a dict of URL -> bytes. Ranges are honoured unless ranges=False; cut[url] = n sends only n
    bytes once (a dropped connection); error[url] = an exception raised once; wrong[url] = other bytes sent once."""

    def __init__(self, files: dict[str, bytes], ranges=True):
        self.files, self.ranges = dict(files), ranges
        self.asked: list[tuple[str, dict]] = []
        self.cut: dict[str, int] = {}
        self.error: dict[str, Exception] = {}
        self.wrong: dict[str, bytes] = {}
        self.length_header = True

    def __call__(self, url, headers, timeout):
        self.asked.append((url, dict(headers)))
        if url in self.error:
            raise self.error.pop(url)
        body = self.wrong.pop(url, None) or self.files[url]
        start = 0
        rng = headers.get("Range")
        if rng and self.ranges:
            start = int(rng[len("bytes=") : -1])
            if start >= len(body):
                raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable", Message(), None)
        part = body[start:]
        hdr = {"Content-Length": str(len(part))} if self.length_header else {}
        if start:
            hdr["Content-Range"] = f"bytes {start}-{len(body) - 1}/{len(body)}"
        return Response(part, 206 if start else 200, hdr, self.cut.pop(url, None))


def tiny_pins(sizes=(("alpha", (("model.bin", 3000), ("config.json", 40))), ("demucs", (("abc.safetensors", 900),)))):
    """A models table of made-up files (their bytes, by URL, are in the second value returned)."""
    pins, files = [], {}
    for i, (folder, fs) in enumerate(sizes):
        entries, blobs = [], []
        for k, (name, size) in enumerate(fs):
            block = bytes((i * 31 + k * 7 + j) % 251 for j in range(251))
            data = (block * (size // 251 + 1))[:size]
            entries.append(models.File(name, size, hashlib.sha256(data).hexdigest()))
            blobs.append(data)
        m = models.Model(folder, f"test model {folder}", f"example/{folder}", "0" * 40, tuple(entries))
        files.update({m.pin(f).url: data for f, data in zip(entries, blobs, strict=True)})
        pins.append(m)
    return tuple(pins), files


def ffmpeg_folder(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    for n in ("ffmpeg.exe", "ffprobe.exe"):
        (where / n).write_bytes(b"MZ")
    return where
