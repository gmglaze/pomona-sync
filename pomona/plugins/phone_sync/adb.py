"""The phone, through adb (Android Debug Bridge, Google's platform tools): which phones are plugged in, and on one of
them, its folders and files, its free space, and copying a file onto it. adb is a program Pomona runs but never
ships, as ffmpeg is: found in the folder Settings names, else on PATH, else where winget links it (winget install
Google.PlatformTools), else in Android Studio's platform-tools.

Chosen over Windows' phone file transfer (MTP) on 4 Dec 2026: steadier for thousands of files, keeps each file's
time, lists a phone's files in a second, and works over Wi-Fi too (Android's wireless debugging), which is the
later step. The phone needs USB debugging on, and this computer allowed once.

Commands run in the phone's shell get every path quoted (shlex.quote: the phone's shell is a POSIX sh); a push names
its paths as arguments, never through a shell."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ...programs import WINGET_LINKS
from .tree import STORAGE, FileInfo

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ANDROID_STUDIO = ("LOCALAPPDATA", "Android/Sdk/platform-tools")
LIST_TIMEOUT = 180.0  # seconds to list a phone's files (a few thousand: a second or two, as a rule)
PUSH_RATE = 4_000_000  # bytes a second assumed at the slowest, for a copy's time limit


class PhoneError(Exception):
    """adb couldn't do it: in the owner's words."""


@dataclass(frozen=True)
class Device:
    serial: str
    state: str  # "device" (ready), "unauthorized" (allow this computer on the phone), "offline", ...
    model: str = ""

    @property
    def name(self) -> str:
        return self.model.replace("_", " ") if self.model else self.serial

    @property
    def ready(self) -> bool:
        return self.state == "device"


def exe_name() -> str:
    return "adb.exe" if os.name == "nt" else "adb"


def find_adb(
    folder: str = "",
    which: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """adb's full path, or None. folder: the one Settings names, which is then the only place looked."""
    name = exe_name()
    if folder:
        f = Path(folder) / name
        return str(f) if f.is_file() else None
    found = (shutil.which if which is None else which)("adb")
    if found:
        return found
    env = os.environ if environ is None else environ
    for key, sub in (*WINGET_LINKS, ANDROID_STUDIO):
        base = env.get(key)
        if base and (Path(base) / sub / name).is_file():
            return str(Path(base) / sub / name)
    return None


def parse_devices(out: str) -> list[Device]:
    """`adb devices -l`: one line a phone after the heading, "SERIAL  STATE  key:value ..."."""
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2 or line.startswith(("List of devices", "*")):
            continue
        props = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        state = "no permissions" if parts[1] == "no" else parts[1]
        found.append(Device(parts[0], state, props.get("model", "")))
    return found


def parse_files(out: str, root: str) -> dict[str, FileInfo]:
    """`stat -c '%s %Y %n'` lines (size, time, full path) as paths relative to root."""
    files = {}
    prefix = root.rstrip("/") + "/"
    for line in out.splitlines():
        parts = line.split(" ", 2)
        if len(parts) != 3 or not parts[2].startswith(prefix):
            continue
        try:
            files[parts[2][len(prefix) :]] = FileInfo(int(parts[0]), float(parts[1]))
        except ValueError:
            continue
    return files


def parse_free(out: str) -> int:
    """`df -k PATH`: the Available column of its last line, in bytes."""
    lines = [x for x in out.splitlines() if x.strip()]
    try:
        return int(lines[-1].split()[3]) * 1024
    except IndexError, ValueError:
        raise PhoneError(f"couldn't read the phone's free space ({out.strip()[:120]})") from None


def q(path: str) -> str:
    return shlex.quote(path)


Runner = Callable[..., "subprocess.CompletedProcess[bytes]"]


class Adb:
    """adb at exe. run: subprocess.run unless given (the tests)."""

    def __init__(self, exe: str, run: Runner | None = None) -> None:
        self.exe = exe
        self._run_fn = run or subprocess.run

    def _run(self, args: Sequence[str], timeout: float = 30.0) -> str:
        try:
            done = self._run_fn(
                [self.exe, *args],
                capture_output=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise PhoneError(f"adb took longer than {round(timeout)} s") from None
        except OSError as e:
            raise PhoneError(f"couldn't run adb: {e}") from None
        out = done.stdout.decode("utf-8", "replace")
        if done.returncode != 0:
            err = (done.stderr.decode("utf-8", "replace") or out).strip().splitlines()
            raise PhoneError(err[-1] if err else f"adb stopped (exit {done.returncode})")
        return out

    def devices(self) -> list[Device]:
        return parse_devices(self._run(["devices", "-l"], timeout=20))

    def shell(self, serial: str, command: str, timeout: float = 30.0) -> str:
        return self._run(["-s", serial, "shell", command], timeout)

    def dirs(self, serial: str, base: str = STORAGE, depth: int = 4) -> list[str]:
        """The folders under base, to depth (Android's own app folders left out: the phone doesn't show them)."""
        out = self.shell(serial, f"find {q(base)} -maxdepth {int(depth)} -type d 2>/dev/null; true", LIST_TIMEOUT)
        skip = base.rstrip("/") + "/Android"
        return [d for d in out.splitlines() if d and d != skip and not d.startswith(skip + "/")]

    def files(self, serial: str, root: str, folders: Sequence[str]) -> dict[str, FileInfo]:
        """The files in the kept folders under root (full path on the phone), relative to root. A folder the phone
        doesn't have yet just has no files."""
        if not folders:
            return {}
        where = " ".join(q(f"{root.rstrip('/')}/{f}") for f in folders)
        cmd = f"find {where} -type f -exec stat -c '%s %Y %n' {{}} + 2>/dev/null; true"
        return parse_files(self.shell(serial, cmd, LIST_TIMEOUT), root)

    def free(self, serial: str, path: str = STORAGE) -> int:
        return parse_free(self.shell(serial, f"df -k {q(path)}"))

    def size(self, serial: str, path: str) -> int | None:
        out = self.shell(serial, f"stat -c %s {q(path)} 2>/dev/null; true").strip()
        return int(out) if out.isdigit() else None

    def mkdir(self, serial: str, path: str) -> None:
        self.shell(serial, f"mkdir -p {q(path)}")

    def push(self, serial: str, local: Path, remote: str, size: int) -> None:
        self._run(["-s", serial, "push", str(local), remote], timeout=60 + size / PUSH_RATE)

    def move(self, serial: str, src: str, dest: str) -> None:
        self.shell(serial, f"mv -f {q(src)} {q(dest)}")

    def remove(self, serial: str, path: str) -> None:
        self.shell(serial, f"rm -f {q(path)}")


def phone_path(root: str, rel: str = "") -> str:
    """The full path on the phone of root ("Music/Gym", "" for the storage itself) and a path under it."""
    base = STORAGE + (f"/{root.strip('/')}" if root.strip("/") else "")
    return f"{base}/{rel}" if rel else base
