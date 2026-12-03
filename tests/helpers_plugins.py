"""Shared helpers for the plugin framework's tests: a small wait for a job to end. Their fixtures (places, example) are
in conftest.py."""

import time

from pomona import jobs


def wait(job, timeout=20.0):
    """Wait for a job (or a job id on a manager) to end; returns it."""
    end = time.time() + timeout
    while job.state in jobs.ACTIVE and time.time() < end:
        time.sleep(0.05)
    assert job.state not in jobs.ACTIVE, f"{job.kind} still {job.state}: {job.log[-5:]}"
    return job
