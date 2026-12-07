"""The audio worker's models for the scan service (setup_scan_service.ps1 runs it), from the table Set up audio scan
uses: PINS in pomona/plugins/explicit_content/workersetup/models.py, read here without running it. Each file comes from
its author's Hugging Face page at the pinned revision, the address built as Model.pin builds it, and is kept only when
its size and SHA-256 match the pin (workersetup/download.py's rules: a .part file resumed next time, one that turns out
wrong thrown away). A file already there and right is left as it is.

Standard library only: it runs with the server's own Python 3.14, before the worker's environment has anything.

    python fetch_models.py <model folder> [<models.py>]
"""

import ast
import hashlib
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MODELS_PY = ROOT / "pomona" / "plugins" / "explicit_content" / "workersetup" / "models.py"
CHUNK = 1 << 20
TIMEOUT = 60.0
USER_AGENT = "Pomona-scan-service-setup"


@dataclass(frozen=True)
class Pin:
    folder: str  # its folder in the model folder, as the worker looks for it
    repo: str
    revision: str
    name: str
    size: int
    sha256: str

    @property
    def url(self) -> str:  # as workersetup/models.py Model.pin makes it
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{self.name}"


def pins(source: str) -> list[Pin]:
    """Every file PINS lists in models.py's source: only literal File(...) and Model(...) calls, names bound to them
    and tuples of them are read; anything else is refused."""
    names: dict[str, ast.expr] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            names[node.targets[0].id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            names[node.target.id] = node.value

    def lit(e: ast.expr) -> Any:
        if isinstance(e, ast.Name) and e.id in names:
            return lit(names[e.id])
        if isinstance(e, ast.Constant):
            return e.value
        if isinstance(e, ast.Tuple):
            return tuple(lit(x) for x in e.elts)
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("File", "Model"):
            if e.keywords:
                raise ValueError(f"models.py line {e.lineno}: a pin with keyword arguments")
            return (e.func.id, *(lit(a) for a in e.args))
        raise ValueError(f"models.py line {getattr(e, 'lineno', '?')}: not a literal pin")

    out = []
    for model in lit(names["PINS"]):
        kind, folder, _what, repo, revision, files = model
        if kind != "Model":
            raise ValueError("PINS must hold Model(...) entries")
        for kind, name, size, sha in files:
            if kind != "File" or not isinstance(size, int) or not isinstance(sha, str) or len(sha) != 64:
                raise ValueError(f"{folder}: a file without its name, size and SHA-256")
            out.append(Pin(folder, repo, revision, name, size, sha))
    return out


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def matches(path: Path, pin: Pin) -> bool:
    return path.is_file() and path.stat().st_size == pin.size and sha256(path) == pin.sha256


Opener = Callable[[urllib.request.Request, float], Any]


def _open(req: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(req, timeout=timeout)  # pinned https addresses only: fetch checks each


def fetch(pin: Pin, dest: Path, opener: Opener | None = None) -> bool:
    """dest made from pin and checked: True when it was downloaded, False when it was already there and right."""
    opener = opener or _open
    if not pin.url.startswith("https://"):
        raise ValueError(f"not an https address: {pin.url}")
    if matches(dest, pin):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    if have >= pin.size:
        part.unlink()
        have = 0
    headers = {"User-Agent": USER_AGENT, **({"Range": f"bytes={have}-"} if have else {})}
    with opener(urllib.request.Request(pin.url, headers=headers), TIMEOUT) as r:
        resume = have > 0 and r.status == 206 and str(r.headers.get("Content-Range") or "").startswith(f"bytes {have}-")
        with open(part, "ab" if resume else "wb") as f:
            got = have if resume else 0
            while chunk := r.read(CHUNK):
                got += len(chunk)
                if got > pin.size:
                    f.close()
                    part.unlink()
                    raise ValueError(f"{pin.name} ran past its pinned size, so it was thrown away")
                f.write(chunk)
    if got < pin.size:
        raise ValueError(f"{pin.name} stopped at {got >> 20} of {pin.size >> 20} MB: run the setup again to carry on")
    if sha256(part) != pin.sha256:
        part.unlink()
        raise ValueError(f"{pin.name} didn't match its pinned SHA-256, so it was thrown away")
    part.replace(dest)
    return True


def main(argv: list[str]) -> int:
    if not argv or len(argv) > 2:
        print(__doc__, file=sys.stderr)
        return 2
    folder = Path(argv[0])
    source = Path(argv[1]) if len(argv) > 1 else MODELS_PY
    try:
        table = pins(source.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, SyntaxError) as e:
        print(f"fetch_models: the pinned table can't be read from {source}: {e}", file=sys.stderr)
        return 2
    for pin in table:
        dest = folder / pin.folder / pin.name
        try:
            print(f"{pin.folder}/{pin.name}: {'downloaded' if fetch(pin, dest) else 'already there'} and checked")
        except (OSError, ValueError, urllib.error.URLError) as e:
            print(f"fetch_models: {pin.folder}/{pin.name}: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
