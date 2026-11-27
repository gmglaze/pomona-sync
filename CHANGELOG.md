# Changelog

## 1.0.0 (unreleased)

First public version, renamed from its working title.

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
