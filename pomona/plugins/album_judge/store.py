"""What the album judge keeps in its state folder besides the key and the month's use:

answers.json   its answer for each album folder, with the folder's signature (readycheck's: newest song's time, song
               count and album tags), so an album that hasn't changed is never asked about twice, and the owner's
               correction of it
examples.json  every correction the owner made, as a labelled example (the folder, the judge's answer, the owner's
               answer), for scoring a better judge later. Nothing is sent anywhere."""

from __future__ import annotations

import dataclasses
import os
import threading
import time
from pathlib import Path
from typing import Any

from ...core import fsutil
from ..base import Judgement

VERSION = 1  # what a kept answer holds; one of another version is asked again
NOT_THIS, OFFER = "not_this", "offer"  # the owner's two corrections


def key_of(folder: object) -> str:
    return os.path.normcase(os.path.normpath(str(folder)))


def _sig(signature: object) -> list[object]:
    return list(signature) if isinstance(signature, (list, tuple)) else []


class Store:
    """The kept answers and examples of one state folder."""

    def __init__(self, folder: Path) -> None:
        self.answers_path = folder / "answers.json"
        self.examples_path = folder / "examples.json"
        self._lock = threading.Lock()

    def _read(self, path: Path, kind: type) -> Any:
        try:
            got = fsutil.read_json(path)
        except OSError, ValueError:
            return kind()
        return got if isinstance(got, kind) else kind()

    def _write(self, path: Path, data: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(path, data)

    # ---- answers ----
    def get(self, folder: object, signature: object) -> Judgement | None:
        """The kept decided answer for a folder as it is now, with the owner's correction on it; None when there is
        none, the folder has changed, or it was kept by another version."""
        with self._lock:
            e = self._read(self.answers_path, dict).get(key_of(folder))
        if not isinstance(e, dict) or e.get("v") != VERSION or e.get("sig") != _sig(signature):
            return None
        fields = {f.name for f in dataclasses.fields(Judgement)}
        j = e.get("judgement")
        if not isinstance(j, dict):
            return None
        try:
            return Judgement(**{k: v for k, v in j.items() if k in fields})
        except TypeError:
            return None

    def put(self, folder: object, signature: object, judgement: Judgement) -> None:
        with self._lock:
            data = self._read(self.answers_path, dict)
            data[key_of(folder)] = {
                "v": VERSION,
                "sig": _sig(signature),
                "at": time.time(),
                "name": Path(str(folder)).name,
                "judgement": dataclasses.asdict(judgement),
            }
            self._write(self.answers_path, data)

    def chosen(self, folder: object, signature: object) -> int | None:
        """The Apple album id the judge chose for the folder as it is now ("same", and not corrected away), or None. An
        album the owner offered anyway is looked up as it always was."""
        j = self.get(folder, signature)
        if j is None or not j.decided or j.owner == NOT_THIS or j.verdict != "same":
            return None
        return j.album_id

    def forget_gone(self, here: set[str]) -> None:
        """Forgets the answers for folders no longer in the incoming folder."""
        with self._lock:
            data = self._read(self.answers_path, dict)
            gone = [k for k in data if k not in here]
            for k in gone:
                del data[k]
            if gone:
                self._write(self.answers_path, data)

    # ---- the owner's corrections ----
    def correct(self, folder: object, signature: object, owner: str, rules: object = None) -> Judgement | None:
        """The owner's answer for a folder (NOT_THIS or OFFER): kept on its answer, and added to the examples with the
        judge's own answer. None when no answer is kept for the folder as it is now."""
        if owner not in (NOT_THIS, OFFER):
            raise ValueError("the correction must be not_this or offer")
        with self._lock:
            data = self._read(self.answers_path, dict)
            e = data.get(key_of(folder))
            if not isinstance(e, dict) or e.get("v") != VERSION or e.get("sig") != _sig(signature):
                return None
            judged = e.get("judgement")
            if not isinstance(judged, dict):
                return None
            examples = self._read(self.examples_path, list)
            examples.append(
                {
                    "at": time.time(),
                    "folder": str(folder),
                    "judge": {k: v for k, v in judged.items() if k != "owner"},
                    "rules": rules if isinstance(rules, dict) else None,
                    "owner": owner,
                }
            )
            e["judgement"] = {**judged, "owner": owner}
            self._write(self.examples_path, examples)
            self._write(self.answers_path, data)
        fields = {f.name for f in dataclasses.fields(Judgement)}
        return Judgement(**{k: v for k, v in e["judgement"].items() if k in fields})

    def examples(self) -> list[dict[str, Any]]:
        with self._lock:
            return [x for x in self._read(self.examples_path, list) if isinstance(x, dict)]
