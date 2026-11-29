# Pomona architecture

This is the map of Pomona for a developer or an agent session that knows Python but not this code. It describes the
code as it is on `stage` after the 28 Nov 2026 review work (version 1.1.0 plus the Unreleased changes in
CHANGELOG.md). Where a statement and the code disagree, the code wins: fix this file in the same change.

Read with it: [CONTRIBUTING.md](../CONTRIBUTING.md) (the ground rules for a change), [TESTING.md](TESTING.md) (the
suite, its fixtures and the device simulator) and [RELEASING.md](RELEASING.md) (branches, signing, releases).

Pomona is a Windows desktop app that loads MP3 albums onto an iPod touch's own Music app without iTunes. It cleans
each album's tags into copies, plans the album against the iPod's own database, sends the changes in one signed sync
session that leaves the sync anchor where iTunes expects it, reads the iPod back to verify, and then writes the
cleaned tags back into the user's files, keeping the old tags for an exact restore.

## The layers

```
  +------------------------------------------------+       +-----------------------------+
  | Window: pywebview (WebView2), or an Edge app   |       | Scripts and agents: read    |
  | window. pomona/ui: index.html, app.js, app.css |       | app.port (port and token)   |
  +------------------------+-----------------------+       +------+---------------+------+
                           | opens 127.0.0.1:<port>/#t=<token>    | HTTP with     | request files in
                           | then /api/... with X-Token           | X-Token       | automation/inbox/
                           v                                      |               v
  +------------------------------------------------+              |  +-----------------------------+
  | Local API  pomona/server.py                    |<-------------+  | Automation inbox            |
  | Handler: the ordered checks, two route tables  |<----------------| pomona/inbox.py (off until  |
  | App: status, submit, the paths it may use      |  App methods    | switched on in Settings)    |
  +------------------------+-----------------------+                 +-----------------------------+
                           |
  +-------------------+    |   pomona/app.py, the desktop shell, starts the API, the inbox, the window and
  | Command line      |    |   updater.py (signed updates from GitHub Releases); `pomona serve` starts the
  | pomona/cli.py     |    |   API and the inbox without a window
  +---------+---------+    |
            | run_now      | submit
            v              v
  +-------------------------------------------------------------------------------------------+
  | Jobs  pomona/jobs/                                                                        |
  | manager.py: the device queue (one job at a time), the preview pool, the registry          |
  | pipeline.py: the one device pipeline         kinds/: one module per kind of job           |
  | album.py: prepare, plan and write back an album folder         model.py, host.py          |
  +-----------------------------+-------------------------------------------------------------+
                                | also used: library.py (snapshot, covers), syncplan.py (folder vs iPod
                                | album), config.py (data folder, rules, settings), fakeipod.py (POMONA_FAKE)
                                v
  +-------------------------------------------------------------------------------------------+
  | Engine  pomona/core/  (imports nothing from the app; mypy's strict checks)                |
  | device: ipodsession, atcsync, grappa          database: plan, mp3info                     |
  | tags: tagclean, tagwriteback, cover           online checks: albumcheck, catalog,         |
  | shared: fsutil (atomic writes), models        lyricscheck                                 |
  +-----------------------------+-------------------------------------------------------------+
                                | pymobiledevice3: usbmux, lockdown, AFC, the com.apple.atc service
                                v
                        iPod touch on USB (through Apple Mobile Device Service)
```

### The window (`pomona/app.py`, `pomona/ui/`)

- `app.run()` sets up `app.log`, hands its paths to a window that is already open (found through `app.port`) and
  exits if there is one, installs an update downloaded earlier, then builds the `server.App`, attaches the updater,
  starts the local API on a random port, starts the automation inbox and opens the window.
- The window is pywebview's WebView2 window. Without pywebview the same page opens in an Edge app window
  (`_fallback`), with its own profile in the data folder, or in the default browser when Edge isn't there.
- The page is plain HTML, CSS and JavaScript with no framework and no build step. `app.js` talks only to the local
  API and escapes every string it puts into markup (`esc`). It polls `/api/status` every 1.5 seconds.
- **Token in the fragment.** The window opens `http://127.0.0.1:<port>/#t=<token>`. A fragment is never sent to a
  server or in a Referer. `app.js` reads the token from `location.hash`, clears the hash at once with
  `history.replaceState`, keeps the token in memory only and sends it as `X-Token` on every call (or `?t=` for cover
  images). The token is in no page and no log line (`tests/test_logging.py` checks the log).
- **Strict CSP.** Every response carries `server.SECURITY_HEADERS`: the Content-Security-Policy
  `default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self';
  frame-ancestors 'none'`, plus `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: no-referrer`. So no inline script, no `on...=` handlers and no `eval` anywhere in the UI. Inline
  style attributes stay allowed (row positions, bar widths, theme swatches); a style can't run code.
- **Drops.** In the desktop window, pywebview delivers the full paths of a drop to `app._drop_binder`, which allows
  them for this run (`App.allow`) and hands them to the page (`window.pomonaDropped`). A browser gives names only,
  so the Edge window resolves them under the music folders with `POST /api/resolve`.
- Closing the window while a device job runs asks first. Closing it ends the process (`_save_and_exit` keeps the
  queue for the next start).

### The local API (`pomona/server.py`)

- It listens on **127.0.0.1 only**. The window's server and `pomona serve` take a random port unless `--port` is
  given. `serve()` writes `app.port` (`{"port", "token", "pid"}`) atomically to the data folder, for scripts and for
  a second launch.
- The token is `secrets.token_urlsafe(24)`, new at every start, compared with `secrets.compare_digest`.
- **The ordered check pipeline.** `Handler._get` and `Handler._post` make every check in one place, in this order,
  before any route runs (the `Handler` docstring is the reference):

  | | GET | POST |
  |---|---|---|
  | 1 | Host is `127.0.0.1:<port>` or `localhost:<port>`, else 421 | Host as for GET, else 421 |
  | 2 | `/` and `/static/...` need nothing more | no Origin (a program) or this server's own origin, else 403 |
  | 3 | any other path outside `/api/` is 404 | the token in `X-Token` (never the query string), else 403 |
  | 4 | the token (`X-Token`, or `?t=` for images), else 403 | Content-Length a number from 0 to 1 MB, else 400 or 413 |
  | 5 | the route; unknown is 404, an error in it 500 | the body is one JSON object, else 400 |
  | 6 | | every path it names is usable (`App.check_paths`), else 400 or 403 |
  | 7 | | `PROGRAMS_ONLY` routes (`open`) carry no Origin at all, else 403 |
  | 8 | | the route, by the path after `/api/`; unknown is 404, an error in it 400 |

- **The route tables.** `GET_ROUTES`: `/api/status`, `/api/library`, `/api/settings`, `/api/jobs` (the newest 50),
  plus `/api/art/<token>?s=<size>` (a cover) and `/api/jobs/<id>` (one job in full) in `_api_get`. `POST_ROUTES`:
  `settings`, the seven job kinds in `API_JOB_KINDS` (preview, send, replace, remove, refresh, flag_explicit,
  fix_covers), `cancel`, `update`, `resolve`, `pick` (a native file dialog), `open` (paths from a second launch) and
  `reveal` (show a file in Explorer). A new route goes into a table and gets every check for free;
  `tests/test_api_routes.py` runs the guards over every route in the tables.
- **Paths only inside the music folders.** `_paths_in` lists the paths a request names (a send's folder and files,
  a replace's file, fix_covers' images, reveal's path). `App.check_paths` accepts a path only inside a
  `library_roots` folder from rules.json (the user's Music folder when none is set) or inside something chosen
  this run: picked in a dialog, dropped on the window, or handed over at start-up or by a second launch
  (`App.allow`, `App.hand_in`). Links, `..` and letter case are resolved first (`_real`). A refusal is a 403 that
  names the folder.
- `App.submit` turns an API kind into a `jobs.Job` with its title and queues it. `App.status` is the window's poll:
  the device, whether iTunes is open, a rules.json problem, the snapshot's summary, the active jobs, paths waiting
  for the window, the update state.

### The automation inbox (`pomona/inbox.py`)

For a script or agent that can reach the data folder but not 127.0.0.1 (a shell in a VM, for one). Off until the
`automation_inbox` setting is on ("Accept automation requests").

- A request is `automation/inbox/<anything>.json`: `{"token", "id", "kind", "body", "created"}`. The inbox thread
  polls every 2 seconds, claims a file by renaming it to `<name>.json.reading`, removes it, and runs it once.
- It calls the same `server.App` methods the HTTP routes call (`check_paths`, `submit`, `status`, `jobs.cancel`),
  with the API's checks and more: this run's token, `created` within the last 10 minutes (60 seconds ahead
  tolerated), at most 1 MB, a plain `id`, at most 20 inbox jobs open at once, and only the seven job kinds
  (`inbox.JOB_KINDS`) plus `status` and `cancel` (of an inbox job). No settings, updates, dialogs or hand-overs.
- The answer is `automation/outbox/<id>.json`: `accepted` or `refused` when read, then the job's full view when it
  ends. Jobs from the inbox are titled "(automation)" in Activity. `tools/pomona_inbox.py` is the client.

### The jobs package (`pomona/jobs/`)

Callers and tests use the names on the package (`jobs.Manager`, `jobs.Job`, `jobs.DEVICE_KINDS`,
`jobs.itunes_running`, ...) and patch them there. The modules inside look those names up on the package when they
run (`jobs.X`, never a copy taken at import), so a patch on `pomona.jobs` reaches them.

- `model.py`: the `Job` (id, kind, title, params, state, verdict, log, result, its unique `uid`), the kinds
  (contract C4), the states (`queued`, `waiting`, `running`, `done`, `failed`, `cancelled`) and the report.
- `manager.py`: the `Manager`.
  - The **device queue**: one worker thread named `jobs` runs one device job at a time, for as long as the app
    runs; nothing a job raises can end it. A job whose turn comes while the iPod is unplugged or iTunes is open
    waits (`wait_for_device`) instead of failing.
  - The **preview pool**: two threads for local jobs (preview, audit), beside the queue.
  - The **registry** (contract C5) and the **carried-over queue**: pending iPod changes are saved to `queue.json`
    and come back at the next start (`keep_queue`).
  - The **watcher**: polls USB every 3 seconds, reads the library when the iPod is plugged in, and when idle
    re-reads it every few minutes if the database files changed (`light_check`).
  - `run_now` runs a job in the calling thread (the command line uses it).
- `pipeline.py`: the one device pipeline every iPod job runs through (below), the `DeviceJob` a kind fills in, and
  the snapshot helpers.
- `kinds/`: one module per kind. A device kind is a `DeviceJob` subclass that only plans and verifies; a local kind
  is a function `(manager, job) -> result`. `kinds/__init__.py` registers them in `DEVICE` and `LOCAL`.
  - device: `refresh` (read the library; no backup, nothing sent), `send`, `replace`, `remove`, `renumber`,
    `fix_covers`, `flag_explicit`
  - local: `preview` (what a send would do, against the latest backup), `audit` (check or fix album folders
    against the tag policy, the `pomona audit` and `fix-tags` commands)
- `album.py`: album work shared by send, replace and preview: the staging copy of a selection, the checks and the
  tag cleaner's copies (`prepare`, `check`), the plan against the iPod (`plan_against`), the artist's usual genre
  (`LibraryGenre`), what a replaced track passes on (`carry`), and the write-back (`write_back`).
- `host.py`: the computer's side: `itunes_running()` (cached for 5 seconds, since every status poll asks),
  `latest_backup()`, `library_genre()`.

Device jobs run as asyncio coroutines (pymobiledevice3 is async): `Manager._run` calls `asyncio.run` on the job's
pipeline, on the worker thread (or, through `run_now`, on the caller's). While one runs, the manager holds its
`busy` lock and pauses the cover reader.

### The engine (`pomona/core/`)

Pure where it can be, with no imports from the app layer, and type-checked with mypy's strict flags.

| Module | What it does |
|---|---|
| `ipodsession.py` | `Ipod`: find the one USB iPod, pull its database files into a backup folder, check the anchor against iTunes' copy, run one signed session, pull a fresh copy afterwards (`reread`) |
| `atcsync.py` | `AtcSession`: the com.apple.atc sync session (framing, handshake, staging checks, the signed op file, the manifest checks, uploads, FileError 16); readers for iTunesCDB and iTunesPrefs; `SyncError` |
| `grappa.py` | the Grappa signature (`.cig`) of the operation file, from the iPod's Ready blob |
| `plan.py` | read a private copy of the iPod's MediaLibrary database (`read_db`, `find_items`) and build operations (`db_info_op`, `plan_inserts`, `plan_deletes`); cover ids (`art_id_allocator`); a cleaned folder as tracks (`read_album_folder`) |
| `mp3info.py` | an MPEG frame walker: the format, sample rate, channels, frames, samples, time and bit rate an `insert_track` needs |
| `tagclean.py` | tag policy v2, applied to copies, with the audio region checked byte-identical by SHA-256 |
| `tagwriteback.py` | write cleaned tags back into the source MP3s with exact, restorable backups (contract C3), and restore them |
| `cover.py` | the front cover out of an ID3 tag; normalise it to a baseline RGB JPEG of at most 600x600 |
| `albumcheck.py` | `decide()`: the album's genre (and the K-Pop rule), Apple's titles and explicit flags, a missing cover, the lyrics screen; returns the cleaner's options and the findings |
| `catalog.py` | Apple's public iTunes Search API: find the album, match tracks, read titles and flags; a disk cache (a damaged entry is a miss), spaced requests (`pacing.Spacing`) and back-off |
| `lyricscheck.py` | lrclib.net: count strong and mild words in the published lyrics; only counts and labels are returned or cached |
| `fsutil.py` | crash-safe file writes (contract C1) |
| `trackfiles.py` | `TrackFiles`: each track of an album read once per job, its bytes, frame analysis and cover kept for the job (up to 512 MiB) |
| `pacing.py` | `Spacing`: a thread-safe gap between requests to one service (a lock and a monotonic clock), one per service |
| `models.py` | the shapes of the data that crosses modules (TypedDicts) and the device connection (Protocols the simulator implements too) |

The rest of the app layer: `library.py` (the library snapshot the window shows, and `ArtFetcher`, which reads
covers off the iPod into a disk cache), `syncplan.py` (pair a folder's tracks with the iPod's copy of the album and
choose same, update, replace, add, keep or remove), `config.py` (the data folder, rules and settings), `updater.py`
(signed updates), `fakeipod.py` (`POMONA_FAKE=1`: a stand-in iPod for trying the app) and `cli.py`.

## The data flow of a send

From an album folder to the iPod and back. Each step names where it lives.

**0. The request.** A drop or Import in the window starts a `preview` job first (`jobs/kinds/preview.py`): the same
preparation as below against the latest backup, shown as the review sheet. Confirming it posts `/api/send`
(`{"folder", "files"?, "remove_missing"?, "rebuild"?}`), and the inbox reaches the same job. `Manager.submit`
registers it, puts it on the device queue and saves `queue.json`. When its turn comes, `_await_device` holds it
until exactly one iPod is on USB and iTunes is closed. (`pomona send <folder> --yes` makes the same job but runs it
at once with `run_now`, and stops if the iPod isn't ready.)

**1. Prepare** (`Send.prepare`, `album.selection`, `album.check`), before any connection to the iPod:

- A selection of some songs (`files`) is copied, with the folder's images, into `work/selection/<job id>/`. The
  checks and the cleaner read that copy; write-back still targets the real files.
- `albumcheck.decide` runs the online checks (Apple's catalogue, the lyrics screen, a missing cover) and the genre
  rules, and returns the cleaner's options. Each check degrades to the local rules when the network is down.
- `tagclean.clean_album` writes cleaned copies into `work/send_<uid>/`. Each copy's audio region must hash the same
  as its source's, or the job stops ("audio changed during tagging").
- A folder without a genre takes the artist's usual genre from the latest backup; the answer is asked again of the
  session's fresh backup in step 3 (`album.LibraryGenre`), so the genre is always the iPod's current one.
- A send that can't be prepared (a selected file missing, tags the cleaner refuses) stops here: no connection, no
  backup.

**2. Open the session** (`Manager._ipod`, `Ipod.__aenter__`):

- One USB device, or the job stops. Lockdown without pairing (`autopair=False`), then AFC.
- **Back up**: the seven database files (MediaLibrary.sqlitedb with its -wal and -shm, iTunesCDB, iTunesPrefs,
  iTunesPrefs.plist, ArtworkDB) are pulled into `backups/ipod_backup_<uid>/`.
- The Media anchor in the database (`_MLDatabaseProperties.MLSyncClientSyncAnchor`) is compared with iTunes' copy
  (iTunesCDB dataset 11). A mismatch stops the job before any write.
- The library identity (LibraryID) is read from iTunesPrefs, and the next ArtworkDB record id from ArtworkDB.

**3. Plan** (`Send.plan`, `album.plan_against`, `syncplan.plan_album`, `plan.plan_inserts`):

- The album is planned against the session's fresh backup (never the iPod itself): `syncplan.ipod_album` reads the
  iPod's copy of the album, and `plan_album` pairs each folder track with an iPod track (same bytes, then same audio,
  then same slot) and chooses add, update (tags only, no audio re-sent), replace (new audio in the old slot, keeping
  date added and plays), same, or remove (only with `remove_missing`). An album split on the iPod is rebuilt as one.
- The operations are built: `update_db_info` first, then `delete_track`s, `insert_track`s (with the carried date
  added and play counts) and `update_track`s. Each new track gets an asset: its audio (the cleaned copy and a new
  permanent path `iTunes_Control/Music/Fnn/XXXX.mp3`) and its cover; an in-place update that changes the cover gets
  an asset with the cover only. Cover cache ids start at 1,000,000 and are never reused (`state.json`).
- A check that fails raises `SyncError` here, before anything is sent (the album already on the iPod, a permanent
  path taken). A plan with nothing to change ends the job with PASS and no sync session.

**4. Run one signed sync session** (`Ipod.run`, `AtcSession.run`): see the protocol summary below.

**5. Read back** (`pipeline._read_back`): after a 4-second settle, a fresh copy of the database is pulled into a
temporary folder. From it come the kind's own read (`Send.read_back`: the album's tracks, and which old tracks are
still listed), the anchor, and a new library snapshot (`snapshot/library.json`) for the window. The copy is then
removed.

**6. Verdict** (`Send.verify`, `pipeline._verdict`): the job's own check (one album, every folder track there once
with its title and, if it has one, its cover, old tracks gone, every in-place fix taken) and an unchanged anchor give
**PASS**; anything else gives **CHECK**, with the problems listed. The log line reads
`<summary>; anchor <A> -> PASS`.

**7. Write back** (`Send.finish`, `album.write_back`, `tagwriteback.write_back`), still inside the session, only on
PASS and only when `write_back_to_source` is on (the default):

- Every cleaned copy is checked against its source first: the source must exist, a rename (EXPLICIT added) must not
  overwrite another file, and the audio regions must be equal. If any check fails, nothing is written.
- Then, file by file: the old tags go to `reports/tag_backups/<uid>/<nn>_<folder>/<file>.tagbak`, created
  exclusively so it can never be overwritten; the cleaned bytes replace the source atomically (`fsutil`); the file is
  renamed if the cleaner renamed it; a manifest entry records its SHA-256 before and after; and the file is read
  back and compared.
- A failure part-way leaves the files before it written and restorable, keeps the cleaned copies
  (`job.keep_work`) and tells the user how to retry. The iPod is already fine at that point.

**8. Finish** (`pipeline.run`, `Manager._run`): once a job has sent something, the oldest backups beyond the newest
10 are removed (`config.prune_backups`). The job's working folders are removed (unless a failed write-back needs
them), its report is written to `reports/send_<uid>.json`, and the queue file is saved.

`pomona restore-tags <uid>` puts the old tags back (see C3 below).

Replace follows the same pipeline, but its checks run inside the session (`Replace.plan`), because the new file's
album, slot and fallback genre come from the iPod's record of the song it replaces.

How the steps read and send files (WP15): each job keeps one `TrackFiles` per album (`core/trackfiles.py`), so a
track's file is read once and its bytes, frame analysis and cover are shared by the checks, the cleaner, the plan and
the upload. A send makes 3 full reads per track: that one, the write-back's fresh read of the source (the
audio-identity check against the file on disk), and the read-back of the written file; a preview makes 1
(`tests/test_read_once.py` counts them). Bytes are kept while the album fits in 512 MiB (`trackfiles.KEEP`); past
that, a file is read again when needed. The cleaner cleans each copy in memory and writes it once. An upload sends
the bytes the job holds, or streams the cleaned copy in 4 MiB pieces. Long file work in a device job (database
pulls, the write-back, a replace's checks, cover images) runs off the session's event loop.

## The sync protocol in summary

Pomona's sync session is a Python port of [rustunes](https://github.com/fbiba/rustunes) (MIT), adapted for an iPod
touch on iOS 15 that iTunes for Windows has synced. The details are in `pomona/core/atcsync.py` and `grappa.py`;
this is what a maintainer needs to keep in mind.

- **The service.** The session runs on the iPod's `com.apple.atc` lockdown service. Each message is a 4-byte
  little-endian length and a binary plist. Every `Ping` from the iPod is answered with `Pong`. Files (the op file,
  uploads, covers) go through AFC.
- **Reused identity.** Pomona presents itself as the iTunes library the iPod already syncs with: the LibraryID from
  iTunesPrefs (catalogue id XOR user id) and the `db_info` ids iTunes left. That is why the iPod must have been
  synced once by iTunes or Apple Devices. The host name is the PC's (or `POMONA_HOST_NAME`).
- **Handshake** (`AtcSession.handshake`): the staging folder `iTunes_Control/Sync/Media` must be empty; `Ping`;
  wait for `SyncAllowed` (10 s); `RequestingSync` with the Media anchor and Grappa's fixed host request; wait for
  `ReadyForSync` (30 s) for session 2, whose Media anchor must still be the one Pomona read and whose `DeviceInfo`
  carries this session's 83-byte Grappa blob; the staging folder must still be empty (else another host is
  syncing).
- **The Grappa signature** (`grappa.FixedHostSession`): from the blob it derives an HMAC-SHA1 key and a 20-byte mask
  (AES-128, standard primitives only), then signs the exact bytes of the operation file. The `.cig` is `0x01` and
  the masked HMAC, 21 bytes. A fresh blob comes with every session, and any change to the bytes after signing makes
  the iPod refuse them. `tests/test_grappa.py` pins every stage with rustunes' vectors.
- **The operation file.** `Sync_00000000.plist` (a binary plist of `revision`, `timestamp` and `operations`, at most
  4 MB) and its `.cig` are written into the staging folder. `revision` is the anchor plus one. The operations start
  with `update_db_info`; the others are `insert_track`, `update_track` and `delete_track`.
- **The anchor never moves.** `FinishedSyncingMetadata` sends `keep_anchor`, which is the anchor Pomona read, so
  iTunes' next attach sees the iPod it expects. The anchor is checked against iTunes' copy when the session opens,
  again in `ReadyForSync`, and once more in the read-back, where a moved anchor turns the verdict into CHECK.
- **The manifest checks.** The iPod answers with `AssetManifest`: an AssetID and AssetParts bits per request
  (1 audio, 2 cover; 4, the genius bit, is accepted and ignored). Every request for one of Pomona's own assets is
  checked **before anything is sent**: audio asked for and none planned, a cover asked for and none planned, or
  neither bit set, stops the session. Then each of Pomona's assets is sent: the cover to
  `Airlock/Media/Artwork/<id>` and read back byte for byte; the audio to `Airlock/Media/<id><ext>`, its size checked
  with AFC stat, then renamed to `Airlock/Media/<id>`; then `FileComplete` with the permanent path (an empty path for
  a cover alone). Several manifests may come in turn; each waits up to 300 seconds.
- **FileError 16.** A request for any asset that isn't Pomona's (another track, an ancillary file) is declined with
  `FileError`, code 16, not visible: a recoverable refusal, so the session carries on.
- **The end.** `SyncFinished` for session 2 ends the session. `SyncFailed` at any point raises `SyncError`.
- **Known gap (WP5).** A session that fails after staging leaves the op file and `.cig` in the staging folder, and
  the next handshake then refuses to start until the folder is emptied. Strict xfail:
  `tests/test_device_session.py::test_a_send_after_a_failed_session_needs_no_manual_cleanup`. WP5 also pulls the
  backup into a temporary folder with a size check, closes the connection when `Ipod.__aenter__` fails, and caps the
  frame length `recv` accepts. Any change here needs a check on a real iPod.

## The invariants

These hold for every change. Weakening any of them needs the maintainer's go-ahead. Each names where the code
enforces it.

1. **Back up before every write, read back after, give a verdict.** Every device job that may write opens its
   session with a database backup (`backups/ipod_backup_<uid>/`), and every job that sent something is read back and
   gets PASS or CHECK (`jobs/pipeline.py`). `refresh` only reads, so it takes no backup and pulls into
   `snapshot/db` instead.
2. **The Media anchor never moves**, and a mismatch with iTunes' copy stops the job before any write
   (`Ipod.__aenter__`, `AtcSession`, `pipeline._verdict`).
3. **The staging folder is empty before and after ReadyForSync. Every manifest request is checked before anything is
   sent, and other assets are refused with FileError 16** (`AtcSession.handshake`, `AtcSession.run`).
4. **Nothing is sent on a failed check.** A kind's `plan()` raises `SyncError` before the session sends anything,
   and the manifest checks come before the first upload.
5. **The audio of every cleaned or written-back file stays byte-identical to the source**: the cleaner compares
   SHA-256 hashes of the audio region, the write-back compares every file's audio before writing any, and a restore
   checks the audio hash and the rebuilt file's hash (`tagclean`, `tagwriteback`).
6. **Write-back is verified and backed up**: old tags in a `.tagbak` that can't be overwritten, an atomic swap, a
   read-back of the written file, and a restore that refuses a file changed since (contract C3).
7. **Tag policy v2** stays as `tests/test_tag_policy.py` defines it. ITUNESADVISORY is 1 for explicit, 2 for clean,
   and absent otherwise.
8. **Lyrics are never stored, shown or logged** (only counts and word labels leave `lyricscheck`), and nothing
   personal goes into the repo (the privacy scan must pass).
9. **The command line is a dry run unless `--yes`** for every command that changes the iPod or your files: `send`,
   `replace`, `remove`, `fix-tags`, `remove-duplicates`, `restore-tags`, `flag-explicit`, `fix-covers`, `set-cover` and
   `renumber` (`cli.py`). The last four list what they would change from the iPod's last read (decided 28 Nov 2026).
10. **No update installs while a device job runs** (`Updater.busy`; the start-up install runs before any job). An
    update installs silently, with a status button rather than a dialog.
11. **The local API answers only its own name on 127.0.0.1, with this run's token**, sends the CSP above, and uses
    paths only inside the music folders or chosen this run (contract C6).
12. **Every file Pomona rewrites is written atomically** (contract C1): the user's MP3s and Pomona's own state.
13. **The job worker never stops**, and the iPod gets one job at a time.
14. **No em dashes** in UI text or docs; a hyphen at most.

## The shared contracts

The seams between modules, as the code has them now. Change one only on purpose, in its own commit, with this file
updated.

**C1, atomic writes** (`pomona/core/fsutil.py`). `atomic_write_bytes(path, data)`, `atomic_write_text`,
`atomic_write_json(path, obj, indent=1)` and `atomic_copy` write a temporary file beside the target
(`.<name>.<pid>.tmp`), flush and fsync it, then swap it in with `fsutil.replace`, which retries `os.replace` up to 5
times, 0.2 seconds apart, on `PermissionError` (a Windows sharing violation: an antivirus scan, Explorer's preview).
The temporary file is removed if anything fails. `write_new(path, data)` creates a file exclusively (`xb`) and
raises `FileExistsError` if it exists, for backups. Used for the MP3 write-back and restore, rules.json,
settings.json, state.json, queue.json, job reports, app.port, the tag backup manifest, the inbox's outbox and the
updater's files. Caches (the catalogue, the lyrics screen, cover thumbnails) are plain writes; the library snapshot
is written to a temporary file and renamed.

**C2, job ids and report names** (`pomona/jobs/model.py`). Each `Job` has:

- `id`: a counter from 1 for this run, used by the API, the window and the inbox.
- `uid`: `YYYYmmdd_HHMMSS_<6 hex>` (`jobs.new_uid()`, the time plus `secrets.token_hex(3)`), unique even for two
  jobs made in the same second, and sorted by time. `stamp` is its first 15 characters, for display.

Per-job paths built from the uid: `backups/ipod_backup_<uid>/`, `reports/<kind>_<uid>.json`,
`reports/tag_backups/<uid>/`, `work/send_<uid>/`, `work/replace_<uid>/`. A selection's staging copy and a preview's
copies use the run's id (`work/selection/<id>/`, `work/preview/<id>/`); they are removed when the job ends and
cleared before reuse. A replace's copy of the new file and every read-back copy live in the system's temporary
folder for the length of the job.

The report (`Job.report`) is the job's full view (`id`, `kind`, `title`, `state`, `verdict`, `error`, `created`,
`started`, `finished`, `tracks`, `log`, `result`, `params`) plus `app_version`, the version of Pomona that ran it
(`updater.current_version()`: the build's full version, such as 1.1.0-rc.1, or `__version__` from source). A job
that fails with anything but a `SyncError` also records its traceback in `result`.

**C3, tag backups and restore-tags** (`pomona/core/tagwriteback.py`, `pomona restore-tags`).

```
reports/tag_backups/<uid>/
  manifest.json                    {"version": 1, "files": [{"source", "renamed_to", "tagbak",
                                     "sha256_before", "sha256_after", "time"}, ...]}
  01_<folder name>/<file>.tagbak   one subfolder per album folder written back by the job
  02_<folder name>/...
```

A `.tagbak` holds a magic line (`POMONA-TAGBAK-1`), a JSON line (the file name, its new name if renamed, its source
path, size, SHA-256, audio SHA-256, and the lengths of the front and back tag blocks), then those tag bytes. The audio
is not stored: a restore rebuilds the file from the current audio and the saved tags, and checks both hashes.

`pomona restore-tags <job uid | backup folder | music folder> [--only FILE] [--into FOLDER] [--yes]` is a dry run
unless `--yes`. A music folder means the newest backup of each file written back from it. It skips any file whose
current SHA-256 isn't the manifest's `sha256_after` (it changed since the write-back), and a renamed file is renamed
back. `--into FOLDER` restores a flat backup made by 1.0.0 (`reports/tag_backup_<time>/`, no manifest).

**C4, the job kinds** (`pomona/jobs/model.py`, `pomona/jobs/kinds/__init__.py`).

- `jobs.DEVICE_KINDS` = refresh, send, replace, remove, renumber, fix_covers, flag_explicit;
  `jobs.LOCAL_KINDS` = preview, audit (frozensets).
- `kinds.DEVICE` and `kinds.LOCAL` map each kind to its code; a test checks they match the two sets.
- `Manager.submit` raises `ValueError` for a kind not in the set its job is for (device or local), and `run_now` for
  a kind in neither. `_restore_queue` skips and logs an unknown kind in `queue.json`.
- `CARRY_KINDS` (every device kind but refresh) are the ones saved to `queue.json`.
- The API and the inbox offer seven of them (`server.API_JOB_KINDS`, `inbox.JOB_KINDS`, kept in step by hand):
  renumber and audit are the command line's only.

Adding a kind: a module in `jobs/kinds/`, a line in `kinds/__init__.py`, the name in `DEVICE_KINDS` or
`LOCAL_KINDS`, and, if the API offers it, in both tuples above plus a title in `App.submit`.

**C5, the job registry** (`Manager`). The registry is `Manager._jobs`, behind an `RLock`. Read it only through
`list_jobs()` (a copy, oldest first), `get_job(id)`, or the `jobs` property (a copy of the dict). The server, the
updater's busy check, the close guard and the inbox all do. Finished jobs beyond the newest 200 (`KEEP_FINISHED`)
are dropped from memory; their reports stay on disk.

**C6, the token hand-off and the CSP** (`server.py`, `app.py`, `ui/app.js`): as described under "The window" and
"The local API". In short: the token travels only in the URL fragment to the window and in `app.port` to scripts;
requests must name the server as `127.0.0.1:<port>` or `localhost:<port>`; a POST carries no Origin or this
server's own; `/api/open` takes no Origin at all; every response sends the CSP and the other security headers. The
Edge fallback prints the window's URL to its console so it can be reopened, and never logs it.

**C7, the device simulator** (`tests/sim/`). `build_device(tmp_path, albums=[...])` returns a `SimDevice`: an
in-memory AFC tree, a real SQLite MediaLibrary built from `tests/fixtures/medialibrary_schema.sql` (DDL only), and a
scripted com.apple.atc service that checks the signature and applies `insert_track`, `update_track` and
`delete_track`. The fixture `sim_ipod(monkeypatch, tmp_path)` plugs one in through pymobiledevice3's entry points.
The full API is in [TESTING.md](TESTING.md). `pomona/fakeipod.py` loads it for fake mode in a source checkout.

**C8, regression tests** (`tests/test_regressions.py`). One test per verified defect of the 27 Nov 2026 review,
`test_defect_<n>_<slug>`. All eight pass now, so none carries its `xfail(strict=True)` marker any more. The same
strict-xfail pattern holds the gaps still open (see TESTING.md).

**Signed updates** (`pomona/updater.py`, `.github/workflows/release.yml`, [RELEASING.md](RELEASING.md)).

- Two minisign (Ed25519) public keys are built into the app. `PUBLIC_KEY`, the release key, is trusted everywhere.
  `STAGING_KEY` is trusted only by a copy on the staging channel, and only for a release candidate's tag (one with a
  pre-release part, `v1.2.0-rc.1`).
- The release workflow builds the installer and a draft release; the sign job signs it in the `release-signing`
  environment (the maintainer's approval) or, for a release candidate, `staging-signing` (no approval), and
  publishes it. The signature's trusted comment names the file and the tag.
- An installed copy checks GitHub's release list (with an ETag cache) at start-up and then every 4 hours on
  production or 5 minutes on staging (Settings can change it). Production takes full releases only; staging also
  takes release candidates. It never downgrades.
- A signature from an untrusted key, or for another file or tag, is refused before the installer is downloaded.
  The download (at most its listed size, and never over 300 MB) must match the release's SHA-256 and the
  signature. The signature is checked again right before the installer runs, so one swapped in the updates folder
  is refused and removed.
- The installer runs silently (`/VERYSILENT`) at the next start-up or when the user clicks the update button, never
  while a device job runs, and is given up after 2 failed tries. A copy run from source only reports what is
  available. The test-only variables `POMONA_UPDATE_TEST` (a source run installs as if it were installed) and
  `POMONA_UPDATE_REPO` (another repo's releases) are ignored by an installed copy.

## Where state lives

Everything belongs to the user's data folder: `%LOCALAPPDATA%\Pomona`, or `POMONA_DATA` when it is set (always set
it to a throwaway folder in tests and experiments). `config.py` creates the main folders at import. Code reads the
paths from `config` when it runs (`config.DATA / ...`), never as a copy taken at import, so tests can move them.

| Path | What it holds | Written by |
|---|---|---|
| `rules.json` | the user's tag rules: only the keys that differ from `pomona/default_rules.json`, including `library_roots` | Settings switches (`config.save_rule_switches`), or the user |
| `rules.json.bad` | a copy of a rules.json that doesn't parse; until it is fixed the defaults apply and Settings won't write | `config.user_rules` |
| `settings.json` | window settings: theme, sorting, auto-refresh, update channel and interval, the inbox switch | `config.save_settings` (each value checked first) |
| `state.json` | the cover-id high-water mark, so a cover id is never reused | `plan.art_id_allocator` |
| `queue.json` | iPod changes not yet run, carried over to the next start | `Manager._save_queue` |
| `backups/ipod_backup_<uid>/` | the database files pulled before each write (the newest 10 are kept) | `Ipod.__aenter__`, `config.prune_backups` |
| `reports/<kind>_<uid>.json` | one report per job, with `app_version` | `Job.report` |
| `reports/tag_backups/<uid>/` | the old tags of every file a job wrote back, and its manifest (contract C3); kept for good | `tagwriteback.write_back` |
| `snapshot/library.json` | the iPod's library as last read: what the window and `pomona list` show | `pipeline.snapshot` |
| `snapshot/db/` | the database files a plain read (`refresh`) pulls | `Ipod.__aenter__` for refresh |
| `work/` | working copies: `send_<uid>/`, `replace_<uid>/`, `selection/<id>/`, `preview/<id>/`; removed when the job ends unless a failed write-back needs them | `jobs/album.py`, `Manager._clean_up` |
| `cache/` | the catalogue's and the lyrics screen's answers (30 days; lyrics as counts only) | `catalog.get_json`, `lyricscheck.check` |
| `art/` | covers read off the iPod (`<token>.jpg`, 360 px) and list-row thumbnails (`<token>_s<size>.jpg`) | `library.ArtFetcher`, `App.art_file` |
| `updates/` | `releases.json` (the release list and its ETag), `<tag>/` (a downloaded installer, its signature, its install tries), `install_<tag>.log` | `updater.Updater` |
| `automation/inbox/`, `automation/outbox/` | inbox requests and their answers | the caller, `inbox.Inbox` |
| `app.port` | this run's port, token and process id | `server.serve` |
| `app.log` | the log: every module's lines, uncaught errors, slow requests; rotated at 1 MB, two old copies kept | `app._setup_logging` |
| `webview/`, `edge/` | the window's browser profile (pywebview), or the Edge fallback's | pywebview, Edge |

Nothing in the data folder belongs in git; `.gitignore` and the privacy scan keep backups, reports, snapshots,
work folders, state files and music out.
