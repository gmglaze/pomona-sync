"""The per-track record (design section 5): one JSON file per track, named by the SHA-256 of its audio
(tagwriteback.audio_sha, the tags left out, so a tag write-back never orphans it), written crash-safe (core/fsutil).
Every stage reads the record and writes it back, so any stage can be run again, and a decision from the listening
queue is just one more input that moves the track on.

It never holds lyric or transcript text: the song's identity, Apple's flag, the masked lyric map (labels, classes,
counts and positions), masked ASR hits with their times, and the candidates with their evidence and decisions.

  <data folder>/explicit/records/<sha>.json   the record
  <data folder>/explicit/probes/<sha>/        the probe excerpts the listening queue plays (removed once installed)
  <data folder>/explicit/work/<sha>/          the worker's cache and the rendered clean copy (removed once installed)

The states a track goes through (state): referenced (S1 and S2 done), needs_worker (stopped after S2: the audio scan
isn't set up), review (candidates wait for a decision), approved (every candidate decided, at least one edit
approved), clean (nothing to clean), installed (the clean copy is in place), kept (the listener kept it explicit: no
clean version, the song marked EXPLICIT; see kept) and failed (note says where)."""

import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from ....core import fsutil
from ....core.models import CatalogSong, JSONObject

log = logging.getLogger(__name__)

VERSION = 1
SHA = re.compile(r"[0-9a-f]{64}")
PROBE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.mp3")

State = Literal["referenced", "needs_worker", "review", "approved", "clean", "installed", "kept", "failed"]
Status = Literal["confirmed", "suspect", "expected-unlocated", "dropped"]


class Song(TypedDict):
    """S1: who and what the track is, and the original it is a version of."""

    artist: str  # as the track gives it
    lead_artist: str  # the first of them, for the lookups
    title: str  # the original's title: no version suffix, no EXPLICIT / CLEAN
    version: str | None  # the version suffix, e.g. "Name Remix"
    is_remix: bool
    marker: str | None  # EXPLICIT or CLEAN in the title or the file name
    source: Literal["tags", "filename"]
    duration: float
    apple: CatalogSong | None  # the original in Apple's catalogue (catalog.lookup_song)
    apple_note: str | None  # why there is no Apple match


class LyricEntry(TypedDict):
    """One line of the lyrics with a listed word: its label, class and masked form, how many, and where."""

    label: str
    cls: str
    masked: str
    count: int
    stanza: int  # from 1
    line: int  # from 1, through the whole lyrics


class Lyrics(TypedDict):
    """S2 (and S4): the masked lyric map. Never the lyrics."""

    found: bool
    instrumental: bool
    note: str | None
    totals: dict[str, int]  # class -> count
    entries: list[LyricEntry]
    stanzas: int
    kept: NotRequired[list[int]]  # S4: stanzas heard in this version
    dropped: NotRequired[list[int]]  # S4: stanzas not in this version
    coverage: NotRequired[float]  # S4: the share of the lyrics' words the transcript matched
    unplaced: NotRequired[list[LyricEntry]]  # S4: expected words alignment could not place
    names: NotRequired[int]  # S2: listed words the lyrics write as a name (Dick, Cock), not counted (18 Dec 2026)


class Hit(TypedDict):
    """One masked ASR hit kept as evidence: when, how sure, which word (by label) and which read heard it."""

    t0: float
    t1: float
    p: float
    label: str
    masked: str
    read: str  # pass@window start, e.g. "base0@16"
    loop: NotRequired[bool]


class Flags(TypedDict):
    loop: bool
    tail: bool
    lyric_predicted: bool
    near_hook_word: bool
    sub_gate: bool
    lyric_name: NotRequired[bool]  # the lyrics have a name there that the heard word is (18 Dec 2026)


class Evidence(TypedDict):
    reads_agreeing: int
    reads_run: int
    p_max: float | None
    models: list[str]
    lyric: Literal["predicted", "not predicted", "expected", "no lyrics"]
    flags: Flags
    hits: list[Hit]
    apple: str | None


class Donor(TypedDict):
    """S6: the donor for a splice, found by the worker: where the music around the word recurs."""

    lag: float  # seconds from the word's window to the donor's (negative: earlier)
    t0: float  # the donor's window (the located window moved by lag)
    t1: float
    score: float  # how closely the music recurs there, 0 to 1
    seg: list[float]  # the stretch around it the worker separates into stems


class Locate(TypedDict):
    """S6: what the worker found around the word, and the repeat distances worked out from the word onsets."""

    seg: list[float]
    vocal_share: float | None
    shares: dict[str, float]
    onset_found: bool
    onset_shift_ms: int
    t0: float  # the refined start
    t1: float
    d_prev: float | None
    d_next: float | None
    local_peak: float | None
    donor: NotRequired[Donor | None]


class Probe(TypedDict):
    name: str  # what the listener hears: original, winchk, donor_source, or a technique
    file: str  # a plain file name in the track's probes folder
    tech: str
    offset_ms: int
    over: bool  # the excerpt's peak is over the source's ceiling
    peak: float | None
    donor_db: NotRequired[float]  # a replacement's source against the word's vocal


class Auto(TypedDict):
    eligible: bool
    why_not: list[str]


class Decision(TypedDict):
    by: Literal["human", "auto"]
    action: Literal["approve", "not_explicit"]
    technique: str | None
    offset_ms: int
    at: float
    spot_check: NotRequired[bool]


class Candidate(TypedDict):
    id: str
    t0: float
    t1: float
    label: str
    cls: str
    masked: str
    action: Literal["clean", "keep"]
    status: Status
    rule: str  # which rule of the reconcile table settled it
    reason: str
    evidence: Evidence
    window: list[float]  # the edit window before refinement: start - 45 ms to end + 70 ms
    locate: NotRequired[Locate]
    technique: NotRequired[str]  # the policy's default pick
    techniques: NotRequired[list[str]]  # what can be rendered for it
    ctx: NotRequired[list[float]]  # the probes' excerpt
    probes: NotRequired[list[Probe]]
    auto: NotRequired[Auto]
    decision: NotRequired[Decision | None]


class AsrSummary(TypedDict):
    passes: dict[str, int]  # pass name -> windows read
    words: int  # words heard in all (counted, never kept)
    hits: list[Hit]  # every masked hit at or above the sub-gate
    listed: NotRequired[dict[str, list[str]]]  # the words the scan listened for: label -> [class, action]
    language: NotRequired[str]  # what the scan listened in, when not English


class Output(TypedDict):
    file: str
    sha256: str
    advisory: int
    original_moved_to: str
    tag_backup: str
    verify: JSONObject
    at: float
    replaced: NotRequired[list[str]]  # earlier clean copies a scan again replaced, kept in _to_delete
    original_kept: NotRequired[
        bool
    ]  # the original stayed in the album (the setting Keep both): original_moved_to is it


class Kept(TypedDict):
    """Keep explicit, the listener's decision for the whole track: no clean version; the song stays as it is, marked
    EXPLICIT (title, file name, ITUNESADVISORY 1) by the explicit_mark job (mark.py)."""

    by: Literal["human"]
    at: float
    was: State  # the state before, which Undo puts back while the song is not marked yet
    marked: float | None  # when the file was marked (it carries EXPLICIT now); None until then
    job: str | None  # the uid of the job that marked it: its tag backup puts the old tags back


class TrackRecord(TypedDict):
    version: int
    sha: str
    file: str
    name: str
    created: float
    updated: float
    state: State
    stage: str  # the last stage done, S1 to S9
    note: str | None
    lang: NotRequired[str]  # the song's language, when its lyrics or the audio say (28 Dec 2026)
    lang_note: NotRequired[str]  # why it was listened to in English though it is in another language
    song: NotRequired[Song]
    lyrics: NotRequired[Lyrics]
    asr: NotRequired[AsrSummary]
    candidates: list[Candidate]
    output: NotRequired[Output]
    kept: NotRequired[Kept]
    bought: NotRequired[dict[str, Any]]  # a clean version bought from a store took the song's place (bought.py)


def check_sha(sha: object) -> str:
    """A record key: 64 lowercase hex digits, never a path."""
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("a track is named by its audio's SHA-256 (64 hex digits)")
    return sha


def new(sha: str, file: Path) -> TrackRecord:
    now = time.time()
    return {
        "version": VERSION,
        "sha": check_sha(sha),
        "file": str(file),
        "name": file.name,
        "created": now,
        "updated": now,
        "state": "referenced",
        "stage": "",
        "note": None,
        "candidates": [],
    }


def needs_decision(c: Candidate) -> bool:
    """A candidate the listening queue must settle: one to clean that the rules didn't drop, not decided yet."""
    return c["action"] == "clean" and c["status"] != "dropped" and not c.get("decision")


def approved(c: Candidate) -> bool:
    d = c.get("decision")
    return bool(d) and d is not None and d["action"] == "approve"


def waiting(rec: TrackRecord) -> int:
    """How many of a track's words wait for a listen: none once it is kept explicit (or its clean copy is made)."""
    if rec.get("kept") or rec["state"] == "installed":
        return 0
    return sum(1 for c in rec["candidates"] if needs_decision(c))


def settle(rec: TrackRecord) -> State:
    """The state the candidates and their decisions put a track in (once its audio has been scanned). A track kept
    explicit stays kept."""
    if rec["state"] == "installed":
        return rec["state"]
    if rec.get("kept"):
        rec["state"] = "kept"
        return rec["state"]
    if rec["state"] in ("needs_worker", "failed"):
        return rec["state"]
    cands = rec["candidates"]
    if any(needs_decision(c) for c in cands):
        rec["state"] = "review"
    elif any(approved(c) for c in cands):
        rec["state"] = "approved"
    else:
        rec["state"] = "clean"
    return rec["state"]


class Store:
    """The records, probes and working folders under one folder (the data folder's explicit/)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.records = self.root / "records"

    def path(self, sha: str) -> Path:
        return fsutil.within(self.records, f"{check_sha(sha)}.json")

    def probes_dir(self, sha: str) -> Path:
        return fsutil.within(self.root, "probes", check_sha(sha))

    def work_dir(self, sha: str) -> Path:
        return fsutil.within(self.root, "work", check_sha(sha))

    def load(self, sha: str) -> TrackRecord | None:
        """The record, or None for none (or one that can't be read: it is scanned again and written whole)."""
        f = self.path(sha)
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning("explicit record %s can't be read (%s: %s); scanned afresh", f.name, type(e).__name__, e)
            return None
        if not isinstance(data, dict) or data.get("sha") != sha or data.get("version") != VERSION:
            log.warning("explicit record %s is not a record of this version; the track is scanned afresh", f.name)
            return None
        return cast(TrackRecord, data)  # one this module wrote (checked above)

    def save(self, rec: TrackRecord) -> None:
        rec["updated"] = time.time()
        self.records.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_json(self.path(rec["sha"]), rec)

    def all(self) -> list[TrackRecord]:
        """Every record, the most recently changed first."""
        out: list[TrackRecord] = []
        for f in self.records.glob("*.json") if self.records.is_dir() else []:
            if SHA.fullmatch(f.stem) and (rec := self.load(f.stem)) is not None:
                out.append(rec)
        return sorted(out, key=lambda r: -r["updated"])

    def probe_file(self, sha: str, name: str) -> Path | None:
        """A probe excerpt of a track, by its plain file name, or None for no such file."""
        if not isinstance(name, str) or not PROBE_NAME.fullmatch(name):
            return None
        f = fsutil.within(self.probes_dir(sha), name)
        return f if f.is_file() else None

    def clear_working(self, sha: str) -> None:
        """A track's probes and working folder, once its clean copy is installed."""
        for d in (self.probes_dir(sha), self.work_dir(sha)):
            try:
                shutil.rmtree(d)
            except FileNotFoundError:
                pass
            except OSError as e:
                log.warning("could not remove %s: %s", d, e)
