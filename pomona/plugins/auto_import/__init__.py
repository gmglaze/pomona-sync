"""Auto-import, one of Pomona's own plugins (id "auto_import"), off for a new install and switched on in Settings,
Plugins (the owner, 14 Dec 2026: "separate it out into an auto-import plugin which enables the feature to watch a
specific directory (the new one)"). Every optional feature that only some owners want is a plugin, and the app's basic
functions work fully without it: drag and drop, Import, the command line and the automation inbox import albums with
this plugin off, and a dropped zip is extracted into Pomona's own unzipped folder.

With it on, Pomona watches one folder, the incoming folder (Settings' file_from), where albums wait until they are sent:

  listing.py     what waits there: the album folders (and the albums in a folder of several), the zips, newest first
  readycheck.py  Ready to import offers only real albums: each is looked up in Apple's catalogue in the background, one
                 at a time, and the answer kept in <data>/ready_check.json; with a matching plugin on it is asked too
  rows.py        Ready to import's rows in Activity (the activity_rows hook): an album's Import button, a zip's Extract
                 and import, a note of how many albums are being checked or aren't offered
  routes.py      GET /api/plugin/auto_import/incoming (the list) and art/<key> (an album's cover)
  filing.py      a finished album's folder moves to the done folder (the after_send hook), once it is on the main iPod,
                 checked, its tags written back and no other plugin's gate (Plugin.holds_folder) holds it
  ui/ready.js    what the window draws on those rows and on an import's row (the E chip, Matched by, the Actions menu,
                 Offer anyway, where the folder went)

Its three settings stay at the top of settings.json where they always were (Setting.stored_as): file_done, file_from
and file_to, so an install that used the incoming folder before carries its values over untouched, and starts_on
switches the plugin on for it, once, so it keeps working as before. Switched off: nothing reads the incoming folder, the
ready check thread asks Apple about nothing more, Activity has no Ready to import and nothing is filed; switched on
again, everything is back and the kept answers are reused. Other plugins' parts stay theirs: the Archive plugin's chart
packs (Plugin.keeps_off) and the filing gates (Plugin.holds_folder, folder_moved) are asked by this plugin now."""

from __future__ import annotations

import importlib
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import config
from ..base import Plugin, SentAlbum, Setting, Status
from . import filing, rows
from . import routes as _routes

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)


class AutoImport(Plugin):
    id = "auto_import"
    name = "Auto-import"
    description = (
        "Watches an incoming folder: albums waiting there are listed in Activity's Ready to import for a one-click "
        "import, dropped zips are extracted there, and finished albums move to a done folder. Drag and drop and Import "
        "work without it."
    )
    part_of_pomona = True
    settings = (
        Setting(
            "file_from",
            "Incoming folder",
            "Albums directly in this folder (and the albums in a folder of several there) are listed in Activity's "
            "Ready to import, and filed once finished. Zips you drop are extracted here. Must be inside your music "
            "folders.",
            "music_folder",
            "",
            stored_as="file_from",
        ),
        Setting(
            "file_to",
            "Done folder",
            "Where finished albums go. Must be inside your music folders.",
            "music_folder",
            "",
            stored_as="file_to",
        ),
        Setting(
            "file_done",
            "Move finished albums to the done folder",
            "Once an album from the incoming folder is on the iPod, checked, and its cleaned tags are written back to "
            "it, its folder moves to the done folder under its own name. It stays when only some songs were sent, a "
            "plugin holds it (Explicit content, for a song waiting for a decision), or the done folder has that name "
            "already; its row in Activity says why.",
            "bool",
            False,
            stored_as="file_done",
        ),
    )
    routes = _routes.ROUTES
    ui_scripts = ("ui/ready.js",)

    def starts_on(self) -> str:
        """On for an install that used the incoming folder before (it had one set, or filing on): this feature of the
        app became a plugin on 15 Dec 2026, and such an install keeps working as it did."""
        s = config.settings()
        if str(s.get("file_from") or ""):
            return "an incoming folder was set before this feature became a plugin"
        if s.get("file_done") is True:
            return "filing finished albums was on before this feature became a plugin"
        return ""

    def after_send(self, sent: SentAlbum, settings: Mapping[str, object]) -> Mapping[str, object] | None:
        """A send has ended: its folder is filed into the done folder when it is finished (filing.py), once it is on the
        main iPod. What happened (or why it stayed) is the send's "filed", which History shows."""
        if not sent.main:
            return None
        out = filing.file_album(sent.manager, sent.job, sent.folder, sent.write_back, sent.flagged)
        return {"filed": out.view()} if out.moved_to or out.why else None

    def zip_folder(self, settings: Mapping[str, object]) -> tuple[Path, str] | None:
        """A dropped zip is extracted into the incoming folder, when one is set and there."""
        inc = str(settings.get("file_from") or "")
        return (Path(inc), "the incoming folder") if inc and Path(inc).is_dir() else None

    def activity_rows(self, host: Host) -> list[dict[str, Any]]:
        """Ready to import: the album folders waiting in the incoming folder and the zips there (rows.py)."""
        return [dict(r) for r in rows._new_rows(_routes.incoming(host))]

    def status(self, host: Host) -> Status:
        """The folder it watches and whether it files, from the settings alone (the window asks this often)."""
        s = host.settings
        if not s.get("file_from"):
            return Status(
                line="No incoming folder yet",
                needs=("Set the incoming folder in Settings, Auto-import: its albums are listed in Ready to import.",),
            )
        filing_on = s.get("file_done") is True and s.get("file_to")
        return Status(
            line=f"Watching {s['file_from']}" + (f"; finished albums go to {s['file_to']}" if filing_on else "")
        )

    def selfcheck(self) -> list[str]:
        """The modules it runs."""
        out = []
        for m in ("listing", "readycheck", "rows", "routes", "filing"):
            name = f"{__package__}.{m}"
            try:
                importlib.import_module(name)
            except Exception as e:  # noqa: BLE001 - every import that fails is listed, whatever it raises
                out.append(f"{name} ({type(e).__name__}: {e})")
        return out
