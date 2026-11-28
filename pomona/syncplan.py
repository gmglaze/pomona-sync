"""Plan how to make an album on the iPod match a folder, in ONE sync session.

Each folder track is paired with an iPod track by, in order: the same bytes (wherever it is numbered), the same
audio (title and length), then the same track number. "The same bytes" can only mean the same file size, as that is
all the iPod's database records. It can't be checked against the length either: for songs iTunes synced, the
iPod's length can be seconds off the file's (5 s seen on a 3:29 song). So it never outweighs a switch between CLEAN
and not-CLEAN. Then for each folder track:
  same     the iPod already has these bytes (by size), or the same audio with the same tags
  update   same audio (equal length and bit rate) but tags or cover differ: fix them in place, no audio re-sent
  replace  different audio: the old track goes, the new one comes in its slot, keeping date added and plays
  add      the iPod has no track with this number
and for each iPod track whose number is not in the folder:
  remove   only if the caller asks (remove_missing), since a partial folder would otherwise empty the album
"""

import json
import shutil
from pathlib import Path

from .core import plan
from .core.catalog import title_key
from .core.tagclean import title_marker

META = (
    ("title", "title"),
    ("artist", "artist"),
    ("genre", "genre"),
    ("year", "year"),
    ("bpm", "bpm"),
    ("content_rating", "content_rating"),
)


def ipod_album(dbdir: Path, album: str, album_artist: str) -> list:
    """Tracks of the album on the iPod (exact name, then case-insensitive), with their audio format."""
    rows = plan.find_items(dbdir, album=album, album_artist=album_artist)
    if not rows:
        rows = [
            t
            for t in plan.find_items(dbdir, album=None)
            if (t["album"] or "").casefold() == album.casefold()
            and (t["album_artist"] or "").casefold() == (album_artist or "").casefold()
        ]
    if rows:
        pids = json.dumps([int(r["item_pid"]) for r in rows])  # one bound parameter, read back with json_each
        c, tmp = plan.open_copy(dbdir)
        try:
            fmt = {
                pid: (br, sr)
                for pid, br, sr in c.execute(
                    "select item_pid, bit_rate, sample_rate from item_playback "
                    "where item_pid in (select value from json_each(?))",
                    (pids,),
                )
            }
            extra = {
                pid: (g, y, b, cr)
                for pid, g, y, b, cr in c.execute(
                    """select i.item_pid, g.genre, e.year, e.bpm, e.content_rating
                    from item i join item_extra e using(item_pid)
                    left join genre g on g.genre_id=i.genre_id where i.item_pid in (select value from json_each(?))""",
                    (pids,),
                )
            }
        finally:
            c.close()
            shutil.rmtree(tmp, ignore_errors=True)
        for r in rows:
            r["bit_rate"], r["sample_rate"] = fmt.get(r["item_pid"], (None, None))
            r["genre"], r["year"], r["bpm"], r["content_rating"] = extra.get(r["item_pid"], (None, None, None, 0))
    return rows


def _norm(v):
    if v in (None, "", 0):
        return None
    return str(v).strip()


def _shown(v):
    """A value as the plan's reasons show it: trimmed, except a string whose only difference is its spaces."""
    if v in (None, "", 0):
        return None
    return v if isinstance(v, str) and v != v.strip() else str(v).strip()


# The iPod files artists by a case-blind key: "Nova McKay" lands on an existing "Nova Mckay" row,
# so a case-only artist change can never take. Compare artists without case.
CASE_BLIND = {"artist"}


# Titles are compared exactly, spaces included: the cleaned copy's title is trimmed, so an iPod title that still
# ends in a space ("Second Song ") is an update that takes, not a "same" that the after-send check then
# reports as a mismatch.
EXACT = {"title"}


def same_value(k, a, b):
    if k in EXACT:
        return (str(a) if _norm(a) else None) == (str(b) if _norm(b) else None)
    a, b = _norm(a), _norm(b)
    if k in CASE_BLIND and a and b:
        return a.casefold() == b.casefold()
    return a == b


def _is_clean(title, rating=0):
    m = title_marker(title)
    return m == "CLEAN" if m else int(rating or 0) == 2


def plan_album(cleaned: list, sizes: dict, ipod: list, remove_missing: bool = False) -> dict:
    """cleaned: plan.read_album_folder() rows of the cleaned copies (+ "has_cover");
    sizes: cleaned path -> set of byte sizes that count as identical (cleaned copy, source file);
    ipod: ipod_album() rows."""
    if not ipod:
        return {
            "mode": "new",
            "album_id": None,
            "actions": [
                {"action": "add", "n": t["track"], "title": t["title"], "path": t["path"], "reasons": ["new album"]}
                for t in cleaned
            ],
            "counts": {"add": len(cleaned)},
        }
    album_ids = {t["album_pid"] for t in ipod}
    free = {t["sync_id"]: t for t in ipod}
    pairs = {}  # local path -> iPod row

    def same_audio(t, x):
        return abs((x["total_time_ms"] or 0) - t["total_time_ms"]) <= 60 and (x.get("bit_rate") or 0) == t["bit_rate"]

    # 1. the exact bytes, wherever they are numbered; 2. the same audio by title and length; 3. the same slot
    for rule in ("bytes", "audio", "slot"):
        for t in sorted(cleaned, key=lambda x: x["track"]):
            if t["path"] in pairs:
                continue
            cands = [
                x
                for x in free.values()
                if (rule == "bytes" and x["file_size"] in sizes.get(t["path"], set()))
                or (rule == "audio" and title_key(x["title"]) == title_key(t["title"]) and same_audio(t, x))
                or (rule == "slot" and x["track"] == t["track"])
            ]
            if not cands:
                continue
            cands.sort(key=lambda x: (x["track"] != t["track"], abs((x["total_time_ms"] or 0) - t["total_time_ms"])))
            pairs[t["path"]] = free.pop(cands[0]["sync_id"])
    actions = []
    for t in sorted(cleaned, key=lambda x: x["track"]):
        old = pairs.get(t["path"])
        if not old:
            actions.append(
                {
                    "action": "add",
                    "n": t["track"],
                    "title": t["title"],
                    "path": t["path"],
                    "reasons": ["not on the iPod"],
                }
            )
            continue
        base = {
            "n": t["track"],
            "title": t["title"],
            "path": t["path"],
            "ipod_id": old["sync_id"],
            "ipod_title": old["title"],
            "plays": old["play_count_user"] or 0,
        }
        identical = old["file_size"] in sizes.get(t["path"], set())
        # A clean edit has the same length and bit rate as its explicit original, and re-encoded at the same bit rate
        # its file can have the same size too, so neither length nor size can tell them apart: a switch between CLEAN
        # and not-CLEAN always means new audio (a harmless re-send if it was only a retag). Taking it for the same
        # bytes would leave the explicit audio on the iPod under the CLEAN title.
        swap = _is_clean(t["title"]) != _is_clean(old["title"], old.get("content_rating"))
        if swap:
            why = (
                "clean version replaces the explicit one"
                if _is_clean(t["title"])
                else "explicit original replaces the clean version"
            )
            actions.append({**base, "action": "replace", "reasons": [why]})
            continue
        if not (identical or same_audio(t, old)):
            why = (
                f"different audio ({_mmss(old['total_time_ms'])} {old.get('bit_rate') or '?'} kbps on the iPod, "
                f"{_mmss(t['total_time_ms'])} {t['bit_rate']} kbps here)"
            )
            actions.append({**base, "action": "replace", "reasons": [why]})
            continue
        fields, reasons = {}, []
        for k_local, k_ipod in META:
            a, b = t.get(k_local), old.get(k_ipod)
            if _norm(a) and not same_value(k_local, a, b):
                fields[k_local] = t[k_local]
                reasons.append(f"{k_local}: {_shown(b)!r} -> {_shown(a)!r}")
        if old["track"] != t["track"]:
            fields["track"] = t["track"]
            reasons.append(f"track number: {old['track']} -> {t['track']}")
        if t.get("has_cover") and not old.get("art_token"):
            fields["cover"] = True
            reasons.append("cover missing on the iPod")
        actions.append({**base, "action": "update" if fields else "same", "fields": fields, "reasons": reasons})
    used = {x["sync_id"] for x in pairs.values()}
    local_n = {t["track"] for t in cleaned}
    for t in ipod:
        if t["sync_id"] in used:
            continue
        dup = t["track"] in local_n
        actions.append(
            {
                "action": "remove" if remove_missing else "keep",
                "n": t["track"],
                "title": t["title"],
                "ipod_id": t["sync_id"],
                "plays": t["play_count_user"] or 0,
                "reasons": ["another copy with a track number the folder uses" if dup else "not in the folder"],
            }
        )
    counts = {}
    for a in actions:
        counts[a["action"]] = counts.get(a["action"], 0) + 1
    split = len(album_ids) > 1
    return {
        "mode": "update",
        "album_id": None if split else next(iter(album_ids)),
        "split_on_ipod": split,
        "actions": actions,
        "counts": counts,
        "ipod_tracks": len(ipod),
    }


def _mmss(ms):
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"
