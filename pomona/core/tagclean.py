"""Pomona tag cleaner: the album rules, applied to COPIES, with the audio verified byte-identical.

Rules (preferences, 26 Nov 2026):
- an ALLOWLIST (27 Nov 2026): only the supported frames survive; everything else (hidden / tracking frames, store and
  label data, publisher, ISRC, length, podcast frames...) is removed, plus the APEv2 and ID3v1 blocks (the Desiccate pass)
- kept when present (his choice): lyrics, composer, sort fields; a file with no tag at all gets one, title, artist and
  track number taken from its "NN. Artist - Title" filename
- clear disc number, compilation, content group, grouping, subtitle, every URL frame
- year: 4 digits only
- album and album artist set and identical on every track (track artist may vary)
- genre always set
- sort fields may stay, but the album-level ones (TSOA, TSO2) must match across the album or are cleared
- track number: zero-padded number only ("01")
- one front cover, at most 600x600, JPEG
- ID3v2.3, no ID3v1
- titles carry the official featured-artist credit: when the track artist lists more names than the
  album artist ("Nova; Guest Star" on an album by "Nova"), the title gets " (feat. Guest Star)" unless
  it already credits them; a per-track override map (Apple's official titles) can set any title outright
- a guest credited in the title comes out of the artist field
- EXPLICIT / CLEAN stays at the end of the title; tracks listed in defaults["explicit"] get EXPLICIT at the
  end of the title AND the filename
- a missing cover can be supplied (defaults["cover_jpeg"], Apple's 600x600 cover)
"""

import hashlib
import re
from pathlib import Path

POLICY_VERSION = 2
# always written by the cleaner (APIC is normalised separately; TDRC is rewritten as TYER)
CORE_FRAMES = {"TIT2", "TPE1", "TPE2", "TALB", "TRCK", "TYER", "TDRC", "TCON", "TBPM", "APIC"}
# kept when a file has them, unless the rules say otherwise (tag_policy.keep_when_present)
OPTIONAL_FRAMES = {"lyrics": {"USLT"}, "composer": {"TCOM"}, "sort": {"TSOP", "TSOA", "TSO2", "TSOT", "TSOC"}}
DEFAULT_OPTIONAL = ("lyrics", "composer", "sort")
KEEP_TXXX = {"ITUNESADVISORY"}
# the old blocklist, kept only so reports can say which removals are new under the allowlist
STRIP = re.compile(
    r"^(PRIV|GEOB|UFID|TXXX|COMM|NCON|MCDI|TENC|TSSE|TPOS|TCMP|TIT1|GRP1|TIT3|W[A-Z0-9]{3}|TDAT|TIME|TRDA|TDTG|TDEN|TDOR|TORY|TOFN|PCNT|POPM)"
)


def allowed_frames(optional=DEFAULT_OPTIONAL) -> set:
    keep = set(CORE_FRAMES)
    for name in optional or ():
        keep |= OPTIONAL_FRAMES.get(name, set())
    return keep


def frame_allowed(key: str, keep: set) -> bool:
    fid = key.split(":")[0][:4]
    if fid == "TXXX":
        return key.split(":", 1)[1].upper() in KEEP_TXXX if ":" in key else False
    return fid in keep


def from_filename(stem: str) -> dict:
    """Title, artist and track number from a filename like "05. Artist - Title", "05 - Artist - Title", "Artist - Title"."""
    out = {}
    m = re.match(r"^\s*(\d{1,3})\s*(?:[.\-_)]\s*|\s+)(.*)$", stem)
    rest = stem
    if m:
        out["track"], rest = int(m.group(1)), m.group(2)
    if " - " in rest:
        a, t = rest.split(" - ", 1)
        out["artist"], out["title"] = a.strip(), t.strip()
    else:
        out["title"] = rest.strip()
    return out


def read_tags(path):
    """The file's ID3 tag (an empty one if it has none), with a missing title, artist or track number filled from the
    "NN. Artist - Title" filename. The filled fields are listed in t._pomona_filled."""
    from mutagen.id3 import ID3, TIT2, TPE1, TRCK, ID3NoHeaderError

    try:
        t = ID3(str(path))
        filled = []
    except ID3NoHeaderError:
        t = ID3()
        filled = ["no tag"]
    g = from_filename(Path(path).stem)
    if not _txt(t, "TIT2") and g.get("title"):
        t.add(TIT2(encoding=3, text=g["title"]))
        filled.append("title")
    if not _txt(t, "TPE1") and g.get("artist"):
        t.add(TPE1(encoding=3, text=g["artist"]))
        filled.append("artist")
    if not _txt(t, "TRCK") and g.get("track"):
        t.add(TRCK(encoding=3, text=str(g["track"]).zfill(2)))
        filled.append("track number")
    t._pomona_filled = filled
    return t


def v1_tail(b: bytes, start: int = 0) -> int:
    """Where the ID3v1 blocks at the end begin. Usually one; some tools leave a second (often empty) block in front of
    the one they append, so every 128-byte "TAG" block at the end counts (seen on 28 Nov in a real file)."""
    end = len(b)
    while end - start >= 128 and b[end - 128 : end - 125] == b"TAG":
        end -= 128
    return end


def audio_region(b: bytes) -> bytes:
    """The bytes between the tags. Before 1.1.0-rc.5 only the last ID3v1 block was discounted, so a file with two
    stopped the cleaner ("audio changed during tagging"); such a file never reached write-back, so no tag backup
    was made under the old rule that the new one would read differently."""
    start = 0
    if b[:3] == b"ID3":
        start = 10 + ((b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9]) + (10 if b[5] & 0x10 else 0)
    end = v1_tail(b, start)
    ape = b.rfind(b"APETAGEX", max(start, end - 65536), end)
    if ape != -1 and ape + 32 <= end:
        size = int.from_bytes(b[ape + 12 : ape + 16], "little")
        flags = int.from_bytes(b[ape + 20 : ape + 24], "little")
        tag_start = ape + 32 - size - (32 if flags & (1 << 31) else 0)
        if start <= tag_start < end:
            end = tag_start
    return b[start:end]


def title_marker(title: str):
    """EXPLICIT / CLEAN at the end of a title: bare in capitals, or bracketed in any case ("(Explicit)")."""
    m = re.search(r"(?:^|\s)(EXPLICIT|CLEAN)\s*$", title or "") or re.search(
        r"[\(\[](explicit|clean)[\)\]]\s*$", title or "", re.I
    )
    return m.group(1).upper() if m else None


def _marker(path, explicit=()) -> str:
    """EXPLICIT / CLEAN for a track: the title's marker, else the filename's, else EXPLICIT if listed, else None."""
    t = read_tags(path)
    tm = title_marker(_txt(t, "TIT2"))
    if tm:
        return tm
    m = re.search(r"\b(EXPLICIT|CLEAN)\b", Path(path).stem)
    if m:
        return m.group(1)
    adv = advisory(t)  # ITUNESADVISORY 1 = explicit, 2 = clean (the MP3 equivalent of iTunes' flag)
    if adv in (1, 2):
        return {1: "EXPLICIT", 2: "CLEAN"}[adv]
    trk = re.match(r"\d+", _txt(t, "TRCK") or "")
    return "EXPLICIT" if trk and int(trk.group()) in set(explicit) else None


def advisory(t):
    for fr in t.getall("TXXX"):
        if (fr.desc or "").upper() == "ITUNESADVISORY":
            try:
                return int(str(fr.text[0]).strip())
            except Exception:
                return None
    return None


def _txt(t, k):
    return str(t[k].text[0]).strip() if k in t and t[k].text and str(t[k].text[0]).strip() else None


def plan_album(folder: Path, defaults: dict = None) -> dict:
    """Read the album and decide album-level values. defaults may give genre / album_artist."""
    defaults = defaults or {}
    files = sorted(Path(folder).glob("*.mp3"))
    tags = {f: read_tags(f) for f in files}

    def common(key):
        vals = {_txt(t, key) for t in tags.values()} - {None}
        return vals

    albums = common("TALB")
    aas = common("TPE2")
    years = {(_txt(t, "TDRC") or _txt(t, "TYER") or "")[:4] for t in tags.values()} - {""}
    issues = []
    album = defaults.get("album") or (albums.pop() if len(albums) == 1 else None)
    if album is None:
        issues.append(f"album not identical or missing: {albums}")
    aa = defaults.get("album_artist") or (aas.pop() if len(aas) == 1 else None)
    if aa is None:
        issues.append(f"album artist not identical or missing: {aas}")
    import collections

    counts = collections.Counter(_txt(t, "TCON") for t in tags.values() if _txt(t, "TCON"))
    mixed = len(counts) > 1 and not defaults.get("genre")
    genre = defaults.get("genre") or (
        next(iter(counts)) if len(counts) == 1 and sum(counts.values()) == len(tags) else None
    )
    # a mixed album (download batch, compilation) keeps each track's genre; a track without one gets the most common
    genre_fill = defaults.get("genre") or (counts.most_common(1)[0][0] if counts else None)
    if genre is None and genre_fill is None:
        issues.append("genre missing on every track; give a default")
    year = years.pop() if len(years) == 1 and list(years)[0].isdigit() else None  # years may differ per track
    sort_album = common("TSOA")
    sort_aa = common("TSO2")
    return {
        "files": files,
        "album": album,
        "album_artist": aa,
        "genre": genre,
        "genre_fill": genre_fill,
        "mixed_genres": mixed,
        "genres": dict(counts),
        "year": year,
        "issues": issues,
        "keep_sort_album": sort_album.pop()
        if len(sort_album) == 1 and all(_txt(t, "TSOA") for t in tags.values())
        else None,
        "keep_sort_aa": sort_aa.pop() if len(sort_aa) == 1 and all(_txt(t, "TSO2") for t in tags.values()) else None,
        "width": max(2, len(str(len(files)))),
    }


def feat_title(title: str, artist: str, album_artist: str, seps=(";",)) -> str:
    """'Song' + 'Nova; Guest Star' (album artist 'Nova') -> 'Song (feat. Guest Star)'."""
    if not title or not artist or re.search(r"\b(feat\.?|ft\.?|featuring)\b|[\(\[]with\s", title, re.I):
        return title
    parts = [artist]
    for sep in seps:
        parts = [x.strip() for p_ in parts for x in p_.split(sep)]
    guests = [x for x in parts if x and x.lower() != (album_artist or "").lower()]
    if len(guests) == len(parts) or not guests:  # album artist not among them, or nobody extra: leave alone
        return title
    return f"{title} (feat. {' & '.join(guests)})"


def split_artists(artist: str, seps=(";",)) -> list:
    parts = [artist or ""]
    for sep in seps:
        parts = [x.strip() for p_ in parts for x in p_.split(sep)]
    return [x for x in parts if x]


def artist_without_credited_guests(artist: str, title: str, album_artist: str, seps=(";",)) -> str:
    """Once a guest is credited in the title ('(feat. Guest Star)'), the artist field drops them: 'Nova; Guest Star' -> 'Nova'."""
    m = re.search(r"[\(\[](?:feat\.?|ft\.?|featuring|with)\s+([^)\]]*)[\)\]]", title or "", re.I)
    if not m:
        return artist
    credited = {x.strip().lower() for x in re.split(r"\s*(?:&|,| and | x )\s*", m.group(1)) if x.strip()}
    keep = [a for a in split_artists(artist, seps) if a.lower() not in credited]
    return "; ".join(keep) if keep else artist


def is_korean(names: list, kpop_artists: list) -> bool:
    known = {a.lower() for a in kpop_artists}
    for n in names:
        if not n:
            continue
        if re.search(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]", n):
            return True  # Hangul
        if any(a.lower() in known for a in split_artists(n, (";", ",", "&"))):
            return True
    return False


def clean_album(folder: Path, out_dir: Path, defaults: dict = None) -> dict:
    from mutagen.id3 import APIC, ID3, TALB, TCON, TIT2, TPE2, TRCK, TSO2, TSOA, TYER

    from .cover import normalise

    p = plan_album(folder, defaults)
    if p["issues"]:
        raise ValueError("; ".join(p["issues"]))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "album": p["album"],
        "album_artist": p["album_artist"],
        "genre": p["genre"] or ("mixed" if p["mixed_genres"] else p["genre_fill"]),
        "year": p["year"] or "mixed",
        "tracks": [],
    }
    explicit = set((defaults or {}).get("explicit", []))
    album_cover = None  # a track without a cover gets the album's own, unless covers are per track (download batches)
    if (defaults or {}).get("share_cover", True):
        for f in p["files"]:
            pics = sorted(read_tags(f).getall("APIC"), key=lambda x: 0 if x.type == 3 else 1)
            if pics:
                album_cover = (normalise(pics[0].data)[0], f.name)
                break
    for f in p["files"]:
        src = f.read_bytes()
        marker = _marker(f, explicit)  # one marker for title and filename: existing one wins
        out_name = f.name
        if marker and (defaults or {}).get("rename_marked", True) and not re.search(r"\b(EXPLICIT|CLEAN)\b", f.stem):
            out_name = f"{f.stem} {marker}{f.suffix}"
        dst = out_dir / out_name
        dst.write_bytes(src)
        t = read_tags(dst)
        before = {
            k: (str(v)[:80] if not k.startswith("APIC") else f"{v.mime} {len(v.data)} bytes") for k, v in t.items()
        }
        filled = getattr(t, "_pomona_filled", [])
        changes = (
            [
                ("no tag in file; " if "no tag" in filled else "")
                + "from the filename: "
                + ", ".join(x for x in filled if x != "no tag")
            ]
            if [x for x in filled if x != "no tag"]
            else []
        )
        allowed = allowed_frames((defaults or {}).get("keep_optional", DEFAULT_OPTIONAL))
        for k in list(t.keys()):
            if frame_allowed(k, allowed):
                continue
            fid = k.split(":")[0]
            label = k if fid in ("TXXX", "COMM", "PRIV", "GEOB", "WXXX") and ":" in k else fid
            shown = "" if fid in ("PRIV", "GEOB", "MCDI", "USLT", "SYLT", "APIC") else f" ({str(t[k])[:40]})"
            changes.append(f"removed {label}{shown}")
            del t[k]
        g = p["genre"] or (_txt(t, "TCON") if p["mixed_genres"] else None) or p["genre_fill"]
        for frame, cls, val in (("TALB", TALB, p["album"]), ("TPE2", TPE2, p["album_artist"]), ("TCON", TCON, g)):
            if _txt(t, frame) != val:
                changes.append(f"{frame}: {_txt(t, frame)!r} -> {val!r}")
                t.setall(frame, [cls(encoding=3, text=val)])
        y = (_txt(t, "TDRC") or _txt(t, "TYER") or "")[:4] or p["year"]
        old_y = _txt(t, "TDRC") or _txt(t, "TYER")
        t.delall("TDRC")
        t.delall("TYER")
        if y:
            t.add(TYER(encoding=3, text=y))
            if old_y != y:
                changes.append(f"year: {old_y!r} -> {y!r}")
        trk = _txt(t, "TRCK")
        n = int(re.match(r"\d+", trk).group()) if trk and re.match(r"\d+", trk) else None
        if (defaults or {}).get("track_override") and len(p["files"]) == 1:
            n = int(defaults["track_override"])
        if n is None:
            raise ValueError(f"{f.name}: no track number")
        old_title = _txt(t, "TIT2")
        mk = re.search(r"\s+(EXPLICIT|CLEAN)\s*$", old_title or "")
        base_title = old_title[: mk.start()] if mk else old_title
        titles = (defaults or {}).get("titles", {})
        base_title = titles.get(n) or titles.get(str(n)) or base_title
        new_title = (
            feat_title(
                base_title, _txt(t, "TPE1"), p["album_artist"], tuple((defaults or {}).get("feat_separators", [";"]))
            )
            if (defaults or {}).get("feat_in_title", True)
            else base_title
        )
        if marker and not title_marker(new_title):
            new_title = f"{new_title} {marker}"
        want_adv = {"EXPLICIT": "1", "CLEAN": "2"}.get(marker)
        have_adv = advisory(t)
        if want_adv and str(have_adv) != want_adv:
            from mutagen.id3 import TXXX

            t.delall("TXXX:ITUNESADVISORY")
            t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text=want_adv))
            changes.append(f"explicit flag: ITUNESADVISORY = {want_adv} ({marker.lower()})")
        elif not want_adv and (
            have_adv is not None or t.getall("TXXX:ITUNESADVISORY")
        ):  # rule: only EXPLICIT (1) and CLEAN (2) carry it
            t.delall("TXXX:ITUNESADVISORY")
            changes.append("removed ITUNESADVISORY (no EXPLICIT/CLEAN marker)")
        if new_title != old_title:
            changes.append(f"title: {old_title!r} -> {new_title!r}")
            t.setall("TIT2", [TIT2(encoding=3, text=new_title)])
        if (defaults or {}).get("guest_out_of_artist", True):
            old_artist = _txt(t, "TPE1")
            new_artist = artist_without_credited_guests(
                old_artist, new_title, p["album_artist"], tuple((defaults or {}).get("feat_separators", [";"]))
            )
            if new_artist != old_artist:
                from mutagen.id3 import TPE1

                changes.append(f"artist: {old_artist!r} -> {new_artist!r}")
                t.setall("TPE1", [TPE1(encoding=3, text=new_artist)])
        new_trk = str(n).zfill(p["width"])
        if trk != new_trk:
            changes.append(f"TRCK: {trk!r} -> {new_trk!r}")
        t.setall("TRCK", [TRCK(encoding=3, text=new_trk)])
        for k, keep, cls in (("TSOA", p["keep_sort_album"], TSOA), ("TSO2", p["keep_sort_aa"], TSO2)):
            if k in t and keep is None:
                changes.append(f"removed {k} (not identical across album)")
                t.delall(k)
        pics = t.getall("APIC")
        if pics:
            pics.sort(key=lambda x: 0 if x.type == 3 else 1)
            jpg, info = normalise(pics[0].data)
            if len(pics) > 1 or not info.get("unchanged"):
                changes.append(
                    f"cover: {len(pics)} picture(s), {info['source_format']} {tuple(info['source_size'])} "
                    f"{len(pics[0].data) // 1024} KB -> one JPEG {tuple(info['size'])} {len(jpg) // 1024} KB"
                )
                t.delall("APIC")
                t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpg))
        elif (defaults or {}).get("cover_jpeg"):
            jpg, info = normalise((defaults or {})["cover_jpeg"])
            changes.append(f"cover: none in file -> Apple's cover, JPEG {info['size']}")
            t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=jpg))
        elif album_cover:
            changes.append(f"cover: none in file -> the album's cover (from {album_cover[1]})")
            t.add(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=album_cover[0]))
        else:
            changes.append("WARNING: no cover in file")
        carry = [
            fr for k in ("TSOP", "TSOA", "TSOT") if k in allowed for fr in t.getall(k)
        ]  # v2.4 sort frames iTunes reads in v2.3
        t.update_to_v23()
        for fr in carry:
            t.add(fr)
        t.save(str(dst), v2_version=3, v1=0)
        try:
            from mutagen.apev2 import APEv2

            APEv2(str(dst)).delete(str(dst))
            changes.append("removed APEv2 block")
        except Exception:
            pass
        if src[-128:-125] == b"TAG":  # save(v1=0) drops the last block; drop any left in front of it
            changes.append("removed ID3v1 block")
            out = dst.read_bytes()
            keep = v1_tail(out)
            if keep < len(out):
                dst.write_bytes(out[:keep])
                changes.append(f"removed {(len(out) - keep) // 128} more ID3v1 block(s)")
        if hashlib.sha256(audio_region(src)).digest() != hashlib.sha256(audio_region(dst.read_bytes())).digest():
            raise RuntimeError(f"{f.name}: audio changed during tagging; stopping")
        after = {
            k: (str(v)[:80] if not k.startswith("APIC") else f"{v.mime} {len(v.data)} bytes")
            for k, v in ID3(str(dst)).items()
        }
        if out_name != f.name:
            changes.append(f"filename: {f.name!r} -> {out_name!r}")
        report["tracks"].append(
            {
                "file": f.name,
                "out_file": out_name,
                "changes": changes,
                "before": before,
                "after": after,
                "audio_identical": True,
            }
        )
    return report
