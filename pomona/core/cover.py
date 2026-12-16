"""Cover art helpers: pull the front cover out of an MP3's ID3 tag, find an album folder's cover image, and normalise
a cover to a baseline RGB JPEG of at most 600x600 (the rule for embedded art)."""

import io
import logging
from pathlib import Path

from .models import CoverInfo

log = logging.getLogger(__name__)


def front_cover(mp3: bytes | Path) -> bytes | None:
    """The front cover in an MP3's tag (else its first picture): mp3 is the file's bytes, or its path (then only the
    tag is read)."""
    from mutagen.id3 import ID3

    try:
        tags = ID3(str(mp3) if isinstance(mp3, Path) else io.BytesIO(mp3))
    except Exception as e:  # noqa: BLE001 - mutagen raises many kinds of error on a missing or damaged tag; each means no cover
        log.debug("no readable ID3 tag, so no cover: %s: %s", type(e).__name__, e)
        return None
    pics = tags.getall("APIC")
    if not pics:
        return None
    pics.sort(key=lambda p: 0 if p.type == 3 else 1)  # front cover first
    data: bytes = pics[0].data  # mutagen's frames are untyped
    return data


MAX_IMAGE = 8_000_000  # an image file bigger than this in an album folder isn't its cover
IMAGE_NAMES = ("cover", "folder", "front")  # an album folder's cover image is named so, as a rule


def folder_image(folder: Path) -> Path | None:
    """An album folder's cover image: a .jpg, .jpeg or .png file in it named cover, folder or front first (in any
    letter case), else the biggest; None when it has none. A file over MAX_IMAGE, or an empty one, isn't a cover."""
    imgs = [p for ext in ("*.jpg", "*.jpeg", "*.png") for p in folder.glob(ext) if 0 < p.stat().st_size <= MAX_IMAGE]
    if not imgs:
        return None
    return min(imgs, key=lambda p: (p.stem.lower() not in IMAGE_NAMES, -p.stat().st_size, p.name))


MAX_SIDE = 600  # covers at most 600x600
MAX_KB = 250  # a 600x600 JPEG at quality 90 is about 100-150 KB; anything far bigger is bloat (metadata, q100)


def album_cover(folder: Path) -> tuple[bytes, float] | None:
    """(the cover of an album folder, when it last changed): the first song's front cover in its tag, else an image
    file in the folder (folder_image), or None. An import's row in Activity shows this (GET /api/imports/<uid>/art);
    the review sheet (jobs/album._cover) takes the songs' cover as its checks read it, then the same folder_image, so an
    album whose songs carry no cover but whose folder holds a .jpg shows it in both (14 Dec 2026: the sheet showed
    none for such an album while History's row showed the .jpg). An album in disc folders, or in a folder another
    wraps, is read there (core/albumfolder.py): its first songs, then an image beside its songs if the album folder
    itself has none (14 Dec 2026)."""
    from . import albumfolder

    found = albumfolder.songs(folder)
    for f, _disc in found[:3]:
        got = front_cover(f)
        if got:
            return got, f.stat().st_mtime
    for where in dict.fromkeys([folder, *(s.path.parent for s in found[:1])]):
        pick = folder_image(where)
        if pick is not None:
            return pick.read_bytes(), pick.stat().st_mtime
    return None


def normalise(img_bytes: bytes, max_side: int = MAX_SIDE, max_kb: int = MAX_KB) -> tuple[bytes, CoverInfo]:
    """Pass a cover through untouched only if it is already a baseline RGB JPEG within max_side AND max_kb;
    otherwise re-encode it as one (shrunk to fit max_side, aspect kept, never enlarged, metadata dropped)."""
    from PIL import Image

    im = Image.open(io.BytesIO(img_bytes))
    fmt = im.format
    size = im.size
    if (
        fmt == "JPEG"
        and im.mode == "RGB"
        and max(size) <= max_side
        and len(img_bytes) <= max_kb * 1024
        and not im.info.get("progressive")
        and not im.info.get("progression")
    ):
        return img_bytes, {
            "source_format": fmt,
            "source_size": size,
            "size": size,
            "bytes": len(img_bytes),
            "unchanged": True,
        }
    rgb = im.convert("RGB")
    if max(rgb.size) > max_side:
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    rgb.save(out, "JPEG", quality=90, optimize=True, progressive=False)
    return out.getvalue(), {
        "source_format": fmt,
        "source_size": size,
        "size": rgb.size,
        "bytes": len(out.getvalue()),
        "source_bytes": len(img_bytes),
    }
