"""The clean versions for sale found for the owner's albums, and what the window shows of them (17 Dec 2026, owner: "a
small dollar sign icon/button (with tooltip describing what is being offered) when there is an available clean
download, next to the track/album"). Kept in <data>/explicit/clean_offers.json, written crash-safe, never over a file
that couldn't be read (fsutil.read_json).

A record is one album, named by its tags (record_id: the album's match_key and its artist, so a folder filed away
or imported again is the same record): its folder now, its explicit songs (title and length), when it was imported and
last looked up, when the next look is due (a week on, for eight weeks after the import: clean releases sometimes come
later), its offers (stores/__init__.py: from every store looked in), and the ids of the offers the owner hid ("Not
interested"). The offer's id is made from the store, the song and the store's own ids.

An offer is shown only while it is useful: not hidden, and not once the album holds an OFFICIAL clean copy of that song
(or of every explicit song, for an album offer): a clean version from a store. Pomona's own clean edit (it carries the
POMONA_EDIT mark, or the plugin's records say it made it) never stops one: the owner still sees what the store sells. A
confirmed priced offer makes the $ button, and only that does; the search pages of the stores (stores/links.py) are a
menu of their own, never a $.

Nothing here reaches the internet: the lookups are in cleancheck.py, and a click opens a link this module builds from a
stored offer, or from a store and an album, and checks against that store's hosts (open_link)."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ... import config
from ...core import catalog, fsutil, tagclean
from . import stores
from .stores import JSONObject, matching

log = logging.getLogger(__name__)

WEEK = 7 * 86400.0
RECHECK_FOR = 56 * 86400.0  # a quiet look each week for eight weeks after the import
MAX_ALBUMS = 500  # the oldest records are let go past this
_lock = threading.RLock()
_clean_cache: dict[str, tuple[tuple[tuple[str, int], ...], dict[str, str]]] = {}


def file() -> Path:
    return config.DATA / "explicit" / "clean_offers.json"


def record_id(album: object, album_artist: object) -> str:
    """The album's record: its name without its edition and its artist, folded (what the iPod's tags say too)."""
    key = f"{catalog.match_key(str(album or ''))}|{catalog.title_key(str(album_artist or ''))}"
    return "a" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:14]


def _folder_key(folder: object) -> str:
    return os.path.normcase(os.path.normpath(str(folder)))


def offer_id(rid: str, offer: Mapping[str, Any]) -> str:
    ids = offer.get("ids") or {}
    raw = f"{rid}|{offer.get('store')}|{offer.get('kind')}|{matching.base_title(str(offer.get('song') or ''))}"
    raw += f"|{ids.get('collection_id')}|{ids.get('track_id')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---- the file ------------------------------------------------------------------------------------------------------
def load() -> dict[str, JSONObject]:
    """The records by id; {} for none. A file that can't be read now gives {} and save() refuses to write over it."""
    got = _read()
    return got if got is not None else {}


def _read() -> dict[str, JSONObject] | None:
    try:
        data = fsutil.read_json(file())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("clean_offers.json can't be read now (%s: %s): left as it is", type(e).__name__, e)
        return None
    recs = data.get("albums") if isinstance(data, dict) else None
    return {k: v for k, v in recs.items() if isinstance(v, dict)} if isinstance(recs, dict) else {}


def update(change: Any) -> Any:
    """Read the records, let change(records) edit them in place, and save them: under one lock, crash-safe, the
    oldest let go past MAX_ALBUMS. Returns what change returns; nothing is saved when the file can't be read."""
    import json

    with _lock:
        recs = _read()
        if recs is None:
            return None
        out = change(recs)
        if len(recs) > MAX_ALBUMS:
            old = recs
            keep = sorted(old, key=lambda k: float(old[k].get("imported") or 0.0), reverse=True)[:MAX_ALBUMS]
            recs = {k: old[k] for k in keep}
        f = file()
        f.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_text(f, json.dumps({"version": 1, "albums": recs}, indent=1))
        return out


# ---- records -------------------------------------------------------------------------------------------------------
def note_import(
    recs: dict[str, JSONObject],
    folder: Path,
    album: str,
    album_artist: str,
    artist: str,
    songs: list[JSONObject],
    now: float,
) -> tuple[str, bool]:
    """The album's record made or brought up to date from its folder after an import: (its id, whether a look is due
    now): a new record, or one whose explicit songs are not the ones it has. Otherwise the schedule stands."""
    rid = record_id(album, album_artist)
    rec = recs.get(rid)
    titles = [matching.base_title(s["title"]) for s in songs]
    if rec is None:
        recs[rid] = {
            "id": rid,
            "folder": str(folder),
            "album": album,
            "album_artist": album_artist,
            "artist": artist,
            "explicit": songs,
            "collection_id": None,
            "imported": now,
            "checked": None,
            "next_check": now,
            "checks": 0,
            "offers": [],
            "hidden": [],
            "error": "",
        }
        return rid, True
    changed = titles != [matching.base_title(s["title"]) for s in rec.get("explicit") or []]
    rec.update(folder=str(folder), album=album, album_artist=album_artist, artist=artist, explicit=songs)
    if changed:
        rec["next_check"] = now
    return rid, changed


def due(recs: Mapping[str, JSONObject], now: float) -> list[str]:
    """The albums whose quiet look is due: no offer shown yet (none at all), a look set for now or earlier."""
    return [
        k
        for k, r in recs.items()
        if r.get("explicit")
        and not r.get("offers")
        and isinstance(r.get("next_check"), (int, float))
        and r["next_check"] <= now
    ]


def covered(rec: Mapping[str, Any], official: Iterable[str]) -> bool:
    """Whether every explicit song of an album's record has an official clean copy (official: the base titles that do):
    nothing more to look for, so its quiet look is not due again."""
    have = set(official)
    titles = [matching.base_title(str(s.get("title"))) for s in rec.get("explicit") or []]
    return bool(titles) and all(t in have for t in titles)


def official_titles(folder: object) -> set[str]:
    """The base titles of the songs a folder has an official clean copy of (clean_copies)."""
    return {t for t, how in clean_copies(folder).items() if how == "official"}


def finish(rec: JSONObject, offers: list[JSONObject], collection_id: object, now: float, error: str = "") -> None:
    """A look done (or failed): its offers kept (a hidden offer stays hidden), and the next look set a week on while
    the album is within eight weeks of its import and has no offer."""
    rid = str(rec["id"])
    before = {o.get("id"): o for o in rec.get("offers") or []}
    kept = []
    for found in offers:
        store = stores.by_id(found.get("store"))
        if store is None or not store.host_ok(found.get("url")):
            continue
        o = dict(found)
        o["id"] = offer_id(rid, o)
        if o["id"] in before:
            o["found"] = before[o["id"]].get("found", o.get("found"))
        kept.append(o)
    if not error:
        rec["offers"] = kept
        rec["collection_id"] = collection_id or rec.get("collection_id")
    rec["checked"], rec["error"] = now, error
    rec["checks"] = int(rec.get("checks") or 0) + 1
    again = now + WEEK
    rec["next_check"] = (
        again if not rec.get("offers") and again <= float(rec.get("imported") or 0.0) + RECHECK_FOR else None
    )


def hide(offer: str) -> bool:
    def go(recs: dict[str, JSONObject]) -> bool:
        for r in recs.values():
            if any(o.get("id") == offer for o in r.get("offers") or []):
                if offer not in r.setdefault("hidden", []):
                    r["hidden"].append(offer)
                return True
        return False

    return bool(update(go))


def moved(old: Path, new: Path) -> None:
    """Its albums' folder repointed after filing moved it."""

    def go(recs: dict[str, JSONObject]) -> None:
        for r in recs.values():
            if _folder_key(r.get("folder") or "") == _folder_key(old):
                r["folder"] = str(new)

    update(go)


def find_offer(offer: str) -> tuple[JSONObject, JSONObject] | None:
    for r in load().values():
        for o in r.get("offers") or []:
            if o.get("id") == offer:
                return r, o
    return None


# ---- what is already clean ----------------------------------------------------------------------------------------
def clean_copies(folder: object) -> dict[str, str]:
    """The CLEAN copies in a folder, by the song's base title: "official" (a clean version from a store, bought and
    converted) or "ours" (Pomona's own edit: it carries the POMONA_EDIT mark, or the plugin's own records say it made
    the copy, for an edit made before the mark existed). A copy is CLEAN when its title ends CLEAN or its ITUNESADVISORY
    is 2. Only an official copy settles a song (17 Dec 2026, owner): Pomona's own never stops an official offer being
    shown. Kept until a file of the folder changes."""
    p = Path(str(folder or ""))
    try:
        names = sorted(p.rglob("*.mp3"))
        sig = tuple((n.name, n.stat().st_mtime_ns) for n in names)
    except OSError:
        return {}
    hit = _clean_cache.get(str(p))
    if hit and hit[0] == sig:
        return hit[1]
    from mutagen.id3 import ID3

    made: set[str] | None = None
    out: dict[str, str] = {}
    for n in names:
        try:
            tags = ID3(str(n))
        except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a damaged tag; the song is left out
            log.debug("tags of %s not read: %s", n.name, e)
            continue
        title = str(tags["TIT2"].text[0]) if "TIT2" in tags and tags["TIT2"].text else ""
        adv = tags.getall("TXXX:ITUNESADVISORY")
        if not (title.endswith(" CLEAN") or any(x.text and str(x.text[0]) == "2" for x in adv)):
            continue
        if made is None:
            made = _made_here()
        ours = bool(tags.getall(f"TXXX:{tagclean.EDIT_MARK}")) or _key(n) in made
        key = matching.base_title(title)
        out[key] = "ours" if ours and out.get(key) != "official" else "official"
    _clean_cache[str(p)] = (sig, out)
    return out


def _key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _made_here() -> set[str]:
    """The paths of the clean copies the plugin's own records say it made."""
    from .explicit import pipeline, service

    try:
        return set(pipeline.made_index(service.store()))
    except Exception as e:  # noqa: BLE001 - an unreadable record folder must not hide offers; the marks still tell
        log.debug("the plugin's records not read: %s", e)
        return set()


# ---- the views -----------------------------------------------------------------------------------------------------
def price_text(price: object, currency: object) -> str:
    if not isinstance(price, (int, float)) or isinstance(price, bool):
        return "no price"
    cur = str(currency or "")
    return f"${price:.2f}" if cur in ("USD", "") else f"{price:.2f} {cur}"


def offer_view(o: JSONObject, settings: dict[str, object]) -> JSONObject:
    st = stores.by_id(o.get("store"))
    return {
        "id": o["id"],
        "store": o.get("store"),
        "store_name": st.name if st else str(o.get("store")),
        "kind": o.get("kind"),
        "song": o.get("song"),
        "name": o.get("name"),
        "collection": o.get("collection"),
        "price": o.get("price"),
        "currency": o.get("currency"),
        "price_text": price_text(o.get("price"), o.get("currency")),
        "songs": o.get("songs") or 0,
        "opens": st.opens(settings) if st else "",
    }


def _menu(settings: dict[str, object]) -> list[JSONObject]:
    """The stores of the "Find a clean version" menu, in its order: {store, name}. Never a URL: the open route builds
    the link from the store and the words."""
    return [{"store": s.id, "name": s.name} for s in stores.enabled(settings, "search")]


def _tip(items: list[JSONObject], what: str, ours: bool = False) -> str:
    """The $ button's tooltip: only confirmed offers, best price first, and where a click goes. ours: the album holds
    Pomona's own clean edit, which is said first."""
    opts = "; ".join(
        f"{i['price_text']} {i['store_name']}"
        + (f" ({i['collection']}" + (f", {i['songs']} songs" if i["songs"] else "") + ")")
        for i in items
    )
    head = f"You have Pomona's clean edit; {items[0]['store_name']} sells the official clean version" if ours else what
    return f"{head}: {opts}. Opens {items[0]['opens']} to buy the best price: {items[0]['store_name']}."


def album_view(rec: JSONObject, settings: dict[str, object], window_clean: set[str] | None = None) -> JSONObject:
    """What the window shows for an album: its shown offers by song and for the album, best price first, and the
    tooltips. A song with an official clean copy in the folder shows nothing; one with only Pomona's own edit shows its
    offers (its tooltip says so). window_clean: base titles to take as official (the tests)."""
    have = clean_copies(rec.get("folder"))
    official = {t for t, how in have.items() if how == "official"} | (window_clean or set())
    hidden = set(rec.get("hidden") or [])
    ids = {s.id for s in stores.enabled(settings)}
    shown = [o for o in rec.get("offers") or [] if o.get("id") not in hidden and o.get("store") in ids]
    explicit = [s["title"] for s in rec.get("explicit") or []]
    left = [t for t in explicit if matching.base_title(t) not in official]
    songs: list[JSONObject] = []
    for title in explicit:
        key = matching.base_title(title)
        mine = [o for o in shown if o.get("kind") == "song" and matching.base_title(str(o.get("song"))) == key]
        views = [offer_view(o, settings) for o in matching.best_first(mine)] if title in left else []
        ours = have.get(key) == "ours"
        songs.append(
            {
                "title": title,
                "done": title not in left,
                "ours": ours,
                "offers": views,
                "tip": _tip(views, "Clean version for sale", ours) if views else "",
            }
        )
    albums = [o for o in shown if o.get("kind") == "album"]
    album = [offer_view(o, settings) for o in matching.best_first(albums)] if left else []
    return {
        "id": rec["id"],
        "folder": rec.get("folder"),
        "album": rec.get("album"),
        "album_artist": rec.get("album_artist"),
        "artist": rec.get("artist"),
        "checked": rec.get("checked"),
        "error": rec.get("error") or "",
        "offers": album,
        "tip": _tip(album, "Clean album for sale") if album else "",
        "songs": songs,
        "menu": _menu(settings),
        "any": bool(album) or any(s["offers"] for s in songs),
    }


def views_for(
    settings: dict[str, object], songs: Iterable[Mapping[str, Any]] = (), folders: Iterable[object] = ()
) -> JSONObject:
    """POST offers: for the songs as the window lists them (id, title, album, album artist) and for folders (Activity's
    rows): the song's offers by id, the albums' views, and the folders' views, only where a confirmed priced offer
    is shown. official: the ids of the window's songs that have an official clean copy in their album's folder (the
    menu isn't shown for them)."""
    recs = load()
    by_folder = {_folder_key(r.get("folder") or ""): r for r in recs.values()}
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for s in songs:
        groups.setdefault(record_id(s.get("album"), s.get("album_artist")), []).append(s)
    out_songs: dict[str, JSONObject] = {}
    out_albums: list[JSONObject] = []
    official: list[str] = []
    for rid, group in groups.items():
        rec = recs.get(rid)
        if rec is None:
            continue
        v = album_view(rec, settings)
        done = {matching.base_title(x["title"]) for x in v["songs"] if x["done"]}
        official += [str(s.get("id")) for s in group if matching.base_title(str(s.get("title"))) in done]
        if not v["any"]:
            continue
        out_albums.append(
            {**v, "window_album": group[0].get("album"), "window_album_artist": group[0].get("album_artist")}
        )
        for s in group:
            title = matching.base_title(str(s.get("title")))
            mine = next((x for x in v["songs"] if matching.base_title(x["title"]) == title and x["offers"]), None)
            if mine:
                out_songs[str(s.get("id"))] = mine
    out_folders = {}
    for f in folders:
        rec = by_folder.get(_folder_key(f))
        if rec is not None:
            v = album_view(rec, settings)
            if v["any"]:
                out_folders[str(f)] = v
    return {
        "songs": out_songs,
        "albums": out_albums,
        "folders": out_folders,
        "official": official,
        "menu": _menu(settings),
    }


def tile_view(folder: object, album: object, album_artist: object, settings: dict[str, object]) -> JSONObject | None:
    """An album's tile in Cleanup: the album's record by its folder, else by its tags (None when it has none)."""
    recs = load()
    rec = next((r for r in recs.values() if _folder_key(r.get("folder") or "") == _folder_key(folder)), None)
    rec = rec or recs.get(record_id(album, album_artist))
    return album_view(rec, settings) if rec else None


# ---- a click -------------------------------------------------------------------------------------------------------
def open_link(body: Mapping[str, Any], settings: dict[str, object]) -> str:
    """The link a click opens, for a stored offer (body: offer, an id) or a search-link store's page (body: store, and
    the words: artist, album, and the song's title for a song): built here, never a URL from the window, and checked
    against the store's https hosts. ValueError (in the user's words) for anything else."""
    if isinstance(body.get("offer"), str):
        found = find_offer(body["offer"])
        if found is None or body["offer"] in found[0].get("hidden", []):
            raise ValueError("that offer is gone")
        store = stores.by_id(found[1].get("store"))
        if store is None or store.kind != "priced" or not store.host_ok(found[1].get("url")):
            raise ValueError("that offer's link isn't one of its store's own")
        return store.final_url(str(found[1]["url"]), settings)
    store = stores.by_id(body.get("store"))
    if not isinstance(store, stores.SearchStore):
        raise ValueError("which store?")
    words = [body.get(k) for k in ("artist", "album", "song")]
    if not all(w is None or (isinstance(w, str) and len(w) <= 200) for w in words) or not (
        words[0] or words[1] or words[2]
    ):
        raise ValueError("what to look for?")
    url = store.link(str(words[0] or ""), str(words[1] or ""), words[2] or None)
    if not store.host_ok(url):
        raise ValueError("that link isn't one of its store's own")
    return url
