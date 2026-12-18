"""Album matching: which Apple Music album an album folder is, when the rules alone might miss it or pick the wrong one
(14 Dec 2026).

The rules (catalog.lookup_album: the album's name, its artist and its songs) answer for every import and for Ready to
import. A plugin switched on that matches albums (Plugin.match_album: AI album matching) may decide instead, and is
asked with the rules' answer in hand. This module is the one place that turns the two answers into what the album is
(decide), so an import and Ready to import can never disagree; the engine never imports a plugin (jobs/album.matcher
hands albumcheck a callable, as it does for the policy and the contributors).

  signature(folder)  the folder's identity (newest song's time, song count, album tags): an answer kept for a folder is
                     good for as long as it stays the same
  MatchAsk           what a matching plugin is asked about one album folder
  MatchAnswer        what it answers: decided or not (and whether an undecided one will stay
                     so until the owner acts), the verdict, the Apple album, the reason, the model, the owner's own
                     correction of it
  Matched, decide    the album as the rules' answer and the plugin's make it: the rules' own, an Apple album by its id,
                     or not on Apple
  ask_for, resolve   the question made from what the rules read of a folder, asked and decided
  note, describe     what the import's log, report, review sheet and history say of who matched the album
  corrected, listen  the owner's correction of an answer, told to whoever keeps one (Ready to import)

Decided 14 Dec 2026 (owner): the hook kicks in when an album is imported, from any way to import; the rules' answer
stands whenever the plugin can't decide (no key, no agreement, a limit reached, no network, an unreadable answer) and
the log says why."""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import albumfolder

if TYPE_CHECKING:
    from .albumask import AlbumAsk
    from .models import LocalTrack

log = logging.getLogger(__name__)

RULES, ALBUM, NONE = "rules", "album", "none"  # what an album is (Matched.kind)
NOT_THIS, OFFER = "not_this", "offer"  # the owner's two corrections of an answer (MatchAnswer.owner)
MISMATCH = "mismatch"  # the verdict for a folder named for another album than its songs (MatchAnswer.verdict)


@dataclass(frozen=True)
class MatchAsk:
    """(Pomona's own plugins only) What a matching plugin is asked about one album folder (Plugin.match_album): the
    folder and what it holds, what the rules said, and where Apple's catalogue is asked. album and artist are what the
    rules asked Apple about (the tags, else the folder's name); both are "" for a folder that says neither.
    tracks: each song as {"n", "disc", "title", "artist", "duration"}. rules: the rules' answer ({"state": "found" or
    "not_found", "name", "why"}), and rules_id the album it matched (None for none). signature identifies the folder as
    it is now (signature()), so an answer kept for it is never asked for twice."""

    folder: Path
    album: str
    artist: str
    tracks: tuple[Mapping[str, object], ...]
    rules: Mapping[str, object]
    rules_id: int | None
    signature: tuple[object, ...]
    country: str
    cache_dir: Path


@dataclass(frozen=True)
class MatchAnswer:
    """(Pomona's own plugins only) A matching plugin's answer (Plugin.match_album). decided False: it couldn't answer
    (no key, no agreement, a limit reached, no network, an unreadable answer) and why says so, so the rules' answer
    stands. Decided: verdict ("same", "edition", "not_on_apple" or "mismatch"), the Apple album it names (album_id,
    album_name; for "edition" the album Apple has only in that edition) with how many of its songs Apple marks explicit
    and whether it is an explicit edition, the one-line reason, the model that decided and its confidence (0 to 100).
    owner: "" or the owner's own correction of it (NOT_THIS, OFFER). plugin and by: the plugin's id and name, which
    the registry fills in. lasting (18 Dec 2026): undecided for a reason asking again won't change until the owner acts
    or the month turns (no agreement to what is sent, no key, the monthly spending limit reached); Ready to import
    asks about one album, not all of them, while that is so. decide ignores it."""

    decided: bool
    why: str = ""
    verdict: str = ""
    album_id: int | None = None
    album_name: str = ""
    explicit_songs: int = 0
    explicit_edition: bool = False
    reason: str = ""
    model: str = ""
    confidence: int | None = None
    owner: str = ""
    plugin: str = ""
    by: str = ""
    lasting: bool = False


Matcher = Callable[[MatchAsk], "MatchAnswer | None"]  # what jobs/album.matcher hands the engine


@dataclass(frozen=True)
class Matched:
    """What an album is, as decide() settles it. kind RULES: the rules' answer stands (nobody matched it, the plugin
    couldn't decide, or the owner offered the rules' own match anyway); ALBUM: the Apple album album_id; NONE: not an
    album Apple sells, why says so. answer is the plugin's, when it gave one. offered: the owner said "offer anyway"."""

    kind: str
    album_id: int | None = None
    answer: MatchAnswer | None = None
    why: str = ""
    offered: bool = False


def decide(rules_found: bool, rules_id: int | None, answer: MatchAnswer | None) -> Matched:
    """The album given whether the rules found it (and which Apple album) and the plugin's answer (None: none asked).
    The plugin decided "same" with an album: that album. A "mismatch" (the folder is named for another album than its
    songs) that names the album the songs are: that album, so the import corrects the folder's album to what it really
    is (owner, 15 Dec 2026: "albums should be corrected to what they really are if you can detect that"). Anything else
    it decided (not on Apple, a mismatch naming no album, an edition Apple has only in a short form): not on Apple, as
    when the rules find none, and never the rules' album. One that couldn't decide leaves the rules' answer. The owner's
    correction wins: "not this album" is not on Apple, and "offer anyway" offers the album the plugin named or, for a
    held back album the rules found, their own match."""
    if answer is None:
        return Matched(RULES, rules_id)
    if not answer.decided:
        return Matched(RULES, rules_id, answer, why=answer.why)
    if answer.owner == NOT_THIS:
        return Matched(NONE, None, answer, "you said it isn't this album")
    same = answer.verdict in ("same", MISMATCH) and answer.album_id is not None
    if answer.owner == OFFER:
        if same:
            return Matched(ALBUM, answer.album_id, answer, offered=True)
        if rules_found:  # held back by the plugin: the rules' own match
            return Matched(RULES, rules_id, answer, offered=True)
        if answer.album_id is not None:  # the edition the plugin pointed at
            return Matched(ALBUM, answer.album_id, answer, offered=True)
        return Matched(RULES, None, answer, offered=True)
    if same:
        return Matched(ALBUM, answer.album_id, answer)
    return Matched(NONE, None, answer, answer.reason or "the matching plugin says it isn't an album Apple sells")


def signature(folder: Path) -> list[object] | None:
    """The folder's signature as the album folder listing makes it (albumfolders.Album: the newest song's time, the
    songs' count, the first song's album and album artist), or None for a folder that is no album now."""
    songs = albumfolder.songs(folder)
    if not songs:
        return None
    try:
        newest = max(s.path.stat().st_mtime for s in songs)
    except OSError:
        return None
    album, artist = first_tags(str(songs[0].path))
    return [newest, len(songs), album, artist]


def first_tags(path: str) -> tuple[str, str]:
    """(album, album artist) from a song's ID3 tag (artist when there is no album artist)."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        t = ID3(path)
    except ID3NoHeaderError, OSError, ValueError:
        return "", ""

    def txt(k: str) -> str:
        f = t.get(k)
        return str(f.text[0]).strip() if f is not None and f.text else ""

    return txt("TALB"), txt("TPE2") or txt("TPE1")


def ask_for(
    folder: Path,
    local: Sequence[LocalTrack],
    ask: AlbumAsk,
    rules: Mapping[str, object],
    rules_id: int | None,
    country: str,
    cache_dir: Path,
) -> MatchAsk:
    """The question for one album folder: its songs, what the rules asked Apple (ask: albumask.build's) and answered."""
    tracks = tuple(
        {
            "n": t["n"],
            "disc": t.get("disc") or t.get("tag_disc") or 0,
            "title": t["title"],
            "artist": t["artist"],
            "duration": t["duration"],
        }
        for t in local
    )
    return MatchAsk(
        folder,
        ask["album"],
        ask["artist"],
        tracks,
        dict(rules),
        rules_id,
        tuple(signature(folder) or ()),
        country,
        cache_dir,
    )


def resolve(matcher: Matcher, ask: MatchAsk) -> Matched:
    """Asks the plugin about an album and decides what it is (decide), for the import's catalogue step and for Ready to
    import alike. ask.rules says whether the rules found it."""
    return decide(ask.rules.get("state") == "found", ask.rules_id, matcher(ask))


def model_label(model: object) -> str:
    """A model's id as the window says it: "claude-haiku-5-5" -> "Haiku 5.5"."""
    m = re.fullmatch(r"(?:claude-)?([a-z]+)-(\d+)-(\d+)", str(model or ""))
    return f"{m.group(1).title()} {m.group(2)}.{m.group(3)}" if m else str(model or "").removeprefix("claude-")


def note(m: Matched, ask: MatchAsk) -> dict[str, Any]:
    """What the import's report, the review sheet and Import history keep of who matched the album: the plugin (id and
    name), whether it decided and how (model, confidence, reason, verdict), what the album became (outcome RULES, ALBUM
    or NONE, and the Apple album's id and name), what the rules had said, the folder and its signature (for the owner's
    "Not this album" later, when the folder has moved) and the line (describe)."""
    a = m.answer
    out: dict[str, Any] = {
        "plugin": a.plugin if a else "",
        "by": a.by if a else "",
        "decided": bool(a and a.decided),
        "outcome": m.kind,
        "rules": {"found": ask.rules.get("state") == "found", "name": str(ask.rules.get("name") or "")},
        "folder": str(ask.folder),
        "signature": list(ask.signature),
        "owner": a.owner if a else "",
    }
    if a is not None and a.decided:
        out.update(
            {
                "verdict": a.verdict,
                "album_id": m.album_id,
                "album": a.album_name if m.kind == ALBUM else "",
                "model": a.model,
                "confidence": a.confidence,
                "reason": a.reason,
                "differs": _differs(m, ask),
            }
        )
    else:
        out["why"] = m.why
    out["line"] = describe(out)
    return out


def _differs(m: Matched, ask: MatchAsk) -> bool:
    """Whether the album the plugin decided is not the one the rules had (or the rules had none)."""
    if m.kind == ALBUM:
        return m.album_id != ask.rules_id
    return m.kind == NONE and ask.rules.get("state") == "found"


def describe(n: Mapping[str, Any]) -> str:
    """One sentence for a match note (note()): who decided, how sure, what the album is, and what the rules had said
    when it differs."""
    by = n.get("by") or "A matching plugin"
    if not n.get("decided"):
        return f"{by} couldn't decide ({n.get('why') or 'no reason given'}): the rules' answer stands"
    how = f"{model_label(n.get('model'))}" + (f", {n['confidence']} sure" if n.get("confidence") is not None else "")
    rules = n.get("rules") or {}
    had = (
        f"the rules had found {rules.get('name') or 'another album'}"
        if rules.get("found")
        else "the rules had found none"
    )
    if n.get("owner") == NOT_THIS:
        return f"You said it isn't this album ({by}, {how}): not on Apple Music; {had}"
    if n.get("outcome") == NONE:
        return f"{by} ({how}) says it isn't an album Apple Music sells: {n.get('reason') or 'no reason given'}; {had}"
    if n.get("outcome") == ALBUM and n.get("verdict") == MISMATCH:
        said = (
            f"{by} ({how}) says the folder is named for another album; its songs are {n.get('album') or 'that album'}"
            f", so it is imported as that: {n.get('reason') or 'no reason given'}"
        )
        return f"{said}; {had}" if n.get("differs") else said
    if n.get("outcome") == ALBUM:
        said = f"{by} ({how}) says it is {n.get('album') or 'that album'}: {n.get('reason') or 'no reason given'}"
        return f"{said}; {had}" if n.get("differs") else said
    return f"{by} ({how}): the rules' album stands (you offered it anyway)"


# ---- the owner's correction of an answer ----
_listeners: list[Callable[[Path, str], object]] = []
_lock = threading.Lock()


def listen(callback: Callable[[Path, str], object]) -> None:
    """Whoever keeps an answer for a folder (Ready to import) asks to hear of the owner's corrections of it."""
    with _lock:
        _listeners.append(callback)


def corrected(folder: Path, action: str) -> None:
    """The owner corrected the plugin's answer for a folder (NOT_THIS or OFFER): told to every listener. One that
    raises is logged; the correction stands in the plugin's own record."""
    with _lock:
        listeners = list(_listeners)
    for fn in listeners:
        try:
            fn(folder, action)
        except Exception:  # broad on purpose: a listener's mistake never undoes the owner's correction
            log.exception("a listener of the correction for %s failed", os.path.basename(str(folder)))
