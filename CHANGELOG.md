# Changelog

## Unreleased

- On the command line, `flag-explicit`, `fix-covers`, `set-cover` and `renumber` are dry runs unless `--yes`, like
  every other command that changes the iPod or your files: without it they list what they would change, from the
  iPod's last read.
- A send reads each MP3 3 times instead of 10 to 11 (a preview once, a replace 3 times): the checks, the cleaner, the
  plan and the upload share one read, and the write-back still re-reads each source to catch changes. Peak memory
  for a large album is about one copy of it (at most 512 MiB) instead of two.
- Uploads to the iPod come from memory or are streamed in 4 MiB pieces, never read whole inside the device session.
- The catalogue and lyrics rate limits hold across threads (a lock and a monotonic clock), so two previews at once
  can't both send inside the gap.
- A damaged catalogue or lyrics cache entry is looked up again instead of failing the send or preview (before, a cut
  off lyrics cache file failed every send and preview for up to 30 days); cache entries are written crash-safe.
- Long file work in a device job (database pulls, write-back, a replace's checks, your cover images) runs off the
  event loop; the sync session no longer calls the deprecated `asyncio.get_event_loop()`.
- Development: docs/ARCHITECTURE.md (the layers, a send's data flow from folder to iPod, the sync protocol in
  summary, the invariants, the shared contracts and where state lives), CONTRIBUTING.md (the ground rules,
  condensed) and docs/TESTING.md (the suite and its fixtures, the device simulator and what it assumes, the strict
  xfails, the coverage gate), linked from README's "Develop". A test ties the inbox's job kinds to the API's.
- Development: CI's lint job runs mypy, strict on `pomona/core` and with mypy's default checks on the rest of the
  app (settings in `pyproject.toml`, mypy pinned in `requirements-dev.txt`). The data that passes between modules
  (folder tracks, iPod rows, plan actions, catalogue and lyrics results, the job view and others) is described once,
  as TypedDicts in `pomona/core/models.py`. Nothing changes at run time or in the JSON the window, the reports and
  the inbox receive.
- app.log names the module that wrote each line, and now records errors that used to pass in silence: a job that
  stops, a failed write-back, a cover that couldn't be fetched, a damaged APEv2 block left in a cleaned copy, an
  unreadable settings file, an inbox request file that couldn't be removed. Each job's report records the version of
  Pomona that ran it (`app_version`).
- Development: blind `except Exception` (BLE001), try/except/pass (S110) and SIM105 are on, with no file excused;
  every catch-all left says why on its line. A test checks that no log line carries the API token. 934 tests,
  coverage 93%.
- An update whose signature can't be right (a key this copy doesn't trust, or signed for another file or release) is
  refused before its installer is downloaded, and a download that failed its checksum or signature isn't fetched
  again until the release's files change. Before, such a release was downloaded in full every few minutes.
- A send now runs Apple's catalogue check, the lyrics screen and the tag cleaning before it connects to the iPod, so
  the iPod's connection isn't held while they run, and their lines come before "backup saved" in the job's log. A
  send that can't be prepared (a selected file missing, tags the cleaner refuses) stops before connecting, without
  taking a backup. A folder without a genre still gets the artist's usual genre as the iPod has it now.
- Development: `pomona/jobs.py` is now the `pomona/jobs/` package: the queue (`manager.py`), one device pipeline every
  iPod job runs through (back up, plan, send, read back, snapshot, check the anchor and the job's own checks;
  `pipeline.py`), and a small module per kind of job (`kinds/`). No function in it is above complexity 15 (the worst
  was 84), and no file is excused from the complexity rule any more. 883 tests, coverage 92.1%.
- The album check no longer crashes on a folder whose tracks carry different album names (KeyError 'collection')
  or on an unnumbered track whose lyrics have strong words (TypeError); the cleaner's own message, naming the
  problem, is what you see. A POST to the local API counts only on a path starting with /api/ (before, /api_settings
  acted as /api/settings; Host, Origin and the token were still required).
- Development: the longest functions are split into named steps, and nothing Pomona does changes. The command line
  has one function per subcommand. The local API makes every check (Host, Origin, token, body size, paths) in one
  place before a route runs, and its routes sit in two tables. The tag cleaner, the album decisions, the sync
  planner, the catalogue lookup and the window's start-up each read as a list of their steps. Ruff's complexity rule
  (C90) is on, at most 15; jobs.py is excused until its split lands. 863 tests, coverage 91.6%.
- Release candidates can be signed automatically with a separate staging key, which only copies on the staging
  channel trust and only for release candidates; releases still need the maintainer's approval and the release
  key. The signing step refuses a key that doesn't fit the tag.
- Development: the code is reformatted once with ruff format (line length 120), and `.git-blame-ignore-revs` lets
  `git blame` skip that commit. Lint is widened to ruff E, W, F, B, I, UP, RUF, SIM, PLE, PLW, ASYNC, PGH, PIE, T10
  and LOG, and CI also runs `ruff format --check`. Pre-commit hooks run ruff, ruff format and the privacy scan
  (README, "Develop"). The unused `tagclean.STRIP` list is gone. New tests cover the fix_covers fallback to Apple's
  cover, the `/api/art` cover file, the Settings switches and the `ui` and `serve` commands: 736 tests, coverage 90.5%.
- Updates are signed. An installed copy runs only an installer signed with the maintainer's release key (minisign),
  checked when it is downloaded and again right before it runs, as well as against its published SHA-256. Each
  release waits as a draft until the maintainer approves its signing on GitHub, so nothing is offered before then.
  Builds before this one take this release without a signature; from this one on, every update needs it.
- A file ending in two ID3v1 blocks (some tools leave an empty one in front of the one they add) no longer stops
  the send with "audio changed during tagging". Both count as tags, and the cleaned copy drops them all.
- An automation inbox, off until you turn on "Accept automation requests" in Settings. A script or agent that can
  reach Pomona's data folder but not its local API (Claude's shell on this PC, for one) can send jobs as files and
  read the outcome. Each request gets the API's own checks (this run's token, job kinds only, your music folders
  only, at most 10 minutes old), runs once and is marked "(automation)" in Activity. tools/pomona_inbox.py sends
  one and waits for the result.
- Sending a CLEAN version over its explicit original (or back) always re-sends the audio, even when the two
  files are the same size. A clean edit re-encoded at the same bit rate can be, and before this the explicit audio
  could have stayed on the iPod under the CLEAN title. (rc.3 also asked a same-size song to have the same length,
  which split renumbered songs that iTunes had synced into an add and a remove, losing their plays: their lengths on
  the iPod can be seconds off. rc.5 drops that; a preview caught it before anything was sent.)
- Mark explicit and Fix covers leave alone the songs this computer didn't sync (bought or added on the iPod), and
  say how many. Before, Mark explicit sent them with an id that names no song and read CHECK on every run.
- Fake mode (POMONA_FAKE=1) works without a backup in a source checkout: a simulated iPod with a few made-up albums
  stands in, and changes apply. With a real backup it still imitates that iPod and changes nothing. An installed
  build never loads the simulator.
- Development: a device simulator (tests/sim) built from a real iPod touch's database schema. Every device job
  (refresh, send, replace, remove, renumber, fix_covers, flag_explicit) and the command line now run end to end in
  CI and must reach PASS, and the checks that stop a job before it writes are tested too. Of the four problems it
  found, two are fixed (above), one is closed for the clean-edit case that matters (above), and the staging cleanup
  and the cover reader's connection wait for the device session work. 630 tests; coverage 89%, gate raised to 85%.
- Cover art from Apple's catalogue is fetched only from https addresses.
- Python 3.12 is now the lowest supported version for running from source (Pomona.bat checks it).
- Development: every GitHub Action is pinned to a commit, and each CI job gets only the permissions it needs; only
  the release job may write. The installer is built only from a hashed lock file (requirements-lock.txt, Windows,
  Python 3.12), with Inno Setup 6.7.4 pinned by SHA-256, and CI's Windows build installs the same lock on every push.
  CI adds CodeQL (Python and JavaScript), bandit and pip-audit, and runs the tests on Python 3.12 and 3.13 on
  Windows and Linux. Dependabot proposes weekly grouped updates.
- The window gets the API token in its address fragment (#t=), which is never sent to the server; the token is in
  no page or log any more (defect 2). Every response sends a strict Content-Security-Policy: scripts only from the
  app's own files, no inline script, event handlers or eval, images only from the app or data: URLs, no framing
  (defect 7). Inline style attributes are still allowed (the song list positions its rows with them).
- The API uses files and folders only inside your music folders (`library_roots` in rules.json, or your Music
  folder), or ones you picked, dropped on the window or on the shortcut in this run. Anything else is refused with
  a message naming the folder.
- An MP3 whose stray bytes before the audio happen to look like a frame header is now read correctly: the reader
  only locks on where a second frame follows. Before, such a file could reach the iPod with the wrong format,
  sample rate and channel count.
- Development: unit tests for the engine's pure logic (rustunes' signing vectors, synthetic MP3s for every frame
  layout built by tools/make_fixtures.py, catalogue and lyrics responses shaped like the real ones, album decisions,
  tag-cleaner and write-back edges, the sync planner's pairing rules). 541 tests; coverage 66%, gate raised to 60%.

## 1.1.0 (on staging as 1.1.0-rc.1, 28 Nov 2026)

Development: every push now runs ruff, the tests with a coverage gate (55%, up from 31% before these fixes, raised at each review gate),
and the full Windows build with the exe's selfcheck, so a module the build leaves out shows up before a release.
The release and the check share tools/build_exe.py, which lists the core modules itself.
The engine is now a real subpackage, `pomona.core` (`from pomona.core import plan`), instead of flat modules
found through a sys.path insert, so its module names can't clash with other installed packages.

- A title whose only change is a space removed from the end now reaches the iPod; before, the update was
  skipped and the album's send ended with CHECK.

Fixes from the 27 Nov code review (see tests/test_regressions.py):

- The local API only answers requests addressed to its own name (127.0.0.1 or localhost and its port), so a web
  page that points its own domain at your computer (DNS rebinding) can't read the window or use the API, and a
  POST from any other page's origin is refused (defect 2). Every response sends security headers, so no other page
  can frame the window (defect 7). Settings are checked before they're saved (the theme is one of the five), and
  the page never shows a stored value as markup (defect 4). Request bodies are capped at 1 MB.
- `pomona serve` uses a random port unless --port is given; the port and token are in app.port.
- Tag backups are never overwritten and restore exactly (defects 1 and 6). Every job has its own id, so two
  albums dropped together no longer share a backup, report or working folder. A job's old tags go to
  reports\tag_backups\<job id>\, one subfolder per album folder, with a manifest of every file and its SHA-256
  before and after. New command: `pomona restore-tags <job id | backup folder | music folder> [--only FILE]
  [--yes]`, a dry run unless --yes, which refuses any file that changed since its write-back (`--into FOLDER`
  restores a backup made by 1.0.0).
- Your MP3s are never left half-written: each tag write-back goes to a temporary file beside the original and is
  swapped in, retried if another program has the file open for a moment. If a write fails part-way, the files
  already done are listed and stay restorable. The app's own files (settings, rules, the job queue, reports, the
  cover-id counter) are written the same way.
- A rules.json that doesn't parse (one stray comma) is no longer silently ignored and then erased (defect 5): the
  window says so, a copy is kept as rules.json.bad, and Settings won't write over it until it's fixed.
- The job worker can't be stopped by one bad job any more: an unknown job kind is refused when it is queued, an
  old queue.json entry the app can't read is skipped, and an error outside a job is logged while the queue
  carries on (defect 3). The job list is read through a locked copy, so the window's status poll can no longer
  fail while jobs are being added (defect 8). Finished jobs beyond the newest 200 are dropped from memory.
- A job's working copies are removed when it ends, including a full copy of every album sent, unless a failed
  write-back still needs them. The "is iTunes open?" check is kept for 5 seconds instead of starting a Windows
  process on every status poll.

## 1.0.0 (27 Nov 2026)

First public version, renamed from its working title. Promoted from 1.0.0-rc.7, which ran on the maintainer's
PC (self-updated from rc.5, read a 12,800-song library with PASS).

1.0.0-rc.7 (rc.6 was built but not published: its smoke test looked for the selfcheck report in the wrong folder):

- The full version (for example v1.0.0-rc.6) shows under the name in the sidebar and in app.log.
- A smaller build: libraries the app never loads (video codecs, an interactive Python shell and its code-completion
  data) are left out, so the installer is smaller and updates install faster. The release build now runs
  `Pomona.exe selfcheck`, which imports everything the app needs, and refuses to publish a build that misses one.

1.0.0-rc.5: the same code as rc.4, published so an installed rc.4 can prove that it updates itself.

New in 1.0.0-rc.4:

- Automatic updates from GitHub Releases: checked at start-up and then every 4 hours (production) or 5 minutes
  (staging), downloaded in the background and verified against the published SHA-256, installed silently at the next
  start-up or when you click the update button. Never during a sync. Settings: release channel, how often to check,
  Check now.
- Each release publishes Pomona-Setup.exe.sha256 next to the installer; each build knows its full version.

Staging fixes in 1.0.0-rc.3:

- rc.2 would not start (a window set-up function was deleted by mistake). Restored, and two new checks would have
  caught it: a code check in CI for undefined names, and a test that starts the window code with a stand-in for pywebview.

Staging fixes in 1.0.0-rc.2:

- Drag and drop no longer freezes the installed window: only the drop itself is handed to the desktop shell, from the
  drop overlay, instead of every drag event with the whole page attached. The overlay hides itself if a drag ends
  outside the window, and Esc closes it. It now says "Drop album folders or songs here".
- The installer recognises the Microsoft Store versions of iTunes and Apple Devices.
- Closing the window ends the app (nothing keeps running in the background).
- app.log records pywebview's messages, uncaught errors, slow requests and start-up details.

- Album sync without iTunes, in one pass: add, fix tags in place, replace audio (keeping date added and plays),
  remove; split albums rebuilt as one; partial selections leave the album's other songs alone.
- Tag policy v2 (an allowlist): the supported set is always populated, everything else removed; lyrics, composer
  and sort fields kept when present; untagged files filled from their filenames; covers at most 600x600.
- Explicit and clean handling: EXPLICIT / CLEAN in title and filename, the device's E flag, clean edits replace
  explicit originals as real audio swaps.
- Apple catalogue check, missing covers, the lyrics word-count screen.
- Window: Albums, Songs (track number column, small covers, remembered sort), Recently Added, Needs attention,
  Import (songs or album folders), multi-select drag and drop, Activity with live song counts, themed title bar,
  its own taskbar identity.
- Job queue that waits for the device and survives restarts; cancel queued jobs.
- Command line: status, list, preview, send, replace, remove, audit, fix-tags, flag-explicit, fix-covers,
  set-cover, renumber, remove-duplicates; local API (`pomona serve`).
- User data, rule overrides and settings in `%LOCALAPPDATA%\Pomona`; defaults in `pomona/default_rules.json`.
