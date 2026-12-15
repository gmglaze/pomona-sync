"""Fakes for the AI album matching tests: a small made-up Apple catalogue (MiniApple, in place of catalog.get_json)
and a fake Anthropic API (FakeAnthropic, in place of client.post) that answers per album from a table, records every
request, and can fail or answer with garbage. No network is ever used, and every album and artist here is made up."""

import json
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import Any

from helpers_matching import fold

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"
KEY = "sk-ant-test-0123456789abcdefWXYZ"  # a made-up key


class MiniApple:
    """catalog.get_json over a handful of made-up albums. Every song is 1.5 seconds, as the tests' silent files are."""

    def __init__(self) -> None:
        self.collections: dict[int, dict[str, Any]] = {}
        self.songs: dict[int, list[dict[str, Any]]] = {}
        self.urls: list[str] = []

    def add(
        self,
        cid: int,
        name: str,
        artist: str,
        titles: Sequence[str],
        artist_id: int = 0,
        kind: str = "notExplicit",
        explicit: Sequence[str] = (),
        year: int = 2024,
    ) -> None:
        """An album: kind is collectionExplicitness (explicit, cleaned or notExplicit); explicit names the songs Apple
        marks explicit (trackExplicitness: "explicit" in an explicit edition, "cleaned" in a clean one)."""
        artist_id = artist_id or abs(hash(artist)) % 100000 + 5000
        self.collections[cid] = {
            "wrapperType": "collection",
            "collectionType": "Album",
            "collectionId": cid,
            "artistId": artist_id,
            "artistName": artist,
            "collectionName": name,
            "collectionExplicitness": kind,
            "trackCount": len(titles),
            "releaseDate": f"{year}-03-01T08:00:00Z",
            "primaryGenreName": "Pop",
            "collectionViewUrl": f"https://music.example/album/{cid}",
            "artworkUrl100": f"https://img.example/{cid}/100x100bb.jpg",
        }
        mark = {"explicit": "explicit", "cleaned": "cleaned"}.get(kind, "notExplicit")
        self.songs[cid] = [
            {
                "wrapperType": "track",
                "kind": "song",
                "collectionId": cid,
                "trackId": cid * 100 + i,
                "trackName": t,
                "artistName": artist,
                "collectionName": name,
                "trackNumber": i,
                "discNumber": 1,
                "trackTimeMillis": 1500,
                "trackExplicitness": mark if t in explicit else "notExplicit",
            }
            for i, t in enumerate(titles, 1)
        ]

    def __call__(self, url: str, cache_dir: object = None, max_age_days: float = 30, timeout: float = 12) -> dict:
        self.urls.append(url)
        parts = urllib.parse.urlsplit(url)
        p = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        out = self._lookup(p) if parts.path.endswith("/lookup") else self._search(p)
        return {"resultCount": len(out), "results": out}

    def _lookup(self, p: Mapping[str, str]) -> list[dict[str, Any]]:
        ident = int(p["id"])
        if p.get("entity") == "song" and ident in self.collections:
            return [dict(self.collections[ident]), *[dict(s) for s in self.songs[ident][: int(p.get("limit", 50))]]]
        if p.get("entity") == "album":
            return [dict(c) for c in self.collections.values() if c["artistId"] == ident]
        return []

    def _search(self, p: Mapping[str, str]) -> list[dict[str, Any]]:
        words = fold(p.get("term", ""))
        if p.get("entity") == "song":
            rows = [(s, f"{s['trackName']} {s['artistName']}") for ss in self.songs.values() for s in ss]
        else:
            rows = [(c, f"{c['collectionName']} {c['artistName']}") for c in self.collections.values()]
        hay = [(r, fold(text)) for r, text in rows]
        hits = [dict(r) for r, h in hay if words and all(any(t.startswith(w) for t in h) for w in words)]
        return hits[: int(p.get("limit", 50))]

    def lookups_by_id(self) -> list[str]:
        return [u for u in self.urls if "/lookup?" in u and "entity=song" in u]

    def searches(self) -> list[str]:
        return [u for u in self.urls if "/search?" in u]


def verdict(letter: str | None, kind: str = "same", confidence: int = 95, reason: str = "The songs match.") -> dict:
    """One model's answer, as the prompt asks for it."""
    return {"verdict": kind, "candidate": letter, "confidence": confidence, "reason": reason}


class FakeAnthropic:
    """client.post, answering per album from a table: answers[folder name fragment][model] is a verdict() dict, or text
    (sent as it is, for a garbage answer). Every request is kept in .requests as {url, headers, body}. fail: an HTTP
    status to answer every request with, or "network" to raise as an unreachable network does."""

    def __init__(self) -> None:
        self.answers: dict[str, dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.fail: int | str | None = None
        self.tokens = (1200, 300)  # input and output tokens an answer counts

    def models(self) -> list[str]:
        return [r["body"]["model"] for r in self.requests]

    def __call__(self, url: str, headers: dict[str, str], body: bytes, timeout: float = 0) -> tuple[int, bytes]:
        from pomona.plugins.ai_matching import client

        sent = json.loads(body.decode("utf-8"))
        self.requests.append({"url": url, "headers": dict(headers), "body": sent})
        if self.fail == "network":
            raise client.JudgeError("Anthropic can't be reached (URLError)")
        if isinstance(self.fail, int):
            err = {"type": "error", "error": {"type": "api_error", "message": "boom"}}
            return self.fail, json.dumps(err).encode()
        user = sent["messages"][0]["content"]
        m = re.search(r"FOLDER: (.*)", user)
        name = m.group(1) if m else ""
        reply: Any = ""
        for fragment, by_model in self.answers.items():
            if fragment in name and sent["model"] in by_model:
                reply = by_model[sent["model"]]
        text = reply if isinstance(reply, str) else json.dumps(reply)
        blocks = [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": text}]
        data = {
            "type": "message",
            "content": blocks,
            "usage": {"input_tokens": self.tokens[0], "output_tokens": self.tokens[1]},
        }
        return 200, json.dumps(data).encode()
