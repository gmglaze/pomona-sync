"""Shared setup for the plugin framework's tests: the built-in Example plugin registered and switched on, with a
music root holding its music folder and a downloads folder it watches; and a small wait for a job to end."""

import json
import time

import pytest

from pomona import config, jobs
from pomona.plugins import REGISTRY
from pomona.plugins.example import Example


def wait(job, timeout=20.0):
    """Wait for a job (or a job id on a manager) to end; returns it."""
    end = time.time() + timeout
    while job.state in jobs.ACTIVE and time.time() < end:
        time.sleep(0.05)
    assert job.state not in jobs.ACTIVE, f"{job.kind} still {job.state}: {job.log[-5:]}"
    return job


@pytest.fixture
def places(tmp_path):
    """music (the library root) with lm (the plugin's music folder) and new (the incoming folder), and downloads
    outside it; Apple's catalogue and the lyrics screen off, as the tests are offline anyway."""
    music, downloads = tmp_path / "music", tmp_path / "downloads"
    for d in (music / "lm", music / "new", downloads):
        d.mkdir(parents=True)
    config.RULES.write_text(
        json.dumps({"library_roots": [str(music)], "catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}),
        encoding="utf-8",
    )
    return music, downloads


@pytest.fixture
def example(places):
    """The Example plugin, registered and switched on, watching downloads and filing into music/lm."""
    music, downloads = places
    plugin = REGISTRY.register(Example())
    config.save_settings(
        {
            "plugins": {
                "example": {"enabled": True, "settings": {"watch": str(downloads), "music": str(music / "lm")}}
            }
        }
    )
    yield plugin
    REGISTRY.unregister("example")
