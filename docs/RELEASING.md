# Branches, staging and releases

```
session/<date>-<topic>  ->  stage  ->  main
        (CI)               (CI, staging site,      (CI, production site,
                            pre-releases)           releases)
```

- **Session branches.** Each piece of work happens on its own branch, `session/YYYYMMDD-topic`. Every push runs CI:
  the tests on Windows and Linux, an import check, and the privacy scan.
- **stage.** Session branches merge into `stage` by pull request once CI is green. Cloudflare Pages publishes the
  `site/` folder from `stage` as the staging site. A tag like `v1.1.0-rc.1` on `stage` builds the installer and
  publishes a GitHub **pre-release**, which the staging site offers.
- **main.** `stage` is promoted to `main` by pull request. Cloudflare Pages publishes `main` as the production site.
  A tag like `v1.1.0` on `main` builds the installer and publishes the GitHub **release** that the production
  site's download button points at (`/releases/latest/download/Pomona-Setup.exe`, so the page needs no edit per release).
- **Version.** `pomona/__init__.py` holds `__version__`; the release workflow refuses a tag that doesn't match it.
  Add the release's notes to `CHANGELOG.md` in the same pull request.

## Privacy gate

`tools/privacy_scan.py` runs in CI and before every push. It refuses device database copies, tag backups, music
files (only the silent test fixture is allowed), files over 2 MB, Windows user paths, e-mail addresses and token-shaped
secrets. A maintainer can add private patterns of their own in a file outside the repo, named by
`POMONA_PRIVATE_PATTERNS`, so the repo never contains the words it guards against.
