"""The temporary copies of albums imported from the archive (17 Dec 2026), and what becomes of each.

An import from the archive copies the album into <state folder>/staging/<job uid>/ (fetch.py), sends that copy as
any local album folder is sent, and keeps it as a pair (pairs.py: pc = the copy, archive = the album folder it came
from, files = the archive's files as copied). This file follows the copy from there:

  send_ended    the copy's send ended (Plugin.job_ended): well, so it is noted (and the plugin's look is asked to find
                the tag changes the send wrote back, with Copy later changes on); not well, so the copy is kept with
                the reason, for Activity and the plugin's status
  settle        the look's last step: a copy is removed once its send passed, the archive has every change it made, and
                nothing still needs it (no plan or job for it, no song flagged as maybe explicit that isn't settled:
                asked of the plugins' gates, registry.holds_folder). A copy that can't be removed stays, with why. A
                copy older than a week with nothing pending is removed whatever it holds.
  (an import of an album whose copy still waits here reuses that copy instead of making another: job.py, 18 Dec 2026;
   an older copy of it that never sent and that nothing needs is removed then)
  tidy          housekeeping: a folder in staging/ that no pair names (what a crash left), older than a week
  finished      what Activity says about an import once its copy is gone (imported.json, the last FINISHED_KEEP)
  notes         Activity's lines for the imports it follows (Plugin.activity)

Only this plugin's own staging folder is ever removed, never anything under the archive or the owner's folders
(remove: refused for any other place). The line Activity shows is kept in the pair, written where things happen."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ... import jobs
from ...core import fsutil
from ..base import ActivityNote, JobEnded
from . import events, mirror
from .pairs import SYNC, Pair, Pairs, key, under

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)

WEEK = 7 * 86400.0  # seconds a copy may wait with nothing pending before it is removed
FINISHED = "imported.json"
FINISHED_KEEP = 100


def root_of(state: Path) -> Path:
    """The folder every import's copy is made in: <state folder>/staging (config.archive_staging, which the app lets an
    import use, as it does the unzipped folder)."""
    return Path(state) / "staging"


def remove(state: Path, folder: str | Path) -> None:
    """A temporary copy's folder (staging/<job uid>) removed. ValueError for any other place: only the plugin's own
    staging folder is ever removed here, and never the folder of all of them."""
    top = root_of(state)
    if key(folder) == key(top) or not under(folder, top):
        raise ValueError(f"{folder} is not one of the archive plugin's temporary copies: nothing was removed")
    if Path(folder).exists():
        shutil.rmtree(folder)


def settling(store: Pairs) -> bool:
    """Whether a temporary copy has passed its send and waits to be removed (the plugin's look is then asked, so it
    goes once the job that was holding it has ended)."""
    return any(p.staged and p.sent for p in store.all())


def _line(pair: Pair, what: str) -> str:
    return f"Imported {pair.name} from the archive: {what}"


def send_ended(host: Host, store: Pairs, job: JobEnded) -> bool | None:
    """A send that ended, if it was of a temporary copy (else None: it is for the rest of the plugin). True when the
    plugin's look should run: the send passed and its changes are to be found."""
    folder = job.params.get("folder")
    pair = store.find(folder) if isinstance(folder, str) else None
    if pair is None or not pair.staged:
        return None
    if events.sent(job, songs=True) is not None:
        # an import from the archive always brings the archive's album in line with what the import made of it,
        # whatever Copy later changes says (that setting is about albums kept on this PC): it is what the owner asked
        # for (owner, 17 Dec 2026: "if needed, write back to archive folder and overwrite"); hands-off still decides
        # whether the sync waits for Go
        store.update(
            pair.id,
            sent=time.time(),
            send_uid=job.uid or pair.send_uid,
            want=SYNC,
            note="",
            line=_line(pair, "on the iPod; its changes are being written to the archive"),
        )
        return True
    if job.state in ("failed", "cancelled"):
        why = f"the send {job.state}; its temporary copy is kept"
    elif any(_failed(w) for w in _rows(job.result.get("write_back"))):
        why = "its cleaned tags couldn't all be written to the temporary copy, which is kept"
    else:
        return False  # stopped for review or the owner's check: its send goes on from there
    store.update(pair.id, note=why, send_uid=job.uid or pair.send_uid, line=_line(pair, why))
    return False


def _rows(v: object) -> list[object]:
    return list(v) if isinstance(v, (list, tuple)) else []


def _failed(w: object) -> bool:
    return bool(w.get("error")) if hasattr(w, "get") else False


def _mentions(v: object, folder: Path) -> bool:
    """Whether a job's params name a path inside the folder (a send of it, a scan or a clean version of its songs)."""
    if isinstance(v, str):
        return len(v) > 3 and under(v, folder)
    if isinstance(v, dict):
        return any(_mentions(x, folder) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_mentions(x, folder) for x in v)
    return False


def _pending(host: Host, pair: Pair, busy: set[object]) -> str:
    """What still needs the copy ("" for nothing): a plan of the plugin's for it waiting or under way, or a job of any
    kind that names its folder or its pair."""
    if pair.id in busy:
        return "waiting for the Archive plugin's plan to bring the archive's copy up to date"
    for j in host.runtime.manager.list_jobs():
        if j.state in jobs.ACTIVE and (j.params.get("pair") == pair.id or _mentions(j.params, Path(pair.pc))):
            return f"waiting for {j.title}"
    return ""


def pending(host: Host, pair: Pair) -> str:
    """What still needs a temporary copy ("" for nothing), as settle asks it: a plan of the plugin's for it, or a job
    that names its folder (18 Dec 2026: an import of the same album again drops an older copy that nothing needs)."""
    busy = {p.params.get("pair") for p in host.proposals() if p.state in ("waiting", "approved")}
    return _pending(host, pair, busy)


def settle(host: Host, store: Pairs, busy: set[object]) -> list[str]:
    """Each temporary copy whose work is done removed, or the reason it stays noted (see the module's docstring). The
    names of the albums whose copies were removed."""
    from ..registry import holds_folder

    out: list[str] = []
    host.runtime.refresh(host.plugin.id)
    busy |= {p.params.get("pair") for p in host.proposals() if p.state in ("waiting", "approved")}
    now = time.time()
    for pair in store.all():
        stale = now - pair.added > WEEK
        if not pair.staged or not (pair.sent or stale):
            continue
        if pending := _pending(host, pair, busy):
            store.update(pair.id, line=_line(pair, pending))
            continue
        if why := holds_folder(Path(pair.pc), tuple(pair.flagged)) if Path(pair.pc).is_dir() else "":
            store.update(pair.id, line=_line(pair, f"waiting for its explicit songs ({why})"))
            continue
        if Path(pair.pc).is_dir() and not stale and _behind(host, store, pair):
            store.update(pair.id, line=_line(pair, "its changes aren't in the archive yet"))
            continue
        if _finish(host, store, pair, stale):
            out.append(pair.name)
    return out


def _behind(host: Host, store: Pairs, pair: Pair) -> bool:
    """Whether the archive's album lacks a change the copy has (a file new or changed, or one it replaced): an import
    from the archive always brings the archive in line, whatever Copy later changes says (send_ended)."""
    from . import look  # not at the top: the look asks this file to settle each look

    todo, gone = look.differences(store, pair, mirror.listing(Path(pair.pc)))
    return bool(todo or gone)


def _finish(host: Host, store: Pairs, pair: Pair, stale: bool) -> bool:
    """The copy removed and its pair dropped, with the line Activity keeps for the import. False (and why, in the pair)
    when it couldn't be removed."""
    try:
        remove(host.state_dir, pair.staged)
    except OSError as e:
        why = f"its temporary copy couldn't be removed ({e.__class__.__name__}: {e}); it is kept"
        store.update(pair.id, note=why, line=_line(pair, why))
        log.warning("%s: %s", pair.name, why)
        return False
    if not pair.sent:
        what = "it was not finished within a week, so its temporary copy was removed"
    elif pair.updated:
        what = f"{pair.updated} file{'' if pair.updated == 1 else 's'} updated in the archive"
    else:
        what = "nothing changed in the archive"
    line = _line(pair, what)
    store.remove(pair.id)
    add_finished(host.state_dir, pair.send_uid, line)
    log.info("%s", line)
    return True


def tidy(state: Path, now: float) -> int:
    """Housekeeping: each folder in staging/ that no pair names and that is older than a week removed (what a crash left
    before its pair was recorded). How many."""
    top, n = root_of(state), 0
    if not top.is_dir():
        return 0
    named = {key(p.staged) for p in Pairs(state).all() if p.staged}
    for d in top.iterdir():
        try:
            if d.is_dir() and key(d) not in named and now - d.stat().st_mtime > WEEK:
                remove(state, d)
                n += 1
        except OSError as e:
            log.warning("a leftover temporary copy %s couldn't be removed: %s", d, e)
    return n


# ---- what Activity says -----------------------------------------------------------------------------------------
def _finished(state: Path) -> list[dict[str, object]]:
    try:
        raw = fsutil.read_json(Path(state) / FINISHED)
    except OSError, ValueError:
        return []
    items = raw.get("done") if isinstance(raw, dict) else None
    return [d for d in items or [] if isinstance(d, dict) and isinstance(d.get("uid"), str)]


def add_finished(state: Path, uid: str, line: str) -> None:
    """An import's closing line kept for Activity (the last FINISHED_KEEP), under its send's uid."""
    if not uid:
        return
    done = [d for d in _finished(state) if d.get("uid") != uid] + [{"uid": uid, "line": line, "when": time.time()}]
    try:
        fsutil.atomic_write_json(Path(state) / FINISHED, {"done": done[-FINISHED_KEEP:]})
    except OSError as e:
        log.warning("the archive plugin couldn't note a finished import: %s", e)


def notes(state: Path) -> list[ActivityNote]:
    """Activity's line for each import: those whose copy is still here (busy until their send passed; a need when
    something went wrong), then those finished."""
    out: list[ActivityNote] = []
    for p in Pairs(state).all():
        if p.staged and p.send_uid and p.line:
            out.append(ActivityNote(p.send_uid, p.line, need=bool(p.note), busy=not p.sent and not p.note))
    seen = {n.uid for n in out}
    out += [ActivityNote(str(d["uid"]), str(d.get("line") or "")) for d in _finished(state) if d["uid"] not in seen]
    return out
