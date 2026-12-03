"""What a plugin from a folder can import in the installed app, besides Pomona itself, its own package and its
vendor folder (external.py).

The installed app carries only the modules PyInstaller sees Pomona import, and a plugin from a folder is found only
when the app runs, so nothing it imports is seen at build time. tools/build_exe.py bundles everything named here
(reading this file by its path; it imports nothing), and `pomona selfcheck` imports each one, so the release's smoke
test fails if the build left one out. A pure-Python library a plugin needs beyond these goes in its vendor folder.

Not here on purpose: tkinter (the build leaves it out), and zoneinfo, which on Windows needs the tzdata package for
its time zones."""

# Standard library modules, each bundled with what it imports.
STDLIB_MODULES = (
    "array",
    "base64",
    "binascii",
    "bisect",
    "bz2",
    "calendar",
    "configparser",
    "copy",
    "csv",
    "dataclasses",
    "datetime",
    "decimal",
    "difflib",
    "enum",
    "fnmatch",
    "fractions",
    "functools",
    "glob",
    "gzip",
    "hashlib",
    "heapq",
    "hmac",
    "itertools",
    "locale",
    "lzma",
    "mimetypes",
    "operator",
    "pathlib",
    "plistlib",
    "pprint",
    "queue",
    "random",
    "re",
    "secrets",
    "shlex",
    "shutil",
    "statistics",
    "string",
    "struct",
    "tarfile",
    "tempfile",
    "textwrap",
    "threading",
    "tomllib",
    "typing",
    "unicodedata",
    "uuid",
    "zipfile",
    "zlib",
)
# Standard library packages, bundled with every module in them.
STDLIB_PACKAGES = (
    "asyncio",
    "collections",
    "concurrent",
    "email",
    "html",
    "http",
    "importlib",
    "json",
    "sqlite3",
    "urllib",
    "xml",
)
# Libraries from PyPI, pinned with hashes in requirements-lock.txt and bundled whole.
LIBRARIES = ("pypdf",)


def names() -> tuple[str, ...]:
    """Everything a plugin can count on importing: what the selfcheck imports."""
    return (*STDLIB_MODULES, *STDLIB_PACKAGES, *LIBRARIES)
