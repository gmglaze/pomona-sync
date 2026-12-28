"""Lyrics-first explicit screen: look up a track's published lyrics (lrclib.net, free, no key) and COUNT strong and
mild words. Only the counts and word labels are returned or cached; the lyrics themselves are never stored,
printed or logged.

A song's lyrics are counted for the English words and, when they are in another language Pomona knows words of
(languages.language_of), that language's words (languages.py, the one place those are listed). The result says which
language they are in (28 Dec 2026).

A word that is also a common name (the d-word "Dick", the cock word "Cock" as in Cock Robin) is not counted when the
lyrics write it as a name: capitalised, not the first word of its line, and not right after a sentence end (18 Dec
2026: a spoken list of names at the end of a Christmas song held "Dick" and stopped a whole album's import). The same
rule, in is_name(), decides the explicit pipeline's lyric map (explicit/reference.py). Results cached before that
change hold the old counts, so a cache entry carries a version (RESULT_VERSION) and one without it is looked up again.

A hit is a reason to run the explicit-audio-cleaner detector, not proof: remixes and radio edits differ from the
published lyrics, and published lyrics can be incomplete. Apple's flag and this screen are both signals.

Lyrics of new songs are posted in the days after a release, so "nothing found" is kept for NOT_FOUND_DAYS only; and a
song under a joint credit ("A Et B") is often posted under one of the artists, so those are tried too (26 Dec 2026).
"""

import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

from ...core import catalog, fsutil
from ...core.models import JSONObject, LyricLines, LyricsCounts, LyricsResult
from ...core.pacing import Spacing
from . import languages

log = logging.getLogger(__name__)  # what went wrong, never the lyrics

API = "https://lrclib.net/api"
CACHE_DAYS = 30  # an entry older than this is fetched again (and housekeeping deletes it)
NOT_FOUND_DAYS = 3  # an entry that found nothing is fetched again this soon (26 Dec 2026)
JOINT_TRIED = 2  # how many artists of a joint credit are tried one at a time when the credit finds nothing
UA = "Pomona/1.0 (+https://github.com/gmglaze/pomona-sync)"

STRONG = {
    "f-word": r"f+u+c+k\w*|motherf\w*|mothaf\w*",
    "s-word": r"sh[i1]t\w*|bullsh[i1]t\w*",
    "b-word": r"b[i1]tch\w*",
    "n-word": r"n[i1]gg(a|ah|as|az|uh|uhs|er|ers|ez)\b|n[i1]g(a|ah|as|az)\b|n[i1]kk(a|as|az)\b",  # as the scan's
    "c-word": r"c[u]nt\w*",
    "p-word": r"puss(y|ies)\b",
    "d-word": r"d[i1]ck(s|head)?\b",
    "cock": r"cock(s|sucker)?\b",
    "whore": r"wh[o0]re\w*|\bhoes?\b|\bslut\w*",
    "asshole": r"assholes?\b",
    "ko-strong": r"씨발|시발|씨바|개새끼|좆|병신",
}
MILD = {
    "damn": r"(god)?damn\w*",
    "hell": r"\bhell\b",
    "ass": r"\bass\b",
    "piss": r"\bpiss\w*",
    "ko-mild": r"존나|지랄",
}
NAME_LABELS = ("d-word", "cock")  # the counted labels whose words are also names
_NAMES = {"dick", "dicks", "cock", "cocks"}  # the plain forms; "Dickhead" and the rest are never names
# 2, 18 Dec 2026: names no longer counted. 3, 28 Dec 2026: the lyrics' language and its words. An entry of an older
# version is a miss
RESULT_VERSION = 3
_QUOTES = "\"')]}([{" + chr(0x201C) + chr(0x201D) + chr(0x2018) + chr(0x2019) + chr(0xAB) + chr(0xBB)  # either side
_RX = {k: re.compile(r"(?<![\w])(" + v + r")", re.I) for k, v in {**STRONG, **MILD}.items()}
_spacing = Spacing(1.0)  # a second between requests to lrclib, shared by every thread that asks it


def unknown_words(r: LyricsResult) -> bool:
    """Whether lyrics found say nothing: they are in a language Pomona has no words for, and nothing in them is a
    strong English word."""
    return bool(r.get("found")) and not r.get("strong") and languages.without_words(r.get("lang"))


def is_name(word: str, before: str) -> bool:
    """Whether a listed word that is also a common name is one here: written capitalised (first letter upper case,
    the rest lower case), not the first word of its line, and not right after a sentence end (quotes and brackets
    either side of the end are ignored). `before` is the line's text before the word. Pure; nothing is kept."""
    w = re.sub(r"^\W+|\W+$", "", word)
    if not re.fullmatch(r"[A-Z][a-z]+", w) or w.lower() not in _NAMES:
        return False
    lead = before.strip()
    if not re.search(r"\w", lead):
        return False  # the first word of its line
    return not lead.rstrip(_QUOTES + " ").endswith((".", "!", "?"))


def _count(label: str, rx: re.Pattern[str], text: str) -> int:
    """How many words of a label the text has; for the labels that are also names, names are not counted."""
    if label not in NAME_LABELS:
        return len(rx.findall(text))
    n = 0
    for line in text.splitlines():
        n += sum(1 for m in rx.finditer(line) if not is_name(m.group(1), line[: m.start()]))
    return n


def scan(text: str) -> LyricsCounts:
    counts = {k: _count(k, rx, text or "") for k, rx in _RX.items()}
    strong, mild = sum(counts[k] for k in STRONG), sum(counts[k] for k in MILD)
    labels = {k for k, n in counts.items() if n}
    lang = languages.language_of(text or "")
    for label, (cls, n) in languages.count(text or "", lang or "").items():
        labels.add(label)
        if cls == "strong":
            strong += n
        else:
            mild += n
    return {"strong": strong, "mild": mild, "labels": sorted(labels), "lang": lang}


def _get(url: str, timeout: float = 12) -> Any:  # lrclib's JSON: an object (/get) or a list (/search)
    _spacing.wait()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _short(title: str) -> str:
    t = re.sub(r"\s*[\(\[]\s*(feat\.?|ft\.?|featuring|with)\s+[^\)\]]*[\)\]]", "", title or "", flags=re.I)
    return re.sub(r"\s+(EXPLICIT|CLEAN)\s*$", "", t).strip()


def _cached(f: Path) -> LyricsResult | None:
    """The cache entry f if it is younger than CACHE_DAYS, or NOT_FOUND_DAYS for one that found nothing. None for no
    entry, an old one, or a damaged one (a write cut off part-way, from before entries were written crash-safe): the
    song is looked up again and the entry written whole, instead of the check failing until the entry expired."""
    try:
        age = time.time() - f.stat().st_mtime
        if age >= CACHE_DAYS * 86400:
            return None
        cached = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:  # unreadable, cut off, or not text: a miss
        log.debug("lyrics cache entry %s can't be read (%s: %s); looking it up again", f.name, type(e).__name__, e)
        return None
    if not isinstance(cached, dict) or "found" not in cached:
        log.debug("lyrics cache entry %s is not a result; looking it up again", f.name)
        return None
    if not cached["found"] and age >= NOT_FOUND_DAYS * 86400:
        return None
    if cached.get("v") != RESULT_VERSION:
        log.debug("lyrics cache entry %s is from an older version of the count; looking it up again", f.name)
        return None
    return cast(LyricsResult, cached)  # a result this module wrote (checked above)


def _entry(artist: str, title: str, duration: float, cache_dir: Path) -> Path:
    """The cache file of a song's result (by its artist, short title and length in whole seconds)."""
    key = hashlib.sha1(
        f"{artist}|{_short(title)}|{round(duration or 0)}".lower().encode(), usedforsecurity=False
    ).hexdigest()[:20]
    return Path(cache_dir) / f"lyr_{key}.json"


def cached(artist: str, title: str, duration: float, cache_dir: Path) -> LyricsResult | None:
    """A song's result as check() last found it, without asking lrclib: None when it hasn't been looked up (or the
    entry is too old: CACHE_DAYS, or NOT_FOUND_DAYS for one that found nothing).
    For the window's song lists, which show what is known at once (5 Dec 2026)."""
    return _cached(_entry(artist, title, duration, cache_dir))


def check(
    artist: str, title: str, album: str | None, duration: float, cache_dir: Path, fresh: bool = False
) -> LyricsResult:
    """-> {"found", "instrumental", "strong", "mild", "labels", "match"}; never the lyrics. A kept result is given
    without asking again (fresh: ask anyway; the answer is kept as always). A joint credit that finds nothing is tried
    under its first artists (_find_credit)."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    f = _entry(artist, title, duration, cache_dir)
    cached = None if fresh else _cached(f)
    if cached is not None:
        return cached
    out: LyricsResult = {
        "found": False,
        "instrumental": False,
        "strong": 0,
        "mild": 0,
        "labels": [],
        "lang": None,
        "match": None,
        "v": RESULT_VERSION,
    }
    try:
        hit = _find_credit(artist, title, album, duration)
        if hit:
            counts = scan(hit.get("plainLyrics") or "")
            out.update(
                {
                    "found": bool(hit.get("plainLyrics")) or bool(hit.get("instrumental")),
                    "instrumental": bool(hit.get("instrumental")),
                    "match": {
                        "id": hit.get("id"),
                        "track": hit.get("trackName"),
                        "album": hit.get("albumName"),
                        "duration": hit.get("duration"),
                    },
                    "strong": counts["strong"],
                    "mild": counts["mild"],
                    "labels": counts["labels"],
                    "lang": counts["lang"],
                }
            )
        fsutil.atomic_write_text(f, json.dumps(out))
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its error; the album goes on without it
        out["error"] = f"{type(e).__name__}: {e}"  # not cached, so it is retried next time
        log.debug("lyrics lookup for %r: %s", title, out["error"])
    return out


def _has_words(hit: JSONObject | None) -> bool:
    return bool(hit and (hit.get("plainLyrics") or hit.get("instrumental")))


def _find_credit(artist: str, title: str, album: str | None, duration: float | None) -> JSONObject | None:
    """_find under the credit as it is; when that finds no lyrics and it names several artists, under the first
    JOINT_TRIED of them one at a time (lrclib has a new joint album's song under one artist)."""
    hit = _find(artist, title, album, duration)
    names = catalog.artists_of(artist)
    if _has_words(hit) or len(names) < 2:
        return hit
    for name in names[:JOINT_TRIED]:
        other = _find(name, title, album, duration)
        if _has_words(other):
            return other
    return hit


def _find(artist: str, title: str, album: str | None, duration: float | None) -> JSONObject | None:
    """lrclib's entry for a song: the exact one (/get), else the closest in length from a search, each tried with
    the title and then with the title before its first bracket."""
    names = [_short(title)]
    if " (" in names[0]:
        names.append(names[0].split(" (")[0])
    hit: JSONObject | None = None
    for name in names:
        q: dict[str, str | int] = {"artist_name": artist, "track_name": name}
        if album:
            q["album_name"] = album
        if duration:
            q["duration"] = round(duration)
        hit = _get(f"{API}/get?{urllib.parse.urlencode(q)}")
        if not hit:
            rows: list[JSONObject] = (
                _get(f"{API}/search?{urllib.parse.urlencode({'artist_name': artist, 'track_name': name})}") or []
            )
            rows = [r for r in rows if r.get("plainLyrics") or r.get("instrumental")]
            if duration:
                rows = [r for r in rows if abs((r.get("duration") or 0) - duration) <= 6]
            hit = min(rows, key=lambda r: abs((r.get("duration") or 0) - (duration or 0))) if rows else None
        if hit:
            break
    return hit


def lines(artist: str, title: str, album: str | None = None, duration: float | None = None) -> LyricLines:
    """The published lyrics' lines, for the explicit pipeline (explicit/reference.py), which turns them at once into
    masked counts and alignment keys and lets them go. Never cached here, and never stored, shown or logged by the
    caller either. A failure is an error, as in check()."""
    out: LyricLines = {"found": False, "instrumental": False, "lines": []}
    try:
        hit = _find_credit(artist, title, album, duration)
        if hit:
            text = hit.get("plainLyrics") or ""
            out["found"] = bool(text) or bool(hit.get("instrumental"))
            out["instrumental"] = bool(hit.get("instrumental"))
            out["lines"] = str(text).splitlines()
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its error; the scan goes on without it
        out["error"] = f"{type(e).__name__}: {e}"
        log.debug("lyrics lookup for %r: %s", title, out["error"])
    return out
