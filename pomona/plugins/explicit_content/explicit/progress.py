"""A scan job's progress: how far through its songs it is, as a fraction (Job.progress, a % in Activity and on the
album's tile).

Each song counts by its length, since a longer song takes longer. Within a song the stages count by their share of a
scan's time, measured on 8 Dec 2026 (Afrojack's four songs on the home server: the two full passes 45%, the small
model's re-reads 25%, locating the words 20%, the excerpts 10%), and each moves with the worker's progress lines: a
window, a word, an excerpt. A stage a song doesn't need (nothing to re-read, a Scan again that heard nothing new) is
skipped, so the bar jumps ahead; it never goes back. Finding the song, Apple and the lyrics take seconds and count
as nothing. The shares vary from song to song (Dynamite spent longer re-reading and locating than listening, As Your
Friend all its time listening), so the % is a guide, not a promise."""

import re
from collections.abc import Callable, Mapping, Sequence

STAGES: tuple[tuple[str, float], ...] = (("passes", 0.45), ("rereads", 0.25), ("locate", 0.20), ("probes", 0.10))
_START = {name: sum(w for _, w in STAGES[:i]) for i, (name, _) in enumerate(STAGES)}
_SHARE = dict(STAGES)
_WINDOW = re.compile(r"^(\S+): window (\d+) of (\d+)$")
_WORD = re.compile(r"^locate: word (\d+) of (\d+)$")
_PROBE = re.compile(r"^probes: \S+ done$")


def stage_of(op: str, payload: Mapping[str, object]) -> str | None:
    """The stage a worker request is: the full passes, the small model's re-reads, locating words, the excerpts; None
    for any other (a clean's render, the ping)."""
    if op == "asr":
        passes = payload.get("passes")
        names = [p.get("name") for p in passes if isinstance(p, Mapping)] if isinstance(passes, list) else []
        return "rereads" if names == ["small"] else "passes"
    return {"locate": "locate", "probes": "probes"}.get(op)


def reader(op: str, payload: Mapping[str, object]) -> Callable[[str], float | None]:
    """For one worker request: a function from each of its progress lines to how far through it the request is
    (0 to 1), or None for a line that doesn't say. A window or a word is said as it starts, an excerpt once done."""
    passes = payload.get("passes")
    names = [str(p.get("name")) for p in passes if isinstance(p, Mapping)] if isinstance(passes, list) else []
    items = payload.get("items")
    n_items = len(items) if isinstance(items, list) else 0
    seen: dict[str, tuple[int, int]] = {}  # pass name -> (windows started, its windows)
    probes = [0]

    def read(line: str) -> float | None:
        line = line.strip()
        if m := _WINDOW.match(line):
            name = m.group(1)
            seen[name] = (int(m.group(2)), int(m.group(3)))
            per = max(n for _, n in seen.values())  # a pass not started yet: as long as the longest one that has
            order = names if name in names else [name]
            total = sum(seen[n][1] if n in seen else per for n in order)
            now = order.index(name)  # the passes run in order: those before this one are done, those after not begun
            done = sum((seen[n][1] if n in seen else per) for n in order[:now]) + seen[name][0] - 1
            return done / total if total else None
        if m := _WORD.match(line):
            return (int(m.group(1)) - 1) / int(m.group(2)) if int(m.group(2)) else None
        if _PROBE.match(line) and n_items:
            probes[0] += 1
            return min(1.0, probes[0] / n_items)
        return None

    return read


class ScanProgress:
    """A scan job's progress over its songs (lengths in seconds, one per song, in the order they are scanned), told
    to report (a fraction, 0 to 1) whenever it moves."""

    def __init__(self, lengths: Sequence[float], report: Callable[[float], object]) -> None:
        sane = [x if x > 0 else 0.0 for x in lengths]
        if not sane or not any(sane):
            sane = [1.0] * max(1, len(lengths))  # no lengths known: each song counts the same
        else:
            typical = sum(sane) / len([x for x in sane if x]) or 1.0
            sane = [x or typical for x in sane]  # a song whose length wasn't read counts as a typical one
        total = sum(sane)
        self.weights = [x / total for x in sane]
        self.starts = [sum(self.weights[:i]) for i in range(len(self.weights))]
        self.report = report
        self.song = 0
        self.within = 0.0  # how far through the current song (0 to 1)

    def value(self) -> float:
        if self.song >= len(self.weights):
            return 1.0
        return min(1.0, self.starts[self.song] + self.weights[self.song] * self.within)

    def song_start(self, i: int) -> None:
        self.song, self.within = i, 0.0
        self.report(self.value())

    def stage(self, name: str, fraction: float) -> None:
        """A stage of the current song is this far along (0 to 1): its start, a progress line, its end."""
        if name not in _SHARE:
            return
        f = min(1.0, max(0.0, fraction))
        self.within = max(self.within, _START[name] + _SHARE[name] * f)
        self.report(self.value())

    def song_done(self, i: int) -> None:
        self.song, self.within = i, 1.0
        self.report(self.value())
