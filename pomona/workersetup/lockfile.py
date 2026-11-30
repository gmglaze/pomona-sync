"""The worker's lock (worker-lock.txt, made by tools/lock_worker.py): what it must hold to be installed. Every
requirement is one package at an exact version with at least one SHA-256, and there is nothing else (no index, no
trusted host, no option of any kind), so the lock can't send pip anywhere or loosen a check: where pip finds the
files is the job's own fixed choice (packages.py), and what it may install is only what the hashes allow."""

import re
from dataclasses import dataclass

_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.+!_-]*)")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")


@dataclass(frozen=True)
class Pin:
    name: str
    version: str
    hashes: tuple[str, ...]


class LockError(ValueError):
    """The lock isn't only exact pins with their hashes."""


def _logical_lines(text: str) -> list[str]:
    """The lock's lines with comments dropped and continuations (a trailing backslash) joined."""
    out, cur = [], ""
    for raw in text.splitlines():
        line = "" if raw.lstrip().startswith("#") else raw.strip()
        if not line:
            if cur:
                raise LockError("a requirement ends with a backslash and nothing after it")
            continue
        if line.endswith("\\"):
            cur += line[:-1].strip() + " "
            continue
        out.append(cur + line)
        cur = ""
    if cur:
        raise LockError("the lock ends with a backslash")
    return out


def parse(text: str) -> list[Pin]:
    pins = []
    for line in _logical_lines(text):
        head, *rest = line.split()
        m = _PIN.fullmatch(head)
        if not m:
            raise LockError(f"not an exact pin: {head[:80]}")
        hashes = []
        for part in rest:
            h = _HASH.fullmatch(part)
            if not h:
                raise LockError(f"{m.group(1)}: only --hash=sha256:... may follow a pin, not {part[:80]}")
            hashes.append(h.group(1))
        if not hashes:
            raise LockError(f"{m.group(1)} has no hash")
        pins.append(Pin(m.group(1).lower(), m.group(2), tuple(hashes)))
    if not pins:
        raise LockError("the lock lists no packages")
    names = [p.name for p in pins]
    if len(set(names)) != len(names):
        raise LockError("a package is listed twice")
    return pins
