"""The matcher itself: one album folder in, a MatchAnswer out (14 Dec 2026, the design the owner chose after testing
208 of his albums). It is asked from every import and from Ready to import, through core/albummatch.py.

The first model (Claude Haiku 5.5) judges every album and says how sure it is, 0 to 100. When that is under the
threshold (80), the second model (Claude Sonnet 5.5) judges the album instead and its answer stands. On the test set
about 1 album in 13 went to the second model, with no wrong offers, no wrong editions and nothing lost that the rules
got right, for about $1 per 1,000 albums. An answer that can't be read counts as no confidence at all, so it goes to the
second model too; the second model's own unreadable answer leaves the rules' answer standing.

An album it can't answer for (the owner hasn't agreed to what is sent, no key, the monthly limit reached, Apple or
Anthropic out of reach, nothing readable) is an undecided MatchAnswer that says why, and the rules' answer stands. Only
decided answers are kept, so the others are asked again later. Three of them are lasting (18 Dec 2026): no agreement,
no key and the monthly limit won't change until the owner acts or the month turns, so Ready to import asks about one
album at a time while they stand instead of every album again; the others (Apple or Anthropic out of reach, nothing
readable) may pass, and are asked again as ever. Nothing leaves the computer before the owner has agreed
(consent.py): that is checked first, before a kept answer is looked at, so withdrawing the agreement stops it all."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ...core import albumfolders, catalog
from ...core.albummatch import MatchAnswer, MatchAsk
from . import candidates, consent, keystore, prompt
from .client import Anthropic, Backend, JudgeError
from .store import Store
from .usage import Usage

log = logging.getLogger(__name__)

Factory = Callable[[str], Backend]  # the owner's key -> a model service


def local_facts(ask: MatchAsk) -> dict[str, Any]:
    """What the prompt says of the folder: its tags (album, album artist, genre, year, read from its first song) and
    its songs."""
    album = artist = genre = year = ""
    songs = albumfolders.songs_in(ask.folder)
    if songs:
        album, artist = albumfolders.first_tags(songs[0].path)
        genre, year = _genre_year(songs[0].path)
    return {
        "album": album,
        "album_artist": artist,
        "genre": genre,
        "year": year,
        "songs": [dict(t) for t in ask.tracks],
    }


def _genre_year(path: str) -> tuple[str, str]:
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        t = ID3(path)
    except ID3NoHeaderError, OSError, ValueError:
        return "", ""

    def text(k: str) -> str:
        f = t.get(k)
        return str(f.text[0]) if f is not None and f.text else ""

    return text("TCON"), text("TDRC")[:4]


class Judge:
    """Judges albums with the owner's key and the plugin's settings; state is the plugin's state folder."""

    def __init__(self, state: Path, settings: Mapping[str, object], factory: Factory = Anthropic) -> None:
        self.state, self.settings, self.factory = state, settings, factory
        self.store, self.usage = Store(state), Usage(state)

    # ---- the settings, as the plugin declares them ----
    @property
    def first(self) -> str:
        return str(self.settings.get("first_model") or "")

    @property
    def second(self) -> str:
        return str(self.settings.get("second_model") or "")

    @property
    def threshold(self) -> int:
        return int(str(self.settings.get("threshold") or 0))

    @property
    def limit(self) -> float:
        return float(str(self.settings.get("limit") or 0))

    def stopped(self) -> str:
        """Why the judge stops for now ("" while it may ask): the month's spending limit is reached."""
        if self.usage.reached(self.limit):
            return f"the monthly limit of ${self.limit:g} is reached: the rules decide until next month"
        return ""

    # ---- one album ----
    def judge(self, ask: MatchAsk) -> MatchAnswer:
        if not consent.agreed(self.state):
            return MatchAnswer(False, why="you haven't agreed yet to what is sent to Anthropic", lasting=True)
        kept = self.store.get(ask.folder, ask.signature)
        if kept is not None:
            return kept  # never asked twice for an album that hasn't changed
        key = keystore.load(self.state)
        if not key:
            return MatchAnswer(False, why="no Anthropic API key is set", lasting=True)
        if why := self.stopped():
            return MatchAnswer(False, why=why, lasting=True)
        try:
            cands = candidates.gather(ask)
        except catalog.FETCH_ERRORS as e:
            return MatchAnswer(False, why=f"Apple Music couldn't be asked ({type(e).__name__})")
        if ask.rules_id is not None and not any(c.get("id") == ask.rules_id for c in cands):
            # the plugin may take back a match of the rules only having seen it (14 Dec 2026)
            return MatchAnswer(False, why="Apple's record of the album the rules matched couldn't be read")
        got = self._ask_models(self.factory(key), ask, cands)
        if got.decided:
            self.store.put(ask.folder, ask.signature, got, dict(ask.rules))
        return got

    def _ask_models(self, backend: Backend, ask: MatchAsk, cands: list[dict[str, Any]]) -> MatchAnswer:
        user = prompt.prompt(ask.folder.name, local_facts(ask), cands)
        model = self.first
        first = self._once(backend, model, user, cands)
        if isinstance(first, MatchAnswer):
            return first  # a request failed outright: the same would happen again
        conf = first[0].get("confidence")
        if first[0]["verdict"] != "unreadable" and isinstance(conf, int) and conf >= self.threshold:
            return self._judgement(first[0], model, cands)
        if why := self.stopped():  # the first model's answer wasn't sure enough, and the second can't be asked
            return MatchAnswer(False, why=why, lasting=True)
        model = self.second
        second = self._once(backend, model, user, cands)
        if isinstance(second, MatchAnswer):
            return second
        return self._judgement(second[0], model, cands)

    def _once(
        self, backend: Backend, model: str, user: str, cands: list[dict[str, Any]]
    ) -> tuple[dict[str, object], str] | MatchAnswer:
        """(the parsed answer, its raw text) of one model, counted; or an undecided MatchAnswer saying why not."""
        try:
            reply = backend.complete(model, prompt.SYSTEM_CONF, user)
        except JudgeError as e:
            return MatchAnswer(False, why=str(e))
        self.usage.add(model, reply.tokens_in, reply.tokens_out)
        return prompt.parse(reply.text, cands), reply.text

    def _judgement(self, answer: dict[str, object], model: str, cands: list[dict[str, Any]]) -> MatchAnswer:
        verdict = str(answer["verdict"])
        if verdict == "unreadable":
            return MatchAnswer(False, why=f"{model}'s answer couldn't be read")
        cand: dict[str, Any] = next((c for c in cands if c["id"] == answer.get("id")), {})
        conf = answer.get("confidence")
        songs = cand.get("songs") or []
        return MatchAnswer(
            True,
            verdict=verdict,
            album_id=int(cand["id"]) if cand else None,
            album_name=str(cand["name"] or "") if cand else "",
            explicit_songs=sum(1 for s in songs if s.get("explicit") in ("explicit", "cleaned")),
            explicit_edition=cand.get("explicitness") == "explicit",
            reason=str(answer.get("reason") or ""),
            model=model,
            confidence=int(conf) if isinstance(conf, int) else None,
        )
