# Branches, staging and releases

```
session/<date>-<topic>  ->  stage  ->  main
        (CI)               (CI, staging site,      (CI, production site,
                            pre-releases)           releases)
```

- **Session branches.** Each piece of work happens on its own branch, `session/YYYYMMDD-topic`. Every push runs CI:
  the privacy scan, the code check, ruff, mypy and bandit, the tests (Python 3.12 and 3.13 on Windows and Linux, with
  the coverage gate), pip-audit of the lock file, and the Windows build from the lock file. CodeQL scans pushes to
  `stage` and `main`, pull requests, and the whole repo once a week.
- **stage.** Session branches merge into `stage` by pull request once CI is green. Cloudflare Pages publishes the
  `site/` folder from `stage` as the staging site. A tag like `v1.1.0-rc.1` on `stage` builds the installer and
  publishes a GitHub **pre-release**, which the staging site offers.
- **main.** `stage` is promoted to `main` by pull request. Cloudflare Pages publishes `main` as the production site.
  A tag like `v1.1.0` on `main` builds the installer and publishes the GitHub **release** that the production
  site's download button points at (`/releases/latest/download/Pomona-Setup.exe`, so the page needs no edit per release).
- **Version.** `pomona/__init__.py` holds `__version__`; the release workflow refuses a tag that doesn't match it.
  Add the release's notes to `CHANGELOG.md` in the same pull request.

## Signed releases

Installed copies run only an installer signed with a Pomona key (minisign, Ed25519). The app holds only the public
halves, so a release that anyone else publishes, even with the repository's own token, is never installed.

- **Two keys.** The release key (`PUBLIC_KEY` in `pomona/updater.py`) signs releases and is trusted everywhere. The
  staging key (`STAGING_KEY`) signs release candidates automatically and is trusted only by a copy on the staging
  channel, and only for a release candidate's tag (one with a pre-release part, `v1.2.0-rc.1`). A leaked staging key
  can never reach a production copy or sign a release.
- **A release (`v1.2.0`) stops for approval.** The build job tests and builds the installer and makes a **draft**
  release. The sign job runs in the `release-signing` environment, which needs the maintainer's approval (GitHub
  Actions or GitHub Mobile: the run's **Review deployments**, then **Approve**). Approve only a run for a tag you
  pushed yourself.
- **A release candidate (`v1.2.0-rc.1`) is signed without approval**, in the `staging-signing` environment.
- **In both,** the sign job checks the installer's hash against the build's and refuses a key that doesn't fit the
  tag (a release key pasted into `staging-signing` is refused, not used). It signs, verifies the signature with the
  keys built into the app, uploads `Pomona-Setup.exe.minisig` and publishes the release. Until then nothing is offered.
- **The environments.**
  - `release-signing`: the maintainer as required reviewer (self-review allowed), tags matching `v*`, secret
    `MINISIGN_SECRET_KEY` (the two lines of the release key file).
  - `staging-signing`: no reviewers, tags matching `v*-rc.*`, secret `MINISIGN_STAGING_KEY`.
- **The keys** were made with `tools/gen_signing_key.py` and are kept off synced and shared folders. A lost or
  replaced release key locks every installed copy out of updates until it is reinstalled by hand from a build with
  the new `PUBLIC_KEY`, so it has an offline backup and a new one is a last resort (a leaked key, for one). A lost
  staging key is simply replaced: a release signed with the release key can carry the new `STAGING_KEY`.
- **Checking a release by hand:** `minisign -Vm Pomona-Setup.exe -P <key>` shows the trusted comment, which names
  the file and the tag it was signed for.

## Privacy gate

`tools/privacy_scan.py` runs in CI and before every push. It refuses device database copies, tag backups, music
files (only the silent test fixture is allowed), files over 2 MB, Windows user paths, e-mail addresses and token-shaped
secrets. A maintainer can add private patterns of their own in a file outside the repo, named by
`POMONA_PRIVATE_PATTERNS`, so the repo never contains the words it guards against.

## The lock file

The release build installs only what `requirements-lock.txt` lists: every package, at an exact version, with the
SHA-256 of each file PyPI may serve for it, resolved for Windows and Python 3.12. It comes from
`requirements-build.txt` (the app's `requirements.txt` plus PyInstaller, and pyflakes and pytest for the release's
own checks). The release workflow and CI's Windows build install it with `--require-hashes` and
`--build-constraint requirements-lock.txt`, so the setuptools that builds the one package PyPI has no wheel for is
pinned and hash-checked too. `--build-constraint` needs pip 25.3 or later, which is why both workflows set
`pip-version` on setup-python.

Refresh it after changing `requirements.txt` or `requirements-build.txt`, when pip-audit in CI reports a locked
version, and before a release, so the installer ships current fixes:

```
pip install uv
uv pip compile requirements-build.txt --python-platform windows --python-version 3.12 --generate-hashes -o requirements-lock.txt --upgrade
```

Without `--upgrade`, uv keeps every pin that still fits and changes only what it must. Commit the result on a
session branch; CI's build job proves on Windows that it installs and builds. Dependabot leaves this file alone (it
would bump pins one at a time without resolving them together); it covers the GitHub Actions, the dev tools in
`requirements-dev.txt` and the ranges in `requirements.txt`. When refreshing, also move `pip-version` in both
workflows to the current pip.

**Inno Setup** is pinned in `release.yml` (`INNO_VERSION` and `INNO_SHA256`) instead of using the runner image's
copy, whose version moves with the image. To move it on: download `innosetup-<version>.exe` from
[jrsoftware/issrc releases](https://github.com/jrsoftware/issrc/releases), check on Windows that
`Get-AuthenticodeSignature` says `Valid` and names the Inno Setup publisher (Pyrsys B.V. for 6.7.4), then put the
version and the `Get-FileHash` SHA-256 in both variables. Inno Setup 7 names its downloads differently
(`innosetup-<version>-x64.exe`) and needs `installer/pomona.iss` checked, so moving to it is a change of its own.
