"""The plugin contract: what a plugin is (Plugin), the settings it declares (Setting), what it is shown when something
is dropped (Drop, DropItem), the plan it proposes before it acts (Proposal, Step), its own kinds of job (JobKind),
the status it reports (Status) and a job that ended as it hears of it (JobEnded). A plugin is one of Pomona's own
modules (registered in pomona/plugins/__init__.py) or comes from a plugin folder the owner trusted (external.py), which
names in its manifest the API version it was written for: 1, 2 when it uses a part of API 2 (api2_parts names them),
or 3 when it uses a part of API 3 (api3_parts: the job_ended hook, a "lines" setting). Each version keeps the one
before it unchanged.

Every hook has a default that does nothing, so a plugin fills in only what it needs. The hooks get a Host (runtime.py),
the plugin's view of the app: its checked settings, its state folder, its folder watches, and Host.submit, which runs
slow work (a full check of a big download) off the watcher's look and keeps the Proposal it hands back.

The limits a plugin keeps (anything past them is refused, and the hook's failure is shown as the plugin's problem):
  MAX_TEXT (300)          characters in a plugin's name and description, a plan's key, title and summary, a step's text
  MAX_STEPS (200)         steps in one plan (at least 1)
  MAX_SETTING_TEXT (200)  characters in a text setting; a folder or path setting's full path is at most MAX_PATH (1024)
  MAX_LINES_TEXT (4000)   characters in a lines setting (API 3: text of several lines, one thing a line)
  params                  a plan's params must be JSON (dicts, lists, text, numbers, true/false, null): they are saved
                          in proposals.json and become its job's params
  MAX_PENDING (20)        pieces of work one plugin has waiting in Host.submit at once
  MAX_ART (2 MB)          a plan's picture (the art hook): a JPEG or PNG file in the plugin's own folder
  watch_every             0, or at least 5 seconds
  place                   "sidebar", or "cleanup" for a plugin with cleanup_tools (API 2)"""

from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from ..core.albummatch import MatchAnswer, MatchAsk
from ..core.albumpolicy import AlbumPolicy
from ..core.boughtsong import BoughtSong, BoughtUse

if TYPE_CHECKING:
    from ..cleanup.registry import CleanupTool
    from ..core.models import AlbumData, AlbumFindings
    from ..jobs.manager import Manager
    from ..jobs.model import Job
    from .runtime import Host, JobContext

API = 3  # the plugin API version: a plugin folder's manifest names the one it was written for ("api": 1, 2 or 3)
NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")  # a plugin's id, a setting's key, a job kind's name
# A window script or style of a plugin's (ui_scripts, ui_styles): a file in its package, at most two folders down
UI_FILE = re.compile(r"(?:[a-z0-9][a-z0-9_-]{0,31}/){0,2}[a-z0-9][a-z0-9_.-]{0,63}")
# A file the installed app carries for a plugin (shipped): a path from the repository's root, and its place in the app
SHIPPED = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*")
SettingKind = Literal["bool", "int", "text", "lines", "choice", "folder", "path", "music_folder"]
ItemKind = Literal["folder", "mp3", "zip", "other", "missing"]
Origin = Literal["found", "drop"]
# What a step of a plan does; the window shows each with its own word
ACTIONS = ("extract", "convert", "copy", "move", "rename", "tag", "archive", "send", "file", "note")
MAX_TEXT = 300  # characters in a step's text, a title or a summary (they are shown in the window)
MAX_STEPS = 200  # steps in one plan
MAX_SETTING_TEXT = 200  # characters in a text setting
MAX_LINES_TEXT = 4000  # characters in a lines setting (API 3)
MAX_PATH = 1024  # characters in a folder or path setting
MAX_PENDING = 20  # pieces of work one plugin may have waiting in Host.submit
MAX_ART = 2 * 1024 * 1024  # bytes in a plan's picture


@dataclass(frozen=True)
class Setting:
    """One setting a plugin declares: shown in its Settings group, stored under its entry in settings.json, and
    checked (check) before it is saved and when it is read back.

    kind: bool, int (lo..hi), text (at most 200 characters, matching pattern when given), lines (API 3: text of
    several lines, at most MAX_LINES_TEXT characters, shown as a box of lines), choice (one of choices,
    as (value, label) pairs), folder (the full path of a folder that exists, anywhere: a Downloads folder, a NAS
    share), path (a full path checked for its form only, not that it exists: a share that is offline now, or a
    folder on another machine, doesn't stop the plugin loading or its settings saving; the plugin finds out when it
    looks there) or music_folder (one inside the music folders, as Settings' incoming and done folders).

    API 2 adds two, each optional:
      validate   checks the value instead of the kind's own check (the kind then says only how Settings shows it):
                 the value as it is saved, or ValueError in the user's words, on save and on read-back alike
      stored_as  Pomona's own plugins only: the setting lives at this key at the top of settings.json instead of
                 under the plugin's entry, where it was before the feature became a plugin, so it is read and saved
                 where it always was (and an older Pomona still finds it there)"""

    key: str
    label: str
    help: str
    kind: SettingKind
    default: object
    lo: int = 0
    hi: int = 0
    choices: tuple[tuple[str, str], ...] = ()
    pattern: str = ""
    validate: Callable[[object], object] | None = None
    stored_as: str = ""

    def check(self, v: object) -> object:
        """The value as it is saved; ValueError (in the user's words) for one it may not take."""
        if self.validate is not None:
            return self.validate(v)
        if self.kind == "bool":
            if not isinstance(v, bool):
                raise ValueError("must be true or false")
            return v
        if self.kind == "int":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not self.lo <= v <= self.hi:
                raise ValueError(f"must be a whole number from {self.lo} to {self.hi}")
            return int(v)
        if self.kind == "choice":
            if v not in [c for c, _ in self.choices]:
                raise ValueError(f"must be one of {', '.join(c for c, _ in self.choices)}")
            return v
        if self.kind == "lines":
            return check_lines(v)
        if not isinstance(v, str) or "\x00" in v or any(ord(c) < 32 for c in v):
            raise ValueError("must be text")
        if self.kind == "text":
            if len(v) > MAX_SETTING_TEXT or (self.pattern and v and not re.fullmatch(self.pattern, v)):
                raise ValueError("isn't in the form this setting takes")
            return v
        if self.kind == "music_folder":
            from .. import config

            return config.check_music_folder(v.strip())
        if self.kind == "path":
            return check_path(v.strip())
        return check_folder(v.strip())

    def view(self) -> dict[str, object]:
        out: dict[str, object] = {"key": self.key, "label": self.label, "help": self.help, "kind": self.kind}
        if self.kind == "int":
            out.update(lo=self.lo, hi=self.hi)
        if self.kind == "choice":
            out["choices"] = [list(c) for c in self.choices]
        return out


def check_lines(v: object) -> str:
    """A lines setting's value: text of at most MAX_LINES_TEXT characters, its lines ended by "\\n" (a "\\r\\n" is
    taken as one), with no other control character in it."""
    if not isinstance(v, str):
        raise ValueError("must be text")
    v = v.replace("\r\n", "\n")
    if len(v) > MAX_LINES_TEXT or any(ord(c) < 32 and c != "\n" for c in v):
        raise ValueError(f"must be text of at most {MAX_LINES_TEXT} characters, in lines")
    return v


def check_folder(v: str) -> str:
    """A folder setting outside the music folders: empty, or the full path of a folder that exists."""
    if v == "":
        return ""
    if len(v) > MAX_PATH or not os.path.isabs(v) or not os.path.isdir(v):
        raise ValueError("must be the full path of a folder")
    return v


def check_path(v: str) -> str:
    """A path setting: empty, or a full path in its form (a drive and folders, or a share's \\\\server\\name and
    folders), whether or not it is there now. Not a relative path, not one with a ".." in it."""
    if v == "":
        return ""
    win = ntpath.splitdrive(v)[0] != "" and ntpath.isabs(v)  # C:\\Music, \\\\nas\\share\\Downloads
    parts = re.split(r"[\\/]+", v)
    if len(v) > MAX_PATH or not (win or os.path.isabs(v)) or ".." in parts:
        raise ValueError("must be a full path")
    return v


@dataclass(frozen=True)
class DropItem:
    """One path dropped on the window, as the file system says it is (drops.classify): a folder, an mp3, a zip,
    anything else, or missing."""

    path: str
    kind: ItemKind

    @property
    def name(self) -> str:
        return Path(self.path).name


@dataclass(frozen=True)
class Drop:
    """What a drop gives a plugin's claim: the dropped items no plugin before it took, and the iPod its sends go to
    (the one shown in the window when it was dropped)."""

    items: tuple[DropItem, ...]
    udid: str


@dataclass(frozen=True)
class Step:
    """One thing a plan will do, readable on its own: its action (ACTIONS), a plain sentence, and where from and to
    when it converts, copies, moves or archives something."""

    action: str
    text: str
    src: str = ""
    dest: str = ""

    def view(self) -> dict[str, str]:
        return {"action": self.action, "text": self.text, "src": self.src, "dest": self.dest}


@dataclass
class Proposal:
    """What a plugin found (in its watched folders, or in a drop) and the plan for it, waiting for the owner's Go
    (or going straight through when its plugin is hands-off for it). key names what it is about (a zip's name, size
    and time), so the same thing found again is not proposed twice. On Go, the plugin's job kind (kind, one of its
    JobKinds) runs with params; its sends go to udid.

    owner_only: the plan starts only on the owner's Go, never on its own (hands-off, or a drop that goes straight
    through): for bulk work, such as clearing out a library or filling in an archive.

    go_label, skip_label: (Pomona's own plugins only, 17 Dec 2026) the words of Activity's two buttons for a plan
    waiting for the owner, when "Go" and "Skip" don't say what is asked ("Use it as the clean version", "Leave it").

    key, title and summary are at most MAX_TEXT characters, steps 1 to MAX_STEPS, params JSON."""

    key: str
    title: str
    summary: str
    steps: list[Step]
    kind: str
    params: dict[str, object] = field(default_factory=dict)
    origin: Origin = "found"
    udid: str = ""
    owner_only: bool = False
    go_label: str = ""
    skip_label: str = ""
    # set by the runtime
    id: str = ""
    plugin: str = ""
    state: str = "waiting"  # waiting, approved, skipped, done, failed, stopped
    created: float = 0.0
    decided: float | None = None
    by: str = ""  # who said Go: "owner", or "hands-off" (the plugin's setting), or "drop" (its drop setting)
    jobs: list[dict[str, object]] = field(default_factory=list)  # {"id", "uid", "kind", "title"} of each job run
    note: str = ""


@dataclass(frozen=True)
class Status:
    """What a plugin says about itself in the window: one line (what it is watching, what it found), what it is doing
    now, and what needs the owner. The runtime adds the proposals."""

    line: str = ""
    doing: str = ""
    needs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ActivityNote:
    """(Pomona's own plugins only) What a plugin says about one import, for that import's row in Activity (the
    activity hook, 14 Dec 2026): uid is the import's (its send job's uid); line, one plain line saying where it stands
    for the plugin ("2 flagged songs wait for a listen"); need, the owner has something to do for it (the row joins
    Needs you and counts in Activity's badge); busy, the plugin is working on it; panel, the plugin's window script
    draws its own panel when the row is opened (activityPanel in app.js)."""

    uid: str
    line: str = ""
    need: bool = False
    busy: bool = False
    panel: bool = False


@dataclass(frozen=True)
class SentAlbum:
    """(Pomona's own plugins only) A send of an album folder, once its iPod session has closed, as the after_send hook
    hears of it (15 Dec 2026): the send's job (its verdict and params, and job.say for a line in Activity's log), the
    manager (the jobs queued or running now), the album folder as it is now, what the tag write-back did song by song
    (None when it was off or didn't run), the file names, as they are in the folder now, of the songs the send's checks
    flagged, and whether the iPod was the main one (or the simulated one, in test mode)."""

    job: Job
    manager: Manager
    folder: Path
    write_back: Sequence[Mapping[str, Any]] | None
    flagged: tuple[str, ...]
    main: bool


@dataclass(frozen=True)
class JobEnded:
    """(API 3) A job that has ended, as the job_ended hook hears of it: any kind (Pomona's own, such as "send", or a
    plugin's "<plugin id>.<name>", such as "explicit.clean"), how it ended (state: "done", "failed" or "cancelled"),
    its verdict ("PASS", "CHECK", "REVIEW"... or None), and its params and result as they were when it ended. params
    and result are read-only copies (frozen: a mapping can't be changed, a list is a tuple), so nothing a plugin does
    with them reaches the job. uid is the job's unique id (its report is reports/<kind>_<uid>.json)."""

    kind: str
    state: str
    verdict: str | None
    params: Mapping[str, object]
    result: Mapping[str, object]
    uid: str = ""
    title: str = ""

    @classmethod
    def of(
        cls,
        kind: str,
        state: str,
        verdict: str | None,
        params: object,
        result: object,
        uid: str = "",
        title: str = "",
    ) -> JobEnded:
        """A frozen copy of a job's end (frozen() of its params and result)."""
        p, r = frozen(params), frozen(result)
        empty: Mapping[str, object] = MappingProxyType({})
        return cls(
            kind,
            state,
            verdict,
            p if isinstance(p, Mapping) else empty,
            r if isinstance(r, Mapping) else empty,
            uid,
            title,
        )


def frozen(v: object) -> object:
    """A read-only copy of JSON-like data: each dict a read-only mapping (its keys as text), each list or tuple a
    tuple; anything else as it is (text, numbers, true and false, None, a path)."""
    if isinstance(v, Mapping):
        return MappingProxyType({str(k): frozen(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return tuple(frozen(x) for x in v)
    return v


JobRun = Callable[["JobContext"], dict[str, object]]


Params = Mapping[str, object]


@dataclass(frozen=True)
class JobKind:
    """One of a plugin's own kinds of job: run on Pomona's job queue (the plugins' own thread, one job at a time) with
    Activity's log and a report like every other. Its kind is "<plugin id>.<name>".

    API 2 adds these, each optional:
      lane           jobs of this plugin with the same lane run one at a time on a thread of their own, so a long one
                     doesn't hold up other plugins' jobs ("" keeps the plugins' shared thread)
      offered        the window (POST /api/plugin_job) and the automation inbox may start it directly; it must then
                     name every path its params hold (paths), which are checked like every path from the window
      paths          the paths on disk a job's params name (an offered kind's are checked before it is queued)
      describe       Activity's title for a job with these params (an offered kind or Host.queue without a title)
      songs          how many songs a job with these params covers, for Activity before it has read anything
      blocks_update  while one is queued or running, an update of the app waits, saying this ("the audio worker
                     being set up")
      aliases        older names of the kind, accepted wherever a kind is named (Pomona's own plugins only: a kind
                     that was once one of the app's own)"""

    name: str
    title: str  # Activity's title when the job gives none: "Unpack" -> "Example: Unpack"
    run: JobRun
    lane: str = ""
    offered: bool = False
    paths: Callable[[Params], list[object]] | None = None
    describe: Callable[[Params], str] | None = None
    songs: Callable[[Params], int] | None = None
    blocks_update: str = ""
    aliases: tuple[str, ...] = ()


RouteRun = Callable[["Host", dict[str, Any]], object]
CONTENT_TYPES = {".mp3": "audio/mpeg", ".jpg": "image/jpeg", ".png": "image/png", ".txt": "text/plain; charset=utf-8"}
MAX_PARTS = 4  # extra path segments a GET route may take


@dataclass(frozen=True)
class Route:
    """(API 2) A route of the plugin's own in the local API, at /api/plugin/<plugin id>/<name>, behind the same checks
    as every route (host, origin, token, size, JSON, paths). run(host, body) gets a Host that may queue jobs (the
    owner pressed something) and the request: a POST's JSON object, or a GET's query (one value a name) with the
    path's extra segments under "parts". It returns a JSON object, or for a file route (GET only) the Path of a file
    inside the plugin's own data folders, served with its type from CONTENT_TYPES. A ValueError or OSError answers 400
    with its message.

    paths   every path on disk the request names, checked like every path from the window before run sees them
    parts   a GET route's extra path segments, each matched whole against its pattern (no free path reaches run)
    file    a file route: the token may then come in the query (?t=), as an <audio> or <img> element can't send it"""

    name: str
    method: Literal["GET", "POST"]
    run: RouteRun
    paths: Callable[[Params], list[object]] | None = None
    file: bool = False
    parts: tuple[str, ...] = ()


class Plugin:
    """A plugin: subclass it, set the class attributes, and fill in the hooks it needs.

    id, name, description: a short lower-case name, what the window calls it, and one plain sentence.
    settings: the settings it declares (its Settings group shows them, with the framework's own: hands-off, and for
        a plugin that claims drops, whether a drop goes straight through).
    jobs: its own kinds of job.
    watch_every: seconds between looks at its folders (watch); 0 for a plugin that watches nothing.
    claims_drops: it looks at dropped paths (claim).
    drop_go_default: whether a drop of its files goes straight through until the owner says otherwise (False: a
        drop shows its plan and waits for Go, the first times at least)."""

    id: ClassVar[str] = ""
    name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    settings: ClassVar[tuple[Setting, ...]] = ()
    jobs: ClassVar[tuple[JobKind, ...]] = ()
    watch_every: ClassVar[float] = 0.0
    claims_drops: ClassVar[bool] = False
    drop_go_default: ClassVar[bool] = False
    # Pomona's own plugins only (17 Dec 2026): whether what it finds on its own goes straight through (hands-off) until
    # the owner says otherwise; every other plugin's plans wait for Go until its hands-off setting is switched on
    hands_off_default: ClassVar[bool] = False
    # API 2, Pomona's own plugins only: a feature of the app made a plugin. Its jobs run on any job manager, as the
    # app's own kinds do, and one that raises fails that job only (the plugin stays on, as the app's own would).
    part_of_pomona: ClassVar[bool] = False
    routes: ClassVar[tuple[Route, ...]] = ()  # API 2: its own routes in the local API (Route)
    # API 2, Pomona's own plugins only: folders under the data folder it owns besides <data>/plugins/<id> (Host.data),
    # kept where they were before the feature became a plugin; its file routes serve only from these and its own
    data_folders: ClassVar[tuple[str, ...]] = ()
    # API 2: tools it adds to the Cleanup view while it is on, after Pomona's own (cleanup/registry.py); a tool may take
    # the place of some of Pomona's own (CleanupTool.replaces)
    cleanup_tools: ClassVar[tuple[CleanupTool, ...]] = ()
    # API 2: where the window shows it. Every plugin's plans are in Activity (14 Dec 2026). "sidebar": nothing more (it
    # meant a page of its own in the sidebar until then; the name stays). "cleanup": its first Cleanup tool is its place
    # too, and the Cleanup view shows its plans there, with Go and Skip, above the tool's own screen (3 Dec 2026:
    # Explicit content belongs in Cleanup, not beside it)
    place: ClassVar[Literal["sidebar", "cleanup"]] = "sidebar"
    # API 2: files in its package the window loads while it is on, at /static/plugins/<id>/<file> (for a plugin from a
    # folder, files of its package, so counted in the SHA-256 the owner trusted). Scripts use app.js's extension
    # points: cleanupUI, settingsGroup, reviewBlock and jobFinished.
    ui_scripts: ClassVar[tuple[str, ...]] = ()
    ui_styles: ClassVar[tuple[str, ...]] = ()
    # API 2, Pomona's own plugins only: files outside its package the installed app must carry, each (source from the
    # repository's root, folder in the app); tools/build_exe.py bundles them with its package's window files
    shipped: ClassVar[tuple[tuple[str, str], ...]] = ()

    # ---- hooks: each does nothing until a plugin fills it in ----------------------------------------------------
    def claim(self, host: Host, drop: Drop) -> list[tuple[DropItem, Proposal | None]]:
        """(a) Dropped paths, before the generic import: the items it recognises as its own, each with the plan for
        it (or None to take the item and do nothing with it). Items it doesn't return go on to the next plugin and then
        to the generic import. Called only while the plugin is on; keep it quick (names and zip listings, never whole
        files)."""
        return []

    def watch(self, host: Host) -> list[Proposal]:
        """(b) A look at its folders, every watch_every seconds from the watcher's loop: what it found that is new,
        each with its plan. Must be cheap: list folders (host.folder_watch), never read big files here."""
        return []

    def album_policy(
        self, folder: Path, album_artist: str | None, settings: Mapping[str, object]
    ) -> AlbumPolicy | None:
        """(d) The policy for an album it owns (by its album artist, or because it sits under its own folder), or
        None for one it doesn't. Called for every album a job prepares while the plugin is on, so it must be quick
        and must not read files."""
        return None

    def status(self, host: Host) -> Status:
        """(f) What the window says about it: what it is watching, doing, and what needs the owner."""
        return Status()

    def art(self, host: Host, proposal: Proposal) -> Path | None:
        """(g) A picture of what a plan is about (a release's cover), shown beside the plan on the plugin's page: a
        JPEG or PNG file of at most MAX_ART bytes inside the plugin's own folder (host.state_dir), or None for none.
        Asked when the page shows the plan, so it must be quick: make the picture once and give its file after."""
        return None

    # ---- API 2 hooks, asked from inside the app's own jobs (a send, a preview, a replace), so like album_policy
    # they get the plugin's settings rather than a Host ----------------------------------------------------------
    def album_checks(self, album: AlbumData, settings: Mapping[str, object]) -> AlbumFindings | None:
        """(API 2) Its findings about an album a send, a preview or a replace checks, once Apple's catalogue has
        answered and before the genre is chosen (core/albumcheck.decide): tracks to give the explicit marker, flags
        to check ("NN Title: why"), notes for the review, and what it keeps in the report under its id. album is
        plain data; None for nothing to add. One that raises leaves the album without its findings, and says so."""
        return None

    def holds_folder(self, folder: Path, flagged: tuple[str, ...], settings: Mapping[str, object]) -> str:
        """(API 2) Why a sent album's folder can't move to the done folder yet (filing.py), or "" to let it go.
        flagged: the file names, as they are in the folder now, of the songs the send's checks flagged. Asked after
        Pomona's own reasons. One that raises holds the folder: a folder held can be filed later."""
        return ""

    def folder_moved(self, old: Path, new: Path, settings: Mapping[str, object]) -> None:
        """(API 2) A sent album's folder moved from old to new (filing.py), so it can repoint what it keeps."""

    def after_send(self, sent: SentAlbum, settings: Mapping[str, object]) -> Mapping[str, object] | None:
        """(Pomona's own plugins only, 15 Dec 2026) A send of an album folder has ended PASS or CHECK and its iPod
        session has closed (SentAlbum): what the plugin does about the folder now (Auto-import files it into the done
        folder, asking the other plugins' gates first), and what it adds to the send's result, which the send's report
        keeps and History reads (a key the result has already is left as it was). Asked on the send's own thread, for
        each plugin switched on, in registry order, so a plugin that moves the folder is asked before the next one hears
        of it; keep it to what the send's report should say. None for nothing to add. One that raises is logged and
        adds nothing."""
        return None

    def zip_folder(self, settings: Mapping[str, object]) -> tuple[Path, str] | None:
        """(Pomona's own plugins only, 15 Dec 2026) The folder a dropped zip is extracted into instead of Pomona's own
        unzipped folder, with why (zips.destination: "the incoming folder"), or None. Asked, while the plugin is on, for
        every zip a drop, Import or Ready to import extracts; the first plugin to give one wins. Must be quick and
        give a folder that is there."""
        return None

    def program_folder(self, program: str, settings: Mapping[str, object]) -> str:
        """(API 2) The folder its settings name for a program Pomona runs ("ffmpeg": a folder holding ffmpeg and
        ffprobe), or "" (programs.py then looks on PATH and where winget put it)."""
        return ""

    def activity(self, host: Host) -> list[ActivityNote]:
        """(Pomona's own plugins only, 14 Dec 2026) What it says about the imports it follows, for their rows in
        Activity: ActivityNote, at most one per import; [] for none. Asked by the runtime every few seconds (and when
        Activity asks for its rows), never by the window's status poll, so it may read a few files, but nothing slow.
        One that raises adds nothing to the rows, and the failure shows as the plugin's problem."""
        return []

    def activity_rows(self, host: Host) -> list[dict[str, Any]]:
        """(Pomona's own plugins only, 15 Dec 2026) Rows the plugin adds to Activity's Ready group ("Ready to import"):
        things it offers to start, in the row shape of pomona/activity.py (id, source, state, label, tone, title, sub,
        line, progress, cover, actions, detail, links, when; the runtime fills what is missing and makes the row's
        plugin this one). A row with "group": "done" (17 Dec 2026) goes to the Done group instead: what it finished. A
        row with state "note" is a line under the group's heading, not a row. Asked only when
        Activity's rows are asked for (never by the window's status poll, so the badge, which counts what needs the
        owner and what is under way, never waits for it), so it may read a folder, but nothing slow. A row that isn't a
        dict, or whose group isn't "ready" or "done", is left out; one that raises adds nothing, and the failure shows
        as the plugin's problem. What it draws on the row (chips, a detail, buttons) is the plugin's window script's
        (activityRow in app.js)."""
        return []

    def keeps_off(self, host: Host, folders: list[Path]) -> dict[str, str]:
        """(Pomona's own plugins only, 14 Dec 2026) Of the album folders waiting in the incoming folder (Auto-import's),
        the ones that aren't for the iPod, each with why in a few words ({folder: "a chart pack"}); {} for none.
        Activity's Ready to import leaves them out (the owner keeps weekly chart packs there for remixes: 311 albums
        were waiting, most of them charts). Asked each time Activity's rows are made, so it goes by the folders' names
        only: nothing slow."""
        return {}

    def match_album(self, ask: MatchAsk, settings: Mapping[str, object]) -> MatchAnswer | None:
        """(Pomona's own plugins only, 14 Dec 2026) Which Apple Music album an album folder is, or that Apple sells none
        like it, edition included, for every import that looks an album up as an album (core/albumcheck's catalogue
        step: a drop, Import, the review sheet's preview, the command line, the automation inbox) and for Ready to
        import, all through one step (core/albummatch.py). Asked with the rules' own answer in hand; a MatchAnswer that
        isn't decided leaves the rules' answer, with its why. Asked once for an album that hasn't changed: a plugin
        keeps its answer by the folder's signature, so the second ask costs nothing. None for no opinion. It may be slow
        (a network request) but must not touch the window's thread, and it must send nothing anywhere the owner
        hasn't agreed to."""
        return None

    def kept_folders(self, settings: Mapping[str, object]) -> Sequence[Path]:
        """(Pomona's own plugins only, 17 Dec 2026) The folders Pomona reads but never writes while the plugin is
        switched on: an import, a tag write-back, a rename, a clean copy and a filing leave anything inside them as it
        is (registry.kept asks, so the core and other plugins need not know why: Archive keeps its archive folder).
        Full paths; one that isn't there now still counts (a NAS out of reach). Must be quick and touch no disk."""
        return ()

    def bought_song(self, song: BoughtSong, settings: Mapping[str, object]) -> BoughtUse | None:
        """(Pomona's own plugins only, 17 Dec 2026) Whether it wants a song that was bought from a store (Store
        purchases asks every plugin switched on, in registry order, for each new song it finds in the folders a store
        saves to; core/boughtsong.py): the BoughtUse saying which album folder and album song the bought one is a
        version of and why, or None for a song that is none of its business (the first plugin to answer wins). Cheap,
        and it writes nothing: it is asked for every new song, off the watcher's look (Host.submit)."""
        return None

    def join_bought(
        self,
        song: BoughtSong,
        mp3: Path,
        use: BoughtUse,
        settings: Mapping[str, object],
        say: Callable[[str], object],
        backup_dir: Path,
    ) -> Mapping[str, object]:
        """(Pomona's own plugins only, 17 Dec 2026) Place the bought song it said it wants (use is its own answer,
        asked again just before): mp3 is the song as Store purchases made and checked it (a 320 kbps MP3 in a temporary
        folder, with none of the store file's tags), say writes a line to the job's log in Activity, and backup_dir is
        the job's tag backup folder (pomona restore-tags <job uid>). Runs inside Store purchases' job, on its thread.
        Returns what it did, as plain data for the job's report and Activity's row: {"placed": the new file, "track",
        "album", "original": what became of the explicit song, "folder", ...}. ValueError, in the owner's words, for
        one it can't place, with nothing changed."""
        raise ValueError(f"{self.name} doesn't place bought songs")

    def housekeeping(self, now: float, settings: Mapping[str, object]) -> None:
        """(Pomona's own plugins only, 14 Dec 2026) Tidy what the plugin keeps in its own state folder: asked once at
        start-up and then once a day while the app runs, with Pomona's own housekeeping (housekeeping.py), for each
        plugin switched on. One that raises is logged."""

    def starts_on(self) -> str:
        """(API 2, Pomona's own plugins only) Asked once, at the first start that finds no switch stored for it (a
        feature of the app made a plugin, on an install that used it before): why it starts switched on here, or ""
        to start off, as every plugin does. The answer is stored, so from then on the owner's switch decides. Must be
        quick, and must not need the network."""
        return ""

    def selfcheck(self) -> list[str]:
        """(API 2) Problems with what the installed app carries for it (`pomona selfcheck`, run for every one of
        Pomona's own plugins, switched on or not, so a release that left a file out fails its smoke test). Plain text,
        one problem each; [] when all is there. Must not need the network or the owner's data."""
        return []

    # ---- API 3 ---------------------------------------------------------------------------------------------------
    def job_ended(self, host: Host, job: JobEnded) -> list[Proposal]:
        """(API 3) A job has ended: any kind, Pomona's own or a plugin's, done, failed or cancelled (JobEnded). Called
        once for every job that ends, for each plugin switched on, on the runtime's own thread (plugin-ended) after
        the job has ended, never on the job's own thread, so nothing here holds up the job, its iPod or its report.
        It returns plans, kept as the ones its watch finds (Host.known, hands-off and Skip apply as there); [] for
        none. Keep it cheap: read job's params and result, note what it needs, and hand slow work (a read of every
        file of a folder) to Host.submit. A failure is the plugin's problem, shown in the window as a hook's is; the
        job's end is never touched by it."""
        return []


def check_plugin(p: type[Plugin]) -> None:
    """ValueError for a plugin that doesn't describe itself properly."""
    if not isinstance(p.id, str) or not NAME.fullmatch(p.id):
        raise ValueError(f"a plugin's id must be a short lower-case name, not {p.id!r}")
    for what, v in (("name", p.name), ("description", p.description)):
        if not isinstance(v, str) or not v.strip() or len(v) > MAX_TEXT:
            raise ValueError(f"plugin {p.id}: {what} must be text")
    keys = [s.key for s in p.settings]
    if len(set(keys)) != len(keys) or not all(NAME.fullmatch(k) for k in keys):
        raise ValueError(f"plugin {p.id}: its settings need unique short lower-case keys")
    for s in p.settings:
        if s.validate is not None and not callable(s.validate):
            raise ValueError(f"plugin {p.id}: setting {s.key}: validate must be a function")
        if not isinstance(s.stored_as, str) or (s.stored_as and not NAME.fullmatch(s.stored_as)):
            raise ValueError(f"plugin {p.id}: setting {s.key}: stored_as must be a short lower-case name")
        s.check(s.default)  # every default must be a value the setting takes
    names = [j.name for j in p.jobs]
    if len(set(names)) != len(names) or not all(NAME.fullmatch(n) for n in names):
        raise ValueError(f"plugin {p.id}: its job kinds need unique short lower-case names")
    for j in p.jobs:
        _check_kind(p, j)
    routes = [(r.name, r.method) for r in p.routes]
    if len(set(routes)) != len(routes):
        raise ValueError(f"plugin {p.id}: its routes need unique names (a GET and a POST may share one)")
    for r in p.routes:
        _check_route(p, r)
    if not isinstance(p.data_folders, tuple) or not all(
        isinstance(d, str) and NAME.fullmatch(d) and d != "plugins" for d in p.data_folders
    ):
        raise ValueError(f"plugin {p.id}: its data folders must be short lower-case names")
    _check_tools(p)
    _check_files(p)
    if p.watch_every and p.watch_every < 5:
        raise ValueError(f"plugin {p.id}: watch_every must be 0 or at least 5 seconds")


def _check_tools(p: type[Plugin]) -> None:
    """Its Cleanup tools: each described properly (cleanup/registry.py), with unique ids, owning only its own kinds;
    and its place in the window, which for Cleanup needs a tool to show itself in."""
    if p.place not in ("sidebar", "cleanup"):
        raise ValueError(f'plugin {p.id}: place must be "sidebar" or "cleanup"')
    if not isinstance(p.cleanup_tools, tuple):
        raise ValueError(f"plugin {p.id}: cleanup_tools must be a tuple of CleanupTool")
    if not p.cleanup_tools:
        if p.place == "cleanup":
            raise ValueError(f"plugin {p.id}: a plugin placed in Cleanup needs a Cleanup tool to show itself in")
        return
    from ..cleanup.registry import CleanupTool, check_tool  # only when it has some: the Cleanup view's own modules

    own = {n for j in p.jobs for n in (f"{p.id}.{j.name}", *j.aliases)}
    ids = []
    for t in p.cleanup_tools:
        if not isinstance(t, CleanupTool):
            raise ValueError(f"plugin {p.id}: cleanup_tools must be a tuple of CleanupTool")
        check_tool(t)
        if not set(t.job_kinds) <= own:
            raise ValueError(f"plugin {p.id}: cleanup tool {t.id} may name only the plugin's own kinds of job")
        ids.append(t.id)
    if len(set(ids)) != len(ids):
        raise ValueError(f"plugin {p.id}: its cleanup tools need unique ids")


def _check_files(p: type[Plugin]) -> None:
    """Its window files (named, unique, .js scripts and .css styles) and the files it ships (relative paths)."""
    for what, ext, names in (("ui_scripts", ".js", p.ui_scripts), ("ui_styles", ".css", p.ui_styles)):
        if not isinstance(names, tuple) or not all(
            isinstance(n, str) and UI_FILE.fullmatch(n) and n.endswith(ext) and ".." not in n for n in names
        ):
            raise ValueError(f"plugin {p.id}: {what} must be file names in its package ending in {ext}")
        if len(set(names)) != len(names):
            raise ValueError(f"plugin {p.id}: {what} names a file twice")
    if not isinstance(p.shipped, tuple) or not all(
        isinstance(x, tuple)
        and len(x) == 2
        and all(isinstance(y, str) and SHIPPED.fullmatch(y) and ".." not in y.split("/") for y in x)
        for x in p.shipped
    ):
        raise ValueError(f"plugin {p.id}: shipped must be (source, folder in the app) pairs of relative paths")


# The parts of API 2 a plugin from a folder declares by saying "api": 2 in its manifest (external.py refuses an
# "api": 1 plugin that uses one, so what it relies on is never quietly ignored by a Pomona that has API 1 only)
API2_HOOKS = ("album_checks", "holds_folder", "folder_moved", "program_folder", "selfcheck")
API2_KIND = ("lane", "offered", "paths", "describe", "songs", "blocks_update")


def api2_parts(p: Plugin) -> list[str]:
    """The parts of plugin API 2 a plugin uses (none for a plugin written for API 1)."""
    cls = type(p)
    parts = [what for what in ("routes", "cleanup_tools", "ui_scripts", "ui_styles") if getattr(cls, what)]
    if cls.place != "sidebar":
        parts.append("place")
    plain = {f.name: f.default for f in fields(JobKind)}
    parts += sorted({f"a job kind's {f}" for j in cls.jobs for f in API2_KIND if getattr(j, f) != plain[f]})
    if any(s.validate is not None for s in cls.settings):
        parts.append("a setting's validate")
    parts += [h for h in API2_HOOKS if getattr(cls, h) is not getattr(Plugin, h)]
    return parts


# The parts of API 3 (1.12.0): a plugin from a folder that uses one says "api": 3 in its manifest
API3_HOOKS = ("job_ended",)


def api3_parts(p: Plugin) -> list[str]:
    """The parts of plugin API 3 a plugin uses (none for a plugin written for API 1 or 2)."""
    cls = type(p)
    parts = [h for h in API3_HOOKS if getattr(cls, h) is not getattr(Plugin, h)]
    if any(s.kind == "lines" for s in cls.settings):
        parts.append('a setting of kind "lines"')
    return parts


def _check_kind(p: type[Plugin], j: JobKind) -> None:
    where = f"plugin {p.id}: job kind {j.name}"
    if not isinstance(j.lane, str) or (j.lane and not NAME.fullmatch(j.lane)):
        raise ValueError(f"{where}: its lane must be a short lower-case name")
    if not isinstance(j.blocks_update, str) or len(j.blocks_update) > MAX_TEXT:
        raise ValueError(f"{where}: blocks_update must be text")
    for what in ("paths", "describe", "songs"):
        if getattr(j, what) is not None and not callable(getattr(j, what)):
            raise ValueError(f"{where}: {what} must be a function")
    if j.offered and j.paths is None:
        raise ValueError(f"{where}: a kind the window may start must name the paths its params hold (paths)")
    if not isinstance(j.aliases, tuple) or not all(isinstance(a, str) and NAME.fullmatch(a) for a in j.aliases):
        raise ValueError(f"{where}: its aliases must be short lower-case names")


def _check_route(p: type[Plugin], r: Route) -> None:
    where = f"plugin {p.id}: route {r.name!r}"
    if not isinstance(r.name, str) or not NAME.fullmatch(r.name):
        raise ValueError(f"{where}: its name must be a short lower-case name")
    if r.method not in ("GET", "POST") or not callable(r.run):
        raise ValueError(f"{where}: needs a method (GET or POST) and a function to run")
    if r.paths is not None and not callable(r.paths):
        raise ValueError(f"{where}: paths must be a function")
    if r.method == "POST" and (r.file or r.parts):
        raise ValueError(f"{where}: only a GET route serves a file or takes extra path segments")
    if not isinstance(r.parts, tuple) or len(r.parts) > MAX_PARTS:
        raise ValueError(f"{where}: it takes at most {MAX_PARTS} extra path segments")
    for part in r.parts:
        try:
            re.compile(part)
        except (re.error, TypeError) as e:
            raise ValueError(f"{where}: a segment's pattern doesn't compile: {e}") from None
