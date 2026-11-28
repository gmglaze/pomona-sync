"""Tiny MP3 files and covers for the simulator and the tests: the 1.5 s silent fixture with made-up tags, never real
music. tests/conftest.py re-exports make_track and jpeg from here, so there is one way to build a test track."""

import io
import shutil
import tempfile
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "silence.mp3"


def jpeg(size=(1200, 1200), colour=(200, 40, 40)) -> bytes:
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "JPEG")
    return b.getvalue()


def make_track(folder: Path, name: str, frames=(), v2_version=3, id3v1=False, repeat=1) -> Path:
    """Copy the silent fixture to folder/name and give it the given mutagen frames (none: an untagged file).
    repeat: the fixture's audio that many times over (a longer song, so its audio differs from a plain one)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    shutil.copy(FIXTURE, p)
    if repeat > 1:
        b = p.read_bytes()
        start = 10 + ((b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9]) if b[:3] == b"ID3" else 0
        p.write_bytes(b[:start] + b[start:] * repeat)
    if frames:
        from mutagen.id3 import ID3

        t = ID3()
        for f in frames:
            t.add(f)
        t.save(str(p), v2_version=v2_version)
    if id3v1:
        with open(p, "ab") as fh:
            fh.write(b"TAG" + b"\0" * 125)
    return p


def song_frames(
    title, artist, album, album_artist, track, genre="Pop", year=None, cover=None, untidy=False, track_total=None
) -> list:
    """The ID3 frames of one song. untidy adds what the cleaner takes out (a track total, a disc number, a comment and a
    hidden frame), so a cleaned copy differs from its source and a write-back has something to change."""
    from mutagen.id3 import APIC, COMM, TALB, TCON, TIT2, TPE1, TPE2, TPOS, TRCK, TXXX, TYER

    trck = f"{track}/{track_total}" if untidy and track_total else (str(track) if untidy else f"{int(track):02d}")
    out = [
        TIT2(encoding=3, text=title),
        TPE1(encoding=3, text=artist),
        TALB(encoding=3, text=album),
        TPE2(encoding=3, text=album_artist),
        TRCK(encoding=3, text=trck),
    ]
    if genre:
        out.append(TCON(encoding=3, text=genre))
    if year:
        out.append(TYER(encoding=3, text=str(year)))
    if cover:
        out.append(APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=cover))
    if untidy:
        out += [
            TPOS(encoding=3, text="1/1"),
            COMM(encoding=3, lang="eng", desc="", text="ripped for a test"),
            TXXX(encoding=3, desc="Example Tracking", text="0001"),
        ]
    return out


def song_bytes(**song) -> bytes:
    """The bytes of one tagged silent song (song_frames' arguments)."""
    with tempfile.TemporaryDirectory(prefix="pomona_sim_song_") as d:
        return make_track(Path(d), "song.mp3", song_frames(**song)).read_bytes()


def album_folder(
    folder: Path,
    titles=("First Song", "Second Song"),
    album="Album One",
    album_artist="Example Artist",
    artist=None,
    genre="Pop",
    year=2024,
    cover=True,
    untidy=False,
    first=1,
    repeat=1,
) -> Path:
    """A folder of tagged silent songs, "NN Title.mp3", numbered from first. cover: True for a made-up red cover,
    bytes for your own, None for none. untidy: tags the cleaner will change, so a send writes something back to the
    folder. repeat: longer audio (see make_track)."""
    folder = Path(folder)
    art = jpeg((600, 600)) if cover is True else cover
    for i, title in enumerate(titles, first):
        make_track(
            folder,
            f"{i:02d} {title}.mp3",
            song_frames(
                title=title,
                artist=artist or album_artist,
                album=album,
                album_artist=album_artist,
                track=i,
                genre=genre,
                year=year,
                cover=art,
                untidy=untidy,
                track_total=len(titles),
            ),
            repeat=repeat,
        )
    return folder
