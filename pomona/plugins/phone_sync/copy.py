"""phones.copy: put on a phone what it lacks of the kept folders (a plan's Go). It looks at both sides again first,
so it copies what is missing now, not what was missing when the plan was made, and checks the phone has room.

Each file goes under a temporary name in its folder (".<name>.pomona-part", which no music player takes for a song)
and takes its own name only once its size on the phone matches, so a phone unplugged mid-way, or a copy that failed,
never leaves a half file under a song's name. Nothing on the phone is removed except that temporary file. A job
stopped (Cancel, or the phone unplugged) leaves the rest for the next look."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import phones, tree
from .adb import Adb, Device, PhoneError, phone_path
from .look import survey
from .options import read

if TYPE_CHECKING:
    from ..runtime import JobContext

ROOM = 256 * 10**6  # bytes kept free on a phone beyond what a copy needs
MAX_FAILED = 5  # files that may fail in one copy before it stops: past that, something is wrong with the phone


def ready_device(adb: Adb, serial: str) -> Device:
    for d in adb.devices():
        if d.serial == serial:
            if not d.ready:
                raise ValueError(f"{d.name} is plugged in but not ready ({d.state}): unlock it and allow this computer")
            return d
    raise ValueError("the phone isn't plugged in now: plug it in and unlock it, then Go again")


def run(ctx: JobContext, adb: Adb) -> dict[str, object]:
    p = ctx.params
    serial, root = p.get("serial"), p.get("root")
    if not isinstance(serial, str) or not serial or not isinstance(root, str):
        raise ValueError("which phone? (serial and root)")
    opts = read(ctx.settings)
    if not opts.ready or opts.source is None:
        raise ValueError("Phone sync needs Copy from and the folders to keep (its Settings)")
    state = ctx.host.state_dir
    dev = ready_device(adb, serial)
    if p.get("confirm"):
        phones.update(state, serial, name=dev.name, root=root, confirmed=True)
        ctx.say(f"{dev.name} keeps its folders in {root or 'its storage'}.")
    for missing in tree.missing_folders(opts.source, opts.folders):
        ctx.say(f"{missing} isn't in {opts.source}: nothing of it to copy.")
    sv = survey(adb, dev, opts, state, root=root or "")
    pl = sv.plan
    if not pl.copies:
        phones.update(state, serial, seen=time.time(), up_to_date=time.time())
        ctx.say(f"{dev.name} has everything already ({tree.files_text(pl.same)}).")
        return {"phone": dev.name, "copied": 0, "bytes": 0, "same": pl.same}
    free = adb.free(serial)
    if free < pl.bytes + ROOM:
        raise ValueError(
            f"{dev.name} has {tree.size_text(free)} free; this copy needs {tree.size_text(pl.bytes)} and "
            f"{tree.size_text(ROOM)} to spare. Make room on the phone, or keep fewer folders."
        )
    ctx.say(
        f"Copying {tree.files_text(len(pl.copies))} ({tree.size_text(pl.bytes)}) to {dev.name}, {phone_path(root)}."
    )
    copied, done_bytes, failed = 0, 0, []
    made: set[str] = set()
    albums = {folder: n for folder, n, _ in tree.by_album(pl.copies)}
    left = dict(albums)
    for c in pl.copies:
        ctx.check()
        try:
            put(adb, serial, opts.source / c.rel, phone_path(root, c.dest), c.size, made)
        except (PhoneError, OSError) as e:
            failed.append(c.rel)
            ctx.say(f"Couldn't copy {c.rel}: {e}")
            if not any(d.serial == serial and d.ready for d in _devices(adb)):
                raise ValueError(f"{dev.name} went away after {tree.files_text(copied)}: the rest go next time") from e
            if len(failed) >= MAX_FAILED:
                raise ValueError(f"{len(failed)} files failed: stopped. The last: {e}") from e
            continue
        copied += 1
        done_bytes += c.size
        album = c.rel.rpartition("/")[0]
        left[album] -= 1
        if left[album] == 0:
            ctx.say(f"{album}: {tree.files_text(albums[album])} copied.")
    phones.update(state, serial, seen=time.time(), copied_at=time.time(), copied=copied)
    if failed:
        raise ValueError(f"copied {tree.files_text(copied)}; {tree.files_text(len(failed))} failed: {failed[0]}")
    ctx.say(f"Done: {tree.files_text(copied)}, {tree.size_text(done_bytes)}, on {dev.name}.")
    return {"phone": dev.name, "copied": copied, "bytes": done_bytes, "same": pl.same}


def put(adb: Adb, serial: str, local: Path, dest: str, size: int, made: set[str]) -> None:
    """One file onto the phone: under its temporary name, its size checked, then its own name. A failure removes the
    temporary file (when the phone is still there) and raises."""
    folder, _, name = dest.rpartition("/")
    part = f"{folder}/.{name}.pomona-part"
    try:
        if folder not in made:
            adb.mkdir(serial, folder)
            made.add(folder)
        adb.push(serial, local, part, size)
        got = adb.size(serial, part)
        if got != size:
            raise PhoneError(f"it arrived with {got} bytes of {size}")
        adb.move(serial, part, dest)
    except PhoneError, OSError:
        with contextlib.suppress(PhoneError):
            adb.remove(serial, part)  # the phone gone, as a rule: the next look starts again
        raise


def _devices(adb: Adb) -> list[Device]:
    try:
        return adb.devices()
    except PhoneError:
        return []
