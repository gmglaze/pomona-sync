"""Each MP3 is read once per job (WP15). A send of a 20-track album against the simulated iPod reads each track at
most three times in full: once to check and clean it, once more to check the source just before its cleaned tags are
written back (so a file changed under the job is still caught), and once to read the written file back. Before WP15
it was ten times (eleven for a file with an ID3v1 tag), plus about ten reads of its tag.

Reads are counted through Python's open() (tests/readcount.py), per track: a source, its staging copy and its
cleaned copy all count for the same track."""

import hashlib
import json

import pytest

from pomona import config, jobs
from pomona.core import atcsync, trackfiles
from pomona.jobs.kinds import send as send_kind
from readcount import ReadCounter
from sim import album_folder

TITLES = [f"Song {n:02d}" for n in range(1, 21)]
NAMES = [f"{n:02d} {t}.mp3" for n, t in enumerate(TITLES, 1)]


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def run(kind, params):
    return jobs.Manager().run_now(jobs.Job(kind, kind, params, device=kind in jobs.DEVICE_KINDS))


def counted(monkeypatch, kind, params):
    """Run one job with every MP3 read counted; returns the job and the counts."""
    with monkeypatch.context() as m:
        reads = ReadCounter().start(m)
        j = run(kind, params)
        reads.finish()
    return j, reads


def passed(j):
    assert j.state == "done" and j.verdict == "PASS", (j.error, j.log[-6:])


def sha(b):
    return hashlib.sha256(b).hexdigest()


def on_ipod(dev):
    """The audio files on the iPod, as hashes."""
    return sorted(sha(b) for p, b in dev.tree.files.items() if p.startswith("iTunes_Control/Music/"))


def in_folder(folder):
    return sorted(sha(p.read_bytes()) for p in folder.glob("*.mp3"))


@pytest.fixture
def album(tmp_path):
    return album_folder(tmp_path / "Album One", TITLES, untidy=True, repeat=8)


def test_a_send_of_a_twenty_track_album_reads_each_track_at_most_three_times(sim_ipod, album, monkeypatch):
    j, reads = counted(monkeypatch, "send", {"folder": str(album)})
    passed(j)
    assert sum(d["changed"] for d in j.result["write_back"]) == 20
    assert sorted(reads.full) == NAMES
    assert max(reads.full.values()) <= 3, dict(reads.full)
    assert sum(reads.tag.values()) == 0, dict(reads.tag)  # and no tag is read from disk on its own
    # what the iPod got is what was written back: the cleaned copies, byte for byte
    assert on_ipod(sim_ipod) == in_folder(album)


def test_a_source_changed_under_the_job_still_stops_its_write_back(sim_ipod, album, monkeypatch):
    """The source is read from disk again for the write-back, not taken from memory: audio changed after the checks
    (here, during the session) is caught, and nothing in the folder is written."""
    f = album / NAMES[4]
    real = send_kind.Send.finish

    async def finish(self, ip):
        b = bytearray(f.read_bytes())
        b[-200] ^= 0xFF  # one byte of its audio
        f.write_bytes(bytes(b))
        await real(self, ip)

    monkeypatch.setattr(send_kind.Send, "finish", finish)
    before = {p.name: p.read_bytes() for p in album.glob("*.mp3")}
    j = run("send", {"folder": str(album)})
    passed(j)  # the iPod is fine
    assert j.result["write_back"] is None and j.keep_work
    assert any(f"{NAMES[4]}: audio differs between cleaned copy and source" in x for x in j.log), j.log[-3:]
    after = {p.name: p.read_bytes() for p in album.glob("*.mp3")}
    assert {n for n in after if after[n] != before[n]} == {NAMES[4]}  # only the change made under the job


def test_with_no_room_in_memory_every_step_reads_from_disk_and_the_upload_is_streamed(sim_ipod, album, monkeypatch):
    """An album too big for the memory budget: the same result, read from disk as often as each step needs it, and
    each upload streamed from the cleaned copy a piece at a time."""
    monkeypatch.setattr(trackfiles, "KEEP", 0)
    monkeypatch.setattr(atcsync, "CHUNK", 4096)  # several pieces per song
    j, reads = counted(monkeypatch, "send", {"folder": str(album)})
    passed(j)
    assert sum(d["changed"] for d in j.result["write_back"]) == 20
    assert on_ipod(sim_ipod) == in_folder(album)
    streamed = [p for op, p in sim_ipod.tree.log if op == "fwrite"]
    assert len({p for p in streamed}) == 20 and len(streamed) > 20
    assert not any(
        op == "set_file_contents" and p.startswith("Airlock/Media/") and "Artwork" not in p
        for op, p in sim_ipod.tree.log
    )
    assert sorted(reads.full) == NAMES and max(reads.full.values()) <= 7, dict(reads.full)


def test_a_selection_is_read_once_too(sim_ipod, album, monkeypatch):
    picked = NAMES[:3]
    j, reads = counted(monkeypatch, "send", {"folder": str(album), "files": picked})
    passed(j)
    assert sorted(reads.full) == picked and max(reads.full.values()) <= 3, dict(reads.full)


def test_a_preview_reads_each_track_once(sim_ipod, album, monkeypatch):
    j, reads = counted(monkeypatch, "preview", {"folder": str(album)})
    assert j.state == "done" and j.verdict == "READY", (j.error, j.log[-4:])
    assert len(j.result["tracks"]) == 20 and j.result["cover"].startswith("data:image/jpeg")
    assert sorted(reads.full) == NAMES and set(reads.full.values()) == {1}, dict(reads.full)
    assert sum(reads.tag.values()) == 0


def test_a_replace_reads_the_new_file_at_most_three_times(sim_ipod, tmp_path, monkeypatch):
    sim_ipod.add_album(tracks=["First Song", "Second Song"])
    old = next(t for t in sim_ipod.tracks("Album One") if t["title"] == "Second Song")
    new = album_folder(tmp_path / "new", ["Better Song"], untidy=True, first=2, repeat=8) / "02 Better Song.mp3"
    j, reads = counted(monkeypatch, "replace", {"file": str(new), "id": old["sync_id"]})
    passed(j)
    assert dict(reads.full) == {"02 Better Song.mp3": 3}, dict(reads.full)
    assert sha(new.read_bytes()) in on_ipod(sim_ipod)


def test_the_job_keeps_at_most_one_copy_of_each_file_in_memory(sim_ipod, album, monkeypatch):
    peak = []
    real = trackfiles.TrackFiles._remember

    def remember(self, k, data):
        kept = real(self, k, data)
        peak.append(self.held)
        return kept

    monkeypatch.setattr(trackfiles.TrackFiles, "_remember", remember)
    sizes = [p.stat().st_size for p in album.glob("*.mp3")]
    passed(run("send", {"folder": str(album)}))
    assert max(peak) <= sum(sizes)  # the sources, then their cleaned copies (smaller here), never both
