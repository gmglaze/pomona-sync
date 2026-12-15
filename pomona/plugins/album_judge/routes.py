"""The Album judge's routes in the local API (Plugin.routes), at /api/plugin/album_judge/<name>, behind the checks every
route has (host, origin, token, size, JSON, and every path a request names checked like every path from the window):

  GET  state    what Settings shows: whether a key is kept (only its last 4 characters), this month's use per model, the
                spending limit and whether it is reached
  POST key      keeps the key (encrypted on Windows), or removes it for ""; never sent back
  POST test     one tiny request to the first model with the kept key, to see that it works (it is counted like any)
  POST correct  the owner's correction of an album's answer: "not_this" (it leaves Ready to import) or "offer" (offer it
                anyway); kept as a labelled example, and nothing is sent anywhere"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import readycheck
from ...core.models import JSONObject
from ..base import Params, Route
from . import keystore, usage
from .client import Anthropic, JudgeError
from .judge import Judge
from .store import NOT_THIS, OFFER

if TYPE_CHECKING:
    from ..runtime import Host

TEST_SYSTEM = "Reply with the one word OK."
TEST_TOKENS = 300  # room for a model that thinks before it answers


def judge_of(host: Host) -> Judge:
    return Judge(host.state_dir, host.settings)


def state(host: Host, body: dict[str, Any]) -> JSONObject:
    """What Settings shows (GET state)."""
    j = judge_of(host)
    key = keystore.load(host.state_dir)
    month = j.usage.month()
    return {
        "has_key": bool(key),
        "key_hint": keystore.hint(key),
        "kept_as": "encrypted for this Windows user (DPAPI)"
        if keystore.windows()
        else "a file only you can read (0600)",
        "month": usage.month_of(),
        "spent": round(j.usage.spent(), 4),
        "limit": j.limit,
        "stopped": j.stopped(),
        "models": [
            {
                "model": m,
                "albums": int(r["albums"]),
                "requests": int(r["requests"]),
                "tokens_in": int(r["in"]),
                "tokens_out": int(r["out"]),
                "usd": round(float(r["usd"]), 4),
            }
            for m, r in sorted(month.items())
        ],
        "first_model": j.first,
        "second_model": j.second,
        "threshold": j.threshold,
        "corrections": len(j.store.examples()),
    }


def set_key(host: Host, body: dict[str, Any]) -> JSONObject:
    """POST key: keep the key in the body, or remove the kept one when it is empty text."""
    key = body.get("key")
    if key == "":
        keystore.forget(host.state_dir)
    else:
        keystore.save(host.state_dir, key)
    return state(host, {})


def test_key(host: Host, body: dict[str, Any]) -> JSONObject:
    """POST test: one tiny request with the kept key. {"ok", "message"}; the message never holds the key."""
    j = judge_of(host)
    key = keystore.load(host.state_dir)
    if not key:
        raise ValueError("no API key is kept yet: paste it and press Save key")
    if why := j.stopped():
        return {"ok": False, "message": f"Not tried: {why}"}
    try:
        reply = Anthropic(key).complete(j.first, TEST_SYSTEM, "Are you there?", max_tokens=TEST_TOKENS)
    except JudgeError as e:
        return {"ok": False, "message": str(e)}
    j.usage.add(j.first, reply.tokens_in, reply.tokens_out, albums=0)
    return {"ok": True, "message": f"The key works: {j.first} answered."}


def correct_paths(body: Params) -> list[object]:
    folder = body.get("folder")
    if not isinstance(folder, str):
        raise ValueError("folder must be a path")
    return [folder]


def correct(host: Host, body: dict[str, Any]) -> JSONObject:
    """POST correct: the owner's correction of the judge's answer for an album folder. Kept in the plugin's state as an
    example (folder, the judge's answer, the owner's), and applied to Ready to import at once."""
    action = body.get("action")
    if action not in (NOT_THIS, OFFER):
        raise ValueError("action must be not_this or offer")
    folder = Path(str(body["folder"]))
    sig = readycheck.signature(folder)
    rules = readycheck.rules_answer_of(folder)
    if sig is None or judge_of(host).store.correct(folder, sig, str(action), rules) is None:
        raise ValueError("the judge has no answer kept for this album as it is now")
    readycheck.apply_correction(folder, str(action))
    return {"ok": True, "action": action}


ROUTES = (
    Route("state", "GET", state),
    Route("key", "POST", set_key),
    Route("test", "POST", test_key),
    Route("correct", "POST", correct, paths=correct_paths),
)
