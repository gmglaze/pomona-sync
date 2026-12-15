"""Ready to import offers only real albums (the owner, 14 Dec 2026: "to be offered it needs to be a real matched
album"): each album folder waiting in the incoming folder is looked up in Apple's catalogue the way an import looks its
album up (catalog.lookup_album: the album by its artist and name, then its songs matched by title, length and number),
in the background, one album at a time, the newest first. An album Apple doesn't know (a remix pack, a bootleg, a
compilation of one's own) isn't offered; it is imported by dropping it on Pomona.

With the catalogue switched off (rules.json catalog.enabled) nothing can be checked, and every album is offered, as
before. While Apple can't be asked (no network), the albums it hasn't answered for wait and are asked about again
after RETRY seconds; an import running meanwhile goes first (the check waits while busy() says so), since both share
Apple's request spacing.

Whether an album is explicit (the "E" on its row, so the owner knows whether Explicit cleanup is worth opening): a
CLEAN or EXPLICIT marker in the folder's name, the album's name or a song's title decides it, as the owner marks his
files (EXPLICIT at the end of a title; "(Clean)" on an album); else Apple's match: the songs explicit in the
original, or an explicit edition (owner, 14 Dec 2026; Apple's clean edition says nothing about the copy). The import
still checks each song as before (the Explicit content plugin); this only says what to expect.

The answers are kept in <data>/ready_check.json by folder, with the folder's signature (its newest song's time, its
song count and its album tags): a folder that changes (retagged, a song added) is looked up again, and so is one
looked up by an older Pomona (VERSION), from the catalogue's own cache.

The Album judge plugin (14 Dec 2026): with it on, every album is also asked of the judge (registry.judge_album), whose
answer decides the album's state: "same" with an Apple album is FOUND with that album, anything else NOT_FOUND with the
judge's reason. The answer then keeps the rules' own answer alongside (rules), the judge's (judge) and the album's id;
an album the judge couldn't answer for keeps the rules' answer, with why in judge. The owner's two corrections ("Not
this album", "Offer anyway") are made on the kept answer at once (apply_correction)."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypedDict

from . import config
from .core import fsutil

log = logging.getLogger(__name__)

FOUND, NOT_FOUND, NO_TAGS, CHECKING, UNAVAILABLE = "found", "not_found", "no_tags", "checking", "unavailable"
RETRY = 600.0  # seconds before an album Apple couldn't be asked about is asked about again
# what an answer holds: 2 added whether the album is explicit, 3 read Apple's clean editions right, 4 (14 Dec 2026)
# read untagged, many-artist and classical albums and folders that name another act (which the answer now says), 5 (14
# Dec 2026) the Album judge's answer beside the rules' (judged, rules, judge, album_id)
VERSION = 5
EXPLICIT, CLEAN = "explicit", "clean"
# a marker: "(Clean)", "[Explicit Version]" in any case, or the owner's CLEAN / EXPLICIT in capitals ("Clean Bandit"
# isn't one)
_BRACKETED = re.compile(r"[\(\[]\s*(clean|explicit)(?:\s+(?:version|edition))?\s*[\)\]]", re.I)
_CAPITALS = re.compile(r"\b(CLEAN|EXPLICIT)\b")
BUSY_WAIT = 5.0  # seconds between looks at whether an import still runs


class Answer(TypedDict, total=False):
    """What Apple said about one album folder: state (FOUND, NOT_FOUND, NO_TAGS or UNAVAILABLE), the album's name on
    Apple when found, why when not."""

    state: str
    name: str
    why: str
    explicit: str  # EXPLICIT, CLEAN or "" (not explicit, or not known)
    explicit_songs: int  # how many songs Apple marks explicit
    explicit_by: str  # what said so: "name", "titles" or "apple"
    found_by: str  # how Apple's album was found (catalog.lookup_album's found_by)
    folder_artist: str  # the artist the folder's name starts with, when it is neither the album artist nor most songs'
    songs_artist: str  # ... and the artist the songs have (set with folder_artist)
    judged: bool  # the Album judge was on when it was asked: kept answers made without it are asked again
    rules: dict[str, Any]  # the rules' own answer, when the judge's decides
    judge: dict[
        str, Any
    ]  # the judge's answer (decided, verdict, id, name, reason, model, confidence, owner), or why not
    album_id: int  # the Apple album offered, when the judge chose it


def catalog_on() -> bool:
    """Whether Apple's catalogue may be asked (rules.json catalog.enabled, on unless switched off)."""
    cr = config.rules().get("catalog")
    return not isinstance(cr, Mapping) or cr.get("enabled", True) is not False


class _Seen(TypedDict):
    """What the rules read of a folder, for the judge: the songs, the tags, and what Apple was asked about."""

    local: list[Any]
    album: str  # the album tag
    artist: str  # the album artist tag (artist when none)
    ask: Any  # albumask.AlbumAsk or None
    rules_id: int | None


def look_up(folder: Path) -> Answer:
    """Apple's answer for one album folder, as an import would get it (albumask.build: the songs numbered straight
    through where the numbers start again, an untagged album read from its folder's name, the performers a classical
    folder names). An album that has no album and no artist in its tags nor in its folder's name can't be looked up,
    and isn't a real album yet (NO_TAGS). A folder named for one artist that holds another's songs says so.

    With the Album judge on, the judge is asked too (14 Dec 2026) and its answer decides (_judged); Apple being
    unreachable for the rules leaves the album waiting as before."""
    from .plugins import registry

    judging = registry.judging()
    ans, seen = _by_rules(folder)
    if judging and seen is not None and ans["state"] != UNAVAILABLE:
        ans = _judged(folder, ans, seen)
    if judging:
        ans["judged"] = True
    return ans


def _by_rules(folder: Path) -> tuple[Answer, _Seen | None]:
    """The rules' answer (catalog.lookup_album over what albumask.build asks), and what was read to get it (None when
    the songs couldn't be read)."""
    from . import incoming
    from .core import albumask, albumcheck, catalog

    try:
        local = albumcheck.local_tracks(folder)
    except OSError as e:
        return {"state": UNAVAILABLE, "why": f"its songs couldn't be read ({e})"}, None
    songs = incoming.songs_in(folder)
    album, artist = incoming.first_tags(songs[0].path) if songs else ("", "")
    ask = albumask.build(folder.name, album, artist, local)
    seen: _Seen = {"local": local, "album": album, "artist": artist, "ask": ask, "rules_id": None}
    if ask is None:
        return {"state": NO_TAGS, "why": "no album name or artist in its tags or its folder's name"}, seen
    cr = config.rules().get("catalog")
    country = str(cr.get("country") or "us") if isinstance(cr, Mapping) else "us"
    more = {"hints": ask["hints"]} if ask["hints"] else {}  # said only when there are some
    cat = catalog.lookup_album(ask["artist"], ask["album"], ask["queries"], config.CACHE, country, **more)
    if cat["ok"] and "collection" in cat:
        said = [bool(t.get("explicit_original")) for t in (cat.get("tracks") or {}).values()]
        explicit_edition = "editions" in cat and cat["editions"]["explicit"]
        found: Answer = {
            "state": FOUND,
            "name": str(cat["collection"].get("name") or ""),
            **explicitness(folder.name, ask["album"], [t["title"] for t in local], said, explicit_edition),
        }
        seen["rules_id"] = cat["collection"].get("id")
        if cat.get("found_by") and cat["found_by"] != "album search":
            found["found_by"] = cat["found_by"]
        if disagree := albumask.folder_disagrees(folder.name, artist, local):
            found["folder_artist"], found["songs_artist"] = disagree
        return found, seen
    if catalog.unavailable(cat):
        return {"state": UNAVAILABLE, "why": cat["reason"] or ""}, seen
    return {"state": NOT_FOUND, "why": cat["reason"] or ""}, seen


def signature(folder: Path) -> list[object] | None:
    """The folder's signature as the listing makes it (_sig), or None for a folder that is no album now."""
    from . import incoming

    a = incoming.summary(folder)
    return _sig(a.view()) if a is not None else None


def _judged(folder: Path, rules: Answer, seen: _Seen) -> Answer:
    """The Album judge's answer for a folder, as the album's (_final). The judge sees the folder's songs, what Apple
    was asked and what the rules said; one that has no answer leaves the rules' own, with why it couldn't."""
    from .core import albumask
    from .plugins import registry
    from .plugins.base import JudgeAsk

    ask = seen["ask"]
    cr = config.rules().get("catalog")
    tracks = tuple(
        {
            "n": t["n"],
            "disc": t.get("disc") or t.get("tag_disc") or 0,
            "title": t["title"],
            "artist": t["artist"],
            "duration": t["duration"],
        }
        for t in seen["local"]
    )
    asked = JudgeAsk(
        folder,
        ask["album"] if ask else "",
        ask["artist"] if ask else "",
        tracks,
        dict(rules),
        seen["rules_id"],
        tuple(signature(folder) or ()),
        str(cr.get("country") or "us") if isinstance(cr, Mapping) else "us",
        config.CACHE,
    )
    got = registry.judge_album(asked)
    if got is None:
        return rules
    disagree = albumask.folder_disagrees(folder.name, seen["artist"], seen["local"])
    judge: dict[str, Any] = {
        **_judge_view(got),
        "album": asked.album,
        "marks": sorted({m for t in seen["local"] if (m := marker(t["title"]))}),
        "disagree": list(disagree) if disagree else [],
    }
    return _final(folder.name, dict(rules), judge)


def _judge_view(j: Any) -> dict[str, Any]:
    """The Judgement as the kept answer holds it."""
    if not j.decided:
        return {"decided": False, "why": j.why}
    return {
        "decided": True,
        "verdict": j.verdict,
        "id": j.album_id,
        "name": j.album_name,
        "explicit_songs": j.explicit_songs,
        "explicit_edition": j.explicit_edition,
        "reason": j.reason,
        "model": j.model,
        "confidence": j.confidence,
        "owner": j.owner,
    }


def _final(folder_name: str, rules: dict[str, Any], judge: dict[str, Any]) -> Answer:
    """The answer for an album given the rules' answer and the judge's (see the module's docstring): a judge that
    couldn't answer leaves the rules' answer, saying why; one that did decides, unless the owner corrected it."""
    if not judge.get("decided"):
        ans: Answer = {**rules, "judge": judge}  # type: ignore[typeddict-item]
        if rules.get("state") == NOT_FOUND:
            ans["why"] = f"{rules.get('why') or 'not found'} (the album judge couldn't answer: {judge.get('why')})"
        return ans
    owner = judge.get("owner")
    verdict = judge.get("verdict")
    out: Answer = {"rules": rules, "judge": judge}
    if owner == "not_this":
        return {**out, "state": NOT_FOUND, "why": "you said it isn't this album"}
    if owner != "offer" and not (verdict == "same" and judge.get("id")):
        return {**out, "state": NOT_FOUND, "why": str(judge.get("reason") or "the album judge says it isn't one")}
    if owner == "offer" and verdict != "same" and rules.get("state") == FOUND:  # held back: the rules' own match
        keep = ("name", "explicit", "explicit_songs", "explicit_by", "found_by")
        return {**out, "state": FOUND, **{k: v for k, v in rules.items() if k in keep}, **_disagrees(judge)}  # type: ignore[typeddict-item]
    named = str(judge.get("name") or "") or str(judge.get("album") or "") or folder_name
    titles = [m.upper() for m in judge.get("marks") or []]
    n = int(judge.get("explicit_songs") or 0)
    found: Answer = {
        **out,
        "state": FOUND,
        "name": named,
        **explicitness(
            folder_name, str(judge.get("album") or ""), titles, [True] * n, bool(judge.get("explicit_edition"))
        ),
        **_disagrees(judge),  # type: ignore[typeddict-item]
    }
    if judge.get("id"):
        found["album_id"] = int(judge["id"])
    return found


def _disagrees(judge: Mapping[str, Any]) -> dict[str, str]:
    """folder_artist and songs_artist, when the folder named another act than its songs (kept with the judge's)."""
    d = judge.get("disagree") or []
    return {"folder_artist": str(d[0]), "songs_artist": str(d[1])} if len(d) == 2 else {}


def marker(text: str) -> str:
    """EXPLICIT or CLEAN when text carries the marker ("(Clean)", "[Explicit Version]", the owner's EXPLICIT at the end
    of a title), else ""."""
    m = _BRACKETED.search(text) or _CAPITALS.search(text)
    return m.group(1).lower() if m else ""


def explicitness(folder: str, album: str, titles: list[str], apple: list[bool], explicit_edition: bool) -> Answer:
    """Whether an album is explicit: a marker in its folder's or album's name first, then in its songs' titles (one
    EXPLICIT song makes it explicit; CLEAN songs and none EXPLICIT, clean), then Apple: the songs explicit in the
    original (apple: each matched song's explicit_original, true for a song Apple marks explicit and for one cleaned
    in a clean edition), or an explicit edition of the album. Apple's clean edition never says a copy is clean: both
    editions have the same titles and lengths, so the match can land on either (Afrojack's Forget the World and Don
    Toliver's NITROUS showed Clean, 14 Dec 2026); only the owner's CLEAN markers do."""
    for text in (album, folder):
        if got := marker(text):
            return {"explicit": got, "explicit_songs": 0, "explicit_by": "name"}
    marks = {marker(t) for t in titles}
    if EXPLICIT in marks or CLEAN in marks:
        return {"explicit": EXPLICIT if EXPLICIT in marks else CLEAN, "explicit_songs": 0, "explicit_by": "titles"}
    n = sum(apple)
    return {"explicit": EXPLICIT if n or explicit_edition else "", "explicit_songs": n, "explicit_by": "apple"}


# every ReadyCheck there is (the app has one), for the corrections the Album judge's routes make
INSTANCES: weakref.WeakSet[ReadyCheck] = weakref.WeakSet()


def apply_correction(folder: Path, action: str) -> bool:
    """The owner's correction of the judge's answer for a folder, made on every ReadyCheck that holds one."""
    return any([r.correct(folder, action) for r in list(INSTANCES)])


def rules_answer_of(folder: Path) -> dict[str, Any] | None:
    """The rules' own answer kept for a folder (beside the judge's), for the examples the owner's corrections make."""
    for r in list(INSTANCES):
        if (k := r.known_of(folder)) and isinstance(k.get("rules"), dict):
            return dict(k["rules"])
    return None


def _key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _sig(a: Mapping[str, Any]) -> list[object]:
    return [a.get("changed"), a.get("songs"), a.get("album"), a.get("album_artist")]


class ReadyCheck:
    """The incoming folder's albums checked against Apple's catalogue (see the module's docstring). mark() is asked
    with each listing and answers at once from what is known; what isn't known is looked up on a thread of its own.
    lookup and busy are there for tests and the app: the lookup of one folder, and whether an import runs now."""

    def __init__(
        self,
        path: Path | None = None,
        lookup: Callable[[Path], Answer] = look_up,
        busy: Callable[[], bool] = lambda: False,
    ) -> None:
        self.path = path or config.DATA / "ready_check.json"
        self._lookup, self._busy = lookup, busy
        self._lock = threading.Lock()
        self._known: dict[str, dict[str, Any]] = self._load()
        self._queue: dict[str, tuple[Path, list[object]]] = {}  # in the order asked: the newest album first
        self._thread: threading.Thread | None = None
        INSTANCES.add(self)

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            got = fsutil.read_json(self.path)
        except OSError, ValueError:
            return {}
        return {str(k): v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}

    def _save(self) -> None:
        try:
            fsutil.atomic_write_json(self.path, self._known)
        except OSError as e:  # kept in memory; asked again after a restart at worst
            log.debug("ready check not saved: %s", e)

    def mark(self, albums: list[dict[str, Any]]) -> dict[str, Any]:
        """Sets each album's apple (FOUND, NOT_FOUND, NO_TAGS or CHECKING; None when the catalogue is off, so every
        album is offered) and apple_name, for those the main iPod doesn't have and nothing keeps off or is sending;
        queues what isn't known. Returns {checking, not_offered, offline}: what Ready to import says about the rest,
        and held when the Album judge held albums back (the ones the owner may offer anyway)."""
        from .plugins import registry

        out: dict[str, Any] = {"checking": 0, "not_offered": 0, "offline": False}
        if not catalog_on():
            for a in albums:
                a["apple"], a["apple_name"] = None, None
            return out
        now, start, judging = time.time(), False, registry.judging()
        with self._lock:
            for a in albums:
                a["apple"], a["apple_name"], a["explicit"], a["explicit_songs"] = None, None, "", 0
                a["folder_artist"], a["songs_artist"], a["judge"] = "", "", None
                if a.get("on_ipod") or a.get("kept_off") or a.get("sending"):
                    continue
                key, sig = _key(a["path"]), _sig(a)
                k = self._known.get(key)
                fresh = k is not None and k.get("sig") == sig and k.get("v") == VERSION
                if fresh and k is not None and bool(k.get("judged")) != judging:
                    fresh = False  # made before the judge was switched on (or off): decided again
                if fresh and k is not None and k.get("state") != UNAVAILABLE:
                    a["apple"], a["apple_name"] = k.get("state"), k.get("name")
                    a["explicit"], a["explicit_songs"] = k.get("explicit") or "", int(k.get("explicit_songs") or 0)
                    a["folder_artist"], a["songs_artist"] = k.get("folder_artist") or "", k.get("songs_artist") or ""
                    self._judge_of(a, k, out)
                    out["not_offered"] += k.get("state") != FOUND
                    if self._judge_unable(k) and now >= float(k.get("at") or 0) + RETRY and key not in self._queue:
                        self._queue[key] = (
                            Path(str(a["path"])),
                            sig,
                        )  # the judge couldn't answer: asked again, quietly
                        start = True
                    continue
                if fresh and k is not None:
                    out["offline"] = True
                a["apple"] = CHECKING
                out["checking"] += 1
                if key not in self._queue and not (fresh and k is not None and now < float(k.get("at") or 0) + RETRY):
                    self._queue[key] = (Path(str(a["path"])), sig)
                    start = True
            if start and self._thread is None:
                self._thread = threading.Thread(target=self._run, name="ready-check", daemon=True)
                self._thread.start()
        return out

    @staticmethod
    def _judge_unable(k: Mapping[str, Any]) -> bool:
        j = k.get("judge")
        return isinstance(j, dict) and j.get("decided") is False

    @staticmethod
    def _judge_of(a: dict[str, Any], k: Mapping[str, Any], out: dict[str, Any]) -> None:
        """What an album's row says of the judge (a["judge"], a["judge_why"]), and, for an album the judge held back,
        its place in out["held"] for the owner to offer anyway."""
        j = k.get("judge")
        if not isinstance(j, dict):
            return
        if not j.get("decided"):
            a["judge_why"] = str(j.get("why") or "")
            return
        view = {x: j.get(x) for x in ("model", "confidence", "reason", "verdict", "owner")}
        if k.get("state") == FOUND:
            a["judge"] = view
        elif j.get("owner") != "not_this":
            out.setdefault("held", []).append(
                {
                    "path": a["path"],
                    "name": a.get("name"),
                    "album": a.get("album"),
                    "album_artist": a.get("album_artist"),
                    **view,
                }
            )

    def known_of(self, folder: Path) -> dict[str, Any] | None:
        """The kept answer for a folder, or None."""
        with self._lock:
            k = self._known.get(_key(folder))
            return dict(k) if k else None

    def correct(self, folder: Path, action: str) -> bool:
        """The owner's correction of the judge's answer for a folder ("not_this" or "offer"), made on the kept answer
        at once, so Ready to import changes on its next look. False when no judge's answer is kept for it."""
        with self._lock:
            k = self._known.get(_key(folder))
            judge = k.get("judge") if k else None
            if not k or not isinstance(judge, dict) or not judge.get("decided"):
                return False
            ans = _final(folder.name, dict(k.get("rules") or {}), {**judge, "owner": action})
            self._known[_key(folder)] = {**ans, "judged": True, "sig": k.get("sig"), "at": k.get("at"), "v": VERSION}
            self._save()
        return True

    def forget_gone(self, albums: list[dict[str, Any]]) -> None:
        """Forgets the answers for folders no longer in the incoming folder (sent and filed, or moved away)."""
        here = {_key(a["path"]) for a in albums}
        with self._lock:
            gone = [k for k in self._known if k not in here]
            for k in gone:
                del self._known[k]
            if gone:
                self._save()

    def _run(self) -> None:
        while True:
            while self._busy():
                time.sleep(BUSY_WAIT)
            with self._lock:
                if not self._queue:
                    self._thread = None
                    return
                key = next(iter(self._queue))
                folder, sig = self._queue.pop(key)
            try:
                ans = self._lookup(folder)
            except Exception as e:  # noqa: BLE001 - one folder's failure is its answer, never the check's end
                ans = {"state": UNAVAILABLE, "why": f"{type(e).__name__}: {e}"}
            log.info(
                "ready check: %s: %s%s", folder.name, ans.get("state"), f" ({ans['why']})" if ans.get("why") else ""
            )
            with self._lock:
                self._known[key] = {**ans, "sig": sig, "at": time.time(), "v": VERSION}
                self._save()

    def settle(self, timeout: float = 10.0) -> bool:
        """For tests: wait until nothing is queued (True) or timeout passes (False)."""
        end = time.time() + timeout
        while time.time() < end:
            with self._lock:
                if not self._queue and self._thread is None:
                    return True
            time.sleep(0.02)
        return False
