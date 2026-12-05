"""Tag cleanup's routes, at /api/plugin/tags/...: the list for its Cleanup tab, a title picked (a tags.fix job) and
Keep as is. A request names a song by its import's uid and its track number only; its path comes from the import's
report and the folder (found.song)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ..base import Route
from . import found
from .fix import busy, check_title

if TYPE_CHECKING:
    from ...core.models import JSONObject
    from ..runtime import Host

UID = re.compile(r"\d{8}_\d{6}_[0-9a-f]{6}")


def _song_of(body: dict[str, Any]) -> tuple[str, int]:
    uid, n = body.get("uid"), body.get("n")
    if not isinstance(uid, str) or not UID.fullmatch(uid) or not isinstance(n, int) or isinstance(n, bool):
        raise ValueError("name the song by its import (uid) and its track number (n)")
    return uid, n


def listing(host: Host, body: dict[str, Any]) -> JSONObject:
    """The albums with titles to pick (found.albums)."""
    return {"albums": found.albums()}


def fix(host: Host, body: dict[str, Any]) -> JSONObject:
    """The owner picked (or typed) a song's title: a tags.fix job writes it."""
    uid, n = _song_of(body)
    title = check_title(body.get("title"))
    got = found.song(uid, n)
    if got is None:
        raise ValueError("that song no longer waits for a title")
    if busy(host.runtime.manager, got[0]["folder"]):
        raise ValueError("an import of this album is under way; try again once it has finished")
    view = host.queue("fix", {"uid": uid, "n": n, "title": title}, f"Fix the title of {got[1]['title']}")
    return dict(view)


def keep(host: Host, body: dict[str, Any]) -> JSONObject:
    """Keep as is: the song's title, as it is now, is not listed again."""
    uid, n = _song_of(body)
    got = found.song(uid, n)
    if got is None:
        raise ValueError("that song no longer waits for a title")
    found.keep(got[0]["folder"], n, got[1]["title"])
    return {"ok": True}


ROUTES = (
    Route("list", "GET", listing),
    Route("fix", "POST", fix),
    Route("keep", "POST", keep),
)
