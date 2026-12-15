"""What AI album matching has used each month: albums matched, tokens and dollars per model, kept in the plugin's state
folder (usage.json). The monthly spending limit is held against it: once a month's cost reaches the limit matching
stops for the rest of that month and the rules alone decide (14 Dec 2026, the owner: $5 a month by default)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from ...core import fsutil

# Dollars per million tokens (input, output) on 14 Dec 2026. Thinking tokens are billed, and counted, as output.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
}
# a model this table doesn't know is costed at the dearest price here, so the limit errs on the safe side
UNKNOWN = max(PRICES.values())
NAME = "usage.json"


def month_of(now: float | None = None) -> str:
    """The month a time falls in, as "2026-12" (this PC's calendar)."""
    return time.strftime("%Y-%m", time.localtime(time.time() if now is None else now))


def price(model: str) -> tuple[float, float]:
    return PRICES.get(model, UNKNOWN)


def cost(model: str, tokens_in: int, tokens_out: int) -> float:
    pin, pout = price(model)
    return (tokens_in * pin + tokens_out * pout) / 1_000_000


class Usage:
    """The month-by-month counts; every change is saved at once (a crash loses nothing that was paid for)."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / NAME
        self._lock = threading.Lock()

    def _read(self) -> dict[str, dict[str, dict[str, float]]]:
        try:
            got = fsutil.read_json(self.path)
        except OSError, ValueError:
            return {}
        return got if isinstance(got, dict) else {}

    def add(self, model: str, tokens_in: int, tokens_out: int, albums: int = 1, now: float | None = None) -> float:
        """Counts one request (and the albums it judged: 0 for a key test); returns what it cost."""
        spent = cost(model, tokens_in, tokens_out)
        with self._lock:
            data = self._read()
            row = data.setdefault(month_of(now), {}).setdefault(
                model, {"albums": 0, "requests": 0, "in": 0, "out": 0, "usd": 0.0}
            )
            row["albums"] += albums
            row["requests"] += 1
            row["in"] += tokens_in
            row["out"] += tokens_out
            row["usd"] += spent
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fsutil.atomic_write_json(self.path, data)
        return spent

    def month(self, now: float | None = None) -> dict[str, dict[str, float]]:
        """{model: {albums, requests, in, out, usd}} for this month."""
        with self._lock:
            got = self._read().get(month_of(now))
        return {m: dict(r) for m, r in got.items() if isinstance(r, dict)} if isinstance(got, dict) else {}

    def spent(self, now: float | None = None) -> float:
        """Dollars used this month, over every model."""
        return sum(float(r.get("usd") or 0) for r in self.month(now).values())

    def reached(self, limit: float, now: float | None = None) -> bool:
        """Whether this month's use has reached the limit (dollars)."""
        return self.spent(now) >= limit
