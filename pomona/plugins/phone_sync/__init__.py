"""Phone sync, one of Pomona's own plugins (id "phones"): keeps chosen folders of a music folder on Android phones
over USB (4 Dec 2026: the owner's gym programs to the phones his class player reads them from).

  options.py  its settings: the folder to copy from, the folders each phone keeps, the folder on the phone, adb's
  adb.py      the phone, through adb: phones plugged in, their files, free space, a copy
  tree.py     both sides as plain data, the folder on a phone that holds the kept folders, and the plan
  phones.py   the phones it has seen (phones.json in its own folder): each one's confirmed folder and last copy
  look.py     a look at a phone plugged in, and its plan (Proposal)
  copy.py     its one job, phones.copy

How it goes: every WATCH_EVERY seconds it asks adb which phones are plugged in. A phone that has just been plugged
in, or one that has been in for REPLAN seconds since its last look, or any phone when a folder appears in or goes
from a kept folder, gets a look in the background (Host.submit). The look's plan waits on the plugin's page: the
first for each phone always waits for the owner's Go, which also confirms the folder it found on the phone; after
that, plans go straight through when the plugin is hands-off. It adds and updates, never removes: files only on the
phone are counted in the plan and left alone.

No program or brand is named here: what goes to the phones is the owner's settings."""

from __future__ import annotations

import functools
import os
import threading
import time
from typing import TYPE_CHECKING

from ..base import JobKind, Plugin, Proposal, Status
from . import look, options, phones, tree
from .adb import Adb, Device, PhoneError, find_adb

if TYPE_CHECKING:
    from ..runtime import Host, JobContext

WATCH_EVERY = 10.0  # seconds between asking adb which phones are plugged in
REPLAN = 600.0  # seconds a plugged-in phone waits between looks, when nothing here changed
NO_ADB = "adb isn't installed: run winget install Google.PlatformTools, or name the folder holding adb in Settings."


def adb_for(opts: options.Options) -> Adb | None:
    exe = find_adb(opts.adb_folder)
    return Adb(exe) if exe else None


def _copy(ctx: JobContext) -> dict[str, object]:
    from . import copy

    adb = adb_for(options.read(ctx.settings))
    if adb is None:
        raise ValueError(NO_ADB)
    return copy.run(ctx, adb)


def _folders_now(opts: options.Options) -> tuple[str, ...]:
    """The folders in the kept folders, by name: cheap (one level), and it changes when a release is added or goes.
    Names only: Windows may update a folder's time in its parent's listing a moment late, which would read as a
    change; a file changed inside a folder is found by the look every REPLAN seconds."""
    out: list[str] = []
    if opts.source is None:
        return ()
    for f in opts.folders:
        try:
            with os.scandir(opts.source / f) as it:
                out.extend(f"{f}/{e.name}" for e in it if e.is_dir() and not tree.skipped(e.name))
        except OSError:
            continue
    return tuple(sorted(out))


class PhoneSync(Plugin):
    id = "phones"
    name = "Phone sync"
    description = (
        "Keeps the folders you choose (your gym music, say) on your Android phones over USB, in the folder your "
        "player reads: what a phone lacks is copied when it's plugged in. Needs adb and USB debugging on the phone."
    )
    part_of_pomona = True
    settings = options.SETTINGS
    jobs = (
        JobKind(
            "copy",
            "Copy to a phone",
            _copy,
            lane="phones",
            describe=lambda p: f"Phone sync: copy to {p.get('name') or 'a phone'}",
        ),
    )
    watch_every = WATCH_EVERY

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: list[Device] = []
        self._problem = ""  # why the last look couldn't ask adb
        self._looked: dict[str, float] = {}  # serial -> when it last got a look
        self._folders: tuple[str, ...] = ()
        self._found: dict[str, str] = {}  # serial -> what its last look said

    # ---- the look ----
    def watch(self, host: Host) -> list[Proposal]:
        opts = options.read(host.settings)
        if not opts.ready:
            return []
        adb = adb_for(opts)
        if adb is None:
            self._set([], NO_ADB)
            return []
        try:
            devs = adb.devices()
        except PhoneError as e:
            self._set([], f"adb couldn't list the phones: {e}")
            return []
        self._set(devs, "")
        now, folders = time.time(), _folders_now(opts)
        changed = folders != self._folders
        self._folders = folders
        for d in devs:
            if not d.ready:
                continue
            last = self._looked.get(d.serial, 0.0)
            if changed or now - last >= REPLAN:
                self._looked[d.serial] = now
                host.submit(functools.partial(self._look, host, adb, d), f"look:{d.serial}")
        here = {d.serial for d in devs if d.ready}
        for serial in list(self._looked):
            if serial not in here:
                del self._looked[serial]  # unplugged: a look as soon as it is back
        return []

    def _set(self, devs: list[Device], problem: str) -> None:
        with self._lock:
            self._devices, self._problem = devs, problem

    def _look(self, host: Host, adb: Adb, dev: Device) -> Proposal | None:
        opts = options.read(host.settings)
        if not opts.ready:
            return None
        if any(p.params.get("serial") == dev.serial and p.state in ("waiting", "approved") for p in host.proposals()):
            look.note_seen(host.state_dir, dev)
            return None  # its plan waits already: Go copies what is missing then
        try:
            sv = look.survey(adb, dev, opts, host.state_dir)
        except PhoneError as e:
            self._found[dev.serial] = f"couldn't look: {e}"
            return None
        look.note_seen(host.state_dir, dev, sv)
        pl = sv.plan
        self._found[dev.serial] = (
            f"{tree.files_text(len(pl.copies))} to copy" if pl.copies else f"up to date ({tree.files_text(pl.same)})"
        )
        return look.proposal(dev, sv, opts)

    # ---- what the page says ----
    def status(self, host: Host) -> Status:
        opts = options.read(host.settings)
        if not opts.ready:
            return Status(
                line="Choose what goes to your phones",
                needs=("Set Copy from and Folders each phone keeps in this plugin's Settings.",),
            )
        with self._lock:
            devs, problem = list(self._devices), self._problem
        known = phones.load(host.state_dir)
        needs: list[str] = []
        if problem:
            needs.append(problem)
        if opts.source is not None:
            needs.extend(f"{m} isn't in {opts.source}." for m in tree.missing_folders(opts.source, opts.folders))
        doing = []
        for d in devs:
            if d.state == "unauthorized":
                needs.append(f"{d.name}: unlock it and allow this computer (the phone asks, with USB debugging on).")
            elif not d.ready:
                needs.append(f"{d.name} is plugged in but {d.state}: unplug it and plug it in again.")
            else:
                ph = known.get(d.serial)
                where = (
                    opts.phone_folder or (ph.root if ph and ph.confirmed else "")
                ) or "its folder not confirmed yet"
                doing.append(f"{d.name} plugged in ({where}): {self._found.get(d.serial, 'looking')}")
        away = [p for s, p in known.items() if s not in {d.serial for d in devs}]
        for p in sorted(away, key=lambda x: x.seen, reverse=True)[:4]:
            last = f"last copy {phones.ago(p.copied_at)}" if p.copied_at else "nothing copied yet"
            doing.append(f"{p.name or p.serial}: not plugged in, {last}")
        return Status(
            line=f"Keeps {', '.join(opts.folders)} on your phones, from {opts.source}",
            doing=". ".join(doing) + ("." if doing else ""),
            needs=tuple(needs),
        )
