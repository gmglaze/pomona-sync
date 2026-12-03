"""Step 2: the worker's environment (a venv beside it, made from step 1's Python) and its packages, installed by the
environment's own pip from the lock the app ships, with --require-hashes: every file pip downloads must match a
SHA-256 in the lock, every package must be pinned in it, and only wheels are taken (nothing is built, so no code
runs while installing). Torch comes from the PyTorch CPU index, everything else from PyPI.

pip runs isolated (--isolated: no pip.ini, no PIP_ variables) with its download cache inside the worker folder, which
is removed once the install is done. The environment records the lock it got (pomona-packages.json), so a setup that
runs again skips this step until an update of Pomona ships a different lock."""

import json
from pathlib import Path

from ....core import fsutil
from . import layout, lockfile
from .context import Ctx
from .errors import SetupError
from .pythons import Found, probe, unsuitable

PYPI = "https://pypi.org/simple"
TORCH_CPU = "https://download.pytorch.org/whl/cpu"
VENV_TIMEOUT = 10 * 60.0
PIP_TIMEOUT = 90 * 60.0
DOWNLOAD_MB = 250  # about what pip downloads for the lock (torch's CPU wheel is half of it); for the window


def installed_lock(lay: layout.Layout) -> str | None:
    """The SHA-256 of the lock the environment was installed from, or None."""
    try:
        data = json.loads(lay.packages_mark.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    sha = data.get("lock_sha256") if isinstance(data, dict) else None
    return sha if isinstance(sha, str) else None


def pip_args(lay: layout.Layout) -> list[str]:
    return [
        str(lay.venv_python),
        "-I",  # isolated: no PYTHON* variables, so PYTHONUNBUFFERED doesn't reach it either
        "-u",  # unbuffered, so pip's lines reach Activity as they happen and in order
        "-m",
        "pip",
        "install",
        "--isolated",
        "--require-hashes",
        "--only-binary",
        ":all:",
        "--no-input",
        "--disable-pip-version-check",
        "--progress-bar",
        "off",
        "--cache-dir",
        str(lay.cache / "pip"),
        "--index-url",
        PYPI,
        "--extra-index-url",
        TORCH_CPU,
        "-r",
        str(lay.lock),
    ]


def _make_venv(ctx: Ctx, base: Found) -> None:
    lay = ctx.layout
    if lay.venv.exists():
        layout.remove(lay, lay.venv)  # an environment that no longer works: made again
        lay.packages_mark.unlink(missing_ok=True)
    ctx.say("Packages: making the worker's environment")
    ran = ctx.seams.run(
        [str(base.exe), "-I", "-m", "venv", str(lay.venv)], timeout=VENV_TIMEOUT, cancelled=ctx.cancelled, env=ctx.env()
    )
    why = unsuitable(probe(ctx, lay.venv_python)) if ran.code == 0 else (ran.lines or ["it failed"])[-1]
    if why:
        raise SetupError(f"The worker's environment couldn't be made from {base.exe}: {why}.")


def _relay(ctx: Ctx, line: str) -> None:
    """pip's progress, briefly: each file it downloads, then the install."""
    if line.startswith("Downloading "):
        what = line[len("Downloading ") :]
        name, _, size = what.partition(" (")
        ctx.say(f"Packages: downloading {name.rsplit('/', 1)[-1]}" + (f" ({size}" if size else ""))
    elif line.startswith("Installing collected packages"):
        ctx.say("Packages: installing them")


def _pip_error(lines: list[str]) -> str:
    errors = [ln.strip() for ln in lines if ln.strip().startswith("ERROR:")]
    return (errors or lines or ["pip stopped without saying why"])[-1][:300]


def step(ctx: Ctx, py: Found) -> str:
    """Make the environment if it isn't there and install the lock into it; returns "installed" or "up to date"."""
    lay = ctx.layout
    if py.source != "venv":
        _make_venv(ctx, py)
    ctx.check()
    try:
        data = layout.LOCK.read_bytes()  # copied byte for byte: its hash is how a later setup knows it is installed
        pins = lockfile.parse(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError, lockfile.LockError) as e:
        raise SetupError(f"This copy of Pomona has no usable list of the worker's packages ({e}).") from e
    sha = layout.sha256(layout.LOCK)
    if installed_lock(lay) == sha:
        ctx.say("Packages: already installed")
        return "up to date"
    fsutil.atomic_write_bytes(lay.lock, data)
    ctx.say(
        f"Packages: installing {len(pins)} packages, each file checked against the hashes this version of Pomona lists"
    )
    ran = ctx.seams.run(
        pip_args(lay), timeout=PIP_TIMEOUT, cancelled=ctx.cancelled, env=ctx.env(), on_line=lambda ln: _relay(ctx, ln)
    )
    if ran.code != 0:
        raise SetupError(f"The worker's packages didn't install: {_pip_error(ran.lines)}")
    fsutil.atomic_write_json(lay.packages_mark, {"lock_sha256": sha, "packages": len(pins)})
    if lay.cache.exists():
        layout.remove(lay, lay.cache)
    ctx.say("Packages: installed")
    return "installed"


def current(lay: layout.Layout) -> bool | None:
    """Whether the environment has this version's lock (None: no environment from setup)."""
    got = installed_lock(lay)
    if got is None:
        return None
    try:
        return got == layout.sha256(Path(layout.LOCK))
    except OSError:
        return None
