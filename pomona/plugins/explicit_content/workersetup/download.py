"""One file over https, as the updater fetches an installer: into "<name>.part", never more than its pinned size,
its SHA-256 worked out as it comes, and renamed into place only once size and hash both match the pin. A download
cut short keeps its .part file, and the next run asks for the rest (an HTTP range) instead of starting again; a
.part that turns out wrong is thrown away. A file already in place counts only if it matches the pin too."""

import hashlib
import re
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ....core import fsutil
from .errors import Cancelled, SetupError
from .layout import sha256
from .seams import Seams

CHUNK = 1 << 20
TIMEOUT = 60.0
_SHA = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Pin:
    url: str
    size: int
    sha256: str


class HashMismatch(SetupError):
    """A file came down whole but isn't the pinned one; it was thrown away."""


def check_pin(pin: Pin) -> None:
    """Nothing is downloaded without a full pin: an https address, a size and a SHA-256."""
    if (
        not pin.url.startswith("https://")
        or not isinstance(pin.size, int)
        or pin.size <= 0
        or not _SHA.fullmatch(pin.sha256)
    ):
        raise SetupError(f"no pinned size and SHA-256 for {pin.url}, so it isn't downloaded")


def matches(path: Path, pin: Pin) -> bool:
    return path.is_file() and path.stat().st_size == pin.size and sha256(path) == pin.sha256


def _resumed(status: int, content_range: str | None, have: int) -> bool:
    return status == 206 and bool(content_range) and str(content_range).startswith(f"bytes {have}-")


def _stream(
    pin: Pin,
    part: Path,
    seams: Seams,
    headers: dict[str, str],
    cancelled: Callable[[], bool],
    progress: Callable[[int, int], object],
) -> str:
    """Fetch pin into part (resuming what part holds when the server agrees); the SHA-256 of the whole part."""
    have = part.stat().st_size if part.is_file() else 0
    if have >= pin.size:
        part.unlink()
        have = 0
    asked = {**headers, **({"Range": f"bytes={have}-"} if have else {})}
    with seams.open_url(pin.url, asked, TIMEOUT) as r:
        resume = have > 0 and _resumed(r.status, r.headers.get("Content-Range"), have)
        h = hashlib.sha256()
        if resume:  # the hash goes on from what the .part already holds
            with open(part, "rb") as old:
                for b in iter(lambda: old.read(CHUNK), b""):
                    h.update(b)
        got = have if resume else 0
        n = r.headers.get("Content-Length")
        if n and n.isdigit() and got + int(n) > pin.size:
            raise SetupError(f"{pin.url} is larger than its pinned size, so it was refused")
        with open(part, "ab" if resume else "wb") as f:
            while chunk := r.read(CHUNK):
                if cancelled():
                    raise Cancelled()
                got += len(chunk)
                if got > pin.size:
                    f.close()
                    part.unlink()
                    raise SetupError(f"{pin.url} ran past its pinned size, so it was thrown away")
                f.write(chunk)
                h.update(chunk)
                progress(got, pin.size)
    if got < pin.size:
        raise SetupError(
            f"the download of {part.name[: -len('.part')]} stopped at {got >> 20} of {pin.size >> 20} MB; "
            "set up again to carry on from there"
        )
    return h.hexdigest()


def fetch(
    pin: Pin,
    dest: Path,
    seams: Seams,
    headers: dict[str, str],
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[int, int], object] = lambda got, size: None,
) -> bool:
    """dest, made from pin and checked: True when it was downloaded, False when it was already there and right."""
    check_pin(pin)
    if matches(dest, pin):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        try:
            sha = _stream(pin, part, seams, headers, cancelled, progress)
        except urllib.error.HTTPError as e:
            if e.code != 416 or not part.exists():
                raise
            part.unlink()  # the server won't resume this .part: start again
            sha = _stream(pin, part, seams, headers, cancelled, progress)
    except (urllib.error.URLError, OSError, ValueError) as e:  # HTTPError is a URLError; the .part is kept to resume
        raise SetupError(f"{dest.name} couldn't be downloaded ({type(e).__name__}: {e}); set up again to retry") from e
    if sha != pin.sha256:
        part.unlink()
        raise HashMismatch(f"{dest.name} didn't match its pinned SHA-256, so it was thrown away")
    fsutil.replace(part, dest)
    return True
