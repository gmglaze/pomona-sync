"""S9 Install: the rendered clean copy becomes "<name> CLEAN.mp3" beside the original, and the explicit original
moves into _to_delete (never deleted), following the write-back's safety rules.

  1. The clean copy gets the original's tags, every one, with " CLEAN" ending the title (in place of EXPLICIT) and
     ITUNESADVISORY = 2 (tag policy v2). The tags are read back and compared: everything else the same, the cover
     byte for byte.
  2. Its audio must be MPEG frames of the same length as the original's (within 0.1 s); that nothing outside the
     edits changed is the worker's own check (worker.rendered), made sample by sample before this step.
  3. A verified copy: written to "<name>.part", read back and compared, then renamed into place (atomic), and read
     back again. An existing file of that name is never replaced.
  4. The original's tags are backed up and its move listed in the job's tag backup manifest
     (tagwriteback.backup_move), so `pomona restore-tags <job uid>` moves it back; then it is moved, unchanged (its
     EXPLICIT title and ITUNESADVISORY = 1 stay), and read back.

_to_delete is beside the album folder by default (<album's parent>/_to_delete/<album folder>/), or inside it with
the policy's to_delete set to "inside"."""

import hashlib
import io
import re
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from ..core import fsutil, mp3info, tagclean, tagwriteback
from ..core.tagwriteback import _reads_back

if TYPE_CHECKING:
    from mutagen.id3 import ID3

ADVISORY = "ITUNESADVISORY"
SKIP = {"TIT2", f"TXXX:{ADVISORY}"}


class InstallError(Exception):
    """A check before or during the install failed; nothing after it was done."""


class Installed(TypedDict):
    file: str
    sha256: str
    moved_to: str
    tag_backup: str


def clean_title(title: str | None) -> str:
    """The clean copy's title: its EXPLICIT / CLEAN marker replaced by " CLEAN"."""
    t = (title or "").strip()
    t = re.sub(r"\s+(EXPLICIT|CLEAN)\s*$", "", t)
    t = re.sub(r"\s*[\(\[](explicit|clean)[\)\]]\s*$", "", t, flags=re.I)
    return f"{t} CLEAN".strip()


def clean_name(name: str) -> str:
    """The clean copy's file name: EXPLICIT in the name becomes CLEAN, else " CLEAN" goes before the extension."""
    p = Path(name)
    stem = re.sub(r"\s*[\(\[]explicit[\)\]]", " EXPLICIT", p.stem, flags=re.I)
    stem, n = re.subn(r"\bEXPLICIT\b", "CLEAN", stem)
    if not n and not re.search(r"\bCLEAN\b", stem):
        stem = f"{stem} CLEAN"
    return stem + p.suffix


def to_delete_dir(album: Path, where: str) -> Path:
    """Where an original goes: <parent>/_to_delete/<album>/ ("beside"), or <album>/_to_delete/ ("inside", and for an
    album folder at the top of a drive)."""
    album = Path(album)
    if where == "inside" or album.parent == album:
        return album / "_to_delete"
    return album.parent / "_to_delete" / album.name


def _tags(data: bytes) -> "ID3":
    """The ID3 tag in an MP3's bytes, as it is (an empty one for none; nothing filled in from a file name)."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        return ID3(io.BytesIO(data))
    except ID3NoHeaderError:
        return ID3()


def _frames(data: bytes) -> dict[str, str]:
    """Every frame but the title, the advisory and the covers, as an ID3v2.3 save writes it (so a frame's text
    encoding, which v2.3 changes, compares equal)."""
    t = _tags(data)
    for k in SKIP:
        t.delall(k)
    buf = io.BytesIO()
    tagclean._save_v23(t, buf, {k[:4] for k in t})
    return {k: str(v) for k, v in _tags(buf.getvalue()).items() if not k.startswith("APIC")}


def _covers(data: bytes) -> list[bytes]:
    return [bytes(p.data) for p in _tags(data).getall("APIC")]


def tag_clean_copy(original: bytes, rendered: bytes, name: str = "") -> bytes:
    """The rendered audio with the original's tags, the title ending " CLEAN" and ITUNESADVISORY = 2; checked. name:
    the original's file name, whose "Artist - Title" gives the title when the tags have none."""
    from mutagen.id3 import TIT2, TXXX

    t = _tags(original)
    title = clean_title(tagclean._txt(t, "TIT2") or tagclean.from_filename(Path(name).stem).get("title"))
    t.setall("TIT2", [TIT2(encoding=3, text=title)])
    t.delall(f"TXXX:{ADVISORY}")
    t.add(TXXX(encoding=3, desc=ADVISORY, text="2"))
    _, audio, _ = tagwriteback.split(rendered)
    buf = io.BytesIO(audio)
    tagclean._save_v23(t, buf, {k[:4] for k in t})
    out = buf.getvalue()
    back = _tags(out)
    if tagclean._txt(back, "TIT2") != title or tagclean.advisory(back) != 2:
        raise InstallError("the clean copy's title or ITUNESADVISORY did not read back")
    if _frames(out) != _frames(original) or _covers(out) != _covers(original):
        raise InstallError("the clean copy's tags differ from the original's")
    if tagwriteback.split(out)[1] != audio:
        raise InstallError("tagging changed the clean copy's audio")
    return out


def _same_length(original: bytes, rendered: bytes) -> None:
    try:
        a = mp3info.analyse(Path("original.mp3"), original)["total_time_ms"]
        b = mp3info.analyse(Path("clean.mp3"), rendered)["total_time_ms"]
    except ValueError as e:
        raise InstallError(f"the clean copy is not MPEG audio: {e}") from e
    if abs(a - b) > 100:
        raise InstallError(f"the clean copy is {abs(a - b) / 1000:.2f} s longer or shorter than the original")


def install(src: Path, rendered: Path, original: bytes, where: str, backup_dir: Path) -> Installed:
    """S9 for one track: src is the original (its bytes in original, as checked against the record), rendered the
    worker's clean audio. Returns where everything went."""
    src, rendered = Path(src), Path(rendered)
    dst = src.with_name(clean_name(src.name))
    moved = to_delete_dir(src.parent, where) / src.name
    for f in (dst, moved):
        if f.exists():
            raise InstallError(f"{f} already exists; nothing was changed")
    if src.read_bytes() != original:
        raise InstallError(f"{src.name} changed since it was checked; nothing was changed")
    audio = rendered.read_bytes()
    _same_length(original, audio)
    tagged = tag_clean_copy(original, audio, src.name)
    part = dst.with_name(dst.name + ".part")
    try:
        fsutil.atomic_write_bytes(part, tagged)
        if not _reads_back(part, tagged):
            raise InstallError(f"{part.name} does not read back as written")
        fsutil.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)
    if not _reads_back(dst, tagged):
        raise InstallError(f"{dst.name} does not read back as written")
    entry = tagwriteback.backup_move(backup_dir, src, moved, original)
    moved.parent.mkdir(parents=True, exist_ok=True)
    src.rename(moved)
    if not _reads_back(moved, original):
        raise InstallError(f"{moved} does not read back as the original")
    return {
        "file": str(dst),
        "sha256": hashlib.sha256(tagged).hexdigest(),
        "moved_to": str(moved),
        "tag_backup": str(Path(backup_dir) / entry["tagbak"]),
    }
