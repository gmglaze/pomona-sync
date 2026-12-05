"""Refresh the audio worker's lock, pomona/plugins/explicit_content/workersetup/worker-lock.txt, from its list
(worker-requirements.in beside it): every package at an exact version with the SHA-256 of each file, resolved with uv
for 64-bit Windows and Python 3.14, wheels only, torch from the PyTorch CPU index and everything else from PyPI. Set up
audio scan installs it with pip --require-hashes, so a file whose hash isn't listed is refused.

  python tools/lock_worker.py             the same pins where they still resolve
  python tools/lock_worker.py --upgrade   every pin moved to its newest release

Needs uv on PATH. Review the diff (the "# from" lines say which index each package came from), then commit both files.
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IN = "pomona/plugins/explicit_content/workersetup/worker-requirements.in"
OUT = "pomona/plugins/explicit_content/workersetup/worker-lock.txt"
PLATFORM = "x86_64-pc-windows-msvc"  # the wheels the worker's Python takes: 64-bit Windows
PYTHON = "3.14"  # onnxruntime and sphn have no Windows wheels for 3.15 yet


def args(upgrade: bool = False) -> list[str]:
    a = ["uv", "pip", "compile", IN, "--python-platform", PLATFORM, "--python-version", PYTHON]
    a += ["--torch-backend", "cpu", "--only-binary", ":all:", "--generate-hashes", "--emit-index-annotation"]
    return [*a, "-o", OUT, *(["--upgrade"] if upgrade else [])]


def main(argv: list[str]) -> int:
    if not shutil.which("uv"):
        print("lock_worker: uv is not on PATH (https://docs.astral.sh/uv/)", file=sys.stderr)
        return 2
    return subprocess.call(args("--upgrade" in argv), cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
