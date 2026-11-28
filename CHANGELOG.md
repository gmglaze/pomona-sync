# Changelog

## Unreleased

Fixes from the 27 Nov code review (see tests/test_regressions.py):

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
