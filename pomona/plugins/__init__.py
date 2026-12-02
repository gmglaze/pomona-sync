"""Plugins: features only some owners want, shipped with Pomona and off until switched on in Settings, Plugins.

A plugin is a module in this package, registered below (BUILTIN), or comes from a plugin folder the owner added in
Settings and trusted (external.py: loaded only while its files are the ones trusted). Nothing is loaded from entry
points or other installed packages. Every plugin gets the same checks as the rest of the app: its
settings are checked as config checks every setting, its jobs run on Pomona's job queue, the paths it is given come
through the API's path checks, and the window's routes for it get the Handler's ordered checks.

  base.py      the contract: Plugin and its hooks, Setting, Drop and DropItem, Proposal and Step, JobKind, Status
  registry.py  the registered plugins, their settings under "plugins" in settings.json, album_policy()
  runtime.py   the plugins at work: drops, the watcher's looks, Plan then Go, their jobs, the window's views
  external.py  plugin folders: the manifest, the SHA-256 the owner trusts, loading and checking them
  example.py   a small plugin the tests use (registered only with POMONA_EXAMPLE_PLUGIN=1)

The hooks (docs/architecture.html, Plugins):
  (a) claim         dropped paths, before the generic import: a plugin takes its own zips or folders
  (b) watch         its folders, looked at on an interval from the watcher's loop; cheap, names and sizes only
  (c) jobs          its own kinds of job ("<id>.<name>"), with Activity's log and a report like every other
  (d) album_policy  how the checks and the tag cleaner treat the albums it owns (core/albumpolicy.py)
  (e) send          JobContext.send: a dropped plan's album to the iPod shown, a found one's to the main iPod only
  (f) status        what it is watching, doing and what needs the owner; the window adds its plans with Go and Skip
API 2 adds (base.py): routes of its own, job lanes and other job options, settings kept where they were, album
check contributors (album_checks), the filing gate (holds_folder, folder_moved), Cleanup tools and a program folder.
What a plugin finds or is dropped becomes a plan (Proposal) that waits for the owner's Go, unless its hands-off
setting (found) or drop setting (dropped) says it goes straight through."""

import os

from .base import API, Drop, DropItem, JobKind, Plugin, Proposal, Setting, Status, Step
from .registry import (
    REGISTRY,
    Config,
    Registry,
    album_contributors,
    album_policy,
    cleanup_tools,
    config_of,
    enabled,
    folder_moved,
    holds_folder,
    program_folders,
)

BUILTIN: tuple[type[Plugin], ...] = ()  # the plugins every Pomona has (each off until switched on)


def register_builtin() -> None:
    for cls in BUILTIN:
        if REGISTRY.get(cls.id) is None:
            REGISTRY.register(cls())
    if os.environ.get("POMONA_EXAMPLE_PLUGIN") == "1":  # for trying the framework in the window
        from .example import Example

        if REGISTRY.get(Example.id) is None:
            REGISTRY.register(Example())


register_builtin()

__all__ = [
    "API",
    "BUILTIN",
    "REGISTRY",
    "Config",
    "Drop",
    "DropItem",
    "JobKind",
    "Plugin",
    "Proposal",
    "Registry",
    "Setting",
    "Status",
    "Step",
    "album_contributors",
    "album_policy",
    "cleanup_tools",
    "config_of",
    "enabled",
    "folder_moved",
    "holds_folder",
    "program_folders",
    "register_builtin",
]
