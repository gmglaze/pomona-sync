"""Album decisions shared by the uploader and the preview, before any tag is written:
genre (and the Korean-only K-Pop rule), Apple catalogue titles and explicit flags, a missing cover, and the
lyrics-first explicit screen. Returns the cleaner's options plus findings for the log and report.

Explicit policy (streaming badges alone are not proof):
- Apple sells the album ONLY in an explicit edition and flags the track -> EXPLICIT is added (title and filename)
- Apple also sells a clean edition, or the folder is a download batch -> flagged for the explicit detector, not tagged
- published lyrics carry strong words that Apple doesn't flag -> flagged for the explicit detector
A title or filename already carrying EXPLICIT or CLEAN keeps it.
"""

import re
import urllib.request
from pathlib import Path

from . import catalog, lyricscheck, tagclean
from .mp3info import analyse


def local_tracks(folder: Path) -> list:
    out = []
    for f in sorted(Path(folder).glob("*.mp3")):
        t = tagclean.read_tags(f)
        trk = tagclean._txt(t, "TRCK") or ""
        m = re.match(r"\d+", trk)
        out.append(
            {
                "file": f.name,
                "n": int(m.group()) if m else None,
                "title": tagclean._txt(t, "TIT2") or "",
                "artist": tagclean._txt(t, "TPE1") or "",
                "duration": analyse(f)["total_time_ms"] / 1000,
                "has_cover": bool(t.getall("APIC")),
            }
        )
    return out


def _first_artist(a: str) -> str:
    return re.split(r";|&|,| x | feat\.? ", a or "", flags=re.I)[0].strip()


def decide(
    src: Path, rules: dict, genre_arg: str | None = None, library_genre=None, cache_dir: Path | None = None, log=print
):
    src = Path(src)
    cache_dir = Path(cache_dir or src / "_cache")
    p0 = tagclean.plan_album(src)
    local = local_tracks(src)
    kp, cr, lr = rules.get("kpop", {}), rules.get("catalog", {}), rules.get("lyrics_check", {})
    f = {"catalog": None, "titles": {}, "explicit": [], "flags": [], "notes": [], "lyrics": {}}
    names = [p0["album_artist"], p0["album"]] + [t["artist"] for t in local] + [t["title"] for t in local]
    korean = tagclean.is_korean(names, kp.get("artists", []))

    # 1. Apple catalogue
    cat = None
    per_track = (p0["album_artist"] or "").lower() in {
        x.lower() for x in cr.get("per_track_album_artists", ["Various Artists"])
    }
    if cr.get("enabled", True) and p0["album_artist"] and all(t["n"] for t in local):
        remix = re.compile(r"\b(remix|rmx|edit|flip|bootleg|mashup|vip mix|extended mix|club mix|dub)\b", re.I)
        lookups = [t for t in local if not (cr.get("skip_remixes_in_batches", True) and remix.search(t["title"]))]
        if per_track and len(lookups) < len(local):
            log(
                f"Apple catalogue: looking up {len(lookups)} of {len(local)} tracks "
                "(DJ remixes and edits aren't in Apple's catalogue)"
            )
        cat = (
            catalog.lookup_tracks(lookups, cache_dir, cr.get("country", "us"))
            if per_track or not p0["album"]
            else catalog.lookup_album(p0["album_artist"], p0["album"], local, cache_dir, cr.get("country", "us"))
        )
        f["catalog"] = cat
        if not cat["ok"]:
            log(f"Apple catalogue: {cat['reason']}; carrying on with the local rules")
    if cat and cat["ok"]:
        by_n = {t["n"]: t for t in local}
        if per_track:
            log(
                f"Apple catalogue (track by track): matched {len(cat['tracks'])} of {len(lookups)} looked up"
                + (f"; not found: {', '.join(f'{n:02d}' for n in cat['unmatched'])}" if cat["unmatched"] else "")
            )
        else:
            c, ed = cat["collection"], cat["editions"]
            edition = (
                "explicit and clean editions" if ed["explicit"] and ed["clean"] else (c.get("explicitness") or "?")
            )
            log(
                f"Apple catalogue: matched {len(cat['tracks'])} of {len(local)} tracks of '{c['name']}' "
                f"({c['genre']}, {c['year']}, {edition})"
                + (f"; not in this folder: {', '.join(cat['missing'])}" if cat["missing"] else "")
                + (
                    f"; no match for track(s) {', '.join(f'{n:02d}' for n in cat['unmatched'])}"
                    if cat["unmatched"]
                    else ""
                )
            )
            if cat["missing"]:
                f["notes"].append(f"Apple's album also has: {', '.join(cat['missing'])}")
            if c.get("year") and p0["year"] and c["year"] != p0["year"]:
                f["notes"].append(f"year: the files say {p0['year']}, Apple says {c['year']} (left as is)")
            if c.get("genre") == "K-Pop":
                korean = True
        both = (not per_track) and cat["editions"]["explicit"] and cat["editions"]["clean"]
        for n, t in sorted(cat["tracks"].items()):
            if per_track and t.get("genre") == "K-Pop":
                korean = True
            if (
                cr.get("apply_titles", True)
                and t["title"]
                and catalog.MARKER.sub("", t["title"]) != catalog.MARKER.sub("", by_n[n]["title"])
            ):
                f["titles"][n] = t["title"]
            if t.get("explicit_original") and not re.search(
                r"\b(EXPLICIT|CLEAN)\b", by_n[n]["title"] + " " + by_n[n]["file"]
            ):
                if per_track or both:
                    why = "Apple also sells a clean version" if (both or t.get("both_editions")) else "download batch"
                    f["flags"].append(
                        f"{n:02d} {t['title']}: explicit in Apple's original; {why}, "
                        "so run the explicit detector to tell which this copy is"
                    )
                else:
                    f["explicit"].append(n)
        # a missing cover: Apple's 600x600 one, album mode only (an exact album match)
        if (
            not per_track
            and cr.get("fetch_missing_cover", True)
            and not any(t["has_cover"] for t in local)
            and cat["collection"].get("artwork600")
        ):
            try:
                req = urllib.request.Request(cat["collection"]["artwork600"], headers={"User-Agent": catalog.UA})
                with urllib.request.urlopen(req, timeout=15) as r:
                    f["cover_jpeg"] = r.read()
                log(f"no cover in the files; using Apple's 600x600 cover ({len(f['cover_jpeg']) // 1024} KB)")
            except Exception as e:
                f["notes"].append(f"no cover in the files, and Apple's cover could not be fetched ({e})")

    # 2. lyrics-first screen
    if lr.get("enabled", True):
        album_for_lyrics = cat["collection"]["name"] if cat and cat["ok"] and not per_track else ""
        found = strong_tracks = 0
        for t in local:
            title = f["titles"].get(t["n"], t["title"])
            artist = _first_artist(t["artist"]) if per_track else (p0["album_artist"] or _first_artist(t["artist"]))
            r = lyricscheck.check(artist, title, album_for_lyrics, t["duration"], cache_dir)
            f["lyrics"][t["n"]] = {k: r.get(k) for k in ("found", "instrumental", "strong", "mild", "labels", "error")}
            found += bool(r.get("found"))
            strong_tracks += bool(r.get("strong"))
            if r.get("strong") and re.search(r"\bCLEAN\s*$", t["title"]):
                f["notes"].append(
                    f"{t['n']:02d} {title}: published lyrics have strong words; "
                    "this copy is marked CLEAN, so not flagged"
                )
            if (
                r.get("strong")
                and t["n"] not in f["explicit"]
                and not re.search(r"\b(EXPLICIT|CLEAN)\s*$", t["title"])
                and not any(x.startswith(f"{t['n']:02d} ") for x in f["flags"])
            ):
                f["flags"].append(
                    f"{t['n']:02d} {title}: published lyrics have {r['strong']} strong word(s) "
                    f"({', '.join(x for x in r['labels'])}) "
                    "but Apple doesn't flag it; run the explicit detector"
                )
        errs = sum(1 for x in f["lyrics"].values() if x.get("error"))
        log(
            "lyrics screen unavailable (no connection to lrclib.net); carrying on"
            if errs == len(local)
            else f"lyrics: found for {found} of {len(local)} tracks; strong words in {strong_tracks}"
            + (f"; {errs} lookup(s) failed" if errs else "")
        )
    log(
        f"explicit: EXPLICIT added to {len(f['explicit'])} track(s)"
        + (f" ({', '.join(f'{n:02d}' for n in f['explicit'])})" if f["explicit"] else "")
        + f"; {len(f['flags'])} flagged for the explicit detector"
    )
    for x in f["flags"]:
        log(f"  check: {x}")
    for x in f["notes"]:
        log(f"  note: {x}")

    # 3. genre
    def kpop(g):  # 'Asian Music' -> K-Pop only for Korean acts
        return "K-Pop" if g in kp.get("from_genres", []) and korean else g

    if per_track:
        korean = False  # a download batch mixes acts: no album-wide K-Pop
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
        lib, _seen = library_genre(p0["album_artist"] or "") if library_genre else (None, [])
        apple = cat["collection"]["genre"] if cat and cat["ok"] and not per_track else None
        genre = kpop(lib) if lib else ("K-Pop" if korean else (kpop(apple) if apple else None))
        src_ = (
            "your library's usual genre for this artist"
            if lib
            else ("Korean act" if korean and not apple else "Apple's genre")
        )
        log(f"genre missing in the files -> {genre} ({src_}; library: {lib}, Apple: {apple})")
    opts = {
        "feat_in_title": rules.get("feat_in_title", True),
        "feat_separators": rules.get("feat_separators", [";"]),
        "guest_out_of_artist": rules.get("guest_out_of_artist", True),
        "titles": f["titles"],
        "explicit": f["explicit"],
    }
    if genre:
        opts["genre"] = genre
    skip = rules.get("explicit_filename", {}).get("skip_album_artist_prefixes", [])
    opts["rename_marked"] = not any((p0["album_artist"] or "").startswith(x) for x in skip)
    if f.get("cover_jpeg"):
        opts["cover_jpeg"] = f["cover_jpeg"]
    opts["keep_optional"] = (rules.get("tag_policy") or {}).get("keep_when_present", list(tagclean.DEFAULT_OPTIONAL))
    opts["share_cover"] = not per_track  # download batches: every track keeps its own art
    summary = {k: v for k, v in f.items() if k != "cover_jpeg"}
    return opts, summary
