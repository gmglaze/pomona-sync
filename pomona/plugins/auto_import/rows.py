"""Ready to import's rows in Activity, from the incoming folder's list (the activity_rows hook): each new album, each
zip waiting, and a note saying how many albums are still being checked against Apple's catalogue or aren't offered.

An album is offered only when Apple's catalogue knows it as an album (readycheck.py; apple None: the catalogue is off
and every album is offered), the main iPod doesn't have it, nothing is sending it, and no plugin says it isn't for the
iPod (kept_off: the Archive plugin's chart packs, kept there for remixes). A folder named for one act that holds
another's songs is still offered, with a line that says so. What the window draws on these rows (the E chip, the
Matched by chip, Offer anyway, the Actions menu) is ui/ready.js."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ...core import albummatch

if TYPE_CHECKING:
    from ...activity import Action, Row

NEW = {"id": "new", "name": "New"}
READY = "ready"  # Activity's group for what a plugin offers to start
HELD_SHOWN = 100  # the albums a matching plugin held back that Ready to import lists with Offer anyway


def _key(folder: object) -> str:
    return os.path.normcase(os.path.normpath(str(folder))) if folder else ""


def new_key(path: object) -> str:
    """A new album's or zip's key in Activity: made from its path, so its cover's address
    (/api/plugin/auto_import/art/<key>) names no path, and the plugin finds the folder by the key in its own listing."""
    return hashlib.sha256(_key(path).encode("utf-8")).hexdigest()[:16]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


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
    if folder and songs:
        return f"The folder says {folder}; its songs are {songs}'s"
    if a.get("named_otherwise"):  # the same act, another album (15 Dec 2026)
        return f"The folder is named for another album; its songs are {a.get('apple_name') or 'another album'}"
    return ""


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
        # Import: a drop of the folder, so it goes the way a dragged album does (14 Dec 2026); the owner's correction of
        # the plugin's answer takes the album out of Ready to import
        actions: list[Action] = [{"id": "import", "label": "Import", "primary": True, "device": dev}]
        if a.get("match"):
            actions.append({"id": "not_this", "label": "Not this album"})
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
                "cover": f"/api/plugin/auto_import/art/{new_key(a['path'])}",
                "actions": actions,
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
