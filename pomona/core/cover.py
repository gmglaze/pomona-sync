"""Cover art helpers: pull the front cover out of an MP3's ID3 tag and normalise it to a
baseline RGB JPEG of at most 600x600 (the rule for embedded art)."""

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


MAX_SIDE = 600  # covers at most 600x600
MAX_KB = 250  # a 600x600 JPEG at quality 90 is about 100-150 KB; anything far bigger is bloat (metadata, q100)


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
