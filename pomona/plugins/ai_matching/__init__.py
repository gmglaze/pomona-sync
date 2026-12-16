"""AI album matching, one of Pomona's own plugins (id "ai_matching"), off until switched on in Settings, Plugins (14 Dec
2026).

Which Apple Music album an album you import is, edition included, is something the rules decide by matching an album's
name and songs (core/catalog.py). With this plugin on, Claude decides it instead wherever the rules might miss it or
pick the wrong one: Claude Haiku 5.5 judges each album and says how sure it is; under the confidence threshold (80)
Claude Sonnet 5.5 judges it instead and its answer stands. The owner tested it on 208 of his albums on 14 Dec 2026 and
chose that design: about 1 album in 13 goes to the second model, with no wrong offers, no wrong editions and nothing
lost that the rules got right, for about $1 per 1,000 albums.

  prompt.py      the tested prompt and how an answer is read
  candidates.py  the albums Apple's catalogue offers the matcher to choose from, with their songs
  judge.py       the two-model decision, and what makes it undecided
  client.py      the Anthropic Messages API, behind a Backend seam (a local model can be added beside it)
  keystore.py    the API key: DPAPI on Windows, a 0600 file elsewhere; only in the plugin's own state folder
  consent.py     the owner's agreement to what is sent, asked once; without it nothing is sent
  usage.py       tokens and dollars per month and model, and the monthly spending limit
  store.py       its kept answers per album, and the owner's corrections as labelled examples
  routes.py      its routes: state, key, test, consent, correct
  ui/matching.js its Settings group

It is a hook into the import itself (Plugin.match_album), not only into the incoming folder: every import that looks an
album up as an album asks it (core/albumcheck.py, through core/albummatch.py), and so does Ready to import, which is
how the two always agree. An answer is kept by the folder's signature, so the second ask for an unchanged folder costs
nothing. When it can't answer (no agreement, no key, limit reached, no network, an unreadable answer) the rules' answer
stands and says why. It does not depend on Auto-import or on any other plugin. What leaves the computer, and only after
the owner has agreed: album and song names and lengths, and Apple's candidate song lists, to api.anthropic.com
(docs/privacy.html)."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from ... import config
from ...core.albummatch import MatchAnswer, MatchAsk
from ..base import Plugin, Setting, Status
from . import consent
from . import routes as _routes

if TYPE_CHECKING:
    from ..runtime import Host

log = logging.getLogger(__name__)

MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def _model(v: object) -> object:
    """A model's id as Anthropic names it ("claude-haiku-5-5"): lower-case letters, digits, dots, dashes."""
    if not isinstance(v, str) or not MODEL.fullmatch(v.strip()):
        raise ValueError("must be a model id such as claude-haiku-5-5")
    return v.strip()


def state_dir() -> Path:
    """<data>/plugins/ai_matching: the key, the agreement, the month's use, the kept answers and the examples."""
    return config.DATA / "plugins" / AiMatching.id


class AiMatching(Plugin):
    id = "ai_matching"
    name = "AI album matching"
    description = (
        "Lets Claude decide which Apple Music album each album you import is, edition included, where the rules might "
        "miss it or pick the wrong one. Off until you switch it on. Needs your Anthropic API key and your agreement to "
        "send album and song names and lengths, and Apple's song lists, to Anthropic."
    )
    part_of_pomona = True
    settings = (
        Setting(
            "first_model",
            "First model",
            "Judges every album and says how sure it is. Haiku 5.5 is the one tested.",
            "text",
            "claude-haiku-5-5",
            validate=_model,
        ),
        Setting(
            "second_model",
            "Second model",
            "Judges an album instead when the first is less sure than the threshold below; its answer stands.",
            "text",
            "claude-sonnet-5-5",
            validate=_model,
        ),
        Setting(
            "threshold",
            "Second model decides under this confidence",
            "0 to 100. About 1 album in 13 went to the second model at 80 in the test.",
            "int",
            80,
            lo=0,
            hi=100,
        ),
        Setting(
            "limit",
            "Monthly spending limit, in dollars",
            "When this month's use reaches it, matching stops until next month and the rules alone decide. "
            "About $1 per 1,000 albums in the test.",
            "int",
            5,
            lo=1,
            hi=1000,
        ),
    )
    routes = _routes.ROUTES
    ui_scripts = ("ui/matching.js",)

    def match_album(self, ask: MatchAsk, settings: Mapping[str, object]) -> MatchAnswer | None:
        from .judge import Judge

        return Judge(state_dir(), settings).judge(ask)

    def housekeeping(self, now: float, settings: Mapping[str, object]) -> None:
        """Drops the kept answers for folders that are gone and more than 90 days old (store.KEEP_DAYS)."""
        from .store import Store

        gone = Store(state_dir()).prune(now)
        if gone:
            log.info("AI album matching: dropped %d kept answers for folders that are gone", gone)

    def status(self, host: Host) -> Status:
        from . import keystore
        from .judge import Judge

        j = Judge(host.state_dir, host.settings)
        if not consent.agreed(host.state_dir):
            return Status(
                line="Off until you agree to what is sent",
                needs=("Read what is sent to Anthropic and agree to it in Settings.",),
            )
        if not keystore.load(host.state_dir):
            return Status(
                line="Off until an Anthropic API key is set", needs=("Add your Anthropic API key in Settings.",)
            )
        spent = j.usage.spent()
        month = f"${spent:.2f} of ${j.limit:g} used this month"
        if why := j.stopped():
            return Status(line=f"Stopped: {month}", needs=(f"Matching has stopped for the month: {why}.",))
        return Status(line=f"Matching every album you import; {month}")

    def selfcheck(self) -> list[str]:
        """The modules it runs."""
        import importlib

        out = []
        for m in ("judge", "candidates", "client", "consent", "keystore", "prompt", "store", "usage"):
            name = f"{__package__}.{m}"
            try:
                importlib.import_module(name)
            except Exception as e:  # noqa: BLE001 - every import that fails is listed, whatever it raises
                out.append(f"{name} ({type(e).__name__}: {e})")
        return out
