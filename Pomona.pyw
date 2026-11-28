"""Pomona window launcher with no console: what a taskbar pin or shortcut runs (pythonw.exe Pomona.pyw).
Pomona.bat is the first-run entry point when running from source (it creates the Python environment once)."""
import os, sys
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)
sys.path.insert(0, HERE)
os.environ["PYTHONPATH"] = HERE + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
os.chdir(HERE)

from pomona.cli import main  # noqa: E402

args = sys.argv[1:]
# the window by default (paths dropped on the shortcut are album folders); "selfcheck" is for the release build
sys.exit(main(args if args[:1] == ["selfcheck"] else ["ui"] + args) or 0)
