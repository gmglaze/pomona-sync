"""Pomona window launcher with no console: what a taskbar pin or shortcut runs (pythonw.exe Pomona.pyw).
Pomona.bat is the first-run entry point when running from source (it creates the Python environment once)."""
import os, sys
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)
sys.path.insert(0, HERE)
os.environ["PYTHONPATH"] = HERE + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
os.chdir(HERE)

try:
    from pomona.cli import main

    args = sys.argv[1:]
    # the window by default (paths dropped on the shortcut are album folders); "selfcheck" is for the release build
    sys.exit(main(args if args[:1] == ["selfcheck"] else ["ui"] + args) or 0)
except SystemExit:
    raise
except BaseException:  # raised again below, once it's in app.log: there is no console to show it
    import traceback

    data = Path(os.environ.get("POMONA_DATA") or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Pomona")
    try:
        data.mkdir(parents=True, exist_ok=True)
        with open(data / "app.log", "a", encoding="utf-8") as f:
            f.write(traceback.format_exc())
    finally:
        raise
