"""Step 1: a Python 3.14 to make the worker's environment from. 3.14, because two of the worker's packages
(onnxruntime and sphn) have no Windows build for 3.15 yet; 64-bit and not free-threaded, which the lock's wheels are.

Looked for in this order, the first that answers as a suitable Python winning:
  venv       the worker's environment from an earlier setup, when it still works (nothing to make)
  named      the Python the user named for setup (a wrong one stops the setup: they asked for it)
  settings   the Python Settings names for the worker, or rather the Python its environment was made from
  own        Pomona's own copy from an earlier setup (<worker>\\python)
  manager    a new copy from the Python install manager: `pymanager install --target=<dir> 3.14-64` unpacks a full
             runtime into the worker folder, so the worker doesn't depend on any other install
  installed  python.org's usual install folders
Pomona never downloads or runs a Python installer itself: without any of these it stops and says where to get one."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ....core.models import JSONObject
from ..explicit import worker
from . import layout
from .context import Ctx
from .errors import SetupError

VERSION = (3, 14)
TAG = "3.14-64"  # the install manager's tag for 64-bit 3.14
PYTHON_URL = "https://www.python.org/downloads/windows/"
NO_PYTHON = (
    "The audio scan needs Python 3.14, and none was found. Install the Python install manager from python.org "
    f"({PYTHON_URL}), then set up again; or name a Python 3.14 you already have."
)
PROBE = (
    "import json, platform, sys, sysconfig; print(json.dumps({'version': list(sys.version_info[:3]), "
    "'bits': 64 if sys.maxsize > 2**32 else 32, 'machine': platform.machine(), "
    "'free_threaded': bool(sysconfig.get_config_var('Py_GIL_DISABLED')), "
    "'base': getattr(sys, '_base_executable', sys.executable)}))"
)
PROBE_TIMEOUT = 120.0
# python.org's installer puts 3.14 here: for the user alone, or for everyone
INSTALL_FOLDERS = (("LOCALAPPDATA", "Programs/Python/Python314"), ("ProgramFiles", "Python314"))
INSTALL_TIMEOUT = 30 * 60.0


@dataclass(frozen=True)
class Found:
    exe: Path  # the Python to make the environment from (for "venv", the environment's own)
    version: str  # "3.14.10"
    source: str  # venv, named, settings, own, manager, installed


def probe(ctx: Ctx, exe: Path) -> JSONObject | None:
    """What a Python says about itself (PROBE), or None when it can't be run or doesn't answer."""
    if not exe.is_file():
        return None
    ran = ctx.seams.run([str(exe), "-I", "-c", PROBE], timeout=PROBE_TIMEOUT, cancelled=ctx.cancelled, env=ctx.env())
    answer = next((ln for ln in reversed(ran.lines) if ln.startswith("{")), None)  # past any warning it printed
    try:
        info = json.loads(answer) if ran.code == 0 and answer else None
    except ValueError:
        return None
    return cast(JSONObject, info) if isinstance(info, dict) else None


def unsuitable(info: JSONObject | None) -> str | None:
    """Why this Python can't make the worker's environment, or None when it can."""
    if info is None:
        return "it can't be run"
    v = info.get("version")
    if not (isinstance(v, list) and len(v) == 3 and all(isinstance(x, int) for x in v)):
        return "it didn't say its version"
    if tuple(v[:2]) != VERSION:
        return f"it is Python {'.'.join(map(str, v))}, not 3.14"
    if info.get("bits") != 64 or str(info.get("machine")).lower() not in ("amd64", "x86_64"):
        return "it isn't 64-bit Python for x64"
    if info.get("free_threaded"):
        return "it is the free-threaded build"
    return None


def _version(info: JSONObject) -> str:
    return ".".join(map(str, cast(list[int], info["version"])))


def _base(info: JSONObject, exe: Path) -> Path:
    """The Python an environment's Python was made from (a venv is made from its base, not from another venv)."""
    base = Path(str(info.get("base") or exe))
    return base if base.is_file() else exe


def _try(ctx: Ctx, exe: Path, source: str) -> Found | None:
    info = probe(ctx, exe)
    if info is None or unsuitable(info):
        return None
    return Found(exe if source == "venv" else _base(info, exe), _version(info), source)


def _named(ctx: Ctx) -> Found:
    try:
        exe = Path(worker.check_python(ctx.python))
    except ValueError as e:
        raise SetupError(f"The Python to set up from: {e}") from None
    info = probe(ctx, exe)
    why = unsuitable(info)
    if why or info is None:
        raise SetupError(f"{exe} can't make the worker's environment: {why}.")
    return Found(_base(info, exe), _version(info), "named")


def _from_settings(ctx: Ctx) -> Found | None:
    py = str(ctx.settings.get("explicit_python") or "")
    if not py or Path(py) == ctx.layout.venv_python:
        return None
    info = probe(ctx, Path(py))
    why = unsuitable(info)
    if why or info is None:
        ctx.say(f"Python: the worker's Python in Settings isn't used: {why}")
        return None
    return Found(_base(info, Path(py)), _version(info), "settings")


def _manager(ctx: Ctx) -> Found | None:
    """A new copy from the Python install manager, unpacked beside the worker and checked before it counts."""
    manager = ctx.seams.which("pymanager")
    if not manager:
        return None
    lay = ctx.layout
    part = lay.root / "python.part"
    if part.exists():
        layout.remove(lay, part)  # an earlier try that didn't finish
    ctx.say("Python: getting Python 3.14 with the Python install manager")
    env = {**ctx.env(), **{k: v for k, v in ctx.seams.environ.items() if k.upper().startswith("PYTHON_MANAGER_")}}
    env["PYTHON_MANAGER_CONFIRM"] = "false"
    ran = ctx.seams.run(
        [manager, "install", f"--target={part}", TAG], timeout=INSTALL_TIMEOUT, cancelled=ctx.cancelled, env=env
    )
    if ran.code != 0:
        last = ran.lines[-1] if ran.lines else f"exit code {ran.code}"
        raise SetupError(f"The Python install manager couldn't get Python 3.14 ({last}).")
    info = probe(ctx, part / "python.exe")
    why = unsuitable(info)
    if why or info is None:
        raise SetupError(f"The Python the install manager unpacked can't be used: {why}.")
    if lay.runtime.exists():
        layout.remove(lay, lay.runtime)
    part.rename(lay.runtime)
    return Found(lay.runtime_python, _version(info), "manager")


def _installed(ctx: Ctx) -> Found | None:
    if not ctx.seams.windows:
        return None
    env = ctx.seams.environ
    places = [Path(env[k]) / sub / "python.exe" for k, sub in INSTALL_FOLDERS if env.get(k)]
    return next((f for p in places if (f := _try(ctx, p, "installed"))), None)


SAID = {
    "venv": "the worker's environment already has it",
    "named": "using the one you named",
    "settings": "using the one your worker's settings were made from",
    "own": "using Pomona's own copy",
    "manager": "installed with the Python install manager",
    "installed": "using the one installed from python.org",
}


def step(ctx: Ctx) -> Found:
    lay = ctx.layout
    found = _try(ctx, lay.venv_python, "venv")
    if found is None and ctx.python:
        found = _named(ctx)
    found = found or _from_settings(ctx) or _try(ctx, lay.runtime_python, "own") or _manager(ctx) or _installed(ctx)
    if found is None:
        raise SetupError(NO_PYTHON)
    ctx.say(f"Python: {SAID[found.source]} ({found.version})")
    return found
