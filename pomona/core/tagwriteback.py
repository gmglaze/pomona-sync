"""Write cleaned tags back into the source MP3s, keeping an exact, restorable backup of the old tags.

A cleaned copy differs from its source only in the tag blocks (ID3v2 at the front, APEv2 / ID3v1 at the end);
the audio between them is byte-identical, and that is checked for every file before anything is written.

Backups (contract C3 in the review handover): one folder per job, reports/tag_backups/<job uid>/, holding a
subfolder per album folder written back (<nn>_<folder name>/<file>.tagbak) and a manifest.json listing every file:
its path, its new name if it was renamed, its backup, and the file's SHA-256 before and after. A backup is created
with exclusive mode, so it can never be overwritten, and each source file is swapped in atomically (a temp file
beside it, then os.replace), so a crash or a locked file never leaves a half-written MP3.

Restore with `pomona restore-tags <job uid | backup folder | music folder>` (a dry run unless --yes); it refuses
any file whose content changed since the write-back. The explicit pipeline's changes to single files (an original
moved into _to_delete, a song marked EXPLICIT) go into the same manifests (backup_move, rewrite), so the same command
undoes them.

  python -m pomona.core.tagwriteback <cleaned folder> <source folder> <backup folder>
"""

import datetime
import hashlib
import io
import json
import logging
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from mutagen import MutagenError
from mutagen.id3 import ID3

from . import fsutil, trackfiles
from .models import Log, ManifestEntry, RestoreResult, TagBackupEntry, WriteBackResult
from .trackfiles import TrackFiles

MAGIC = b"POMONA-TAGBAK-1\n"
OLD_MAGICS = (b"IPODSYNC-TAGBAK-1\n",)  # backups written before the rename still restore
MANIFEST = "manifest.json"
log = logging.getLogger(__name__)


class _Meta(TypedDict):
    """The header of a .tagbak file: the file it backs up and the hashes that prove a restore rebuilds it."""

    file: str
    renamed_to: NotRequired[str | None]  # read with .get(): a backup from before the rename may lack it
    source: NotRequired[str | None]
    size: int
    sha256: str
    audio_sha256: str
    head: int
    tail: int


class _Manifest(TypedDict):
    version: int
    files: list[ManifestEntry]


class _Planned(TypedDict):
    """One file of a write-back, checked: what the write needs, without the source's bytes (only its backup)."""

    cleaned: Path
    source: Path
    target: Path
    data: bytes | None  # the cleaned copy, if the job holds it in memory (else read again when written)
    sha_before: str  # the source's SHA-256
    sha_after: str  # the cleaned copy's
    backup: bytes | None  # the source's old tags (make_backup), for a file that changes


class WriteBackError(IOError):
    """A write-back that stopped part-way: .done lists what happened to every file up to and including the one
    that failed (files before it were written and verified, and their backups are listed in the manifest)."""

    def __init__(self, msg: str, done: list[WriteBackResult]) -> None:
        super().__init__(msg)
        self.done = done


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def split(b: bytes) -> tuple[bytes, bytes, bytes]:
    """-> (front tag bytes, audio bytes, back tag bytes)"""
    from .tagclean import audio_region

    a = audio_region(b)
    i = b.find(a) if a else len(b)
    return b[:i], a, b[i + len(a) :]


def make_backup(src: bytes, name: str, renamed_to: str | None = None, source: str | None = None) -> bytes:
    head, audio, tail = split(src)
    meta: _Meta = {
        "file": name,
        "renamed_to": renamed_to,
        "source": source,
        "size": len(src),
        "sha256": _sha(src),
        "audio_sha256": _sha(audio),
        "head": len(head),
        "tail": len(tail),
    }
    return MAGIC + json.dumps(meta).encode() + b"\n" + head + tail


def read_backup(blob: bytes) -> tuple[_Meta, bytes, bytes]:
    magic = next((m for m in (MAGIC, *OLD_MAGICS) if blob.startswith(m)), None)
    if not magic:
        raise ValueError("not a Pomona tag backup")
    rest = blob[len(magic) :]
    line, body = rest.split(b"\n", 1)
    meta: _Meta = json.loads(line)
    return meta, body[: meta["head"]], body[meta["head"] : meta["head"] + meta["tail"]]


def restore(blob: bytes, current: bytes) -> bytes:
    meta, head, tail = read_backup(blob)
    _, audio, _ = split(current)
    if _sha(audio) != meta["audio_sha256"]:
        raise ValueError(f"{meta['file']}: audio changed since the backup; not restoring")
    out = head + audio + tail
    if _sha(out) != meta["sha256"]:
        raise ValueError(f"{meta['file']}: rebuilt file does not match the original hash")
    return out


def _safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "folder"


def _album_dir(backup_dir: Path, source_dir: Path) -> Path:
    """A new subfolder for this album folder inside the job's backup folder: 01_<name>, 02_<name>, ..."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    n = len([p for p in backup_dir.iterdir() if p.is_dir()])
    while True:
        n += 1
        d = backup_dir / f"{n:02d}_{_safe(source_dir.name)}"
        try:
            d.mkdir()
            return d
        except FileExistsError:
            continue


def _manifest_add(backup_dir: Path, entry: ManifestEntry) -> None:
    f = backup_dir / MANIFEST
    m: _Manifest = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"version": 1, "files": []}
    m["files"].append(entry)
    fsutil.atomic_write_json(f, m)


def _same_audio(a: bytes, b: bytes) -> bool:
    """Whether two files hold the same audio (split(a)[1] == split(b)[1]), compared without copying it out."""
    from .tagclean import audio_bounds

    (s1, e1), (s2, e2) = audio_bounds(a), audio_bounds(b)
    return memoryview(a)[s1:e1] == memoryview(b)[s2:e2]


def _reads_back(path: Path, data: bytes, chunk: int = 1 << 20) -> bool:
    """Whether the file at path holds exactly data, read back a piece at a time."""
    view, pos = memoryview(data), 0
    with open(path, "rb") as f:
        while piece := f.read(chunk):
            if view[pos : pos + len(piece)] != piece:
                return False
            pos += len(piece)
    return pos == len(data)


def _check(
    c: Path, source_dir: Path, names: Mapping[str, str], files: TrackFiles, targets: Mapping[str, str] | None = None
) -> _Planned:
    """One cleaned copy against its source as it is on disk now (read here, whatever the job read before)."""
    s = source_dir / names.get(c.name, c.name)
    target = source_dir / (targets or {}).get(c.name, c.name)
    if not s.exists():
        raise FileNotFoundError(f"no source file for {c.name}")
    if target != s and target.exists():
        raise FileExistsError(f"{target.name} already exists beside {s.name}; stopping")
    cb, sb = files.data(c), trackfiles.read(s)
    if not _same_audio(cb, sb):
        raise ValueError(f"{c.name}: audio differs between cleaned copy and source; stopping")
    renamed = target.name if target != s else None
    changes = not (cb == sb and target == s)
    return {
        "cleaned": c,
        "source": s,
        "target": target,
        "data": files.kept(c),
        "sha_before": _sha(sb),
        "sha_after": _sha(cb),
        "backup": make_backup(sb, s.name, renamed, source=str(s)) if changes else None,
    }


def _cleaned(p: _Planned) -> bytes:
    """The cleaned copy to write: the one in memory, or read again (and checked to be the one checked)."""
    if p["data"] is not None:
        return p["data"]
    cb = trackfiles.read(p["cleaned"])
    if _sha(cb) != p["sha_after"]:
        raise ValueError(f"{p['cleaned'].name}: the cleaned copy changed after it was checked; stopping")
    return cb


def write_back(
    cleaned_dir: Path,
    source_dir: Path,
    backup_dir: Path,
    names: Mapping[str, str] | None = None,
    log: Log = print,
    files: TrackFiles | None = None,
    targets: Mapping[str, str] | None = None,
) -> list[WriteBackResult]:
    """Copy each cleaned file over its source; names maps a cleaned file name to its source name when the cleaner
    renamed it (EXPLICIT added), and the source is renamed to match. For an album in disc folders (14 Dec 2026) a source
    name is its path from source_dir ("CD2/01 Song.mp3"), and targets maps a cleaned file name to the path it is renamed
    to there (in its own disc folder; without targets, the cleaned name directly in source_dir). Every file is checked
    first; nothing is written if any check fails. If a write fails part-way, WriteBackError says which files were
    already done.
    files: the job's files, holding the cleaned copies it made (each source is read from disk all the same, so a file
    changed under the job is caught). Only the cleaned copies are held through the checks, and only one source at a
    time: each source is let go once its backup is made."""
    cleaned_dir, source_dir, backup_dir = Path(cleaned_dir), Path(source_dir), Path(backup_dir)
    files = files or TrackFiles()
    plan = [_check(c, source_dir, names or {}, files, targets) for c in sorted(cleaned_dir.glob("*.mp3"))]
    todo = [p for p in plan if p["backup"] is not None]

    def rel(f: Path) -> str:  # a song's name, or its path from source_dir when it is in a disc folder
        return f.name if f.parent == source_dir else f.relative_to(source_dir).as_posix()

    done: list[WriteBackResult] = [{"file": rel(p["source"]), "changed": False} for p in plan if p["backup"] is None]
    album = _album_dir(backup_dir, source_dir) if todo else None
    for p in todo:
        s, target = p["source"], p["target"]
        renamed = rel(target) if target != s else None
        try:
            cb = _cleaned(p)
            # made above: there is something to write; a song in a disc folder by its disc's name too, as two discs
            # can hold songs of one name
            kept = s.name if s.parent == source_dir else "_".join(_safe(x) for x in Path(rel(s)).parts)
            bak = cast(Path, album) / (kept + ".tagbak")
            fsutil.write_new(bak, cast(bytes, p["backup"]))  # in todo: it has one
            fsutil.atomic_write_bytes(s, cb)
            if target != s:
                s.rename(target)
            _manifest_add(
                backup_dir,
                {
                    "source": str(s),
                    "renamed_to": str(target) if renamed else None,
                    "tagbak": str(bak.relative_to(backup_dir)),
                    "sha256_before": p["sha_before"],
                    "sha256_after": p["sha_after"],
                    "time": datetime.datetime.now().isoformat(timespec="seconds"),
                },
            )
            if not _reads_back(target, cb):
                raise OSError(f"{target.name}: written file does not read back as the cleaned copy")
            done.append({"file": rel(s), "renamed_to": renamed, "changed": True, "verified": True})
        except Exception as e:
            done.append({"file": rel(s), "changed": False, "error": f"{type(e).__name__}: {e}"})
            log(
                f"write-back stopped at {s.name}: {e}; "
                f"{sum(d['changed'] for d in done)} file(s) before it were written "
                f"and their old tags are in {backup_dir}"
            )
            raise WriteBackError(f"{s.name}: {e}", done) from e
    ren = [{"renamed_to": new} for d in done if (new := d.get("renamed_to"))]  # by the name each has now
    log(
        f"tags written back to {sum(d['changed'] for d in done)} of {len(done)} source files"
        + (f", {len(ren)} renamed ({'; '.join(d['renamed_to'] for d in ren)})" if ren else "")
        + (f"; old tags saved in {backup_dir}" if todo else "")
    )
    return done


def backup_move(
    backup_dir: Path, source: Path, moved_to: Path, data: bytes, after: bytes | None = None
) -> ManifestEntry:
    """Before a file is moved (the explicit pipeline moves an original into _to_delete once its clean copy is in
    place): its tags are backed up and the move is listed in the job's manifest, exactly as a write-back that renames
    it would be. So `pomona restore-tags <job uid>` moves it back. data: the file's bytes; after: what it will hold
    once moved, when its tags change on the way (the original marked EXPLICIT), else the same bytes."""
    backup_dir = Path(backup_dir)
    album = _album_dir(backup_dir, source.parent)
    bak = album / (source.name + ".tagbak")
    fsutil.write_new(bak, make_backup(data, source.name, moved_to.name, source=str(source)))
    entry: ManifestEntry = {
        "source": str(source),
        "renamed_to": str(moved_to),
        "tagbak": str(bak.relative_to(backup_dir)),
        "sha256_before": _sha(data),
        "sha256_after": _sha(data if after is None else after),
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    _manifest_add(backup_dir, entry)
    return entry


def rewrite(backup_dir: Path, source: Path, before: bytes, after: bytes, target: Path | None = None) -> ManifestEntry:
    """One file's tags rewritten on its own, outside an album's write-back (the explicit pipeline marks a song
    EXPLICIT this way), with write_back's safety: the audio checked identical, the old tags backed up first (never
    over another backup), the file swapped in atomically, the change listed in the job's manifest (so `pomona
    restore-tags <job uid>` puts the old tags and name back) and the file read back. before: the file's bytes as the
    caller read them (it must still hold them); after: the same audio with its new tags; target: its new name in the
    same folder, never over another file."""
    source = Path(source)
    target = source if target is None else Path(target)
    if target.parent != source.parent:
        raise ValueError(f"{target} is not beside {source.name}")
    if not _same_audio(before, after):
        raise ValueError(f"{source.name}: the new tags would change the audio; stopping")
    if target != source and target.exists():
        raise FileExistsError(f"{target.name} already exists beside {source.name}; stopping")
    if not _reads_back(source, before):
        raise ValueError(f"{source.name} changed since it was read; stopping")
    renamed = target.name if target != source else None
    bak = _album_dir(Path(backup_dir), source.parent) / (source.name + ".tagbak")
    fsutil.write_new(bak, make_backup(before, source.name, renamed, source=str(source)))
    fsutil.atomic_write_bytes(source, after)
    if target != source:
        source.rename(target)
    entry: ManifestEntry = {
        "source": str(source),
        "renamed_to": str(target) if renamed else None,
        "tagbak": str(bak.relative_to(backup_dir)),
        "sha256_before": _sha(before),
        "sha256_after": _sha(after),
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    _manifest_add(Path(backup_dir), entry)
    if not _reads_back(target, after):
        raise OSError(f"{target.name}: written file does not read back as written")
    return entry


# ---- sizes before ----------------------------------------------------------------------------------------------

_metas: dict[Path, tuple[int, int, str, int] | None] = {}  # backup -> (mtime_ns, size, audio sha, size before)


def audio_sha(b: bytes) -> str:
    """The SHA-256 of an MP3's audio, its tags left out: the same before and after a write-back."""
    return _sha(split(b)[1])


def read_meta(path: Path) -> _Meta | None:
    """The header of a .tagbak file, without the old tags after it (they hold the covers, so can be large). None for
    a file that is not a Pomona tag backup or can't be read."""
    try:
        with path.open("rb") as f:
            head = f.read(4096)
            magic = next((m for m in (MAGIC, *OLD_MAGICS) if head.startswith(m)), None)
            if magic is None:
                return None
            while b"\n" not in head[len(magic) :] and len(head) < 1 << 20:
                more = f.read(1 << 16)
                if not more:
                    break
                head += more
        return cast(_Meta, json.loads(head[len(magic) :].split(b"\n", 1)[0]))
    except (OSError, ValueError) as e:
        log.debug("tag backup %s not read: %s: %s", path, type(e).__name__, e)
        return None


def sizes_before(backups_root: Path) -> dict[str, set[int]]:
    """audio SHA-256 -> every size a file with that audio had before Pomona wrote cleaned tags into it, from the tag
    backups under backups_root (reports/tag_backups). A song iTunes synced is on the iPod as the file was then: the
    same bytes, though the file's size has changed since, and the iPod's database records only the size."""
    out: dict[str, set[int]] = {}
    for _p, sha, size in _backups(Path(backups_root)):
        out.setdefault(sha, set()).add(size)
    return out


def _backups(backups_root: Path) -> list[tuple[Path, str, int]]:
    """Every tag backup under backups_root: (its file, the audio's SHA-256, the file's size before), headers cached."""
    out: list[tuple[Path, str, int]] = []
    for p in backups_root.rglob("*.tagbak"):
        try:
            st = p.stat()
        except OSError:
            continue
        seen = _metas.get(p)
        if seen is None or seen[:2] != (st.st_mtime_ns, st.st_size):
            m = read_meta(p)
            seen = _metas[p] = (st.st_mtime_ns, st.st_size, m["audio_sha256"], m["size"]) if m else None
        if seen:
            out.append((p, seen[2], seen[3]))
    return out


_names: dict[Path, tuple[int, tuple[str, str | None] | None]] = {}  # backup -> (mtime_ns, (album, album artist))


def albums_before(backups_root: Path, shas: Iterable[str]) -> set[tuple[str, str | None]]:
    """(album, album artist) each of these songs (by audio SHA-256) had in its tags before a write-back, from the old
    tags its backups under backups_root keep: the names an album had before it was renamed."""
    want, out = set(shas), set()
    for p, sha, _size in _backups(Path(backups_root)) if want else []:
        if sha not in want:
            continue
        try:
            mtime = p.stat().st_mtime_ns
            seen = _names.get(p)
            if seen is None or seen[0] != mtime:
                head = read_backup(p.read_bytes())[1]
                t = ID3(io.BytesIO(head)) if head else None
                album = _text(t, "TALB")
                seen = _names[p] = (mtime, (album, _text(t, "TPE2")) if album else None)
        except (OSError, ValueError, MutagenError) as e:
            log.debug("tag backup %s: old tags not read: %s: %s", p, type(e).__name__, e)
            continue
        if seen[1]:
            out.add(seen[1])
    return out


def _text(t: ID3 | None, frame: str) -> str | None:
    f = t.get(frame) if t is not None else None
    v = str(f.text[0]).strip() if f is not None and f.text else ""
    return v or None


# ---- restore ---------------------------------------------------------------------------------------------------


def _entries(backup_dir: Path) -> list[TagBackupEntry]:
    f = backup_dir / MANIFEST
    if not f.exists():
        return []
    files: list[ManifestEntry] = json.loads(f.read_text(encoding="utf-8"))["files"]
    return [{**e, "job": backup_dir.name, "_dir": str(backup_dir)} for e in files]


def legacy_entries(backup_dir: str | Path, into: str | Path) -> list[TagBackupEntry]:
    """Backups written by 1.0.0 and earlier (reports/tag_backup_<time>/<file>.tagbak, no manifest): each names only its
    file, so the music folder it came from has to be given."""
    out: list[TagBackupEntry] = []
    for b in sorted(Path(backup_dir).glob("*.tagbak")):
        meta = read_backup(b.read_bytes())[0]
        src = Path(into) / meta["file"]
        out.append(
            {
                "source": str(src),
                "renamed_to": str(Path(into) / new) if (new := meta.get("renamed_to")) else None,
                "tagbak": b.name,
                "_dir": str(b.parent),
                "sha256_before": meta["sha256"],
                "sha256_after": None,
                "job": Path(backup_dir).name,
            }
        )
    return out


def find_entries(where: str | Path, backups_root: Path) -> list[TagBackupEntry]:
    """The manifest entries a restore covers: a job uid or a job's backup folder (every file it wrote back), or a
    music folder (the newest backup of each file written back from it)."""
    p = Path(where)
    for d in (p, backups_root / str(where)):
        if (d / MANIFEST).exists():
            return _entries(d)
    if not p.is_dir():
        raise FileNotFoundError(f"no tag backup or folder: {where}")
    folder = p.resolve()
    newest: dict[str, TagBackupEntry] = {}
    for m in sorted(backups_root.glob(f"*/{MANIFEST}")):  # uids sort by time
        for e in _entries(m.parent):
            if Path(e["source"]).resolve().parent == folder:
                newest[e["source"]] = e
    return list(newest.values())


def restore_entries(
    entries: Sequence[TagBackupEntry], only: str | None = None, apply: bool = False, log: Log = print
) -> list[RestoreResult]:
    """Put back the old tags of each entry (dry run unless apply). A file that changed since its write-back (its
    SHA-256 isn't the one recorded after the write) is left alone."""
    out: list[RestoreResult] = []
    for e in entries:
        src = Path(e["source"])
        cur = Path(new) if (new := e.get("renamed_to")) else src
        if only and only not in (src.name, cur.name):
            continue
        r: RestoreResult = {"file": str(cur), "restore_to": str(src)}
        if not cur.exists():
            r.update({"action": "skip", "why": "the file isn't there any more"})
            out.append(r)
            continue
        now = cur.read_bytes()
        if e["sha256_after"] and _sha(now) != e["sha256_after"]:
            r.update({"action": "skip", "why": "the file changed after the write-back"})
            out.append(r)
            continue
        blob = (Path(e["_dir"]) / e["tagbak"]).read_bytes()
        old = restore(blob, now)
        if _sha(old) != e["sha256_before"]:
            r.update({"action": "skip", "why": "the backup doesn't rebuild the file as it was"})
            out.append(r)
            continue
        r["action"] = "restore" if apply else "would restore"
        if apply:
            fsutil.atomic_write_bytes(cur, old)
            if cur != src:
                if src.exists():
                    raise FileExistsError(f"{src.name} exists again beside {cur.name}; not renaming back")
                cur.rename(src)
        out.append(r)
    n = sum(1 for r in out if r["action"] in ("restore", "would restore"))
    log(
        ("restored" if apply else "would restore")
        + f" {n} of {len(out)} file(s)"
        + ("" if apply else " (dry run: add --yes to restore)")
    )
    return out


if __name__ == "__main__":
    write_back(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
