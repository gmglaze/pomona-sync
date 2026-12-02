"""Build the Windows app folder (dist/Pomona) with PyInstaller: one definition shared by the release workflow and
the CI build check, so a packaging mistake shows up on every push, not first on release day.

Every module in pomona/core is passed as a hidden import by listing the folder (some are imported inside
functions, which PyInstaller's analysis can miss), rather than by a hand-kept list a new module can be missing from.
Set up audio scan's data goes in beside pomona/workersetup: the worker's hash-pinned lock, and the worker script
from tools/, which setup copies into the worker folder (DATA lists them). The plugins every Pomona has add their window
files and the files they ship (Plugin.ui_scripts, ui_styles and shipped), and a plugin that is a package is bundled
with all its modules.

  python tools/build_exe.py            (Windows, from the repo root, with pyinstaller installed)
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "pomona" / "core"
PLUGINS = ROOT / "pomona" / "plugins"
EXCLUDE = ["av", "IPython", "jedi", "parso", "matplotlib", "tkinter"]  # never loaded; they only add size
# Data files outside pomona/ui: (source, where in the app)
DATA = [
    ("pomona/default_rules.json", "pomona"),
    ("pomona/workersetup/worker-lock.txt", "pomona/workersetup"),
    ("tools/explicit_worker.py", "pomona/workersetup"),
]


def args() -> list:
    sep = ";" if sys.platform == "win32" else ":"
    a = [
        "--noconfirm",
        "--windowed",
        "--name",
        "Pomona",
        "--icon",
        "pomona/ui/pomona.ico",
        "--add-data",
        f"pomona/ui{sep}pomona/ui",
        *(x for src, dst in DATA + plugin_data() for x in ("--add-data", f"{src}{sep}{dst}")),
        "--collect-all",
        "pymobiledevice3",
        "--collect-all",
        "webview",
    ]
    for m in EXCLUDE:
        a += ["--exclude-module", m]
    for m in sorted(p.stem for p in CORE.glob("*.py") if p.stem != "__init__"):
        a += ["--hidden-import", f"pomona.core.{m}"]
    for m in sorted(p.stem for p in PLUGINS.glob("*.py") if p.stem != "__init__"):
        a += ["--hidden-import", f"pomona.plugins.{m}"]
    for m in sorted(p.parent.name for p in PLUGINS.glob("*/__init__.py")):
        a += ["--collect-submodules", f"pomona.plugins.{m}"]  # a plugin of Pomona's own that is a package
    b = for_plugins()
    for m in b.STDLIB_MODULES:
        a += ["--hidden-import", m]
    for m in b.STDLIB_PACKAGES:
        a += ["--collect-submodules", m]
    for m in b.LIBRARIES:
        a += ["--collect-all", m]
    t = abi3t_dll()
    if t:
        print(f"build_exe: bundling {t}", file=sys.stderr)
        a += ["--add-binary", f"{t}{sep}."]
    a += ["--hidden-import", "pomona._build", "Pomona.pyw"]
    return a


def plugin_data() -> list:
    """The window files and shipped files of the plugins every Pomona has (pomona.plugins.shipped; importing pomona
    here needs its requirements, which the build installs anyway)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from pomona import plugins

    return plugins.shipped()


def for_plugins():
    """pomona/plugins/bundled.py, read by its path (importing pomona here would need its requirements)."""
    spec = importlib.util.spec_from_file_location("bundled", PLUGINS / "bundled.py")
    if spec is None or spec.loader is None:
        raise SystemExit("build_exe: can't read pomona/plugins/bundled.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def abi3t_dll(base: Path | None = None) -> Path | None:
    """Python 3.15's python3t.dll, the stub for the stable ABI that serves both builds (PEP 803), if there is one.

    Wheels tagged abi3.abi3t (cryptography 50 for 3.15, for one) link against python3t.dll rather than python3.dll.
    PyInstaller 6.22 bundles python3.dll and python3XY.dll but leaves python3t.dll out, so the frozen app failed to
    load cryptography ("DLL load failed while importing _rust"): python.org's 3.15 keeps it in an abi3t-compat folder
    beside python.exe, where PyInstaller doesn't look. Passed as an extra binary, it lands in _internal beside the
    other Python DLLs, where the app's DLL search finds it."""
    if base is not None:
        return next((f for f in (base / "abi3t-compat" / "python3t.dll", base / "python3t.dll") if f.is_file()), None)
    if sys.platform != "win32":
        return None
    f = abi3t_dll(Path(sys.base_prefix))
    if f:
        return f
    import ctypes  # somewhere else: ask Windows where its loader finds it, as an extension's import would

    try:
        h = ctypes.WinDLL("python3t.dll")
    except OSError:
        return None
    buf = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(h._handle), buf, len(buf))
    return Path(buf.value) if buf.value else None


if __name__ == "__main__":
    if "--print" in sys.argv:
        print(" ".join(args()))
        sys.exit(0)
    sys.exit(subprocess.call([sys.executable, "-m", "PyInstaller", *args()], cwd=ROOT))
