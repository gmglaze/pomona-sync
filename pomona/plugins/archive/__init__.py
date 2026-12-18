"""Archive, one of Pomona's own plugins (id "archive"): every album that goes through Pomona reaches the archive
folder (Settings, Import and filing: a NAS, say), copied at each stage of the flow (the owner's decision, 5 Dec 2026).
Off until switched on in Settings, Plugins, like every plugin; Pomona works exactly as before while it is off, and the
rest of Pomona only reads the archive folder, as a kept folder (Plugin.kept_folders, registry.kept): this plugin is the
only one that writes there. The archive folder is this plugin's own setting (17 Dec 2026, "Archive folder"), kept at the
top of settings.json under the key it always had (Setting.stored_as: "archive_folder"), so an install that set it
before carries it over untouched, and an older Pomona still finds it.

  1. after an import: once a send has put a whole album folder on an iPod and written its cleaned tags back, the
     folder is copied to the archive (even with a flagged song still waiting for its explicit scan);
  2. clean versions: once Make clean versions (explicit.clean) has made CLEAN copies in an album folder, the archive's
     copy mirrors the PC's: the CLEAN files copied, and the originals under their old names moved to the archive's
     _to_delete beside the album;
  3. later changes: any later change to the folder (a tag fix, a clean copy made again, a cover) is mirrored the same
     way, found by its watch;
  4. filing moves the folder on the PC (folder_moved): nothing changes in the archive, the record follows the folder;
  5. an import from the archive (17 Dec 2026): a folder or songs dropped from the archive folder, or its import button
     (POST /api/plugin/archive/import), are copied to a temporary folder on this PC, imported from there like any
     local album, and what the import changed is written back over the archive's files (the old ones to its
     _to_delete) by the sync of 3; nothing changed, nothing written. The copy is removed once the archive has every
     change and no explicit song waits.

Where an album goes in the archive (<Category>\\<Artist>\\<Album folder>) is place.py's; copying it, with every file
checked and nothing deleted, mirror.py's. An album another plugin owns (a release that copies itself) is left alone,
and albums from before it was switched on are not copied (no backfill).

  events.py  what a job that ended means for it (Plugin.job_ended, API 3): a send that ended well, a clean job
  pairs.py   its record of each album folder and its copy (<data>/plugins/archive/pairs.json)
  place.py   where an album goes: an artist folder that is there, else the genre map, else it waits
  mirror.py  the checked copy, the album put together and renamed into place, the archive's _to_delete
  look.py    which albums need a plan (its watch, every few minutes, and straight after a job it heard of)
  plan.py    the plans, waiting for Go (or straight through with hands-off on)
  job.py     its jobs, archive.copy, archive.sync and archive.import, on its own lane
  imports.py what asks for an import from the archive (a drop's claim, the window's route) and its plan
  fetch.py   the checked copy of an archive album to this PC's temporary folder, with its speed
  staging.py the temporary copies: followed after their send, removed once nothing needs them, Activity's lines

The archive in Albums and Songs (17 Dec 2026, the owner: "faded tiles for what the iPod shown doesn't have, a muted
import button on each that lights up on hover"): the plugin keeps an index of the archive folder in its own data and
fills the window's view scope (app.js viewScope), so Albums and Songs can show the archive beside the iPod's, or alone.
With the plugin off or no archive folder set the views are exactly as they were. Albums that a plugin treats specially
when they are imported are ordinary albums there, and so are the Pimsleur courses; the folders left out of the index
are a setting.

  index.py   the index (SQLite in its folder): albums, songs' tags and lengths, covers; looked at again only where a
             folder changed, built in pieces and resumable
  tags.py    a song's tags, length and cover read from the start of the file alone, never the audio
  worker.py  the short-lived thread that builds and keeps the index (started by the watch and after a copy)
  onipod.py  which indexed albums and songs the iPod shown has, from the index and its library, never the archive
  api.py     the routes: state, items, album and cover, for the window
  ui/        the window's script and style: the switch, the faded tiles and rows, the import button"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ... import config
from ..base import ActivityNote, Drop, DropItem, JobEnded, JobKind, Plugin, Proposal, Route, SentAlbum, Setting, Status
from . import api, events, imports, index, look, place, staging, worker
from .pairs import SYNC, Pairs, under

if TYPE_CHECKING:
    from ..runtime import Host, JobContext

LANE = "archive"


def _copy(ctx: JobContext) -> dict[str, object]:
    from . import job

    return _indexed(ctx, job.first(ctx))


def _sync(ctx: JobContext) -> dict[str, object]:
    from . import job

    return _indexed(ctx, job.sync(ctx))


def _indexed(ctx: JobContext, out: dict[str, object]) -> dict[str, object]:
    """A copy or sync that ended: the album's folder in the archive is looked at again in the index, that album only."""
    worker.touch(ctx.host, out.get("archive"))
    return out


def _import(ctx: JobContext) -> dict[str, object]:
    from . import job

    return job.import_(ctx)


class Archive(Plugin):
    id = "archive"
    name = "Archive"
    description = (
        "Copies each album Pomona imports into your archive folder (your NAS, say), by category and artist, and keeps "
        "that copy in line with this PC's. Its index lets Albums and Songs show what only the archive has, to import."
    )
    part_of_pomona = True
    claims_drops = True  # a drop from the archive folder is its own (imports.claim); hands-off decides whether it goes
    settings = (
        Setting(
            "folder",
            "Archive folder",
            "Where every album ends up (your NAS, say). Pomona looks there for a song's MP3 when you ask for a "
            "scan and it has no copy on this PC, and reads it there; only this plugin writes there, when it "
            "copies albums.",
            "path",
            "",
            stored_as="archive_folder",
        ),
        Setting(
            "after_import",
            "Copy after an import",
            "Once an album is sent and its cleaned tags are written back, its folder is copied to the archive.",
            "bool",
            True,
        ),
        Setting(
            "clean_versions",
            "Copy clean versions",
            "Once Make clean versions has made CLEAN copies of an album's songs, they are copied to the archive too, "
            "and the originals there move to the archive's _to_delete.",
            "bool",
            True,
        ),
        Setting(
            "later_changes",
            "Copy later changes",
            "A later change to an album already copied (a tag fix, a new cover) is copied too; a file the album no "
            "longer has moves to the archive's _to_delete.",
            "bool",
            True,
        ),
        Setting(
            "genres",
            "Genre map",
            "One Genre = Category a line; a * matches anything (*Latin* = Espanol). An album whose album artist has "
            "no folder in the archive yet goes into the category its genre names, in a new folder for the artist; one "
            "whose genre isn't here waits until you add it.",
            "lines",
            place.DEFAULT_GENRES,
            validate=place.check_genres,
        ),
        Setting(
            "charts",
            "Chart folders",
            "One Folder name = Place a line; * matches anything (Billboard Hot 100* = Charts\\Billboard Hot 100). An "
            "album whose folder name fits a line goes to that place in the archive, kept apart from the artists' "
            "albums, before the artist folder or the genre map is tried.",
            "lines",
            place.DEFAULT_CHARTS,
            validate=place.check_charts,
        ),
        Setting(
            "left_out",
            "Archive folders left out of the index",
            "One folder name a line: folders directly in the archive folder that Albums and Songs don't show (_new, "
            "which you review later, and e-Books). Everything else in the archive is indexed as ordinary albums.",
            "lines",
            index.DEFAULT_LEFT_OUT,
            validate=index.check_left_out,
        ),
    )
    jobs = (
        JobKind("copy", "Copy to the archive", _copy, lane=LANE),
        JobKind("sync", "Bring the archive's copy up to date", _sync, lane=LANE),
        JobKind("import", "Import from the archive", _import, lane=LANE),
    )
    watch_every = look.WATCH_EVERY
    routes = (
        imports.ROUTE,  # POST import: an album or songs from the archive, for the window's button (imports.py)
        Route("state", "GET", api.state),
        Route("items", "GET", api.items),
        Route("album", "GET", api.album),
        Route("cover", "GET", api.cover, file=True, parts=(r"[0-9]{1,9}\.jpg",)),
    )
    ui_scripts = ("ui/archive.js",)
    ui_styles = ("ui/archive.css",)

    def job_ended(self, host: Host, job: JobEnded) -> list[Proposal]:
        """A send that ended well, or a clean job, noted in the record; the look that makes their plans is started
        (on the runtime's own thread). Its plans come from that look, so this returns none."""
        store, s = Pairs(host.state_dir), host.settings
        want = False
        if job.kind == "send" and (staged := staging.send_ended(host, store, job)) is not None:
            want = staged  # the temporary copy of an import from the archive
        elif (got := events.sent(job)) is not None:
            want = _sent(host, store, *got)
        for folder in events.cleaned(job) if s.get("clean_versions") is True else []:
            pair = store.find(place.album_root(folder))
            if pair is not None and pair.archive:
                store.update(pair.id, want=SYNC)
                want = True
        if want or staging.settling(store):  # a copy waiting to be removed looks again whenever a job ends
            look.start(host)
        return []

    def claim(self, host: Host, drop: Drop) -> list[tuple[DropItem, Proposal | None]]:
        """A folder or songs dropped from the archive folder: taken here, never imported straight from the archive."""
        return imports.claim(host, drop)

    def after_send(self, sent: SentAlbum, settings: Mapping[str, object]) -> Mapping[str, object] | None:
        """A send of an import's temporary copy: the songs it flagged as maybe explicit, noted for the removal of the
        copy (staging.py). Nothing for any other folder."""
        store = Pairs(config.DATA / "plugins" / self.id)
        pair = store.find(sent.folder)
        if pair is not None and pair.staged:
            store.update(pair.id, flagged=list(sent.flagged), send_uid=sent.job.uid)
        return None

    def housekeeping(self, now: float, settings: Mapping[str, object]) -> None:
        """Temporary copies a crash left, with no record of them, removed after a week."""
        staging.tidy(config.DATA / "plugins" / self.id, now)

    def activity(self, host: Host) -> list[ActivityNote]:
        """What became of each import from the archive, for its row in Activity (staging.notes)."""
        return staging.notes(host.state_dir)

    def watch(self, host: Host) -> list[Proposal]:
        """Its look at the albums it keeps (look.py): a plan for each that needs one, from the runtime's own thread; and
        the index's (worker.py), on a thread of its own, which does nothing when nothing is due."""
        if look.due(host):
            look.start(host)
        worker.start(host)
        return []

    def kept_folders(self, settings: Mapping[str, object]) -> Sequence[Path]:
        """The archive folder: Pomona reads it and never writes there (a send's tag write-back, a rename, a clean copy,
        a filing), but this plugin's own copies (17 Dec 2026)."""
        root = folder_of(settings)
        return [root] if root is not None else []

    def keeps_off(self, host: Host, folders: list[Path]) -> dict[str, str]:
        """The chart packs among the incoming folder's albums (their names fit a line of the chart folders setting):
        kept there for remixes and archived as they are, not for the iPod, so Ready to import leaves them out (the
        owner, 14 Dec 2026)."""
        charts = place.chart_map(host.settings.get("charts"))
        return {str(f): "a chart pack" for f in folders if charts and place.chart_for(f.name, charts)}

    def folder_moved(self, old: Path, new: Path, settings: Mapping[str, object]) -> None:
        """Filing moved an album folder on this PC: its record follows; nothing changes in the archive."""
        Pairs(config.DATA / "plugins" / self.id).moved(old, new)

    def status(self, host: Host) -> Status:
        """Where it copies to and how many albums so far; what needs the owner: the archive folder to set, the archive
        out of reach at the last look, an album waiting for its genre. Never looks at the archive itself (the window
        asks for this often, and a NAS out of reach can take seconds to say so)."""
        root = folder_of(host.settings)
        every = Pairs(host.state_dir).all()
        items, staged = [p for p in every if not p.staged], [p for p in every if p.staged]
        copied, waiting = sum(1 for p in items if p.archive), sum(1 for p in items if not p.archive)
        needs = []
        if root is None:
            needs.append("Set the archive folder in this plugin's settings: albums are copied there.")
        elif look.out_of_reach(root):
            wait = f"{_albums(waiting)} {'waits' if waiting == 1 else 'wait'}"
            needs.append(f"The archive folder isn't reachable now: {wait}, copied once it is back.")
        needs += [f"{p.name} waits: {p.note}." for p in items if p.note and not p.archive][:5]
        needs += [f"{p.name}, imported from the archive: {p.note}." for p in staged if p.note][:5]
        where = f"into {root}" if root else "into the archive folder"
        line = f"Copies each album Pomona imports {where}: {_albums(copied)} copied so far"
        line += f", {waiting} waiting" if waiting else ""
        line += f"; {_albums(len(staged))} being imported from it" if staged else ""
        return Status(line=line, doing=_indexing(host, root), needs=tuple(needs))


def folder_of(settings: Mapping[str, object]) -> Path | None:
    """The archive folder in a plugin's checked settings, or None when none is set."""
    v = settings.get("folder")
    return Path(v) if isinstance(v, str) and v.strip() else None


def _indexing(host: Host, root: Path | None) -> str:
    """The index's progress as the status says it ("Archive index: 1,240 of 2,970 albums" while it builds), else what it
    holds; "" when there is no archive folder or nothing has been indexed. Reads the index only."""
    if root is None:
        return ""
    s = worker.index_of(host).state(str(root))
    if s["listing"]:
        return f"Archive index: listing the archive ({s['albums']:,} albums found so far)"
    if s["building"] and s["albums"]:
        return f"Archive index: {s['done']:,} of {s['albums']:,} albums"
    return f"Archive index: {s['albums']:,} albums, {s['songs']:,} songs" if s["albums"] else ""


def _albums(n: int) -> str:
    return f"{n} album{'' if n == 1 else 's'}"


def _sent(host: Host, store: Pairs, folder: Path, artist: str) -> bool:
    """A send that ended well: a new album's first copy noted (Copy after an import), or, for an album copied before,
    a look for its changes (Copy later changes). False for one left alone: an album in the archive itself, or one
    another plugin owns."""
    root, s = folder_of(host.settings), host.settings
    folder = place.album_root(folder)  # one disc of an album of several: the album is the folder above
    if (root is not None and under(folder, root)) or host.album_policy(folder, artist).owner:
        return False
    pair = store.find(folder)
    if pair is not None:
        return bool(s.get("later_changes") is True if pair.archive else s.get("after_import") is True)
    if s.get("after_import") is not True:
        return False
    store.add(folder)
    return True
