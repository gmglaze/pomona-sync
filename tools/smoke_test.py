"""Check a built app folder (dist/Pomona): the UI files are there, and the exe's own selfcheck imports every module
the app needs. Used by the release workflow and by the CI build check.

  python tools/smoke_test.py [dist/Pomona]
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main(folder="dist/Pomona") -> int:
    d = Path(folder).resolve()
    if not (d / "_internal" / "pomona" / "ui" / "index.html").is_file():
        print("FAIL: the UI files are missing from the build")
        return 1
    out = Path(tempfile.mkdtemp()) / "selfcheck.txt"  # absolute: the app runs from its own folder
    env = {**os.environ, "POMONA_DATA": str(Path(tempfile.mkdtemp()) / "pomona-smoke")}
    rc = subprocess.run(
        [str(d / "Pomona.exe"), "selfcheck", "--out", str(out)], check=False, env=env, timeout=300
    ).returncode
    print(out.read_text(encoding="utf-8") if out.exists() else "FAIL: selfcheck wrote no report")
    files = [p for p in d.rglob("*") if p.is_file()]
    print(f"build: {len(files)} files, {sum(p.stat().st_size for p in files) / 1048576:.1f} MB")
    if rc != 0 or not out.exists():
        print("FAIL: the build is missing modules the app needs")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
