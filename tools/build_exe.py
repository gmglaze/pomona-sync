"""Build the Windows app folder (dist/Pomona) with PyInstaller: one definition shared by the release workflow and
the CI build check, so a packaging mistake shows up on every push, not first on release day.

Every module in pomona/core is passed as a hidden import by listing the folder (some are imported inside
functions, which PyInstaller's analysis can miss), rather than by a hand-kept list a new module can be missing from.

  python tools/build_exe.py            (Windows, from the repo root, with pyinstaller installed)
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "pomona" / "core"
EXCLUDE = ["av", "IPython", "jedi", "parso", "matplotlib", "tkinter"]  # never loaded; they only add size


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
        "--add-data",
        f"pomona/default_rules.json{sep}pomona",
        "--collect-all",
        "pymobiledevice3",
        "--collect-all",
        "webview",
    ]
    for m in EXCLUDE:
        a += ["--exclude-module", m]
    for m in sorted(p.stem for p in CORE.glob("*.py") if p.stem != "__init__"):
        a += ["--hidden-import", f"pomona.core.{m}"]
    a += ["--hidden-import", "pomona._build", "Pomona.pyw"]
    return a


if __name__ == "__main__":
    if "--print" in sys.argv:
        print(" ".join(args()))
        sys.exit(0)
    sys.exit(subprocess.call([sys.executable, "-m", "PyInstaller", *args()], cwd=ROOT))
