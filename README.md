# Pomona Music Sync

**Your MP3 albums onto your iPod touch, without iTunes, in one pass.**

Pomona is a small Windows app (with a command line) that loads albums straight into the iPod touch's own
Music app. There's no copy-sync-delete-copy-again routine. Every album is cleaned to one uniform set of tags
first, so it lands as a single album with its cover, track numbers and explicit flags right.

> Pomona is an independent project. It is not affiliated with, endorsed by or sponsored by Apple Inc.
> iPod, iPod touch, iPhone, iTunes and Apple are trademarks of Apple Inc., registered in the U.S. and other countries.
> Pomona contains no Apple code, binaries or keys.

## Install

- **Installer:** download the latest `Pomona-Setup.exe` from [pomona-sync.pages.dev](https://pomona-sync.pages.dev) or [Releases](https://github.com/gmglaze/pomona-sync/releases/latest).
- **From source:** install Python 3.14 or newer, then double-click `Pomona.bat`. The first run creates a private
  environment in `%LOCALAPPDATA%\Pomona\venv`. `install_shortcuts.bat` adds Desktop, Start menu and Send to shortcuts.

| | |
|---|---|
| Windows | 10 or 11 |
| Apple's device driver | Apple Mobile Device Service, installed with iTunes or the Apple Devices app. Pomona uses it to talk to the device over USB. |
| The device | synced at least once by iTunes or Apple Devices (Pomona reuses the library identity that sync leaves), connected by USB, unlocked and trusted |
| While sending | quit iTunes (the app checks) |

**Tested on:** iPod touch (7th generation), iOS 15.8.8. Other models and iOS versions haven't been tested yet;
the sync protocol is the one iPhone uses too, so reports are welcome.

## Docs

The docs are HTML pages in `docs/`. Open them in a browser from a clone or a download: github.com shows `.html`
files as source.

- [Docs home](docs/index.html): every page, one line each
- [Architecture](docs/architecture.html): what Pomona does, the layers, a send from folder to iPod, the sync
  protocol, the invariants, the shared contracts, your data folder and music folders, automation
- [Explicit plugin design](docs/explicit-plugin-design.html): phase 1 design for moving explicit content into a
  bundled plugin (2 Dec 2026, a proposal)
- [Testing](docs/testing.html): the suite, its fixtures, the device simulator, the coverage gate
- [Releasing](docs/releasing.html): branches, staging, signed releases, the lock file
- [Contributing](docs/contributing.html): the ground rules for a change, setting up a clone, the checks
- [Privacy](docs/privacy.html): what leaves your computer, and what is planned
- [Changelog](docs/changelog.html): what changed in each version
- [Third-party notices](docs/third-party-notices.html): rustunes, the libraries, their licenses

## License

Pomona is free software under the [GNU General Public License v3.0](LICENSE). It comes with no warranty: keep your own
copy of your music. Its sync session is a Python port of [rustunes](https://github.com/fbiba/rustunes) (MIT), and it
reaches the device through [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0).
