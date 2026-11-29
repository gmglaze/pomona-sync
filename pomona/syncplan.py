"""Plan how to make an album on the iPod match a folder, in ONE sync session.

Each folder track is paired with an iPod track by, in order: the same bytes (wherever it is numbered), the same
audio (title and length), then the same track number. "The same bytes" can only mean the same file size, as that is
all the iPod's database records; a file whose tags Pomona wrote back keeps the sizes it had before (its tag
backups record them), as a copy iTunes synced is the file as it was then. It can't be checked against the length
either: for songs iTunes synced, the iPod's length can be seconds off the file's (5 s seen on a 3:29 song). So it
never outweighs a switch between CLEAN and not-CLEAN. Then for each folder track:
  same     the iPod already has these bytes (by size), or the same audio with the same tags
  update   same audio (equal length and bit rate) but tags or cover differ: fix them in place, no audio re-sent
  replace  different audio: the old track goes, the new one comes in its slot, keeping date added and plays
  add      the iPod has no track with this number
and for each iPod track whose number is not in the folder:
  remove   only if the caller asks (remove_missing), since a partial folder would otherwise empty the album
"""

import json
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict, cast

from .core import plan
from .core.catalog import title_key
from .core.models import AlbumPlan, FolderTrack, IpodRow, PlanAction, SendTrack
from .core.tagclean import title_marker

META = (
    ("title", "title"),
    ("artist", "artist"),
    ("genre", "genre"),
    ("year", "year"),
    ("bpm", "bpm"),
    ("content_rating", "content_rating"),
)


def ipod_album(dbdir: Path, album: str, album_artist: str | None) -> list[IpodRow]:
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


def _norm(v: object) -> str | None:
    if v in (None, "", 0):
        return None
    return str(v).strip()


def _shown(v: object) -> str | None:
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


def same_value(k: str, a: object, b: object) -> bool:
    if k in EXACT:
        return (str(a) if _norm(a) else None) == (str(b) if _norm(b) else None)
    a, b = _norm(a), _norm(b)
    if k in CASE_BLIND and a and b:
        return a.casefold() == b.casefold()
    return a == b


def _is_clean(title: str | None, rating: int | None = 0) -> bool:
    m = title_marker(title)
    return m == "CLEAN" if m else int(rating or 0) == 2


def plan_album(
    cleaned: Sequence[SendTrack], sizes: Mapping[str, set[int]], ipod: Sequence[IpodRow], remove_missing: bool = False
) -> AlbumPlan:
    """cleaned: plan.read_album_folder() rows of the cleaned copies (+ "has_cover");
    sizes: cleaned path -> set of byte sizes that count as identical (cleaned copy, source file, and the source's
    sizes before earlier write-backs, from the tag backups: tagwriteback.sizes_before);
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
    pairs = _pairs(cleaned, sizes, ipod)
    actions = [_track_action(t, pairs.get(t["path"]), sizes) for t in sorted(cleaned, key=_slot)]
    actions += _leftover_actions(ipod, pairs, cleaned, remove_missing)
    split = len(album_ids) > 1
    return {
        "mode": "update",
        "album_id": None if split else next(iter(album_ids)),
        "split_on_ipod": split,
        "actions": actions,
        "counts": _counts(actions),
        "ipod_tracks": len(ipod),
    }


def _slot(t: FolderTrack) -> int:
    """A cleaned copy's track number, which the cleaner always writes (it refuses a file without one)."""
    return cast(int, t["track"])


class _Paired(TypedDict):
    """What every action on a folder track paired with an iPod track has."""

    n: int | None
    title: str | None
    path: str
    ipod_id: int
    ipod_title: str
    plays: int


def _same_audio(t: FolderTrack, x: IpodRow) -> bool:
    """A folder track t and an iPod track x hold the same audio: lengths within 60 ms, the same bit rate."""
    return abs((x["total_time_ms"] or 0) - t["total_time_ms"]) <= 60 and (x.get("bit_rate") or 0) == t["bit_rate"]


def _pairable(rule: str, t: SendTrack, x: IpodRow, sizes: Mapping[str, set[int]]) -> bool:
    if rule == "bytes":  # one of the sizes that count as these bytes
        return x["file_size"] in sizes.get(t["path"], set())
    if rule == "audio":  # the same title and the same audio
        return title_key(x["title"]) == title_key(t["title"]) and _same_audio(t, x)
    return x["track"] == t["track"]  # "slot": the same track number


def _pairs(cleaned: Sequence[SendTrack], sizes: Mapping[str, set[int]], ipod: Sequence[IpodRow]) -> dict[str, IpodRow]:
    """local path -> the iPod row it replaces or updates. Each rule pairs what the one before left, in track order:
    1. the exact bytes, wherever they are numbered; 2. the same audio by title and length; 3. the same slot.
    Among several candidates, one in the same slot wins, then the closest length."""
    free = {t["sync_id"]: t for t in ipod}
    pairs: dict[str, IpodRow] = {}
    for rule in ("bytes", "audio", "slot"):
        for t in sorted(cleaned, key=_slot):
            if t["path"] in pairs:
                continue
            cands = [x for x in free.values() if _pairable(rule, t, x, sizes)]
            if not cands:
                continue
            cands.sort(key=lambda x: (x["track"] != t["track"], abs((x["total_time_ms"] or 0) - t["total_time_ms"])))
            pairs[t["path"]] = free.pop(cands[0]["sync_id"])
    return pairs


def _track_action(t: SendTrack, old: IpodRow | None, sizes: Mapping[str, set[int]]) -> PlanAction:
    """What to do with one folder track, given the iPod track it is paired with (None: nothing on the iPod)."""
    if not old:
        return {
            "action": "add",
            "n": t["track"],
            "title": t["title"],
            "path": t["path"],
            "reasons": ["not on the iPod"],
        }
    base: _Paired = {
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
    if _is_clean(t["title"]) != _is_clean(old["title"], old.get("content_rating")):
        why = (
            "clean version replaces the explicit one"
            if _is_clean(t["title"])
            else "explicit original replaces the clean version"
        )
        return {**base, "action": "replace", "reasons": [why]}
    if not (identical or _same_audio(t, old)):
        why = (
            f"different audio ({_mmss(old['total_time_ms'])} {old.get('bit_rate') or '?'} kbps on the iPod, "
            f"{_mmss(t['total_time_ms'])} {t['bit_rate']} kbps here)"
        )
        return {**base, "action": "replace", "reasons": [why]}
    fields, reasons = _changed_fields(t, old)
    return {**base, "action": "update" if fields else "same", "fields": fields, "reasons": reasons}


def _changed_fields(t: SendTrack, old: IpodRow) -> tuple[dict[str, object], list[str]]:
    """(fields to update in place, the reason for each): tags, the track number, a cover the iPod lacks."""
    fields: dict[str, object] = {}
    reasons: list[str] = []
    for k_local, k_ipod in META:
        a, b = t.get(k_local), old.get(k_ipod)
        if _norm(a) and not same_value(k_local, a, b):
            fields[k_local] = a  # t[k_local]: a is set, so the key is there
            reasons.append(f"{k_local}: {_shown(b)!r} -> {_shown(a)!r}")
    if old["track"] != t["track"]:
        fields["track"] = t["track"]
        reasons.append(f"track number: {old['track']} -> {t['track']}")
    if t.get("has_cover") and not old.get("art_token"):
        fields["cover"] = True
        reasons.append("cover missing on the iPod")
    return fields, reasons


def _leftover_actions(
    ipod: Sequence[IpodRow], pairs: Mapping[str, IpodRow], cleaned: Sequence[SendTrack], remove_missing: bool
) -> list[PlanAction]:
    """The iPod tracks no folder track was paired with: removed only if the caller asks (remove_missing)."""
    used = {x["sync_id"] for x in pairs.values()}
    local_n = {t["track"] for t in cleaned}
    return [
        {
            "action": "remove" if remove_missing else "keep",
            "n": t["track"],
            "title": t["title"],
            "ipod_id": t["sync_id"],
            "plays": t["play_count_user"] or 0,
            "reasons": [
                "another copy with a track number the folder uses" if t["track"] in local_n else "not in the folder"
            ],
        }
        for t in ipod
        if t["sync_id"] not in used
    ]


def _counts(actions: list[PlanAction]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for a in actions:
        counts[a["action"]] = counts.get(a["action"], 0) + 1
    return counts


def _mmss(ms: float | None) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"
