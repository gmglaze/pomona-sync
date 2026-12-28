"""Explicit content's routes in the local API (Plugin.routes), at /api/plugin/explicit/<name>, behind the checks every
route has (host, origin, token, size, JSON, and every path a request names checked like every path from the window):

  GET  queue          the listening queue (Cleanup, Explicit content)
  GET  setup          what Settings shows for Set up audio scan, and the last setup or removal (?size=1 also counts
                      what the worker folder takes, for the Remove confirm)
  GET  probe/<sha>/<file>.mp3   a probe excerpt, from <data>/explicit/probes/<sha>/ (the token may be in ?t=)
  POST decide         a listener's decision; Keep explicit also queues the mark job, once the song's file is checked
  POST songs          where the songs an import's checks flagged stand (the review sheet and Activity)
  POST evidence       for songs as the window lists them (Albums, Songs): what their lyrics say and where their scan
                      stands, their MP3 found on this PC (evidence.py; an album opened has its lyrics looked up)
  POST ask            the owner asks about songs: an album's tile in Cleanup with them, and a scan (asked.py)
  POST close          the owner closes an asked album's tile
  POST offers         the clean versions for sale for songs as the window lists them and for albums' folders (offers.py)
  POST offer_open     a click on a $ or an item of the "Find a clean version" menu: opens the store's page outside the
                      app (by the offer's id, or by a search-link store and the words; never a URL from the window)
  POST offer_hide     "Not interested": the offer is not shown again
  POST offer_check    Check again, for one album: the look for clean versions for sale, queued
  GET  unchecked      the albums with songs nothing could check for explicit words (unchecked.py)
  POST unchecked_check  Check now, for one of them (by its id): the look, queued
  POST ping           Settings' Test worker (the home server's worker when Settings send scans there)
  POST server_token   the home server's token saved (or removed, for ""); never sent back (GET setup says only
                      whether one is saved)
  POST setup          queue Set up audio scan
  POST remove_worker  queue the worker's removal

They were /api/explicit, /api/explicit_setup, /api/explicit_decide and so on before explicit content became a plugin;
only the window called them, and its scripts moved with the plugin."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.models import JSONObject
from .. import registry
from ..base import Params, Route

if TYPE_CHECKING:
    from ..runtime import Host
    from .explicit.service import Made, Scanning

log = logging.getLogger(__name__)
PREFIX = "explicit."  # the plugin's kinds of job, as the queue knows them
SETUP_JOBS = {"explicit.setup": "set up", "explicit.remove_worker": "removed"}
MAX_SONGS = 500  # songs one POST songs may ask about
_setup_lock = threading.Lock()  # one setup or removal queued at a time, even for two requests at once


def _plain_name(n: object) -> bool:
    """A file name on its own: no folder part, no .., no drive."""
    return isinstance(n, str) and n not in ("", ".", "..") and not any(c in n for c in "/\\\x00") and n[1:2] != ":"


def folder_paths(body: Params) -> list[object]:
    """The paths a scan or a POST songs names: the folder, or each named song in it (checked before anything runs)."""
    folder, files = body.get("folder"), body.get("files")
    if not isinstance(folder, str):
        raise ValueError("folder must be a path")
    if not files:
        return [folder]
    if not isinstance(files, list) or not all(_plain_name(f) for f in files):
        raise ValueError("files must be the names of songs in the folder")
    return [str(Path(folder) / str(f)) for f in files]


def _jobs(host: Host) -> list[Any]:
    return [j for j in host.runtime.manager.list_jobs() if str(j.kind).startswith(PREFIX)]


# ---- the albums imports flagged, for the tab's album tiles --------------------------------------------------------
def flagged(host: Host, body: dict[str, Any]) -> JSONObject:
    """The albums whose songs an import flagged as maybe explicit and that still wait in their folder
    (imports.flagged), newest first: each with its year and each flagged song's number, title, why it was flagged,
    where it stands now and what a scan found (the words heard, masked, and the scan's best probability); the scan
    plan for it, the newest, when there is one; and this plugin's plans still waiting, under way or stopped that no
    album here is for, so none counted in the tab's badge is out of sight. For its Cleanup tab (3 Dec 2026)."""
    from ... import config, imports, jobs
    from .. import registry
    from .explicit import service

    active = [(j.params, j.started) for j in _jobs(host) if j.kind == f"{PREFIX}scan" and j.state in jobs.ACTIVE]
    scanning, st = service.scanning_in(active), service.store()
    made = service.made_lookup(st)
    plans = sorted((p for p in host.proposals() if p.kind == "scan"), key=lambda p: p.created, reverse=True)
    albums, used = [], set()
    for imp in imports.flagged(host.runtime.manager):
        folder = Path(imp["folder"])
        songs = [_flagged_song(folder, f, st, scanning, made, imp["reasons"]) for f in imp["files"]]
        plan = next((p for p in plans if p.params.get("folder") == imp["folder"]), None)
        if plan:
            used.add(plan.id)
        albums.append(
            {
                "uid": imp["uid"],
                "folder": imp["folder"],
                "album": imp["album"] or folder.name,
                "album_artist": imp["album_artist"],
                "review": imp["review"],  # waiting for the owner to send it (Review and send), else sent and held
                "year": next((s.pop("year") for s in songs if s.get("year")), None),
                "songs": [{k: v for k, v in s.items() if k != "year"} for s in songs],
                "plan": {"id": plan.id, "state": plan.state, "note": plan.note} if plan else None,
                "asked": False,
                "art": None,
                "archive": False,
            }
        )
    _add_asked(host, albums, st, scanning, made)
    _add_offers(host, albums)
    other = [
        {"id": p.id, "title": p.title, "summary": p.summary, "state": p.state, "note": p.note}
        for p in plans
        if p.id not in used and p.state in ("waiting", "approved", "failed", "stopped")
    ]
    ready = config.settings().get("explicit_scan") is True and service.worker_setup()[0] is not None
    me = registry.REGISTRY.get("explicit")
    hands_off = bool(me and registry.config_of(me).hands_off)
    return {"albums": albums, "other": other, "ready": ready, "hands_off": hands_off}


def _add_offers(host: Host, albums: list[dict[str, Any]]) -> None:
    """Each tile's clean versions for sale (offers.tile_view): "clean" is its view, None for an album not looked up
    yet, and always None while the look is off (17 Dec 2026)."""
    from . import cleancheck, offers

    on = cleancheck.active(host.settings)
    for a in albums:
        a["clean"] = offers.tile_view(a["folder"], a["album"], a["album_artist"], host.settings) if on else None
        a["clean_on"] = on


def _add_asked(host: Host, albums: list[dict[str, Any]], st: Any, scanning: Scanning, made: Made) -> None:
    """The albums the owner asked about (asked.py), newest first, after the imports' (5 Dec 2026): a folder an import
    has a tile for already gets the songs asked about added to that tile; any other gets a tile of its own."""
    import os

    from . import asked as asked_mod

    by_folder = {os.path.normcase(os.path.normpath(a["folder"])): a for a in albums}
    for a in asked_mod.AskedStore(host.state_dir).all():
        folder = Path(a["folder"])
        if not folder.is_dir():
            continue
        have = by_folder.get(os.path.normcase(os.path.normpath(a["folder"])))
        named = {s["file"] for s in have["songs"]} if have else set()
        extra = [_flagged_song(folder, f, st, scanning, made, ["asked by you"]) for f in a["files"] if f not in named]
        for s in extra:
            s["why"] = "asked by you"
        if have:
            more = ({k: v for k, v in s.items() if k != "year"} for s in extra)
            have["songs"] = sorted([*have["songs"], *more], key=_by_n)
            continue
        albums.append(
            {
                "uid": asked_mod.uid(a["folder"]),
                "folder": a["folder"],
                "album": a["album"] or folder.name,
                "album_artist": a["album_artist"],
                "review": False,
                "year": next((s.pop("year") for s in extra if s.get("year")), None),
                "songs": sorted(({k: v for k, v in s.items() if k != "year"} for s in extra), key=_by_n),
                "plan": None,
                "asked": True,  # the owner's: closed with Close, never filed or sent from here
                "art": a["art"],
                "archive": registry.kept(a["folder"]),  # scanned there; cleaned only from a copy on this PC
            }
        )


def _by_n(s: dict[str, Any]) -> tuple[int, str]:
    return (s["n"] if isinstance(s.get("n"), int) else 9999, str(s.get("file")))


def _flagged_song(
    folder: Path, name: str, st: Any, scanning: Scanning, made: Made, reasons: list[str]
) -> dict[str, Any]:
    """One flagged song for an album tile: its number, title and year from its tags, why it was flagged (the
    import's reason that names its number), where it stands, and what a scan heard in it."""
    from mutagen.id3 import ID3

    from . import evidence
    from .explicit import service

    now = service.song(folder / name, st, scanning, made)
    n, title, year = None, Path(name).stem, None
    try:
        tags = ID3(str(folder / (now["now"] or name)))
        n = int(str(tags["TRCK"].text[0]).split("/")[0]) if "TRCK" in tags else None
        title = str(tags["TIT2"].text[0]) if "TIT2" in tags else title
        year = str(tags["TDRC"].text[0])[:4] if "TDRC" in tags else None
    except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a missing or damaged tag; its name shows
        log.debug("tags of %s not read for its tile: %s: %s", name, type(e).__name__, e)
    lyrics = evidence.file_lyrics(folder / (now["now"] or name))
    why = next((r for r in reasons if n is not None and r.split(" ", 1)[0].lstrip("0") == str(n)), "")
    why = why.split("may be explicit: ", 1)[-1] if "may be explicit: " in why else why.split(": ", 1)[-1]
    rec = st.load(now["sha"]) if now["sha"] else None
    # the words the scan kept: not one the lyrics have that it couldn't place, nor one it threw out as a misread (a
    # loop, a short tail window, under the gate): 3 Dec 2026, a dropped misread at 0.99 showed as "99% sure"
    heard = [c for c in (rec or {}).get("candidates") or [] if c.get("status") not in ("expected-unlocated", "dropped")]
    ev = [c["evidence"] for c in heard if isinstance(c.get("evidence"), dict)]  # what the scan's reads made of each
    best = max((e for e in ev if _num(e.get("p_max")) and e["p_max"] > 0), key=lambda e: e["p_max"], default=None)
    return {
        "file": name,
        "now": now["now"],
        "n": n,
        "title": title,
        "year": year,
        "why": why,
        "status": now["status"],
        "sha": now["sha"],  # its record: the listening queue's entry for it
        "pending": now["pending"],
        "note": now["note"],
        "scanned": rec is not None,
        "words": len(heard),
        "masked": [str(c.get("masked") or "") for c in heard][:4],
        "p": round(float(best["p_max"]), 2) if best else None,  # the surest word's: its probability and its reads
        "reads": [best["reads_agreeing"], best["reads_run"]] if best and _counts(best) else None,
        **lyrics,
        **({"language": now["language"]} if "language" in now else {}),  # the scan's, over the lyrics'
    }


def _num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _counts(e: dict[str, Any]) -> bool:
    return all(isinstance(e.get(k), int) and _num(e.get(k)) for k in ("reads_agreeing", "reads_run"))


# ---- the listening queue and its decisions ----------------------------------------------------------------------
def queue(host: Host, body: dict[str, Any]) -> JSONObject:
    from .explicit import service

    return service.queue()


def probe(host: Host, body: dict[str, Any]) -> Path | None:
    """A probe excerpt by the track's SHA-256 and its plain file name (the route's segments already matched them);
    None (404) for no such file."""
    from .explicit import service

    sha, name = body["parts"]
    return service.store().probe_file(sha, name)


def decide_paths(body: Params) -> list[object]:
    """Keep explicit writes to the song's file: that path, checked as every path the API writes is."""
    if body.get("action") != "keep_explicit":
        return []
    from .explicit import service
    from .explicit.record import check_sha

    rec = service.store().load(check_sha(body.get("sha")))
    if rec is not None and registry.kept(rec["file"]):
        raise ValueError(f"{rec['name']} can't be marked EXPLICIT: {service.ARCHIVE_ONLY}")
    return [rec["file"]] if rec is not None else []


def decide(host: Host, body: dict[str, Any]) -> JSONObject:
    """A listener's decision (service.decide). Keep explicit also queues the job that marks the song EXPLICIT."""
    from .explicit import service

    view = service.decide(body)
    kept = view.get("kept")
    if body.get("action") == "keep_explicit" and isinstance(kept, dict) and not kept.get("marked"):
        view["job"] = dict(host.queue("mark", {"tracks": [view["sha"]]}, f"Mark {view['name']} EXPLICIT"))
    return view


def songs(host: Host, body: dict[str, Any]) -> JSONObject:
    """Where each of these songs stands in the pipeline (the songs an import's checks flagged), and whether the audio
    scan is set up. Its paths are checked first, as for a scan."""
    from ... import jobs
    from .explicit import service

    files = body.get("files")
    if not isinstance(files, list) or not files or len(files) > MAX_SONGS:
        raise ValueError(f"files must name the songs (at most {MAX_SONGS})")
    scans = [(j.params, j.started) for j in _jobs(host) if j.kind == "explicit.scan" and j.state in jobs.ACTIVE]
    return service.songs(Path(str(body["folder"])), [str(f) for f in files], service.scanning_in(scans))


def evidence_route(host: Host, body: dict[str, Any]) -> JSONObject:
    """For songs as the window lists them, what their lyrics say and where their scan stands (evidence.py); lookup
    true (an album opened) looks up the lyrics not known yet, in the background."""
    from . import evidence

    songs = body.get("songs")
    if not isinstance(songs, list) or len(songs) > evidence.MAX_SONGS or not all(isinstance(s, dict) for s in songs):
        raise ValueError(f"songs must list the songs (at most {evidence.MAX_SONGS})")
    return evidence.songs_evidence(host, songs, body.get("lookup") is True)


def ask_paths(body: Params) -> list[object]:
    """An ask names a folder (an album in New) and its songs, or songs as the window lists them (found on this PC
    here, in the music folders, so no path comes from the request)."""
    return folder_paths(body) if body.get("folder") is not None else []


def ask(host: Host, body: dict[str, Any]) -> JSONObject:
    """The owner asks about songs (5 Dec 2026): an album folder and some or all of its songs (folder, files: none for
    all of them), or songs as the Albums and Songs views list them (songs: each found on this PC by its album). Each
    album gets a tile in Cleanup, Explicit content with these songs (asked.py); with scan, a scan of them starts too,
    again for the songs scanned before (rescan), once the audio scan is set up. Songs with no MP3 on this PC are named
    in missing."""
    from . import asked, evidence

    store = asked.AskedStore(host.state_dir)
    groups: list[tuple[Path, list[str], str, str, str | None]] = []
    missing: list[str] = []
    if body.get("folder") is not None:
        folder = Path(str(body["folder"]))
        files = [str(f) for f in body.get("files") or []] or _mp3s(folder)
        groups.append((folder, files, str(body.get("album") or ""), str(body.get("album_artist") or ""), None))
    else:
        songs = body.get("songs")
        if not isinstance(songs, list) or not songs or len(songs) > evidence.MAX_SONGS:
            raise ValueError(f"songs must list the songs (at most {evidence.MAX_SONGS})")
        for (album, album_artist), group in evidence.albums_of(s for s in songs if isinstance(s, dict)).items():
            where = host.local_album(album, album_artist)
            names = host.local_songs(where, group) if where else {}
            missing += [str(s.get("title") or "") for s in group if not names.get(str(s.get("id")))]
            found = [n for n in names.values() if n]
            if where and found:
                art = next((str(s["art"]) for s in group if isinstance(s.get("art"), str)), None)
                groups.append((where, list(dict.fromkeys(found)), album, album_artist, art))
    if not groups:
        making = " (the archive folder's album list is still being made: try again in a few minutes)"
        raise ValueError(
            "none of these songs has an MP3 that Pomona can find in your music folders or the archive folder"
            + (making if host.archive_state().get("making") else "")
        )
    out, started = [], []
    ready = evidence.scan_ready()
    for folder, files, album, album_artist, art in groups:
        a = store.add(folder, files, album, album_artist, art)
        out.append({"uid": asked.uid(a["folder"]), "folder": a["folder"], "files": files})
        evidence.look_up_files(folder / f for f in files)
        if body.get("scan") is True and ready:
            n = f"{len(files)} song{'s' if len(files) != 1 else ''}"
            title = f"Scan {n} of {album or folder.name} for explicit words"
            started.append(dict(host.queue("scan", {"folder": str(folder), "files": files, "rescan": True}, title)))
    return {"albums": out, "jobs": started, "missing": missing, "ready": ready, "archive": host.archive_state()}


def _mp3s(folder: Path) -> list[str]:
    try:
        return sorted(p.name for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".mp3")
    except OSError as e:
        raise ValueError(f"{folder.name} can't be listed: {e}") from e


def close(host: Host, body: dict[str, Any]) -> JSONObject:
    """The owner closes an asked album's tile (its songs' records stay)."""
    from . import asked

    tile = body.get("uid")
    if not isinstance(tile, str) or not tile.startswith("asked-"):
        raise ValueError("which album?")
    return {"closed": asked.AskedStore(host.state_dir).close(tile)}


# ---- clean versions for sale (offers.py, cleancheck.py; 17 Dec 2026) ---------------------------------------------
def open_url(url: str) -> None:
    """Open a link with the system's default handler, as the app opens its own (a seam for the tests)."""
    import webbrowser

    webbrowser.open(url)


def offers_route(host: Host, body: dict[str, Any]) -> JSONObject:
    """The offers to draw: for songs as the window lists them (each with id, title, album and album artist) and for
    folders; and the stores of the "Find a clean version" menu; looking: a first look for one of their albums is
    still running, so the window asks again shortly. Nothing at all while the look is off."""
    from . import cleancheck, offers

    songs, folders = body.get("songs") or [], body.get("folders") or []
    if not isinstance(songs, list) or not isinstance(folders, list) or len(songs) > 600 or len(folders) > 200:
        raise ValueError("songs and folders must be lists (at most 600 and 200)")
    if not cleancheck.active(host.settings):
        return {"on": False, "songs": {}, "albums": [], "folders": {}, "official": [], "menu": []}
    rows = [s for s in songs if isinstance(s, dict)]
    cleancheck.first_looks(host, rows)  # albums imported before this feature: one first look each, in the background
    got = offers.views_for(host.settings, rows, [f for f in folders if isinstance(f, str)])
    return {"on": True, **got, "looking": cleancheck.looking(rows)}  # looking: the window asks again in a moment


def offer_open(host: Host, body: dict[str, Any]) -> JSONObject:
    """Open a store page: the offer by its id, or a search-link store's page for words (artist, album, song). The link
    is built and checked here, never taken from the window; nothing is bought."""
    from . import cleancheck, offers

    if not cleancheck.active(host.settings):
        raise ValueError("looking for clean versions for sale is off")
    url = offers.open_link(body, host.settings)
    open_url(url)
    return {"opened": True}


def offer_hide(host: Host, body: dict[str, Any]) -> JSONObject:
    from . import offers

    offer = body.get("offer")
    if not isinstance(offer, str):
        raise ValueError("which offer?")
    return {"hidden": offers.hide(offer)}


def offer_check(host: Host, body: dict[str, Any]) -> JSONObject:
    """Check again for one album folder: the look is queued (a few seconds a song), and the window asks again."""
    from . import cleancheck

    if not cleancheck.active(host.settings):
        raise ValueError("looking for clean versions for sale is off in Settings")
    if body.get("folder") is not None:
        folder = Path(str(body["folder"]))
    else:  # the album's folder on this PC, found from its name (the menu's "Check the stores now")
        found = host.local_album(body.get("album"), body.get("album_artist"))
        if found is None:
            raise ValueError("that album's folder isn't on this PC")
        folder = found
    if not folder.is_dir():
        raise ValueError("that folder isn't there")
    if not cleancheck.explicit_songs(folder)[3]:
        raise ValueError("it has no explicit songs")
    return {"queued": cleancheck.check_again(host, folder)}


# ---- songs nothing could check (unchecked.py; 26 Dec 2026) --------------------------------------------------------
def unchecked_list(host: Host, body: dict[str, Any]) -> JSONObject:
    from . import unchecked

    return {"albums": unchecked.views()}


def unchecked_check(host: Host, body: dict[str, Any]) -> JSONObject:
    from . import unchecked

    rid = body.get("id")
    if not isinstance(rid, str) or rid not in unchecked.load():
        raise ValueError("which album?")
    if not unchecked.switched_on():
        raise ValueError("Apple's catalogue is switched off in Settings")
    return {"queued": unchecked.check_now(host, rid)}


def ping(host: Host, body: dict[str, Any]) -> JSONObject:
    from .explicit import service

    return service.ping()


def server_token(host: Host, body: dict[str, Any]) -> JSONObject:
    from .explicit import service

    return {"server_token": service.save_server_token(body.get("token", ""))}


# ---- Set up a home server (homeserver.py) ----------------------------------------------------------------------------
def kit_paths(body: Params) -> list[object]:
    """The folder the setup folder goes in, when the window names one (else Downloads)."""
    folder = body.get("folder")
    if folder in (None, ""):
        return []
    if not isinstance(folder, str):
        raise ValueError("folder must be a path")
    return [folder]


def server_kit(host: Host, body: dict[str, Any]) -> JSONObject:
    from . import homeserver

    folder = body.get("folder")
    return homeserver.make(Path(folder) if isinstance(folder, str) and folder else None)


def find_server(host: Host, body: dict[str, Any]) -> JSONObject:
    from . import homeserver

    return homeserver.find()


# ---- Set up audio scan and Remove (workersetup/) ---------------------------------------------------------------------
def _worker_jobs(host: Host) -> list[Any]:
    return [j for j in _jobs(host) if j.kind in SETUP_JOBS]


def setup_view(host: Host, body: dict[str, Any]) -> JSONObject:
    """What the Settings section shows, and the last setup or removal (Activity has its log)."""
    from ... import config
    from . import workersetup
    from .explicit import service

    made = _worker_jobs(host)
    view = workersetup.view(config.settings(), size=bool(body.get("size")))
    return {**view, "job": dict(made[-1].view()) if made else None, "server_token": bool(service.server_token())}


def _busy(host: Host) -> str | None:
    """What stops the worker being made or removed now: a setup or removal waiting or running."""
    from ... import jobs

    j = next((j for j in _worker_jobs(host) if j.state in jobs.ACTIVE), None)
    return SETUP_JOBS[j.kind] if j is not None else None


def set_up(host: Host, body: dict[str, Any]) -> JSONObject:
    """Queue the setup job (refused while a setup or removal is waiting or running, and when Settings name the user's
    own worker and the request doesn't say to replace them)."""
    from ... import config
    from . import workersetup

    params = workersetup.params(body, config.settings())
    with _setup_lock:
        if busy := _busy(host):
            raise ValueError(f"the audio worker is already being {busy}: Activity shows how far it has got")
        return dict(host.queue("setup", params, "Set up the audio scan"))


def remove_worker(host: Host, body: dict[str, Any]) -> JSONObject:
    """Queue the removal of the worker folder setup made (only a folder with Pomona's mark), refused while a scan, a
    clean, a setup or another removal is waiting or running."""
    from ... import jobs
    from . import workersetup

    params = workersetup.remove_params(body)
    with _setup_lock:
        if any(j.state in jobs.ACTIVE for j in _jobs(host)):
            raise ValueError(
                "the audio worker can't be removed while a scan, a clean or a setup is waiting or running: "
                "wait for it to end, or cancel it in Activity"
            )
        return dict(host.queue("remove_worker", params, "Remove the audio worker"))


ROUTES = (
    Route("queue", "GET", queue),
    Route("flagged", "GET", flagged),
    Route("setup", "GET", setup_view),
    # an excerpt: its track's SHA-256 and its file name (record.PROBE_NAME checks it again)
    Route("probe", "GET", probe, file=True, parts=(r"[0-9a-f]{64}", r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3")),
    Route("decide", "POST", decide, paths=decide_paths),
    Route("songs", "POST", songs, paths=folder_paths),
    Route("evidence", "POST", evidence_route),
    Route("ask", "POST", ask, paths=ask_paths),
    Route("close", "POST", close),
    Route("offers", "POST", offers_route),
    Route("offer_open", "POST", offer_open),
    Route("offer_hide", "POST", offer_hide),
    Route("offer_check", "POST", offer_check, paths=ask_paths),
    Route("unchecked", "GET", unchecked_list),
    Route("unchecked_check", "POST", unchecked_check),
    Route("ping", "POST", ping),
    Route("server_token", "POST", server_token),
    Route("server_kit", "POST", server_kit, paths=kit_paths),
    Route("find_server", "POST", find_server),
    Route("setup", "POST", set_up),
    Route("remove_worker", "POST", remove_worker),
)
