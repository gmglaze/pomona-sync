# Pomona Music Sync

**Your MP3 albums onto your iPod touch, without iTunes, in one pass.**

Pomona is a small Windows app (with a command line) that loads albums straight into the iPod touch's own
Music app. There's no copy-sync-delete-copy-again routine. Every album is cleaned to one uniform set of tags
first, so it lands as a single album with its cover, track numbers and explicit flags right.

> Pomona is an independent project. It is not affiliated with, endorsed by or sponsored by Apple Inc.
> iPod, iPod touch, iPhone, iTunes and Apple are trademarks of Apple Inc., registered in the U.S. and other countries.
> Pomona contains no Apple code, binaries or keys.

## What it does

- **Drop an album, get one album.** Drag a folder (or a few songs) into the window. A review sheet shows,
  song by song, what will happen: *add*, *fix tags* (same audio, fixed in place, nothing re-sent), *replace*
  (new audio takes the old song's place and keeps its date added and plays), or *leave alone*. An album that
  old iTunes passes split into pieces is rebuilt as one.
- **One tag policy, every time.** Title, artist, album, album artist, track number (zero-padded), 4-digit year,
  genre, BPM, one front cover (at most 600x600) and the explicit flag are always set. Lyrics, composer and sort
  fields are kept when present. Everything else is removed: tracker and encoder junk, disc numbers,
  compilation flags, grouping, comments, ID3v1 and APE blocks. Files with no tags are filled from their filenames.
- **Explicit and clean versions.** EXPLICIT / CLEAN in the title and filename, the iPod's E badge set to match,
  and a clean edit replaces the explicit original (or the other way round) as a real audio swap.
- **Checks before it writes.** Official titles and explicit flags from Apple's public catalogue search, a missing
  cover fetched, and an optional lyrics screen that only *counts* strong words (lyrics are never stored or shown).
- **Library views.** Albums, Songs (sortable, with small covers) and Recently Added, read from the device's own
  database. *Needs attention* lists songs without covers, duplicate track numbers and leftover album records.
- **Safe by default.** Every write backs up the device's music database first, never moves the sync anchor,
  reads the device back and verifies. Jobs queue up and wait for the device; nothing is lost if it's unplugged.
  When a send verifies, the cleaned tags are written back into your files, with the old tags saved for an exact restore.
- **Three ways in.** The window, a command line (`pomona status`, `preview`, `send`, `replace`, `remove`, `audit`,
  `fix-tags`, ...), and a local API for automation (`pomona serve`).

## Requirements

| | |
|---|---|
| Windows | 10 or 11 |
| Apple's device driver | Apple Mobile Device Service, installed with iTunes or the Apple Devices app. Pomona uses it to talk to the device over USB. |
| The device | synced at least once by iTunes or Apple Devices (Pomona reuses the library identity that sync leaves), connected by USB, unlocked and trusted |
| While sending | quit iTunes (the app checks) |

**Tested on:** iPod touch (7th generation), iOS 15.8.8. Other models and iOS versions haven't been tested yet;
the sync protocol is the one iPhone uses too, so reports are welcome.

## Install

- **Installer:** download the latest `Pomona-Setup.exe` from [Releases](https://github.com/gmglaze/pomona-sync/releases/latest).
- **From source:** install Python 3.12 or newer, then double-click `Pomona.bat`. The first run creates a private
  environment in `%LOCALAPPDATA%\Pomona\venv`. `install_shortcuts.bat` adds Desktop, Start menu and Send to shortcuts.

## Your data

Everything Pomona keeps lives in `%LOCALAPPDATA%\Pomona`: your rule overrides (`rules.json`), settings, database
backups (newest 10), job reports and caches. Defaults are in [`pomona/default_rules.json`](pomona/default_rules.json);
your `rules.json` only needs the keys you want to change.

**Your music folders.** Pomona works with files inside the folders listed as `library_roots` in `rules.json`
(your Music folder if none are set), plus anything you pick, drop on the window or drop on the shortcut while it's
open. To send from another folder by name or from a script, add it to the list, for example
`"library_roots": ["D:\\Music", "C:\\Users\\you\\Music"]`.

Pomona looks up artist, album and title names in Apple's public iTunes Search API (catalogue titles, explicit flags,
covers) and in [lrclib.net](https://lrclib.net) (the word-count screen). Both can be switched off in Settings. Nothing
else leaves your computer. See [PRIVACY.md](PRIVACY.md).

## Automation

Scripts on this PC can drive Pomona through its local API: read the port and this run's token from `app.port` in
the data folder and send them in the `X-Token` header. Web pages can't, because they have no token and the API
refuses other sites' requests.

For a script or agent that can reach the data folder but not the API (an agent's shell in a VM, say), there is the
automation inbox. It is off until you turn on **Accept automation requests** in Settings. A request is a JSON file
in `automation\inbox\`, and the answer appears in `automation\outbox\`. Requests get the API's own checks: this
run's token (it changes at every start), job kinds only (no settings, updates or dialogs), files only inside your
music folders, and nothing older than 10 minutes. Each request runs once and shows in Activity marked
"(automation)". `tools/pomona_inbox.py` sends one and waits for the outcome; `pomona/inbox.py` describes the format.

The boundary is the same as for the API: anything that can read `app.port` and write the data folder can use it.
That means your Windows account, plus whatever you give access to that folder. The switch keeps the inbox closed
until you open it.

## Develop

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest
python -m mypy                              # the type check: strict on pomona/core (settings in pyproject.toml)
python tools/privacy_scan.py
set POMONA_FAKE=1 & python -m pomona ui     # test mode: imitates a device from your latest backup, sends nothing
```

`pip install pre-commit` and `pre-commit install`, once, make every commit run ruff, ruff format and the privacy
scan first, as CI does. The code was reformatted in one commit, which `git blame` skips after
`git config blame.ignoreRevsFile .git-blame-ignore-revs` (GitHub's blame view skips it already).

Branches: work happens on a session branch, merges into `stage` (the staging site and pre-releases), and `stage`
is promoted to `main` (production). See [docs/RELEASING.md](docs/RELEASING.md).

How the parts fit together is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), the ground rules for a change in
[CONTRIBUTING.md](CONTRIBUTING.md), and the test suite and the device simulator in [docs/TESTING.md](docs/TESTING.md).

```
pomona/core/       the engine (pomona.core): sync protocol, signing, tag policy, write-back, covers, catalogue
pomona/syncplan.py folder vs device album: add / fix tags / replace / keep / remove
pomona/jobs/       the one-at-a-time device queue (waits for the device, survives restarts), the one device
                   pipeline every job runs through, and a module per kind of job
pomona/server.py   local API on 127.0.0.1 with a token; app.py is the WebView2 window (pywebview)
pomona/ui/         the interface: HTML, CSS, JavaScript, no build step
site/              the download page (Cloudflare Pages)
```

## Credits and license

The sync session and its signing step are Python ports of [rustunes](https://github.com/fbiba/rustunes)
(MIT), an independent, reverse-engineered re-implementation of the sync protocol. Device access is through
[pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Pomona is free software under the [GNU General Public License v3.0](LICENSE). It comes with no warranty: keep your own
copy of your music.
