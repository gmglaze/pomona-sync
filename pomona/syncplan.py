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
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TypedDict, cast

from .core import plan
from .core.albumpolicy import name_key
from .core.catalog import title_key
from .core.models import AlbumPlan, FolderTrack, IpodRow, PlanAction, RenamedFrom, SendTrack
from .core.tagclean import title_marker

META = (
    ("title", "title"),
    ("artist", "artist"),
    ("genre", "genre"),
    ("year", "year"),
    ("bpm", "bpm"),
    ("content_rating", "content_rating"),
)


def _ours(rows: Iterable[IpodRow]) -> list[IpodRow]:
    """The songs a computer synced: one with sync id 0 (bought from a store and added by the iPod itself, or added
    on it) can't be updated, replaced or removed by any computer, so a plan never pairs with it (3 Dec 2026: a store
    album the owner also keeps as his own MP3s would otherwise have been planned as updates to songs no sync can
    name)."""
    return [r for r in rows if r["sync_id"]]


def ipod_album(dbdir: Path, album: str, album_artist: str | None) -> list[IpodRow]:
    """Tracks of the album on the iPod (exact name, then case-insensitive), with their audio format: the ones a
    computer synced (_ours)."""
    rows = _ours(plan.find_items(dbdir, album=album, album_artist=album_artist))
    if not rows:
        rows = [t for t in _ours(plan.find_items(dbdir, album=None)) if _album_key(t) == _key(album, album_artist)]
    return _with_format(dbdir, rows)


def _key(album: str | None, album_artist: str | None) -> tuple[str, str]:
    return (album or "").casefold(), (album_artist or "").casefold()


def _album_key(t: IpodRow) -> tuple[str, str]:
    return _key(t["album"], t["album_artist"])


def _with_format(dbdir: Path, rows: list[IpodRow]) -> list[IpodRow]:
    """rows with their audio format (bit rate, sample rate) and the tags the plan compares (genre, year, bpm,
    content rating), from the iPod's database in dbdir."""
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


def renamed_album(
    dbdir: Path,
    cleaned: Sequence[SendTrack],
    sizes: Mapping[str, set[int]],
    names_before: Iterable[tuple[str, str | None]] = (),
) -> tuple[list[IpodRow], RenamedFrom] | None:
    """The album a folder is on the iPod as under an older name, for a folder whose name the iPod doesn't have: its
    tracks there and the old name, or None. An album on the iPod is this one renamed when EVERY song of the folder
    pairs with one of its tracks by the song itself (the same title and audio, or the same title and bytes:
    RENAMED_RULES), those pairs are at least half of its tracks, and they are two or more (or the
    album there is one song). The names the songs had before earlier write-backs (tagwriteback.albums_before) win
    over any other album that fits; two that fit as well as each other: neither (the folder is a new album). A
    wrong match would move songs out of another album, so a file size alone is never enough."""
    if not cleaned:
        return None
    here = _key(cleaned[0]["album"], cleaned[0]["album_artist"])
    everything = _ours(plan.find_items(dbdir, album=None))
    groups: dict[tuple[str, str], list[IpodRow]] = {}
    for t in everything:
        groups.setdefault(_album_key(t), []).append(t)
    groups.pop(here, None)
    before = {_key(a, aa) for a, aa in names_before} - {here}
    # a quick look without the bit rates first: each folder song has a track with its title and length, or its bytes
    maybe = [
        k
        for k, rows in groups.items()
        if all(any(_close(t, x) or _pairable("named_bytes", t, x, sizes) for x in rows) for t in cleaned)
    ]
    _with_format(dbdir, [x for k in maybe for x in groups[k]])  # the bit rates, in one read
    best: list[tuple[int, int, tuple[str, str]]] = []
    for k in maybe:
        pairs = _pairs(cleaned, sizes, groups[k], RENAMED_RULES[:2])
        n = len(groups[k])
        if len(pairs) == len(cleaned) and 2 * len(pairs) >= n and (len(pairs) >= 2 or n == 1):
            best.append((int(k in before), len(pairs) - n, k))  # an old name first, then fewest left over
    if not best:
        return None
    best.sort(reverse=True)
    if len(best) > 1 and best[0][:2] == best[1][:2]:
        return None
    rows = groups[best[0][2]]
    return rows, {"album": rows[0]["album"] or "", "album_artist": rows[0]["album_artist"]}


# Pairing an album found under another name: the audio first, as a title, length and bit rate that agree across two
# albums say more than a file size that does (silent test songs of one length differ only in their tags' sizes); a
# file size then counts only under the same title.
RENAMED_RULES = ("audio", "named_bytes", "slot")
# Pairing an album found by one of its former names (former_album): its titles may have changed with its name, so the
# audio counts without the title too ("sound"), before the slot.
FORMER_RULES = ("audio", "named_bytes", "sound", "slot")


def former_album(
    dbdir: Path, cleaned: Sequence[SendTrack], sizes: Mapping[str, set[int]], former_names: Iterable[str]
) -> tuple[list[IpodRow], RenamedFrom] | None:
    """The album a folder is on the iPod as under one of its album policy's former names (albumpolicy.former_names),
    for a folder whose name the iPod doesn't have: its tracks there and that name, or None. The policy's word that
    the name is this album's stands in for the titles, which may have changed with it (renamed_album needs them):
    the songs pair by their audio, then by track number (FORMER_RULES). Still, at least half of the folder's songs
    must have their audio among that album's (bytes, or length and bit rate), so a name that is wrong can't take
    another album's songs; of two albums under former names, the one more songs pair with, and neither on a tie."""
    names = {name_key(n) for n in former_names}
    if not cleaned or not names:
        return None
    names.discard(name_key(cleaned[0]["album"]))
    here = _key(cleaned[0]["album"], cleaned[0]["album_artist"])
    groups: dict[tuple[str, str], list[IpodRow]] = {}
    for t in _ours(plan.find_items(dbdir, album=None)):
        if name_key(t["album"]) in names and _album_key(t) != here:
            groups.setdefault(_album_key(t), []).append(t)
    if not groups:
        return None
    _with_format(dbdir, [x for rows in groups.values() for x in rows])  # the bit rates, in one read
    best: list[tuple[int, tuple[str, str]]] = []
    for k, rows in groups.items():
        heard = len(_pairs(cleaned, sizes, rows, ("bytes", "sound")))
        if heard and 2 * heard >= len(cleaned):
            best.append((heard, k))
    if not best:
        return None
    best.sort(reverse=True)
    if len(best) > 1 and best[0][0] == best[1][0]:
        return None
    rows = groups[best[0][1]]
    return rows, {"album": rows[0]["album"] or "", "album_artist": rows[0]["album_artist"], "former": True}


def _close(t: SendTrack, x: IpodRow) -> bool:
    """The same title and length (within 60 ms): the audio rule without the bit rate."""
    return title_key(x["title"]) == title_key(t["title"]) and abs((x["total_time_ms"] or 0) - t["total_time_ms"]) <= 60


def _norm(v: object) -> str | None:
    if v in (None, "", 0):
        return None
    return str(v).strip()


def _shown(v: object) -> str | None:
    """A value as the plan's reasons show it: trimmed, except a string whose only difference is its spaces."""
    if v in (None, "", 0):
        return None
    return v if isinstance(v, str) and v != v.strip() else str(v).strip()


# The iPod files artists by a key blind to case and accents: "Nova McKay" lands on an existing "Nova Mckay" row, and
# "Beyoncé" on an existing "Beyonce" (seen 14 Dec 2026: a song sent as "Beyoncé" still read "Beyonce" afterwards), so
# such a change can never take. Compare artists without case or accents.
CASE_BLIND = {"artist"}


def artist_key(s: str) -> str:
    """An artist's name as the iPod tells artists apart: no case, no accents ("BLENDWISE" and "Blendwise", "Beyoncé"
    and "Beyonce" are one)."""
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).casefold()


# Titles are compared exactly, spaces included: the cleaned copy's title is trimmed, so an iPod title that still
# ends in a space ("Second Song ") is an update that takes, not a "same" that the after-send check then
# reports as a mismatch.
EXACT = {"title"}


def same_value(k: str, a: object, b: object) -> bool:
    if k in EXACT:
        return (str(a) if _norm(a) else None) == (str(b) if _norm(b) else None)
    a, b = _norm(a), _norm(b)
    if k in CASE_BLIND and a and b:
        return artist_key(a) == artist_key(b)
    return a == b


def _is_clean(title: str | None, rating: int | None = 0) -> bool:
    m = title_marker(title)
    return m == "CLEAN" if m else int(rating or 0) == 2


def plan_album(
    cleaned: Sequence[SendTrack],
    sizes: Mapping[str, set[int]],
    ipod: Sequence[IpodRow],
    remove_missing: bool = False,
    renamed_from: RenamedFrom | None = None,
    lost: Collection[int] = (),
) -> AlbumPlan:
    """cleaned: plan.read_album_folder() rows of the cleaned copies (+ "has_cover");
    sizes: cleaned path -> set of byte sizes that count as identical (cleaned copy, source file, and the source's
    sizes before earlier write-backs, from the tag backups: tagwriteback.sizes_before);
    ipod: ipod_album() rows, or renamed_album()'s with renamed_from, the album's old name there: every song paired
    with a track of it is then an update (its album name), whatever else changed;
    lost: sync ids of those rows whose audio file the iPod no longer has (send.py looks): each paired with a track
    is replaced, so the song gets its file back with its date added and plays (3 Dec 2026)."""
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
    # a renamed album pairs as renamed_album found it: the audio first
    rules: tuple[str, ...] = ("bytes", "audio", "slot")
    if renamed_from:
        rules = FORMER_RULES if renamed_from.get("former") else RENAMED_RULES
    pairs = _pairs(cleaned, sizes, ipod, rules)
    actions = [_track_action(t, pairs.get(t["path"]), sizes, lost) for t in sorted(cleaned, key=_slot)]
    if renamed_from:
        _renamed(actions, renamed_from, cleaned)
    actions += _leftover_actions(ipod, pairs, cleaned, remove_missing)
    split = len(album_ids) > 1
    out: AlbumPlan = {
        "mode": "update",
        "album_id": None if split else next(iter(album_ids)),
        "split_on_ipod": split,
        "actions": actions,
        "counts": _counts(actions),
        "ipod_tracks": len(ipod),
    }
    if renamed_from:
        out["renamed_from"] = renamed_from
    return out


def _renamed(actions: list[PlanAction], old: RenamedFrom, cleaned: Sequence[SendTrack]) -> None:
    """The actions on the songs of an album renamed since the iPod got it: each paired song takes the new name."""
    new = cleaned[0]["album"] if cleaned else None
    why = f"album renamed from {old['album']!r}"
    for a in actions:
        if "ipod_id" not in a:
            continue
        if a["action"] in ("same", "update"):
            a["action"] = "update"
            a["fields"] = {**(a.get("fields") or {}), "album": new}
        a["reasons"] = [why, *a["reasons"]]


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
    if rule == "named_bytes":  # those bytes under the same title (an iTunes copy's length can be seconds off)
        return _pairable("bytes", t, x, sizes) and title_key(x["title"]) == title_key(t["title"])
    if rule == "audio":  # the same title and the same audio
        return title_key(x["title"]) == title_key(t["title"]) and _same_audio(t, x)
    if rule == "sound":  # the same audio under any title (only for an album found by a former name)
        return _same_audio(t, x)
    return x["track"] == t["track"]  # "slot": the same track number


def _pairs(
    cleaned: Sequence[SendTrack],
    sizes: Mapping[str, set[int]],
    ipod: Sequence[IpodRow],
    rules: Sequence[str] = ("bytes", "audio", "slot"),
) -> dict[str, IpodRow]:
    """local path -> the iPod row it replaces or updates. Each rule pairs what the one before left, in track order:
    1. the exact bytes, wherever they are numbered; 2. the same audio by title and length; 3. the same slot.
    Among several candidates, one in the same slot wins, then the closest length."""
    free = {t["sync_id"]: t for t in ipod}
    pairs: dict[str, IpodRow] = {}
    for rule in rules:
        for t in sorted(cleaned, key=_slot):
            if t["path"] in pairs:
                continue
            cands = [x for x in free.values() if _pairable(rule, t, x, sizes)]
            if not cands:
                continue
            cands.sort(key=lambda x: (x["track"] != t["track"], abs((x["total_time_ms"] or 0) - t["total_time_ms"])))
            pairs[t["path"]] = free.pop(cands[0]["sync_id"])
    return pairs


def _track_action(
    t: SendTrack, old: IpodRow | None, sizes: Mapping[str, set[int]], lost: Collection[int] = ()
) -> PlanAction:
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
    if old["sync_id"] in lost:
        return {**base, "action": "replace", "reasons": ["its file is missing on the iPod"]}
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
