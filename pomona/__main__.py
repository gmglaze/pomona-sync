import sys
import traceback

from .cli import main

try:
    sys.exit(main() or 0)
except SystemExit:
    raise
except BaseException:  # noqa: BLE001 - raised again below, once it's in app.log
    # the window runs without a console (pythonw), so a startup failure goes to the log
    try:
        from . import config

        with open(config.DATA / "app.log", "a", encoding="utf-8") as f:
            f.write(traceback.format_exc())
    finally:
        raise
