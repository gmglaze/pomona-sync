"""SimDevice: a simulated iPod touch, as Pomona sees one over USB. Its file system (the iTunes_Control tree) is held
in memory by sim.afc.Tree; its music database is sim.medialib; its sync service is sim.atc.FakeAtc. The three
connection points Pomona's Ipod uses (usbmux.list_devices, lockdown.create_using_usbmux, AfcService) are methods
here, so a test can plug the device in (sim.plug_in) and run the app's own jobs against it."""

import datetime
import posixpath
import random
import string
import tempfile
from pathlib import Path

from pomona.core.mp3info import analyse

from . import files, media
from .afc import FakeAfc, Tree
from .atc import STAGING, FakeAtc, artwork_path
from .medialib import DB, Database, OpError

ITUNES = "iTunes_Control/iTunes"
FOLDERS = (
    ITUNES,
    "iTunes_Control/Music",
    "iTunes_Control/Artwork",
    STAGING,
    "Airlock/Media",
    "iTunes_Control/iTunes/Artwork/Originals",
    *(f"iTunes_Control/Music/F{i:02d}" for i in range(50)),
)


class MuxDevice:
    """What usbmux.list_devices() returns for one device."""

    def __init__(self, serial: str, connection_type: str = "USB"):
        self.serial, self.connection_type, self.devid = serial, connection_type, 1


WIFI_DOMAIN = "com.apple.mobile.wireless_lockdown"


class FakeLockdown:
    """The lockdown client: the device's values, and the services Pomona starts (only com.apple.atc)."""

    def __init__(self, device):
        self.dev = device
        self.all_values = {
            "DeviceName": device.name,
            "ProductType": device.product_type,
            "ProductVersion": device.product_version,
            "BuildVersion": device.build_version,
            "DeviceClass": "iPod",
        }
        self.udid = self.identifier = device.serial
        self.closed = False
        self.paired = device.trusted  # pymobiledevice3's: False when no trust could start a session (autopair off)

    async def get_value(self, domain=None, key=None):
        if (domain, key) == (WIFI_DOMAIN, "EnableWifiConnections"):
            return self.dev.wifi_sync
        return self.all_values.get(key) if key else dict(self.all_values)

    async def set_value(self, value, domain=None, key=None):
        if (domain, key) != (WIFI_DOMAIN, "EnableWifiConnections"):
            raise ConnectionError(f"the simulated iPod keeps no value {domain}/{key}")
        self.dev.wifi_sync = bool(value)
        self.dev.wifi_listed_after = self.dev.wifi_delay  # it announces itself after a while
        return {}

    async def start_lockdown_service(self, name: str, *a, **k):
        if not self.dev.connected():
            raise ConnectionError("the simulated iPod was unplugged")
        if name != "com.apple.atc":
            raise ConnectionError(f"the simulated iPod has no service {name}")
        return FakeAtc(self.dev)

    async def close(self):
        self.closed = True


class SimDevice:
    """A simulated iPod. Build one with sim.build_device(); seed it with add_album(); read it back with tracks().

    Fault switches (see sim.atc): fail_at, anchor_on_ready, fill_staging_on_request, extra_requests, genius_bit,
    manifest_batch, unplug_after, ping. Records: sessions (one sim.atc.Session per sync), problems (operations or
    uploads the iPod couldn't use), ignored (operation keys it doesn't know), tree.log (every AFC call Pomona made)."""

    def __init__(
        self,
        scratch: Path,
        *,
        name="Simulated iPod",
        anchor=1401,
        itunes_anchor=None,
        seed=7,
        wal=True,
        compressed_cdb=True,
        artwork_next=20721,
        serial="SIMULATED-IPOD-0001",
    ):
        self.name, self.product_type, self.product_version = name, "iPod9,1", "15.8.3"
        self.build_version = "19H386"
        self.serial = serial
        self.capacity, self.used_space = 32 * 1024**3, 6 * 1024**3
        self.rng = random.Random(seed)
        self.tree = Tree()
        for f in FOLDERS:
            self.tree.makedirs(f)
        self.plugged, self.afc_opened, self.afc_closed = True, 0, 0
        self.trusted = True  # False: plugged in, its Trust prompt not answered (lockdown opens, but unpaired)
        self.others: list = []  # serials of other iPods plugged in beside this one: listed, never openable
        self.opened: list = []  # every serial Pomona asked lockdown to open, in order
        self.via: list = []  # and the connection type asked for each ("USB", "Network" or None)
        self.wifi_sync = False  # EnableWifiConnections, iTunes' "Sync with this iPod over Wi-Fi"
        self.on_wifi = True  # on the same network as the PC
        self.wifi_delay = 0  # listings after the setting is turned on before the iPod shows up over Wi-Fi
        self.wifi_listed_after = 0
        self.wifi_fails = None  # an exception opening it over Wi-Fi raises, if any
        self.short_reads = None  # bytes: no AFC read answers with more (an iPod over Wi-Fi may answer short)
        self.sessions, self.problems, self.ignored = [], [], []
        self.fail_at = self.anchor_on_ready = None
        self.fill_staging_on_request = self.genius_bit = False
        self.extra_requests, self.manifest_batch, self.ping, self.unplug_after = [], None, True, None
        self._catalog, self._user = self.rng.getrandbits(63) | 1, self.rng.getrandbits(63) | 2
        self.library_id = files.library_id(self._catalog, self._user)
        self.library_pid = self.rng.getrandbits(62)
        self.db_pid, self.container_pid = self.rng.getrandbits(62), self.rng.getrandbits(62)
        self.anchor, self._compressed, self._next_cover = str(anchor), compressed_cdb, 101
        self.db = Database(self.tree, Path(scratch) / "db", self.rng, wal=wal)
        self.db.create(self.db_pid, self.container_pid, anchor, revision=anchor)
        self.set_itunes_anchor(anchor if itunes_anchor is None else itunes_anchor)
        self.tree.write(f"{ITUNES}/iTunesPrefs", files.itunes_prefs(self._catalog, self._user))
        self.tree.write(f"{ITUNES}/iTunesPrefs.plist", files.itunes_prefs_plist())
        self.tree.write("iTunes_Control/Artwork/ArtworkDB", files.artwork_db(artwork_next))
        self.tree.log.clear()

    # ---- the device's own state ---------------------------------------------------------------------------------
    def set_itunes_anchor(self, value):
        """The anchor in iTunes' copy of the library (iTunesCDB dataset 11): Pomona refuses to write if it differs."""
        self.tree.write(
            f"{ITUNES}/iTunesCDB", files.itunes_cdb(int(value), self.library_pid, compressed=self._compressed)
        )

    def leave_in_staging(self, name="Sync_00000000.plist", data=b"left over from an interrupted sync"):
        self.tree.write(f"{STAGING}/{name}", data)

    @property
    def dirs(self):
        """This iPod's own folders in Pomona's data folder (devices/store.py)."""
        from pomona.devices import store

        return store.dirs(self.serial)

    def unplug(self):
        self.plugged = False

    def plug(self):
        self.plugged = True

    def play(self, sync_id, times: int = 1):
        """A song played on the iPod itself: its play count goes up and the database files change."""
        with self.db.edit() as e:
            e.play(e.item_pid(sync_id), times, when=700_000_000)

    # ---- seeding -------------------------------------------------------------------------------------------------
    def _permanent(self) -> str:
        while True:
            folder, name = self.rng.randrange(50), "".join(self.rng.choice(string.ascii_uppercase) for _ in range(4))
            p = f"iTunes_Control/Music/F{folder:02d}/{name}.mp3"
            if not self.tree.exists(p):
                return p

    def add_album(
        self,
        album="Album One",
        album_artist="Example Artist",
        tracks=("First Song", "Second Song"),
        genre="Pop",
        year=2024,
        cover=True,
        artist=None,
        folder=None,
        date_added=None,
    ) -> list:
        """Put an album on the iPod as if an earlier sync had sent it. tracks: titles, or dicts with any of title,
        artist, track, genre, year, cover (bytes, or None for none), content_rating, plays, bpm, sync_id (0: not
        synced by a computer), audio (the file's bytes). folder: take the songs (tags, cover and exact bytes) from a
        folder of MP3s instead (with cover=None: as if their covers never reached the iPod). Returns one dict per
        track: sync_id, item_pid, title, track, path, album_pid."""
        art = media.jpeg((600, 600), (40, 90, 200)) if cover is True else cover
        if folder is not None:
            specs = [_from_file(f) for f in sorted(Path(folder).glob("*.mp3"))]
            album, album_artist = specs[0]["album"], specs[0]["album_artist"]
            for s in specs:
                del s["album"], s["album_artist"]
                if cover is None:
                    s["cover"] = None
        else:
            specs = [dict(t) if isinstance(t, dict) else {"title": t} for t in tracks]
        when = date_added or datetime.datetime(2025, 3, 1, 12, 0, 0)
        out = []
        with self.db.edit() as e:
            album_pid, aa_pid = e.new_pid(), e.album_artist(None, album_artist)
            for i, s in enumerate(specs, 1):
                n = int(s.get("track") or i)
                t_artist, t_genre, t_year = (
                    s.get("artist") or artist or album_artist,
                    s.get("genre", genre),
                    s.get("year", year),
                )
                t_cover = s.get("cover", art)
                audio = s.get("audio") or media.song_bytes(
                    title=s["title"],
                    artist=t_artist,
                    album=album,
                    album_artist=album_artist,
                    track=n,
                    genre=t_genre,
                    year=t_year,
                    cover=t_cover,
                )
                info = _analyse(audio)
                sync_id = s["sync_id"] if s.get("sync_id") is not None else e.new_pid()
                op = {
                    "pid": sync_id or e.new_pid(),
                    "item": {
                        "album_pid": album_pid,
                        "artist_pid": aa_pid,
                        "title": s["title"],
                        "artist": t_artist,
                        "album": album,
                        "album_artist": album_artist,
                        "genre": t_genre,
                        "track_number": n,
                        "track_count": len(specs),
                        "total_time_ms": info["total_time_ms"],
                        "year": t_year,
                        "bpm": s.get("bpm"),
                        "content_rating": s.get("content_rating", 0),
                        "date_added": when + datetime.timedelta(minutes=i),
                        "date_modified": when,
                    },
                    "avformat_info": {
                        "audio_format": info["audio_format"],
                        "bit_rate": info["bit_rate"],
                        "sample_rate": info["sample_rate"],
                        "duration": info["samples"],
                    },
                }
                e.insert_track(op)
                pid = e.item_pid(op["pid"])
                path = self._permanent()
                self.tree.write(path, audio)
                e.set_audio(pid, path, len(audio))
                if t_cover:
                    e.set_cover_id(pid, self._next_cover)
                    self._next_cover += 1
                    rel = e.set_cover_image(pid, t_cover)
                    self._store_cover(rel, t_cover)
                if s.get("plays"):
                    e.play(pid, int(s["plays"]), when=mac(when) + 86400)
                if not sync_id:
                    e.c.execute("update item_store set sync_id=0 where item_pid=?", (pid,))
                out.append(
                    {
                        "sync_id": sync_id,
                        "item_pid": pid,
                        "title": s["title"],
                        "track": n,
                        "path": path,
                        "album_pid": album_pid,
                    }
                )
        self.problems += e.problems
        self.ignored += e.ignored
        return out

    def _store_cover(self, rel, data):
        p = artwork_path(rel)
        self.tree.makedirs(posixpath.dirname(p))
        self.tree.write(p, data)

    # ---- what the sync service does with what it is sent ----------------------------------------------------------
    def apply(self, ops: list) -> list:
        """Apply one session's operations; returns the asset requests [(sync_id, AssetParts)]."""
        if not ops or ops[0].get("operation") != "update_db_info":
            raise OpError("the operations must start with update_db_info")
        requests, gone = [], []
        with self.db.edit() as e:
            try:
                for op in ops:
                    kind = op.get("operation")
                    if kind == "update_db_info":
                        e.update_db_info(op)
                    elif kind == "insert_track":
                        requests.append((int(op["pid"]), e.insert_track(op)))
                    elif kind == "update_track":
                        parts = e.update_track(op)
                        if parts:
                            requests.append((int(op["pid"]), parts))
                    elif kind == "delete_track":
                        path = e.delete_track(op)
                        if path:
                            gone.append(path)
                    else:
                        raise OpError(f"unknown operation {kind!r}")
            finally:
                self.problems += e.problems
                self.ignored += e.ignored
        for p in gone:
            if self.tree.exists(p):
                self.tree.remove(p)
        return requests

    def filed_audio(self, sync_id, path, size):
        with self.db.edit() as e:
            pid = e.item_pid(sync_id)
            if pid is None:
                self.problems.append(f"audio arrived for {sync_id}, which is not in the database")
            else:
                e.set_audio(pid, path, size)

    def filed_cover(self, sync_id, data):
        with self.db.edit() as e:
            pid = e.item_pid(sync_id)
            rel = e.set_cover_image(pid, data) if pid is not None else None
            self.problems += e.problems
        if rel:
            self._store_cover(rel, data)

    def finish(self, anchor, revision):
        with self.db.edit() as e:
            e.set_props(anchor, revision)
        self.anchor = str(anchor)

    # ---- reading it back ------------------------------------------------------------------------------------------
    def query(self, sql: str, *args) -> list:
        with self.db.read() as c:
            return c.execute(sql, args).fetchall()

    def tracks(self, album: str | None = None) -> list:
        """Every track in the database (or one album's), as dicts, in album and track order."""
        keys = (
            "sync_id",
            "item_pid",
            "title",
            "artist",
            "album",
            "album_pid",
            "album_artist",
            "genre",
            "year",
            "track",
            "content_rating",
            "total_time_ms",
            "file_size",
            "path",
            "plays",
            "date_added",
            "cover_id",
            "art",
            "media_type",
            "bpm",
        )
        rows = self.query(
            """
            select s.sync_id, i.item_pid, e.title, ia.item_artist, a.album, i.album_pid, aa.album_artist, g.genre,
                   e.year, i.track_number, e.content_rating, e.total_time_ms, e.file_size,
                   b.path || '/' || e.location, st.play_count_user, i.date_added,
                   (select t.artwork_token from artwork_token t where t.entity_pid=i.item_pid and t.entity_type=0),
                   (select bt.available_artwork_token from best_artwork_token bt
                      where bt.entity_pid=i.item_pid and bt.entity_type=0
                      and bt.available_artwork_token != ''), i.media_type, e.bpm
            from item i join item_extra e using(item_pid) join item_store s using(item_pid)
            left join album a on a.album_pid=i.album_pid
            left join album_artist aa on aa.album_artist_pid=i.album_artist_pid
            left join item_artist ia on ia.item_artist_pid=i.item_artist_pid
            left join genre g on g.genre_id=i.genre_id left join item_stats st using(item_pid)
            left join base_location b on b.base_location_id=i.base_location_id
            where ? is null or a.album = ? order by a.album, i.track_number""",
            album,
            album,
        )
        out = []
        for r in rows:
            t = dict(zip(keys, r, strict=True))
            t["date_added"] = datetime.datetime(2001, 1, 1) + datetime.timedelta(seconds=t["date_added"] or 0)
            t["has_file"] = bool(t["path"]) and self.tree.exists(t["path"])
            out.append(t)
        return out

    def track(self, sync_id) -> dict:
        return next((t for t in self.tracks() if t["sync_id"] == int(sync_id)), None)

    def cover(self, sync_id):
        """The cover image the iPod shows for a track (bytes), or None."""
        r = self.query(
            """select a.relative_path from item_store s
                          join best_artwork_token bt on bt.entity_pid=s.item_pid and bt.entity_type=0
                          join artwork a on a.artwork_token=bt.available_artwork_token
                          where s.sync_id=? and s.sync_id != 0""",
            int(sync_id),
        )
        return self.tree.files.get(artwork_path(r[0][0])) if r else None

    def db_anchor(self) -> str:
        return dict(self.query("select key, value from _MLDatabaseProperties"))["MLSyncClientSyncAnchor"]

    def staging(self) -> list:
        return self.tree.listdir(STAGING)

    def airlock(self) -> list:
        return sorted(p for p in self.tree.files if p.startswith("Airlock/"))

    def database_files(self) -> dict:
        return {n: self.tree.files.get(DB + n, b"") for n in ("", "-wal", "-shm")}

    # ---- the connection points Pomona uses ------------------------------------------------------------------------
    def _listed_on_wifi(self) -> bool:
        return self.wifi_sync and self.on_wifi and self.wifi_listed_after <= 0

    def connected(self) -> bool:
        """Reachable at all: by the cable, or over Wi-Fi (a session's services fail once neither holds)."""
        return self.plugged or self._listed_on_wifi()

    async def list_devices(self, *a, **k) -> list:
        found = ([MuxDevice(self.serial)] if self.plugged else []) + [MuxDevice(s) for s in self.others]
        if self._listed_on_wifi():
            found.append(MuxDevice(self.serial, "Network"))
        elif self.wifi_sync:
            self.wifi_listed_after -= 1
        return found

    async def create_using_usbmux(self, serial=None, *a, connection_type=None, **k) -> FakeLockdown:
        self.opened.append(serial)
        self.via.append(connection_type)
        if serial and serial != self.serial:
            raise ConnectionError(f"no device {serial}")
        if connection_type == "Network":
            if not self._listed_on_wifi():
                raise ConnectionError(f"no device {serial} on the network")
            if self.wifi_fails:
                raise self.wifi_fails
        elif not self.plugged:
            raise ConnectionError(f"no device {serial} on USB")
        return FakeLockdown(self)

    def afc_service(self, lockdown=None, *a, **k) -> FakeAfc:
        return FakeAfc(self)

    def patches(self) -> list:
        """(module, attribute, stand-in) for each connection point."""
        from pymobiledevice3 import lockdown, usbmux
        from pymobiledevice3.services import afc

        return [
            (usbmux, "list_devices", self.list_devices),
            (lockdown, "create_using_usbmux", self.create_using_usbmux),
            (afc, "AfcService", self.afc_service),
        ]


def mac(when: datetime.datetime) -> int:
    return int((when - datetime.datetime(2001, 1, 1)).total_seconds())


def _analyse(audio: bytes) -> dict:
    with tempfile.TemporaryDirectory(prefix="pomona_sim_") as d:
        p = Path(d) / "a.mp3"
        p.write_bytes(audio)
        return analyse(p)


def _from_file(f: Path) -> dict:
    from mutagen.id3 import ID3

    t = ID3(str(f))

    def txt(k):
        return str(t[k].text[0]).strip() if k in t and t[k].text and str(t[k].text[0]).strip() else None

    pics = t.getall("APIC")
    trk, year = txt("TRCK") or "", txt("TYER") or txt("TDRC") or ""
    return {
        "title": txt("TIT2"),
        "artist": txt("TPE1"),
        "album": txt("TALB"),
        "album_artist": txt("TPE2"),
        "genre": txt("TCON"),
        "year": int(year[:4]) if year[:4].isdigit() else None,
        "track": int(trk.split("/")[0]) if trk.split("/")[0].isdigit() else None,
        "cover": pics[0].data if pics else None,
        "audio": f.read_bytes(),
    }
