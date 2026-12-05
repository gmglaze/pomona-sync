"""Command line. Everything the window does, scriptable:

  pomona                                   open the app window (default)
  pomona ui [paths...]                     same, and start checking the given album folders
  pomona serve [--port N]                  run only the local API (for automation / a background service);
                                           a random port unless --port, written with the token to app.port
  pomona status                            the iPod and the last library snapshot
  pomona refresh                           read the iPod's library now
  pomona list [--album A] [--search S] [--attention]
  pomona preview <folder> [--only FILE ...] [--remove-missing]
  pomona send <folder> [--only FILE ...] [--remove-missing] [--rebuild] [--genre G] --yes
                                             (--only: just these songs of the folder; the album's others stay as they are)
  pomona replace <file> (--id SYNC_ID | --album A --track N) [--new-date] --yes
  pomona remove (--id SYNC_ID ... | --album A [--track N] [--title T]) --yes
  pomona audit <folder> [--recursive] [--full]   check album folders against the tag policy (changes nothing)
  pomona fix-tags <folder> [--recursive] [--full] --yes   fix them in place (old tags backed up for an exact restore)
  pomona restore-tags <job id | backup folder | music folder> [--only FILE] [--into FOLDER] [--yes]
                                           put back the tags a write-back replaced (a music folder: the newest backup
                                           of each of its files); refuses any file that changed since.
                                           --into: the music folder of a backup made by 1.0.0 (no manifest)
  pomona flag-explicit [--yes]             set the iPod's E flag from EXPLICIT / CLEAN titles
  pomona fix-covers [--id SYNC_ID ...] [--yes]     find covers for songs without one
  pomona set-cover IMAGE --id SYNC_ID ... [--yes]  set (or replace) songs' cover from an image file
  pomona renumber SYNC_ID=N ... [--yes]    fix track numbers in place
  pomona remove-duplicates [--yes]         remove exact second copies inside albums

Without --yes, every command that would change the iPod or your files only shows what it would do (the iPod's
songs as of its last read; `pomona refresh` reads it again)."""  # noqa: E501 - argparse prints this as written

import argparse
import logging
import os
import time
from pathlib import Path
from typing import NoReturn

from . import config, jobs

log = logging.getLogger(__name__)  # nothing configures logging here: warnings and worse go to stderr, the rest nowhere


def _mgr() -> jobs.Manager:
    from . import plugins

    plugins.first_start()  # an install that used Explicit content before keeps it on, as the app would decide
    return jobs.Manager(art=None, fake_device=bool(os.environ.get("POMONA_FAKE")))


def _run(m: jobs.Manager, job: jobs.Job) -> int:
    job.listener = lambda j, line: print(line, flush=True)
    m.run_now(job)
    print(f"-> {job.state}{' ' + job.verdict if job.verdict else ''}{(': ' + job.error) if job.error else ''}")
    return 0 if job.state == "done" and job.verdict in ("PASS", "READY", None) else 1


def _fmt(ms: float | None) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


def _find(snap, album=None, track=None, title=None, ids=None):
    out = []
    for s in snap["songs"]:
        if ids and s["id"] not in ids:
            continue
        if album and s["album"].casefold() != album.casefold():
            continue
        if track and s["track"] != track:
            continue
        if title and title.casefold() not in s["title"].casefold():
            continue
        out.append(s)
    return out


def _parser():
    """The command line: each subcommand names the function that runs it (func)."""
    ap = argparse.ArgumentParser(
        prog="pomona", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("ui")
    p.add_argument("paths", nargs="*")
    p.add_argument("--fake", action="store_true")
    p.add_argument("--port", type=int, default=0)
    p.set_defaults(func=_cmd_ui)
    p = sub.add_parser("serve")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--fake", action="store_true")
    p.set_defaults(func=_cmd_serve)
    sub.add_parser("status").set_defaults(func=_cmd_status)
    sub.add_parser("refresh").set_defaults(func=_cmd_refresh)
    p = sub.add_parser("list")
    p.add_argument("--album")
    p.add_argument("--search")
    p.add_argument("--attention", action="store_true")
    p.set_defaults(func=_cmd_list)
    p = sub.add_parser("preview")
    p.add_argument("folder")
    p.add_argument("--remove-missing", action="store_true")
    p.add_argument("--genre")
    p.add_argument("--only", nargs="+")
    p.set_defaults(func=_cmd_preview)
    p = sub.add_parser("send")
    p.add_argument("folder")
    p.add_argument("--remove-missing", action="store_true")
    p.add_argument("--only", nargs="+")
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--genre")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_send)
    p = sub.add_parser("replace")
    p.add_argument("file")
    p.add_argument("--id")
    p.add_argument("--album")
    p.add_argument("--track", type=int)
    p.add_argument("--new-date", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_replace)
    p = sub.add_parser("remove")
    p.add_argument("--id", nargs="*")
    p.add_argument("--album")
    p.add_argument("--track", type=int)
    p.add_argument("--title")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_remove)
    for name in ("audit", "fix-tags"):
        p = sub.add_parser(name)
        p.add_argument("folder")
        p.add_argument("--recursive", action="store_true")
        p.add_argument("--full", action="store_true")
        p.add_argument("--yes", action="store_true")
        p.add_argument("--verbose", action="store_true")
        p.set_defaults(func=_cmd_audit)
    p = sub.add_parser("flag-explicit")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_flag_explicit)
    p = sub.add_parser("fix-covers")
    p.add_argument("--id", nargs="*")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_fix_covers)
    p = sub.add_parser("set-cover")
    p.add_argument("image")
    p.add_argument("--id", nargs="+", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_set_cover)
    p = sub.add_parser("renumber")
    p.add_argument("pairs", nargs="+", help="SYNC_ID=N ...")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_renumber)
    p = sub.add_parser("remove-duplicates")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_remove_duplicates)
    p = sub.add_parser("restore-tags")
    p.add_argument("where")
    p.add_argument("--only")
    p.add_argument("--into")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=_cmd_restore_tags)
    p = sub.add_parser("apple-driver", help="Apple's driver versions, each iPod's last good versions; --copy DIR")
    p.add_argument("--copy", metavar="DIR", help="copy the driver now in use into DIR/<versions>, with a manifest")
    p.set_defaults(func=_cmd_apple_driver)
    p = sub.add_parser("selfcheck", help="import everything the app needs at run time (used by the release build)")
    p.add_argument("--out")
    p.set_defaults(func=_cmd_selfcheck)
    return ap


def main(argv: list[str] | None = None) -> int | None:
    a = _parser().parse_args(argv)
    return getattr(a, "func", _cmd_ui)(a)  # no subcommand: open the window


# ---- one function per subcommand: a is the parsed command line, the return value the exit code ----------------


def _cmd_selfcheck(a: argparse.Namespace) -> int:
    return _selfcheck(a.out)


def _cmd_restore_tags(a: argparse.Namespace) -> int:
    return _restore_tags(a.where, a.only, a.yes, a.into)


def _cmd_ui(a: argparse.Namespace) -> int | None:
    from .app import run

    return run(
        getattr(a, "paths", []),
        fake=getattr(a, "fake", False) or bool(os.environ.get("POMONA_FAKE")),
        port=getattr(a, "port", 0),
    )


def _cmd_serve(a: argparse.Namespace) -> NoReturn:
    from . import housekeeping
    from .inbox import Inbox
    from .server import App, serve

    app = App(fake=a.fake or bool(os.environ.get("POMONA_FAKE")))
    h = serve(app, a.port)
    Inbox(app).start()
    housekeeping.start()
    print(f"Pomona API on http://127.0.0.1:{h.server_address[1]}/ (token in {config.DATA / 'app.port'})", flush=True)
    while True:
        time.sleep(3600)


def _cmd_apple_driver(a):
    from .devices import appledriver, knowngood, registry

    found = appledriver.versions(refresh=True)
    if not found:
        print("Apple's driver: nothing found (not Windows, or no Apple Mobile Device Service and USB driver)")
    for k, v in found.items():
        print(f"{appledriver.LABELS.get(k, k)}: {v}")
    for udid, d in registry.all_devices().items():
        rec = knowngood.load(udid)
        good = rec.get("good") or {}
        said = "; ".join(f"{knowngood.LABELS.get(k, k)} {v}" for k, v in good.items()) or "no good send recorded yet"
        print(f"{d.get('name') or udid}: {said}{' (' + rec['when'] + ')' if rec.get('when') else ''}")
    if a.copy:
        kept = appledriver.keep_copy(Path(a.copy), found=found)
        print(f"copied to {kept}" if kept else "nothing to copy")


def _cmd_status(a):
    m = _mgr()
    d = m.poll_device()
    s = m.snapshot
    print(
        f"iPod: {'connected' if d['connected'] else 'not connected'}"
        f"{' (' + d['error'] + ')' if d.get('error') else ''}; "
        f"iTunes running: {jobs.itunes_running()}"
    )
    if s:
        print(
            f"library snapshot {s['taken']}: {s['stats']['songs']} songs, {s['stats']['albums']} albums, "
            f"{s['stats']['missing_art']} without cover, {s['stats']['empty_album_records']} empty album records"
        )
    return 0


def _cmd_refresh(a: argparse.Namespace) -> int:
    return _run(_mgr(), jobs.Job("refresh", "Read the iPod's library", {}))


def _cmd_list(a: argparse.Namespace) -> int:
    s = _mgr().snapshot or {}
    if not s:
        print("no library snapshot yet: run 'pomona refresh'")
        return 1
    if a.album:
        for t in sorted(_find(s, album=a.album), key=lambda t: t["track"]):
            print(_song_line(t))
        return 0
    rows = _album_rows(s["albums"], a.search, a.attention)
    for x in rows:
        print(_album_line(x))
    print(f"{len(rows)} albums")
    return 0


def _song_line(t):
    return (
        f"{t['track']:3d}  {t['title'][:48]:48s}  {t['artist'][:28]:28s}  "
        f"{_fmt(t['ms']):>6s}  {'' if t['art'] else 'no cover'}  id {t['id']}"
    )


def _album_rows(albums, search=None, attention=False):
    """The albums `pomona list` shows: those whose name or album artist contains search, and with attention only
    those missing a cover or with a track number used twice."""
    rows = albums
    if search:
        rows = [x for x in rows if search.casefold() in (x["album"] + " " + x["album_artist"]).casefold()]
    if attention:
        rows = [x for x in rows if x["missing_art"] or x["duplicate_numbers"]]
    return rows


def _album_line(x):
    flags = (f"  {x['missing_art']} without cover" if x["missing_art"] else "") + (
        f"  duplicate numbers {x['duplicate_numbers']}" if x["duplicate_numbers"] else ""
    )
    return f"{x['album'][:44]:44s}  {x['album_artist'][:26]:26s}  {x['tracks']:3d} tracks{flags}"


def _cmd_preview(a: argparse.Namespace) -> int:
    """`pomona preview`, and `pomona send` without --yes (a dry run)."""
    m = _mgr()
    j = jobs.Job(
        "preview",
        "Check album",
        {"folder": a.folder, "remove_missing": a.remove_missing, "genre": a.genre, "files": a.only},
        device=False,
    )
    rc = _run(m, j)
    if j.state == "done" and j.result:
        _print_preview(j.result)
    if a.cmd == "send":
        print("dry run: add --yes to send")
    return rc


def _print_preview(result):
    """What a check found: every planned change (not the songs that stay the same), then its flags."""
    for act in result["plan"]["actions"]:
        if act["action"] != "same":
            print(f"  {act['action']:8s} #{act['n']:02d} {act['title']}  {'; '.join(act.get('reasons', []))}")
    for f in result["checks"].get("flags") or []:
        print(f"  check: {f}")


def _cmd_send(a: argparse.Namespace) -> int:
    if not a.yes:
        return _cmd_preview(a)
    return _run(
        _mgr(),
        jobs.Job(
            "send",
            "Send album",
            {
                "folder": a.folder,
                "remove_missing": a.remove_missing,
                "rebuild": a.rebuild,
                "genre": a.genre,
                "files": a.only,
            },
        ),
    )


def _cmd_replace(a: argparse.Namespace) -> int:
    m = _mgr()
    tid = a.id
    if not tid:
        hits = _find(m.snapshot or {"songs": []}, album=a.album, track=a.track)
        if len(hits) != 1:
            print(f"expected one track for --album/--track, found {len(hits)}")
            return 1
        tid = hits[0]["id"]
        print(f"replacing {hits[0]['album']} #{hits[0]['track']:02d} {hits[0]['title']}")
    if not a.yes:
        print("dry run: add --yes to replace")
        return 0
    return _run(m, jobs.Job("replace", "Replace track", {"file": a.file, "id": tid, "new_date": a.new_date}))


def _where(t) -> str:
    """A song as the dry runs list it: album, track number and title."""
    return f"{t['album']} #{t.get('track') or 0:02d} {t['title']}"


def _songs(m: jobs.Manager) -> list:
    return (m.snapshot or {"songs": []})["songs"]


def _dry_run(m: jobs.Manager, n: int, what: str) -> int:
    """The end of a dry run: what --yes would do, and how old the list is."""
    taken = (m.snapshot or {}).get("taken") or "never"
    print(f"dry run ({n} song{'s' if n != 1 else ''}, from the iPod as read at {taken}): add --yes to {what}")
    return 0


def _cmd_flag_explicit(a: argparse.Namespace) -> int:
    m = _mgr()
    if not a.yes:
        todo = [s for s in _songs(m) if s.get("flag")]
        for t in todo:
            print(f"  would flag {'explicit' if t['flag'] == 1 else 'clean'}: {_where(t)}")
        return _dry_run(m, len(todo), "set the flags")
    return _run(m, jobs.Job("flag_explicit", "Flag explicit and clean songs on the iPod", {}))


def _cmd_fix_covers(a: argparse.Namespace) -> int:
    m = _mgr()
    if not a.yes:
        want = set(a.id or [])
        todo = [s for s in _songs(m) if not s.get("art") and (not want or s["id"] in want)]
        for t in todo:
            print(f"  would look for a cover for: {_where(t)}")
        return _dry_run(m, len(todo), "look for covers")
    return _run(m, jobs.Job("fix_covers", "Find covers for songs without one", {"ids": a.id or []}))


def _cmd_audit(a: argparse.Namespace) -> int:
    """`pomona audit`, and `pomona fix-tags` (which writes only with --yes)."""
    m = _mgr()
    write = a.cmd == "fix-tags" and a.yes
    if a.cmd == "fix-tags" and not a.yes:
        print("dry run (same as audit): add --yes to fix the files")
    j = jobs.Job(
        "audit",
        "Check tags" if not write else "Fix tags",
        {"folder": a.folder, "recursive": a.recursive, "write": write, "full": a.full},
        device=False,
    )
    rc = _run(m, j)
    if a.verbose and j.result:
        _print_tag_changes(j.result)
    return rc


def _print_tag_changes(result):
    for f in result["folders"]:
        for c in f["changed"]:
            print(f"    {Path(f['folder']).name} / {c['file']}: {'; '.join(c['changes'])}")


def _not_read(ids) -> None:
    for i in ids:
        print(f"  id {i}: not in the last read of the iPod")


def _cmd_set_cover(a: argparse.Namespace) -> int:
    m = _mgr()
    img = str(Path(a.image).resolve())
    if not a.yes:
        by = {s["id"]: s for s in _songs(m)}
        for i in a.id:
            if i in by:
                print(f"  would set the cover of: {_where(by[i])} from {Path(img).name}")
        _not_read(i for i in a.id if i not in by)
        return _dry_run(m, sum(1 for i in a.id if i in by), "set the covers")
    return _run(m, jobs.Job("fix_covers", "Set covers from an image", {"images": {i: img for i in a.id}}))


def _cmd_renumber(a: argparse.Namespace) -> int:
    m = _mgr()
    nums = dict(x.split("=", 1) for x in a.pairs)
    if not a.yes:
        by = {s["id"]: s for s in _songs(m)}
        for i, n in nums.items():
            if i in by:
                print(f"  would renumber: {_where(by[i])} -> #{int(n):02d}")
        _not_read(i for i in nums if i not in by)
        return _dry_run(m, sum(1 for i in nums if i in by), "renumber")
    return _run(m, jobs.Job("renumber", "Fix track numbers", {"numbers": nums}))


def _cmd_remove_duplicates(a):
    m = _mgr()
    s = m.snapshot or {"albums": [], "songs": []}
    ids = [i for al in s["albums"] for i in al.get("dupes", [])]
    by = {x["id"]: x for x in s["songs"]}
    for i in ids:
        print(
            f"  {'removing' if a.yes else 'would remove'} extra copy: "
            f"{by[i]['album']} #{by[i]['track']:02d} {by[i]['title']}"
        )
    if not ids:
        print("no duplicate copies")
        return 0
    if not a.yes:
        print("dry run: add --yes to remove")
        return 0
    return _run(m, jobs.Job("remove", "Remove duplicate copies", {"ids": ids}))


def _cmd_remove(a: argparse.Namespace) -> int:
    m = _mgr()
    hits = _find(m.snapshot or {"songs": []}, album=a.album, track=a.track, title=a.title, ids=set(a.id or []))
    if not (a.id or a.album or a.title):
        print("give --id, --album or --title")
        return 1
    for t in hits:
        print(
            f"  {'removing' if a.yes else 'would remove'}: {t['album']} #{t['track']:02d} {t['title']} - {t['artist']}"
        )
    if not hits:
        print("nothing matches")
        return 1
    if not a.yes:
        print("dry run: add --yes to remove")
        return 0
    return _run(m, jobs.Job("remove", "Remove tracks", {"ids": [t["id"] for t in hits]}))


def _restore_tags(where: str, only: str | None = None, apply: bool = False, into: str | None = None) -> int:
    from .core import tagwriteback

    try:
        entries = (
            tagwriteback.legacy_entries(where, into)
            if into
            else tagwriteback.find_entries(where, config.REPORTS / "tag_backups")
        )
    except FileNotFoundError as e:
        print(e)
        return 1
    if not entries:
        print(f"no tag backups found for {where}")
        return 1
    out = tagwriteback.restore_entries(entries, only=only, apply=apply, log=print)
    for r in out:
        print(
            f"  {r['action']:14s} {r['file']}"
            + (f"  ({r['why']})" if r.get("why") else "")
            + (f"  -> {Path(r['restore_to']).name}" if r["restore_to"] != r["file"] and r["action"] != "skip" else "")
        )
    return 0 if all(r["action"] != "skip" for r in out) else 1


SELFCHECK_HANG_AFTER = 120.0  # seconds; the build's smoke test waits 300


def _selfcheck(out: str | None = None) -> int:
    """Import every module the app loads when it talks to a device, and find the files Set up audio scan copies
    from the app and what Pomona's own plugins need (their window files and their own selfcheck), so a build that
    left one out fails before release."""
    import faulthandler
    import importlib
    import traceback

    from .plugins import bundled

    # A build whose import hangs (a native library waiting on something) would otherwise sit there until CI gives up
    # with nothing to show: after HANG_AFTER seconds every thread's stack goes to <out>.stacks and the check exits.
    stacks = open(out + ".stacks", "w", encoding="utf-8") if out else None  # noqa: SIM115 - open until the end
    if stacks:
        faulthandler.dump_traceback_later(SELFCHECK_HANG_AFTER, exit=True, file=stacks)
    names = [
        "pomona.app",
        "pomona.server",
        "pomona.jobs",
        "pomona.library",
        "pomona.syncplan",
        "pomona.updater",
        *(
            f"pomona.core.{m}"
            for m in (
                "ipodsession",
                "atcsync",
                "grappa",
                "plan",
                "tagclean",
                "tagwriteback",
                "fsutil",
                "albumcheck",
                "catalog",
                "cover",
                "mp3info",
            )
        ),
        "pomona.plugins.external",
        "pomona.plugins.runtime",
        *bundled.names(),  # what a plugin from a folder may import (tools/build_exe.py bundles them by name)
        "pymobiledevice3.usbmux",
        "pymobiledevice3.lockdown",
        "pymobiledevice3.services.afc",
        "mutagen.id3",
        "PIL.Image",
        "cryptography.hazmat.primitives.ciphers",
    ]
    if os.name == "nt":
        names += ["webview", "webview.dom", "webview.platforms.edgechromium"]
    bad = []
    for n in names:
        try:
            importlib.import_module(n)
        except Exception:  # broad on purpose: the selfcheck lists every import that fails, whatever it raises
            bad.append(f"{n}: {traceback.format_exc(limit=1).strip().splitlines()[-1]}")
            log.debug("selfcheck: %s did not import", n, exc_info=True)
    from . import plugins
    from .updater import current_version

    plugins.register_builtin()
    missing = plugins.selfcheck()  # each of Pomona's own plugins, on or not (their modules and shipped files)
    text = f"Pomona {current_version()} selfcheck: {len(names) - len(bad)}/{len(names)} modules ok" + "".join(
        [f"\nFAIL {b}" for b in bad] + [f"\nFAIL missing from the build: {m}" for m in missing]
    )
    if stacks:
        faulthandler.cancel_dump_traceback_later()
        stacks.close()
        os.remove(stacks.name)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    print(text)
    return 1 if bad or missing else 0
