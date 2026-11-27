"""Pomona: load albums onto an iPod touch or iPhone's own Music app without iTunes, in one pass.

The proven engine lives in pomona/core (flat modules);
this package adds the library snapshot, the job queue, the album sync planner, the local API,
the desktop window and the command line."""
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parent / "core"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

__version__ = "1.0.0"
