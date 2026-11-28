"""Album work shared by the jobs that send music (send, replace) and the preview: what an old track passes on to
the one that replaces it, and the write-back of the cleaned tags to the source files."""

from .. import jobs
from ..core import plan, tagwriteback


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
    except Exception as e:
        job.keep_work = True
        job.say(f"write-back failed ({e}); the iPod is fine. Close any app using {retry} again.")
        return None
