"""S9 Install: the rendered clean copy becomes "<name> CLEAN.mp3" beside the original, and the explicit original
moves into _to_delete (never deleted), following the write-back's safety rules.

  1. The clean copy gets the original's tags, every one, with " CLEAN" ending the title (in place of EXPLICIT) and
     ITUNESADVISORY = 2 (tag policy v2) and POMONA_EDIT = "clean edit" (tagclean.EDIT_MARK: Pomona's own edit, not a
     store's official clean copy). The tags are read back and compared: everything else the same, the cover
     byte for byte.
  2. Its audio must be MPEG frames of the same length as the original's (within 0.1 s); that nothing outside the
     edits changed is the worker's own check (worker.rendered), made sample by sample before this step.
  3. A verified copy: written to "<name>.part", read back and compared, then renamed into place (atomic), and read
     back again. An existing file of that name is never replaced.
  4. The original is the explicit version, so it is marked EXPLICIT before it moves (the owner's tagging rule: an
     explicit track carries EXPLICIT at the end of its title and in its file name, and ITUNESADVISORY = 1; one that
     carries them already is left as it is). Its tags are backed up and its move listed in the job's tag backup
     manifest (tagwriteback.backup_move), so `pomona restore-tags <job uid>` puts back its old tags and its place;
     then it is marked, moved into _to_delete under its EXPLICIT name, and read back.
     (17 Dec 2026, owner: "I personally always discard explicit tracks when I have a good clean replacement ... that is
     my preference, should be an option in settings for other users": with the setting "When a clean version arrives"
     on Keep both, the original is marked and renamed the same way, with the same tag backup, but stays in the album
     folder beside the clean copy instead of moving to _to_delete.)

The same marking (explicit_title, explicit_name, tag_explicit) serves Keep explicit (mark.py), for a song that stays
explicit with no clean version.

_to_delete is beside the album folder by default (<album's parent>/_to_delete/<album folder>/), or inside it with
the policy's to_delete set to "inside"."""

import hashlib
import io
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from ....core import fsutil, mp3info, tagclean, tagwriteback
from ....core.albumpolicy import marker_text
from ....core.fsutil import to_delete_dir as to_delete_dir  # where an original goes (Pomona's rule)
from ....core.tagwriteback import _reads_back

if TYPE_CHECKING:
    from mutagen.id3 import ID3

ADVISORY = "ITUNESADVISORY"
SKIP = {"TIT2", f"TXXX:{ADVISORY}", f"TXXX:{tagclean.EDIT_MARK}"}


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


def explicit_title(title: str | None, name: str = "", marker: str = "word") -> str:
    """An explicit song's title: EXPLICIT at the end, unless it says EXPLICIT already (bare in capitals, or bracketed
    in any case, as tagclean.title_marker reads it). name: the file name, whose "Artist - Title" gives the title when
    the tags have none. A title marked CLEAN is a clean version, never marked EXPLICIT. marker: an album policy's
    style, "bracket" for " (Explicit)" (core/albumpolicy.py)."""
    t = (title or "").strip() or str(tagclean.from_filename(Path(name).stem).get("title") or "").strip()
    mark = tagclean.title_marker(t)
    if mark == "CLEAN":
        raise InstallError(f"{name or t} is marked CLEAN: a clean version is not marked EXPLICIT")
    return t if mark == "EXPLICIT" else f"{t} {marker_text('EXPLICIT', marker)}".strip()


def name_marker(name: str) -> str | None:
    """EXPLICIT or CLEAN in a file name, as a word in capitals (the tag cleaner's rule), else None."""
    m = re.search(r"\b(EXPLICIT|CLEAN)\b", Path(name).stem)
    return m.group(1) if m else None


def explicit_name(name: str) -> str:
    """An explicit song's file name: " EXPLICIT" before the extension, unless the name says EXPLICIT already (the
    tag cleaner's rule for a marked track). A name that says CLEAN is a clean version's, never marked EXPLICIT."""
    p = Path(name)
    if re.search(r"\bEXPLICIT\b", p.stem):
        return name
    if name_marker(name) == "CLEAN":
        raise InstallError(f"{name} is named CLEAN: a clean version is not marked EXPLICIT")
    return f"{p.stem} EXPLICIT{p.suffix}"


def _drop_advisory(t: ID3) -> None:
    for k in [k for k in t if k.upper() == f"TXXX:{ADVISORY}"]:
        del t[k]


def tag_explicit(data: bytes, name: str = "", marker: str = "word") -> bytes:
    """The song's bytes with its title ending EXPLICIT and ITUNESADVISORY = 1, every other frame, the cover, the
    audio and anything after it as they were (checked); the same bytes when it carries both already. name: its file
    name, for a title the tags lack. marker: "bracket" ends the title " (Explicit)" (an album policy's style)."""
    from mutagen.id3 import TIT2, TXXX

    t = _tags(data)
    old = tagclean._txt(t, "TIT2")
    title = explicit_title(old, name, marker)
    if old == title and tagclean.advisory(t) == 1:
        return data
    t.setall("TIT2", [TIT2(encoding=3, text=title)])
    _drop_advisory(t)
    t.add(TXXX(encoding=3, desc=ADVISORY, text="1"))
    _, audio, tail = tagwriteback.split(data)
    buf = io.BytesIO(audio)
    tagclean._save_v23(t, buf, {k[:4] for k in t})
    out = buf.getvalue() + tail
    back = _tags(out)
    if tagclean._txt(back, "TIT2") != title or tagclean.advisory(back) != 1:
        raise InstallError(f"{name or title}: the EXPLICIT title or ITUNESADVISORY did not read back")
    if _frames(out) != _frames(data) or _covers(out) != _covers(data):
        raise InstallError(f"{name or title}: marking it EXPLICIT would change its other tags")
    if tagwriteback.split(out)[1] != audio:
        raise InstallError(f"{name or title}: marking it EXPLICIT would change its audio")
    return out


def _tags(data: bytes) -> ID3:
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
    _drop_advisory(t)  # in any letter case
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
    _drop_advisory(t)
    t.add(TXXX(encoding=3, desc=ADVISORY, text="2"))
    t.add(TXXX(encoding=3, desc=tagclean.EDIT_MARK, text="clean edit"))  # Pomona's own: not a store's official copy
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


# What describes the audio a tag was written for (the old song's), never the new MP3's: its length, its loudness
# and its encoder's delay (ReplayGain, Sound Check, gapless), dropped from an official copy's tags
AUDIO_FRAMES = ("TLEN", "RVA2", "RVAD", "RGAD", "XRVA", "TSSE", "TENC", "TFLT")
AUDIO_NAMES = re.compile(r"replaygain|itunnorm|itunsmpb|itunpgap|sound\s*check", re.I)


def _audio_frame(key: str, frame: object) -> bool:
    """Whether a frame describes the old audio: by its id, or by the name of a TXXX or COMM frame (ReplayGain, iTunNORM,
    iTunSMPB and the like)."""
    if key[:4] in AUDIO_FRAMES:
        return True
    return key[:4] in ("TXXX", "COMM") and bool(AUDIO_NAMES.search(str(getattr(frame, "desc", ""))))


def _without_audio_frames(t: ID3) -> ID3:
    for k in [k for k, f in t.items() if _audio_frame(k, f)]:
        del t[k]
    return t


def tag_official_copy(source: bytes, bought: bytes, name: str = "") -> bytes:
    """A clean version bought from a store, as the album has it: the bought song's audio (an MP3, its own tags
    dropped: nothing of the store file's tags is carried, never its account fields) with the tags of source, the song
    it is a version of (the explicit original, or Pomona's own clean edit when the original has gone), exactly as
    tag_clean_copy takes them (album, artist, album artist, track number, genre, year, the album's cover, lyrics, BPM),
    the title ending " CLEAN" and ITUNESADVISORY = 2, and no POMONA_EDIT (a store's copy is official). The frames that
    describe the old audio (length, ReplayGain, iTunNORM, iTunSMPB) are left out. Checked: every other frame, the cover
    and the audio read back as they should."""
    from mutagen.id3 import TIT2, TXXX

    t = _tags(source)
    title = clean_title(tagclean._txt(t, "TIT2") or tagclean.from_filename(Path(name).stem).get("title"))
    t.setall("TIT2", [TIT2(encoding=3, text=title)])
    _drop_advisory(t)
    t.delall(f"TXXX:{tagclean.EDIT_MARK}")
    t.add(TXXX(encoding=3, desc=ADVISORY, text="2"))
    _without_audio_frames(t)
    _, audio, _ = tagwriteback.split(bought)
    buf = io.BytesIO(audio)
    tagclean._save_v23(t, buf, {k[:4] for k in t})
    out = buf.getvalue()
    back = _tags(out)
    if tagclean._txt(back, "TIT2") != title or tagclean.advisory(back) != 2:
        raise InstallError("the bought copy's title or ITUNESADVISORY did not read back")
    if any(_audio_frame(k, f) for k, f in back.items()) or back.getall(f"TXXX:{tagclean.EDIT_MARK}"):
        raise InstallError("the bought copy carries a frame of the old audio or of Pomona's own edit")
    if _frames(out) != _frames(_marked_like(source)) or _covers(out) != _covers(source):
        raise InstallError("the bought copy's tags differ from the album song's")
    if tagwriteback.split(out)[1] != audio:
        raise InstallError("tagging changed the bought copy's audio")
    return out


def _marked_like(source: bytes) -> bytes:
    """The source's bytes without the frames that describe its audio: what an official copy's other frames equal."""
    t = _without_audio_frames(_tags(source))
    buf = io.BytesIO(b"")
    tagclean._save_v23(t, buf, {k[:4] for k in t})
    return buf.getvalue()


def _same_length(original: bytes, rendered: bytes) -> None:
    try:
        a = mp3info.analyse(Path("original.mp3"), original)["total_time_ms"]
        b = mp3info.analyse(Path("clean.mp3"), rendered)["total_time_ms"]
    except ValueError as e:
        raise InstallError(f"the clean copy is not MPEG audio: {e}") from e
    if abs(a - b) > 100:
        raise InstallError(f"the clean copy is {abs(a - b) / 1000:.2f} s longer or shorter than the original")


def install(src: Path, rendered: Path, original: bytes, where: str, backup_dir: Path, keep: bool = False) -> Installed:
    """S9 for one track: src is the original (its bytes in original, as checked against the record), rendered the
    worker's clean audio. Returns where everything went. keep: the original stays in its folder, marked EXPLICIT (title,
    tag and file name), beside the clean copy; "moved_to" is then where it is now, in the album."""
    src, rendered = Path(src), Path(rendered)
    dst = src.with_name(clean_name(src.name))
    marked_name = explicit_name(src.name)
    moved = src.with_name(marked_name) if keep else to_delete_dir(src.parent, where) / marked_name
    for f in (dst, moved):
        if f.exists() and f != src:
            raise InstallError(f"{f} already exists; nothing was changed")
    if src.read_bytes() != original:
        raise InstallError(f"{src.name} changed since it was checked; nothing was changed")
    audio = rendered.read_bytes()
    _same_length(original, audio)
    tagged = tag_clean_copy(original, audio, src.name)
    marked = tag_explicit(original, src.name)  # checked before anything is written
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
    if keep:
        backup = mark_in_place(src, original, marked, moved, backup_dir)
    else:
        backup = move_away(src, original, marked, moved, backup_dir)
    return {
        "file": str(dst),
        "sha256": hashlib.sha256(tagged).hexdigest(),
        "moved_to": str(moved),
        "tag_backup": backup,
    }


def reads_back(path: Path, data: bytes) -> bool:
    """Whether the file at path holds exactly these bytes."""
    return _reads_back(path, data)


def move_away(src: Path, original: bytes, marked: bytes, moved: Path, backup_dir: Path) -> str:
    """The explicit original (its bytes in original, marked: the same audio marked EXPLICIT) moved into _to_delete at
    moved: its tags backed up and its move listed in the job's tag backup manifest first (pomona restore-tags <job uid>
    puts the old tags and its place back), marked, moved, and read back. Returns its tag backup's path."""
    entry = tagwriteback.backup_move(backup_dir, src, moved, original, after=marked)
    moved.parent.mkdir(parents=True, exist_ok=True)
    if marked != original:
        fsutil.atomic_write_bytes(src, marked)
    src.rename(moved)
    if not _reads_back(moved, marked):
        raise InstallError(f"{moved} does not read back as the original marked EXPLICIT")
    return str(Path(backup_dir) / entry["tagbak"])


def mark_in_place(src: Path, original: bytes, marked: bytes, target: Path, backup_dir: Path) -> str:
    """The explicit original kept in its folder (the setting Keep both): marked EXPLICIT and renamed to target, with
    the old tags and name backed up as move_away does (tagwriteback.rewrite). Returns its tag backup's path ("" when it
    carried the marker and the name already, so nothing was written)."""
    if marked == original and target == src:
        if not _reads_back(src, marked):
            raise InstallError(f"{src} does not read back as the original marked EXPLICIT")
        return ""
    entry = tagwriteback.rewrite(backup_dir, src, original, marked, target)
    return str(Path(backup_dir) / entry["tagbak"])


class Replaced(TypedDict):
    file: str
    sha256: str
    replaced_to: str


def replaced_name(dst: Path, where: str) -> Path:
    """Where a copy about to be replaced at dst is kept: _to_delete as "<name> (replaced <date>).mp3", the next free
    "<name> (replaced <date>) 2.mp3" when that is taken."""
    keep = to_delete_dir(dst.parent, where)
    stem, n = f"{dst.stem} (replaced {time.strftime('%Y%m%d')})", 1
    kept = keep / f"{stem}{dst.suffix}"
    while kept.exists():
        n += 1
        kept = keep / f"{stem} {n}{dst.suffix}"
    return kept


def replace_clean(dst: Path, rendered: Path, original: bytes, where: str) -> Replaced:
    """A new clean copy in place of the one at dst, made before from the same original (a scan again found more to
    clean): the rendered audio, as long as the original, tagged as the copy it replaces is now (its tags may have been
    put right since; the title ends CLEAN, ITUNESADVISORY 2). The old copy is kept in _to_delete as "<name> (replaced
    <date>).mp3" before the new one takes its place; the original stays where it is."""
    dst, rendered = Path(dst), Path(rendered)
    try:
        old = dst.read_bytes()
    except FileNotFoundError:
        raise InstallError(f"{dst.name} is not there any more; nothing was changed") from None
    audio = rendered.read_bytes()
    _same_length(original, audio)
    tagged = tag_clean_copy(old, audio, dst.name)
    keep = to_delete_dir(dst.parent, where)
    kept = replaced_name(dst, where)
    part = dst.with_name(dst.name + ".part")
    try:
        fsutil.atomic_write_bytes(part, tagged)
        if not _reads_back(part, tagged):
            raise InstallError(f"{part.name} does not read back as written")
        keep.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_bytes(kept, old)
        if not _reads_back(kept, old):
            raise InstallError(f"{kept.name} does not read back as the copy it keeps")
        fsutil.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)
    if not _reads_back(dst, tagged):
        raise InstallError(f"{dst.name} does not read back as written")
    return {"file": str(dst), "sha256": hashlib.sha256(tagged).hexdigest(), "replaced_to": str(kept)}
