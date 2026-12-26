"""Album decisions shared by the uploader and the preview, before any tag is written:
genre (and the Korean-only K-Pop rule), Apple catalogue titles and explicit flags, a missing cover, and what the album
check contributors find (a plugin's album_checks: explicit content flags tracks to check). Returns the cleaner's
options plus findings for the log and report.

Apple's catalogue: the album by name (catalog.lookup_album); when Apple answers but has no such album, its tracks one
by one (catalog.lookup_album_tracks, confident matches only; rules catalog.track_fallback). The log and the review's
notes say which it was: an album match, tracks matched one by one, or nothing found.

Album matching (14 Dec 2026, owner: any import should be able to use the same smart matching where needed): when the
job imports a whole album folder and a plugin that matches albums is switched on, the album lookup asks it with the
rules' answer in hand (core/albummatch.py; jobs/album.matcher hands in the callable). Its decided answer is the album
(by its id) or that Apple has none (the track-by-track fallback, never the rules' album); one that can't decide leaves
the rules' answer, and the log says why. The report, the review and Import history keep who decided (checks["match"]).

Explicit policy (streaming badges alone are not proof): Apple sells the album ONLY in an explicit edition and flags
the track -> EXPLICIT is added (title and filename). Nothing else is marked here: a track Apple also sells clean, one in
a download batch or one matched track by track is left to the contributors (explicit content flags it for its
detector). A title or filename already carrying EXPLICIT or CLEAN keeps it.

Contributors (core/models.AlbumContributor) are called in order once the catalogue has answered, with the album as plain
data (AlbumData), and answer with AlbumFindings: tracks to mark, flags, notes, and what they keep in the report. The
engine never imports a plugin: jobs/album.py passes the contributors in. One that raises or answers in another shape
is logged and noted, and the album goes on without it.

An album with its own album policy (core/albumpolicy.py: a plugin's albums) may skip the catalogue and the lyrics
screen; the policy's other choices (titles, track numbers, frames kept, how explicit songs are marked) go to the
cleaner in its options. decide() asks for the policy (policy, by the album artist) once it has read the folder.
"""

import logging
import re
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from . import albumask, albumfolder, albummatch, catalog, tagclean
from .albummatch import Matcher
from .albumpolicy import GENERAL, AlbumPolicy
from .models import (
    AlbumChecks,
    AlbumData,
    AlbumFindings,
    BpmDetect,
    CatalogCollection,
    CatalogQuery,
    CatalogResult,
    CleanOptions,
    Contributor,
    GenreLookup,
    JSONObject,
    LocalTrack,
    Log,
    TagPlan,
)
from .trackfiles import TrackFiles

logger = logging.getLogger(__name__)  # not "log": the functions here take log, the job's progress lines

PolicyLookup = Callable[[str | None], AlbumPolicy]  # the album artist -> the album's policy


def local_tracks(
    folder: Path, store: TrackFiles | None = None, discs: Mapping[str, int] | None = None
) -> list[LocalTrack]:
    """The album's MP3s as the checks read them, disc by disc (core/albumfolder.py: songs directly in the folder, in
    its disc folders in disc order, or in the one folder it wraps; 14 Dec 2026), each with its disc number (0: not in
    disc folders), the disc its tag says, its own track number as its tag says, and the album artist, composer and
    conductor its tags give (what the catalogue lookup is asked with: albumask.py). A song below the folder is named
    by its path from it ("CD2/01 Song.mp3"). discs: {file name: disc} for a staging copy, whose songs are all directly
    in it (jobs/album.selection). store: the job's files (read once; a store of its own if not given)."""
    store = store or TrackFiles()
    folder = Path(folder)
    out: list[LocalTrack] = []
    for f, disc in albumfolder.songs(folder):
        t = tagclean.read_tags(f, store.load(f))
        trk = tagclean._txt(t, "TRCK") or ""
        m = re.match(r"\d+", trk)
        tpos = re.match(r"\d+", tagclean._txt(t, "TPOS") or "")
        advisory = tagclean.advisory(t)
        name = f.name if f.parent == folder else f.relative_to(folder).as_posix()
        out.append(
            {
                "file": name,
                "disc": (discs or {}).get(name, disc),
                "tag_disc": int(tpos.group()) if tpos else 0,
                "album_artist": tagclean._txt(t, "TPE2") or "",
                "composer": tagclean._txt(t, "TCOM") or "",
                "conductor": tagclean._txt(t, "TPE3") or "",
                "n": int(m.group()) if m else None,
                "title": tagclean.fix_contractions(tagclean._txt(t, "TIT2")) or "",  # as the cleaner will write it
                "artist": tagclean._txt(t, "TPE1") or "",
                "duration": store.info(f)["total_time_ms"] / 1000,
                "has_cover": bool(t.getall("APIC")),
                "advisory": advisory,
            }
        )
    return out


def first_artist(a: str) -> str:
    return re.split(r";|&|,| x | feat\.? ", a or "", flags=re.I)[0].strip()


def decide(
    src: Path,
    rules: JSONObject,
    genre_arg: str | None = None,
    library_genre: GenreLookup | None = None,
    cache_dir: Path | None = None,
    log: Log = print,
    store: TrackFiles | None = None,
    policy: PolicyLookup | None = None,
    contributors: Sequence[Contributor] = (),
    source: Path | None = None,
    discs: Mapping[str, int] | None = None,
    matcher: Matcher | None = None,
) -> tuple[CleanOptions, AlbumChecks]:
    """The album's cleaner options and findings: 1. Apple's catalogue (titles, explicit flags, a missing cover),
    2. the contributors, 3. the genre. Returns (options for tagclean.clean_album, summary for the report).
    store: the job's files, which the cleaner then takes from memory (a store of its own if not given).
    policy: the album's policy, asked by its album artist (None: Pomona's general rules).
    contributors: the album check contributors, in order (jobs/album.contributors: the plugins switched on).
    source: the album's own folder, when src holds a selection's staged copies (what an untagged album is named
    after, and where its songs' places by name come from). discs: {file name in src: disc} when src is the staging
    copy of an album in disc folders (14 Dec 2026): the cleaner numbers its songs straight through by disc.
    matcher: asks the album matching plugin switched on about the album folder (jobs/album.matcher: None for a selection
    of songs, a replace, an audit, or when no plugin matches albums)."""
    src = Path(src)
    cache_dir = Path(cache_dir or src / "_cache")
    store = store or TrackFiles()
    given: CleanOptions = {"source_folder": str(source)} if source is not None else {}
    if discs:
        given["discs"] = dict(discs)
    p0 = tagclean.plan_album(src, given, store=store)
    pol = policy(p0["album_artist"]) if policy else GENERAL
    if not pol.general:
        log(pol.describe())
    local = local_tracks(src, store, discs)
    for t in local:  # the album's numbers as the cleaner will write them (untagged songs, numbers starting again)
        if t["file"] in p0["numbers"]:
            t["n"] = p0["numbers"][t["file"]]
    kp, cr = rules.get("kpop", {}), rules.get("catalog", {})
    f: AlbumChecks = {"catalog": None, "titles": {}, "explicit": [], "flags": [], "notes": [], "extra": {}}
    for x in p0["filled"]:
        f["notes"].append(f"No song had it, so the album gets: {x}")
        log(f"no song had it: {x}")
    for x in p0["conformed"]:
        f["notes"].append(f"The songs disagreed, and the album settles it: {x}")
        log(f"settled: {x}")
    names = [p0["album_artist"], p0["album"]] + [t["artist"] for t in local] + [t["title"] for t in local]
    korean = tagclean.is_korean(names, kp.get("artists", []))

    # 1. Apple catalogue: track by track for a download batch, and for a folder without one album name (which is
    # looked up that way, so its answer must be read that way too): one named after its folder (no song had a name)
    # or one whose songs disagree (which the cleaner then refuses)
    # 14 Dec 2026: an album named from its folder, with an artist the folder's name gives ("Artist - Album"), is looked
    # up as an album (then track by track if Apple has no such album), not only track by track
    artist_from_folder = any(x.startswith("album artist") and "from the folder's name" in x for x in p0["filled"]) and (
        (p0["album_artist"] or "").lower() != "various artists"
    )
    per_track = (
        not p0["album"]
        or (p0["named_from_folder"] and not artist_from_folder)
        or (p0["album_artist"] or "").lower()
        in {x.lower() for x in cr.get("per_track_album_artists", ["Various Artists"])}
    )
    folder_name = (source if source is not None else src).name
    step = Step.of(matcher, source if source is not None else src, f)
    cat, lookups = (
        _ask_catalogue(p0, local, cr, per_track, cache_dir, log, folder_name, step) if pol.catalog else (None, None)
    )
    f["catalog"] = cat
    if cat and cat["ok"]:
        korean = _log_catalogue_match(cat, p0, local, lookups or [], per_track, f, log) or korean
        korean = _catalogue_titles_and_marks(cat, local, cr, per_track, f) or korean
        if matched_album(cat):  # a missing cover: Apple's 600x600 one, for an album match only
            _fetch_missing_cover(cat, local, cr, f, log)
    if cat and not per_track:
        _note_catalogue(cat, len(local), f)

    # 2. the contributors (explicit content: Apple's flags it doesn't mark, and the lyrics screen)
    album: AlbumData = {
        "folder": src,
        "album_artist": p0["album_artist"] or "",
        "tracks": local,
        "policy": pol,
        "catalog": cat,
        "per_track": per_track,
        "titles": f["titles"],
        "explicit": f["explicit"],
        "flags": f["flags"],
        "rules": rules,
        "cache_dir": cache_dir,
        "log": log,
    }
    for c in contributors:
        _contribute(c, album, local, f, log)
    _log_explicit(f, log, bool(contributors))

    # 3. genre
    genre = _genre(p0, local, kp, korean, cat, per_track, genre_arg, library_genre, log)
    summary: AlbumChecks = {  # the findings without the cover's bytes
        "catalog": f["catalog"],
        "titles": f["titles"],
        "explicit": f["explicit"],
        "flags": f["flags"],
        "notes": f["notes"],
        "extra": f["extra"],
    }
    _noted(summary, f, pol)
    opts = _cleaner_options(rules, p0, f, genre, per_track, pol)
    if source is not None:
        opts["source_folder"] = str(source)
    if discs:
        opts["discs"] = dict(discs)
    return opts, summary


def _noted(summary: AlbumChecks, f: AlbumChecks, pol: AlbumPolicy) -> None:
    """What the summary says besides the findings: who matched the album, when a plugin was asked, and the album
    policy's owner and former names."""
    if "match" in f:
        summary["match"] = f["match"]
    if not pol.general:
        summary["policy"] = pol.owner
    if pol.former_names:
        summary["former_names"] = list(pol.former_names)


REMIX = re.compile(r"\b(remix|rmx|edit|flip|bootleg|mashup|vip mix|extended mix|club mix|dub)\b", re.I)


def _queries(tracks: list[LocalTrack]) -> list[CatalogQuery]:
    """The tracks as the catalogue matches them. Asked only when every track has a number (_ask_catalogue)."""
    return cast("list[CatalogQuery]", tracks)


def _ask_catalogue(
    p0: TagPlan,
    local: list[LocalTrack],
    cr: JSONObject,
    per_track: bool,
    cache_dir: Path,
    log: Log,
    folder_name: str = "",
    step: Step | None = None,
) -> tuple[CatalogResult | None, list[LocalTrack] | None]:
    """(Apple's answer, the tracks asked about); (None, None) when the catalogue is off or the folder lacks an album
    artist or a track number. A download batch (per_track) is looked up track by track, without its DJ remixes."""
    # numbers that still repeat (the cleaner refuses such an album, naming them) can't key Apple's answer to the songs
    if not (
        cr.get("enabled", True)
        and p0["album_artist"]
        and all(t["n"] for t in local)
        and len({t["n"] for t in local}) == len(local)
    ):
        return None, None
    lookups = [t for t in local if not (cr.get("skip_remixes_in_batches", True) and REMIX.search(t["title"]))]
    if per_track and len(lookups) < len(local):
        log(
            f"Apple catalogue: looking up {len(lookups)} of {len(local)} tracks "
            "(DJ remixes and edits aren't in Apple's catalogue)"
        )
    cat = (
        catalog.lookup_tracks(_queries(lookups), cache_dir, cr.get("country", "us"))
        if per_track or not p0["album"]
        else _ask_album(p0, local, cr, cache_dir, log, folder_name, step)
    )
    if not cat["ok"]:
        log(f"Apple catalogue: {cat['reason']}; carrying on with the local rules")
    return cat, lookups


def _unavailable(cat: CatalogResult) -> bool:
    """Whether the catalogue could not be asked at all (no network, an error): not an answer about the album."""
    return catalog.unavailable(cat)


def _ask_album(
    p0: TagPlan,
    local: list[LocalTrack],
    cr: JSONObject,
    cache_dir: Path,
    log: Log,
    folder_name: str = "",
    step: Step | None = None,
) -> CatalogResult:
    """The album by name; when Apple answers but has no such album (or none whose tracks match enough), its tracks
    one by one, unless rules catalog.track_fallback is off. That answer has mode "album_tracks" and album_reason.
    The songs are asked about as albumask.build numbers them, with the performers the folder names (14 Dec 2026),
    as Ready to import asks.
    step: the album matching plugin's, when one is asked about this import (14 Dec 2026): it is asked after the rules,
    and its decided answer replaces theirs (_matched)."""
    aa, album, country = p0["album_artist"] or "", p0["album"] or "", cr.get("country", "us")
    ask = albumask.build(folder_name, album, aa, local)
    queries, hints = (ask["queries"], ask["hints"]) if ask else (_queries(local), {})
    cat = (
        catalog.lookup_album(aa, album, queries, cache_dir, country, hints)
        if hints
        else catalog.lookup_album(aa, album, queries, cache_dir, country)
    )
    if step is not None and ask is not None and not _unavailable(cat):
        cat = _matched(step, cat, local, ask, country, cache_dir, log)
    if cat["ok"] or _unavailable(cat) or not cr.get("track_fallback", True):
        return cat
    log(f"Apple catalogue: {cat['reason']}; looking up its tracks one by one")
    one_by_one = catalog.lookup_album_tracks(aa, album, queries, cache_dir, country)
    one_by_one["album_reason"] = cat["reason"]
    return one_by_one


@dataclass
class Step:
    """What the catalogue step needs to ask an album matching plugin: the plugin's callable, the album's own folder (not
    a staging copy of it) and the findings, where the match is kept (checks["match"])."""

    matcher: Matcher
    folder: Path
    checks: AlbumChecks

    @staticmethod
    def of(matcher: Matcher | None, folder: Path, checks: AlbumChecks) -> Step | None:
        """The step for an import's catalogue lookup, or None when no plugin is to be asked."""
        return Step(matcher, folder, checks) if matcher is not None else None


def _matched(
    step: Step,
    cat: CatalogResult,
    local: list[LocalTrack],
    ask: albumask.AlbumAsk,
    country: str,
    cache_dir: Path,
    log: Log,
) -> CatalogResult:
    """The rules' answer (cat) after the album matching plugin has been asked about the folder with it in hand: the
    plugin's decided album (the rules' own result when it is the one they found, else looked up by its id), or, when it
    decided Apple sells none like it, a "not found" that the track-by-track fallback then answers, never the rules'
    album; an answer that isn't decided leaves cat. The log and checks["match"] say who decided (albummatch.note)."""
    found = cat["collection"] if cat["ok"] and "collection" in cat else None
    rules = {
        "state": "found" if found else "not_found",
        "name": found.get("name") if found else "",
        "why": cat["reason"],
    }
    asked = albummatch.ask_for(step.folder, local, ask, rules, found.get("id") if found else None, country, cache_dir)
    got = albummatch.resolve(step.matcher, asked)
    if got.answer is None:
        return cat
    note = albummatch.note(got, asked)
    step.checks["match"] = note
    log(f"Album matching: {note['line']}")
    if got.kind == albummatch.NONE:
        return {"ok": False, "reason": f"{got.answer.by} says Apple has no such album ({got.why})"}
    if got.kind == albummatch.RULES or (found is not None and found.get("id") == got.album_id):
        return cat
    chosen = catalog.lookup_album_by_id(int(got.album_id or 0), ask["queries"], cache_dir, country)
    if chosen["ok"]:
        return chosen
    log(f"Apple catalogue: {got.answer.by}'s album couldn't be used ({chosen['reason']}); the rules' answer stands")
    return cat


def matched_album(cat: CatalogResult | None) -> CatalogCollection | None:
    """The album Apple's catalogue matched, or None (not found, unavailable, or tracks matched one by one)."""
    return cat["collection"] if cat and cat["ok"] and "collection" in cat else None


FOUND_BY = {
    "joint artists": "found in the album list of one of its artists (Apple's searches missed it)",
    "name search": "found by its name and its songs (Apple sells it under other artists than the files name)",
    "song search": "found through a song search (Apple's album search missed it)",
    "artist search": "found in the artist's album list (Apple's album and song searches missed it)",
    "album id": "chosen by the album matching plugin (looked up by its id, not searched for)",
}


def _note_catalogue(cat: CatalogResult, n_local: int, f: AlbumChecks) -> None:
    """A note for the review on where an album's titles and explicit flags came from, when not from an album match:
    tracks matched one by one, nothing found, or no catalogue at all. An album match shows as the album itself."""
    if matched_album(cat):
        return
    local_rules = "titles and explicit flags follow the local rules"
    if cat.get("mode") == "album_tracks" and cat["ok"]:
        n = len(cat["tracks"])
        f["notes"].append(
            f"Apple's catalogue: album not found; {n} of {n_local} songs found one by one "
            "(their official titles and explicit flags are used)"
        )
    elif cat.get("mode") == "album_tracks":
        f["notes"].append(f"Apple's catalogue: neither the album nor its songs were found; {local_rules}")
    elif _unavailable(cat):
        f["notes"].append(f"Apple's catalogue: unavailable; {local_rules}")
    else:
        f["notes"].append(f"Apple's catalogue: album not found; {local_rules}")


def nn(n: object) -> str:
    """A track number as two digits, or "--" for a track without one (the cleaner refuses it later, by name)."""
    return f"{n:02d}" if isinstance(n, int) else "--"


def _numbers(ns: Iterable[int | None]) -> str:
    return ", ".join(nn(n) for n in ns)


def _log_catalogue_match(
    cat: CatalogResult,
    p0: TagPlan,
    local: list[LocalTrack],
    lookups: Sequence[LocalTrack],
    per_track: bool,
    f: AlbumChecks,
    log: Log,
) -> bool:
    """Log what Apple matched; in album mode also note its other tracks and a different year. True when Apple
    files the album under K-Pop."""
    if per_track or cat.get("mode") == "album_tracks":
        log(
            f"Apple catalogue (track by track): matched {len(cat['tracks'])} of "
            f"{len(lookups) if per_track else len(local)} looked up"
            + (f"; not found: {_numbers(cat['unmatched'])}" if cat["unmatched"] else "")
        )
        return False
    c, ed = cat["collection"], cat["editions"]
    edition = "explicit and clean editions" if ed["explicit"] and ed["clean"] else (c.get("explicitness") or "?")
    log(
        f"Apple catalogue: matched {len(cat['tracks'])} of {len(local)} tracks of '{c['name']}' "
        f"({c['genre']}, {c['year']}, {edition})"
        + (f"; {FOUND_BY[cat['found_by']]}" if cat.get("found_by") in FOUND_BY else "")
        + (f"; not in this folder: {', '.join(cat['missing'])}" if cat["missing"] else "")
        + (f"; no match for track(s) {_numbers(cat['unmatched'])}" if cat["unmatched"] else "")
    )
    if cat["missing"]:
        f["notes"].append(f"Apple's album also has: {', '.join(cat['missing'])}")
    if c.get("year") and p0["year"] and c["year"] != p0["year"]:
        f["notes"].append(f"year: the files say {p0['year']}, Apple says {c['year']} (left as is)")
    return c.get("genre") == "K-Pop"


def _catalogue_titles_and_marks(
    cat: CatalogResult, local: list[LocalTrack], cr: JSONObject, per_track: bool, f: AlbumChecks
) -> bool:
    """Apple's official titles, and the explicit policy: EXPLICIT is added only when Apple sells just an explicit
    edition of the album; a track with a clean edition too, in a download batch, or of an album's tracks matched one
    by one (no album, so no editions) is left to the contributors. True when a batch track is K-Pop on Apple."""
    by_n = {t["n"]: t for t in local}
    editions = None if per_track else cat.get("editions")
    both = bool(editions and editions["explicit"] and editions["clean"])
    one_by_one = editions is None  # a download batch, or an album's tracks matched one by one
    korean = False
    for n, t in sorted(cat["tracks"].items()):
        if per_track and t.get("genre") == "K-Pop":
            korean = True
        if (
            cr.get("apply_titles", True)
            and t["title"]
            and catalog.MARKER.sub("", t["title"]) != catalog.MARKER.sub("", by_n[n]["title"])
        ):
            f["titles"][n] = t["title"]
        if not t.get("explicit_original") or re.search(
            r"\b(EXPLICIT|CLEAN)\b", by_n[n]["title"] + " " + by_n[n]["file"]
        ):
            continue
        if not (one_by_one or both):
            f["explicit"].append(n)
    return korean


def _fetch_missing_cover(cat: CatalogResult, local: list[LocalTrack], cr: JSONObject, f: AlbumChecks, log: Log) -> None:
    """No track has a cover: fetch Apple's 600x600 one into f["cover_jpeg"], or note why it couldn't be."""
    if not (
        cr.get("fetch_missing_cover", True)
        and not any(t["has_cover"] for t in local)
        and (url := cat["collection"].get("artwork600"))
    ):
        return
    try:
        req = urllib.request.Request(url, headers={"User-Agent": catalog.UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            f["cover_jpeg"] = r.read()
        log(f"no cover in the files; using Apple's 600x600 cover ({len(f['cover_jpeg']) // 1024} KB)")
    except catalog.FETCH_ERRORS as e:
        f["notes"].append(f"no cover in the files, and Apple's cover could not be fetched ({e})")
        logger.debug("Apple's cover for %r could not be fetched: %s", cat["collection"].get("name"), e)


def _contribute(c: Contributor, album: AlbumData, local: list[LocalTrack], f: AlbumChecks, log: Log) -> None:
    """One contributor's findings added to the album's; one that raises or answers in another shape is logged and
    noted, and the album goes on without it (its marks, flags and notes all left out)."""
    try:
        found = c.check(album)
        _check_findings(found, {t["n"] for t in local})
    except Exception as e:  # broad on purpose: a contributor is a plugin's code, and the album goes on without it
        logger.warning("album check contributor %s failed: %s: %s", c.id, type(e).__name__, e, exc_info=True)
        f["notes"].append(f"{c.name} couldn't check this album ({type(e).__name__})")
        log(f"{c.name}: couldn't check this album ({type(e).__name__}: {e})")
        return
    if not found:
        return
    f["explicit"] += [n for n in found.get("mark", []) if n not in f["explicit"]]
    f["flags"] += found.get("flags", [])
    f["notes"] += found.get("notes", [])
    if "extra" in found:
        f["extra"][c.id] = found["extra"]


def _check_findings(found: object, numbers: set[int | None]) -> None:
    """A TypeError unless found is None or AlbumFindings: marks among the album's track numbers, flags and notes as
    text, extra as an object."""
    if found is None:
        return
    if not isinstance(found, dict) or set(found) - set(AlbumFindings.__annotations__):
        raise TypeError("its findings must be AlbumFindings")
    mark = found.get("mark", [])
    if not isinstance(mark, list) or not all(isinstance(n, int) and n in numbers for n in mark):
        raise TypeError("its marks must be the album's track numbers")
    for k in ("flags", "notes"):
        if not isinstance(v := found.get(k, []), list) or not all(isinstance(x, str) for x in v):
            raise TypeError(f"its {k} must be a list of text")
    if not isinstance(found.get("extra", {}), dict):
        raise TypeError("its extra must be an object")


def _log_explicit(f: AlbumChecks, log: Log, contributed: bool) -> None:
    log(
        f"explicit: EXPLICIT added to {len(f['explicit'])} track(s)"
        + (f" ({_numbers(f['explicit'])})" if f["explicit"] else "")
        + (f"; {len(f['flags'])} flagged for the explicit detector" if contributed else "")
    )
    for x in f["flags"]:
        log(f"  check: {x}")
    for x in f["notes"]:
        log(f"  note: {x}")


def _genre(
    p0: TagPlan,
    local: list[LocalTrack],
    kp: JSONObject,
    korean: bool,
    cat: CatalogResult | None,
    per_track: bool,
    genre_arg: str | None,
    library_genre: GenreLookup | None,
    log: Log,
) -> str | None:
    """The album's genre for the cleaner, or None to keep each track's own: the one asked for, else the files'
    (Asian Music becomes K-Pop for a Korean act), else the library's usual one for the artist, else Apple's."""
    korean = korean and not per_track  # a download batch mixes acts: no album-wide K-Pop

    def kpop(g: str | None) -> str | None:  # 'Asian Music' -> K-Pop only for Korean acts
        return "K-Pop" if g in kp.get("from_genres", []) and korean else g

    genre = genre_arg
    if not genre and p0["genre"]:
        if kpop(p0["genre"]) != p0["genre"]:
            genre = kpop(p0["genre"])
            log(f"genre {p0['genre']} -> {genre} (Korean act)")
    elif not genre and p0.get("genre_fill"):
        log(
            f"genres vary across the album ({len(p0['genres'])} kinds); each track keeps its own"
            + (f", and tracks without one get '{p0['genre_fill']}'" if sum(p0["genres"].values()) < len(local) else "")
        )
    elif not genre:
        genre = _genre_missing(p0, kpop, korean, cat, per_track, library_genre, log)
    return genre


def _genre_missing(
    p0: TagPlan,
    kpop: Callable[[str | None], str | None],
    korean: bool,
    cat: CatalogResult | None,
    per_track: bool,
    library_genre: GenreLookup | None,
    log: Log,
) -> str | None:
    """No track has a genre: the library's usual one for this artist, else K-Pop for a Korean act, else Apple's."""
    lib, _seen = library_genre(p0["album_artist"] or "") if library_genre else (None, [])
    apple = c["genre"] if not per_track and (c := matched_album(cat)) else None
    genre = kpop(lib) if lib else ("K-Pop" if korean else (kpop(apple) if apple else None))
    src_ = (
        "your library's usual genre for this artist"
        if lib
        else ("Korean act" if korean and not apple else "Apple's genre")
    )
    log(f"genre missing in the files -> {genre} ({src_}; library: {lib}, Apple: {apple})")
    return genre


def _cleaner_options(
    rules: JSONObject, p0: TagPlan, f: AlbumChecks, genre: str | None, per_track: bool, pol: AlbumPolicy = GENERAL
) -> CleanOptions:
    """The options tagclean.clean_album takes, from the rules, the findings and the album's policy."""
    opts: CleanOptions = {
        "feat_in_title": rules.get("feat_in_title", True),
        "feat_separators": rules.get("feat_separators", [";"]),
        "guest_out_of_artist": rules.get("guest_out_of_artist", True),
        "titles": f["titles"],
        "explicit": f["explicit"],
    }
    if genre:
        opts["genre"] = genre
    skip = rules.get("explicit_filename", {}).get("skip_album_artist_prefixes", [])
    opts["rename_marked"] = pol.rename_marked and not any((p0["album_artist"] or "").startswith(x) for x in skip)
    if f.get("cover_jpeg"):
        opts["cover_jpeg"] = f["cover_jpeg"]
    opts["keep_optional"] = (rules.get("tag_policy") or {}).get("keep_when_present", list(tagclean.DEFAULT_OPTIONAL))
    opts["share_cover"] = not per_track  # download batches: every track keeps its own art
    if pol.keep_titles:
        opts["keep_titles"] = True
    if pol.keep_track_numbers:
        opts["keep_track_numbers"] = True
    if pol.keep_frames:
        opts["keep_frames"] = list(pol.keep_frames)
    if pol.marker != "word":
        opts["marker_style"] = pol.marker
    if detect := bpm_detect(rules, p0["album_artist"], pol):
        opts["detect_bpm"] = detect
    return opts


BPM_RANGE = (60.0, 200.0)  # where the general rules look for a missing BPM


def bpm_detect(rules: JSONObject, album_artist: str | None, pol: AlbumPolicy = GENERAL) -> BpmDetect | None:
    """Whether a missing BPM is detected for this album, and where to look: the album policy's range, else the
    rules' tag_policy.bpm_detect (album artists, or album artist prefixes, in any case), else None. The policy's
    hints come along either way: its bpm_hint, and its bpm_hints by track number."""
    hints = dict(pol.bpm_hints)
    if pol.bpm_range:
        return {"lo": float(pol.bpm_range[0]), "hi": float(pol.bpm_range[1]), "hint": pol.bpm_hint, "hints": hints}
    bd = (rules.get("tag_policy") or {}).get("bpm_detect") or {}
    aa = (album_artist or "").casefold()
    if not aa:
        return None
    names = {str(x).casefold() for x in bd.get("album_artists") or []}
    prefixes = [str(x).casefold() for x in bd.get("album_artist_prefixes") or [] if x]
    if aa in names or any(aa.startswith(x) for x in prefixes):
        return {"lo": BPM_RANGE[0], "hi": BPM_RANGE[1], "hint": pol.bpm_hint, "hints": hints}
    return None
