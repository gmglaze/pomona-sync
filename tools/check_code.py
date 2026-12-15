"""Static check run in CI: fail on mistakes that only show up when the code runs, such as an undefined name.
Unused imports and similar tidiness warnings are reported but don't fail the build.

Two fences fail it too (fence_problems):
  - pomona/core imports nothing from the app layers (only pomona.core itself, the standard library and libraries);
  - the code of Pomona's own plugins (FENCED: Explicit content, and since 15 Dec 2026 Auto-import) is imported only by
    itself and by the line that registers it (ALLOWED), so the base app reaches a plugin only through the plugin API
    (docs/explicit-plugin-design.html).

  python tools/check_code.py
"""

import ast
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
# Pomona's own plugins' packages, and the modules (by their exact names) allowed to import them besides themselves:
# only the plugins package, which registers the plugin (BUILTIN)
FENCED = (
    "pomona.plugins.explicit_content.explicit",
    "pomona.plugins.explicit_content.workersetup",
    "pomona.plugins.explicit_content.lyricscheck",
    "pomona.plugins.explicit_content",
    "pomona.plugins.tag_cleanup",
    "pomona.plugins.phone_sync",
    "pomona.plugins.convert_mp3",
    "pomona.plugins.archive",
    "pomona.plugins.auto_import",
)
ALLOWED = ("pomona.plugins",)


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


def _within(name: str, packages) -> bool:
    return any(name == p or name.startswith(p + ".") for p in packages)


def _module(path: Path, base: Path) -> tuple[str, str]:
    """(the module's name, the package its relative imports start from) for a file under base."""
    parts = list(path.relative_to(base).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
        return ".".join(parts), ".".join(parts)
    return ".".join(parts), ".".join(parts[:-1])


def imports_of(path: Path, base: Path) -> tuple[str, list[str]]:
    """The module's name and every module name it imports (relative imports made absolute), anywhere in the file."""
    mod, pkg = _module(path, base)
    out: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                parts = pkg.split(".")
                parts = parts[: len(parts) - node.level + 1]
                name = ".".join([*parts, *([node.module] if node.module else [])])
            out += [name, *(f"{name}.{a.name}" for a in node.names)]
    return mod, out


def fence_problems(base: Path, fenced=FENCED, allowed=ALLOWED) -> list[str]:
    """Every import that crosses a fence, as "module imports name: why"."""
    out: list[str] = []
    for f in sorted((base / "pomona").rglob("*.py")):
        mod, names = imports_of(f, base)
        for n in names:
            if mod.startswith("pomona.core") and n.startswith("pomona.") and not _within(n, ("pomona.core",)):
                out.append(f"{mod} imports {n}: pomona/core imports nothing from the app layers")
            top = next((p for p in fenced if _within(n, (p,))), None)
            if top and not _within(mod, fenced) and mod not in allowed:
                out.append(f"{mod} imports {top}: a plugin is reached only through the plugin API")
    return list(dict.fromkeys(out))


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    r = Collect()
    for d in ("pomona", "tests", "tools", "Pomona.pyw"):
        p = root / d
        if p.is_file():
            api.checkPath(str(p), r)
        elif p.exists():
            api.checkRecursive([str(p)], r)
    fences = fence_problems(root)
    print(f"{len(r.minor)} tidiness warnings (not failing)")
    for line in r.errors + r.serious + fences:
        print("FAIL " + line)
    return 1 if r.errors or r.serious or fences else 0


if __name__ == "__main__":
    sys.exit(main())
