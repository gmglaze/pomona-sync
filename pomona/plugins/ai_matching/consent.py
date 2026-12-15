"""The owner's agreement to what the plugin sends, kept once in the plugin's own state folder (14 Dec 2026, owner:
AI album matching asks for consent once, before anything leaves the computer).

consent.json holds when the owner agreed and a version of the statement they agreed to: the SHA-256 of its text, cut to
12 characters. A statement whose text has changed has another version, so the plugin asks again. Without an agreement
the plugin sends nothing at all (no album, no key test) and every album it is asked about is undecided, so the rules'
answer stands. "Stop sending" (withdraw) removes the file."""

from __future__ import annotations

import contextlib
import hashlib
import time
from pathlib import Path

from ...core import fsutil

NAME = "consent.json"

STATEMENT = (
    "If you agree, then for each album you import, Pomona sends Anthropic (api.anthropic.com, over https) the album's "
    "folder name, its album, album artist, genre and year tags, its songs' titles, artists and lengths, and the names, "
    "artists, years, song titles and lengths of the few Apple Music albums nearest to it. It sends no audio, no cover "
    "art, no file paths and nothing else about you or your computer, other than your own API key as the request's "
    "credential. Anthropic handles what it receives under its own terms for the API. Your key and the answers it gives "
    "stay on this computer, in this plugin's own folder. You can stop at any time with Stop sending, and nothing is "
    "sent from then on."
)


def version(statement: str | None = None) -> str:
    """A version of a statement's text (the current one by default): the first 12 characters of its SHA-256."""
    return hashlib.sha256((STATEMENT if statement is None else statement).encode("utf-8")).hexdigest()[:12]


def _read(state: Path) -> dict[str, object]:
    try:
        got = fsutil.read_json(state / NAME)
    except OSError, ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def agreed(state: Path) -> bool:
    """Whether the owner has agreed to the statement as it reads now."""
    return _read(state).get("version") == version()


def when(state: Path) -> float | None:
    """When the owner agreed to the current statement (None when they haven't)."""
    at = _read(state).get("at")
    return float(at) if agreed(state) and isinstance(at, (int, float)) else None


def agree(state: Path, shown: object) -> None:
    """Keeps the agreement, the time and the version of the statement. shown: the version the window showed: a window
    that showed another text (the statement changed meanwhile) agrees to nothing."""
    if shown != version():
        raise ValueError("the statement has changed since it was shown: read it again before agreeing")
    state.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_json(state / NAME, {"at": time.time(), "version": version()})


def withdraw(state: Path) -> None:
    """Stop sending: the agreement is gone, and the plugin asks again before it sends anything."""
    with contextlib.suppress(FileNotFoundError):
        (state / NAME).unlink()
