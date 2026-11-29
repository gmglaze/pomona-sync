"""Static check run in CI: fail on mistakes that only show up when the code runs, such as an undefined name.
Unused imports and similar tidiness warnings are reported but don't fail the build.

  python tools/check_code.py
"""

import sys
from pathlib import Path

from pyflakes import api, messages, reporter

SERIOUS = (
    messages.UndefinedName,
    messages.UndefinedLocal,
    messages.UndefinedExport,
    messages.DuplicateArgument,
    messages.ReturnOutsideFunction,
    messages.YieldOutsideFunction,
    messages.ContinueOutsideLoop,
    messages.BreakOutsideLoop,
)


class Collect(reporter.Reporter):
    def __init__(self):
        super().__init__(sys.stdout, sys.stderr)
        self.serious, self.minor, self.errors = [], [], []

    def flake(self, m):
        (self.serious if isinstance(m, SERIOUS) else self.minor).append(str(m))

    def syntaxError(self, filename, msg, lineno, offset, text):
        self.errors.append(f"{filename}:{lineno}: syntax error: {msg}")

    def unexpectedError(self, filename, msg):
        self.errors.append(f"{filename}: {msg}")


root = Path(__file__).resolve().parent.parent
r = Collect()
for d in ("pomona", "tests", "tools", "Pomona.pyw"):
    p = root / d
    if p.is_file():
        api.checkPath(str(p), r)
    elif p.exists():
        api.checkRecursive([str(p)], r)
print(f"{len(r.minor)} tidiness warnings (not failing)")
for line in r.errors + r.serious:
    print("FAIL " + line)
sys.exit(1 if r.errors or r.serious else 0)
