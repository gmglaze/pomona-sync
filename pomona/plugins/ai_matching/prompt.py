"""The matching prompt: the text its models are given and how their answer is read, exactly as tested on 208 of
the owner's albums (the system prompt is used word for word; a test holds it to that). Tested on 14 Dec 2026, and again
on 15 Dec 2026 when a "mismatch" came to name the album the folder's songs are (Haiku with Sonnet under 80: 123 right
offers, none wrong, no wrong editions, nothing lost the rules had, 17 albums of 208 to Sonnet).

One album at a time: the folder (name, tags and songs) beside Apple's nearest albums with their songs. The judge answers
in JSON with one of four verdicts, the candidate it means and its confidence (0 to 100)."""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Mapping, Sequence

MAX_SONGS = 40  # songs listed per album; a box set's are cut, with how many more there are
LETTERS = "ABCD"
VERDICTS = ("same", "edition", "not_on_apple", "mismatch")

SYSTEM_CONF = """You check music folders against Apple Music's catalogue for a music app.

Each request shows one folder of MP3s from someone's computer (its name, its tags and its songs) and up to four albums from Apple's catalogue that a search found near it. Decide which one of these is true:

- "same": the folder is one of these Apple albums. Apple's album holds most of the folder's songs (titles may differ a little in spelling, capitals, punctuation, "feat." credits or remaster notes; lengths within a few seconds). A few extra songs in the folder (bonus tracks, live or alternate versions) or songs missing from it are fine. When several editions hold the folder's songs, choose the one that holds the most of them, then the one closest to the folder's song count. When Apple has the same edition as an explicit and a clean version with the same songs, choose the explicit one, unless the folder's name, album or song titles say Clean.
- "edition": the folder is one of these albums, but Apple has it only in an edition that lacks a large part of the folder's songs (for example 17 of the folder's 34 songs).
- "not_on_apple": none of the candidates is this folder's album: it is a compilation, DJ pack, chart download, playlist, fan collection, the owner's own mix or working folder, a single song, or simply an album these candidates do not include.
- "mismatch": the folder's name and its tags or songs describe different albums (for example a folder named for one artist holding another artist's songs).

Be strict. Offering the wrong album is much worse than offering none: if you are not sure the candidate is the same album and edition, do not answer "same".

Answer with JSON only, no other text:
{"verdict": "same" | "edition" | "not_on_apple" | "mismatch", "candidate": "A" | "B" | "C" | "D" | null, "confidence": 0 to 100, "reason": "one short sentence"}
"candidate" names the album you mean for "same" and "edition"; for "mismatch", the album the folder's songs are, when one of these is; null otherwise.
"confidence" is how sure you are that your verdict and candidate are right: 95 or more only when the songs leave no doubt, 50 to 80 when it is a judgment call, below 50 when you are guessing."""  # noqa: E501 - the tested prompt, word for word


def _time(s: object) -> str:
    n = round(float(s or 0))  # type: ignore[arg-type]
    return f"{n // 60}:{n % 60:02d}"


def _songs(songs: Sequence[Mapping[str, object]], explicit: bool = False) -> list[str]:
    out = []
    multi = len({s.get("disc") or 0 for s in songs}) > 1
    for s in songs[:MAX_SONGS]:
        disc = f"{s.get('disc')}-" if multi and s.get("disc") else ""
        flag = " [explicit]" if explicit and s.get("explicit") == "explicit" else ""
        flag += " [clean]" if explicit and s.get("explicit") == "cleaned" else ""
        who = f" - {s['artist']}" if s.get("artist") else ""
        out.append(
            f"  {disc}{s.get('n') or '?'}. {s.get('title') or '(no title)'}{who} ({_time(s.get('duration'))}){flag}"
        )
    if len(songs) > MAX_SONGS:
        out.append(f"  ... and {len(songs) - MAX_SONGS} more songs")
    return out


def prompt(folder: str, local: Mapping[str, object], candidates: Sequence[Mapping[str, object]]) -> str:
    """The user message for one album: folder is the folder's name, local its tags (album, album_artist, genre, year)
    and songs, candidates Apple's nearest albums (id, name, artist, year, track_count, explicitness, songs)."""
    songs: Sequence[Mapping[str, object]] = local["songs"]  # type: ignore[assignment]
    lines = [
        f"FOLDER: {folder}",
        f'Tags: album "{local.get("album") or ""}", album artist "{local.get("album_artist") or ""}", '
        f'genre "{local.get("genre") or ""}", year "{local.get("year") or ""}"',
        f"Songs ({len(songs)}):",
        *_songs(songs),
        "",
        "APPLE'S NEAREST ALBUMS:" if candidates else "APPLE'S NEAREST ALBUMS: none found",
    ]
    for letter, c in zip(LETTERS, candidates, strict=False):
        kind = {"explicit": "explicit edition", "cleaned": "clean edition"}.get(str(c.get("explicitness") or ""), "")
        listed: Sequence[Mapping[str, object]] = c.get("songs") or []  # type: ignore[assignment]
        lines.append(
            f'{letter}) "{c.get("name")}" by {c.get("artist")}, {c.get("year") or "year unknown"}, '
            f"{c.get('track_count') or len(listed)} songs{', ' + kind if kind else ''}"
        )
        lines += _songs(listed, explicit=True)
    return "\n".join(lines)


def parse(text: str, candidates: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """{"verdict", "id", "reason", "confidence"?} from a judge's reply; a reply that can't be read is verdict
    "unreadable" (so is "same" that names no candidate). "id" is the candidate's Apple album id."""
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        d = json.loads(m.group()) if m else {}
    except ValueError:
        d = {}
    if not isinstance(d, dict):
        d = {}
    v = str(d.get("verdict") or "").strip().lower()
    if v not in VERDICTS:
        return {"verdict": "unreadable", "id": None, "reason": (text or "")[:200]}
    letter = str(d.get("candidate") or "").strip().upper()[:1]
    cid = None
    if letter and letter in LETTERS and LETTERS.index(letter) < len(candidates):
        cid = candidates[LETTERS.index(letter)]["id"]
    if v in ("same", "edition") and cid is None:
        v = "unreadable" if v == "same" else v
    out: dict[str, object] = {"verdict": v, "id": cid, "reason": str(d.get("reason") or "")[:300]}
    with contextlib.suppress(KeyError, TypeError, ValueError):
        out["confidence"] = max(0, min(100, int(d["confidence"])))
    return out
