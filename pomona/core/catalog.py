"""Apple catalogue lookup for an album (the public iTunes Search API; no account or key).

Finds the album (search, then the artist's full album list, since search can hide explicit editions), matches each
local track by title, duration and track number, and returns Apple's official
titles (in the house style), explicit flags, genre, release year, whether Apple sells both explicit and
clean editions, and any tracks missing from the folder. Responses are cached on disk; any network trouble
returns a result with "ok": False and the uploader carries on with its local rules.

Apple's album search misses some albums its store sells (seen on 1 Dec 2026 on a 2014 deluxe edition: the album
search answered nothing in the US store, while a song search and the artist's album list both had it). When the
album search finds nothing close, a song search for the artist and the album's name gives the albums of the songs it
finds, and failing that the artist's own album list does (found_by says which). When the album still isn't found,
lookup_album_tracks looks up each track on its own and keeps only the confident matches.

Last of all (14 Dec 2026), for an album sold under other artists than its files name (a classical recording tagged with
its composer, a soundtrack of many artists): the album's name alone, the performers the folder names, "Various
Artists", and a candidate counts only when its songs match strongly, by title and length (found_by says so).

Joint albums (26 Dec 2026: a French rap album released the day before wasn't found): two credits name the same artists
when they have the same parts, however they are joined ("A Et B", "A & B"; same_artists), and when the artist routes
find nothing for a joint credit, the album list of each of its first artists is read, since Apple's search has a new
album later than its artists' lists do (found_by "joint artists").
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
from contextvars import ContextVar
from difflib import SequenceMatcher
from pathlib import Path
from typing import TypedDict, cast

from . import fsutil
from .models import (
    CatalogCollection,
    CatalogEditions,
    CatalogHints,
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
# An edition named after the album without brackets ("Fever XXV Anniversary Edition", "Lover Deluxe Edition"): the
# album key leaves it out as it leaves out a bracketed one, so the folder's name matches Apple's "Fever (XXV Edition)"
# (13 Dec 2026: the album was not found, scored 0.29 against Apple's own). A Roman numeral counts in capitals only.
TRAILING_EDITION = re.compile(
    r"\s+(?:-\s*)?(?:(?:\d+(?:st|nd|rd|th)?|(?-i:[IVXLC]{2,6})|anniversary|deluxe|super|expanded|special|limited|"
    r"collector'?s|bonus|tracks?|platinum|tour|remastered|legacy|complete|definitive)\s+)*"
    r"(?:edition|version|deluxe|reissue|remaster(?:ed)?)\s*$",
    re.I,
)
# A soundtrack's own label, which Apple's name for the album may or may not carry ("(Original Soundtrack)", "[OST]",
# "Seoul Busters OST"): left out of the name an album is found by, as an edition is (14 Dec 2026)
SOUNDTRACK = re.compile(
    r"\s*[\(\[]\s*(?:the\s+)?(?:original\s+(?:motion\s+picture\s+|movie\s+|tv\s+|game\s+|series\s+)?soundtrack|"
    r"music\s+from\s+the\s+(?:original\s+)?(?:motion\s+picture|movie|film)|ost)\s*[\)\]]"
    r"|\s+(?:original\s+(?:motion\s+picture\s+)?soundtrack|ost)\s*$",
    re.I,
)
MARKER = re.compile(r"\s+(EXPLICIT|CLEAN)\s*$")
# A karaoke, cover, tribute or sound-alike version of a song (they often come first in a song search).
COVER_VERSION = re.compile(
    r"karaoke|originally performed|in the style of|made famous|as performed by|tribute|cover version|"
    r"piano version|instrumental version|lullaby|8-bit|music box|sound-?alike",
    re.I,
)
VARIOUS_ARTISTS = "Various Artists"
MIN_GAP = 3.1  # seconds between requests: Apple allows roughly 20 requests a minute
RETRY_WAITS = (5, 15, 30)  # back-off after a rate-limit answer
_spacing = Spacing(MIN_GAP)  # one for Apple, shared by every thread that asks it
NAME_CLOSE = 0.6  # how alike (0 to 1) an album's name must be to the folder's to be a candidate
LOOSE_CLOSE = 0.4  # the same, for the last routes (an album under other artists), whose songs must then match strongly
SONG_LIMIT = 200  # the most songs asked of an album (Apple gives 50 when no limit is said)
LOOSE_TOP = 3  # how many such candidates have their songs looked up
STRONG_SHARE = 0.8  # of the folder's songs, and of the album's, that must match strongly for such a candidate
FRESH_AFTER_DAYS = 7  # a lookup that failed on kept answers is asked again with fresh ones at most this often per album
SURE_SECONDS = 4.0  # a track looked up on its own: Apple's length within this many seconds of the file's
# The ways several artists are named in one artist field ("A & B", "A, B", "A x B", "A vs. B", "A feat. B")
ARTIST_SEPARATORS = re.compile(r"\s*(?:&|,|;|\band\b|\bx\b|\bvs\.?|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b)\s*", re.I)

# The same in other languages ("A Et B", "A y B", "A e B", "A und B"), only as words of their own, so "E-40" and
# "Et Cetera" stay whole (artists_of; not part of ARTIST_SEPARATORS, which names in one field are split by everywhere)
_AND_WORDS = re.compile(r"\s+(?:et|y|e|und)\s+", re.I)
_TIGHT_AMP = re.compile(r"(?<=[^\W_])&(?=[^\W_])")  # "Y&T" is one name
JOINT_TRIED = 3  # how many artists of a joint credit have their album lists read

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


# What a lookup is doing now, for the retry with fresh answers (lookup_album): whether it asks for answers kept
# on disk or fresh ones, and how many of its answers came from what was kept. Per thread of work (a context), since
# the import and the ready check each look albums up on threads of their own.
_fresh: ContextVar[bool] = ContextVar("catalog_fresh", default=False)
_kept_answers: ContextVar[list[float] | None] = ContextVar("catalog_kept_answers", default=None)


def note_cache_hit(written: float = 0.0) -> None:
    """Counts an answer taken from the kept ones, for the lookup running in this context (if one counts): one written
    (at time written) before the lookup began, not one this lookup itself asked for a moment ago."""
    if (hits := _kept_answers.get()) is not None and written < hits[0]:
        hits.append(written)


def _get(url: str, cache_dir: Path) -> JSONObject:
    """get_json for the lookup running now: its kept answers, or (the retry) none of them. Called with the two
    arguments alone while kept answers are fine, as the tests' stand-ins for get_json take them."""
    return get_json(url, cache_dir, 0) if _fresh.get() else get_json(url, cache_dir)


def get_json(url: str, cache_dir: Path, max_age_days: float = 30, timeout: float = 12) -> JSONObject:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    f = cache_dir / (hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()[:20] + ".json")
    cached = _cached(f, max_age_days)
    if cached is not None:
        note_cache_hit(f.stat().st_mtime)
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


def match_key(s: str | None) -> str:
    """An album's name as Apple's albums are matched to it: album_key, and an edition named without brackets left out
    too ("Fever XXV Anniversary Edition" as "fever", like Apple's "Fever (XXV Edition)"; "Purple Rain Deluxe -
    Expanded Edition" as "purple rain"). A soundtrack's label ("(Original Soundtrack)", "OST") goes too. Only for
    finding the album on Apple: whether an album is on the iPod already still tells "Fever XXV Anniversary Edition"
    from "Fever" (album_key). A name that is only an edition word stays itself."""
    base = EDITION.sub("", s or "")
    for _ in range(2):
        base = TRAILING_EDITION.sub("", base) or base
    base = SOUNDTRACK.sub("", base) or base
    return _key(base)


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


def artists_of(credit: str | None) -> list[str]:
    """The artists of a joint credit, in order: split on ARTIST_SEPARATORS and on the words et, y, e and und with
    space on both sides. An "&" with no space around it is part of a name ("Y&T"). Empty parts are dropped."""
    held = _TIGHT_AMP.sub("\x00", credit or "")
    parts = (p for whole in _AND_WORDS.split(held) for p in ARTIST_SEPARATORS.split(whole))
    return [p.replace("\x00", "&").strip() for p in parts if p.strip()]


def _parts(credit: str) -> set[str]:
    return {k for a in artists_of(credit) if (k := _key(a))}


def same_artists(local: str, apple: str) -> bool:
    """Whether two credits name the same artists: artist_ok, or the same parts however they are joined."""
    return artist_ok(local, apple) or (bool(_parts(local)) and _parts(local) == _parts(apple))


def _some_of(credit: str, apple: str) -> bool:
    """Whether apple credits only some of a joint credit's artists (one of them alone, say)."""
    return _parts(apple) < _parts(credit)


def _guests(title: str | None) -> set[str]:
    m = re.search(r"[\(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s+([^\)\]]*)[\)\]]", straight(title or ""), re.I)
    return {_key(x) for x in re.split(r"\s*(?:&|,| and | x )\s*", m.group(1))} if m else set()


def track_keys(local: Sequence[CatalogQuery]) -> list[int]:
    """The key of each local song in match_tracks' answer: its track number, or its place in the list (1, 2, ...) when
    the numbers repeat (a second disc numbered 1 on; 14 Dec 2026), so no song is dropped for sharing a number."""
    numbers = [lt["n"] for lt in local]
    return numbers if len(set(numbers)) == len(numbers) else list(range(1, len(numbers) + 1))


def match_tracks(local: Sequence[CatalogQuery], apple: list[AppleItem], strict: bool = False) -> dict[int, AppleItem]:
    """local: [{"n", "title", "artist", "duration"}]; apple: song results. -> {local key: apple song}, the key being
    the song's number (track_keys: its place when the numbers repeat). strict: only a title that is alike and a length
    that is, as for an album found under other artists (_strong_pair), where a track number says nothing."""
    keys = track_keys(local)
    multi_disc = len({a.get("discNumber", 1) for a in apple}) > 1
    pairs: list[tuple[float, int, int]] = []  # (score, local index, Apple's index)
    for i, lt in enumerate(local):
        lguests = {_key(x) for x in re.split(r";|&|,", lt.get("artist") or "")} - {""}
        for j, a in enumerate(apple):
            score = _strong_pair(lt, a) if strict else _pair_score(lt, lguests, a, multi_disc)
            if score is not None:
                pairs.append((score, i, j))
    pairs.sort(reverse=True)
    used_l: set[int] = set()
    used_a: set[int] = set()
    out: dict[int, AppleItem] = {}
    for _score, i, j in pairs:
        if i in used_l or j in used_a:
            continue
        used_l.add(i)
        used_a.add(j)
        out[keys[i]] = apple[j]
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


def _strong_pair(lt: CatalogQuery, a: AppleItem) -> float | None:
    """The score of a local track and an Apple song that are surely the same recording: a title that is alike, and a
    length within 6 seconds or 3 percent (a long movement's length differs by a few seconds between a rip and the
    store), or the title alone when the file has no length. None otherwise. 14 Dec 2026: a classical album's other
    pairing, or another pianist's, has titles as alike as this and different lengths."""
    ts = SequenceMatcher(None, title_key(lt["title"]), title_key(a.get("trackName", ""))).ratio()
    have = lt.get("duration") or 0
    dd = abs(have - a.get("trackTimeMillis", 0) / 1000) if have else 0
    if ts < (0.6 if have else 0.8) or dd > max(6.0, 0.03 * have):
        return None
    return ts * 0.7 + (1 - min(dd / max(6.0, 0.03 * have), 1)) * 0.3


def unavailable(cat: CatalogResult) -> bool:
    """Whether the catalogue could not be asked at all (no network, an error): not an answer about the album."""
    return (cat["reason"] or "").startswith("catalogue lookup unavailable")


def lookup_album(
    album_artist: str,
    album: str,
    local: Sequence[CatalogQuery],
    cache_dir: Path,
    country: str = "us",
    hints: CatalogHints | None = None,
    fresh: bool = False,
) -> CatalogResult:
    """-> {"ok": bool, "reason", "collection": {...}, "editions": {...}, "tracks": {n: {...}},
    "unmatched": [...], "missing": [...], "found_by"}. hints: what else says who made the album (the performers its
    folder names), for the last routes. An album not found from answers kept on disk (they are kept 30 days) is asked
    for again with fresh answers, at most once a week for the album and only when some answer was a kept one, so
    an album Apple has listed since is found without waiting out the 30 days (14 Dec 2026: Tori Amos's Embers
    Edition was listed after the answers on the owner's PC were kept); an album that is found, or whose answers are
    all fresh, costs no more requests than before. fresh: fresh answers from the start (a later look at an album
    nothing could check: the Explicit content plugin, 26 Dec 2026)."""
    if fresh:
        asked_fresh = _fresh.set(True)
        try:
            return _lookup_album(album_artist, album, local, cache_dir, country, hints or {})
        finally:
            _fresh.reset(asked_fresh)
    hits: list[float] = [time.time()]  # when the lookup began, then the times the answers it was given were kept
    token = _kept_answers.set(hits)
    try:
        res = _lookup_album(album_artist, album, local, cache_dir, country, hints or {})
        if res["ok"] or unavailable(res) or len(hits) < 2 or not _fresh_due(cache_dir, album_artist, album):
            return res
        retry = _fresh.set(True)
        try:
            again = _lookup_album(album_artist, album, local, cache_dir, country, hints or {})
        finally:
            _fresh.reset(retry)
        return again if again["ok"] or unavailable(again) else res
    finally:
        _kept_answers.reset(token)


def lookup_album_by_id(
    album_id: int, local: Sequence[CatalogQuery], cache_dir: Path, country: str = "us"
) -> CatalogResult:
    """The same answer as lookup_album gives, for an album already chosen (a matching plugin's, 14 Dec 2026): that album
    looked up by its id (its songs with limit 200) and the folder's songs matched to it, with no search. Its other
    editions are read from its artist's album list, as the search would have found them. Not ok when Apple has no such
    album, lists no songs for it, or fewer than 60% of the folder's songs match it: the caller keeps the rules' answer.
    found_by is "album id"."""
    res: CatalogResult = {"ok": False, "reason": None}
    try:
        q = urllib.parse.urlencode({"id": album_id, "entity": "song", "country": country, "limit": SONG_LIMIT})
        results = _get(f"{API}/lookup?{q}", cache_dir).get("results", [])
        songs = [x for x in results if x.get("wrapperType") == "track" and x.get("kind") == "song"]
        own = [x for x in results if x.get("wrapperType") == "collection" and x.get("collectionId") == album_id]
        if not own:
            res["reason"] = f"Apple has no album {album_id}"
            return res
        c = own[0]
        if not songs:
            res["reason"] = f"Apple lists no songs for it ({c.get('collectionName')})"
            return res
        m = match_tracks(local, songs)
        if len(m) < max(1, round(0.6 * len(local))):
            res["reason"] = f"only {len(m)} of {len(local)} tracks matched the chosen album ({c.get('collectionName')})"
            return res
        editions: dict[int, AppleItem] = {}
        _add_artist_albums(editions, str(c.get("artistName") or ""), cache_dir, country, ids=[c.get("artistId")])
        same = [
            x
            for x in editions.values()
            if match_key(x.get("collectionName", "")) == match_key(c.get("collectionName", ""))
        ]
        found = _album_result(
            c, songs, m, [(1.0, c), *((0.9, x) for x in same if x["collectionId"] != album_id)], local
        )
        res.update(
            {
                "ok": True,
                "collection": found["collection"],
                "editions": found["editions"],
                "tracks": found["tracks"],
                "unmatched": found["unmatched"],
                "missing": found["missing"],
                "found_by": "album id",
            }
        )
        return res
    except Exception as e:  # noqa: BLE001 - as lookup_album: any failure is its reason; the caller keeps the rules' answer
        res["reason"] = f"catalogue lookup unavailable ({type(e).__name__}: {e})"
        log.debug("catalogue lookup of album %s: %s", album_id, res["reason"])
        return res


def _fresh_due(cache_dir: Path, album_artist: str, album: str) -> bool:
    """Whether this album may be asked for again with fresh answers now (not within FRESH_AFTER_DAYS of the last
    time); says so for the time being, as the retry is made right after."""
    stamp = Path(cache_dir) / (
        "fresh-"
        + hashlib.sha1(f"{_key(album_artist)}|{match_key(album)}".encode(), usedforsecurity=False).hexdigest()[:20]
    )
    try:
        if time.time() - stamp.stat().st_mtime < FRESH_AFTER_DAYS * 86400:
            return False
    except FileNotFoundError:
        pass
    except OSError as e:  # unreadable: no retry now rather than one on every look
        log.debug("fresh-answer stamp %s can't be read (%s)", stamp.name, e)
        return False
    try:
        fsutil.atomic_write_text(stamp, "")
    except OSError as e:
        log.debug("fresh-answer stamp %s can't be written (%s)", stamp.name, e)
        return False
    return True


def _lookup_album(
    album_artist: str,
    album: str,
    local: Sequence[CatalogQuery],
    cache_dir: Path,
    country: str,
    hints: CatalogHints,
) -> CatalogResult:
    res: CatalogResult = {"ok": False, "reason": None}
    try:
        cands, scored, found_by = _find_album(album_artist, album, len(local), cache_dir, country)
        loose = False
        if not scored:
            scored = _find_under_other_artists(album_artist, album, local, hints, cache_dir, country)
            loose, found_by = bool(scored), "name search"
        if not scored:
            res["reason"] = (
                "no catalogue album close enough to the album name" if cands else "album not found in Apple's catalogue"
            )
            return res
        c, songs, m = _best_album(scored, local, cache_dir, country, strict=loose)
        if not songs and not loose:
            res["reason"] = f"Apple lists no songs for it ({c.get('collectionName')})"
            return res
        if loose and not _strong(m, songs, local):
            res["reason"] = (
                "no catalogue album close enough to the album name" if cands else "album not found in Apple's catalogue"
            )
            return res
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
                "found_by": found_by,
            }
        )
        return res
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its reason; the album goes on without it
        res["reason"] = f"catalogue lookup unavailable ({type(e).__name__}: {e})"
        log.debug("catalogue lookup of %r: %s", album, res["reason"])
        return res


def _find_album(
    album_artist: str, album: str, n_local: int, cache_dir: Path, country: str
) -> tuple[dict[int, AppleItem], list[tuple[float, AppleItem]], str]:
    """(every candidate album, those close enough by name scored best first, how they were found). The album
    search with the artist's album lists first, as always; only when that finds nothing close, a song search, then
    the artist found by name, then for a joint credit its artists one by one. An album found by an earlier route costs
    no more requests than before."""
    looked: set[object] = set()  # the artists whose album lists are in already
    cands = _search_albums(album_artist, album, cache_dir, country)
    _add_artist_albums(cands, album_artist, cache_dir, country, looked)
    scored = _score_albums(cands, album, n_local)
    if scored:
        return cands, scored, "album search"
    for found_by, more in (("song search", _albums_from_songs), ("artist search", _albums_of_named_artist)):
        for cid, c in more(album_artist, album, cache_dir, country, looked).items():
            cands.setdefault(cid, c)
        _add_artist_albums(cands, album_artist, cache_dir, country, looked)
        scored = _score_albums(cands, album, n_local)
        if scored:
            return cands, scored, found_by
    joint = _albums_of_joint_artists(album_artist, cache_dir, country, looked)
    for cid, c in joint.items():
        cands.setdefault(cid, c)
    if scored := _score_albums(joint, album, n_local):
        return cands, scored, "joint artists"
    return cands, [], ""


def _albums_of(results: list[AppleItem], album_artist: str) -> list[AppleItem]:
    """The albums (collections) in an answer that are by this artist."""
    return [
        c
        for c in results
        if c.get("wrapperType") == "collection" and same_artists(album_artist, c.get("artistName", ""))
    ]


def _search_albums(album_artist: str, album: str, cache_dir: Path, country: str) -> dict[int, AppleItem]:
    """collectionId -> album: a search for the artist and the album's name without its edition, else for the name."""
    cands: dict[int, AppleItem] = {}
    for term in (f"{album_artist} {match_key(album) or album}", album):
        q = urllib.parse.urlencode({"term": term, "entity": "album", "country": country, "limit": 50})
        for c in _albums_of(_get(f"{API}/search?{q}", cache_dir).get("results", []), album_artist):
            cands[c["collectionId"]] = c
        if cands:
            break
    return cands


def _add_artist_albums(
    cands: dict[int, AppleItem],
    album_artist: str,
    cache_dir: Path,
    country: str,
    looked: set[object] | None = None,
    ids: Sequence[object] = (),
) -> None:
    """Search can hide explicit editions; the artist's own album list carries every edition: add those. ids: more
    artists to add besides the candidates' own; looked: the artists added already (skipped, then added to)."""
    looked = set() if looked is None else looked
    for aid in {c.get("artistId") for c in cands.values() if c.get("artistId")} | set(ids):
        if aid in looked:
            continue
        looked.add(aid)
        q = urllib.parse.urlencode({"id": aid, "entity": "album", "country": country, "limit": 200})
        for c in _albums_of(_get(f"{API}/lookup?{q}", cache_dir).get("results", []), album_artist):
            cands.setdefault(c["collectionId"], c)


def albums_named(album_artist: str, album: str, cache_dir: Path, country: str = "us") -> list[AppleItem]:
    """Every Apple album by this artist whose name is this album's (match_key: an edition or a clean / explicit label
    aside), explicit and clean editions alike: a search for the album, then the artist's own album list, which carries
    the editions a search hides. Cached and paced like every lookup; a network failure is raised, as the caller decides
    what a failed look means (17 Dec 2026, for the Explicit content plugin's clean versions for sale)."""
    cands = _search_albums(album_artist, album, cache_dir, country)
    _add_artist_albums(cands, album_artist, cache_dir, country)
    want = match_key(album)
    return [c for c in cands.values() if match_key(c.get("collectionName")) == want]


def _collection_of(song: AppleItem) -> AppleItem:
    """The album a song result belongs to, from the album fields Apple puts on each song. Its release date and genre
    are the song's own until the album's songs are looked up (_best_album then takes the album's)."""
    keys = ("collectionId", "collectionName", "collectionExplicitness", "trackCount", "releaseDate", "primaryGenreName")
    c: AppleItem = {k: song.get(k) for k in (*keys, "artworkUrl100", "collectionViewUrl")}
    c["wrapperType"] = "collection"
    c["artistName"] = song.get("collectionArtistName") or song.get("artistName")
    c["artistId"] = song.get("collectionArtistId") or song.get("artistId")
    return c


def _albums_from_songs(
    album_artist: str, album: str, cache_dir: Path, country: str, looked: set[object]
) -> dict[int, AppleItem]:
    """collectionId -> album: the albums of the songs a song search for the artist and the album's name finds, by
    this artist and with a name close to the album's (a single of one of its songs is not a candidate)."""
    ak = match_key(album) or _key(album)
    q = urllib.parse.urlencode({"term": f"{album_artist} {ak}", "entity": "song", "country": country, "limit": 50})
    cands: dict[int, AppleItem] = {}
    for s in _get(f"{API}/search?{q}", cache_dir).get("results", []):
        if s.get("wrapperType") != "track" or not s.get("collectionId") or s["collectionId"] in cands:
            continue
        c = _collection_of(s)
        close = SequenceMatcher(None, ak, match_key(c.get("collectionName", ""))).ratio() >= NAME_CLOSE
        if close and same_artists(album_artist, c.get("artistName") or ""):
            cands[s["collectionId"]] = c
    return cands


def _ids_named(name: str, cache_dir: Path, country: str) -> list[object]:
    """The ids of the artists (at most two) Apple names exactly like this."""
    q = urllib.parse.urlencode({"term": name, "entity": "musicArtist", "country": country, "limit": 10})
    return [
        a["artistId"]
        for a in _get(f"{API}/search?{q}", cache_dir).get("results", [])
        if a.get("artistId") and _key(a.get("artistName")) == _key(name)
    ][:2]


def _albums_of_named_artist(
    album_artist: str, album: str, cache_dir: Path, country: str, looked: set[object]
) -> dict[int, AppleItem]:
    """collectionId -> album: the album list of the artist (at most two) named exactly like the album artist."""
    ids = _ids_named(album_artist, cache_dir, country)
    cands: dict[int, AppleItem] = {}
    _add_artist_albums(cands, album_artist, cache_dir, country, looked, ids)
    return cands


def _albums_of_joint_artists(
    album_artist: str, cache_dir: Path, country: str, looked: set[object]
) -> dict[int, AppleItem]:
    """collectionId -> album: for a joint credit, the albums under the whole credit on the album lists of its first
    JOINT_TRIED artists (26 Dec 2026). A list read already isn't read again. An album of only some of the artists (a
    solo album of the same name) is left out."""
    names = artists_of(album_artist)
    cands: dict[int, AppleItem] = {}
    if len(names) < 2:
        return cands
    for name in names[:JOINT_TRIED]:
        _add_artist_albums(cands, album_artist, cache_dir, country, looked, _ids_named(name, cache_dir, country))
    return {k: c for k, c in cands.items() if not _some_of(album_artist, c.get("artistName") or "")}


def _first_artist(name: str | None) -> str:
    return _key(ARTIST_SEPARATORS.split(name or "")[0])


def many_artists(local: Sequence[CatalogQuery]) -> bool:
    """Whether the songs are by many artists, as a compilation or a soundtrack's are: at least three artists (the
    first named on each song), none of them on half the songs or more."""
    firsts = [a for lt in local if (a := _first_artist(lt.get("artist")))]
    if len(set(firsts)) < 3:
        return False
    return max(firsts.count(a) for a in set(firsts)) * 2 < len(local)


def _without_performers(album: str, performers: Sequence[str]) -> str:
    """The album's name without a trailing bracket that names the performers ("... No.24 (Serkin, Abbado)")."""
    m = re.search(r"\s*[\(\[]([^\)\]]*)[\)\]]\s*$", album)
    if m and any(_key(p) and _key(p) in _key(m.group(1)) for p in performers):
        return album[: m.start()]
    return album


def _find_under_other_artists(
    album_artist: str, album: str, local: Sequence[CatalogQuery], hints: CatalogHints, cache_dir: Path, country: str
) -> list[tuple[float, AppleItem]]:
    """The last routes, when the artist routes found nothing close (14 Dec 2026): albums found by their name alone,
    by the performers the folder names (with the album artist, who may be the composer), and, for songs by many
    artists, as Various Artists; whoever Apple names as the artist. Scored by how alike the names are, the numbers in
    them (a classical album's concerto numbers) and a performer among the artists; the best LOOSE_TOP are returned,
    for _best_album to look at their songs (which must match strongly: the name and the artist no longer vouch)."""
    performers = [p for p in hints.get("performers") or [] if _key(p)]
    bare = _without_performers(album, performers)
    name = match_key(bare) or album
    terms = [bare if _key(bare) == name else name]  # as the album routes asked it, where that says the same: kept
    if performers:
        terms.append(" ".join([*([album_artist] if _key(album_artist) != _key(VARIOUS_ARTISTS) else []), *performers]))
    if many_artists(local):
        terms.append(f"{VARIOUS_ARTISTS} {name}")
    cands: dict[int, AppleItem] = {}
    for term in dict.fromkeys(t for t in terms if t.strip()):
        q = urllib.parse.urlencode({"term": term, "entity": "album", "country": country, "limit": 50})
        for c in _get(f"{API}/search?{q}", cache_dir).get("results", []):
            if c.get("wrapperType") == "collection" and c.get("collectionId"):
                cands.setdefault(c["collectionId"], c)
    wanted = set(re.findall(r"\d+", name))
    scored: list[tuple[float, AppleItem]] = []
    for c in cands.values():
        theirs = match_key(c.get("collectionName", ""))
        sim = SequenceMatcher(None, name, theirs).ratio()
        if sim < LOOSE_CLOSE:
            continue
        numbers = set(re.findall(r"\d+", theirs))
        alike = len(wanted & numbers) / len(wanted | numbers) if wanted | numbers else 0.0
        by = any(_key(p) and _key(p) in _key(c.get("artistName")) for p in performers)
        scored.append((sim + 0.3 * alike + 0.15 * by - 0.002 * abs(c.get("trackCount", 0) - len(local)), c))
    scored.sort(key=lambda x: -x[0])
    return scored[:LOOSE_TOP]


def _strong(m: dict[int, AppleItem], songs: list[AppleItem], local: Sequence[CatalogQuery]) -> bool:
    """Whether an album's songs match the folder's strongly: most of the folder's songs, and most of the album's, are
    surely the same recording (match_tracks, strict), so an album with only some of the folder's songs, or the folder
    with only some of the album's, is not it."""
    return bool(songs) and len(m) >= STRONG_SHARE * len(local) and len(m) >= STRONG_SHARE * len(songs)


def _score_albums(cands: dict[int, AppleItem], album: str, n_local: int) -> list[tuple[float, AppleItem]]:
    """[(score, album)], best first: names at least 0.6 alike, an exact name ahead, then the closest track count; on
    a tie the explicit edition first."""
    ak = match_key(album)
    scored: list[tuple[float, AppleItem]] = []
    for c in cands.values():
        sim = SequenceMatcher(None, ak, match_key(c.get("collectionName", ""))).ratio()
        if sim < NAME_CLOSE:
            continue
        exact = _key(album) == _key(c.get("collectionName", ""))
        pref = {"explicit": 0.002, "notExplicit": 0.001}.get(c.get("collectionExplicitness") or "", 0)
        scored.append((sim + 0.15 * exact - 0.005 * abs(c.get("trackCount", 0) - n_local) + pref, c))
    scored.sort(key=lambda x: -x[0])
    return scored


def _best_album(
    scored: list[tuple[float, AppleItem]],
    local: Sequence[CatalogQuery],
    cache_dir: Path,
    country: str,
    strict: bool = False,
) -> tuple[AppleItem, list[AppleItem], dict[int, AppleItem]]:
    """(album, its songs, {local n: song}) for the best of the top three: the most tracks matched, then the best
    score. Stops at the first that matches every track. strict: matched as match_tracks does for an album under
    other artists."""
    best: _Best | None = None
    for s, cand in scored[:3]:
        # limit 200: Apple gives 50 songs without one, so a box set of more never matched past 50 (14 Dec 2026)
        q = urllib.parse.urlencode(
            {"id": cand["collectionId"], "entity": "song", "country": country, "limit": SONG_LIMIT}
        )
        results = _get(f"{API}/lookup?{q}", cache_dir).get("results", [])
        songs = [x for x in results if x.get("wrapperType") == "track" and x.get("kind") == "song"]
        own = [
            x for x in results if x.get("wrapperType") == "collection" and x.get("collectionId") == cand["collectionId"]
        ]
        c = {**cand, **own[0]} if own else cand  # the album's own record, with its year and genre, where it is given
        m = match_tracks(local, songs, strict)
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
    same = [x for _, x in scored if match_key(x.get("collectionName", "")) == match_key(c.get("collectionName", ""))]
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
        "unmatched": [k for k in track_keys(local) if k not in m],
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
                for s in _get(f"{API}/search?{q}", cache_dir).get("results", [])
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


# ---- an album Apple's search can't find: each track on its own ------------------------------------------------------


def _fold(s: str | None, lost: str = "keep") -> str:
    """A title as words of plain letters and digits, without its feat. credit and EXPLICIT / CLEAN marker. lost: what
    becomes of a letter that isn't plain ASCII: "keep" spells it plainly ("Café" -> "cafe"), "drop" leaves it out
    ("caf"), "gap" leaves a gap ("Mötley" -> "m tley"), the ways a file name or an old tagger loses one."""
    s = unicodedata.normalize("NFKC", straight(FEAT.sub("", MARKER.sub("", s or "")))).casefold()
    if lost == "drop":
        s = "".join(ch for ch in s if ch.isascii())
    elif lost == "gap":
        s = "".join(ch if ch.isascii() else " " for ch in s)
    else:
        s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", " ", s, flags=re.ASCII).strip()


def same_title(local: str | None, apple: str | None) -> bool:
    """Whether Apple's title names the same song as the file's: equal apart from case, punctuation, the feat. credit
    and the marker, where the file may have lost or plainly spelled Apple's other letters ("Light Caf" for "Light Café",
    "We_ll" for "We'll"). A guest the file's title credits must be in Apple's credit too."""
    mine = _fold(local)
    if not mine or mine not in {_fold(apple, lost) for lost in ("keep", "drop", "gap")}:
        return False
    return not _guests(local) or bool(_guests(local) & _guests(house_title(apple or "")))


def _artist_named(name: str | None, apple_artist: str | None) -> bool:
    """Whether Apple's artist field names this artist: the whole field, or one of the artists it lists ("Guest Act &
    SOME ARTIST" names Some Artist; "DJ Some Artist" does not)."""
    key = _key(name)
    names = {_key(x) for x in ARTIST_SEPARATORS.split(apple_artist or "")} | {_key(apple_artist)}
    return bool(key) and key in names


def _search_terms(title: str) -> list[str]:
    """The title as a song search asks for it, then without its bracketed parts (Apple's search matches the last word
    of a term as the start of a word, so "Light Caf" finds "Light Café (Some Remix)" but "Light Caf (Some Remix)"
    finds nothing)."""
    full = title_key(title).replace("_", " ")
    base = _key(re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", " ", FEAT.sub("", MARKER.sub("", title)))).replace("_", " ")
    return [full] + ([base] if base and base != full else [])


def _sure_songs(
    lt: CatalogQuery, artists: Sequence[str], term_artist: str, cache_dir: Path, country: str
) -> list[AppleItem]:
    """Apple's songs that are surely this track: by one of artists, the same title (same_title), within SURE_SECONDS
    of its length (when it has one), and not a karaoke or cover version unless the track says it is one."""
    for term in _search_terms(lt["title"]):
        q = urllib.parse.urlencode({"term": f"{term_artist} {term}", "entity": "song", "country": country, "limit": 25})
        sure = [
            s
            for s in _get(f"{API}/search?{q}", cache_dir).get("results", [])
            if s.get("kind") == "song"
            and any(_artist_named(a, s.get("artistName")) for a in artists)
            and same_title(lt["title"], s.get("trackName"))
            and (not lt.get("duration") or abs(lt["duration"] - s.get("trackTimeMillis", 0) / 1000) <= SURE_SECONDS)
            and (not _cover_version(s) or COVER_VERSION.search(lt["title"]))
        ]
        if sure:
            return sure
    return []


def _sure_track(sure: list[AppleItem], album: str) -> CatalogTrack | None:
    """The track's entry from the songs that are surely it: the ones on an album of this name if any, and only when
    Apple names them all one way (else None: a wrong title is worse than an unchanged one). Explicit when any is."""
    on_album = [s for s in sure if match_key(s.get("collectionName")) == match_key(album)]
    pool = on_album or sure
    if len({MARKER.sub("", house_title(s.get("trackName", ""))) for s in pool}) != 1:
        return None
    kinds = {s.get("trackExplicitness") for s in sure}
    pick = next((s for s in pool if s.get("trackExplicitness") == "explicit"), pool[0])
    return {
        "apple_title": pick.get("trackName"),
        "title": house_title(pick.get("trackName", "")),
        "explicit": pick.get("trackExplicitness"),
        "explicit_original": bool(kinds & {"explicit", "cleaned"}),
        "both_editions": "cleaned" in kinds or {"explicit", "notExplicit"} <= kinds,
        "album": pick.get("collectionName"),
        "duration": round(pick.get("trackTimeMillis", 0) / 1000, 1),
    }


def lookup_album_tracks(
    album_artist: str, album: str, local: Sequence[CatalogQuery], cache_dir: Path, country: str = "us"
) -> CatalogResult:
    """An album lookup_album didn't find, track by track: a song search for each track's artist and title, kept
    only when it surely is the track (_sure_songs, _sure_track). At most two searches a track. Mode "album_tracks";
    the tracks found and the ones not found, as lookup_tracks answers."""
    res: CatalogResult = {"ok": False, "reason": None, "mode": "album_tracks", "tracks": {}, "unmatched": []}
    try:
        for lt in local:
            lead = re.split(r";|&|,| x | feat\.? ", lt.get("artist") or "", flags=re.I)[0].strip() or album_artist
            artists = [a for a in dict.fromkeys((album_artist, lead)) if a]
            t = _sure_track(_sure_songs(lt, artists, lead, cache_dir, country), album)
            if t is None:
                res["unmatched"].append(lt["n"])
            else:
                res["tracks"][lt["n"]] = t
        res["ok"] = bool(res["tracks"])
        if not res["ok"]:
            res["reason"] = "none of its tracks found in Apple's catalogue either"
        return res
    except Exception as e:  # noqa: BLE001 - an optional online check: any failure is its reason; the album goes on without it
        res["reason"] = f"catalogue lookup unavailable ({type(e).__name__}: {e})"
        log.debug("catalogue lookup of %d track(s) of %r: %s", len(local), album, res["reason"])
        return res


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
            for s in _get(f"{API}/search?{q}", cache_dir).get("results", [])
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
