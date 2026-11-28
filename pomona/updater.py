"""Updates from GitHub Releases, without bothering the user.

- Checks at start-up and then every few minutes or hours (Settings), using a cached answer (ETag) so an unchanged
  release list costs almost nothing and stays far under GitHub's limit of 60 checks an hour per computer.
- Production users get only full releases; the staging channel (Settings) also gets release candidates (v1.2.0-rc.1).
- A newer installer is downloaded in the background and checked against the SHA-256 the release build publishes;
  a file that doesn't match is never run.
- It is installed silently (no wizard): at the next start-up, before the window opens, or when the user clicks the
  update button. Never while a sync with the device is running: then it waits until the job is done.
- Only an installed copy updates itself; running from source just reports what is available.
"""
import hashlib, json, logging, os, re, subprocess, sys, threading, time, urllib.error, urllib.request
from pathlib import Path

from . import __version__, config

log = logging.getLogger("pomona")
REPO = os.environ.get("POMONA_UPDATE_REPO", "gmglaze/pomona-sync")
API = f"https://api.github.com/repos/{REPO}/releases?per_page=15"
ASSET = "Pomona-Setup.exe"
DIR = config.DATA / "updates"
DEFAULT_MINUTES = {"staging": 5, "production": 240}


def current_version() -> str:
    """The full version of this build, e.g. 1.0.0-rc.4 (the release build writes _build.py); from source, __version__."""
    try:
        from ._build import BUILD_VERSION
        return BUILD_VERSION
    except Exception:
        return __version__


def parse(v: str):
    """'v1.2.3', '1.2.3-rc.4' -> a tuple that sorts correctly: a release candidate sorts before its final release."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)(?:-rc\.?(\d+))?$", (v or "").strip())
    if not m: return None
    a, b, c, rc = m.groups()
    return (int(a), int(b), int(c), 0 if rc else 1, int(rc or 0))


def pick(releases: list, channel: str):
    """The newest release this channel may install that carries the installer and its checksum, or None."""
    best = None
    for r in releases or []:
        if r.get("draft"): continue
        if r.get("prerelease") and channel != "staging": continue
        key = parse(r.get("tag_name"))
        names = {a.get("name") for a in r.get("assets") or []}
        if not key or ASSET not in names or ASSET + ".sha256" not in names: continue
        if best is None or key > best[0]: best = (key, r)
    return best[1] if best else None


def installed() -> bool:
    return bool(getattr(sys, "frozen", False)) or bool(os.environ.get("POMONA_UPDATE_TEST"))


class Updater:
    def __init__(self, busy=lambda: False, exit_app=None):
        self.busy, self.exit_app = busy, exit_app or (lambda: os._exit(0))
        self.state, self.latest, self.error, self.checked, self.progress = "idle", None, None, None, 0
        self.apply_when_idle = False
        self._lock = threading.Lock(); self._wake = threading.Event()
        DIR.mkdir(parents=True, exist_ok=True)

    # ---- settings ----
    @staticmethod
    def channel() -> str:
        return "staging" if config.settings().get("update_channel") == "staging" else "production"

    def minutes(self) -> int:
        m = int(config.settings().get("update_minutes") or 0)
        return m if m > 0 else DEFAULT_MINUTES[self.channel()]

    def view(self) -> dict:
        lt = self.latest or {}
        return {"current": current_version(), "channel": self.channel(), "every_minutes": self.minutes(), "state": self.state,
                "latest": lt.get("tag_name", "").lstrip("v") or None, "notes": lt.get("html_url"), "error": self.error,
                "checked": self.checked, "progress": self.progress, "after_sync": self.apply_when_idle, "can_install": installed()}

    # ---- talking to GitHub ----
    def _releases(self) -> list:
        cache = DIR / "releases.json"
        old = {}
        try: old = json.loads(cache.read_text(encoding="utf-8"))
        except Exception: pass
        hdr = {"Accept": "application/vnd.github+json", "User-Agent": f"Pomona/{current_version()}"}
        if old.get("etag"): hdr["If-None-Match"] = old["etag"]
        try:
            with urllib.request.urlopen(urllib.request.Request(API, headers=hdr), timeout=15) as r:
                body = json.loads(r.read().decode("utf-8"))
                cache.write_text(json.dumps({"etag": r.headers.get("ETag"), "releases": body}), encoding="utf-8")
                return body
        except urllib.error.HTTPError as e:
            if e.code == 304: return old.get("releases") or []
            if e.code in (403, 429): raise RuntimeError("GitHub asked to slow down; will try again later")
            raise

    def check(self):
        """Look for a newer release; download it if there is one. Safe to call from any thread."""
        if not self._lock.acquire(blocking=False): return
        try:
            self.state, self.error = "checking", None
            rel = pick(self._releases(), self.channel())
            self.checked = time.time()
            if not rel or parse(rel["tag_name"]) <= (parse(current_version()) or (0,)):
                self.latest, self.state = None, "idle"; return
            self.latest = rel
            if not installed():
                self.state = "available"; return
            self.state = "ready" if self._download(rel) else "error"
        except Exception as e:
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
            log.info("update check: %s", self.error)
        finally:
            self._lock.release()

    def _download(self, rel) -> bool:
        tag = rel["tag_name"]; d = DIR / tag; d.mkdir(parents=True, exist_ok=True)
        exe, ok = d / ASSET, d / "verified"
        if ok.exists() and exe.exists(): return True
        assets = {a["name"]: a for a in rel["assets"]}
        hdr = {"User-Agent": f"Pomona/{current_version()}", "Accept": "application/octet-stream"}
        with urllib.request.urlopen(urllib.request.Request(assets[ASSET + ".sha256"]["browser_download_url"], headers=hdr), timeout=30) as r:
            want = r.read().decode("utf-8", "replace").split()[0].strip().lower()
        self.state, self.progress = "downloading", 0
        part = d / (ASSET + ".part"); h = hashlib.sha256(); total = assets[ASSET].get("size") or 0; got = 0
        with urllib.request.urlopen(urllib.request.Request(assets[ASSET]["browser_download_url"], headers=hdr), timeout=60) as r, open(part, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b: break
                f.write(b); h.update(b); got += len(b)
                self.progress = int(got * 100 / total) if total else 0
        if h.hexdigest() != want:
            part.unlink(missing_ok=True)
            self.error = f"the download of {tag} didn't match its published checksum, so it was thrown away"
            log.warning("update: %s", self.error); return False
        os.replace(part, exe); ok.write_text(want)
        log.info("update %s downloaded and verified", tag)
        self._tidy(keep=tag)
        return True

    def _tidy(self, keep):
        for p in DIR.iterdir():
            if p.is_dir() and p.name != keep:
                for f in p.iterdir(): f.unlink(missing_ok=True)
                p.rmdir()

    def cleanup(self):
        """After an update: remove downloads for this version or older."""
        cur = parse(current_version()) or (0,)
        for d in DIR.iterdir() if DIR.exists() else []:
            if d.is_dir() and parse(d.name) and parse(d.name) <= cur:
                for f in d.iterdir(): f.unlink(missing_ok=True)
                d.rmdir()

    # ---- installing ----
    def ready_installer(self):
        """A verified installer newer than this build, from this run or an earlier one."""
        best = None
        for d in DIR.iterdir() if DIR.exists() else []:
            exe = d / ASSET
            if d.is_dir() and exe.exists() and (d / "verified").exists() and parse(d.name):
                if parse(d.name) > (parse(current_version()) or (0,)) and (best is None or parse(d.name) > parse(best.parent.name)):
                    best = exe
        return best

    def apply(self, reason="clicked") -> str:
        """Install now, or as soon as the running sync is done. Returns what happened."""
        exe = self.ready_installer()
        if not exe: return "nothing to install"
        if not installed(): return "running from source: install it from the Releases page instead"
        if self.busy():
            self.apply_when_idle = True; return "after the current sync"
        tries = DIR / exe.parent.name / "tries"
        n = int(tries.read_text()) if tries.exists() else 0
        if n >= 2:
            self.state, self.error = "error", f"{exe.parent.name} didn't install after 2 tries; get it from the Releases page"
            return self.error
        tries.write_text(str(n + 1))
        log.info("installing update %s (%s)", exe.parent.name, reason)
        args = [str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/RELAUNCH=1",
                f"/LOG={DIR / ('install_' + exe.parent.name + '.log')}"]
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
        next_check = 0.0
        while True:
            if time.time() >= next_check:
                self.check(); next_check = time.time() + self.minutes() * 60
            if self.apply_when_idle and not self.busy():
                self.apply("the sync finished")
            self._wake.wait(timeout=5);
            if self._wake.is_set(): self._wake.clear(); next_check = 0.0
