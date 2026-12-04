"""Refuse to publish anything personal. Run before every push (the pre-push hook does) and in CI.

Generic checks, always on:
  - device and library files: iPod database copies, tag backups, music files (only the silent test fixture is allowed)
  - files over 2 MB (the download page's video tour, by its path, up to LARGE's limit)
  - Windows user paths (C:\\Users\\<name>\\...), e-mail addresses, and token-shaped secrets

Extra private patterns: one regular expression per line in the file named by POMONA_PRIVATE_PATTERNS
(kept outside the repo, so the repo never contains the words it guards against).

  python tools/privacy_scan.py [root]        exit 1 and list every hit, or exit 0 with "clean"
"""

import os
import re
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
ALLOWED_BINARIES = {"tests/fixtures/silence.mp3"}
# Files allowed past MAX_BYTES, each by its path and up to its own limit: the download page's video tour (made by
# tools/site/record.py from the demo library; Cloudflare Pages serves files up to 25 MiB).
LARGE = {"site/media/pomona-tour.mp4": 20 * 1024 * 1024}
# Compressed pictures, fonts and video: no text to read (a run of their bytes can look like a word by chance).
MEDIA = (".ico", ".png", ".jpg", ".jpeg", ".webp", ".woff2", ".mp4")
BAD_NAMES = re.compile(
    r"(?i)(\.sqlitedb(-wal|-shm)?$|^itunescdb$|^itunesprefs|^artworkdb$|\.tagbak$|\.(mp3|m4a|flac|wav|aac)$|"
    r"(^|/)(backups|reports|snapshot)/|ipod_backup_)"
)
GENERIC = [
    (re.compile(r"(?i)[a-z]:\\\\?users\\\\?(?!you\b|public\b|<)[a-z0-9._-]+"), "a Windows user folder path"),
    (re.compile(r"(?i)/(?:home|users)/(?!runner\b|you\b|user\b)[a-z0-9._-]+/"), "a home folder path"),
    (
        re.compile(
            r"[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com|anthropic\.com|example\.(?:com|org))[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
        ),
        "an e-mail address",
    ),
    (
        re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[bp]-[A-Za-z0-9-]{10,})"),
        "a secret token",
    ),
]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv", "build", "dist"}
SELF = "tools/privacy_scan.py"


def files(root: Path):
    try:  # the files git would publish, when this is a git checkout
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [root / f for f in out.splitlines() if f]
    except OSError, subprocess.SubprocessError, ValueError:  # no git, not a checkout, or output it can't decode
        return [p for p in root.rglob("*") if p.is_file() and not (set(p.relative_to(root).parts) & SKIP_DIRS)]


def private_patterns():
    f = os.environ.get("POMONA_PRIVATE_PATTERNS")
    if not f or not Path(f).exists():
        return []
    lines = [ln.strip() for ln in Path(f).read_text(encoding="utf-8-sig").splitlines()]
    return [(re.compile(ln, re.I), "a private pattern") for ln in lines if ln and not ln.startswith("#")]


def scan(root: Path) -> list:
    hits, extra = [], private_patterns()
    for p in files(root):
        rel = p.relative_to(root).as_posix()
        if not p.exists():
            continue
        if rel not in ALLOWED_BINARIES and BAD_NAMES.search(rel):
            hits.append(f"{rel}: device, library or music file")
            continue
        size, most = p.stat().st_size, LARGE.get(rel, MAX_BYTES)
        if size > most:
            hits.append(f"{rel}: larger than {most // (1024 * 1024)} MB")
            continue
        if rel in ALLOWED_BINARIES or p.suffix.lower() in MEDIA:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for rx, what in extra if rel == SELF else GENERIC + extra:
            for m in rx.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                hits.append(f"{rel}:{line}: {what}")
    return hits


if __name__ == "__main__":
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
    hits = scan(root)
    n = len(private_patterns())
    if hits:
        print("privacy scan FAILED, nothing should be published until these are gone:")
        for h in hits:
            print("  " + h)
        sys.exit(1)
    print(f"privacy scan clean ({len(files(root))} files, {len(GENERIC)} generic checks, {n} private patterns)")
