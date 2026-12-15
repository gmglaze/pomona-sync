"""Album judge, one of Pomona's own plugins (id "album_judge"), off until switched on in Settings, Plugins (14 Dec
2026).

Ready to import offers only albums Apple's catalogue has. The rules decide that by matching an album's name and songs
(pomona/readycheck.py, core/catalog.py); this plugin lets Claude decide it instead, for every album in the incoming
folder: whether the folder is an album Apple sells, and which one, edition included. Claude Haiku 5.5 judges each album
and says how sure it is; under the confidence threshold (80) Claude Sonnet 5.5 judges it instead and its answer stands.
The owner tested it on 208 of his albums on 14 Dec 2026 and chose that design: about 1 album in 13 goes to the second
model, with no wrong offers, no wrong editions and nothing lost that the rules got right, for about $1 per 1,000 albums.

  prompt.py      the tested prompt and how an answer is read
  candidates.py  the albums Apple's catalogue offers the judge to choose from, with their songs
  judge.py       the two-model decision, and what makes it undecided
  client.py      the Anthropic Messages API, behind a Backend seam (a local model can be added beside it)
  keystore.py    the API key: DPAPI on Windows, a 0600 file elsewhere; only in the plugin's own state folder
  usage.py       tokens and dollars per month and model, and the monthly spending limit
  store.py       its kept answers per album, and the owner's corrections as labelled examples
  routes.py      its routes: state, key, test, correct
  ui/judge.js    its Settings group

With the plugin on, the ready check asks it about every album (Plugin.judge_album): its answer decides whether the album
is offered and which Apple album it is, and the import looks that album up by its id (Plugin.chosen_album). When it
can't answer, the rules' answer stands and says why. What leaves the computer: album and song names and lengths, and
Apple's candidate song lists, to api.anthropic.com (docs/privacy.html)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from ... import config
from ..base import JudgeAsk, Judgement, Plugin, Setting, Status
from . import routes as _routes

if TYPE_CHECKING:
    from ..runtime import Host

MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def _model(v: object) -> object:
    """A model's id as Anthropic names it ("claude-haiku-5-5"): lower-case letters, digits, dots, dashes."""
    if not isinstance(v, str) or not MODEL.fullmatch(v.strip()):
        raise ValueError("must be a model id such as claude-haiku-5-5")
    return v.strip()


def state_dir() -> Path:
    """<data>/plugins/album_judge, where the key, the month's use, the kept answers and the examples are."""
    return config.DATA / "plugins" / AlbumJudge.id


class AlbumJudge(Plugin):
    id = "album_judge"
    name = "Album judge"
    description = (
        "Lets Claude decide which of your incoming albums are on Apple Music, and which edition, instead of the rules "
        "alone. Needs your own Anthropic API key; album and song names and lengths, and Apple's candidate song lists, "
        "are sent to Anthropic."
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
            "When this month's use reaches it, the judge stops until next month and the rules alone decide. "
            "About $1 per 1,000 albums in the test.",
            "int",
            5,
            lo=1,
            hi=1000,
        ),
    )
    routes = _routes.ROUTES
    ui_scripts = ("ui/judge.js",)

    def judge_album(self, ask: JudgeAsk, settings: Mapping[str, object]) -> Judgement | None:
        from .judge import Judge

        return Judge(state_dir(), settings).judge(ask)

    def chosen_album(self, folder: Path, settings: Mapping[str, object]) -> int | None:
        from ... import readycheck
        from .store import Store

        sig = readycheck.signature(folder)
        return Store(state_dir()).chosen(folder, sig) if sig is not None else None

    def status(self, host: Host) -> Status:
        from . import keystore
        from .judge import Judge

        j = Judge(host.state_dir, host.settings)
        if not keystore.load(host.state_dir):
            return Status(
                line="Off until an Anthropic API key is set", needs=("Add your Anthropic API key in Settings.",)
            )
        spent = j.usage.spent()
        month = f"${spent:.2f} of ${j.limit:g} used this month"
        if why := j.stopped():
            return Status(line=f"Stopped: {month}", needs=(f"The judge has stopped for the month: {why}.",))
        return Status(line=f"Judging every incoming album; {month}")

    def selfcheck(self) -> list[str]:
        """The modules it runs."""
        import importlib

        out = []
        for m in ("judge", "candidates", "client", "keystore", "prompt", "store", "usage"):
            name = f"{__package__}.{m}"
            try:
                importlib.import_module(name)
            except Exception as e:  # noqa: BLE001 - every import that fails is listed, whatever it raises
                out.append(f"{name} ({type(e).__name__}: {e})")
        return out
