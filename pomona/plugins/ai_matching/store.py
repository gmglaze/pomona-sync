"""What AI album matching keeps in its state folder besides the key, the agreement and the month's use:

answers.json   its answer for each album folder, with the folder's signature (core/albummatch.signature: newest song's
               time, song count and album tags) and the rules' answer it was given, so an album that hasn't changed is
               never asked about twice, whoever asks (an import, Ready to import), and the owner's correction of it.
               Answers for folders that are gone and older than 90 days are dropped (prune)
examples.json  every correction the owner made, as a labelled example (the folder, the plugin's answer, the rules'
               answer, the owner's answer), for scoring a better matcher later. Nothing is sent anywhere."""

from __future__ import annotations

import dataclasses
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...core import fsutil
from ...core.albummatch import NOT_THIS, OFFER, MatchAnswer

VERSION = 1  # what a kept answer holds; one of another version is asked again
KEEP_DAYS = 90  # an answer for a folder that is gone is kept this long (an import's "Not this album" may come later)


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
    def get(self, folder: object, signature: object) -> MatchAnswer | None:
        """The kept decided answer for a folder as it is now, with the owner's correction on it; None when there is
        none, the folder has changed, or it was kept by another version."""
        with self._lock:
            e = self._read(self.answers_path, dict).get(key_of(folder))
        if not isinstance(e, dict) or e.get("v") != VERSION or e.get("sig") != _sig(signature):
            return None
        fields = {f.name for f in dataclasses.fields(MatchAnswer)}
        j = e.get("judgement")
        if not isinstance(j, dict):
            return None
        try:
            return MatchAnswer(**{k: v for k, v in j.items() if k in fields})
        except TypeError:
            return None

    def put(self, folder: object, signature: object, judgement: MatchAnswer, rules: object = None) -> None:
        with self._lock:
            data = self._read(self.answers_path, dict)
            data[key_of(folder)] = {
                "v": VERSION,
                "sig": _sig(signature),
                "at": time.time(),
                "name": Path(str(folder)).name,
                "rules": rules if isinstance(rules, dict) else None,
                "judgement": {k: v for k, v in dataclasses.asdict(judgement).items() if k not in ("plugin", "by")},
            }
            self._write(self.answers_path, data)

    def prune(self, now: float, exists: Callable[[str], bool] = os.path.exists) -> int:
        """Drops the answers for folders that no longer exist and were kept more than KEEP_DAYS days ago (an album
        imported and filed, a folder deleted); the others stay. Returns how many went."""
        cutoff = now - KEEP_DAYS * 86400
        with self._lock:
            data = self._read(self.answers_path, dict)
            gone = [
                k
                for k, e in data.items()
                if not isinstance(e, dict) or (float(e.get("at") or 0) < cutoff and not exists(k))
            ]
            for k in gone:
                del data[k]
            if gone:
                self._write(self.answers_path, data)
        return len(gone)

    # ---- the owner's corrections ----
    def correct(self, folder: object, signature: object, owner: str) -> MatchAnswer | None:
        """The owner's answer for a folder (NOT_THIS or OFFER): kept on its answer, and added to the examples with the
        plugin's own answer and the rules' it was given. None when no answer is kept for the folder as it is now."""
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
                    "match": {k: v for k, v in judged.items() if k != "owner"},
                    "rules": e.get("rules") if isinstance(e.get("rules"), dict) else None,
                    "owner": owner,
                }
            )
            e["judgement"] = {**judged, "owner": owner}
            self._write(self.examples_path, examples)
            self._write(self.answers_path, data)
        fields = {f.name for f in dataclasses.fields(MatchAnswer)}
        return MatchAnswer(**{k: v for k, v in e["judgement"].items() if k in fields})

    def examples(self) -> list[dict[str, Any]]:
        with self._lock:
            return [x for x in self._read(self.examples_path, list) if isinstance(x, dict)]
