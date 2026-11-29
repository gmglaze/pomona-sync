"""Album work shared by the jobs that send music (send, replace) and the preview: preparing an album folder (a
selection's staging copy, the catalogue and lyrics checks, the tag cleaner's copies), planning it against the iPod's
copy of the album, what an old track passes on to the one that replaces it, and the write-back of the cleaned tags."""

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from .. import config, jobs, syncplan
from ..core import albumcheck, cover, plan, tagclean, tagwriteback
from ..core.atcsync import SyncError

logger = logging.getLogger(__name__)  # not "log": prepare and check take log, the job's progress lines


@dataclass
class Prepared:
    """An album folder made ready to plan: checked, and its tags cleaned into copies in work."""

    src: Path  # what the checks and the cleaner read: the folder, or a selection's staging copy of it
    work: Path  # the cleaned copies
    partial: bool  # a selection of some songs, not the whole folder
    rules: dict
    opts: dict  # what the checks decided, for the cleaner
    checks: dict  # what the checks found (flags, notes, titles, explicit, catalog)
    rep: dict  # the cleaner's report
    rows: list  # the cleaned copies as tracks to send
    names: dict  # cleaned file name -> source file name
    sizes: dict  # cleaned copy path -> its size and the source file's


def selection(job, src: Path) -> Path:
    """A drop of some songs, not the whole folder: params["files"] names them. Copies of just those songs (and the
    folder's images) go to a staging folder that the checks and the cleaner read; write-back still targets the
    real files, since the cleaned copies keep the source names."""
    files = job.params.get("files") or []
    if not files:
        return src
    missing = [f for f in files if not (src / f).is_file()]
    if missing:
        raise SyncError(f"not found in {src.name}: {', '.join(missing)}")
    stage = config.WORK / "selection" / f"{job.id}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    for f in files:
        shutil.copy2(src / f, stage / f)
    for img in list(src.glob("*.jpg")) + list(src.glob("*.jpeg")) + list(src.glob("*.png")):
        shutil.copy2(img, stage / img.name)
    job.say(
        f"{len(files)} selected song{'s' if len(files) != 1 else ''} from {src.name}; "
        "the album's other songs on the iPod stay as they are"
    )
    return stage


def prepare(job, folder: Path, work: Path, library_genre, log) -> Prepared:
    """Everything about an album folder that needs no iPod: the selection, then check()."""
    return check(job, selection(job, folder), work, library_genre, log)


def check(job, src: Path, work: Path, library_genre, log) -> Prepared:
    """The catalogue and lyrics checks on the songs in src, and the tag cleaner's copies in work.
    library_genre(artist) answers for a folder without a genre (None: no library to ask)."""
    rules = config.rules()
    opts, checks = albumcheck.decide(
        src, rules, genre_arg=job.params.get("genre"), library_genre=library_genre, cache_dir=config.CACHE, log=log
    )
    if work.exists():
        shutil.rmtree(work)
    rep = tagclean.clean_album(src, work, opts)
    rows = plan.read_album_folder(work)
    names = {t["out_file"]: t["file"] for t in rep["tracks"]}
    sizes = {}
    for r in rows:
        p = Path(r["path"])
        sizes[r["path"]] = {p.stat().st_size, (src / names.get(p.name, p.name)).stat().st_size}
        r["has_cover"] = bool(cover.front_cover(p.read_bytes()))
    return Prepared(src, work, bool(job.params.get("files")), rules, opts, checks, rep, rows, names, sizes)


def plan_against(job, prep: Prepared, dbdir, remove_missing=False):
    """The album against the iPod's copy of it in dbdir (None: no copy, so a new album): its tracks there and the
    plan. A selection never removes the songs it leaves out, and can't rebuild an album split on the iPod."""
    if prep.partial:
        remove_missing = False
    rep, rows = prep.rep, prep.rows
    ip_rows = syncplan.ipod_album(dbdir, rep["album"], rep["album_artist"]) if dbdir else []
    pl = syncplan.plan_album(rows, prep.sizes, ip_rows, remove_missing=remove_missing)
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


class LibraryGenre:
    """The artist's usual genre for an album prepared before its session opens. The checks ask for it only when the
    files have no genre. It is answered from the latest backup (as the preview's is), then asked again of the
    session's fresh backup: if the answer holds, the line the checks said after asking (held back until then) is
    said; if not (or if the first answer left the cleaner without a genre), the album is checked again from the fresh
    backup, saying only lines not said already. Either way the genre is the one the iPod's library has now, and the
    log says it once."""

    def __init__(self, job):
        self.job = job
        self.asked, self.artist, self.answer = False, None, None
        self.said, self.held = [], []

    def ask(self, artist):
        """library_genre for the first preparation, before the session."""
        self.asked, self.artist = True, artist
        dbdir = jobs.latest_backup()
        self.answer = jobs.library_genre(dbdir, artist) if dbdir else (None, [])
        return self.answer

    def say(self, m):
        """log for the first preparation: said as it comes until the genre is asked, then held."""
        if self.asked:
            self.held.append(m)
        else:
            self.said.append(m)
            self.job.say(m)

    def holds(self, dbdir) -> bool:
        """In the session: whether the first answer is still the library's (the genre itself; only it is used)."""
        if not self.asked:
            return True
        if jobs.library_genre(dbdir, self.artist)[0] != self.answer[0]:
            return False
        for m in self.held:
            self.said.append(m)
            self.job.say(m)
        self.held = []
        return True

    def say_again(self, m):
        """log for a second check: only what the first did not already say."""
        if m not in self.said:
            self.job.say(m)


def carry(old: dict) -> dict:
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


def mmss(ms):
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


def write_back(job, work, src, names, retry: str):
    """Write the cleaned tags back to the source files, their old tags saved first (contract C3). If that fails the
    iPod is fine: the cleaned copies are kept, and the job says what to do (retry names the files and the job)."""
    try:
        return tagwriteback.write_back(work, src, jobs.tag_backup_dir(job), names=names, log=job.say)
    except Exception as e:  # broad on purpose: the iPod is already written; any failure is the job's to report
        job.keep_work = True
        job.say(f"write-back failed ({e}); the iPod is fine. Close any app using {retry} again.")
        logger.info(
            "job %s: write-back failed: %s: %s", job.uid, type(e).__name__, e, exc_info=not isinstance(e, OSError)
        )
        return None
