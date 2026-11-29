# Testing Pomona

How the test suite is organised, the fixtures and the device simulator it is built on, and the techniques earlier
work used to prove a change safe. For the ground rules (failing test first, privacy, the checks CI runs) see
[CONTRIBUTING.md](../CONTRIBUTING.md); for what the code does, [ARCHITECTURE.md](ARCHITECTURE.md).

The suite needs no iPod, no network and no Windows: every device job runs end to end against a simulated iPod, the
online checks answer from recorded-shape fixtures, and `tests/conftest.py` refuses any request that leaves the
machine. It runs in about a minute.

## Running it

```
pip install -r requirements.txt -r requirements-dev.txt
export POMONA_DATA=/tmp/pomona-tests           # Windows: set POMONA_DATA=%TEMP%\pomona-tests

python -m pytest -q                            # everything
python -m pytest -q --cov=pomona --cov-branch --cov-report=term   # with the coverage gate, as CI runs it
python -m pytest -q tests/test_device_jobs.py  # one file
python -m pytest -q -k "anchor"                # tests whose name matches
```

Set `POMONA_DATA` to a throwaway folder before anything imports `pomona.config`, which creates its folders at
import. `tests/conftest.py` sets a temporary default if you forget, and every test then gets its own data folder
(`private_data`, below), but a script or a REPL you run beside the tests does not.

At the state these docs describe the suite has 938 tests. On Linux with every optional tool installed, 934 pass, 3
are strict xfails (below) and 1 is skipped (the Windows letter-case test). Others skip where they can't apply: the
real-browser CSP check without Chrome and playwright, the minisign compatibility check without the `minisign` tool,
the symlink test where links can't be made. CI runs the suite on Windows and Linux with Python 3.12 and 3.13.

## How the suite is organised

One file per area, named for what it tests. Test names are sentences that say the behaviour
(`test_a_check_that_fails_in_the_plan_stops_before_anything_is_sent`). Each file's docstring says what it covers.

| Area | Files |
|---|---|
| The engine's pure logic | `test_grappa.py` (signing vectors), `test_mp3info.py` (frame walker), `test_catalog.py`, `test_catalog_steps.py`, `test_lyricscheck.py`, `test_albumcheck.py`, `test_albumcheck_steps.py`, `test_tag_policy.py`, `test_tagclean_edges.py`, `test_tagclean_steps.py`, `test_tagwriteback_edges.py`, `test_sync_plan.py`, `test_syncplan_rules.py`, `test_syncplan_steps.py` |
| Local file safety | `test_file_safety.py` (atomic writes, unique job paths, tag backups and restore, rules.json kept) |
| The device, end to end against the simulator | `test_device_sim.py` (the simulator itself), `test_device_jobs.py` (every device job), `test_device_session.py` (the session under faults), `test_job_pipeline.py`, `test_send_prepare.py`, `test_fix_covers_online.py`, `test_device_cli.py`, `test_device_db_readers.py`, `test_device_fake_mode.py`, `test_art_and_presence.py` |
| The job queue | `test_job_queue.py` (waiting, cancelling, restarts), `test_job_worker.py` (a worker that can't die, the registry) |
| The local API and the inbox | `test_api_endpoints.py`, `test_api_routes.py`, `test_api_security.py`, `test_inbox.py` |
| The window, the command line, settings | `test_app_start.py`, `test_app_helpers.py`, `test_cli.py`, `test_cli_commands.py`, `test_cli_window_and_serve.py`, `test_config_switches.py`, `test_library_helpers.py` |
| Updates | `test_updater.py` (channels, the checksum and signature gates, the download cap, never during a sync) |
| Rules about the code | `test_regressions.py` (one test per review defect, C8), `test_logging.py`, `test_complexity_rule.py`, `test_lint_config.py`, `test_bandit_findings.py` |

Helpers: `tests/conftest.py` (the fixtures below), `tests/helpers_logic.py` (the MP3 builder, a fake clock and a
fake HTTP layer for the engine tests) and `tests/sim/` (the device simulator). `tests/` is on the import path, so a
test can `import sim`, `from conftest import make_track` or `from helpers_logic import FakeHTTP`.

## The fixtures in tests/conftest.py

Five fixtures are `autouse`: every test gets them without asking. Each exists because something went wrong, or
would, without it.

- **`private_data`**: points every path in `pomona.config` (`DATA`, `BACKUPS`, `WORK`, `CACHE`, `ART`, `SNAP`,
  `REPORTS`, `STATE`, `SETTINGS`, `RULES`) at the test's own `tmp_path`. Nothing a test does can touch a real
  install or another test's files. It works because the app reads `config.X` when it runs; a module that copied a
  path at import isn't redirected (`updater.DIR` is the one such path, and `test_updater.py` patches it itself).
- **`no_internet`**: replaces `urllib.request.urlopen` with one that raises `URLError` for any host but `127.0.0.1`
  and `localhost`. Apple's catalogue, lrclib and GitHub see a network error and fall back as they do offline,
  while tests of the local API still reach it. A test that wants an online answer replaces `urlopen` itself with a
  fake (see "Recorded responses").
- **`no_background_watch`**: makes `Manager.watch` do nothing. The watcher thread never stops; one left running by
  a test that starts the whole app would queue iPod reads into whichever test came next, in that test's data
  folder.
- **`no_background_inbox`**: makes `Inbox.start` do nothing, for the same reason. Tests drive the inbox with
  `poll_once()`; `test_inbox.py` keeps the real `start` to test the loop itself.
- **`no_leftover_device_jobs`**: records every job a test submits and cancels them all when it ends. Tests hold
  device jobs in the queue by faking an unplugged iPod; once that stand-in is undone, a fake-mode app always has its
  iPod, so a held job used to run later, inside another test (seen in CI on 28 Nov 2026).

Two fixtures are asked for by name:

- **`api`**: a real local API (`server.App(fake=True, watch=False)`) on a random port, and a small HTTP client.
  It yields `(app, port, req)`, where `req(path, data=None, headers=None, method=None)` returns
  `(status, headers, body text)`. A test sends a foreign `Host` or `Origin` through `headers` to check a refusal.
- **`sim_ipod`**: a simulated iPod touch with an empty library, plugged in for this test (contract C7). Seed it with
  `sim_ipod.add_album(...)`, run the app's real jobs (`jobs.Manager().run_now(job)`), and read it back with
  `sim_ipod.tracks()`. iTunes is reported closed, so a test on a PC where iTunes is open behaves the same.

`conftest.py` also re-exports `FIXTURE`, `make_track` and `jpeg` from `sim.media`, so there is one way to build a
test track.

## The device simulator (tests/sim)

A simulated iPod touch, so every device job runs end to end in CI without one (contract C7). Pomona's own code runs
unchanged against it: `ipodsession`, `atcsync` with its signing, `plan`, `syncplan`, `library` and `jobs`. Only the
device's side is simulated:

| Module | What it imitates |
|---|---|
| `sim/device.py` | `SimDevice`: the iPod as Pomona sees it over USB, and the three entry points Pomona uses (`usbmux.list_devices`, `lockdown.create_using_usbmux`, `AfcService`) |
| `sim/afc.py` | the media file system in memory (`Tree`), and an AFC service with pymobiledevice3's method names that logs every call the host makes |
| `sim/medialib.py` | the music database: a real SQLite file pair built from `tests/fixtures/medialibrary_schema.sql` (exported from a real iPod touch, DDL only), kept in WAL mode with the latest changes in the -wal file, as on the iPod; and the device side of each operation |
| `sim/atc.py` | the com.apple.atc service, scripted: Ping, SyncAllowed, ReadyForSync with a fresh Grappa blob, the signature check, the operations applied, AssetManifest, the uploads filed, SyncFinished |
| `sim/files.py` | iTunesCDB (dataset 11 anchors, compressed or not), the 1232-byte iTunesPrefs, iTunesPrefs.plist and the ArtworkDB header, built far enough for Pomona's readers |
| `sim/media.py` | tiny MP3s and covers: the silent fixture with made-up tags |

The signature is checked on the device's side independently of `pomona/core/grappa.py`: the expected `.cig` is
computed in `sim/atc.py` from the published calculation, so a change to Pomona's signing that a real iPod would
refuse fails here too. `tests/test_device_sim.py` tests the simulator itself; if it fails, the device job tests
prove nothing.

`pomona/fakeipod.py` loads the same package for fake mode (`POMONA_FAKE=1`) in a source checkout, with
`sim.demo_albums()` as its library. `tests/sim` imports nothing from pytest for that reason. An installed build
never loads it.

### Its API

```python
import sim
from pomona import jobs

dev = sim.build_device(tmp_path, albums=[{"album": "Album One", "album_artist": "Example Artist",
                                          "tracks": ["First Song", "Second Song"]}])
sim.plug_in(monkeypatch, dev)                        # what the sim_ipod fixture does, with no albums
j = jobs.Manager().run_now(jobs.Job("refresh", "Read", {}))
assert j.verdict == "PASS" and len(dev.tracks()) == 2
```

- **`build_device(tmp_path, albums=(), **options)`** returns a new `SimDevice` with those albums on it (each a dict
  of `add_album`'s arguments). Options: `name` ("Simulated iPod"), `anchor` (1401), `itunes_anchor` (iTunes' copy of
  the anchor, to make the two disagree), `seed` (7, for its random ids), `wal` (True), `compressed_cdb` (True) and
  `artwork_next` (ArtworkDB's next record id).
- **`dev.add_album(album, album_artist, tracks, genre, year, cover, artist, folder, date_added)`** puts an album on
  the iPod as if an earlier sync had sent it. `tracks` are titles, or dicts with any of `title`, `artist`, `track`,
  `genre`, `year`, `cover` (bytes, or None for none), `content_rating`, `plays`, `bpm`, `sync_id` (0: a song the
  computer didn't sync) and `audio` (the file's bytes). `folder=` takes the songs from a folder of MP3s instead, with
  their tags, cover and exact bytes. It returns one dict per track: `sync_id`, `item_pid`, `title`, `track`, `path`,
  `album_pid`.
- **`plug_in(monkeypatch, dev)`** points pymobiledevice3's USB, lockdown and AFC entry points at the device for one
  test, and skips the 4-second settle a real iPod needs before its database is read back.
- **The device's own state**: `play(sync_id, times)` (a song played on the iPod), `leave_in_staging()` (a file left by
  an interrupted sync), `unplug()` and `plug()`, `set_itunes_anchor(value)`.
- **Read-back helpers**: `tracks(album=None)` (every track, or one album's, as dicts: sync_id, item_pid, title,
  artist, album, album_pid, album_artist, genre, year, track, content_rating, total_time_ms, file_size, path, plays,
  date_added, cover_id, art, media_type, bpm, has_file), `track(sync_id)`, `cover(sync_id)` (the image the iPod
  shows, as bytes), `db_anchor()`, `staging()`, `airlock()`, `database_files()` and `query(sql, *args)` for anything
  else.
- **Records**: `sessions` (one `sim.atc.Session` per sync: `frames`, `commands(direction)`, `ops`, `revision`,
  `anchor_sent`, `requested`, `completed`, `refused`, `signature_ok`, `result`, `pongs`, `closed`), `problems`
  (operations or uploads the iPod couldn't use: a test that expects none asserts `problems == []`), `ignored`
  (operation keys the simulator doesn't know), `tree.log` (every AFC call Pomona made) and `tree.host_writes()` (the
  writes among them).
- **Fault switches**, set as attributes before the job runs:

  | Switch | What the iPod does |
  |---|---|
  | `fail_at = "RequestingSync"` or `"FinishedSyncingMetadata"` | refuses the session at that step (SyncFailed) |
  | `anchor_on_ready = "<n>"` | reports another anchor in ReadyForSync |
  | `fill_staging_on_request = True` | another host stages a file during the handshake |
  | `extra_requests = [sync_id, ...]` | also asks for other tracks' audio (Pomona must answer FileError 16) |
  | `genius_bit = True` | sets bit 4 on every asset request |
  | `manifest_batch = n` | asks for the assets n at a time, in several manifests |
  | `unplug_after = "AssetManifest"` | the cable is pulled just as the uploads would start |
  | `ping = False` | doesn't send its own Ping after the host's |

- **Media helpers** (`sim.media`, also on `sim`): `FIXTURE` (the silent MP3), `make_track(folder, name, frames=(),
  v2_version=3, id3v1=False, repeat=1)`, `album_folder(folder, titles, album, album_artist, ..., untidy=False,
  first=1, repeat=1)` (a folder of tagged silent songs; `untidy=True` adds tags the cleaner removes, so a send has
  something to write back), `song_frames(...)`, `song_bytes(...)` and `jpeg(size, colour)`.

### What it assumes about the iPod

The simulator was written from Pomona's code and the rustunes write-up, not recorded from a device. A test that
passes against it proves that Pomona does what it believes the iPod wants; it does not prove that a real iPod
agrees. These are the device behaviours it assumes (the `medialib` and `atc` docstrings say more). Check them on a
real iPod before relying on a change to any of them:

- `insert_track`: the operation's pid becomes the track's `sync_id`, and the iPod gives the track an `item_pid` of
  its own. The album keeps the computer's `album_pid`. The album artist row is the given pid, or an existing row of
  the same name; track artists are filed by a case-blind key, so "Nova McKay" lands on an existing "Nova Mckay".
- `update_track` changes only the fields it names, on the track whose `sync_id` is the operation's pid.
- `delete_track` removes the track and its file, and leaves the album row (the iPod keeps empty album records).
- A new `artwork_cache_id` gives the track a cover token at once, but its image, and the "best" token the Music
  app shows, only once the host has sent the cover.
- The iPod removes the staged op file and `.cig` when it reads them, applies the operations before it sends
  AssetManifest, files an upload from `Airlock/Media/<id>` to the permanent path named in FileComplete, and
  expects covers as JPEG at `Airlock/Media/Artwork/<id>`.
- The latest changes sit in the -wal file, so a copy of the main database file alone doesn't show them.
- One known difference: the schema's `item_to_container` is a virtual table of Apple's own SQLite module, which
  plain SQLite can't create, so here it is an ordinary table. Pomona never reads it.

## Synthetic MP3 fixtures

No real music is ever used. Two sources:

- **`tests/fixtures/silence.mp3`**, 1.5 seconds of silence, is the only MP3 in the repo (the privacy scan and
  `.gitignore` refuse every other one). `make_track` copies it and gives it the ID3 frames a test asks for;
  `repeat=` repeats its audio for a longer song whose audio differs from a plain one.
- **`tools/make_fixtures.py`** writes MPEG files frame by frame (a header, then zeros), so no encoder is needed.
  Each fixture is a spec in `SPECS`: CBR with an Info header, VBR with Xing or VBRI, mono, MPEG-2 and MPEG-2.5,
  ID3v2 with a footer, ID3v1 and APEv2 tails, junk before the first frame, a false frame sync, a truncated last
  frame, Layer II only, a Xing header with no audio. `test_mp3info.py` builds them once per session (through
  `helpers_logic.load_make_fixtures`), and works out each expected value by hand from the frames, following Apple's
  rule as rustunes documents it. To look at them: `python tools/make_fixtures.py [out folder]` (default
  `build/fixtures/mp3`, which git ignores).

Covers are made at test time with Pillow (`sim.media.jpeg`). The Grappa vectors in `test_grappa.py` are rustunes'
own, synthetic, copied into the test. `medialibrary_schema.sql` holds only `CREATE` statements;
`test_device_sim.py` checks that it has no rows.

## Recorded responses for the online checks

- **`tests/fixtures/catalog/*.json`**: answers shaped like the public iTunes Search API's (`{"search": ...,
  "lookup": ...}`), with made-up artists, albums and songs: an album sold only explicit, explicit and clean editions
  where search hides the explicit one, two discs, near misses, a download batch looked up song by song.
- **`tests/fixtures/lyrics/*.json`**: answers shaped like lrclib's (`get` and `search`), with made-up songs and lines.
- `helpers_logic.FakeHTTP` replaces `urlopen` for a test. Its answer function returns a JSON object, bytes, an
  exception to raise, or None for a 404; `itunes_router` answers catalogue URLs from a fixture. It records every URL
  (`calls`, and `queries()` for their parameters). `helpers_logic.FakeClock` stands in for the module's `time`, so
  the requests' spacing and back-off are recorded in `sleeps` rather than slept. The catalogue and lyrics limiters
  are `pacing.Spacing` objects (a lock and a monotonic clock); a test gives the module's `_spacing` the fake clock,
  and `test_pacing.py` proves the spacing holds across two threads with a clock that holds one caller.
- Names in a fixture come from the test albums only. A new fixture is written by hand in the real API's shape, never
  saved from a lookup of a real album.

## Strict xfails: known gaps held by tests

A problem that is known but not fixed yet gets a test that states the behaviour wanted, marked
`@pytest.mark.xfail(strict=True, reason="...")`. CI stays green while it fails; once a change makes it pass, strict
turns the unexpected pass into a failure, so that change must remove the marker, and the tracker can't drift from
the code. `tests/test_regressions.py` used the pattern for the eight review defects; all eight are fixed and their
markers gone. Three remain:

| Test | What is wrong | Waits for |
|---|---|---|
| `test_device_session.py::test_a_send_after_a_failed_session_needs_no_manual_cleanup` | a session the iPod stops after staging leaves the op file and `.cig` in the staging folder, so every later sync refuses to start | WP5 (device session cleanup), with a check on a real iPod |
| `test_device_session.py::test_the_cover_reader_closes_its_connection_when_reset` | `library.ArtFetcher` opens AFC by calling `__aenter__` by hand, and `reset()` drops the connection without closing it | WP5 |
| `test_device_jobs.py::test_a_different_song_of_the_same_file_size_is_not_taken_for_it` | the iPod records only a song's file size, so a different song with the same size, length and bit rate is taken for it | no package yet: it needs a record of the audio each sync id was sent with |

## The coverage gate

CI runs the suite with branch coverage of `pomona` (`[tool.coverage]` in `pyproject.toml`; `pomona/__main__.py` is
left out) and fails below `fail_under`. The gate is raised as coverage grows and never lowered: 45% when CI first
had one, 55% for 1.1.0, 60% with the engine's unit tests (WP7), and 85% since the device simulator (WP6). At the
state these docs describe, coverage is 93% (statements and branches together). A package reports its coverage,
total and for the modules it touched, and leaves the gate to the coordinating session or the maintainer.

## Proving behaviour unchanged

Most of the review's packages changed structure, not behaviour. Two techniques proved it.

**Differential runs, for refactors.** The old function and the new one get the same seeded random inputs, and
their outputs must be identical. When WP13 split the long functions into steps, 3000 seeded random catalogues (with
failing requests among them) gave the same lookup results before and after, 1500 seeded albums gave the same plans
through `clean_album` and `decide()`, and 6000 seeded albums and iPod states gave the same sync plans, with no
existing test changed. The comparison scripts were run once and not kept; the commit messages record the counts. To
do the same: check out the old revision in a second worktree, run one script against each tree in its own process
(`python -I compare.py <tree> --seeds 3000`, the script putting `<tree>` first on `sys.path`), write each run's
outputs as JSON, and compare the two files. Then pin each rule where it now lives with tests of its own (the
`*_steps.py` files).

**Counting, for what a job does.** A test counts what happened, rather than trusting a log line:

- `len(sim_ipod.sessions)` for the number of sync sessions, and `sim_ipod.tree.host_writes() == []` to prove
  nothing was written to the iPod (a job that stops on a check, or has nothing to send).
- A monkeypatched function that records its calls: `config.prune_backups` in `test_job_pipeline.py` (backups pruned
  only after something was sent), the catalogue and lyrics stand-ins in `test_albumcheck.py` (which lookups ran,
  with what), `FakeHTTP.calls` and `FakeClock.sleeps`.
- A small `DeviceJob` that records each step as it runs (`test_job_pipeline.py`), which pinned the pipeline's
  order around one session when WP11 split `jobs.py`.
- Counting reads: `tests/readcount.py` patches `open` to count full reads per file, and `test_read_once.py` holds a
  20-track send to at most 3 full reads per track (it was 10 to 11 before WP15), a preview to 1 and a replace to 3.

## Writing a new test

- Write it first, and watch it fail for the reason you expect.
- Use made-up names only, and the silent fixture or `album_folder` for music.
- Don't sleep: use events, `FakeClock`, or the simulator's switches. A wait that can't be avoided polls with a cap.
- A device test asks for `sim_ipod`; check the iPod's side through the read-back helpers, and that nothing was
  written when nothing should be.
- Windows-only behaviour goes behind `@pytest.mark.skipif(os.name != "nt", ...)`; CI runs Windows too.
- A known gap gets a strict xfail whose reason names the package that will fix it.
