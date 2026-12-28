"""Explicit content, one of Pomona's own plugins (id "explicit"): everything that decides whether a song is explicit
and acts on it, reached by the base app only through the plugin API (docs/explicit-plugin-design.html).

  jobs.py      scan, clean and mark (the explicit-content pipeline, explicit/)
  setup.py     setup and remove_worker (Set up audio scan, workersetup/)
  routes.py    its routes at /api/plugin/explicit/... (the listening queue, decisions, flagged songs, the worker)
  cleanup.py   its Cleanup tool
  cleancheck.py  the look for clean versions for sale: after an import, on request, and a quiet look each week for eight
               weeks (17 Dec 2026)
  unchecked.py songs neither Apple nor the lyrics could check: the store, the later looks and the plan to send the
               album again when one finds something (26 Dec 2026)
  recordstore.py  the file of records offers.py and unchecked.py keep
  offers.py    the offers found (<data>/explicit/clean_offers.json), what the window shows, and the link a click opens
  bought.py    the clean versions the owner buys (Store purchases asks it through bought_song and join_bought): which
               album song a bought song is, and placing it, by the setting "When a clean version arrives"
  stores/      where it looks: Apple's iTunes Store (priced, apple.py), the search pages of six stores for the Find a
               clean version menu (links.py), and the one set of rules for what counts as a clean version (matching.py)
  ui/          its window scripts and styles: the Cleanup tool, the Settings group, the flagged songs in the review
               sheet and in the import's row in Activity

While it is on: the catalogue's flags for an album Apple also sells clean (and for download batches and track by
track matches) and the lyrics screen (album_checks), the filing gate (holds_folder, folder_moved), the ffmpeg folder
its settings name (program_folder), and its jobs, routes, Cleanup tool and Settings group. While it is off none of
these run. What stays in the base app either way: the EXPLICIT added for an album Apple sells only as explicit, the
marker and ITUNESADVISORY conventions, the iPod's explicit flags (flag_explicit), the badges and the clean versus
explicit swap.

Its five settings stay where they always were, at the top of settings.json (Setting.stored_as), with the three that
send scans to the home server's scan service beside them (explicit_where, explicit_server, explicit_shared; that
server's token is kept in a file of its own, explicit/service.py), and its records and worker in <data>/explicit and
<data>/worker (data_folders). Its job kinds keep their old names as aliases, so a queued
explicit_scan or an automation script that names one still works. It starts switched on for an install that used it
before (starts_on), and off for a new one."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.boughtsong import BoughtSong, BoughtUse
from ..base import ActivityNote, JobEnded, JobKind, Params, Plugin, Proposal, Setting
from . import cleancheck, cleanup, offers, stores, unchecked
from . import flagged as _flagged
from . import routes as _routes

if TYPE_CHECKING:
    from ...core.models import AlbumData, AlbumFindings
    from ..runtime import Host, JobContext

# Every kind on one thread: a scan never runs on a worker half made, and a mark never renames a song a scan reads
LANE = "audio"


def _check(name: str) -> Callable[[object], object]:
    """A setting's validator from explicit/worker.py (check_python and the others), imported when it is used."""

    def check(v: object) -> object:
        from .explicit import worker

        fn: Callable[[object], object] = getattr(worker, name)
        return fn(v)

    return check


def _scan(ctx: JobContext) -> dict[str, object]:
    from . import jobs

    return jobs.scan(ctx.runtime.manager, ctx.job)


def _clean(ctx: JobContext) -> dict[str, object]:
    from . import jobs

    return jobs.clean(ctx.runtime.manager, ctx.job, ctx.settings)


def _mark(ctx: JobContext) -> dict[str, object]:
    from . import jobs

    return jobs.mark(ctx.runtime.manager, ctx.job)


def _recheck(ctx: JobContext) -> dict[str, object]:
    folder = Path(str(ctx.params.get("folder") or ""))
    if not folder.is_dir():
        raise ValueError(f"{folder.name} isn't there any more")
    return {"queued": ctx.send(folder)}


def _setup(ctx: JobContext) -> dict[str, object]:
    from . import setup

    return setup.run(ctx.runtime.manager, ctx.job)


def _remove(ctx: JobContext) -> dict[str, object]:
    from . import setup

    return setup.remove(ctx.runtime.manager, ctx.job)


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _what(params: Params) -> str:
    """What a scan is about: the folder's name, or "3 songs from <name>"."""
    what = Path(str(params.get("folder") or "")).name
    files = params.get("files")
    return f"{_count(len(files), 'song')} from {what}" if isinstance(files, list) and files else what


def _scan_songs(params: Params) -> int:
    files = params.get("files")
    if isinstance(files, list) and files:
        return len(files)
    return len(list(Path(str(params["folder"])).glob("*.mp3")))


def _tracks(params: Params) -> int:
    t = params.get("tracks")
    return len(t) if isinstance(t, list) else 0


def _clean_paths(params: Params) -> list[object]:
    """Every original a clean job changes, and the _to_delete folder each one moves to."""
    from .explicit import service

    return list(service.clean_paths(params))


def _clean_title(params: Params) -> str:
    n = _tracks(params)
    return f"Make clean versions of {_count(n, 'song') if n else 'the approved songs'}"


def _signs() -> str:
    """Why an install used explicit content before (Plugin.starts_on), or "" for one that didn't: it has imported an
    album (a send's report, or a tag backup, which is never deleted), the audio scan is switched on, a worker Pomona
    set up is there, or the pipeline has records."""
    from ... import config
    from .workersetup import layout

    reports = config.REPORTS
    if config.settings().get("explicit_scan") is True:
        return "the audio scan is switched on"
    if layout.owned(layout.default()):
        return "Set up audio scan made a worker"
    records = config.DATA / "explicit" / "records"
    if records.is_dir() and any(records.glob("*.json")):
        return "the explicit-content pipeline has records"
    backups = reports / "tag_backups"
    if (reports.is_dir() and any(reports.glob("send_*.json"))) or (
        backups.is_dir() and any(d.is_dir() for d in backups.iterdir())
    ):
        return "it has imported albums before"
    return ""


# Clean versions for sale (17 Dec 2026): kept under the plugin's own entry in settings.json
OFFER_SETTINGS = (
    # Clean versions for sale (17 Dec 2026): kept under the plugin's own entry in settings.json
    Setting(
        "clean_arrives",
        "When a clean version arrives",
        "Replace the explicit song: the clean version takes its place in the album and the explicit song goes to "
        "_to_delete, marked EXPLICIT. Keep both: the explicit song stays in the album, marked EXPLICIT, beside the "
        "CLEAN one. It applies to Pomona's own clean copies and to clean versions you buy (Store purchases); replaced "
        "songs go to _to_delete, never deleted. A clean version you buy always replaces Pomona's own edit of the same "
        "song (two clean copies serve no purpose), and the edit goes to _to_delete: this setting only decides whether "
        "the explicit original stays.",
        "choice",
        "replace",
        choices=(("replace", "Replace the explicit song"), ("keep", "Keep both")),
    ),
    Setting(
        "look",
        "Look for clean versions for sale",
        "After an import of an album with explicit songs, look in the stores below for a clean edition of the "
        "album or clean versions of its songs, and show a $ button where one is for sale. Nothing is ever bought "
        "by Pomona.",
        "bool",
        True,
    ),
    Setting(
        "open_in",
        "Open store pages in",
        "iTunes opens the store's page where iTunes is installed; Your browser opens Apple Music's page.",
        "choice",
        "itunes",
        choices=(("itunes", "iTunes"), ("browser", "Your browser")),
    ),
    *(
        Setting(
            stores.setting_key(st),
            f"Look in {st.name}" if st.kind == "priced" else f"Find a clean version menu: {st.name}",
            "Confirmed clean versions with their prices, best price first (the $ button)."
            if st.kind == "priced"
            else "Opens its own search page from the Find a clean version menu. It has no prices to show.",
            "bool",
            True,
        )
        for st in stores.all_stores()
    ),
)


class ExplicitContent(Plugin):
    id = "explicit"
    name = "Explicit content"
    description = (
        "Flags songs that may be explicit (Apple's catalogue and the lyrics), finds the explicit words in their audio, "
        "lets you listen and make clean copies, and keeps an album in the incoming folder until they are settled. "
        "Clean copies are for your own listening, on your own devices."
    )
    part_of_pomona = True
    settings = (
        Setting(
            "scan",
            "Scan the audio for explicit words",
            "Needs the audio worker: Set up audio scan gets it for you.",
            "bool",
            False,
            stored_as="explicit_scan",
        ),
        Setting(
            "python",
            "Worker's Python",
            "The python.exe of the worker's own install.",
            "path",
            "",
            validate=_check("check_python"),
            stored_as="explicit_python",
        ),
        Setting(
            "worker",
            "Worker script",
            "explicit_worker.py, wherever you keep it.",
            "path",
            "",
            validate=_check("check_script"),
            stored_as="explicit_worker",
        ),
        Setting(
            "models",
            "Model folder",
            "Holds faster-whisper-base, faster-whisper-small and demucs.",
            "path",
            "",
            validate=_check("check_models"),
            stored_as="explicit_models",
        ),
        Setting(
            "ffmpeg",
            "ffmpeg folder",
            "Holds ffmpeg.exe and ffprobe.exe. Empty: the ffmpeg on PATH.",
            "path",
            "",
            validate=_check("check_ffmpeg"),
            stored_as="explicit_ffmpeg",
        ),
        # The home server's scan service (tools/scan_service.py, explicit/remote.py): where each scan step runs
        Setting(
            "where",
            "Where scans run",
            "This PC, or the scan service on the home server (Set up a home server makes what it needs).",
            "choice",
            "pc",
            choices=(("pc", "This PC"), ("server", "The home server")),
            stored_as="explicit_where",
        ),
        Setting(
            "server",
            "Server's address",
            "Its name or IP address, and :port when it isn't 47811. Several, separated by commas, are tried in order:"
            " the home network's first, then one that reaches the server from away (a Meshnet address, say).",
            "text",
            "",
            validate=_check("check_server"),
            stored_as="explicit_server",
        ),
        Setting(
            "shared",
            "Folder the server reads itself",
            "Songs in it are named by their path, not uploaded (the NAS music share, as this PC names it).",
            "path",
            "M:\\Music",  # worker.SHARED_DEFAULT
            validate=_check("check_shared"),
            stored_as="explicit_shared",
        ),
        *OFFER_SETTINGS,
    )
    jobs = (
        JobKind(
            "scan",
            "Scan for explicit words",
            _scan,
            lane=LANE,
            offered=True,
            paths=_routes.folder_paths,
            describe=lambda p: f"Scan {_what(p)} for explicit words",
            songs=_scan_songs,
            aliases=("explicit_scan",),
        ),
        JobKind(
            "clean",
            "Make clean versions",
            _clean,
            lane=LANE,
            offered=True,
            paths=_clean_paths,
            describe=_clean_title,
            songs=_tracks,
            aliases=("explicit_clean",),
        ),
        JobKind("mark", "Mark EXPLICIT", _mark, lane=LANE, songs=_tracks, aliases=("explicit_mark",)),
        JobKind("recheck", "Check an album again", _recheck),
        JobKind(
            "setup",
            "Set up the audio scan",
            _setup,
            lane=LANE,
            blocks_update="the audio scan setup",
            aliases=("explicit_setup",),
        ),
        JobKind(
            "remove_worker",
            "Remove the audio worker",
            _remove,
            lane=LANE,
            blocks_update="the audio worker's removal",
            aliases=("explicit_remove_worker",),
        ),
    )
    routes = _routes.ROUTES
    data_folders = ("explicit", "worker")
    cleanup_tools = (cleanup.TOOL,)
    place = "cleanup"  # its home is its Cleanup tab, not a page in the sidebar (3 Dec 2026)
    watch_every = _flagged.WATCH_EVERY  # its look: imports with flagged songs not scanned yet (flagged.py)
    ui_scripts = ("ui/explicit.js", "ui/flagged.js", "ui/offers.js", "ui/unchecked.js", "ui/songs.js")
    ui_styles = ("ui/explicit.css",)
    shipped = (
        ("pomona/plugins/explicit_content/workersetup/worker-lock.txt", "pomona/plugins/explicit_content/workersetup"),
        # beside the setup code in the app, which copies it
        ("tools/explicit_worker.py", "pomona/plugins/explicit_content/workersetup"),
        # what the setup folder for a home server takes (homeserver.py FILES), beside the code that makes it
        *(
            (f, "pomona/plugins/explicit_content/serverkit")
            for f in (
                "tools/server/kit/Setup.cmd",
                "tools/server/kit/README.html",
                "tools/server/setup_scan_service.ps1",
                "tools/server/scan_service_status.ps1",
                "tools/server/fetch_models.py",
                "tools/scan_service.py",
                "pomona/plugins/explicit_content/workersetup/models.py",
            )
        ),
    )

    def watch(self, host: Host) -> list[Proposal]:
        """A plan to scan the songs an import flagged that wait unscanned (flagged.py): Go in its Cleanup tab, or
        straight through with hands-off on. Also the quiet look at an album's clean versions for sale that is due
        (cleancheck.recheck), the later looks at songs nothing could check, and a plan for what one found
        (unchecked.py)."""
        cleancheck.recheck(host)
        unchecked.recheck(host)
        return _flagged.plans(host) + unchecked.plans(host)

    def job_ended(self, host: Host, job: JobEnded) -> list[Proposal]:
        """An import that ended well: the look for clean versions for sale of its album, in the background
        (cleancheck.after_import, 17 Dec 2026), and its record of songs nothing could check (unchecked.py)."""
        cleancheck.after_import(host, job)
        unchecked.job_ended(host, job)
        return []

    def activity(self, host: Host) -> list[ActivityNote]:
        """Each import whose flagged songs still wait in its folder: where they stand, for its row in Activity, which
        opens on this plugin's panel (the songs, Listen, Keep, Clean): flagged.py, 14 Dec 2026. An import with songs
        nothing could check says so on its row (unchecked.py; nothing the owner must do)."""
        notes = {n.uid: n for n in _flagged.activity(host)}
        for n in unchecked.activity(host):
            have = notes.get(n.uid)
            if have is None:
                notes[n.uid] = n
            else:  # one note a row: the flagged songs' first
                line = f"{have.line}; {n.line}" if have.line else n.line
                notes[n.uid] = ActivityNote(n.uid, line, have.need, have.busy, have.panel)
        return list(notes.values())

    def album_checks(self, album: AlbumData, settings: Mapping[str, object]) -> AlbumFindings | None:
        """Apple's flags it doesn't mark and the lyrics screen (explicit/albumchecks.py)."""
        from .explicit import albumchecks

        return albumchecks.check(album)

    def holds_folder(self, folder: Path, flagged: tuple[str, ...], settings: Mapping[str, object]) -> str:
        """A song waiting for a decision, or a flagged one not settled while the audio scan is set up
        (explicit/gate.py)."""
        from .explicit import gate

        return gate.holds(folder, flagged)

    def folder_moved(self, old: Path, new: Path, settings: Mapping[str, object]) -> None:
        """Its records repointed to the folder's new place."""
        from .explicit import gate

        gate.moved(old, new)
        offers.moved(old, new)
        unchecked.moved(old, new)

    def bought_song(self, song: BoughtSong, settings: Mapping[str, object]) -> BoughtUse | None:
        """A song bought from a store that is a clean version of an explicit song of an album the records know
        (bought.py)."""
        from . import bought

        return bought.answer(song, settings)

    def join_bought(
        self,
        song: BoughtSong,
        mp3: Path,
        use: BoughtUse,
        settings: Mapping[str, object],
        say: Callable[[str], object],
        backup_dir: Path,
    ) -> Mapping[str, object]:
        """The bought clean version placed in its album, the explicit original replaced or kept by the setting "When a
        clean version arrives" (bought.py)."""
        from . import bought

        return bought.join(song, mp3, use, settings, say, backup_dir)

    def program_folder(self, program: str, settings: Mapping[str, object]) -> str:
        """Its ffmpeg folder, which tempo detection uses too."""
        return str(settings.get("ffmpeg") or "") if program == "ffmpeg" else ""

    def starts_on(self) -> str:
        return _signs()

    def selfcheck(self) -> list[str]:
        """The modules it runs (the worker setup and the lyrics screen), and the worker's lock and script."""
        import importlib

        out = []
        for m in (
            "pomona.plugins.explicit_content.workersetup",
            "pomona.plugins.explicit_content.languages",
            "pomona.plugins.explicit_content.lyricscheck",
            "pomona.plugins.explicit_content.bought",
            "pomona.plugins.explicit_content.explicit.service",
        ):
            try:
                importlib.import_module(m)
            except Exception as e:  # noqa: BLE001 - every import that fails is listed, whatever it raises
                out.append(f"{m} ({type(e).__name__}: {e})")
        from .workersetup import layout

        return out + layout.shipped_problems()
