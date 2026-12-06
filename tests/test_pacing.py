"""The online services' request pacing (core/pacing.py, WP15): one Spacing per service, shared by every thread.
Two threads asking at the same moment go a full gap apart. The interleaving is forced with a fake clock: the first
caller to read the clock waits there for the second, so if nothing kept them apart both would read the same time
before either noted its own, and both would go at once (the last test shows that is what a lock-less one does)."""

import contextlib
import threading

import pytest

from pomona.core import catalog, pacing
from pomona.plugins.explicit_content import lyricscheck


class MeetingClock:
    """A clock both threads share. Time stands still unless sleep() moves it. The first read waits up to `meet`
    seconds for a second caller to read it too; a caller held back by a lock never comes, and the read goes on."""

    def __init__(self, meet: float):
        self.now, self.sleeps = 100.0, []
        self._meet = threading.Barrier(2, timeout=meet)

    def time(self):
        with contextlib.suppress(threading.BrokenBarrierError):
            self._meet.wait()
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


def two_at_once(spacing, clock):
    """Two threads call spacing.wait() at the same moment; returns the clock's time as each went, in order."""
    start, went, lock = threading.Barrier(2), [], threading.Lock()

    def ask():
        start.wait()
        spacing.wait()
        with lock:
            went.append(clock.now)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not any(t.is_alive() for t in threads)
    return sorted(went)


def test_two_threads_asking_at_once_go_a_full_gap_apart():
    clock = MeetingClock(meet=0.2)
    went = two_at_once(pacing.Spacing(3.1, clock=clock.time, sleep=clock.sleep), clock)
    assert went == [100.0, 103.1] and clock.sleeps == [3.1]


def test_without_the_lock_the_same_two_threads_would_both_go_at_once():
    """What the test above catches: the same step with no lock (the module global it replaced) lets both through."""
    clock = MeetingClock(meet=5)
    spacing = pacing.Spacing(3.1, clock=clock.time, sleep=clock.sleep)
    spacing._lock = contextlib.nullcontext()
    assert two_at_once(spacing, clock) == [100.0, 100.0] and clock.sleeps == []


def test_the_first_call_goes_at_once_and_a_late_one_does_not_wait():
    clock = MeetingClock(meet=0)
    s = pacing.Spacing(1.0, clock=clock.time, sleep=clock.sleep)
    s.wait()
    clock.now += 0.25
    s.wait()  # three quarters of the gap still to go
    clock.now += 5
    s.wait()  # long after: no wait
    assert clock.sleeps == [0.75]


@pytest.mark.real_pacing
@pytest.mark.parametrize("module, gap", [(catalog, catalog.MIN_GAP), (lyricscheck, 1.0)])
def test_each_service_has_one_spacing_on_a_monotonic_clock(module, gap):
    import time

    s = module._spacing
    assert isinstance(s, pacing.Spacing) and s.gap == gap and s._clock is time.monotonic
