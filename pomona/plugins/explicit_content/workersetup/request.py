"""The Explicit content plugin's POST setup and POST remove_worker: what the window may ask, checked before a job is
queued.

  {"python"?: the python.exe of a Python 3.14 to start from (checked as Settings check the worker's Python),
   "replace"?: true to switch Settings from the user's own worker to Pomona's once it is made}

When Settings name the user's own worker, a request without replace is refused, so nothing (not even a script with
the token) can switch them without asking; the window asks the user first. A removal takes no fields, and only a
folder Pomona made (remove.check)."""

from collections.abc import Mapping

from ....core.models import JSONObject
from ..explicit import worker
from . import layout, remove, settings

KEYS = {"python", "replace"}
THEIRS = (
    "Settings name your own audio worker. Setting up makes Pomona's own and switches Settings to it; your own install "
    'is left as it is. Ask again with "replace" to go ahead.'
)


def params(body: Mapping[str, object], current: Mapping[str, object]) -> JSONObject:
    extra = sorted(set(body) - KEYS)
    if extra:
        raise ValueError(f"unknown field {extra[0]!r}: setup takes python and replace")
    try:
        py = worker.check_python(body.get("python", ""))
    except ValueError as e:
        raise ValueError(f"python: {e}") from None
    replace = body.get("replace", False)
    if not isinstance(replace, bool):
        raise ValueError("replace must be true or false")
    if settings.claim(current, layout.default()) == "theirs" and not replace:
        raise ValueError(THEIRS)
    return {"python": py, "replace": replace}


def remove_params(body: Mapping[str, object]) -> JSONObject:
    if body:
        raise ValueError(f"unknown field {sorted(body)[0]!r}: removing the worker takes no fields")
    remove.check(layout.default())
    return {}
