"""Apple catalogue lookup for an album (the public iTunes Search API; no account or key).

Finds the album (search, then the artist's full album list, since search can hide explicit editions), matches each
local track by title, duration and track number, and returns Apple's official
titles (in the house style), explicit flags, genre, release year, whether Apple sells both explicit and
clean editions, and any tracks missing from the folder. Responses are cached on disk; any network trouble
returns a result with "ok": False and the uploader carries on with its local rules.
"""

import hashlib
import http.client
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import TypedDict, cast

from . import fsutil
from .models import (
    CatalogCollection,
    CatalogEditions,
    CatalogQuery,
    CatalogResult,
    CatalogSong,
    CatalogSongResult,
    CatalogTrack,
    JSONObject,
)
from .pacing import Spacing

log = logging.getLogger(__name__)

API = "https://itunes.apple.com"
UA = "Pomona/1.0 (+https://github.com/gmglaze/pomona-sync)"
# What fetching a URL with urlopen can raise: no network, a refused connection, a timeout or an HTTP error (each an
# OSError), a URL it can't use (ValueError) and a broken HTTP answer (http.client.HTTPException).
FETCH_ERRORS = (OSError, ValueError, http.client.HTTPException)
FEAT = re.compile(
    r"\s*[\(\[]\s*(feat\.?|ft\.?|featuring|with)\s+[^\)\]]*[\)\]]|\s+(feat\.?|ft\.?|featuring)\s+.*$", re.I
)
EDITION = re.compile(
    r"\s*([\(\[][^\)\]]*(deluxe|edition|version|remaster|expanded|anniversary|bonus|special|explicit|clean)[^\)\]]*[\)\]]"
    r"|\s-\s*(single|ep)$)",
    re.I,
)
MARKER = re.compile(r"\s+(EXPLICIT|CLEAN)\s*$")
# A karaoke, cover, tribute or sound-alike version of a song (they often come first in a song search).
COVER_VERSION = re.compile(
    r"karaoke|originally performed|in the style of|made famous|as performed by|tribute|cover version|"
    r"piano version|instrumental version|lullaby|8-bit|music box|sound-?alike",
    re.I,
)
MIN_GAP = 3.1  # seconds between requests: Apple allows roughly 20 requests a minute
RETRY_WAITS = (5, 15, 30)  # back-off after a rate-limit answer
_spacing = Spacing(MIN_GAP)  # one for Apple, shared by every thread that asks it

AppleItem = JSONObject  # one result of Apple's Search API (an album or a song): Apple's own keys, read with .get()


class _AlbumMatch(TypedDict):
    """What lookup_album adds to its answer when an album matched."""

    collection: CatalogCollection
    editions: CatalogEditions
    tracks: dict[int, CatalogTrack]
    unmatched: list[int]
    missing: list[str]


_Best = tuple[tuple[int, float], AppleItem, list[AppleItem], dict[int, AppleItem]]  # (rank, album, songs, matches)


def _cached(f: Path, max_age_days: float) -> JSONObject | None:
    """The cache entry f if it is younger than max_age_days. None for no entry, an old one, or a damaged one (a write
    cut off part-way, from before entries were written crash-safe): it is looked up again and written whole."""
    try:
        if time.time() - f.stat().st_mtime >= max_age_days * 86400:
            return None
        data = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:  # unreadable, cut off, or not text: a miss
        log.debug("catalogue cache entry %s can't be read (%s: %s); asking again", f.name, type(e).__name__, e)
        return None
    if not isinstance(data, dict):
        log.debug("catalogue cache entry %s is not an answer; asking again", f.name)
        return None
    return data


def get_json(url: str, cache_dir: Path, max_age_days: float = 30, timeout: float = 12) -> JSONObject:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    f = cache_dir / (hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()[:20] + ".json")
    cached = _cached(f, max_age_days)
    if cached is not None:
        return cached
    data: JSONObject
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for wait in (*RETRY_WAITS, None):
        _spacing.wait()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429, 503) or wait is None:
                raise
            time.sleep(wait)  # rate limited: back off and retry
    fsutil.atomic_write_text(f, json.dumps(data))
    return data


def straight(s: str | None) -> str:
    return (s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')  # noqa: RUF001 - the curly quotes it straightens


def _key(s: str | None) -> str:
    s = unicodedata.normalize("NFKC", straight(s)).casefold()
    return re.sub(r"[^\w]+", " ", s).strip()


def title_key(s: str | None) -> str:
    return _key(FEAT.sub("", MARKER.sub("", s or "")))


def album_key(s: str | None) -> str:
    return _key(EDITION.sub("", s or ""))


def art600(url100: object) -> str | None:
    """Apple's 600x600 cover URL from its 100x100 one, or None unless it is https: the caller fetches it with urlopen,
    which would open a file: or ftp: URL just as readily (the answer may also come from the cache folder)."""
    if not isinstance(url100, str) or not url100.lower().startswith("https://"):
        return None
    return url100.replace("100x100bb", "600x600bb")


def house_title(apple_name: str) -> str:
    """Apple's title in house style: straight quotes, '(feat. X)' rather than Apple's '[feat. X]'."""
    t = straight(apple_name)
    return re.sub(r"\[(feat\.|ft\.|featuring|with)\s+([^\]]*)\]", r"(\1 \2)", t, flags=re.I)


def artist_ok(local: str, apple: str) -> bool:
    a, b = _key(local), _key(apple)
    return bool(a and b) and (a == b or a in b or b in a)


def _guests(title: str | None) -> set[str]:
    m = re.search(r"[\(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s+([^\)\]]*)[\)\]]", straight(title or ""), re.I)
    return {_key(x) for x in re.split(r"\s*(?:&|,| and | x )\s*", m.group(1))} if m else set()


def match_tracks(local: Sequence[CatalogQuery], apple: list[AppleItem]) -> dict[int, AppleItem]:
    """local: [{"n", "title", "artist", "duration"}]; apple: song results. -> {local n: apple song}"""
    multi_disc = len({a.get("discNumber", 1) for a in apple}) > 1
    pairs: list[tuple[float, int, int]] = []  # (score, local number, Apple's index)
    for lt in local:
        lguests = {_key(x) for x in re.split(r";|&|,", lt.get("artist") or "")} - {""}
        for j, a in enumerate(apple):
            score = _pair_score(lt, lguests, a, multi_disc)
            if score is not None:
                pairs.append((score, lt["n"], j))
    pairs.sort(reverse=True)
    used_l: set[int] = set()
    used_a: set[int] = set()
    out: dict[int, AppleItem] = {}
    for _score, n, j in pairs:
        if n in used_l or j in used_a:
            continue
        used_l.add(n)
        used_a.add(j)
        out[n] = apple[j]
    return out


def _pair_score(lt: CatalogQuery, lguests: set[str], a: AppleItem, multi_disc: bool) -> float | None:
    """How well a local track and an Apple song match (title most, then length, track number and a shared guest),
    or None when they are too far apart to pair."""
    ts = SequenceMatcher(None, title_key(lt["title"]), title_key(a.get("trackName", ""))).ratio()
    dd = abs((lt.get("duration") or 0) - a.get("trackTimeMillis", 0) / 1000) if lt.get("duration") else 99
    ds = 1.0 if dd <= 2.5 else 0.5 if dd <= 6 else 0.0
    num = 1.0 if (lt["n"] == a.get("trackNumber") and not multi_disc) else 0.0
    guest = 1.0 if _guests(a.get("trackName", "")) & lguests else 0.0
    if ts >= 0.8 or (ts >= 0.5 and ds >= 0.5) or (num and ds == 1.0 and ts >= 0.3):
        return ts * 0.55 + ds * 0.25 + num * 0.1 + guest * 0.1
    return None


def lookup_album(
    album_artist: str, album: str, local: Sequence[CatalogQuery], cache_dir: Path, country: str = "us"
) -> CatalogResult:
    """-> {"ok": bool, "reason", "collection": {...}, "editions": {...}, "tracks": {n: {...}},
    "unmatched": [...], "missing": [...]}"""
    res: CatalogResult = {"ok": False, "reason": None}
    try:
        cands = _search_albums(album_artist, album, cache_dir, country)
        if not cands:
            res["reason"] = "album not found in Apple's catalogue"
            return res
        _add_artist_albums(cands, album_artist, cache_dir, country)
        scored = _score_albums(cands, album, len(local))
        if not scored:
            res["reason"] = "no catalogue album close enough to the album name"
            return res
        c, songs, m = _best_album(scored, local, cache_dir, country)
        if len(m) < max(1, round(0.6 * len(local))):
            res["reason"] = (
                f"only {len(m)} of {len(local)} tracks matched the closest catalogue album ({c.get('collectionName')})"
            )
            return res
        found = _album_result(c, songs, m, scored, local)
        res.update(
            {
                "ok": True,
                "collection": found["collection"],
                "editions": found["editions"],
                "tracks": found["tracks"],
                "unmatched": found["unmatched"],
                "missing": found["missing"],
            }
        )
        return res
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its reason; the album goes on without it
        res["reason"] = f"catalogue lookup unavailable ({type(e).__name__}: {e})"
        log.debug("catalogue lookup of %r: %s", album, res["reason"])
        return res


def _albums_of(results: list[AppleItem], album_artist: str) -> list[AppleItem]:
    """The albums (collections) in an answer that are by this artist."""
    return [
        c for c in results if c.get("wrapperType") == "collection" and artist_ok(album_artist, c.get("artistName", ""))
    ]


def _search_albums(album_artist: str, album: str, cache_dir: Path, country: str) -> dict[int, AppleItem]:
    """collectionId -> album: a search for the artist and the album's name without its edition, else for the name."""
    cands: dict[int, AppleItem] = {}
    for term in (f"{album_artist} {album_key(album) or album}", album):
        q = urllib.parse.urlencode({"term": term, "entity": "album", "country": country, "limit": 50})
        for c in _albums_of(get_json(f"{API}/search?{q}", cache_dir).get("results", []), album_artist):
            cands[c["collectionId"]] = c
        if cands:
            break
    return cands


def _add_artist_albums(cands: dict[int, AppleItem], album_artist: str, cache_dir: Path, country: str) -> None:
    """Search can hide explicit editions; the artist's own album list carries every edition: add those."""
    for aid in {c.get("artistId") for c in cands.values() if c.get("artistId")}:
        q = urllib.parse.urlencode({"id": aid, "entity": "album", "country": country, "limit": 200})
        for c in _albums_of(get_json(f"{API}/lookup?{q}", cache_dir).get("results", []), album_artist):
            cands.setdefault(c["collectionId"], c)


def _score_albums(cands: dict[int, AppleItem], album: str, n_local: int) -> list[tuple[float, AppleItem]]:
    """[(score, album)], best first: names at least 0.6 alike, an exact name ahead, then the closest track count; on
    a tie the explicit edition first."""
    ak = album_key(album)
    scored: list[tuple[float, AppleItem]] = []
    for c in cands.values():
        sim = SequenceMatcher(None, ak, album_key(c.get("collectionName", ""))).ratio()
        if sim < 0.6:
            continue
        exact = _key(album) == _key(c.get("collectionName", ""))
        pref = {"explicit": 0.002, "notExplicit": 0.001}.get(c.get("collectionExplicitness") or "", 0)
        scored.append((sim + 0.15 * exact - 0.005 * abs(c.get("trackCount", 0) - n_local) + pref, c))
    scored.sort(key=lambda x: -x[0])
    return scored


def _best_album(
    scored: list[tuple[float, AppleItem]], local: Sequence[CatalogQuery], cache_dir: Path, country: str
) -> tuple[AppleItem, list[AppleItem], dict[int, AppleItem]]:
    """(album, its songs, {local n: song}) for the best of the top three: the most tracks matched, then the best
    score. Stops at the first that matches every track."""
    best: _Best | None = None
    for s, c in scored[:3]:
        q = urllib.parse.urlencode({"id": c["collectionId"], "entity": "song", "country": country})
        songs = [
            x
            for x in get_json(f"{API}/lookup?{q}", cache_dir).get("results", [])
            if x.get("wrapperType") == "track" and x.get("kind") == "song"
        ]
        m = match_tracks(local, songs)
        rank = (len(m), s)
        if best is None or rank > best[0]:
            best = (rank, c, songs, m)
        if len(m) == len(local):
            break  # every track matched the closest album: done
    (_, _), c, songs, m = cast(_Best, best)  # set: lookup_album never asks with nothing scored
    return c, songs, m


def _album_result(
    c: AppleItem,
    songs: list[AppleItem],
    m: dict[int, AppleItem],
    scored: list[tuple[float, AppleItem]],
    local: Sequence[CatalogQuery],
) -> _AlbumMatch:
    """The matched album as lookup_album returns it. Apple sells a clean edition too when another album of the same
    name is, or a song of this one is, "cleaned"."""
    same = [x for _, x in scored if album_key(x.get("collectionName", "")) == album_key(c.get("collectionName", ""))]
    kinds = {x.get("collectionExplicitness") for x in same} | {
        "cleaned" for a in songs if a.get("trackExplicitness") == "cleaned"
    }
    return {
        "collection": {
            "id": c["collectionId"],
            "name": c.get("collectionName"),
            "artist": c.get("artistName"),
            "genre": c.get("primaryGenreName"),
            "year": (c.get("releaseDate") or "")[:4] or None,
            "explicitness": c.get("collectionExplicitness"),
            "songs": len(songs),
            "url": c.get("collectionViewUrl"),
            "artwork600": art600(c.get("artworkUrl100")),
        },
        "editions": {"explicit": "explicit" in kinds, "clean": "cleaned" in kinds},
        "tracks": {
            n: {
                "apple_number": a.get("trackNumber"),
                "apple_title": a.get("trackName"),
                "title": house_title(a.get("trackName", "")),
                "explicit": a.get("trackExplicitness"),
                "explicit_original": a.get("trackExplicitness") in ("explicit", "cleaned"),
                "duration": round(a.get("trackTimeMillis", 0) / 1000, 1),
            }
            for n, a in m.items()
        },
        "unmatched": [lt["n"] for lt in local if lt["n"] not in m],
        "missing": [
            f"{a.get('trackNumber'):02d}. {house_title(a.get('trackName', ''))}" for a in songs if a not in m.values()
        ],
    }


def lookup_tracks(local: Sequence[CatalogQuery], cache_dir: Path, country: str = "us") -> CatalogResult:
    """Track-by-track lookup for folders that are not one catalogue album (download batches, chart drops).
    Titles are only taken when they agree with the local title apart from case, punctuation and the feat. credit."""
    res: CatalogResult = {"ok": False, "reason": None, "mode": "tracks", "tracks": {}, "unmatched": []}
    try:
        for lt in local:
            artist = re.split(r";|&|,| x | feat\.? ", lt.get("artist") or "", flags=re.I)[0].strip()
            q = urllib.parse.urlencode(
                {"term": f"{artist} {title_key(lt['title'])}", "entity": "song", "country": country, "limit": 25}
            )
            songs = [
                s
                for s in get_json(f"{API}/search?{q}", cache_dir).get("results", [])
                if s.get("kind") == "song"
                and artist_ok(artist, s.get("artistName", ""))
                and title_key(s.get("trackName", "")) == title_key(lt["title"])
                and (not lt.get("duration") or abs(lt["duration"] - s.get("trackTimeMillis", 0) / 1000) <= 6)
            ]
            if not songs:
                res["unmatched"].append(lt["n"])
                continue
            kinds = {s.get("trackExplicitness") for s in songs}
            pick = next((s for s in songs if s.get("trackExplicitness") == "explicit"), songs[0])
            res["tracks"][lt["n"]] = {
                "apple_title": pick.get("trackName"),
                "title": house_title(pick.get("trackName", "")),
                "explicit": pick.get("trackExplicitness"),
                "explicit_original": bool(kinds & {"explicit", "cleaned"}),
                "both_editions": "cleaned" in kinds or {"explicit", "notExplicit"} <= kinds,
                "genre": pick.get("primaryGenreName"),
                "album": pick.get("collectionName"),
                "artwork600": art600(pick.get("artworkUrl100")),
            }
        res["ok"] = bool(res["tracks"])
        if not res["ok"]:
            res["reason"] = "no tracks found in Apple's catalogue"
        return res
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its reason; the album goes on without it
        res["reason"] = f"catalogue lookup unavailable ({type(e).__name__}: {e})"
        log.debug("catalogue lookup of %d single track(s): %s", len(local), res["reason"])
        return res


def _cover_version(s: AppleItem) -> bool:
    return any(COVER_VERSION.search(str(s.get(k) or "")) for k in ("trackName", "collectionName", "artistName"))


def lookup_song(
    artist: str, title: str, cache_dir: Path, country: str = "us", duration: float | None = None
) -> CatalogSongResult:
    """The original song: a song by this artist whose name is this title (the feat. credit and an EXPLICIT / CLEAN
    marker aside), never a karaoke, cover or tribute version. The explicit edition when Apple has both; with a
    duration, the closest in length first. Its trackExplicitness is Apple's own explicit flag. Cached like every
    catalogue answer; any network trouble is a result with "ok": False and the reason."""
    res: CatalogSongResult = {"ok": False, "reason": None}
    try:
        q = urllib.parse.urlencode(
            {"term": f"{artist} {title_key(title)}", "entity": "song", "country": country, "limit": 25}
        )
        songs = [
            s
            for s in get_json(f"{API}/search?{q}", cache_dir).get("results", [])
            if s.get("kind") == "song"
            and artist_ok(artist, s.get("artistName", ""))
            and title_key(s.get("trackName", "")) == title_key(title)
            and not _cover_version(s)
        ]
        if not songs:
            res["reason"] = "no song of that name by that artist in Apple's catalogue"
            return res

        def rank(s: AppleItem) -> tuple[int, float]:
            far = abs(duration - s.get("trackTimeMillis", 0) / 1000) if duration else 0.0
            return (0 if s.get("trackExplicitness") == "explicit" else 1, far)

        pick = min(songs, key=rank)
        song: CatalogSong = {
            "track_id": pick.get("trackId"),
            "collection_id": pick.get("collectionId"),
            "title": house_title(pick.get("trackName", "")),
            "artist": pick.get("artistName"),
            "album": pick.get("collectionName"),
            "explicitness": pick.get("trackExplicitness"),
            "clean_edition": any(s.get("trackExplicitness") == "cleaned" for s in songs),
            "duration": round(pick.get("trackTimeMillis", 0) / 1000, 1) or None,
            "artwork600": art600(pick.get("artworkUrl100")),
        }
        res.update({"ok": True, "song": song})
        return res
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its reason; the scan goes on without it
        res["reason"] = f"catalogue lookup unavailable ({type(e).__name__}: {e})"
        log.debug("catalogue lookup of one song: %s", res["reason"])
        return res
