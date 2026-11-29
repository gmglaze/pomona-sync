# Contributing to Pomona

The ground rules for any change, by a person or by an agent session. Read
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first for how the parts fit together, and
[docs/TESTING.md](docs/TESTING.md) for the test suite and the device simulator.

Pomona writes to people's iPods and to their music files, so most rules here protect one of those two.

## Branches, tags and releases

```
session/YYYYMMDD-<topic>   ->   stage   ->   main
```

- **Work on a session branch** made from the latest `stage`: `session/YYYYMMDD-<topic>`, or
  `session/YYYYMMDD-wpN-<slug>` for a work package of the review plan (`session/20261129-wp16-docs`). One package,
  one branch, one pull request into `stage`.
- **Rebase on `stage`** before asking for a review. Never force-push `stage` or `main`.
- **`stage` is promoted to `main`** by pull request. `stage` feeds the staging site and pre-releases, `main` the
  production site and releases ([docs/RELEASING.md](docs/RELEASING.md)).
- **Tags and releases are the maintainer's.** A tag `v1.2.0-rc.N` on `stage` publishes a pre-release (signed
  automatically with the staging key); a tag `v1.2.0` on `main` publishes a release, which waits for the maintainer's
  approval of its signing. The tag must match `__version__` in `pomona/__init__.py`. Only the maintainer, or a
  session the maintainer has asked in so many words, pushes a tag, and only after the maintainer says go.
- **In a session with several agents**, each agent commits to its own branch in its own worktree and does not push,
  merge, tag or release. The coordinating session reviews each branch and merges it.

## The checks every change must pass

CI runs all of these on every push to a session branch, `stage` or `main`, and on pull requests
(`.github/workflows/ci.yml`). Run them locally first, with a throwaway data folder:

```
pip install -r requirements.txt -r requirements-dev.txt
export POMONA_DATA=/tmp/pomona-dev          # Windows: set POMONA_DATA=%TEMP%\pomona-dev

python tools/privacy_scan.py                # nothing personal in the repo (see Privacy below)
python tools/check_code.py                  # undefined names and similar mistakes (pyflakes)
python -m ruff check pomona tools tests     # the lint rules in pyproject.toml
python -m ruff format --check pomona tools tests
python -m mypy                              # strict on pomona/core, the default checks on the rest
python -m bandit -c pyproject.toml -r pomona -q
python -m pytest -q --cov=pomona --cov-branch --cov-report=term   # the coverage gate is in pyproject.toml
```

CI also runs pip-audit on `requirements-lock.txt`, the tests on Windows and Linux with Python 3.12 and 3.13, the
Windows build from the lock file with the built exe's selfcheck, and CodeQL (on `stage`, `main` and pull requests).

**Pre-commit hooks.** `pip install pre-commit`, then `pre-commit install`, once per clone. Every commit then runs
ruff and ruff format on the Python files it touches and the privacy scan over the whole repo, as CI does;
`pre-commit run --all-files` runs them on everything. The ruff in `.pre-commit-config.yaml` is pinned to the same
version as in `requirements-dev.txt` (`tests/test_lint_config.py` checks it): bump both together.

What the lint rules ask of new code (the reasons are in `pyproject.toml`):

- No function above complexity 15 (ruff C90), and no file excused. Split a long function into named steps.
- No blind `except Exception` and no `try/except/pass`. Catch what can really happen, and log it. Where catching
  everything is right (a worker that must not die, an optional online check, a device or Win32 call), the line says
  why: `# noqa: BLE001 - <why>`, or `# broad on purpose: <why>` when the handler logs the traceback.
  `tests/test_logging.py` checks each reason, and refuses `contextlib.suppress(Exception)`.
- One logger per module, `log = logging.getLogger(__name__)`, with no handler of its own.
- Lines of at most 120 characters, as `ruff format` writes them.

The code must work on Windows: build paths with `pathlib`, write files through `pomona/core/fsutil.py` (it retries
the swap when another program holds the file for a moment), and keep `.bat` and `.cmd` files in CRLF
(`.gitattributes`).

## How to make a change

- **Write the failing test first**, then the change that makes it pass. A known problem that isn't fixed yet gets a
  test marked `@pytest.mark.xfail(strict=True, reason="WPn: what is wrong")`; the change that fixes it removes the
  marker (strict makes an unexpected pass fail CI). See [docs/TESTING.md](docs/TESTING.md).
- **A refactor changes no behaviour, and proves it**: existing tests stay as they were, and a seeded comparison of
  the old and new code on many inputs gives identical results (TESTING.md, "Proving behaviour unchanged").
- **Keep each commit focused**, with a message that says why, in plain, specific English.
- **No em dashes** in UI text, docs or commit messages. Use a hyphen, or rewrite the sentence.
- **Add a CHANGELOG line** under "Unreleased" for each change: what a user notices, in plain words, or a line
  starting "Development:" for a change only developers see. In a session with several agents, an agent puts its
  lines in its report instead, and the coordinating session adds them.
- **Don't lower the coverage gate** (`fail_under` in `pyproject.toml`). It is only ever raised, by the coordinating
  session or the maintainer.

## Privacy

The repository is public. It must never hold anything from the maintainer's own library or computer.

- No names of real albums, songs, artists, folders or devices from anyone's library: not in code, tests, fixtures,
  docs or commit messages. Use made-up ones: "Example Artist", "Album One", "First Song", "Simulated iPod".
- No home-folder paths, no device identifiers (serials, UDIDs), no iPod database contents. Schemas are fine: the
  simulator's `tests/fixtures/medialibrary_schema.sql` is DDL only.
- No music. The only MP3 in the repo is the silent fixture `tests/fixtures/silence.mp3`; tests build everything else
  from it, or frame by frame with `tools/make_fixtures.py`.
- Lyrics are never stored, shown or logged, in the app or in tests.
- `tools/privacy_scan.py` refuses device database copies, tag backups, music files, files over 2 MB, Windows user
  paths and home-folder paths, e-mail addresses and token-shaped secrets. The maintainer keeps extra private
  patterns (one regular expression per line) in a file outside the repo, named by the environment variable
  `POMONA_PRIVATE_PATTERNS`, so the repo never contains the words it guards against. Set it when you have that file.
  Never print, copy or commit its contents.

## One writer per hot file

Some files are where most changes land, and two branches changing them at once conflict line by line. The
coordinating session (or the maintainer) gives each work package the files it may change. While a branch is open,
nobody else writes the hot files it holds; a change needed elsewhere is the smallest one possible, in its own
commit, explained in the report.

| Hot file | Why it's hot, and how to change it |
|---|---|
| `pomona/jobs/manager.py`, `pipeline.py`, `album.py`, `model.py` | the queue, the one device pipeline and the job model: every device job depends on them. A new kind of job is a new file in `pomona/jobs/kinds/` and one line in `kinds/__init__.py` (ARCHITECTURE.md, C4) |
| `pomona/server.py` | the local API's checks and route tables. A new route goes into `GET_ROUTES` or `POST_ROUTES`, never past the checks |
| `pomona/config.py` | the data folder, rules and settings that every module reads |
| `pomona/cli.py` | one function per subcommand |
| `pomona/app.py` | the desktop shell's start-up, the token hand-off, the updater's busy check |
| `pomona/updater.py`, `.github/workflows/release.yml` | signed updates: a mistake here can install the wrong thing on every copy |
| `pomona/core/atcsync.py`, `pomona/core/ipodsession.py` | the device session: a change needs a check on a real iPod, not only the simulator |
| `pomona/core/tagclean.py`, `pomona/core/tagwriteback.py` | the tag policy and the write-back into the user's files |
| `pomona/core/models.py` | the shared data shapes: add to them, and rename only with every user in the same branch |
| `.github/workflows/ci.yml`, `pyproject.toml` | CI's gates and the lint, type and coverage settings |
| `tests/conftest.py`, `tests/sim/` | fixtures every test uses. New test files are free for anyone |
| `CHANGELOG.md` | in a session with several agents, the coordinating session's only |

## The invariants

These protect the iPod and the user's files. Weakening any of them needs the maintainer's go-ahead, given in so many
words; a test that pins one is never loosened to make a change pass. ARCHITECTURE.md ("The invariants") lists each
with the code that enforces it.

- Back up the iPod's database before every write; read it back after and give a PASS or CHECK verdict.
- The Media anchor never moves, and a mismatch with iTunes' copy stops the job before any write.
- The staging folder is empty before and after ReadyForSync. Every manifest request is checked before anything is
  sent, and other assets are refused with FileError 16. Nothing is sent on a failed check.
- The audio of every cleaned or written-back file stays byte-identical to the source (SHA-256), or the job stops.
- Write-back is atomic, verified and backed up, and a backup is never overwritten.
- Tag policy v2 stays as `tests/test_tag_policy.py` defines it: ITUNESADVISORY is 1 for explicit, 2 for clean,
  absent otherwise.
- Lyrics are never stored, shown or logged, and nothing personal goes into the repo.
- The command line's send, replace, remove, fix-tags, remove-duplicates and restore-tags are a dry run unless
  `--yes`. (flag-explicit, fix-covers, set-cover and renumber write when run; see ARCHITECTURE.md.)
- No update installs while a device job runs; updates install silently, without a dialog.
- The local API answers only its own name on 127.0.0.1, with this run's token, and the window's page stays under
  its strict Content-Security-Policy.
- No em dashes in UI text or docs.

## Reporting a package

When a package is done, its report (the pull request description, or an agent's final message to the coordinating
session) gives:

- the branch and its commits (hashes);
- what changed and why;
- the tests added, and the full test count;
- coverage, in total and for the modules the package touched;
- anything left undone, or decided differently from the plan, and why;
- the CHANGELOG lines to add under "Unreleased";
- anything the maintainer must do (a setting on GitHub, a check on the real iPod, a decision).
