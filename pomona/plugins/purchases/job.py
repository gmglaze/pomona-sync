"""purchases.join: a plan's Go (or hands-off). For the store file of the plan, looked at again now (what is there now is
what is joined), each song of it in turn:

  1. asked again of the plugins (registry.bought_song): the album may have changed since the plan was made. A song
     nobody wants now is left where it is; one that matches but isn't confirmed clean is joined only when the plan was
     the owner's Go (it was owner_only), never on its own;
  2. made into a 320 kbps MP3 in a temporary folder with the core encoder (core/mp3encode.py), and checked: every frame
     read, 320 kbps, as long as the song within a second. An MP3 from a store needs no conversion (a 256 kbps one from
     Amazon is not 320 kbps and stays what it is), only its frames and length are checked;
  3. once the album's own send or replace has finished (JobContext.wait_for_sends), handed to the plugin that wanted it
     (registry.join_bought), which places it and applies its own settings (Explicit content: "When a clean version
     arrives"). Nothing of the store file's tags is passed: the MP3 given has none;
  4. when every song of the file was placed or found in its album already, the store file moves to
     <watched folder>/_to_delete/<its path under that folder> (Settings, Store purchases, After a song is joined: or it
     stays); a zip goes whole, once every song it held was dealt with. Nothing is ever deleted;
  5. each album that changed is sent to the main iPod (an update: it never adds an album the iPod doesn't have), which
     waits while the iPod isn't connected; its explicit song is replaced in place with its plays kept, or the clean one
     is added beside it, as the plugin's setting says.

A song that can't be joined is named, with why, in the job's log and in Activity; the others go on, and the job then
fails so that Go again tries the rest. A send that can't be queued (no main iPod known yet) fails nothing: the album
is joined here, and its next send takes the clean version to the iPod."""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ... import jobs
from ...core import fsutil, mp3encode, mp3info
from ...core.boughtsong import ABSENT, ELSEWHERE, JOIN, PRESENT, BoughtSong, BoughtUse
from ...jobs import mp3tools
from .. import registry
from . import reader, state

if TYPE_CHECKING:
    from ..runtime import JobContext

HOLD_ALSO = ("explicit.clean", "explicit.mark")  # jobs of the Explicit content plugin that rewrite an album's songs
LENGTH = 1.0  # seconds a pass-through MP3's length may differ from the store file's
STORES = {"itunes": "iTunes", "amazon": "Amazon", "other": "the store"}


def run(ctx: JobContext) -> dict[str, object]:
    params = ctx.params
    path = Path(str(params.get("file") or ""))
    if not path.is_file():
        raise ValueError(f"{path.name or 'the store file'} isn't there any more: nothing was changed")
    songs = [BoughtSong.of_view(v) for v in params.get("songs") or []]
    if not songs:
        raise ValueError("the plan names no song")
    owner = ctx.proposal is not None and ctx.proposal.owner_only and ctx.proposal.by == "owner"
    work = Joiner(
        ctx, path, Path(str(params.get("root") or path.parent)), int(params.get("total") or len(songs)), owner
    )
    work.go(songs)
    return work.report()


class Joiner:
    """One store file's songs joined, and what became of each (see the module's docstring)."""

    def __init__(self, ctx: JobContext, path: Path, root: Path, total: int, owner: bool) -> None:
        self.ctx, self.path, self.root, self.total, self.owner = ctx, path, root, total, owner
        self.state_dir = ctx.host.state_dir
        self.joined: list[dict[str, Any]] = []
        self.used = 0  # songs placed or found in their album already
        self.left: list[str] = []
        self.failed: list[str] = []
        self.folders: dict[str, str] = {}  # album folder -> album's name
        self.unsent: list[str] = []  # albums joined here whose send couldn't be queued
        self.moved = ""

    # ---- the songs ----
    def go(self, songs: list[BoughtSong]) -> None:
        parent = self.state_dir / "tmp"
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".purchase-", dir=parent) as tmp:
            for n, song in enumerate(songs, 1):
                self.ctx.check()
                try:
                    self._one(song, Path(tmp), n)
                except (ValueError, OSError, zipfile.BadZipFile) as e:
                    self._failed(song, str(e))
        self._file_away()
        self._send()
        if self.failed:
            raise ValueError("; ".join(self.failed) + ". Press Go again to try the rest.")

    def _one(self, song: BoughtSong, tmp: Path, n: int) -> None:
        use = registry.bought_song(song)
        if use is None or use.action in (ELSEWHERE, ABSENT):
            self._left(song, use)
        elif use.action == PRESENT:
            self.used += 1
            self.ctx.say(f"{song.title}: {use.note}")
            self._result(song, use, "bought", f"Bought: {song.title} ({STORES[song.store]}): {use.note}")
        elif use.action == JOIN and (use.confirmed or self.owner):
            self._join(song, use, tmp, n)
        else:
            self.left.append(song.title)
            self.ctx.say(
                f"{song.title}: left where it is: nothing says it is the clean version, and you haven't said so"
            )

    def _left(self, song: BoughtSong, use: BoughtUse | None) -> None:
        self.left.append(song.title)
        why = use.note if use is not None else "no album wants it now"
        self.ctx.say(f"{song.title}: left where it is ({why})")
        if use is not None:
            self._result(song, use, "left", f"Bought: {song.title}: {why}")

    def _join(self, song: BoughtSong, use: BoughtUse, tmp: Path, n: int) -> None:
        ctx = self.ctx
        ctx.wait_for_sends(use.folder, also=HOLD_ALSO)
        ctx.check()
        ctx.say(f"{song.title}: making its MP3")
        mp3 = self._mp3(song, tmp, n)
        ctx.check()
        got = registry.join_bought(use, song, mp3, ctx.say, jobs.tag_backup_dir(ctx.job))
        self.used += 1
        self.folders[str(use.folder)] = use.album
        if got.get("already"):
            self._result(
                song,
                use,
                "bought",
                f"Bought: {song.title} ({STORES[song.store]}): {use.album} has a clean version of it already",
            )
            return
        line = sentence(song, use, got)
        self.joined.append(
            {"title": use.title, "album": use.album, "folder": str(use.folder), "placed": got.get("placed")}
        )
        ctx.say(line)
        self._result(song, use, "bought", line)

    def _mp3(self, song: BoughtSong, tmp: Path, n: int) -> Path:
        """The song as a checked MP3 in tmp: an MP3 as it is, anything else converted by the core encoder."""
        src = self._extract(song, tmp, n)
        got = reader.read(str(src), str(src))
        if got is None:
            raise ValueError(f"{song.name} can't be read as a song any more")
        if src.suffix.lower() == ".mp3":
            return self._checked_mp3(src, got.song.seconds)
        ff = mp3tools.find()
        if ff is None:
            raise ValueError(mp3tools.NO_FFMPEG)
        out = tmp / f"{n:03d}.mp3"
        ff.convert(src, out, got.rate, got.channels)
        mp3encode.check_audio(out, song.name, got.rate, got.song.seconds, got.estimated)
        return out

    def _checked_mp3(self, mp3: Path, seconds: float) -> Path:
        """A store's MP3, as it is: every frame read, as long as the song says (within LENGTH)."""
        try:
            info = mp3info.analyse(mp3)
        except (ValueError, OSError) as e:
            raise ValueError(f"{mp3.name}: its MP3 can't be read back ({e})") from None
        if abs(info["total_time_ms"] / 1000 - seconds) > LENGTH:
            raise ValueError(
                f"{mp3.name}: its MP3 is {info['total_time_ms'] / 1000:.1f} s long, the song {seconds:.1f} s"
            )
        return mp3

    def _extract(self, song: BoughtSong, tmp: Path, n: int) -> Path:
        """The song's file: the store file itself, or a zip's member copied into tmp under a plain name of its own."""
        if not song.member:
            if self.path.suffix.lower() == ".mp3":
                out = tmp / f"{n:03d}-store.mp3"
                shutil.copy2(self.path, out)
                return out
            return self.path
        out = tmp / f"{n:03d}-{Path(song.member.replace(chr(92), '/')).name}"
        with zipfile.ZipFile(self.path) as zf, zf.open(song.member) as src, open(out, "wb") as dst:
            shutil.copyfileobj(src, dst)
        return out

    # ---- what became of it ----
    def _result(self, song: BoughtSong, use: BoughtUse, kind: str, line: str) -> None:
        rid = f"{self.ctx.job.uid}|{song.member or song.name}"
        sub = f"{use.album or song.album} \u00b7 {STORES[song.store]}"
        state.result(self.state_dir, rid, kind, use.title or song.title, sub, line, str(use.folder))

    def _failed(self, song: BoughtSong, why: str) -> None:
        self.failed.append(f"{song.title}: {why}")
        self.ctx.say(f"{song.title}: not joined: {why}")
        rid = f"{self.ctx.job.uid}|{song.member or song.name}"
        state.result(
            self.state_dir,
            rid,
            "failed",
            song.title,
            f"{song.album} \u00b7 {STORES[song.store]}",
            f"Bought: {song.title} could not be joined: {why}",
        )

    def _file_away(self) -> None:
        """The store file to _to_delete once every song it held was placed or found in its album (or left, per the
        setting), and remembered as dealt with, so it is not asked about again."""
        st = self.path.stat()
        key = f"{self.path}|{st.st_size}|{int(st.st_mtime_ns / 1e9)}"
        whole = not self.failed and not self.left and self.used >= self.total
        if whole and self.ctx.settings.get("after", "to_delete") == "to_delete":
            self.moved = self._move_away()
        state.mark(self.state_dir, key, "done" if whole else "left")

    def _move_away(self) -> str:
        """<watched folder>/_to_delete/<its path under that folder>, the next free name when that is taken."""
        try:
            rel = self.path.relative_to(self.root)
        except ValueError:
            rel = Path(self.path.name)
        dest = self.root / fsutil.TO_DELETE / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            final = fsutil.rename_new(self.path, dest.parent, dest.name)
        except (OSError, ValueError) as e:
            self.ctx.say(f"{self.path.name}: left where it is: it couldn't be moved ({type(e).__name__}: {e})")
            return ""
        self.ctx.say(f"{self.path.name}: moved to {final}")
        return str(final)

    def _send(self) -> None:
        """Each album that changed, brought up to date on the main iPod (an update: an album the iPod doesn't have is
        not added). When it can't be queued (no main iPod known yet) the job says so and goes on: the album is joined
        and its store file dealt with already, so Go again would find nothing to do; the album's next send takes the
        clean version to the iPod."""
        for folder, album in self.folders.items():
            try:
                self.ctx.send(folder, title=f"Store purchases: update {album}", update_only=True)
            except ValueError as e:
                self.unsent.append(album)
                self.ctx.say(f"{album} is updated here but wasn't sent: {e}. Its next send takes it to the iPod.")

    def report(self) -> dict[str, object]:
        return {
            "file": str(self.path),
            "joined": self.joined,
            "used": self.used,
            "left": self.left,
            "failed": self.failed,
            "moved_to": self.moved,
            "albums": sorted(self.folders.values()),
            "unsent": self.unsent,
        }


def sentence(song: BoughtSong, use: BoughtUse, got: dict[str, Any]) -> str:
    """Activity's line for a joined song: "Bought: Cike Cike (clean, iTunes) joined DIRTY BLONDE: CHEMICAL CUT as track
    04; the explicit version is in _to_delete"."""
    track = f" as track {got['track']}" if got.get("track") else ""
    said = {
        "moved": "the explicit version is in _to_delete",
        "kept": "the explicit version stays in the album, marked EXPLICIT",
        "gone": "the explicit version was in _to_delete already",
    }.get(str(got.get("original")), "")
    edit = "Pomona's own clean edit is in _to_delete" if got.get("edit_to") else ""
    # an iTunes purchase also shows up on the owner's iPods by itself, as a store song with no file, which no sync can
    # remove (devices/health.py); hiding the purchase keeps it off them (owner, 17 Dec 2026: the Cike Cike single did)
    hide = (
        "to keep the store's copy off your iPods, hide it in iTunes (Account > Purchased)"
        if song.store == "itunes"
        else ""
    )
    tail = "; ".join(x for x in (said, edit, hide) if x)
    return f"Bought: {use.title} (clean, {STORES[song.store]}) joined {use.album}{track}" + (
        f"; {tail}" if tail else ""
    )
