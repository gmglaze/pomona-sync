"""Request pacing for the online services (WP15): Apple's catalogue and lrclib each get one Spacing, shared by
every thread that asks them, so two previews running at once can never both send a request inside the gap.

It used to be a module global read and written without a lock: two threads could both read the old time, both see
the gap had passed, and both send. Now the whole step (read the clock, wait out the rest of the gap, note the time)
runs under a lock, on a monotonic clock, which a change of the computer's own clock can't move."""

import threading
import time
from collections.abc import Callable


class Spacing:
    """Calls at least gap seconds apart, across threads: wait() returns once it is this caller's turn."""

    def __init__(
        self,
        gap: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.gap = gap
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._last: float | None = None  # when the last call went (None: none yet, so the first goes at once)

    def wait(self) -> None:
        """Wait out what is left of the gap since the last call, then count this one as made now. The lock is held
        while waiting, so a second caller waits for its own turn after this one."""
        with self._lock:
            last, now = self._last, self._clock()
            if last is not None and now - last < self.gap:
                self._sleep(self.gap - (now - last))
                now = self._clock()
            self._last = now
