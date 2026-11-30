"""Where Set up audio scan puts things, the files the app ships for it, and the mark that makes the folder Pomona's.

    <data folder>\\worker\\         %LOCALAPPDATA%\\Pomona\\worker
        pomona-worker.json         the mark: Pomona made this folder, so setup may change what is in it
        python\\                    Python 3.14 from the Python install manager (only when setup got it from there)
        venv\\                      the worker's environment; pomona-packages.json in it names the lock installed
        worker-lock.txt            the lock pip installed from (a copy of the app's)
        explicit_worker.py         the worker script (a copy of the app's)
        models\\                    faster-whisper-base\\, faster-whisper-small\\ and demucs\\
        cache\\                     pip's downloads while it installs (removed once it is done)

The app ships the lock (worker-lock.txt, beside this module) and the worker script (tools/explicit_worker.py, which
the frozen app carries beside this module too). Nothing outside the worker folder is changed by setup but the
settings, and nothing inside it is removed unless the folder carries the mark."""

import hashlib
import json
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .. import config
from ..core import fsutil
from .errors import SetupError

log = logging.getLogger(__name__)

PKG = Path(__file__).resolve().parent
LOCK = PKG / "worker-lock.txt"
# The worker script: beside this module in the frozen app (tools/build_exe.py puts it there), in tools/ from source.
SCRIPTS = (PKG / "explicit_worker.py", PKG.parents[1] / "tools" / "explicit_worker.py")
MARK = "pomona-worker.json"


@dataclass(frozen=True)
class Layout:
    root: Path
    windows: bool = os.name == "nt"

    @property
    def mark(self) -> Path:
        return self.root / MARK

    @property
    def runtime(self) -> Path:
        return self.root / "python"

    @property
    def runtime_python(self) -> Path:
        return self.runtime / "python.exe"  # the install manager is Windows only

    @property
    def venv(self) -> Path:
        return self.root / "venv"

    @property
    def venv_python(self) -> Path:
        return self.venv / ("Scripts/python.exe" if self.windows else "bin/python")

    @property
    def packages_mark(self) -> Path:
        return self.venv / "pomona-packages.json"

    @property
    def lock(self) -> Path:
        return self.root / "worker-lock.txt"

    @property
    def script(self) -> Path:
        return self.root / "explicit_worker.py"

    @property
    def models(self) -> Path:
        return self.root / "models"

    @property
    def cache(self) -> Path:
        return self.root / "cache"


def default() -> Layout:
    """The worker folder in the user's data folder (read when called, so tests and POMONA_DATA move it)."""
    return Layout(config.DATA / "worker")


def shipped_script() -> Path | None:
    return next((p for p in SCRIPTS if p.is_file()), None)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def shipped_problems() -> list[str]:
    """What this copy of the app is missing for Set up audio scan (the selfcheck reports it)."""
    out = [] if LOCK.is_file() else [f"the worker's lock ({LOCK.name})"]
    return out + ([] if shipped_script() else ["the worker script (explicit_worker.py)"])


def owned(lay: Layout) -> bool:
    try:
        data = json.loads(lay.mark.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    return isinstance(data, dict) and data.get("made_by") == "Pomona"


def claim(lay: Layout) -> None:
    """Make the worker folder Pomona's: create it with its mark, or refuse a folder of files Pomona didn't make."""
    if not owned(lay):
        if lay.root.is_dir() and any(lay.root.iterdir()):
            raise SetupError(
                f"{lay.root} already holds files Pomona didn't put there. Move them somewhere else (or name your "
                "own worker in the fields below), then set up again."
            )
        lay.root.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(lay.mark, {"made_by": "Pomona", "what": "the explicit-content audio worker"})


def inside(lay: Layout, path: Path) -> bool:
    """path is in the worker folder (never the folder itself), after links and .. are resolved."""
    root, p = os.path.realpath(lay.root), os.path.realpath(path)
    return os.path.normcase(p).startswith(os.path.normcase(root.rstrip(os.sep) + os.sep))


def remove(lay: Layout, path: Path) -> None:
    """Remove a folder or file of Pomona's own worker folder; anything else is refused."""
    if not (owned(lay) and inside(lay, path)):
        raise SetupError(f"not removing {path}: it isn't in Pomona's own worker folder")
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)
