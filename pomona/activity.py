"""Activity: one place for everything Pomona is doing (the owner's decision, 13 Dec 2026).

Every source fills the same kind of row: the imports (History's list, imports.py), the plugins' plans (plugins/
runtime.py), the jobs nobody else shows (a check, a read of the iPod, an unzip, a plugin's job started from the window)
and the album folders waiting in the incoming folder that the main iPod doesn't have (the New list, incoming.py). One
album is one row through all its stages: a plan that converts a FLAC download and sends it (Proposal.jobs names its
send) shares one row with the import that send made, so the row reads "converting 9 of 17", then "importing", then
"needs you", then done. A plugin's plan about an album folder an import worked on (Explicit content's scan of the songs
an import flagged) joins that import's row, and what a plugin says about an import (Plugin.activity) adds its line and
its panel there.

  rows(manager, runtime, incoming)   every row, in its group: need (the owner has something to do), running (under
                                     way, queued or waiting for the iPod), ready (new albums to send), done
  summary(manager, runtime)          {"need", "running"}: Activity's badge in the window's status poll, counted from
                                     the same rows (no incoming folder read; the plugins' notes are the ones the
                                     watcher's look asked for last)

A row: {id, source {id, name}, plugin, group, state, label, tone, title, sub, line, progress, cover, actions, detail,
links, when}. Its id stays the same through its stages (a plan's, once a plan started it), so the window keeps it open
and a toast can open it. What needs the owner survives a restart: imports from their reports, plans from their store,
the plugins' notes from what they keep."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from . import imports, jobs
from .core import albummatch

if TYPE_CHECKING:
    from .plugins.base import ActivityNote, Proposal
    from .plugins.runtime import Runtime

NEED, RUNNING, READY, DONE = "need", "running", "ready", "done"
GROUPS = (NEED, RUNNING, READY, DONE)
PLANS_SHOWN = 60  # a plugin's newest plans shown (every one waiting for Go, however old)
JOBS_SHOWN = 50  # the jobs of this run nobody else shows, newest first (as /api/jobs)
HELD_SHOWN = 100  # the albums a matching plugin held back that Ready to import lists with Offer anyway
IMPORT = {"id": "import", "name": "Import"}
JOBS_SOURCE = {"id": "pomona", "name": "Pomona"}
NEW = {"id": "new", "name": "New"}

# What an import's outcome reads as on its row: the chip's words and colour
IMPORT_LABEL = {
    "waiting": ("Waiting", "amber"),
    "running": ("Importing", "teal"),
    "added": ("Added", "green"),
    "updated": ("Updated", "teal"),
    "renamed": ("Renamed", "teal"),
    "same": ("No changes", ""),
    "review": ("Needs you", "amber"),
    "failed": ("Failed", "red"),
    "check": ("Check", "amber"),
    "cancelled": ("Cancelled", ""),
}
PLAN_LABEL = {
    "waiting": ("Waiting for your Go", "amber"),
    "approved": ("Under way", "teal"),
    "done": ("Done", "green"),
    "failed": ("Stopped", "red"),
    "stopped": ("Not finished", "amber"),
    "skipped": ("Skipped", ""),
}
JOB_LABEL = {"queued": ("Queued", ""), "waiting": ("Waiting", "amber"), "running": ("Running", "teal")}
COUNTED = (("add", "added"), ("update", "fixed"), ("replace", "replaced"), ("remove", "removed"))


class Action(TypedDict):
    id: str  # go, skip, back, review, genre, retry, dismiss, cancel, import, unzip
    label: str
    primary: NotRequired[bool]
    plugin: NotRequired[str]  # go, skip, back: the plan's plugin and id
    plan: NotRequired[str]
    uid: NotRequired[str]  # review, genre, retry, dismiss: the import
    job: NotRequired[int]  # cancel, review (a check's): the job this run
    device: NotRequired[str]  # send, unzip: the main iPod (Settings, Filing), "" for the one shown


class Row(TypedDict):
    id: str
    source: dict[str, str]
    plugin: str  # the plugin the row belongs to ("" for none): Activity shown for one plugin keeps these
    group: str
    state: str
    label: str  # the state as the row's chip says it
    tone: str  # its colour: amber, teal, green, red or ""
    title: str
    sub: str  # who and where: the album artist, the folder's name, the iPod
    line: str  # what is happening, or what is needed
    progress: dict[str, Any] | None  # a running job's {pct, left_s}
    cover: str | None  # the picture's address (the window adds its token)
    actions: list[Action]
    detail: dict[str, Any]  # steps, jobs, plans, log, changes (an import's uid: its per-song changes), panel
    links: dict[str, Any]  # import (uid), job (id), plan {plugin, id}, folder, zip
    when: float


def _key(folder: object) -> str:
    return os.path.normcase(os.path.normpath(str(folder))) if folder else ""


def new_key(path: object) -> str:
    """A new album's or zip's key in Activity: made from its path, so its cover's address (/api/incoming/<key>/art)
    names no path, and the server finds the folder by the key in its own listing."""
    return hashlib.sha256(_key(path).encode("utf-8")).hexdigest()[:16]


def _name(path: object) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _last_line(log: Iterable[str]) -> str:
    """A job's latest log line, without its time ("12:00:01 converting 9 of 17" reads "converting 9 of 17")."""
    lines = list(log)
    if not lines:
        return ""
    head, _, rest = lines[-1].partition(" ")
    return rest if len(head) == 8 and head.count(":") == 2 else lines[-1]


def _sentence(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


# ---- imports -----------------------------------------------------------------------------------------------------
def _import_line(e: imports.Entry, job: jobs.Job | None) -> str:
    out, c = e["outcome"], e["counts"]
    if out == "waiting":
        if job is not None and job.state == "waiting":
            return f"Waiting for {e['ipod_name'] or 'the iPod'} to be connected"
        return "Queued"
    if out == "running":
        return _sentence(_last_line(job.log)) if job is not None and job.log else "Comparing it with the iPod"
    if out in ("review", "failed", "check") and e["reasons"]:
        more = len(e["reasons"]) - 1
        return e["reasons"][0] + (f" (and {more} more)" if more else "")
    if out == "review":
        return "Stopped for a look before it goes onto the iPod"
    if out == "failed":
        return "It couldn't be imported"
    if out == "check":
        return "Sent, but the iPod didn't show all of it"
    if out == "cancelled":
        return "Cancelled: nothing was sent"
    if out == "same":
        return "Checked against the iPod, which already matches the folder"
    did = ", ".join(f"{c[k]} {w}" for k, w in COUNTED if c.get(k))
    if out == "renamed":
        return f"Renamed on the iPod from {e['renamed_from']}" + (f": {did}" if did else "")
    if out == "added":
        return f"On the iPod: {_plural(c.get('add', 0), 'song')}" if c.get("add") else "On the iPod"
    return f"Updated on the iPod: {did}" if did else "Updated on the iPod"


def _import_actions(e: imports.Entry) -> list[Action]:
    uid, out = e["uid"], e["outcome"]
    acts: list[Action] = []
    if e.get("attention"):
        if out == "review":
            acts.append({"id": "review", "label": "Review", "primary": True, "uid": uid})
        elif out == "failed" and "genre" in (e.get("asks") or []):
            acts.append({"id": "genre", "label": "Choose a genre", "primary": True, "uid": uid})
        elif out == "failed" and e["folder"]:
            acts.append({"id": "retry", "label": "Try again", "primary": True, "uid": uid})
        acts.append({"id": "dismiss", "label": "Dismiss", "uid": uid})
    return acts


def _import_row(e: imports.Entry, job: jobs.Job | None) -> Row:
    out = e["outcome"]
    group = NEED if e.get("attention") else RUNNING if out in ("waiting", "running") else DONE
    label, tone = IMPORT_LABEL.get(out, (out, ""))
    sub = [e["album_artist"] or ""]
    if e["files"]:
        sub.append(f"{_plural(len(e['files']), 'song')} from {_name(e['folder'])}")
    elif not e["album"]:
        sub.append(e["folder"])
    if e["ipod_name"]:
        sub.append(f"to {e['ipod_name']}")
    acts = _import_actions(e)
    if job is not None and job.state in ("queued", "waiting"):
        acts.append({"id": "cancel", "label": "Cancel", "job": job.id})
    return {
        "id": f"import:{e['uid']}",
        "source": dict(IMPORT),
        "plugin": e.get("plugin") or "",
        "group": group,
        "state": out,
        "label": label,
        "tone": tone,
        "title": e["album"] or _name(e["folder"]) or "Import",
        "sub": " · ".join(x for x in sub if x),
        "line": _import_line(e, job),
        "progress": dict(p) if job is not None and (p := job.progress_view()) else None,
        "cover": f"/api/imports/{e['uid']}/art" if e["folder"] else None,
        "actions": acts,
        "detail": {
            "changes": e["uid"],
            "reasons": e["reasons"],
            "filed": e["filed"],
            "counts": e["counts"],
            **({"match": {**m, "model": albummatch.model_label(m.get("model"))}} if (m := e.get("match")) else {}),
        },
        "links": {"import": e["uid"], "job": e["job"], "folder": e["folder"], "album": e["album"]},
        "when": float(e["finished"] or e["created"] or 0.0),
    }


# ---- the plugins' plans ------------------------------------------------------------------------------------------
def _plan_job(runtime: Runtime, rec: Mapping[str, Any]) -> jobs.Job | None:
    """One of a plan's jobs as this run holds it, or None (an earlier run's)."""
    jid = rec.get("id")
    j = runtime.manager.get_job(jid) if isinstance(jid, int) else None
    return j if j is not None and j.uid == rec.get("uid") else None


def _plan_actions(p: Proposal) -> list[Action]:
    at = {"plugin": p.plugin, "plan": p.id}
    if p.state == "waiting":
        return [
            {"id": "go", "label": "Go", "primary": True, **at},  # type: ignore[typeddict-item]
            {"id": "skip", "label": "Skip", **at},  # type: ignore[typeddict-item]
        ]
    if p.state in ("failed", "stopped"):
        return [{"id": "go", "label": "Go again", **at}]  # type: ignore[typeddict-item]
    if p.state == "skipped":
        return [{"id": "back", "label": "Bring back", **at}]  # type: ignore[typeddict-item]
    return []


def _plan_row(runtime: Runtime, name: str, p: Proposal, art: bool) -> Row:
    label, tone = PLAN_LABEL.get(p.state, (p.state, ""))
    group = NEED if p.state == "waiting" else RUNNING if p.state == "approved" else DONE
    running = next((j for r in p.jobs if (j := _plan_job(runtime, r)) is not None and j.state == "running"), None)
    acts = _plan_actions(p)
    if running is not None and running.kind != "send":  # a plugin's own job can be stopped; a send has its row
        acts.append({"id": "cancel", "label": "Cancel", "job": running.id})
    if p.state == "approved":
        line = _sentence(_last_line(running.log)) if running is not None and running.log else "Under way"
    elif p.state in ("failed", "stopped"):
        line = p.note or label
    elif p.state == "done":
        line = "Done"
    elif p.state == "skipped":
        line = "Skipped: bring it back to go ahead with it"
    else:
        line = p.summary
    return {
        "id": f"plan:{p.plugin}:{p.id}",
        "source": {"id": p.plugin, "name": name},
        "plugin": p.plugin,
        "group": group,
        "state": p.state,
        "label": label,
        "tone": tone,
        "title": p.title,
        "sub": "From a drop" if p.origin == "drop" else "",
        "line": line,
        "progress": dict(pv) if running is not None and (pv := running.progress_view()) else None,
        "cover": f"/api/plugin_art?plugin={p.plugin}&id={p.id}" if art else None,
        "actions": acts,
        "detail": {
            "summary": p.summary,
            "steps": [s.view() for s in p.steps],
            "jobs": [{**r} for r in p.jobs],
            "note": p.note,
            "owner_only": p.owner_only,
        },
        "links": {"plan": {"plugin": p.plugin, "id": p.id}, "job": running.id if running is not None else None},
        "when": float(p.decided or p.created or 0.0),
    }


def _merge(plan: Row, imp: Row) -> Row:
    """A plan that sent one album, and that album's import: one row. While the plan works (its own job converting,
    say) the row is the plan's; once its send is queued, the import's stage, outcome and buttons, under the plan's id
    so the row stays where it was."""
    stage = imp if plan["state"] != "waiting" else plan
    row: Row = {**stage, "id": plan["id"], "plugin": plan["plugin"]}
    if stage is imp and plan["state"] in ("failed", "stopped") and imp["group"] == DONE:
        row = {**plan, "cover": imp["cover"] or plan["cover"]}  # the plan stopped after its send: say why
    row["detail"] = {**imp["detail"], **{k: v for k, v in plan["detail"].items() if k != "reasons"}}
    row["links"] = {**imp["links"], "plan": plan["links"]["plan"]}
    row["cover"] = imp["cover"] or plan["cover"]
    if stage is imp:
        row["actions"] = [a for a in plan["actions"] if a["id"] == "go"] + imp["actions"]
    return row


def _attach(row: Row, plan: Row) -> None:
    """A plan about the folder an import worked on (Explicit content's scan of the songs it flagged) joins that
    import's row: its buttons and its line while it waits or works, and its steps in the row's detail."""
    row["detail"].setdefault("plans", []).append(
        {
            "plugin": plan["plugin"],
            "id": plan["links"]["plan"]["id"],
            "title": plan["title"],
            "state": plan["state"],
            "label": plan["label"],
        }
    )
    if plan["group"] == NEED and row["group"] != NEED:
        row["group"], row["line"] = NEED, f"{plan['source']['name']}: {plan['title']}"
    elif plan["group"] == RUNNING and row["group"] == DONE:
        row["group"], row["line"] = RUNNING, f"{plan['source']['name']}: {plan['line']}"
        row["progress"] = plan["progress"]
    row["actions"] = row["actions"] + [a for a in plan["actions"] if a["id"] in ("go", "skip", "cancel")]
    row["detail"].setdefault("panel", None)


def _note(row: Row, plugin: str, name: str, note: ActivityNote) -> None:
    """What a plugin says about an import, on its row: its panel, and its line when the import itself is settled."""
    if note.panel:
        row["detail"]["panel"] = plugin
    if note.need and row["group"] != NEED:
        row["group"], row["line"] = NEED, note.line or row["line"]
        row["source"] = {"id": plugin, "name": name}
    elif note.busy and row["group"] == DONE:
        row["group"], row["line"] = RUNNING, note.line or row["line"]
        row["source"] = {"id": plugin, "name": name}
    elif note.line and row["group"] == DONE:
        row["line"] = note.line
    if note.need or note.busy:
        row["plugin"] = row["plugin"] or plugin


# ---- jobs nobody else shows --------------------------------------------------------------------------------------
def _job_row(j: jobs.Job, names: Mapping[str, str]) -> Row:
    pid = j.kind.partition(".")[0] if "." in j.kind else ""
    active = j.state in jobs.ACTIVE
    if active:
        label, tone = JOB_LABEL.get(j.state, (j.state, ""))
    elif j.state == "failed":
        label, tone = "Failed", "red"
    elif j.state == "cancelled":
        label, tone = "Cancelled", ""
    else:
        label, tone = {"PASS": ("Done", "green"), "CHECK": ("Check", "amber"), "REVIEW": ("Review", "amber")}.get(
            str(j.verdict), ("Done", "green")
        )
    acts: list[Action] = []
    if j.state in ("queued", "waiting") or (j.state == "running" and "." in j.kind):
        acts.append({"id": "cancel", "label": "Cancel", "job": j.id})
    if j.kind == "preview" and j.state == "done":
        acts.append({"id": "review", "label": "Review", "primary": True, "job": j.id})
    if j.state == "failed":
        line = (j.error or "").split(": ", 1)[-1] if j.error else "It stopped"
    elif j.state == "queued":
        line = "Waiting its turn"
    elif j.state == "waiting":
        line = j.waiting_for or "Waiting for the iPod"
    else:
        line = _sentence(_last_line(j.log)) or label
    folder = j.params.get("folder") if isinstance(j.params, dict) else None
    return {
        "id": f"job:{j.uid}",
        "source": {"id": pid, "name": names.get(pid, pid)} if pid else dict(JOBS_SOURCE),
        "plugin": pid,
        "group": RUNNING if active else DONE,
        "state": j.state,
        "label": label,
        "tone": tone,
        "title": j.title,
        "sub": j.view().get("ipod_name", "") if j.device else "",
        "line": line,
        "progress": dict(pv) if (pv := j.progress_view()) else None,
        "cover": None,
        "actions": acts,
        "detail": {"log": True, "kind": j.kind},
        "links": {"job": j.id, "folder": folder if isinstance(folder, str) else None},
        "when": float(j.finished or j.started or j.created),
    }


# ---- the new albums ----------------------------------------------------------------------------------------------
def _said(text: str) -> str:
    """text as compared for _new_sub: its letters and digits only, in lower case ("Poupi's Incredible Adventures!" is
    what the folder "Komiku - Poupi's Incredible Adventures (2018)" says, after its artist)."""
    return " ".join(re.sub(r"[\W_]+", " ", text.casefold()).split())


def _new_sub(a: Mapping[str, Any]) -> str:
    """A new album's second line: its album artist, and its folder's name unless that only says "<artist> - <album>"
    again, with or without a year or a download's notes after it ("Mira Vale · Mira Vale - Night Train" read twice,
    and "Komiku · Komiku - Poupi's Incredible Adventures (2018)"; 14 Dec 2026). A folder named for something else
    (another artist, or one of the owner's own folders) still shows. An album in a folder of several albums ends with
    "in" and that folder's name."""
    artist, album, name = str(a.get("album_artist") or ""), str(a.get("album") or ""), str(a.get("name") or "")
    shown = name if album and not _said(name).startswith(_said(f"{artist} - {album}")) else ""
    # an album in a folder of several albums names that folder, so two parts or a week of a pack read apart from
    # another folder's album of the same name (14 Dec 2026)
    within = f"in {a['within']}" if a.get("within") else ""
    return " · ".join(x for x in (artist, shown, within) if x)


def _folder_says(a: Mapping[str, Any]) -> str:
    """The line for an album whose folder is named for another artist than its songs' (readycheck.py): "The folder says
    Lana Del Rey; its songs are dArtagnan's", or "" when the folder and the songs agree."""
    folder, songs = str(a.get("folder_artist") or ""), str(a.get("songs_artist") or "")
    return f"The folder says {folder}; its songs are {songs}'s" if folder and songs else ""


def _ready_note(apple: Mapping[str, Any]) -> Row | None:
    """Ready to import's note (state "note": the window shows its line under the group's heading, not as a row): the
    albums still being checked against Apple's catalogue, and those it doesn't know, which a drop imports."""
    checking, left = int(apple.get("checking") or 0), int(apple.get("not_offered") or 0)
    parts = []
    if checking:
        wait = " (Apple Music isn't answering now: asked again in a few minutes)" if apple.get("offline") else ""
        parts.append(f"Checking {_plural(checking, 'album')} against Apple Music{wait}")
    if left:
        verb = "isn't" if left == 1 else "aren't"
        parts.append(
            f"{_plural(left, 'album')} not matched on Apple Music {verb} listed: drop one on Pomona to import it"
        )
    if not parts:
        return None
    return {
        "id": "ready:note",
        "source": dict(NEW),
        "plugin": "",
        "group": READY,
        "state": "note",
        "label": "",
        "tone": "",
        "title": "",
        "sub": "",
        "line": ". ".join(parts) + ".",
        "progress": None,
        "cover": None,
        "actions": [],
        "detail": {"held": _held(apple)} if apple.get("held") else {},
        "links": {},
        "when": 0.0,
    }


def _match(m: Mapping[str, Any] | None, why: object = "", by: object = "") -> dict[str, Any]:
    """What the matching plugin says of a ready album, for its chip and its detail: the plugin (id and name), model (as
    said), confidence and the one-line reason; or, for an album it couldn't decide for, why (14 Dec 2026)."""
    if m:
        return {
            "plugin": str(m.get("plugin") or ""),
            "by": str(m.get("by") or ""),
            "model": albummatch.model_label(m.get("model")),
            "confidence": m.get("confidence"),
            "reason": str(m.get("reason") or ""),
        }
    return {"unable": str(why), "by": str(by)} if why else {}


def _held(apple: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The albums the plugin held back (readycheck.mark's held), each with what it said, for Offer anyway."""
    return [
        {
            "path": h["path"],
            "title": h.get("album") or h.get("name") or "",
            "artist": h.get("album_artist") or "",
            "match": _match(h),
        }
        for h in apple.get("held") or []
    ][:HELD_SHOWN]


def _new_rows(incoming: Mapping[str, Any]) -> list[Row]:
    """The album folders waiting in the incoming folder that the main iPod doesn't have and nothing is sending yet, and
    the zips there not extracted yet: Ready to import. An album a plugin says isn't for the iPod (kept_off: the Archive
    plugin's chart packs, kept there for remixes) is left out, and so is one Apple's catalogue doesn't know as an
    album, or hasn't been asked about yet (readycheck.py; apple None: the catalogue is off and every album is
    offered). A note says how many wait to be checked or aren't offered (14 Dec 2026)."""
    out: list[Row] = []
    dev = str(incoming.get("ipod") or "")
    for a in incoming.get("albums") or []:
        if a.get("on_ipod") or a.get("sending") or a.get("kept_off") or a.get("apple") not in (None, "found"):
            continue
        apple, mine = str(a.get("apple_name") or ""), str(a.get("album") or "")
        known = (
            (f"; on Apple Music as {apple}" if apple.casefold() != mine.casefold() else "; on Apple Music")
            if apple
            else ""
        )
        # a folder named for one act that holds another's songs is still offered, with a line that says so, in amber
        # (14 Dec 2026)
        said = _folder_says(a)
        out.append(
            {
                "id": f"new:{new_key(a['path'])}",
                "source": dict(NEW),
                "plugin": "",
                "group": READY,
                "state": "new",
                "label": "New",
                "tone": "amber" if said else "",
                "title": a.get("album") or a["name"],
                "sub": _new_sub(a),
                "line": f"{_plural(int(a.get('songs') or 0), 'song')} in the incoming folder{known}",
                "progress": None,
                "cover": f"/api/incoming/{new_key(a['path'])}/art",
                # Import: a drop of the folder, so it goes the way a dragged album does (14 Dec 2026)
                "actions": [
                    {"id": "import", "label": "Import", "primary": True, "device": dev},
                    # the owner's correction of the plugin's answer: the album leaves Ready to import (14 Dec 2026)
                    *([Action(id="not_this", label="Not this album")] if a.get("match") else []),
                ],
                "detail": {
                    "album": {
                        k: a.get(k) for k in ("path", "name", "album", "album_artist", "explicit", "explicit_songs")
                    },
                    **({"warn": said} if said else {}),
                    **({"match": _match(a["match"])} if a.get("match") else {}),
                    **(
                        {"match": _match(None, a["match_why"], a.get("match_by"))}
                        if a.get("match_why") and not a.get("match")
                        else {}
                    ),
                },
                "links": {"folder": a["path"]},
                "when": float(a.get("added") or a.get("changed") or 0.0),
            }
        )
    if note := _ready_note(incoming.get("apple") or {}):
        out.append(note)
    for z in incoming.get("zips") or []:
        if z.get("unzipping"):
            continue
        many = f" in {z['albums']} albums" if int(z.get("albums") or 0) > 1 else ""
        out.append(
            {
                "id": f"zip:{new_key(z['path'])}",
                "source": dict(NEW),
                "plugin": "",
                "group": READY,
                "state": "zip",
                "label": "Zip",
                "tone": "",
                "title": z["name"],
                "sub": "",
                "line": f"{_plural(int(z.get('songs') or 0), 'song')}{many}, not extracted yet",
                "progress": None,
                "cover": None,
                "actions": [{"id": "unzip", "label": "Extract and import", "primary": True, "device": dev}],
                "detail": {},
                "links": {"zip": z["path"]},
                "when": float(z.get("added") or 0.0),
            }
        )
    return out


# ---- all of them -------------------------------------------------------------------------------------------------
def _plans(runtime: Runtime) -> list[tuple[str, Proposal, bool]]:
    """(the plugin's name, a plan, whether its plugin draws pictures) of each plugin switched on: every plan waiting
    for Go or under way, and the newest PLANS_SHOWN of the rest."""
    from .plugins import registry
    from .plugins.runtime import _has_art

    out = []
    for p, _c in registry.enabled():
        runtime.refresh(p.id)
        art = _has_art(p.id)
        items = list(reversed(runtime.store(p.id).all()))
        shown = 0
        for x in items:
            if x.state in ("waiting", "approved") or shown < PLANS_SHOWN:
                out.append((p.name, x, art))
                shown += x.state not in ("waiting", "approved")
    return out


def _sends(plan: Proposal) -> list[str]:
    return [str(r.get("uid")) for r in plan.jobs if r.get("kind") == "send"]


def _place_plans(runtime: Runtime, by_uid: dict[str, Row], out: list[Row]) -> set[str]:
    """Each plan into Activity: merged with the import its one send made, attached to the import of the folder it is
    about, or a row of its own (in out). The uids of every plan's jobs, whose own rows these are."""
    owned: set[str] = set()
    attachable: list[tuple[Proposal, Row]] = []
    for name, p, art in _plans(runtime):
        row = _plan_row(runtime, name, p, art)
        owned.update(str(r.get("uid")) for r in p.jobs)
        sends = _sends(p)
        if len(sends) == 1 and sends[0] in by_uid:  # one album through its stages: one row
            by_uid[sends[0]] = _merge(row, by_uid[sends[0]])
            continue
        for uid in sends:  # a plan that sent several: each import's row says which plan it came from
            if uid in by_uid:
                by_uid[uid]["plugin"] = by_uid[uid]["plugin"] or p.plugin
                by_uid[uid]["links"]["plan"] = row["links"]["plan"]
        if not sends and p.state != "skipped" and isinstance(p.params.get("folder"), str):
            attachable.append((p, row))
        else:
            out.append(row)
    newest: dict[str, Row] = {}  # an album folder's newest import, for the plans about that folder
    for row in by_uid.values():
        k = _key(row["links"].get("folder"))
        if k and (k not in newest or row["when"] > newest[k]["when"]):
            newest[k] = row
    for p, prow in attachable:
        imp = newest.get(_key(p.params.get("folder")))
        if imp is not None and imp["links"].get("import") and imp["when"] <= (p.created or 0.0) + 1.0:
            _attach(imp, prow)
        else:
            out.append(prow)
    return owned


def rows(
    manager: jobs.Manager, runtime: Runtime, incoming: Mapping[str, Any] | None = None, notes_age: float = 2.0
) -> list[Row]:
    """Every row, need first, then running, ready and done; each group newest first (see the module's docstring).
    incoming: the New list (App.incoming), None to leave the new albums out. notes_age: how old the plugins' notes
    may be (Runtime.notes)."""
    live = {j.uid: j for j in manager.list_jobs()}
    by_uid = {e["uid"]: _import_row(e, live.get(e["uid"])) for e in imports.entries(manager)}
    out: list[Row] = []
    owned = set(by_uid) | _place_plans(runtime, by_uid, out)
    names = _names()
    for pid, note in runtime.notes(notes_age):
        row = next((r for r in by_uid.values() if r["links"].get("import") == note.uid), None)
        if row is not None:
            _note(row, pid, names.get(pid, pid), note)
    out.extend(by_uid.values())
    others = 0
    for j in reversed(manager.list_jobs()):
        if j.kind == "send" or j.uid in owned:
            continue
        if j.state in jobs.ACTIVE or others < JOBS_SHOWN:
            out.append(_job_row(j, names))
            others += j.state not in jobs.ACTIVE
    if incoming is not None:
        out.extend(_new_rows(incoming))
    rank = {g: i for i, g in enumerate(GROUPS)}
    running_first = {"running": 0, "waiting": 1, "queued": 2}
    return sorted(
        out,
        key=lambda r: (
            rank[r["group"]],
            running_first.get(r["state"], 1) if r["group"] == RUNNING else 0,
            -(r["when"] or 0.0),
        ),
    )


def _names() -> dict[str, str]:
    from .plugins import registry

    return {p.id: p.name for p in registry.REGISTRY.plugins()}


def counts(all_rows: Iterable[Row]) -> dict[str, int]:
    """{"need", "running"}: how many rows need the owner, and how many are under way."""
    need = running = 0
    for r in all_rows:
        need += r["group"] == NEED
        running += r["group"] == RUNNING
    return {"need": need, "running": running}


def summary(manager: jobs.Manager, runtime: Runtime) -> dict[str, int]:
    """Activity's badge, for the window's status poll: counted from the same rows Activity shows (but the new albums,
    which never need the owner), with the plugins' notes as the watcher's look last asked for them
    (the first poll of a run may ask them itself)."""
    return counts(rows(manager, runtime, None, notes_age=60.0))
