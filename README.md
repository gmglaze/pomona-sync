# Pomona Music Sync

**Your MP3 albums onto your iPod touch, without iTunes, in one pass.**

Pomona is a Windows app (with a command line) that loads albums straight into the iPod touch's own Music app.
There's no copy-sync-delete-copy-again routine. Every album is cleaned to one uniform set of tags first, so it lands
as a single album with its cover, track numbers and explicit flags right, and Pomona keeps looking after it there.

[Website and download](https://pomona-sync.pages.dev) · [Developer docs](https://pomona-sync.pages.dev/docs/) ·
[AI in Pomona](https://pomona-sync.pages.dev/docs/ai.html) · [Changelog](https://pomona-sync.pages.dev/docs/changelog.html)

> Pomona is an independent project. It is not affiliated with, endorsed by or sponsored by Apple Inc.
> iPod, iPod touch, iPhone, iTunes and Apple are trademarks of Apple Inc., registered in the U.S. and other countries.
> Pomona contains no Apple code, binaries or keys.

## What it does

- **One album, first time.** An album lands as one album with its cover and track order; one that iTunes split into
  pieces is rebuilt as one.
- **One tag policy.** Official titles from Apple's public catalogue, zero-padded track numbers, a four-digit year, a
  genre and one 600 by 600 cover; tracker junk, disc numbers and compilation flags removed.
- **Hands off.** Drop albums, zips or songs on the window and walk away: they go onto the iPod unless something needs
  you, and History shows what every import changed, song by song.
- **Every iPod its own.** Several iPods, each with its own library, history and rules; over USB or the home Wi-Fi.
- **Fix in place.** Better tags on the same audio are fixed on the iPod without sending it again; a replaced song keeps
  its plays and date added. Cleanup finds missing covers, duplicates, wrong explicit flags and songs that can't play.
- **Safe by default.** A backup of the iPod's music database before every write and a read-back check after; your
  files only get their cleaned tags, with the old ones kept.
- **Signed updates.** One click, and only a release signed with the project's key is installed.

### Plugins

Features only some people want are plugins, each off until switched on in Settings, Plugins:

| Plugin | What it does |
|---|---|
| **Explicit content** | Finds explicit words in songs and makes clean versions: published lyrics, speech recognition and stem separation, with every edit approved by ear. Scans can run on a home server, set up from Pomona. *One of the two places Pomona uses AI* (below). |
| **Tag cleanup** | Titles a new import leaves with an underscore Pomona can't settle, with the likely characters to pick from. |
| **Archive** | Copies every finished album to a NAS, into artist or genre folders, checked file by file, and shows what only the archive has in Albums and Songs, with a button to import it. |
| **Convert to MP3** | FLAC, WAV, M4A and other formats converted to 320 kbps MP3 albums, then imported. |
| **Phone sync** | Chosen folders kept on Android phones over USB. |
| **AI album matching** | Claude decides which Apple Music album each album you import is, edition included, where the rules might miss it or pick the wrong one (off until switched on; your own API key and your agreement to what is sent). *The second place Pomona uses AI* (below). |

## AI in Pomona

AI is used in two places, both plugins you switch on yourself. The **Explicit content** plugin runs on your own computers, never in a cloud AI service:

- **Whisper** speech recognition (via faster-whisper) hears the words: a fast model listens to the whole song twice,
  and a larger one re-reads around each candidate.
- **Demucs** source separation splits the voice from the music, to place each word to the millisecond and to edit the
  voice while the music plays on.
- **Rules and a person decide.** The models never decide: Pomona aligns what they heard with the song's published
  lyrics, a table of rules settles each candidate, and you listen to each word and approve how it is cleaned.

The **Auto-import** plugin, off for a new install and switched on once for an install that already used the incoming
folder, lists the albums waiting in your incoming folder under Ready to import in Activity, checks them against Apple's
catalogue, and files each finished album into your done folder. Without it, drag and drop, Import and the command line
import albums just the same.

The **AI album matching** plugin, off until you switch it on, asks Claude (through Anthropic's API, with your own key
and only after you have agreed to what is sent) which Apple Music album an album you import is, edition included, for
every import, from any way to import, and for Ready to import: Claude Haiku answers with how sure it is, and Claude
Sonnet decides the albums Haiku is unsure of. It was tested on 208 real albums before it was allowed to decide on its
own; each decision shows its reason and who made it, one click undoes it, and a monthly spending limit caps its cost.
Pomona works fully without it. A local model was tried and is not good enough yet (see the AI page).

The page [AI in Pomona](https://pomona-sync.pages.dev/docs/ai.html) covers the models, how they were evaluated and
refined against real songs, how scans were made faster (a model cascade, reuse, a home server), and the move to a GPU.
It also covers how Pomona itself was built: with Claude Code, an AI coding agent, as a pair programmer, inside CI,
tests, a coverage gate and releases the owner signs.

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
| The audio scan (optional) | Settings, Explicit content, Set up audio scan installs it on this PC; or Set up a home server makes a folder that installs it on another Windows computer at home. [The guide](https://pomona-sync.pages.dev/home-server.html) |

**Tested on:** iPod touch (7th generation), iOS 15.8.8. Other models and iOS versions haven't been tested yet;
the sync protocol is the one iPhone uses too, so reports are welcome.

## Docs

The developer docs are published at [pomona-sync.pages.dev/docs](https://pomona-sync.pages.dev/docs/), and kept as
plain HTML pages in `docs/` (github.com shows `.html` files as source, so read them on the website or from a clone).

- [Docs home](https://pomona-sync.pages.dev/docs/index.html): every page, one line each
- [Architecture](https://pomona-sync.pages.dev/docs/architecture.html): the layers, a send from folder to iPod, the sync
  protocol, the plugins, the explicit-content pipeline, the invariants, the shared contracts, where state lives
- [AI in Pomona](https://pomona-sync.pages.dev/docs/ai.html): where AI is used and where it isn't, the models, their
  evaluation and refinement, performance, the GPU plan, and how Pomona was built with an AI coding agent
- [Explicit plugin design](https://pomona-sync.pages.dev/docs/explicit-plugin-design.html): the design (2 Dec 2026)
  that made explicit content a plugin, built in 1.9.0, kept as the record
- [Testing](https://pomona-sync.pages.dev/docs/testing.html): the suite, its fixtures, the device simulator, the coverage gate
- [Releasing](https://pomona-sync.pages.dev/docs/releasing.html): branches, staging, signed releases, the lock file
- [Contributing](https://pomona-sync.pages.dev/docs/contributing.html): the ground rules for a change, setting up a clone, the checks
- [Privacy](https://pomona-sync.pages.dev/docs/privacy.html): what leaves your computer, where in the code, and the switch for each
- [Changelog](https://pomona-sync.pages.dev/docs/changelog.html): what changed in each version
- [Third-party notices](https://pomona-sync.pages.dev/docs/third-party-notices.html): rustunes, the libraries, the models, their licenses

## License

Pomona is free software under the [GNU General Public License v3.0](LICENSE). It comes with no warranty: keep your own
copy of your music. Its sync session is a Python port of [rustunes](https://github.com/fbiba/rustunes) (MIT), and it
reaches the device through [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0).
