"""Write cleaned tags back into the source MP3s, keeping an exact, restorable backup of the old tags.

A cleaned copy differs from its source only in the tag blocks (ID3v2 at the front, APEv2 / ID3v1 at the end);
the audio between them is byte-identical, and that is checked before anything is written.
The backup (.tagbak, one per track) holds the source's old front and back tag bytes, so
restore_tags.py can rebuild the original file exactly.

  python tagwriteback.py <cleaned folder> <source folder> <backup folder>
"""
import hashlib, json, shutil, sys
from pathlib import Path

MAGIC = b"POMONA-TAGBAK-1\n"
OLD_MAGICS = (b"IPODSYNC-TAGBAK-1\n",)   # backups written before the rename still restore


def split(b: bytes):
    """-> (front tag bytes, audio bytes, back tag bytes)"""
    from tagclean import audio_region
    a = audio_region(b)
    i = b.find(a) if a else len(b)
    return b[:i], a, b[i + len(a):]


def make_backup(src: bytes, name: str, renamed_to: str = None) -> bytes:
    head, audio, tail = split(src)
    meta = {"file": name, "renamed_to": renamed_to, "size": len(src), "sha256": hashlib.sha256(src).hexdigest(),
            "audio_sha256": hashlib.sha256(audio).hexdigest(), "head": len(head), "tail": len(tail)}
    return MAGIC + json.dumps(meta).encode() + b"\n" + head + tail


def read_backup(blob: bytes):
    magic = next((m for m in (MAGIC,) + OLD_MAGICS if blob.startswith(m)), None)
    assert magic, "not a Pomona tag backup"
    rest = blob[len(magic):]
    line, body = rest.split(b"\n", 1)
    meta = json.loads(line)
    return meta, body[:meta["head"]], body[meta["head"]:meta["head"] + meta["tail"]]


def restore(blob: bytes, current: bytes) -> bytes:
    meta, head, tail = read_backup(blob)
    _, audio, _ = split(current)
    if hashlib.sha256(audio).hexdigest() != meta["audio_sha256"]:
        raise ValueError(f"{meta['file']}: audio changed since the backup; not restoring")
    out = head + audio + tail
    if hashlib.sha256(out).hexdigest() != meta["sha256"]:
        raise ValueError(f"{meta['file']}: rebuilt file does not match the original hash")
    return out


def write_back(cleaned_dir: Path, source_dir: Path, backup_dir: Path, names: dict = None, log=print) -> list:
    """Copy each cleaned file over its source; names maps a cleaned file name to its source name when the cleaner
    renamed it (EXPLICIT added), and the source is renamed to match. Every file is checked first; nothing is
    written if any check fails."""
    cleaned_dir, source_dir, backup_dir = Path(cleaned_dir), Path(source_dir), Path(backup_dir)
    plan = []
    for c in sorted(cleaned_dir.glob("*.mp3")):
        s = source_dir / (names or {}).get(c.name, c.name)
        target = source_dir / c.name
        if not s.exists(): raise FileNotFoundError(f"no source file for {c.name}")
        if target != s and target.exists(): raise FileExistsError(f"{target.name} already exists beside {s.name}; stopping")
        cb, sb = c.read_bytes(), s.read_bytes()
        if split(cb)[1] != split(sb)[1]: raise ValueError(f"{c.name}: audio differs between cleaned copy and source; stopping")
        plan.append((c, s, target, cb, sb))
    backup_dir.mkdir(parents=True, exist_ok=True)
    done = []
    for c, s, target, cb, sb in plan:
        if cb == sb and target == s:
            done.append({"file": s.name, "changed": False}); continue
        (backup_dir / (s.name + ".tagbak")).write_bytes(make_backup(sb, s.name, target.name if target != s else None))
        shutil.copyfile(c, s)
        if target != s: s.rename(target)
        ok = target.read_bytes() == cb
        done.append({"file": s.name, "renamed_to": target.name if target != s else None, "changed": True, "verified": ok})
        if not ok: raise IOError(f"{target.name}: written file does not read back as the cleaned copy")
    ren = [d for d in done if d.get("renamed_to")]
    log(f"tags written back to {sum(d['changed'] for d in done)} of {len(done)} source files"
        + (f", {len(ren)} renamed ({'; '.join(d['renamed_to'] for d in ren)})" if ren else "") + f"; old tags saved in {backup_dir}")
    return done


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    write_back(*map(Path, sys.argv[1:4]))
