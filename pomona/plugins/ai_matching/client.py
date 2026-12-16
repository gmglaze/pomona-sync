"""AI album matching's way to Claude: one request to the Anthropic Messages API (https://api.anthropic.com/v1/messages).

Backend is the seam (14 Dec 2026): judge.py asks a backend for a reply and never knows which model service answers, so a
local model can be added beside this one later. Everything that reaches the network goes through post(), the one place
tests replace, and only to API_HOST over https: the key is a header of that request and of nothing else, and a redirect
is refused so it can never follow the key to another address.

Both models think as they see fit (the owner's choice after the test: switching thinking off was clearly worse), so no
thinking setting is sent; max_tokens is 4000, and no temperature is sent (the API refuses it for these models). Thinking
tokens are billed as output, and usage.output_tokens counts them."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

API_HOST = "api.anthropic.com"
URL = f"https://{API_HOST}/v1/messages"
VERSION = "2023-06-01"  # the Messages API's version header
MAX_TOKENS = 4000
TIMEOUT = 120.0  # seconds: a model that thinks a while


class JudgeError(Exception):
    """The model service couldn't answer: its text is for the owner (no key, refused, unreachable, unreadable)."""


@dataclass(frozen=True)
class Reply:
    """What a backend answered: the text, and the tokens it counted (input, and output with the thinking in it)."""

    text: str
    tokens_in: int
    tokens_out: int


class Backend(Protocol):
    """A model service: complete() sends one system prompt and one user message to a model."""

    def complete(self, model: str, system: str, user: str, max_tokens: int = MAX_TOKENS) -> Reply: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def post(url: str, headers: dict[str, str], body: bytes, timeout: float = TIMEOUT) -> tuple[int, bytes]:
    """(status, body) of one POST. Only the Messages API's own address is allowed; the tests replace this function."""
    if url != URL:
        raise JudgeError("only api.anthropic.com is ever asked")
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with opener.open(req, timeout=timeout) as r:
            return int(r.status), bytes(r.read())
    except urllib.error.HTTPError as e:
        return int(e.code), bytes(e.read())
    except (OSError, ValueError) as e:  # no network, a timeout, a refused connection
        raise JudgeError(f"Anthropic can't be reached ({type(e).__name__})") from None


class Anthropic:
    """Claude through the Messages API, with the owner's key."""

    def __init__(self, key: str) -> None:
        self._key = key

    def request(self, model: str, system: str, user: str, max_tokens: int) -> dict[str, object]:
        """The request body: no temperature, no thinking setting."""
        return {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }

    def complete(self, model: str, system: str, user: str, max_tokens: int = MAX_TOKENS) -> Reply:
        headers = {"x-api-key": self._key, "anthropic-version": VERSION, "content-type": "application/json"}
        body = json.dumps(self.request(model, system, user, max_tokens)).encode("utf-8")
        status, raw = post(URL, headers, body)
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            data = None
        if status != 200 or not isinstance(data, dict):
            raise JudgeError(_refusal(status, data))
        blocks = data.get("content")
        text = "".join(str(b.get("text") or "") for b in (blocks if isinstance(blocks, list) else []) if _is_text(b))
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return Reply(text, _count(usage.get("input_tokens")), _count(usage.get("output_tokens")))


def _is_text(b: object) -> bool:
    return isinstance(b, dict) and b.get("type") == "text"


def _count(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _refusal(status: int, data: object) -> str:
    """Why Anthropic said no, in a few words and never with the key (an error's own message is its text only)."""
    msg = ""
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        msg = str(data["error"].get("message") or "")[:120]
    if status in (401, 403):
        return "Anthropic refused the key" + (f" ({msg})" if msg else "")
    if status == 429:
        return "Anthropic says too many requests: try again later"
    return f"Anthropic answered {status}" + (f": {msg}" if msg else "")
