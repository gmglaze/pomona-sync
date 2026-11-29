"""Logging (WP14): one logger per module under "pomona", every swallowed exception logged or caught by its type,
the app version in each job's report, and no token in any log line."""

import importlib
import logging
import pkgutil

import pomona

# Importing pomona.__main__ would run the command line.
MODULES = sorted(m.name for m in pkgutil.walk_packages(pomona.__path__, "pomona.") if m.name != "pomona.__main__")


def test_each_module_logs_to_its_own_logger_under_pomona():
    """app.log keeps everything: a module's logger has no handler or level of its own, so its records go up through
    "pomona" to the root logger's file handler, with the module's name in the line."""
    seen = []
    for name in MODULES:
        mod = importlib.import_module(name)
        for attr in ("log", "logger"):
            lg = getattr(mod, attr, None)
            if isinstance(lg, logging.Logger):
                seen.append(name)
                assert lg.name == name, f"{name}.{attr} is {lg.name!r}; use logging.getLogger(__name__)"
                assert lg.handlers == [] and lg.level == logging.NOTSET and lg.propagate, name
    assert {"pomona.server", "pomona.jobs.manager", "pomona.updater"} <= set(seen)
    top = logging.getLogger("pomona")
    assert top.handlers == [] and top.propagate
