"""Phone sync (pomona/plugins/phone_sync): the plan, adb's commands and what they print, the settings, and a look and
a copy end to end against a phone that is a folder (FakeAdb)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from pomona.plugins import phone_sync
from pomona.plugins.phone_sync import adb as A
from pomona.plugins.phone_sync import copy as C
from pomona.plugins.phone_sync import look as L
from pomona.plugins.phone_sync import options as O
from pomona.plugins.phone_sync import phones as P
from pomona.plugins.phone_sync import tree as T
from pomona.plugins.runtime import Cancelled

FOLDERS = "Aero, Boxing, Stretch"


def _write(f: Path, size: int, mtime: float | None = None) -> Path:
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * size)
    if mtime is not None:
        os.utime(f, (mtime, mtime))
    return f


@pytest.fixture
def gym(tmp_path):
    src = tmp_path / "Gym"
    _write(src / "Aero/Aero 139/01 First Light.mp3", 300, 1_000_000)
    _write(src / "Aero/Aero 139/10 I'm Here.mp3", 200, 1_000_000)
    _write(src / "Aero/Aero 139/cover.jpg", 50, 1_000_000)
    _write(src / "Aero/Aero 139/notes.txt", 10)  # not music: stays
    _write(src / "Aero/Aero 101/_bpm_backup/01 old.mp3", 99)  # a backup folder: stays
    _write(src / "Aero/Aero 101/.hidden.mp3", 5)
    _write(src / "Boxing/Boxing 58/01 Go.mp3", 400, 1_000_000)
    _write(src / "_to_delete/x.mp3", 1)
    return src


# ---- tree ----
def test_local_files_takes_music_and_covers_only(gym):
    got = T.local_files(gym, ["Aero", "Boxing", "Stretch"])
    assert sorted(got) == [
        "Aero/Aero 139/01 First Light.mp3",
        "Aero/Aero 139/10 I'm Here.mp3",
        "Aero/Aero 139/cover.jpg",
        "Boxing/Boxing 58/01 Go.mp3",
    ]
    assert got["Boxing/Boxing 58/01 Go.mp3"] == T.FileInfo(400, 1_000_000)
    assert T.missing_folders(gym, ["Aero", "Stretch"]) == ["Stretch"]


def test_find_root_takes_the_folder_holding_most_then_the_shallowest():
    dirs = [
        "/sdcard/Music",
        "/sdcard/Music/Gym",
        "/sdcard/Music/Gym/Aero",
        "/sdcard/Music/Gym/BOXING",
        "/sdcard/Old/Aero",
        "/sdcard/Music/Gym/Aero/Aero 139",
        "/elsewhere/Boxing",
    ]
    r = T.find_root(dirs, ["Aero", "Boxing", "Stretch"])
    assert r == T.Root("Music/Gym", ("Aero", "Boxing"))
    assert T.find_root(["/sdcard/A/Boxing", "/sdcard/B/C/Boxing"], ["Boxing"]) == T.Root("A", ("Boxing",))
    assert T.find_root(["/sdcard/Aero"], ["Aero"]) == T.Root("", ("Aero",))
    assert T.find_root(["/sdcard/Music"], ["Aero"]) is None


def test_plan_new_changed_same_and_only_on_the_phone():
    local = {
        "Aero/BP 1/a.mp3": T.FileInfo(10, 100.0),
        "Aero/BP 1/b.mp3": T.FileInfo(10, 100.0),  # same size, newer here: changed
        "Aero/BP 1/c.mp3": T.FileInfo(11, 100.0),  # other size: changed
        "Boxing/Boxing 2/d.mp3": T.FileInfo(5, 100.0),  # new, into the phone's BOXING
        "Aero/BP 2/e.mp3": T.FileInfo(7, 100.0),  # new album
    }
    phone = {
        "Aero/BP 1/A.mp3": T.FileInfo(10, 150.0),  # copied by hand, later: the same
        "Aero/BP 1/b.mp3": T.FileInfo(10, 90.0),
        "Aero/BP 1/c.mp3": T.FileInfo(10, 100.0),
        "BOXING/Boxing 1/z.mp3": T.FileInfo(1, 1.0),  # only on the phone
    }
    pl = T.plan(local, phone)
    assert [(c.rel, c.dest, c.why) for c in pl.copies] == [
        ("Aero/BP 1/b.mp3", "Aero/BP 1/b.mp3", "changed"),
        ("Aero/BP 1/c.mp3", "Aero/BP 1/c.mp3", "changed"),
        ("Aero/BP 2/e.mp3", "Aero/BP 2/e.mp3", "new"),
        ("Boxing/Boxing 2/d.mp3", "BOXING/Boxing 2/d.mp3", "new"),
    ]
    assert pl.same == 1 and pl.extra == ["BOXING/Boxing 1/z.mp3"] and pl.bytes == 33
    assert pl.digest() == T.plan(local, phone).digest() != T.plan(local, {}).digest()
    assert T.by_album(pl.copies) == [("Aero/BP 1", 2, 21), ("Aero/BP 2", 1, 7), ("Boxing/Boxing 2", 1, 5)]


def test_within_two_seconds_is_the_same_time():
    local = {"A/x.mp3": T.FileInfo(1, 101.9)}
    assert T.plan(local, {"A/x.mp3": T.FileInfo(1, 100.0)}).same == 1
    assert T.plan(local, {"A/x.mp3": T.FileInfo(1, 99.9)}).copies[0].why == "changed"


def test_sizes_and_counts_read_plainly():
    assert [T.size_text(n) for n in (0, 999, 412_400_000, 1_234_000_000)] == ["0 KB", "1 KB", "412 MB", "1.2 GB"]
    assert T.files_text(1) == "1 file" and T.files_text(3, "song") == "3 songs"


# ---- adb ----
DEVICES = """List of devices attached
0A1B2C3D          device usb:1-1 product:sunfish model:Pixel_4a device:sunfish transport_id:3
9XYZ              unauthorized usb:1-2 transport_id:4

"""


def test_parse_devices():
    got = A.parse_devices(DEVICES)
    assert got == [A.Device("0A1B2C3D", "device", "Pixel_4a"), A.Device("9XYZ", "unauthorized", "")]
    assert got[0].name == "Pixel 4a" and got[0].ready and got[1].name == "9XYZ" and not got[1].ready
    assert A.parse_devices("* daemon started successfully\nList of devices attached\n") == []


def test_parse_files_and_free():
    out = (
        "300 1000000 /sdcard/Music/Gym/Aero/Aero 139/01 First Light.mp3\n"
        "200 1000001 /sdcard/Music/Gym/Aero/Aero 139/10 I'm Here.mp3\n"
        "junk line\n"
        "5 7 /sdcard/Elsewhere/x.mp3\n"
    )
    assert A.parse_files(out, "/sdcard/Music/Gym") == {
        "Aero/Aero 139/01 First Light.mp3": T.FileInfo(300, 1_000_000.0),
        "Aero/Aero 139/10 I'm Here.mp3": T.FileInfo(200, 1_000_001.0),
    }
    df = (
        "Filesystem     1K-blocks     Used Available Use% Mounted on\n"
        "/dev/fuse      110000000 60000000  50000000  55% /storage/emulated\n"
    )
    assert A.parse_free(df) == 50_000_000 * 1024
    with pytest.raises(A.PhoneError):
        A.parse_free("df: /sdcard: No such file\n")


def test_find_adb(tmp_path, monkeypatch):
    name = A.exe_name()
    folder = tmp_path / "pt"
    _write(folder / name, 1)
    assert A.find_adb(str(folder)) == str(folder / name)
    assert A.find_adb(str(tmp_path)) is None  # a folder named is the only place looked
    assert A.find_adb(which=lambda n: "/usr/bin/adb", environ={}) == "/usr/bin/adb"
    links = tmp_path / "local" / "Microsoft/WinGet/Links"
    _write(links / name, 1)
    assert A.find_adb(which=lambda n: None, environ={"LOCALAPPDATA": str(tmp_path / "local")}) == str(links / name)
    studio = tmp_path / "s" / "Android/Sdk/platform-tools"
    _write(studio / name, 1)
    assert A.find_adb(which=lambda n: None, environ={"LOCALAPPDATA": str(tmp_path / "s")}) == str(studio / name)
    assert A.find_adb(which=lambda n: None, environ={}) is None


class Runner:
    """subprocess.run as adb would answer: records each command."""

    def __init__(self, out: bytes = b"", code: int = 0, err: bytes = b"", raises: Exception | None = None):
        self.calls: list[list[str]] = []
        self.out, self.code, self.err, self.raises = out, code, err, raises

    def __call__(self, args, **kw):
        self.calls.append(args)
        assert kw["capture_output"] and kw["stdin"] == subprocess.DEVNULL and kw["timeout"] > 0
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(args, self.code, self.out, self.err)


def test_adb_commands_quote_every_path():
    r = Runner(b"300 1 /sdcard/Music/Gym/Aero/a b.mp3\n")
    a = A.Adb("adb", run=r)
    assert a.files("S1", "/sdcard/Music/Gym", ["Aero", "Indoor Cycle"]) == {"Aero/a b.mp3": T.FileInfo(300, 1)}
    assert r.calls[-1] == [
        "adb",
        "-s",
        "S1",
        "shell",
        "find /sdcard/Music/Gym/Aero '/sdcard/Music/Gym/Indoor Cycle' -type f -exec stat -c '%s %Y %n' {} + "
        "2>/dev/null; true",
    ]
    a.move("S1", "/sdcard/M/.I'm.mp3.pomona-part", "/sdcard/M/I'm.mp3")
    assert r.calls[-1][-1] == "mv -f '/sdcard/M/.I'\"'\"'m.mp3.pomona-part' '/sdcard/M/I'\"'\"'m.mp3'"
    a.push("S1", Path("C:/Gym/I'm.mp3"), "/sdcard/M/I'm.mp3", 10)
    assert r.calls[-1] == ["adb", "-s", "S1", "push", str(Path("C:/Gym/I'm.mp3")), "/sdcard/M/I'm.mp3"]  # no shell
    assert a.files("S1", "/sdcard", []) == {} and len(r.calls) == 3


def test_adb_dirs_leave_out_android_and_errors_read_plainly():
    r = Runner(b"/sdcard\n/sdcard/Android\n/sdcard/Android/data\n/sdcard/Music\n/sdcard/Androids\n")
    assert A.Adb("adb", run=r).dirs("S1") == ["/sdcard", "/sdcard/Music", "/sdcard/Androids"]
    bad = A.Adb("adb", run=Runner(code=1, err=b"adb: error: device '0A1' not found\n"))
    with pytest.raises(A.PhoneError, match="device '0A1' not found"):
        bad.devices()
    with pytest.raises(A.PhoneError, match="longer than 20 s"):
        A.Adb("adb", run=Runner(raises=subprocess.TimeoutExpired("adb", 20))).devices()
    with pytest.raises(A.PhoneError, match="couldn't run adb"):
        A.Adb("adb", run=Runner(raises=FileNotFoundError("adb"))).devices()
    assert A.Adb("adb", run=Runner(b"123\n")).size("S", "/sdcard/x") == 123
    assert A.Adb("adb", run=Runner(b"")).size("S", "/sdcard/x") is None


def test_phone_path():
    assert A.phone_path("Music/Gym") == "/sdcard/Music/Gym"
    assert A.phone_path("/Music/Gym/", "Aero/a.mp3") == "/sdcard/Music/Gym/Aero/a.mp3"
    assert A.phone_path("") == "/sdcard" and A.phone_path("", "Boxing") == "/sdcard/Boxing"


# ---- settings ----
def test_settings_checks():
    assert O.check_folders(" Aero ,Boxing,, boxing, Stretch ") == "Aero, Boxing, Stretch"
    for bad in ("Body/Pump", "..", "a:b", 5):
        with pytest.raises(ValueError):
            O.check_folders(bad)
    assert O.check_phone_folder(" /Music/Gym/ ") == "Music/Gym" and O.check_phone_folder("") == ""
    for bad in ("Music/../x", "C:\\Music", "a//b", None):
        with pytest.raises(ValueError):
            O.check_phone_folder(bad)
    o = O.read({"source": "/x/Gym", "folders": FOLDERS, "phone_folder": "/Music/Gym", "adb_folder": ""})
    assert o.ready and o.folders == ("Aero", "Boxing", "Stretch") and o.phone_folder == "Music/Gym"
    assert not O.read({}).ready


# ---- a phone that is a folder ----
class FakeAdb(A.Adb):
    """adb with a phone (or two) whose storage is a folder: /sdcard/... is <base>/<serial>/sdcard/..."""

    def __init__(self, base: Path, devices: list[A.Device], free: int = 10**12):
        super().__init__("adb", run=Runner())
        self.base, self.devs, self.free_bytes = base, devices, free
        self.pushed: list[str] = []
        self.short: set[str] = set()  # names that arrive one byte short
        self.gone_after: int | None = None  # the phone goes away after this many pushes

    def _p(self, serial: str, path: str) -> Path:
        assert path.startswith("/sdcard")
        return self.base / serial / path.lstrip("/")

    def devices(self):
        return list(self.devs)

    def dirs(self, serial, base=T.STORAGE, depth=4):
        root = self._p(serial, base)
        out = [base] if root.is_dir() else []
        for d in sorted(root.rglob("*")):
            rel = d.relative_to(root)
            if d.is_dir() and len(rel.parts) <= depth and rel.parts[0] != "Android":
                out.append(f"{base}/{rel.as_posix()}")
        return out

    def files(self, serial, root, folders):
        out = {}
        for f in folders:
            top = self._p(serial, f"{root}/{f}")
            if not top.is_dir():
                continue
            for x in top.rglob("*"):
                if x.is_file():
                    st = x.stat()
                    out[x.relative_to(self._p(serial, root)).as_posix()] = T.FileInfo(st.st_size, int(st.st_mtime))
        return out

    def free(self, serial, path=T.STORAGE):
        return self.free_bytes

    def size(self, serial, path):
        f = self._p(serial, path)
        return f.stat().st_size if f.is_file() else None

    def mkdir(self, serial, path):
        self._p(serial, path).mkdir(parents=True, exist_ok=True)

    def push(self, serial, local, remote, size):
        if self.gone_after is not None and len(self.pushed) >= self.gone_after:
            self.devs = []
            raise A.PhoneError("device not found")
        dest = self._p(serial, remote)
        shutil.copy2(local, dest)
        if Path(local).name in self.short:
            dest.write_bytes(dest.read_bytes()[:-1])
        self.pushed.append(remote)

    def move(self, serial, src, dest):
        os.replace(self._p(serial, src), self._p(serial, dest))

    def remove(self, serial, path):
        f = self._p(serial, path)
        if f.exists():
            f.unlink()


PIXEL = A.Device("0A1", "device", "Pixel_4a")


class Ctx:
    """What a plugin job sees (runtime.JobContext), enough for copy.run."""

    def __init__(self, params, settings, state: Path):
        self.params, self.settings, self.lines = params, settings, []
        self.host = type("H", (), {"state_dir": state})()
        self.cancel_after: int | None = None

    def say(self, line):
        self.lines.append(line)

    def check(self):
        if self.cancel_after is not None:
            if self.cancel_after <= 0:
                raise Cancelled("cancelled")
            self.cancel_after -= 1


@pytest.fixture
def phone(tmp_path, gym):
    sd = tmp_path / "phones" / PIXEL.serial / "sdcard"
    _write(sd / "Music/Gym/Aero/Aero 139/01 First Light.mp3", 300, 2_000_000)  # copied by hand before
    _write(sd / "Music/Gym/BOXING/Boxing 57/01 Old.mp3", 7)  # only on the phone
    (sd / "Android/data/x/Aero").mkdir(parents=True)
    fake = FakeAdb(tmp_path / "phones", [PIXEL])
    settings = {"source": str(gym), "folders": FOLDERS, "phone_folder": "", "adb_folder": ""}
    return fake, sd, settings, tmp_path / "state"


def test_first_look_finds_the_folder_and_waits_for_go(phone):
    fake, _sd, settings, state = phone
    opts = O.read(settings)
    sv = L.survey(fake, PIXEL, opts, state)
    assert (sv.root, sv.first, sv.found) == ("Music/Gym", True, T.Root("Music/Gym", ("Aero", "Boxing")))
    prop = L.proposal(PIXEL, sv, opts)
    assert prop is not None and prop.owner_only and prop.kind == "copy"
    assert prop.title == "Copy 3 files (650 B) to Pixel 4a".replace("650 B", T.size_text(650))
    assert prop.params == {"serial": "0A1", "name": "Pixel 4a", "root": "Music/Gym", "confirm": True}
    assert prop.steps[0].action == "note" and "holds Aero, Boxing already" in prop.steps[0].text
    assert [s.text for s in prop.steps[1:]] == [
        f"Aero/Aero 139: 2 files, {T.size_text(250)}",
        f"Boxing/Boxing 58: 1 file, {T.size_text(400)}",
    ]
    assert prop.steps[1].dest == "Pixel 4a: /sdcard/Music/Gym/Aero/Aero 139"
    assert "1 file only on the phone" in prop.summary
    assert prop.key == L.proposal(PIXEL, L.survey(fake, PIXEL, opts, state), opts).key  # found again: the same plan


def test_go_copies_confirms_and_the_next_look_is_quiet(phone):
    fake, sd, settings, state = phone
    ctx = Ctx({"serial": "0A1", "name": "Pixel 4a", "root": "Music/Gym", "confirm": True}, settings, state)
    got = C.run(ctx, fake)
    assert got == {"phone": "Pixel 4a", "copied": 3, "bytes": 650, "same": 1}
    assert (sd / "Music/Gym/Aero/Aero 139/10 I'm Here.mp3").stat().st_size == 200
    assert (sd / "Music/Gym/BOXING/Boxing 58/01 Go.mp3").is_file()  # into the folder the phone has, as it spells it
    assert (sd / "Music/Gym/BOXING/Boxing 57/01 Old.mp3").is_file()  # never removed
    assert not list(sd.rglob("*.pomona-part"))
    assert all(".pomona-part" in p for p in fake.pushed)  # each went under its temporary name first
    ph = P.load(state)["0A1"]
    assert (ph.root, ph.confirmed, ph.copied, ph.name) == ("Music/Gym", True, 3, "Pixel 4a")
    assert ctx.lines[-1] == f"Done: 3 files, {T.size_text(650)}, on Pixel 4a."
    sv = L.survey(fake, PIXEL, O.read(settings), state)
    assert (sv.first, sv.plan.copies, L.proposal(PIXEL, sv, O.read(settings))) == (False, [], None)


def test_a_new_phone_with_none_of_the_folders_goes_to_the_default(phone, tmp_path):
    fake, _sd, settings, state = phone
    eight = A.Device("8P", "device", "Pixel_8")
    fake.devs = [eight]
    (tmp_path / "phones/8P/sdcard/Download").mkdir(parents=True)
    opts = O.read(settings)
    sv = L.survey(fake, eight, opts, state)
    prop = L.proposal(eight, sv, opts)
    assert sv.root == T.DEFAULT_ROOT and sv.found is None and prop is not None and prop.owner_only
    assert "No folder on Pixel 8 holds Aero, Boxing, Stretch yet: they go into Music/Gym" in prop.steps[0].text
    C.run(Ctx(prop.params, settings, state), fake)
    assert (tmp_path / "phones/8P/sdcard/Music/Gym/Boxing/Boxing 58/01 Go.mp3").is_file()


def test_folder_in_settings_wins_and_doesnt_ask(phone):
    fake, _sd, settings, state = phone
    opts = O.read(settings | {"phone_folder": "Gym"})
    sv = L.survey(fake, PIXEL, opts, state)
    assert (sv.root, sv.first) == ("Gym", False)
    prop = L.proposal(PIXEL, sv, opts)
    assert prop is not None and not prop.owner_only and prop.steps[0].action == "copy"


def test_up_to_date_but_unconfirmed_still_asks_once(phone):
    fake, _sd, settings, state = phone
    C.run(Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state), fake)  # copied, folder not confirmed
    sv = L.survey(fake, PIXEL, O.read(settings), state)
    prop = L.proposal(PIXEL, sv, O.read(settings))
    assert prop is not None and prop.title == "Use Music/Gym on Pixel 4a for phone sync" and prop.owner_only


def test_not_enough_room_stops_before_copying(phone):
    fake, _sd, settings, state = phone
    fake.free_bytes = C.ROOM + 100
    with pytest.raises(ValueError, match="free; this copy needs"):
        C.run(Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state), fake)
    assert fake.pushed == []


def test_a_file_that_arrives_short_is_removed_and_the_rest_go(phone):
    fake, sd, settings, state = phone
    fake.short = {"01 Go.mp3"}
    with pytest.raises(ValueError, match=r"copied 2 files; 1 file failed: Boxing/Boxing 58/01 Go\.mp3"):
        C.run(Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state), fake)
    assert not (sd / "Music/Gym/BOXING/Boxing 58/01 Go.mp3").exists() and not list(sd.rglob("*.pomona-part"))
    assert (sd / "Music/Gym/Aero/Aero 139/cover.jpg").is_file()


def test_a_phone_unplugged_mid_way_stops_the_copy(phone):
    fake, _sd, settings, state = phone
    fake.gone_after = 1
    with pytest.raises(ValueError, match="went away after 1 file"):
        C.run(Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state), fake)


def test_cancel_stops_between_files_and_a_phone_not_plugged_in_says_so(phone):
    fake, _sd, settings, state = phone
    ctx = Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state)
    ctx.cancel_after = 1
    with pytest.raises(Cancelled):
        C.run(ctx, fake)
    assert len(fake.pushed) == 1
    fake.devs = [A.Device("0A1", "unauthorized")]
    with pytest.raises(ValueError, match="not ready"):
        C.run(Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state), fake)
    fake.devs = []
    with pytest.raises(ValueError, match="isn't plugged in"):
        C.run(Ctx({"serial": "0A1", "root": "Music/Gym"}, settings, state), fake)


# ---- the plugin's look and its page ----
class Host:
    def __init__(self, settings, state):
        self.settings, self.state_dir, self.submitted, self.props = settings, state, [], []

    def submit(self, fn, key):
        self.submitted.append((key, fn))
        return True

    def proposals(self):
        return self.props


def test_watch_looks_at_a_phone_once_then_waits(phone, monkeypatch):
    fake, _sd, settings, state = phone
    monkeypatch.setattr(phone_sync, "adb_for", lambda opts: fake)
    plugin, host = phone_sync.PhoneSync(), Host(settings, state)
    assert plugin.watch(host) == [] and [k for k, _ in host.submitted] == ["look:0A1"]
    prop = host.submitted[0][1]()
    assert prop is not None and prop.owner_only
    plugin.watch(host)
    assert len(host.submitted) == 1  # nothing changed here, and it was looked at just now
    _write(Path(settings["source"]) / "Aero/Aero 139/cover.jpg", 9, 5)  # a file changed inside: the 10-minute look
    plugin.watch(host)
    assert len(host.submitted) == 1
    (Path(settings["source"]) / "Aero/Aero 140").mkdir()  # a new release: a look at once
    plugin.watch(host)
    assert len(host.submitted) == 2
    st = plugin.status(host)
    assert st.line.startswith("Keeps Aero, Boxing, Stretch on your phones")
    assert "Pixel 4a plugged in (its folder not confirmed yet): 3 files to copy" in st.doing
    assert st.needs == (f"Stretch isn't in {settings['source']}.",)
    host.props = [type("Prop", (), {"params": {"serial": "0A1"}, "state": "waiting"})()]
    assert host.submitted[0][1]() is None  # its plan waits already


def test_watch_says_what_is_missing(phone, monkeypatch):
    fake, _sd, settings, state = phone
    plugin = phone_sync.PhoneSync()
    host = Host({}, state)
    assert plugin.watch(host) == [] and plugin.status(host).needs[0].startswith("Set Copy from")
    monkeypatch.setattr(phone_sync, "adb_for", lambda opts: None)
    host.settings = settings
    plugin.watch(host)
    assert phone_sync.NO_ADB in plugin.status(host).needs
    monkeypatch.setattr(phone_sync, "adb_for", lambda opts: fake)
    fake.devs = [A.Device("9XYZ", "unauthorized")]
    plugin.watch(host)
    assert host.submitted == []
    assert any("9XYZ: unlock it and allow this computer" in n for n in plugin.status(host).needs)
