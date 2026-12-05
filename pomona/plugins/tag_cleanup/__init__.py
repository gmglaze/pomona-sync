"""Tag cleanup, one of Pomona's own plugins (id "tags"), living in Cleanup: the titles a new import leaves with an
underscore that Pomona couldn't settle on its own, listed with their choices for the owner to pick (4 Dec 2026).

What Pomona settles itself, with or without this plugin: Apple's official title for a song the catalogue matched,
and an underscore in an English contraction or possessive made an apostrophe ("We_ll Be Ok" -> "We'll Be Ok",
core/tagclean). What is left most often stands for a character a file name can't hold (' : / ? ...), and only the
title says which, so:

  titles.py   the rule: what is left, and the titles it could be, likeliest first; its album_checks finding (a note
              for the review and History, the songs kept in the import's report). Never stops an import.
  found.py    its Cleanup tab's list: those songs, from the reports, that still have an underscore and aren't kept
  fix.py      its one job, tags.fix: the title picked, written to the file (old tags backed up, restore-tags undoes)
  routes.py   /api/plugin/tags/list, fix and keep
  cleanup.py  its Cleanup tool (the badge: songs waiting)
  ui/         its tab

An album a plugin's policy owns (with its own title rules) or one whose titles are kept is left alone. New
imports only: what the plugin's checks found. It starts switched on for an install that has imported albums."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..base import JobKind, Plugin
from . import cleanup, titles
from . import routes as _routes

if TYPE_CHECKING:
    from ...core.models import AlbumData, AlbumFindings
    from ..runtime import JobContext


def _fix(ctx: JobContext) -> dict[str, object]:
    from . import fix

    return fix.run(ctx.runtime.manager, ctx.job)


class TagCleanup(Plugin):
    id = titles.ID
    name = "Tag cleanup"
    description = (
        "Lists the song titles a new import leaves with an underscore that Pomona can't settle on its own (Apple's "
        "titles and contractions it does itself), with what each could be, for you to pick."
    )
    part_of_pomona = True
    jobs = (JobKind("fix", "Fix a title", _fix, lane="tags", songs=lambda p: 1),)
    routes = _routes.ROUTES
    cleanup_tools = (cleanup.TOOL,)
    place = "cleanup"
    ui_scripts = ("ui/tags.js",)
    ui_styles = ("ui/tags.css",)

    def album_checks(self, album: AlbumData, settings: Mapping[str, object]) -> AlbumFindings | None:
        return titles.findings(album)

    def starts_on(self) -> str:
        from ... import config

        reports = config.REPORTS
        return "it has imported albums before" if reports.is_dir() and any(reports.glob("send_*.json")) else ""
