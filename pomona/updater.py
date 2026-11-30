"""Updates from GitHub Releases, without bothering the user.

- Checks at start-up and then every few minutes or hours (Settings), using a cached answer (ETag) so an unchanged
  release list costs almost nothing and stays far under GitHub's limit of 60 checks an hour per computer.
- Production users get only full releases; the staging channel (Settings) also gets release candidates (v1.2.0-rc.1).
- A newer installer is downloaded in the background (at most MAX_DOWNLOAD bytes) and checked twice: against the
  SHA-256 the release build publishes, and against its minisign signature, made with the maintainer's release key
  in a GitHub environment that needs the maintainer's approval. Only the public half of that key is in the app
  (PUBLIC_KEY), so a release published by anyone else, even with the repo's own token, is never run. Release
  candidates may instead be signed automatically with a second, staging key (STAGING_KEY), which only a copy on the
  staging channel trusts, and only for a release candidate's tag: a leaked staging key never reaches a production
  copy and can't sign a production release.
- The signature is checked again right before the installer runs, so an installer swapped in the updates folder is
  refused (and the folder removed) at the next start-up.
- It is installed silently (no wizard): at the next start-up, before the window opens, or when the user clicks the
  update button. Never while a sync with the device is running, or while the audio worker is being set up or removed
  (queued or running: quitting for the installer would cut it short): then it waits until the job is done, and the
  status says what it waits for.
- Only an installed copy updates itself; running from source just reports what is available. The test-only
  environment variables (POMONA_UPDATE_TEST, POMONA_UPDATE_REPO) are ignored by an installed copy.
"""

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import TypedDict

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import __version__, config
from .core import fsutil
from .core.models import JSONObject

log = logging.getLogger(__name__)
DEFAULT_REPO = "gmglaze/pomona-sync"
ASSET = "Pomona-Setup.exe"
KEEP_LOGS = 5  # installer logs kept after an update (the newest)
SIG = ASSET + ".minisig"
DIR = config.DATA / "updates"
DEFAULT_MINUTES = {"staging": 5, "production": 240}
MAX_DOWNLOAD = 300 * 1024 * 1024  # the installer is about 40 MB; anything far bigger is refused
MAX_SMALL = 64 * 1024  # the release list page, the checksum and the signature files
MAX_LIST = 8 * 1024 * 1024

# The maintainer's minisign public key (the line tools/gen_signing_key.py prints, "RW..."); key id 77AD8E94AB442B5A,
# made 28 Nov 2026. With the NO_KEY placeholder an installed copy refuses every update and only says that a newer
# version is on the Releases page. Changing this key locks out every installed copy until it is reinstalled by hand.
NO_KEY = "NO-RELEASE-SIGNING-KEY-YET"
PUBLIC_KEY = "RWRaK0SrlI6td/pRTwIC3/D4iY2aQYGWxQbrL0OfkMQICwWcwF/FhLyU"
# The staging key (key id EC17266BC29BB81C, made 28 Nov 2026): signs release candidates with no approval (the
# staging-signing environment). Trusted only by a copy on the staging channel and only for a tag with a pre-release
# part (v1.2.0-rc.1). With NO_KEY, release candidates would need the release key too.
STAGING_KEY = "RWQcuJvCayYX7Ah1oWFUxAljvtDbX23xvfK0pX0TAnEOOQaEH4mP6/Xd"


class SignatureError(ValueError):
    """The installer's signature doesn't prove that the maintainer's release key signed this file for this release."""


class _Refused(Exception):
    """A download that must not be kept (too big, wrong checksum, bad signature); the message says why."""


def current_version() -> str:
    """The full version of this build, e.g. 1.0.0-rc.4 (the release build writes _build.py);
    from source, __version__."""
    try:
        from ._build import BUILD_VERSION

        return BUILD_VERSION
    except ImportError:
        return __version__


def parse(v: str | None) -> tuple[int, int, int, int, int] | None:
    """'v1.2.3', '1.2.3-rc.4' -> a tuple that sorts correctly: a release candidate sorts before its final release."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)(?:-rc\.?(\d+))?$", (v or "").strip())
    if not m:
        return None
    a, b, c, rc = m.groups()
    return (int(a), int(b), int(c), 0 if rc else 1, int(rc or 0))


def pick(releases: list[JSONObject], channel: str) -> JSONObject | None:  # GitHub's release objects
    """The newest release this channel may install that carries the installer, its checksum and its signature,
    or None."""
    best = None
    for r in releases or []:
        if r.get("draft"):
            continue
        if r.get("prerelease") and channel != "staging":
            continue
        key = parse(r.get("tag_name"))
        names = {a.get("name") for a in r.get("assets") or []}
        if not key or not {ASSET, ASSET + ".sha256", SIG} <= names:
            continue
        if best is None or key > best[0]:
            best = (key, r)
    return best[1] if best else None


# ---- test hooks, for source runs only ----
def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def source_only_env(name: str) -> str | None:
    """A test-only environment variable; None in an installed (frozen) build, so nothing set outside the app can
    point it at another repo or change how it updates."""
    return None if frozen() else os.environ.get(name)


def repo() -> str:
    r = source_only_env("POMONA_UPDATE_REPO") or ""
    return r if re.fullmatch(r"[\w.-]+/[\w.-]+", r) else DEFAULT_REPO


def api_url() -> str:
    return f"https://api.github.com/repos/{repo()}/releases?per_page=15"


def installed() -> bool:
    return frozen() or bool(source_only_env("POMONA_UPDATE_TEST"))


# ---- signatures (minisign format) ----
def _b64(text: str, size: int, what: str) -> bytes:
    try:
        raw = base64.b64decode(text.strip(), validate=True)
    except binascii.Error, ValueError:
        raise SignatureError(f"the {what} isn't valid base64") from None
    if len(raw) != size:
        raise SignatureError(f"the {what} has the wrong length")
    return raw


def public_key(line: str | None = None) -> tuple[bytes, Ed25519PublicKey]:
    """(key id, Ed25519PublicKey) from a minisign public key line: base64 of "Ed", an 8-byte key id, 32 key bytes."""
    line = PUBLIC_KEY if line is None else line
    if line == NO_KEY:
        raise SignatureError("this build has no release signing key, so it can't check updates")
    raw = _b64((line.strip().splitlines() or [""])[-1], 42, "release public key")
    if raw[:2] != b"Ed":
        raise SignatureError("the release public key isn't an Ed25519 minisign key")
    try:
        return raw[2:10], Ed25519PublicKey.from_public_bytes(raw[10:])
    except ValueError:
        raise SignatureError("the release public key isn't a valid Ed25519 key") from None


def key_ready() -> bool:
    try:
        public_key()
        return True
    except SignatureError:
        return False


# The parts of a .minisig file ("global" is a keyword, hence this spelling)
_Signature = TypedDict("_Signature", {"key_id": bytes, "sig": bytes, "trusted": str, "global": bytes})


def read_signature(text: str) -> _Signature:
    """The parts of a .minisig file: untrusted comment, "ED" + key id + signature, trusted comment, global signature."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    if len(lines) < 4 or not lines[0].startswith("untrusted comment: ") or not lines[2].startswith("trusted comment: "):
        raise SignatureError("the signature file isn't in minisign format")
    raw = _b64(lines[1], 74, "signature")
    if raw[:2] == b"Ed":
        raise SignatureError("the signature uses minisign's legacy format; sign with the prehashed (default) format")
    if raw[:2] != b"ED":
        raise SignatureError("the signature uses an unknown algorithm")
    return {
        "key_id": raw[2:10],
        "sig": raw[10:],
        "trusted": lines[2][len("trusted comment: ") :],
        "global": _b64(lines[3], 64, "trusted comment's signature"),
    }


def is_candidate(tag: str) -> bool:
    """A release candidate's tag has a pre-release part: v1.2.0-rc.1."""
    return "-" in (tag or "")


def current_channel() -> str:
    return "staging" if config.settings().get("update_channel") == "staging" else "production"


def trusted_keys(tag: str, channel: str | None = None) -> dict[bytes, Ed25519PublicKey]:
    """key id -> Ed25519PublicKey for the keys that may sign release `tag` on this channel: the release key always,
    the staging key only for a release candidate on the staging channel. Raises SignatureError without a release key."""
    key_id, key = public_key(PUBLIC_KEY)
    keys = {key_id: key}
    if STAGING_KEY != NO_KEY and is_candidate(tag) and (channel or current_channel()) == "staging":
        staging_id, staging = public_key(STAGING_KEY)
        keys[staging_id] = staging
    return keys


def verify_signature(signature_text: str, tag: str, channel: str | None = None) -> tuple[_Signature, Ed25519PublicKey]:
    """Everything about a .minisig that can be checked without the file: a key this copy trusts for `tag`
    (trusted_keys), its signature over the trusted comment, and that comment naming Pomona-Setup.exe and `tag`. So a
    release signed with an untrusted key, or for another release, is refused before its installer is downloaded.
    Returns (the parsed signature, the key); raises SignatureError."""
    keys = trusted_keys(tag, channel)
    s = read_signature(signature_text)
    if s["key_id"] not in keys:
        staging = STAGING_KEY != NO_KEY and s["key_id"] == public_key(STAGING_KEY)[0]
        raise SignatureError(
            "it was signed with the staging key, which counts only for a release candidate on the staging channel"
            if staging
            else "it was signed with another key, not the Pomona release key"
        )
    key = keys[s["key_id"]]
    try:
        key.verify(s["global"], s["sig"] + s["trusted"].encode("utf-8"))
    except InvalidSignature:
        raise SignatureError("the signature's trusted comment was changed") from None
    fields = dict(t.split(":", 1) for t in s["trusted"].split() if ":" in t)
    if fields.get("file") != ASSET:
        raise SignatureError(f"the signature is for {fields.get('file') or 'an unnamed file'}, not {ASSET}")
    if fields.get("tag") != tag:
        raise SignatureError(f"the signature is for {fields.get('tag') or 'no release'}, not {tag}")
    return s, key


def verify_file(path, signature_text: str, tag: str, channel: str | None = None) -> str:
    """Check that a key this copy trusts for `tag` (trusted_keys) signed this file as `Pomona-Setup.exe` of release
    `tag`. Returns the trusted comment; raises SignatureError otherwise (also when this build has no release key)."""
    s, key = verify_signature(signature_text, tag, channel)
    h = hashlib.blake2b(digest_size=64)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    try:
        key.verify(s["sig"], h.digest())
    except InvalidSignature:
        raise SignatureError("its signature doesn't match the file") from None
    return s["trusted"]


def _read_capped(r, limit: int, what: str) -> bytes:
    n = r.headers.get("Content-Length") if r.headers else None
    if n and n.isdigit() and int(n) > limit:
        raise ValueError(f"{what} is larger than expected")
    body = r.read(limit + 1)
    if len(body) > limit:
        raise ValueError(f"{what} is larger than expected")
    return body


def _mb(n: int) -> str:
    return f"{n / 1048576:.0f} MB"


class Updater:
    state: str  # idle, checking, available, downloading, ready, error
    latest: JSONObject | None  # GitHub's newest release for this channel
    error: str | None
    checked: float | None
    progress: int  # percent of a download

    def __init__(
        self, busy: Callable[[], bool | str] = lambda: False, exit_app: Callable[[], object] | None = None
    ) -> None:
        """busy: what an install must wait for, or a false value when nothing: True (the current sync) or a phrase
        ("the audio scan setup")."""
        self.busy, self.exit_app = busy, exit_app or (lambda: os._exit(0))
        self.state, self.latest, self.error, self.checked, self.progress = "idle", None, None, None, 0
        self.apply_when_idle = False
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._said_no_key = False
        # tag -> (published checksum, signature's hash, why) of a download that failed: not fetched again
        self._failed: dict[str, tuple[str, str, str]] = {}
        DIR.mkdir(parents=True, exist_ok=True)

    # ---- settings ----
    @staticmethod
    def channel() -> str:
        return current_channel()

    def minutes(self) -> int:
        try:
            m = int(config.settings().get("update_minutes") or 0)
        except TypeError, ValueError:
            m = 0
        return m if m > 0 else DEFAULT_MINUTES[self.channel()]

    def view(self) -> dict:
        lt = self.latest or {}
        return {
            "current": current_version(),
            "channel": self.channel(),
            "every_minutes": self.minutes(),
            "state": self.state,
            "latest": lt.get("tag_name", "").lstrip("v") or None,
            "notes": lt.get("html_url"),
            "error": self.error,
            "checked": self.checked,
            "progress": self.progress,
            "after_sync": self.apply_when_idle,
            "waiting": self.waiting() if self.apply_when_idle else None,
            "can_install": installed() and key_ready(),
        }

    def _waits_for(self) -> str:
        """What an install must wait for now ("" when nothing)."""
        why = self.busy()
        return (why if isinstance(why, str) else "the current sync") if why else ""

    def waiting(self) -> str | None:
        """The status line of an install that waits: "waiting for the audio scan setup to finish"."""
        try:
            why = self._waits_for()
        except Exception as e:  # noqa: BLE001 - the status poll must answer whatever the busy check raises
            log.debug("update: the busy check failed: %s", e)
            return None
        return f"waiting for {why} to finish" if why else None

    # ---- talking to GitHub ----
    def _releases(self) -> list:
        cache = DIR / "releases.json"
        old = {}
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass  # no list fetched yet
        except (OSError, ValueError) as e:
            log.debug("updates: the saved release list can't be read (%s); fetching it whole", e)
        hdr = {"Accept": "application/vnd.github+json", "User-Agent": f"Pomona/{current_version()}"}
        if old.get("etag"):
            hdr["If-None-Match"] = old["etag"]
        try:
            with urllib.request.urlopen(urllib.request.Request(api_url(), headers=hdr), timeout=15) as r:
                body = json.loads(_read_capped(r, MAX_LIST, "the release list").decode("utf-8"))
                fsutil.atomic_write_text(cache, json.dumps({"etag": r.headers.get("ETag"), "releases": body}))
                return body
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return old.get("releases") or []
            if e.code in (403, 429):
                raise RuntimeError("GitHub asked to slow down; will try again later") from None
            raise

    def check(self):
        """Look for a newer release; download it if there is one. Safe to call from any thread."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            self.state, self.error = "checking", None
            rel = pick(self._releases(), self.channel())
            self.checked = time.time()
            if not rel or parse(rel["tag_name"]) <= (parse(current_version()) or (0,)):
                self.latest, self.state = None, "idle"
                return
            self.latest = rel
            if installed() and not key_ready() and not self._said_no_key:
                log.warning("updates: this build has no release signing key, so it only reports new versions")
                self._said_no_key = True
            if not installed() or not key_ready():
                self.state = "available"
                return
            self.state = "ready" if self._download(rel) else "error"
        except Exception as e:  # noqa: BLE001 - any failure of one check is shown in Settings; the next check tries again
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
            log.info("update check: %s", self.error)
        finally:
            self._lock.release()

    def _get(self, url: str, timeout: int):
        hdr = {"User-Agent": f"Pomona/{current_version()}", "Accept": "application/octet-stream"}
        return urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout)

    def _refuse(self, d, why: str) -> bool:
        self.error = why
        log.warning("update: %s", why)
        self._discard(d)
        return False

    def _download(self, rel) -> bool:
        tag = rel["tag_name"]
        d = DIR / tag
        if (d / ASSET).exists():
            try:
                self._check_signature(d)
                return True  # downloaded by an earlier run
            except (SignatureError, OSError) as e:
                log.warning("update %s on disk refused (%s); downloading it again", tag, e)
                self._discard(d)
        d.mkdir(parents=True, exist_ok=True)
        assets = {a["name"]: a for a in rel["assets"]}
        listed, part = int(assets[ASSET].get("size") or 0), d / (ASSET + ".part")
        try:
            if listed > MAX_DOWNLOAD:
                raise _Refused(f"the installer for {tag} is larger than {_mb(MAX_DOWNLOAD)}, so it wasn't downloaded")
            with self._get(assets[ASSET + ".sha256"]["browser_download_url"], 30) as r:
                want = (
                    _read_capped(r, MAX_SMALL, "the checksum file")
                    .decode("utf-8", "replace")
                    .split()[0]
                    .strip()
                    .lower()
                )
            with self._get(assets[SIG]["browser_download_url"], 30) as r:
                sig_text = _read_capped(r, MAX_SMALL, "the signature file").decode("utf-8", "replace")
            try:
                verify_signature(sig_text, tag)  # an untrusted key or another release's signature: no download
            except SignatureError as e:
                raise _Refused(f"{tag} failed its signature check, so it wasn't downloaded: {e}") from None
            seen = (want, hashlib.sha256(sig_text.encode("utf-8")).hexdigest())
            if self._failed.get(tag, (None, None))[:2] == seen:
                raise _Refused(self._failed[tag][2])  # the same files failed before: not fetched again
            self.state, self.progress = "downloading", 0
            try:
                if self._stream(assets[ASSET]["browser_download_url"], part, listed, tag) != want:
                    raise _Refused(f"the download of {tag} didn't match its published checksum, so it was thrown away")
                try:
                    verify_file(part, sig_text, tag)
                except SignatureError as e:
                    raise _Refused(f"the download of {tag} failed its signature check: {e}") from None
            except _Refused as e:
                self._failed[tag] = (*seen, str(e))
                raise
        except _Refused as e:
            return self._refuse(d, str(e))
        fsutil.atomic_write_text(d / SIG, sig_text)
        fsutil.replace(part, d / ASSET)
        log.info("update %s downloaded; checksum and signature verified", tag)
        self._tidy(keep=tag)
        return True

    def _stream(self, url: str, part, listed: int, tag: str) -> str:
        """Download url into part, refusing more than its listed size (or MAX_DOWNLOAD); the SHA-256 of what came."""
        limit, h, got = listed or MAX_DOWNLOAD, hashlib.sha256(), 0
        with self._get(url, 60) as r, open(part, "wb") as f:
            n = r.headers.get("Content-Length") if r.headers else None
            if n and n.isdigit() and int(n) > MAX_DOWNLOAD:
                raise _Refused(f"the installer for {tag} is larger than {_mb(MAX_DOWNLOAD)}, so it was refused")
            for b in iter(lambda: r.read(1 << 20), b""):
                got += len(b)
                if got > limit:
                    raise _Refused(
                        f"the download of {tag} ran past {'its listed size' if listed else _mb(MAX_DOWNLOAD)}, "
                        "so it was thrown away"
                    )
                f.write(b)
                h.update(b)
                self.progress = int(got * 100 / listed) if listed else 0
        return h.hexdigest()

    def _check_signature(self, d):
        """The installer in folder d (named after its release tag) against the signature saved beside it."""
        sig = d / SIG
        if not sig.exists():
            raise SignatureError("there is no signature beside it")
        verify_file(d / ASSET, sig.read_text(encoding="utf-8"), d.name)

    def _discard(self, d):
        shutil.rmtree(d, ignore_errors=True)
        if d.exists():
            log.warning("update: couldn't remove %s", d)

    def _tidy(self, keep):
        for p in DIR.iterdir():
            if p.is_dir() and p.name != keep:
                self._discard(p)

    def cleanup(self):
        """After an update: remove downloads for this version or older, and all but the newest KEEP_LOGS installer
        logs (one is written per update, half a megabyte or more each)."""
        cur = parse(current_version()) or (0,)
        for d in DIR.iterdir() if DIR.exists() else []:
            if d.is_dir() and parse(d.name) and parse(d.name) <= cur:
                self._discard(d)
        logs = sorted(DIR.glob("install_*.log") if DIR.exists() else [], key=lambda f: f.stat().st_mtime, reverse=True)
        for f in logs[KEEP_LOGS:]:
            try:
                f.unlink()
            except OSError as e:
                log.warning("update: couldn't remove %s: %s", f, e)

    # ---- installing ----
    def ready_installer(self):
        """The newest downloaded installer, newer than this build, whose signature checks out now. A folder whose
        installer or signature doesn't (swapped, damaged, or this build has no release key) is removed."""
        cur = parse(current_version()) or (0,)
        dirs = [
            d for d in (DIR.iterdir() if DIR.exists() else []) if d.is_dir() and parse(d.name) and parse(d.name) > cur
        ]
        for d in sorted(dirs, key=lambda d: parse(d.name), reverse=True):
            if not (d / ASSET).exists():
                continue
            try:
                self._check_signature(d)
                return d / ASSET
            except (SignatureError, OSError) as e:
                log.warning("update %s refused and removed: %s", d.name, e)
                self._discard(d)
        return None

    def apply(self, reason="clicked") -> str:
        """Install now, or as soon as the running sync is done. Returns what happened."""
        exe = self.ready_installer()
        if not exe:
            return "nothing to install"
        if not installed():
            return "running from source: install it from the Releases page instead"
        why = self._waits_for()
        if why:
            self.apply_when_idle = True
            return "after the current sync" if why == "the current sync" else f"waiting for {why} to finish"
        tag = exe.parent.name
        tries = exe.parent / "tries"
        n = int(tries.read_text()) if tries.exists() else 0
        if n >= 2:
            self.state, self.error = "error", f"{tag} didn't install after 2 tries; get it from the Releases page"
            return self.error
        fsutil.atomic_write_text(tries, str(n + 1))
        try:
            self._check_signature(exe.parent)  # once more, right before it runs
        except (SignatureError, OSError) as e:
            self._discard(exe.parent)
            self.apply_when_idle = False
            self.state, self.error = "error", f"the {tag} installer was refused: {e}"
            log.warning("update: %s", self.error)
            return self.error
        log.info("installing update %s (%s)", tag, reason)
        args = [
            str(exe),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
            "/RELAUNCH=1",
            f"/LOG={DIR / ('install_' + tag + '.log')}",
        ]
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(args, creationflags=flags, close_fds=True)
        self.exit_app()
        return "installing"

    # ---- background loop ----
    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="updates").start()

    def check_soon(self):
        self._wake.set()

    def _loop(self):
        time.sleep(3)
        next_check, last = 0.0, None
        while True:
            try:
                if time.time() >= next_check:
                    next_check = time.time() + DEFAULT_MINUTES["staging"] * 60  # until minutes() answers below
                    self.check()
                    next_check = time.time() + self.minutes() * 60
                if self.apply_when_idle and not self.busy():
                    self.apply("the sync finished")
            except Exception as e:  # noqa: BLE001 - nothing may end this thread: updates would stop without a word
                if repr(e) != last:
                    log.warning("update loop: %s: %s", type(e).__name__, e)
                last = repr(e)
            self._wake.wait(timeout=5)
            if self._wake.is_set():
                self._wake.clear()
                next_check = 0.0
