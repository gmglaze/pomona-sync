"""Album work shared by the jobs that send music (send, replace) and the preview: preparing an album folder (a
selection's staging copy, the catalogue and lyrics checks, the tag cleaner's copies), planning it against the iPod's
copy of the album, what the review sheet shows of it, what an old track passes on to the one that replaces it, and
the write-back of the cleaned tags."""

import base64
import functools
import logging
import re
import shutil
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from .. import config, jobs, library, programs, syncplan
from ..core import albumcheck, albumfolder, albumpolicy, plan, tagclean, tagwriteback, tempo
from ..core.albummatch import MatchAnswer, MatchAsk, Matcher
from ..core.atcsync import SyncError
from ..core.models import (
    AlbumChecks,
    AlbumPlan,
    BpmDetect,
    Carry,
    CleanOptions,
    CleanReport,
    Concern,
    Contributor,
    GenreLookup,
    IpodRow,
    JSONObject,
    Log,
    SendTrack,
    WriteBackResult,
)
from ..core.trackfiles import TrackFiles
from ..devices import main as main_device
from .model import Job

logger = logging.getLogger(__name__)  # not "log": prepare and check take log, the job's progress lines


@dataclass
class Prepared:
    """An album folder made ready to plan: checked, and its tags cleaned into copies in work."""

    src: Path  # what the checks and the cleaner read: the folder, or a selection's staging copy of it
    work: Path  # the cleaned copies
    partial: bool  # a selection of some songs, not the whole folder
    rules: JSONObject
    opts: CleanOptions  # what the checks decided, for the cleaner
    checks: AlbumChecks  # what the checks found (flags, notes, titles, explicit, catalog)
    rep: CleanReport  # the cleaner's report
    rows: list[SendTrack]  # the cleaned copies as tracks to send
    names: dict[str, str]  # cleaned file name -> source file name
    sizes: dict[str, set[int]]  # cleaned copy path -> its size and the source file's
    files: TrackFiles  # the album's MP3s, each read once (the cleaned copies are in memory for the plan and upload)
    names_before: set[tuple[str, str | None]] = field(default_factory=set)  # (album, album artist) before write-backs
    # an album in disc folders or in a folder another wraps, read from its staging copy (14 Dec 2026): cleaned file
    # name -> the song's path from the album folder ("CD2/01 Song.mp3") now (places), and after the write-back, which
    # renames it in its own disc folder when the cleaner did (targets); empty for an album whose songs are in it
    places: dict[str, str] = field(default_factory=dict)
    targets: dict[str, str] = field(default_factory=dict)

    def source(self, cleaned: str) -> str:
        """A cleaned copy's song as it is named in the album folder before the write-back (its path from the folder
        for a song in a disc folder)."""
        return self.places.get(cleaned) or self.names.get(cleaned, cleaned)

    def in_folder(self, cleaned: str, folder: Path) -> str:
        """A cleaned copy's song as it is named in the album folder now: the name the write-back gave it, if it is
        there, else its name before."""
        after = self.targets.get(cleaned, cleaned)
        return after if (folder / after).exists() else self.source(cleaned)


def selection(job: Job, src: Path, store: TrackFiles | None = None) -> Path:
    """A drop of some songs, not the whole folder: params["files"] names them. Copies of just those songs (and the
    folder's images) go to a staging folder that the checks and the cleaner read; write-back still targets the
    real files, since the cleaned copies keep the source names. store: the job's files (a song read for its copy
    is kept there for the checks)."""
    files = job.params.get("files") or []
    if not files:
        return spread_copy(job, src, store)
    missing = [f for f in files if not (src / f).is_file()]
    if missing:
        raise SyncError(f"not found in {src.name}: {', '.join(missing)}")
    stage = config.WORK / "selection" / f"{job.id}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    store = store or TrackFiles()
    for f in files:
        store.copy(src / f, stage / f)
    for img in list(src.glob("*.jpg")) + list(src.glob("*.jpeg")) + list(src.glob("*.png")):
        shutil.copy2(img, stage / img.name)
    job.say(
        f"{len(files)} selected song{'s' if len(files) != 1 else ''} from {src.name}; "
        "the album's other songs on the iPod stay as they are"
    )
    return stage


def spread_copy(job: Job, src: Path, store: TrackFiles | None = None) -> Path:
    """An album whose songs sit in its disc folders or in the one album folder it wraps (core/albumfolder.py, 14 Dec
    2026): copies of all its songs, disc by disc, in one staging folder, which the checks and the cleaner read as they
    read any album folder (each song keeps its name; albumfolder.staged). Each song's disc goes to the cleaner, which
    numbers the songs straight through, and the write-back puts the cleaned tags back into each song where it is
    (check). An album whose songs are in its folder is read there (src)."""
    if not albumfolder.spread(src):
        return src
    songs = albumfolder.staged(src)
    stage = config.WORK / "selection" / f"{job.id}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    store = store or TrackFiles()
    for name, song in songs.items():
        store.copy(song.path, stage / name)
    discs = sorted({song.disc for song in songs.values()} - {0})
    if discs:
        plural = "s" if len(discs) != 1 else ""
        job.say(f"{len(songs)} songs in {len(discs)} disc folder{plural} of {src.name}, as one album")
    else:
        inner = next(iter(songs.values())).path.parent
        job.say(f"{len(songs)} songs in {inner.relative_to(src).as_posix()}, the album folder {src.name} holds")
    return stage


def spread_songs(job: Job, src: Path) -> dict[str, albumfolder.Song]:
    """The staged songs of an album read from spread_copy's staging folder ({} for one read where it is)."""
    folder = Path(job.params.get("folder") or src)
    if job.params.get("files") or folder == src:
        return {}
    return albumfolder.staged(folder)


def prepare(job: Job, folder: Path, work: Path, library_genre: GenreLookup | None, log: Log) -> Prepared:
    """Everything about an album folder that needs no iPod: the selection, then check()."""
    files = TrackFiles()
    return check(job, selection(job, folder, files), work, library_genre, log, files)


def check(
    job: Job, src: Path, work: Path, library_genre: GenreLookup | None, log: Log, files: TrackFiles | None = None
) -> Prepared:
    """The catalogue and lyrics checks on the songs in src, and the tag cleaner's copies in work.
    library_genre(artist) answers for a folder without a genre (None: no library to ask). files: the job's files;
    each song is read once for the checks and the cleaner, and the cleaned copies stay in memory for the plan, the
    upload and the write-back."""
    files = files or TrackFiles()
    rules = config.rules()
    spread = spread_songs(job, src)
    opts, checks = albumcheck.decide(
        src,
        rules,
        genre_arg=job.params.get("genre"),
        library_genre=library_genre,
        cache_dir=config.CACHE,
        log=log,
        store=files,
        policy=policy_lookup(Path(job.params.get("folder") or src)),
        contributors=contributors(),
        source=Path(job.params.get("folder") or src),
        discs={name: song.disc for name, song in spread.items() if song.disc} or None,
        matcher=matcher(job),
    )
    if detect := opts.get("detect_bpm"):
        opts["bpm"] = missing_bpms(src, detect, files, log)
    if work.exists():
        shutil.rmtree(work)
    rep = tagclean.clean_album(src, work, opts, files)
    found = plan.read_album_folder(work, files)
    names = {t["out_file"]: t["file"] for t in rep["tracks"]}
    sizes: dict[str, set[int]] = {}
    backups = config.REPORTS / "tag_backups"
    before = tagwriteback.sizes_before(backups)  # sizes from before earlier write-backs
    rows: list[SendTrack] = []
    shas: list[str] = []
    for r in found:
        p = Path(r["path"])
        sizes[r["path"]] = {files.size(p), (src / names.get(p.name, p.name)).stat().st_size}
        if before:
            shas.append(sha := tagwriteback.audio_sha(files.data(p)))
            sizes[r["path"]] |= before.get(sha, set())
        rows.append({**r, "has_cover": bool(files.cover(p))})
    partial = bool(job.params.get("files"))
    out = Prepared(src, work, partial, rules, opts, checks, rep, rows, names, sizes, files)
    if spread:
        out.places, out.targets = _places(spread, names, Path(job.params["folder"]))
        for t in rep["tracks"]:  # the report names each song where it is, as the write-back's report does
            t["file"] = out.places.get(t["out_file"], t["file"])
    if shas and not partial:  # the album names these songs had before: where to look first for a renamed album
        out.names_before = tagwriteback.albums_before(backups, shas)
    return out


def _places(
    spread: Mapping[str, albumfolder.Song], names: Mapping[str, str], folder: Path
) -> tuple[dict[str, str], dict[str, str]]:
    """(cleaned name -> the song's path from the album folder now, cleaned name -> its path after the write-back) for
    an album read from its staging copy: a song the cleaner renamed (EXPLICIT added) keeps its own name with the same
    ending added, in its own disc folder."""
    places: dict[str, str] = {}
    targets: dict[str, str] = {}
    for cleaned, staged in names.items():
        song = spread.get(staged)
        if song is None:
            continue
        rel = song.path.relative_to(folder)
        places[cleaned] = rel.as_posix()
        added = cleaned[len(Path(staged).stem) :] if cleaned != staged else song.path.suffix
        targets[cleaned] = rel.with_name(song.path.stem + added).as_posix()
    return places, targets


_bpm_seen: dict[tuple[str, int, int, float, float, float | None], tuple[float, float]] = {}  # a preview's answers


def missing_bpms(src: Path, detect: BpmDetect, files: TrackFiles, log: Log) -> dict[str, int]:
    """The BPM detected for each song in src that has none (core/tempo.py), for the cleaner to set in its copy:
    the review shows it with the other tag changes, and it reaches the file only with the write-back after a
    send that passed. A song with a BPM is never looked at. Without ffmpeg, nothing is detected, and that is said.
    Each song is detected with its own track number's hint when the album policy gives one (detect["hints"]), else
    the album's (detect["hint"])."""
    tags = {f: files.id3(f) for f in sorted(src.glob("*.mp3"))}
    todo = [(f, _text(t.get("TBPM"))) for f, t in tags.items()]
    if not any(not b or b == "0" for _, b in todo):
        return {}
    exe = ffmpeg_path()
    if exe is None:
        log("BPM not detected: ffmpeg not found (name its folder in Settings, or put it on PATH)")
        return {}
    lo, hi, hint, hints = detect["lo"], detect["hi"], detect["hint"], detect.get("hints") or {}

    def run(f: Path) -> tuple[float, float]:
        h = albumpolicy.track_hint(hints, hint, track_of(f, tags[f].get("TRCK")))
        st = f.stat()
        key = (str(f), st.st_size, st.st_mtime_ns, lo, hi, h)
        if key not in _bpm_seen:
            _bpm_seen[key] = tempo.detect_bpm(f, lo, hi, h, exe)
        return _bpm_seen[key]

    return tempo.fill_missing(
        [(f, int(b) if b and b.isdigit() else None) for f, b in todo], lo, hi, hint, exe, log, detect=run
    )


def _text(frame: object) -> str | None:
    """A text frame's first value, stripped (None: no frame, or an empty one)."""
    got = getattr(frame, "text", None)
    return str(got[0]).strip() if got else None


def track_of(f: Path, trck: object) -> int | None:
    """A song's track number: the digits its TRCK frame starts with ("03", "3/12"), else those its file name starts
    with ("03 Song.mp3", as the cleaner reads a song without one)."""
    m = re.match(r"\s*(\d+)", _text(trck) or "")
    return int(m.group(1)) if m else tagclean.from_filename(f.stem).get("track")


def ffmpeg_path() -> str | None:
    """The ffmpeg Pomona uses: in a folder a plugin switched on names (such as Explicit content's ffmpeg folder), on
    PATH, or where winget put it (programs)."""
    from .. import plugins

    return programs.ffmpeg(plugins.program_folders("ffmpeg"))


def matcher(job: Job) -> Matcher | None:
    """What asks the album matching plugin switched on about the album folder this job imports (14 Dec 2026, owner: the
    hook kicks in when an album is imported, from any way to import): None when no plugin matches albums, or the job
    imports a selection of the folder's songs (an import of some songs isn't a decision about the album)."""
    folder = job.params.get("folder")
    if job.params.get("files") or not folder:
        return None
    from .. import plugins

    if not plugins.matching():
        return None

    def once(ask: MatchAsk) -> MatchAnswer | None:
        """The plugin's answer, asked once per album for this job (a job that checks again isn't a second question)."""
        key = (str(ask.folder), tuple(ask.signature))
        if key not in job.matched:
            job.matched[key] = plugins.match_album(ask)
        return job.matched[key]

    return once


def contributors() -> list[Contributor]:
    """The album check contributors for a send, a preview, a replace and an audit: those of the plugins switched on
    (such as Explicit content's: Apple's flags it doesn't mark and the lyrics screen)."""
    from .. import plugins

    return plugins.album_contributors()


def policy_lookup(folder: Path) -> albumcheck.PolicyLookup:
    """The album policy of an album folder, by its album artist (a plugin's albums: pomona/plugins), for the checks.
    folder: the album's own folder (a selection's staging copy is not where the album lives)."""
    from .. import plugins

    return functools.partial(plugins.album_policy, folder)


def plan_against(
    job: Job, prep: Prepared, dbdir: Path | None, remove_missing: bool = False, lost: Collection[int] = ()
) -> tuple[list[IpodRow], AlbumPlan]:
    """The album against the iPod's copy of it in dbdir (None: no copy, so a new album): its tracks there and the
    plan. A selection never removes the songs it leaves out, and can't rebuild an album split on the iPod. A whole
    folder whose album the iPod doesn't have by name may be on it under an older name (syncplan.renamed_album):
    the plan is then that album's, with renamed_from; failing that, under one of the album policy's former names
    (syncplan.former_album), the plugin's word that it is this album even with its titles changed too."""
    if prep.partial:
        remove_missing = False
    rep, rows = prep.rep, prep.rows
    ip_rows: list[IpodRow] = syncplan.ipod_album(dbdir, rep["album"], rep["album_artist"]) if dbdir else []
    renamed = None
    if dbdir and not ip_rows and not prep.partial:
        found = syncplan.renamed_album(dbdir, rows, prep.sizes, prep.names_before)
        if found is None and (former := prep.checks.get("former_names")):
            found = syncplan.former_album(dbdir, rows, prep.sizes, former)
        if found is not None:
            ip_rows, renamed = found
    pl = syncplan.plan_album(rows, prep.sizes, ip_rows, remove_missing=remove_missing, renamed_from=renamed, lost=lost)
    job.tracks = len(rows) + sum(1 for a in pl["actions"] if a["action"] == "remove")
    if prep.partial:
        if pl["mode"] == "update" and not pl["album_id"]:
            raise SyncError(
                f"'{rep['album']}' is split into several albums on the iPod; "
                "drop the whole album folder to rebuild it as one"
            )
        for a in pl["actions"]:
            if a["action"] == "keep":
                a["reasons"] = ["not in this selection"]
        prep.checks["notes"] = [n for n in prep.checks.get("notes") or [] if not n.startswith("Apple's album also has")]
        pl["partial"] = len(rows)
    return ip_rows, pl


QUIET_CHANGES = ("removed GEOB", "removed PRIV", "removed MCDI")  # hidden tags every file sheds; not worth showing


def shown_changes(changes: list[str]) -> list[str]:
    """A file's tag changes as the window shows them: without the hidden tags every file sheds."""
    return [c for c in changes if not c.startswith(QUIET_CHANGES)]


def review(
    job: Job, prep: Prepared, pl: AlbumPlan, folder: Path, snapshot_from: str | None, found: list[Concern]
) -> dict[str, object]:
    """What the review sheet shows of an album prepared and planned: a preview's result, and an import stopped for
    the owner keeps the same. found: its concerns (jobs.concerns), the reasons it would stop or stopped."""
    rep, checks = prep.rep, prep.checks
    return {
        "folder": str(folder),
        "files": job.params.get("files") or None,
        "album": rep["album"],
        "album_artist": rep["album_artist"],
        "genre": rep["genre"],
        "genre_given": job.params.get("genre") or None,  # the genre the owner gave (History's Choose a genre)
        "year": rep["year"],
        "cover": _cover(prep, folder),
        "tracks": _tracks(prep),
        "plan": pl,
        "checks": {k: checks.get(k) for k in ("flags", "notes", "titles", "explicit", "extra")},
        "catalog": cat.get("collection") if (cat := checks.get("catalog")) else None,
        "match": checks.get("match"),  # who matched the album, when a plugin was asked (core/albummatch.note)
        "snapshot_from": snapshot_from,
        "concerns": found,
    }


def _cover(prep: Prepared, folder: Path) -> str | None:
    """The album's cover as the review sheet shows it, as a small data URL: the first song's cover as the checks read
    it (a song's own, or one they found for songs that had none), else the image file beside the songs
    (core.cover.folder_image), the fallback the import's row in Activity uses too (core.cover.album_cover).
    14 Dec 2026: the sheet stopped at the songs, so an album with a .jpg beside songs that carry no cover showed none
    here while its row showed the .jpg. The songs are not read again for this: each is read once
    (tests/test_read_once)."""
    from ..core import cover as covers

    data = next((d for r in prep.rows if (d := prep.files.cover(r["path"]))), None)
    if data is None:
        try:
            pick = covers.folder_image(folder)
            data = pick.read_bytes() if pick is not None else None
        except OSError as e:  # the folder can't be read now: no cover rather than no sheet
            logger.debug("folder image of %s not read: %s", folder, e)
    return "data:image/jpeg;base64," + base64.b64encode(library._thumb(data, 300)).decode() if data else None


def _tracks(prep: Prepared) -> list[dict[str, object]]:
    changes = {t["out_file"]: shown_changes(t["changes"]) for t in prep.rep["tracks"]}
    return [
        {
            "n": r["track"],
            "title": r["title"],
            "artist": r["artist"],
            "ms": r["total_time_ms"],
            "kbps": r["bit_rate"],
            "file": prep.source(Path(r["path"]).name),
            "changes": changes.get(Path(r["path"]).name, []),
        }
        for r in prep.rows
    ]


class LibraryGenre:
    """The artist's usual genre for an album prepared before its session opens. The checks ask for it only when the
    files have no genre. It is answered from the latest backup (as the preview's is), then asked again of the
    session's fresh backup: if the answer holds, the line the checks said after asking (held back until then) is
    said; if not (or if the first answer left the cleaner without a genre), the album is checked again from the fresh
    backup, saying only lines not said already. Either way the genre is the one the iPod's library has now, and the
    log says it once."""

    answer: tuple[str | None, list[tuple[str, int]]] | None  # what ask() got
    artist: str | None
    said: list[str]
    held: list[str]

    def __init__(self, job: Job) -> None:
        self.job = job
        self.asked, self.artist, self.answer = False, None, None
        self.said, self.held = [], []

    def ask(self, artist: str) -> tuple[str | None, list[tuple[str, int]]]:
        """library_genre for the first preparation, before the session."""
        self.asked, self.artist = True, artist
        dbdir = jobs.latest_db(self.job.udid or main_device.main()[0])
        self.answer = answer = jobs.library_genre(dbdir, artist) if dbdir else (None, [])
        return answer

    def say(self, m: str) -> None:
        """log for the first preparation: said as it comes until the genre is asked, then held."""
        if self.asked:
            self.held.append(m)
        else:
            self.said.append(m)
            self.job.say(m)

    def holds(self, dbdir: Path) -> bool:
        """In the session: whether the first answer is still the library's (the genre itself; only it is used)."""
        if not self.asked:
            return True
        answer = cast(tuple[str | None, list[tuple[str, int]]], self.answer)  # asked, so answered
        if jobs.library_genre(dbdir, self.artist)[0] != answer[0]:
            return False
        for m in self.held:
            self.said.append(m)
            self.job.say(m)
        self.held = []
        return True

    def say_again(self, m: str) -> None:
        """log for a second check: only what the first did not already say."""
        if m not in self.said:
            self.job.say(m)


def carry(old: IpodRow) -> Carry:
    """What a track on the iPod passes on to the one replacing it: the date it was added, and its plays and skips."""
    return {
        "date_added": plan.mac_time(old["date_added"]),
        "stats": {
            "play_count_user": int(old["play_count_user"] or 0),
            "play_count_recent": int(old["play_count_recent"] or 0),
            "skip_count_user": int(old["skip_count_user"] or 0),
            "skip_count_recent": int(old["skip_count_recent"] or 0),
            "has_been_played": bool(old["has_been_played"]),
        },
    }


def mmss(ms: float | None) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


KEPT_SAYS = "Its folder is in the archive: Pomona doesn't write there; the Archive plugin keeps it"


def kept_skip(job: Job, src: Path) -> str:
    """Why a source folder is not written to ("" when it may be): it is inside a kept folder (the Archive plugin's
    archive folder, Plugin.kept_folders), which Pomona reads and never writes (17 Dec 2026: an album dropped from the
    archive had its cleaned tags written straight into it). The skip is said in the job's log; it is no failure, and
    the iPod is updated from the cleaned copies as ever."""
    from ..plugins import registry  # not at the top: the plugins import the jobs

    if not registry.kept(src):
        return ""
    job.say(f"tags not written back: {KEPT_SAYS}.")
    return KEPT_SAYS


def write_back(
    job: Job,
    work: Path,
    src: Path,
    names: Mapping[str, str],
    retry: str,
    files: TrackFiles | None = None,
    targets: Mapping[str, str] | None = None,
) -> list[WriteBackResult] | None:
    """Write the cleaned tags back to the source files, their old tags saved first (contract C3). If that fails the
    iPod is fine: the cleaned copies are kept, and the job says what to do (retry names the files and the job).
    files: the job's files, holding the cleaned copies in memory (each source is still read from disk). targets:
    where each song is to be after it (Prepared.targets: a song in a disc folder stays in it)."""
    try:
        return tagwriteback.write_back(
            work, src, jobs.tag_backup_dir(job), names=names, log=job.say, files=files, targets=targets
        )
    except Exception as e:  # broad on purpose: the iPod is already written; any failure is the job's to report
        job.keep_work = True
        job.say(f"write-back failed ({e}); the iPod is fine. Close any app using {retry} again.")
        logger.info(
            "job %s: write-back failed: %s: %s", job.uid, type(e).__name__, e, exc_info=not isinstance(e, OSError)
        )
        return None
