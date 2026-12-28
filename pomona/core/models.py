"""The shapes of the data that crosses modules, in one place.

The data shapes are TypedDicts: the code still builds and reads plain dicts (so nothing changes at run time, and the
JSON that goes to the window, the reports and the inbox is exactly what it was); the types only tell mypy, and the
reader, which keys a dict has and what they hold. A key marked NotRequired is one that only some producers add, as its
comment says. The device connection (pymobiledevice3's objects, or the simulator's) is described as Protocols, at the
end.

Where a value really is untyped (a JSON document parsed from Apple, lrclib or a file the user can edit, a plist from
the iPod), it is JSONObject or Plist, said once here, and read with .get() where it is used.
"""

import datetime
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, NamedTuple, NotRequired, Protocol, TypedDict

from .albumpolicy import AlbumPolicy

# A parsed JSON object from outside Pomona (Apple's iTunes Search API, lrclib.net, a rules or settings file): its
# shape is someone else's, so its values stay untyped here, at the boundary.
JSONObject = dict[str, Any]

# A message the iPod sends in a sync session (a binary plist, as plistlib reads it): Apple's keys and values.
Plist = dict[str, Any]

# What a job or a step says as it goes: print on the command line, Job.say in the app.
Log = Callable[[str], object]


# ---- audio and tags ------------------------------------------------------------------------------------------------
class Mp3Info(TypedDict):
    """What mp3info.analyse reads from an MP3's frames: what an insert_track needs to describe the audio."""

    audio_format: int  # 301 MPEG-1, 302 MPEG-2, 303 MPEG-2.5 (Layer III)
    sample_rate: int
    channels: int
    frames: int
    samples: int
    total_time_ms: int
    bit_rate: int
    vbr_header: bool
    skipped_bytes: int


class FolderTrack(Mp3Info):
    """One MP3 of an album folder, as plan.read_album_folder reads it: its tags, then its audio (Mp3Info).
    plan.plan_inserts takes these (the replace job sends one); SendTrack adds what the send and preview jobs need."""

    path: str
    title: str | None
    artist: str | None
    album: str | None
    album_artist: str | None
    genre: str | None
    year: int | None
    track: int | None
    sort_title: str | None
    sort_artist: str | None
    sort_album: str | None
    sort_album_artist: str | None
    bpm: int | None
    content_rating: int  # 1 explicit, 2 clean, 0 none (plan.content_rating)


class SendTrack(FolderTrack):
    """A cleaned copy made ready to import (jobs.album.check): a folder track, and whether it carries a cover.
    syncplan.plan_album plans these against the iPod's rows."""

    has_cover: bool


class CoverInfo(TypedDict):
    """What cover.normalise says about the cover it returns."""

    source_format: str | None
    source_size: tuple[int, int]
    size: tuple[int, int]
    bytes: int
    unchanged: NotRequired[bool]  # passed through as it was
    source_bytes: NotRequired[int]  # re-encoded: the size it had


class TagPlan(TypedDict):
    """The album-level values tagclean.plan_album decides from the folder's tags, before any copy is cleaned."""

    files: list[Path]  # the folder's MP3s, sorted
    album: str | None
    album_artist: str | None
    genre: str | None
    genre_fill: str | None  # the genre a track without one gets
    mixed_genres: bool
    genres: dict[str, int]  # genre -> how many tracks have it
    year: str | None
    issues: list[str]  # why the cleaner refuses the album (empty: it doesn't)
    keep_sort_album: str | None
    keep_sort_aa: str | None
    width: int  # digits in a track number
    filled: list[str]  # what no song had and the album was given: album, album artist, track numbers (as said)
    conformed: list[str]  # what the songs disagreed on and the album was given: the lead album artist (as said)
    numbers: dict[str, int]  # file name -> track number, when no song had one (by file name); else empty
    named_from_folder: bool  # the album's name is its folder's: no song had one


class BpmDetect(TypedDict):
    """Where to look for a missing BPM (core/tempo.py): the tempo range, and the tempo expected (or None), for the
    album or, in hints, for a track number (an album policy's bpm_hints: a track's own wins, albumpolicy.track_hint)."""

    lo: float
    hi: float
    hint: float | None
    hints: dict[int, float]


class CleanOptions(TypedDict, total=False):
    """The options tagclean.clean_album (and plan_album) take: albumcheck.decide's answer, which the replace job
    adds album, album artist and slot to. Every key is optional: a missing one takes the cleaner's default."""

    album: str | None
    album_artist: str | None
    genre: str
    track_override: int
    feat_in_title: bool
    feat_separators: list[str]
    guest_out_of_artist: bool
    titles: dict[int | str, str]  # track number -> Apple's official title (a string key: read back from JSON)
    explicit: list[int]  # track numbers that get EXPLICIT
    rename_marked: bool
    cover_jpeg: bytes
    keep_optional: list[str]
    share_cover: bool
    # an album policy's (core/albumpolicy.py): absent for Pomona's general rules
    keep_titles: bool
    keep_track_numbers: bool
    keep_frames: list[str]
    marker_style: str  # "word" (" EXPLICIT") or "bracket" (" (Explicit)")
    detect_bpm: BpmDetect  # a missing BPM is detected (jobs/album.py fills bpm before the cleaner runs)
    bpm: dict[str, int]  # source file name -> the BPM detected for it, set only where the file has none
    source_folder: str  # the album's own folder, when the songs read are a selection's staged copies
    discs: dict[str, int]  # staged file name -> its disc, for an album in disc folders (jobs/album.selection)


class CleanedFile(TypedDict):
    """One file of a tagclean.clean_album report: its name before and after, the changes made, and its frames."""

    file: str
    out_file: str
    changes: list[str]
    before: dict[str, str]
    after: dict[str, str]
    audio_identical: bool


class CleanReport(TypedDict):
    """What tagclean.clean_album did to an album: kept in the send, replace, preview and audit results."""

    album: str
    album_artist: str
    genre: str | None
    year: str
    tracks: list[CleanedFile]


# ---- the iPod's database -------------------------------------------------------------------------------------------
class IpodDb(TypedDict):
    """plan.read_db: what a session needs from the iPod's database (ids in use, the anchor, the albums)."""

    anchor: str
    revision: object
    db_pid: int
    primary_container_pid: int
    taken: set[int]  # every id in use; new ones are drawn outside it
    locations: set[str]  # every file path in use, lower case
    albums: list[tuple[int, str, str | None, int, int]]  # album pid, name, album artist, sync id, tracks
    album_artists: list[tuple[int, str, int]]  # pid, name, sync id
    items: int
    art_tokens: set[int]


class IpodRow(TypedDict):
    """One song on the iPod, as plan.find_items reads it. Columns from a left join (artist, album artist, path, the
    plays, the cover) can be None. syncplan.ipod_album adds the audio format and the tags it compares."""

    item_pid: int
    sync_id: int  # the computer's id for the song; 0 for a song this computer didn't sync
    title: str
    artist: str | None
    album: str
    album_pid: int
    album_artist: str | None
    track: int
    total_time_ms: float
    file_size: int
    path: str | None
    date_added: int  # seconds since 1 Jan 2001
    track_count: int
    play_count_user: int | None
    play_count_recent: int | None
    skip_count_user: int | None
    skip_count_recent: int | None
    has_been_played: int | None
    art_token: str | None
    bit_rate: NotRequired[int | None]  # syncplan.ipod_album
    sample_rate: NotRequired[float | None]
    genre: NotRequired[str | None]
    year: NotRequired[int | None]
    bpm: NotRequired[int | None]
    content_rating: NotRequired[int]


class PlayStats(TypedDict):
    """A song's plays and skips, as a replacement carries them over (jobs.album.carry)."""

    play_count_user: int
    play_count_recent: int
    skip_count_user: int
    skip_count_recent: int
    has_been_played: bool


class Carry(TypedDict, total=False):
    """What an iPod song passes on to the one replacing it (jobs.album.carry; plan.plan_inserts takes either key)."""

    date_added: datetime.datetime | None
    stats: PlayStats


class CdbInfo(TypedDict):
    """atcsync.itunescdb_info: the library id and the anchors iTunes' own copy on the iPod expects."""

    library_pid: int
    minor: int
    anchors: dict[str, int]  # dataclass ("Media", ...) -> anchor


class Operation(TypedDict):
    """One operation of a sync session's operation file (a plist dict; the keys are Apple's). The first operation of
    every session is update_db_info; then insert_track, update_track and delete_track, each for one track pid."""

    operation: str
    pid: int
    item: NotRequired[dict[str, object]]  # insert and update: the track's fields
    db_info: NotRequired[dict[str, object]]  # update_db_info
    avformat_info: NotRequired[dict[str, object]]  # insert: the audio
    location: NotRequired[dict[str, object]]
    item_stats: NotRequired[dict[str, object]]  # insert: plays and skips


class Asset(TypedDict):
    """A file a session may send for one track: its audio (local path, path on the iPod) and its cover, either one
    None when not sent. data: the audio's bytes when the job already has them in memory (the local file is then not
    read again); without it the upload streams the local file."""

    audio: tuple[str, str] | None
    art: bytes | None
    data: NotRequired[bytes]


class SyncSummary(TypedDict):
    """What one sync session sent and refused (AtcSession.run); kept in the job's result as "session"."""

    uploaded: list[dict[str, object]]
    art: list[dict[str, object]]
    refused: list[dict[str, object]]
    manifest: list[dict[str, object]] | None


# ---- the plan that makes an album on the iPod match a folder ------------------------------------------------------
ActionKind = Literal["add", "replace", "update", "same", "remove", "keep"]


class PlanAction(TypedDict):
    """One step of syncplan.plan_album: what happens to one folder track (add, replace, update, same) or to one iPod
    track the folder doesn't have (remove, keep). The window, the preview and the send job read these."""

    action: ActionKind
    n: int | None  # track number
    title: str | None
    path: NotRequired[str]  # the folder track (not for remove and keep)
    ipod_id: NotRequired[int]  # the iPod track's sync id (not for add)
    ipod_title: NotRequired[str]
    plays: NotRequired[int]
    fields: NotRequired[dict[str, object]]  # update and same: field -> its new value ("cover": True)
    reasons: list[str]


class RenamedFrom(TypedDict):
    """syncplan.renamed_album (or former_album): the name an album folder's album has on the iPod, from before it was
    renamed. former: found by one of the album policy's former names, not by its songs."""

    album: str
    album_artist: str | None
    former: NotRequired[bool]


class AlbumPlan(TypedDict):
    """syncplan.plan_album: the plan for one album folder against the iPod's copy of the album."""

    mode: Literal["new", "update"]
    album_id: int | None  # the iPod's album, when it is one album
    split_on_ipod: NotRequired[bool]
    actions: list[PlanAction]
    counts: dict[str, int]  # action -> how many
    ipod_tracks: NotRequired[int]
    partial: NotRequired[int]  # a selection: how many songs it has (jobs.album.plan_against)
    renamed_from: NotRequired[RenamedFrom]  # the album is on the iPod under this older name (syncplan.renamed_album)


class Concern(TypedDict):
    """Something about an import that needs the owner before it is sent (jobs.concerns): what kind of thing it is,
    a short reason the window shows, and the song it is about, if it is about one."""

    code: str  # failed, not_ready, explicit, lyrics, flag, split, duplicate_numbers, check
    reason: str
    song: NotRequired[int]  # its track number
    ask: NotRequired[str]  # what the owner can give to settle it ("genre"): the window offers it


# ---- Apple's catalogue -----------------------------------------------------------------------------------------------
class CatalogQuery(TypedDict):
    """A numbered local track, as the catalogue matches it to Apple's songs (by title, length and number)."""

    n: int
    title: str
    artist: str | None
    duration: float  # seconds


class CatalogHints(TypedDict, total=False):
    """What else says who made an album, for lookup_album's last routes (14 Dec 2026): the performers its folder's name
    or its songs' tags give (a conductor, a soloist, an orchestra), as names."""

    performers: list[str]


class LocalTrack(TypedDict):
    """One MP3 of a folder, as albumcheck.local_tracks reads it for the checks."""

    file: str  # its name, or its path from the album folder for a song in a disc folder ("CD2/01 Song.mp3")
    disc: NotRequired[int]  # the disc it is on (0: the album isn't in disc folders; 14 Dec 2026)
    tag_disc: NotRequired[int]  # the disc its tag says (TPOS; 0: none), for numbering songs straight through
    album_artist: NotRequired[str]  # its album artist tag (TPE2)
    composer: NotRequired[str]  # its composer tag (TCOM)
    conductor: NotRequired[str]  # its conductor tag (TPE3)
    n: int | None  # its track number; None when it has none (the cleaner then refuses the folder)
    title: str
    artist: str
    duration: float
    has_cover: bool
    advisory: NotRequired[int | None]  # ITUNESADVISORY: 1 explicit, 2 clean


class CatalogCollection(TypedDict):
    """The Apple album catalog.lookup_album matched."""

    id: int
    name: str | None
    artist: str | None
    genre: str | None
    year: str | None
    explicitness: str | None
    songs: int
    url: str | None
    artwork600: str | None


class CatalogEditions(TypedDict):
    """Which editions Apple sells of the matched album."""

    explicit: bool
    clean: bool


class CatalogTrack(TypedDict):
    """Apple's song for one local track: its official title in the house style and its explicit flag. An album
    lookup adds Apple's number and length; a track-by-track lookup adds the song's genre, album and cover; an
    album's tracks looked up one by one (lookup_album_tracks) add both_editions, the song's album and length."""

    apple_title: str | None
    title: str
    explicit: str | None  # Apple's trackExplicitness
    explicit_original: bool
    apple_number: NotRequired[int | None]  # lookup_album
    duration: NotRequired[float]
    both_editions: NotRequired[bool]  # lookup_tracks
    genre: NotRequired[str | None]
    album: NotRequired[str | None]
    artwork600: NotRequired[str | None]


class CatalogResult(TypedDict):
    """catalog.lookup_album, lookup_tracks and lookup_album_tracks: ok False with a reason when nothing usable was
    found (or the network failed); with ok True, the matched tracks by local track number. An album lookup adds
    collection, editions, missing and found_by; a track-by-track one has mode "tracks" (a download batch) or
    "album_tracks" (an album the album lookup didn't find), and its tracks and unmatched even when not ok.
    albumcheck adds album_reason to an "album_tracks" answer: why the album lookup didn't find the album."""

    ok: bool
    reason: str | None
    mode: NotRequired[Literal["tracks", "album_tracks"]]
    found_by: NotRequired[
        str
    ]  # how found: "album search", "song search", "artist search", "joint artists", "name search" or "album id"
    album_reason: NotRequired[str | None]
    collection: NotRequired[CatalogCollection]
    editions: NotRequired[CatalogEditions]
    tracks: NotRequired[dict[int, CatalogTrack]]
    unmatched: NotRequired[list[int]]
    missing: NotRequired[list[str]]  # Apple's songs not in the folder ("05. Title")


class CatalogSong(TypedDict):
    """The original of one song in Apple's catalogue (catalog.lookup_song, for the explicit pipeline's S1)."""

    track_id: int | None
    collection_id: int | None
    title: str | None  # in the house style
    artist: str | None
    album: str | None
    explicitness: str | None  # Apple's trackExplicitness: explicit, cleaned or notExplicit
    clean_edition: bool  # Apple sells a cleaned edition of it too
    duration: float | None
    artwork600: str | None


class CatalogSongResult(TypedDict):
    """catalog.lookup_song: ok False with a reason when no song matched (or the network failed)."""

    ok: bool
    reason: str | None
    song: NotRequired[CatalogSong]


# ---- the lyrics screen ---------------------------------------------------------------------------------------------
class LyricsCounts(TypedDict):
    """lyricscheck.scan: counts of strong and mild words, their labels, and the language the lyrics are in (its code,
    None when unsure). Never the words or the lyrics."""

    strong: int
    mild: int
    labels: list[str]
    lang: NotRequired[str | None]


class LyricsMatch(TypedDict):
    """Which published lyrics were counted."""

    id: int | None
    track: str | None
    album: str | None
    duration: float | None


class LyricsResult(LyricsCounts):
    """lyricscheck.check: whether published lyrics were found, and their counts (never the lyrics themselves).
    error: the lookup failed (not cached, so it is tried again next time)."""

    found: bool
    instrumental: bool
    match: LyricsMatch | None
    error: NotRequired[str]
    v: NotRequired[int]  # lyricscheck.RESULT_VERSION of the counts; an entry without it is looked up again


class LyricLines(TypedDict):
    """lyricscheck.lines: the published lyrics' lines, for the explicit pipeline to count and align in memory. Never
    cached, stored, shown or logged. error: the lookup failed."""

    found: bool
    instrumental: bool
    lines: list[str]
    error: NotRequired[str]


# The genre an artist usually has in the iPod's library, for a folder without one: (that genre or None, the top
# (genre, songs) rows it was read from). jobs.host.library_genre answers it from a backup of the iPod's database.
GenreLookup = Callable[[str], tuple[str | None, list[tuple[str, int]]]]


class AlbumChecks(TypedDict):
    """albumcheck.decide's findings for the report and the window: the catalogue's answer, its official titles and
    the tracks marked explicit, the tracks flagged to check, notes, and what each album check contributor kept."""

    catalog: CatalogResult | None
    titles: dict[int | str, str]
    explicit: list[int]
    flags: list[str]  # each "NN Title: why", a contributor's (concerns.py reads them by their wording)
    notes: list[str]
    extra: dict[str, dict[str, object]]  # a contributor's name -> what it keeps in the report (explicit: lyrics)
    policy: NotRequired[str]  # the album policy's owner (a plugin's id), when it isn't Pomona's general rules
    former_names: NotRequired[list[str]]  # the policy's older names of the album (albumpolicy.former_names)
    match: NotRequired[dict[str, Any]]  # who matched the album when a plugin was asked (albummatch.note)
    cover_jpeg: NotRequired[bytes]  # Apple's cover for a folder without one (not in the returned summary)


class AlbumData(TypedDict):
    """What an album check contributor (a plugin's album_checks, pomona/plugins) is told about an album, once the
    catalogue has answered and before the genre is chosen. Plain data: the contributor changes none of it, and
    answers with AlbumFindings."""

    folder: Path
    album_artist: str
    tracks: list[LocalTrack]  # as read for the checks
    policy: AlbumPolicy  # the album's policy (lyrics: whether a lyrics screen may run)
    catalog: CatalogResult | None  # Apple's answer, None when it wasn't asked
    per_track: bool  # looked up track by track (a download batch, or a folder without one album name)
    titles: dict[int | str, str]  # the official titles chosen so far
    explicit: list[int]  # the tracks given the explicit marker so far
    flags: list[str]  # the flags raised so far
    rules: JSONObject  # the rules file
    cache_dir: Path
    log: Log


class AlbumFindings(TypedDict, total=False):
    """An album check contributor's answer: tracks to give the album's explicit marker, flags ("NN Title: why", in
    the order raised), notes for the review, and what it keeps in the report under its name."""

    mark: list[int]
    flags: list[str]
    notes: list[str]
    extra: dict[str, object]


AlbumContributor = Callable[[AlbumData], "AlbumFindings | None"]


class Contributor(NamedTuple):
    """An album check contributor as albumcheck.decide takes it: its id (its findings' extra is kept under it in the
    report), its name (in a note when it fails) and the check itself."""

    id: str
    name: str
    check: AlbumContributor


# ---- tag write-back and restore ------------------------------------------------------------------------------------
class WriteBackResult(TypedDict):
    """One source file in tagwriteback.write_back's answer: whether it changed, and how."""

    file: str
    changed: bool
    renamed_to: NotRequired[str | None]
    verified: NotRequired[bool]
    error: NotRequired[str]


class ManifestEntry(TypedDict):
    """One file in a job's tag backup manifest.json (contract C3)."""

    source: str
    renamed_to: str | None
    tagbak: str  # the backup file, relative to the job's backup folder
    sha256_before: str
    sha256_after: str | None  # None: a backup written by 1.0.0 or earlier, whose file can't be checked
    time: NotRequired[str]


class TagBackupEntry(ManifestEntry):
    """One file of a tag backup, as a restore reads it: a manifest entry with its job and folder, or one made up
    from a backup written by 1.0.0 or earlier (no manifest, no time)."""

    job: str
    _dir: str  # the folder its tagbak is in


class RestoreResult(TypedDict):
    """What tagwriteback.restore_entries did, or would do, with one file."""

    file: str
    restore_to: str
    action: NotRequired[Literal["skip", "restore", "would restore"]]
    why: NotRequired[str]


# ---- jobs ----------------------------------------------------------------------------------------------------------
class JobProgress(TypedDict):
    """How far along a running job is, as the window shows it (Job.progress_view)."""

    pct: int  # 0 to 100
    left_s: int | None  # seconds left at the pace so far; None until it is far enough along to say
    item: NotRequired[str]  # the item it works on now (a scan's song, by its file name)
    item_pct: NotRequired[int]  # how far through that item, 0 to 100


class JobView(TypedDict):
    """A job as the window, the inbox and its report on disk see it (Job.view); full=True adds result and params."""

    id: int
    kind: str
    title: str
    state: str  # queued, waiting, running, done, failed, cancelled
    verdict: str | None  # PASS, CHECK, READY, or REVIEW (an import stopped before sending: it needs the owner)
    error: str | None
    created: float
    started: float | None
    finished: float | None
    tracks: int
    log: list[str]
    ipod: NotRequired[str]  # a device job's iPod (its UDID; "" until the job knows which)
    ipod_name: NotRequired[str]
    result: NotRequired[dict[str, object] | None]  # the kind's own result ({"trace": ...} for a crash)
    params: NotRequired[JSONObject]  # as the window, the command line or the inbox sent them
    progress: NotRequired[JobProgress]  # a running job that says how far along it is
    folder: NotRequired[str]  # the album folder a job works on, when its params name one


# ---- the library snapshot the window shows -------------------------------------------------------------------------
class LibraryStats(TypedDict):
    """The counts at the top of the library snapshot (also a refresh job's result)."""

    songs: int
    albums: int
    empty_album_records: int
    explicit: int
    flag_needed: int
    duplicate_copies: int
    missing_art: int
    bytes: int


class LibrarySnapshot(TypedDict, total=False):
    """library.build_snapshot: the iPod's library as the window shows it, saved as snapshot/library.json. Songs and
    albums are the rows the window's tables read (ids as strings: JavaScript can't hold a 64-bit number). Every key
    is optional to the reader: the file read back may have been written by an older version, so it is read with
    .get() (build_snapshot writes them all)."""

    taken: str
    device: dict[str, object]
    space: dict[str, int]
    anchor: str
    songs: list[dict[str, object]]
    albums: list[dict[str, object]]
    stats: LibraryStats
    art_paths: dict[str, str]  # cover token -> its file on the iPod


# ---- the device connection, as Pomona uses it ----------------------------------------------------------------------
# pymobiledevice3 provides these (AfcService, a lockdown client, the atc service connection); the device simulator in
# tests/sim and fakeipod provide stand-ins. Only the calls Pomona makes are listed.
class Afc(Protocol):
    """The iPod's file service (AFC)."""

    async def exists(self, filename: str) -> bool: ...
    async def listdir(self, filename: str) -> list[str]: ...
    async def get_file_contents(self, filename: str) -> bytes: ...
    async def set_file_contents(self, filename: str, data: bytes) -> None: ...
    async def fopen(self, filename: str, mode: str = "r") -> int: ...  # a handle for fread or fwrite, and fclose
    async def fread(self, handle: int, sz: int) -> bytes: ...  # may give fewer bytes than asked (core/afcread.py)
    async def fwrite(self, handle: int, data: bytes) -> None: ...
    async def fclose(self, handle: int) -> None: ...
    async def stat(self, filename: str) -> dict[str, Any]: ...  # AFC's own key/value strings, as given
    async def rename(self, source: str, target: str) -> None: ...
    async def makedirs(self, filename: str) -> None: ...
    async def rm(self, filename: str) -> list[Any]: ...  # what it couldn't remove, as pymobiledevice3 returns it
    async def get_device_info(self) -> dict[str, Any]: ...


class ServiceConnection(Protocol):
    """A lockdown service's connection (com.apple.atc): raw bytes each way."""

    async def sendall(self, data: bytes) -> None: ...
    async def recvall(self, size: int) -> bytes: ...
    async def close(self) -> None: ...


class Lockdown(Protocol):
    """The lockdown client of one paired iPod."""

    all_values: dict[str, Any]  # the device's own lockdown values (DeviceName, ProductType, ...), as given

    async def start_lockdown_service(self, name: str) -> ServiceConnection: ...
