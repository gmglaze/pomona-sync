"""Concerns: what about an import needs the owner before it is sent. An import (a drop or Import with "Import without
review" on, or a send with params "auto": true) goes straight onto the iPod unless this says otherwise.

Pure functions of what the preparation and the plan found; nothing here reads a file or the iPod.

A concern is any of these, each with a short reason the window shows:
  failed             the preparation or the plan stopped (the cleaner could not settle the album: no one album name
                     or album artist, no genre, a song without a track number; a selection of an album split on the
                     iPod; a folder or song no longer there)
  not_ready          a preview that did not finish with READY
  explicit, lyrics   a song this import adds or replaces is flagged for the explicit detector by Apple's catalogue
                     or the lyrics screen (albumcheck's flags). A flagged song the iPod already has, unchanged or only
                     retagged, is not one: nothing about its audio changes, and it was already there to look at
  flag               any other flag albumcheck raises
  split              the album is split into several albums on the iPod and needs a rebuild
  duplicate_numbers  two songs of the folder share a track number (the send's own check would then fail)
  check              (after a send) the read-back did not show what was sent

Not concerns: songs replaced (their plays and date added are kept), songs removed, tag fixes, EXPLICIT added by the
cleaner, a cover fetched, notes (Apple's album has more songs, another year), a selection's other songs."""

import collections
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..core.models import AlbumPlan, Concern

# albumcheck's flags, as it words them: (code, what the flag says after the song, the short reason shown)
_FLAGS = (
    (
        "explicit",
        ": explicit in Apple's original; Apple also sells a clean version",
        "may be explicit: Apple sells an explicit and a clean version",
    ),
    ("explicit", ": explicit in Apple's original; download batch", "may be explicit: Apple's original is"),
    ("explicit", ": explicit in Apple's original", "may be explicit: Apple's original is"),
    ("lyrics", ": published lyrics have ", "may be explicit: its published lyrics have strong words"),
)
SENT = ("add", "replace")  # the actions that put new audio on the iPod
EXPLICIT_CODES = ("explicit", "lyrics")  # the flags that send a song to the explicit-content pipeline

# What a preparation or plan that stopped says (the cleaner's ValueError, a SyncError), and the reason shown for it
_ERRORS = (
    (re.compile(r"album artist not identical or missing"), "The songs don't share one album artist"),
    (
        re.compile(r"album not identical or missing"),
        "The songs don't share one album name: is this more than one album?",
    ),
    (
        re.compile(r"genre missing on every track"),
        "No song has a genre, and neither your library nor Apple has one for this artist: choose one",
    ),
    (re.compile(r"([^;:]+\.mp3): no track number", re.I), "{0} has no track number"),
    (
        re.compile(r"split into several albums on the iPod"),
        "This album is split on the iPod: import the whole album folder to rebuild it as one",
    ),
    (re.compile(r"^not a folder"), "The folder isn't there any more"),
    (re.compile(r"^not found in "), "Some of the songs aren't in the folder any more"),
)
_ASKS = {"genre missing on every track": "genre"}  # what the owner can give to settle a stopped import
_ERROR_CLASS = re.compile(r"^[A-Z][A-Za-z]*(Error|Exception): ")
MAX_REASON = 240


def _song(head: str) -> int | None:
    """The track number at the start of a flag ("03 Song Title"), or None ("--" for a song without one)."""
    m = re.match(r"(\d+) ", head)
    return int(m.group(1)) if m else None


def flag_concern(flag: str) -> Concern:
    """One of albumcheck's flags as a concern, with a short reason ("03 Loud Song: may be explicit: ...")."""
    for code, marker, short in _FLAGS:
        if marker in flag:
            head = flag.split(marker, 1)[0]
            c: Concern = {"code": code, "reason": f"{head}: {short}"}
            break
    else:
        head = flag.split(":", 1)[0]
        c = {"code": "flag", "reason": flag[:MAX_REASON]}
    n = _song(head)
    if n is not None:
        c["song"] = n
    return c


def flagged_songs(checks: Mapping[str, Any] | None) -> set[int]:
    """The track numbers of the songs albumcheck flagged as maybe explicit (Apple's catalogue or the lyrics screen),
    whatever a send does with them: the songs filing waits for while the explicit scan is on (Auto-import's filing)."""
    out: set[int] = set()
    for flag in (checks or {}).get("flags") or []:
        c = flag_concern(str(flag))
        if c["code"] in EXPLICIT_CODES and "song" in c:
            out.add(c["song"])
    return out


def concerns(
    plan: AlbumPlan | Mapping[str, Any] | None, checks: Mapping[str, Any] | None, partial: bool = False
) -> list[Concern]:
    """What needs the owner about an album prepared and planned (jobs.album.Prepared and plan_against, or a preview's
    result): the checks' flags for the songs it sends, an album split on the iPod, two songs with one number. An
    empty list: the import can go straight onto the iPod. partial: a selection of some songs (never a rebuild)."""
    out: list[Concern] = []
    actions: Sequence[Mapping[str, Any]] = (plan or {}).get("actions") or []
    sent = {a.get("n") for a in actions if a.get("action") in SENT}
    for flag in (checks or {}).get("flags") or []:
        c = flag_concern(str(flag))
        if plan is not None and "song" in c and c["song"] not in sent:
            continue  # on the iPod already, and its audio stays: nothing new to decide
        out.append(c)
    if plan is not None and plan.get("mode") == "update" and plan.get("split_on_ipod") and not partial:
        out.append(
            {
                "code": "split",
                "reason": "This album is split into several albums on the iPod: sending rebuilds it as one",
            }
        )
    numbers = collections.Counter(int(a["n"]) for a in actions if a.get("path") and a.get("n") is not None)
    for n, count in sorted(numbers.items()):
        if count > 1:
            out.append(
                {
                    "code": "duplicate_numbers",
                    "reason": f"{count} songs are numbered {n:02d}: fix the track numbers in the folder",
                    "song": n,
                }
            )
    return out


def from_error(error: str | None) -> list[Concern]:
    """A preparation or plan that stopped, as concerns: one per problem the cleaner named, else the error itself."""
    msg = _ERROR_CLASS.sub("", (error or "").strip()) or "It stopped without saying why"
    out: list[Concern] = []
    for pattern, reason in _ERRORS:
        m = pattern.search(msg)
        if m:
            c: Concern = {"code": "failed", "reason": reason.format(*m.groups())}
            if ask := _ASKS.get(pattern.pattern):
                c["ask"] = ask
            out.append(c)
    return out or [{"code": "failed", "reason": msg[:MAX_REASON]}]


def of_job(view: Mapping[str, Any]) -> list[Concern]:
    """What needs the owner about a preview or send job, from its view or its report: a failure, a preview that is
    not READY, an import stopped for review, a send whose read-back did not match. Empty for one that went well (or
    is still to finish, for a send)."""
    state, verdict, result = view.get("state"), view.get("verdict"), view.get("result") or {}
    if state == "failed":
        return from_error(view.get("error"))
    if view.get("kind") == "preview":
        if state != "done" or verdict != "READY":
            return [{"code": "not_ready", "reason": "The check did not finish"}]
        return concerns(result.get("plan"), result.get("checks"), partial=bool(result.get("files")))
    if verdict == "REVIEW":
        return list(result.get("concerns") or [])
    if verdict == "CHECK":
        problems = "; ".join(str(p) for p in (result.get("problems") or [])[:3])
        return [
            {"code": "check", "reason": "The iPod didn't show what was sent" + (f": {problems}" if problems else "")}
        ]
    return []
