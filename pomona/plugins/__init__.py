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
  (h) job_ended     (API 3) every job that ends, of any kind, handed over off the job's thread: plans it makes from it
  (i) match_album   (Pomona's own plugins) which Apple album an album being imported is; every import asks it
  (j) after_send    (Pomona's own plugins) a finished send, with its folder and flagged songs: Auto-import files it
  (k) zip_folder    (Pomona's own plugins) where a dropped zip is extracted; (l) activity_rows: Ready to import's rows
  (m) bought_song, join_bought   (Pomona's own plugins) a bought song: does a plugin want it, and placing it
  (n) kept_folders  (Pomona's own plugins) folders Pomona reads and never writes (Archive's); registry.kept asks
API 2 adds (base.py): routes of its own, job lanes and other job options, settings kept where they were, album
check contributors (album_checks), the filing gate (holds_folder, folder_moved), Cleanup tools, a program folder,
window scripts and styles (ui_scripts, ui_styles), and what the installed app carries (shipped, selfcheck). API 3
adds job_ended (every job that ends, handed to the plugins that listen) and settings of several lines ("lines"). A
plugin folder says which API it was written for: one written for API 1 or 2 loads and runs as it did, and one that uses
a part of a later API must say so ("api": 2 or 3), so an older Pomona refuses it plainly instead of ignoring what it
relies on.
What a plugin finds or is dropped becomes a plan (Proposal) that waits for the owner's Go, unless its hands-off
setting (found) or drop setting (dropped) says it goes straight through."""

import os
from pathlib import Path

from ..core.albummatch import MatchAnswer, MatchAsk
from .ai_matching import AiMatching
from .archive import Archive
from .auto_import import AutoImport
from .base import API, Drop, DropItem, JobEnded, JobKind, Plugin, Proposal, SentAlbum, Setting, Status, Step
from .convert_mp3 import ConvertMp3
from .explicit_content import ExplicitContent
from .phone_sync import PhoneSync
from .purchases import Purchases
from .registry import (
    REGISTRY,
    Config,
    Registry,
    after_send,
    album_contributors,
    album_policy,
    bought_song,
    cleanup_tools,
    config_of,
    enabled,
    first_start,
    folder_moved,
    holds_folder,
    housekeeping,
    join_bought,
    kept,
    kept_folders,
    match_album,
    matching,
    own_setting,
    placed_tools,
    program_folders,
    zip_folder,
)
from .registry import home as _home
from .registry import selfcheck as _selfcheck
from .tag_cleanup import TagCleanup

# every Pomona has these (each off until on)
BUILTIN: tuple[type[Plugin], ...] = (
    ExplicitContent,
    TagCleanup,
    PhoneSync,
    ConvertMp3,
    Archive,
    AiMatching,
    AutoImport,
    Purchases,
)


def register_builtin() -> None:
    for cls in BUILTIN:
        if REGISTRY.get(cls.id) is None:
            REGISTRY.register(cls())
    if os.environ.get("POMONA_EXAMPLE_PLUGIN") == "1":  # for trying the framework in the window
        from .example import Example

        if REGISTRY.get(Example.id) is None:
            REGISTRY.register(Example())


register_builtin()


def selfcheck() -> list[str]:
    """`pomona selfcheck`: what the installed app is missing for the plugins every Pomona has, on or not."""
    return _selfcheck([REGISTRY.get(cls.id) or cls() for cls in BUILTIN])


def shipped() -> list[tuple[str, str]]:
    """What tools/build_exe.py bundles for the plugins every Pomona has: each one's window files (from its package,
    to the same place in the app) and the files it ships, as (source from the repository's root, folder in the app)."""
    root = Path(__file__).resolve().parent.parent.parent
    out = []
    for cls in BUILTIN:
        pkg = _home(REGISTRY.get(cls.id) or cls())
        for n in (*cls.ui_scripts, *cls.ui_styles):
            f = pkg / n
            out.append((f.relative_to(root).as_posix(), f.parent.relative_to(root).as_posix()))
        out += list(cls.shipped)
    return out


__all__ = [
    "API",
    "BUILTIN",
    "REGISTRY",
    "Config",
    "Drop",
    "DropItem",
    "JobEnded",
    "JobKind",
    "MatchAnswer",
    "MatchAsk",
    "Plugin",
    "Proposal",
    "Registry",
    "SentAlbum",
    "Setting",
    "Status",
    "Step",
    "after_send",
    "album_contributors",
    "album_policy",
    "bought_song",
    "cleanup_tools",
    "config_of",
    "enabled",
    "first_start",
    "folder_moved",
    "holds_folder",
    "housekeeping",
    "join_bought",
    "kept",
    "kept_folders",
    "match_album",
    "matching",
    "own_setting",
    "placed_tools",
    "program_folders",
    "register_builtin",
    "selfcheck",
    "shipped",
    "zip_folder",
]
