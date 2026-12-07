"""Plugins from a folder: a plugin that isn't part of Pomona (one kept in the owner's own repository), loaded only
after the owner trusts exactly the files it is made of.

A plugin folder holds:

  pomona_plugin.json   {"id": "abc", "name": "...", "version": "0.1.0", "api": 1,
                        "entry": "abc_plugin.plugin:PLUGIN"}
  abc_plugin/          the package the entry names (with its __init__.py), or abc_plugin.py, a single module
  vendor/              optional: pure-Python libraries it needs, put on the import path after Pomona's own

Trust (Settings, Plugins, Add a plugin folder): look() reads the manifest and lists every file Pomona would load:
the manifest, every file of the package and every file of vendor (never a __pycache__ folder: Pomona keeps its
compiled files in its own data folder, see _bytecode_home), with one SHA-256 over all of them. The owner sees that
and clicks Trust; trust() checks the files still give the SHA-256 the owner saw, keeps it in
<data>/plugins/folders.json and loads the plugin. At every start (load_all), and while it runs (verify: before each
of its jobs, and from the watcher's loop every minute), the files must still give the trusted SHA-256: a plugin
whose files changed is not loaded ("changed since you trusted it", switched off for the run when it was already
loaded) until the owner trusts it again.

Loading: the manifest's api must be one this Pomona supports (API_VERSIONS); the package is imported by its own path
(the plugin folder itself is never put on sys.path, so nothing else in it can be imported), vendor is appended to
sys.path, and the entry must be a Plugin instance with the manifest's id, which then gets the checks every plugin
gets (base.check_plugin, at registration). Only pure Python is loaded: a folder with compiled extensions or links in
it is refused. A package whose name is taken (a module Pomona or Python has already) is refused. A plugin that raises
while loading is not loaded, and the reason is shown in Settings; Pomona carries on. A loaded plugin is off until the
owner switches it on, like every plugin."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .. import config
from ..core import fsutil
from .base import API, NAME, Plugin, api2_parts, api3_parts
from .registry import REGISTRY

log = logging.getLogger(__name__)

MANIFEST = "pomona_plugin.json"
VENDOR = "vendor"
API_VERSIONS = (1, 2, API)  # the plugin API versions this Pomona loads (one written for an older API runs as it did)
MAX_MANIFEST = 64 << 10
MAX_FILES = 3000
MAX_BYTES = 64 << 20
ENTRY = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)((?:\.[A-Za-z_][A-Za-z0-9_]*)*):([A-Za-z_][A-Za-z0-9_]*)")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,31}")
NATIVE = (".pyd", ".so", ".dll", ".dylib", ".exe", ".bat", ".cmd", ".ps1")  # never loaded: pure Python only
SKIP_DIRS = ("__pycache__",)

State = Literal["loaded", "changed", "refused", "failed", "missing"]


class Refused(ValueError):
    """A plugin folder Pomona won't load; the message says why, in plain words."""


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    api: int
    entry: str

    @property
    def package(self) -> str:
        """The top-level package (or module) the entry is in."""
        return self.entry.split(":")[0].split(".")[0]

    @property
    def module(self) -> str:
        return self.entry.split(":")[0]

    @property
    def attr(self) -> str:
        return self.entry.split(":")[1]

    def view(self) -> dict[str, object]:
        return {"id": self.id, "name": self.name, "version": self.version, "api": self.api, "entry": self.entry}


@dataclass(frozen=True)
class FileSum:
    path: str  # relative to the plugin folder, with forward slashes
    size: int
    sha256: str


@dataclass
class Look:
    """What a plugin folder holds, as the owner is shown it before Trust: its manifest, every file Pomona would load
    and the SHA-256 over them. problem: why it can't be loaded ("" when it can)."""

    folder: str
    manifest: Manifest | None = None
    files: list[FileSum] = field(default_factory=list)
    sha256: str = ""
    problem: str = ""

    def view(self) -> dict[str, object]:
        return {
            "folder": self.folder,
            "manifest": self.manifest.view() if self.manifest else None,
            "files": [{"path": f.path, "size": f.size, "sha256": f.sha256} for f in self.files],
            "size": sum(f.size for f in self.files),
            "sha256": self.sha256,
            "problem": self.problem,
        }


@dataclass
class Folder:
    """A trusted plugin folder this run: its record, and what became of it."""

    folder: str
    id: str
    sha256: str
    trusted: float
    state: State = "missing"
    why: str = ""
    name: str = ""
    version: str = ""
    package: str = ""  # its top-level package, once loaded

    def view(self) -> dict[str, object]:
        return {
            "folder": self.folder,
            "id": self.id,
            "name": self.name or self.id,
            "version": self.version,
            "sha256": self.sha256,
            "trusted": self.trusted,
            "state": self.state,
            "why": self.why,
        }


# ---- reading a folder ---------------------------------------------------------------------------------------------
def read_manifest(folder: Path) -> Manifest:
    """The folder's manifest, checked; Refused saying what is wrong with it."""
    f = folder / MANIFEST
    try:
        if f.is_symlink() or not f.is_file():
            raise Refused(f"there is no {MANIFEST} in it")
        if f.stat().st_size > MAX_MANIFEST:
            raise Refused(f"its {MANIFEST} is too big")
        raw = json.loads(f.read_text(encoding="utf-8"))
    except Refused:
        raise
    except OSError as e:
        raise Refused(f"its {MANIFEST} can't be read ({type(e).__name__})") from None
    except ValueError:
        raise Refused(f"its {MANIFEST} isn't valid JSON") from None
    if not isinstance(raw, dict):
        raise Refused(f"its {MANIFEST} must be a JSON object")
    api = raw.get("api")
    if isinstance(api, bool) or not isinstance(api, int):
        raise Refused(f'its {MANIFEST} needs "api", the plugin API version it was written for (a number)')
    if api not in API_VERSIONS:
        supported = ", ".join(str(v) for v in API_VERSIONS[:-1]) + f" or {API_VERSIONS[-1]}"
        raise Refused(f"it was written for plugin API {api}; this Pomona supports API {supported}")
    pid, name, version, entry = raw.get("id"), raw.get("name"), raw.get("version"), raw.get("entry")
    if not isinstance(pid, str) or not NAME.fullmatch(pid):
        raise Refused('its "id" must be a short lower-case name (letters, digits and _)')
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise Refused('its "name" must be text of up to 80 characters')
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise Refused('its "version" must be a version such as 0.1.0')
    if not isinstance(entry, str) or not ENTRY.fullmatch(entry):
        raise Refused('its "entry" must name a module and a plugin in it, such as abc_plugin.plugin:PLUGIN')
    return Manifest(pid, name.strip(), version, api, entry)


def _walk(top: Path, base: Path, out: list[Path]) -> None:
    """Every file under top (never into a __pycache__ folder); Refused for a link, native code, or too many files."""
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
        d = Path(dirpath)
        for name in list(dirnames):
            if (d / name).is_symlink():
                raise Refused(f"{(d / name).relative_to(base).as_posix()} is a link: Pomona loads only plain files")
        dirnames[:] = sorted(n for n in dirnames if n not in SKIP_DIRS)
        for name in sorted(filenames):
            f = d / name
            rel = f.relative_to(base).as_posix()
            if f.is_symlink():
                raise Refused(f"{rel} is a link: Pomona loads only plain files")
            if name.lower().endswith(NATIVE):
                raise Refused(f"{rel} is compiled code: Pomona loads only pure Python from a plugin folder")
            out.append(f)
            if len(out) > MAX_FILES:
                raise Refused(f"it has more than {MAX_FILES} files to load")


def files_of(folder: Path, m: Manifest) -> list[Path]:
    """The files Pomona would load from the folder: the manifest, the package (every file in it) or the single
    module, and every file in vendor."""
    out = [folder / MANIFEST]
    pkg, mod = folder / m.package, folder / f"{m.package}.py"
    if pkg.is_dir() and not pkg.is_symlink():
        if not (pkg / "__init__.py").is_file():
            raise Refused(f"its package {m.package} has no __init__.py")
        _walk(pkg, folder, out)
    elif mod.is_file() and not mod.is_symlink():
        out.append(mod)
    else:
        raise Refused(
            f"it has no package {m.package} (a folder with an __init__.py, or {m.package}.py) beside the manifest"
        )
    vendor = folder / VENDOR
    if vendor.is_symlink():
        raise Refused(f"{VENDOR} is a link: Pomona loads only plain files")
    if vendor.is_dir():
        _walk(vendor, folder, out)
    return out


def _file_sha(f: Path) -> tuple[int, str]:
    h, size = hashlib.sha256(), 0
    with open(f, "rb") as src:
        while chunk := src.read(1 << 20):
            size += len(chunk)
            h.update(chunk)
    return size, h.hexdigest()


def digest(folder: Path, m: Manifest) -> tuple[str, list[FileSum]]:
    """The SHA-256 over the files Pomona would load (each file's relative path, size and own SHA-256, in path order),
    and the files."""
    sums: list[FileSum] = []
    total = 0
    for f in files_of(folder, m):
        try:
            size, sha = _file_sha(f)
        except OSError as e:
            raise Refused(f"{f.relative_to(folder).as_posix()} can't be read ({type(e).__name__})") from None
        total += size
        if total > MAX_BYTES:
            raise Refused(f"its files come to more than {MAX_BYTES >> 20} MB")
        sums.append(FileSum(f.relative_to(folder).as_posix(), size, sha))
    sums.sort(key=lambda s: s.path)
    h = hashlib.sha256()
    for s in sums:
        h.update(f"{s.path}\0{s.size}\0{s.sha256}\n".encode())
    return h.hexdigest(), sums


def _norm(folder: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(folder)))


def look(folder: str | Path) -> Look:
    """A plugin folder as the owner is shown it before Trust. Never imports anything."""
    p = Path(os.path.abspath(str(folder)))
    out = Look(str(p))
    try:
        if not p.is_dir():
            raise Refused("it isn't a folder")
        out.manifest = read_manifest(p)
        out.sha256, out.files = digest(p, out.manifest)
        other = next((f for f in _folders.values() if f.id == out.manifest.id and _norm(f.folder) != _norm(p)), None)
        if other is not None:
            raise Refused(f"the plugin folder {other.folder} has the id {out.manifest.id} already")
        if (have := REGISTRY.get(out.manifest.id)) is not None and not REGISTRY.source(have.id):
            raise Refused(f"Pomona has a plugin named {out.manifest.id} of its own")
    except Refused as e:
        out.problem = str(e)
    return out


# ---- trust, kept in <data>/plugins/folders.json ------------------------------------------------------------------
_folders: dict[str, Folder] = {}  # by _norm(folder): the trusted folders, as read and loaded this run
_lock = threading.RLock()


def _file() -> Path:
    return config.DATA / "plugins" / "folders.json"


_unread = {"now": False}  # folders.json was there but couldn't be opened at the last read: never saved over


def _read() -> list[Folder]:
    """The trusted folders in folders.json ([] before the first). One that can't be opened now counts as none this
    time and is not saved over (_save) until it is read; one that isn't JSON is kept aside (fsutil.set_aside)."""
    try:
        raw = fsutil.read_json(_file())
    except FileNotFoundError:
        raw = []
    except OSError as e:
        log.warning("the trusted plugin folders can't be read (%s): none is loaded", e)
        _unread["now"] = True
        return []
    except ValueError as e:
        fsutil.set_aside(_file(), e)
        raw = []
    _unread["now"] = False
    out = []
    for d in raw if isinstance(raw, list) else []:
        if not isinstance(d, dict):
            continue
        f, pid, sha, when = d.get("folder"), d.get("id"), d.get("sha256"), d.get("trusted")
        if isinstance(f, str) and isinstance(pid, str) and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha):
            out.append(Folder(f, pid, sha, float(when) if isinstance(when, (int, float)) else 0.0))
    return out


def _catch_up() -> None:
    """Before a change to the trusted folders: if folders.json couldn't be read before, read it now and keep what it
    holds (5 Dec 2026: an unreadable file used to be saved over, and its trusted folders lost). Refused, with
    nothing changed, when it still can't be read."""
    if _unread["now"]:
        for rec in _read():
            _folders.setdefault(_norm(rec.folder), rec)
        if _unread["now"]:
            raise Refused("the list of trusted plugin folders can't be opened now: try again in a moment")


def _save() -> None:
    data = [{"folder": f.folder, "id": f.id, "sha256": f.sha256, "trusted": f.trusted} for f in _folders.values()]
    _file().parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_json(_file(), data)


def _bytecode_home() -> None:
    """Compiled files are read and written only in Pomona's own data folder, never in a plugin folder's __pycache__
    (which the SHA-256 doesn't cover): set once, before the first plugin folder is imported."""
    if sys.pycache_prefix is None:
        sys.pycache_prefix = str(config.DATA / "pycache")


def _forget_modules(top: str) -> None:
    for name in [n for n in sys.modules if n == top or n.startswith(top + ".")]:
        sys.modules.pop(name, None)


def _import(folder: Path, m: Manifest) -> Plugin:
    """Import the entry and return its plugin; Refused for a name already taken or an entry that isn't a Plugin.
    Anything the plugin's own code raises comes out as it is (the caller says it failed while loading)."""
    top = m.package
    if top in sys.modules or importlib.util.find_spec(top) is not None:
        raise Refused(f"its package name {top} is taken by a module Pomona or Python has already")
    _bytecode_home()
    vendor = folder / VENDOR
    if vendor.is_dir() and str(vendor) not in sys.path:
        sys.path.append(str(vendor))  # after Pomona's own: a vendored library never replaces one Pomona has
    pkg = folder / top
    if pkg.is_dir():
        spec = importlib.util.spec_from_file_location(top, pkg / "__init__.py", submodule_search_locations=[str(pkg)])
    else:
        spec = importlib.util.spec_from_file_location(top, folder / f"{top}.py")
    if spec is None or spec.loader is None:
        raise Refused(f"its package {top} can't be imported")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[top] = mod
    try:
        spec.loader.exec_module(mod)
        target = importlib.import_module(m.module)
        plugin = getattr(target, m.attr, None)
    except BaseException:
        _forget_modules(top)
        raise
    if not isinstance(plugin, Plugin):
        _forget_modules(top)
        raise Refused(f"its entry {m.entry} is a {type(plugin).__name__}, not a Pomona plugin (a Plugin instance)")
    if plugin.id != m.id:
        _forget_modules(top)
        raise Refused(f"its plugin's id is {plugin.id!r}, not {m.id!r} as its manifest says")
    for version, parts in ((2, api2_parts(plugin) if m.api < 2 else []), (3, api3_parts(plugin) if m.api < 3 else [])):
        if parts:
            _forget_modules(top)
            raise Refused(
                f'it uses plugin API {version} ({", ".join(parts)}), so its {MANIFEST} must say "api": {version}'
            )
    missing = [n for n in (*plugin.ui_scripts, *plugin.ui_styles) if not _ui_file(folder, top, n)]
    if missing:
        _forget_modules(top)
        raise Refused(f"its window files must be in its package {top}/: {', '.join(missing)} isn't")
    return plugin


def _ui_file(folder: Path, top: str, name: str) -> Path | None:
    """A window file a plugin names, when it is a file of its package (so counted in the SHA-256 the owner trusted)."""
    pkg = (folder / top).resolve()
    f = (pkg / name).resolve()
    return f if pkg.is_dir() and pkg in f.parents and f.is_file() and not (folder / top / name).is_symlink() else None


def ui_file(plugin_id: str, name: str) -> Path | None:
    """A window file of a plugin from a folder (Plugin.ui_scripts, ui_styles), served only while its files are still
    the ones the owner trusted (verify, which switches it off for the run when they aren't)."""
    src = REGISTRY.source(plugin_id)
    with _lock:
        rec = _folders.get(_norm(src)) if src else None
    if rec is None or rec.state != "loaded" or not rec.package or not verify(plugin_id):
        return None
    p = REGISTRY.get(plugin_id)
    own = next((n for n in (*p.ui_scripts, *p.ui_styles) if n == name), None) if p else None  # its own copy
    return _ui_file(Path(rec.folder), rec.package, own) if own else None


def _load(rec: Folder) -> Folder:
    """Load one trusted folder (when its files still give the trusted SHA-256); the record says what became of it."""
    folder = Path(rec.folder)
    if REGISTRY.get(rec.id) is not None and _norm(REGISTRY.source(rec.id)) == _norm(folder):
        rec.state, rec.why = "loaded", ""
        return rec
    if not folder.is_dir():
        rec.state, rec.why = "missing", "the folder isn't there"
        return rec
    try:
        m = read_manifest(folder)
        sha, _files = digest(folder, m)
    except Refused as e:
        rec.state, rec.why = "refused", str(e)
        return rec
    rec.name, rec.version = m.name, m.version
    if sha != rec.sha256 or m.id != rec.id:
        rec.state, rec.why = "changed", "its files changed since you trusted it: look at them and trust it again"
        return rec
    if REGISTRY.get(m.id) is not None:
        rec.state, rec.why = "refused", f"a plugin named {m.id} is loaded already"
        return rec
    try:
        plugin = _import(folder, m)
    except Refused as e:
        rec.state, rec.why = "refused", str(e)
        return rec
    except Exception as e:  # broad on purpose: a plugin that fails while loading is not loaded; Pomona carries on
        log.warning("plugin folder %s failed while loading", folder, exc_info=e)
        _forget_modules(m.package)
        rec.state, rec.why = "failed", f"it raised an error while loading: {type(e).__name__}: {e}"[:300]
        return rec
    try:
        REGISTRY.register(plugin, source=str(folder), api=m.api)
    except ValueError as e:  # it doesn't describe itself as a plugin must (the checks Pomona's own plugins get)
        _forget_modules(m.package)
        rec.state, rec.why = "refused", str(e)[:300]
        return rec
    rec.state, rec.why, rec.package = "loaded", "", m.package
    log.info("plugin %s %s loaded from %s", m.id, m.version, folder)
    return rec


def load_all() -> list[Folder]:
    """Load every trusted plugin folder not loaded yet (at start-up: server.App). Returns them all, each with what
    became of it."""
    with _lock:
        for rec in _read():
            key = _norm(rec.folder)
            have = _folders.get(key)
            if have is not None and have.state == "loaded" and have.sha256 == rec.sha256:
                continue
            _folders[key] = _load(rec)
        return list(_folders.values())


def folders() -> list[dict[str, object]]:
    """The trusted plugin folders, as Settings shows them."""
    with _lock:
        return [f.view() for f in _folders.values()]


def trust(folder: str | Path, sha256: object) -> Folder:
    """The owner trusts the folder's files as they were shown (sha256: the SHA-256 look() gave): kept, and loaded
    now. Refused when the files changed since the owner looked, or the folder can't be loaded."""
    lk = look(folder)
    if lk.problem or lk.manifest is None:
        raise Refused(lk.problem or "it can't be loaded")
    if not isinstance(sha256, str) or sha256 != lk.sha256:
        raise Refused("its files changed while you were looking at them: look again before you trust it")
    with _lock:
        _catch_up()
        key = _norm(lk.folder)
        old = _folders.get(key)
        if old is not None and old.state == "loaded" and old.sha256 != lk.sha256:
            # trusted again after a change while it ran: the old code stays in memory until Pomona restarts
            REGISTRY.switch_off(old.id, "its files changed: restart Pomona to load the version you trusted")
        rec = Folder(lk.folder, lk.manifest.id, lk.sha256, time.time())
        _folders[key] = rec
        _save()
        if old is None or old.state != "loaded":
            _load(rec)
        else:
            rec.state, rec.why = "loaded", REGISTRY.off(rec.id)
            rec.name, rec.version = lk.manifest.name, lk.manifest.version
        return rec


def forget(folder: object) -> None:
    """No longer trusted: not loaded at the next start. A plugin loaded from it is unregistered now (its code stays
    in memory until Pomona closes)."""
    if not isinstance(folder, str):
        raise Refused("which plugin folder?")
    with _lock:
        _catch_up()
        rec = _folders.pop(_norm(folder), None)
        if rec is None:
            raise Refused("that plugin folder isn't one Pomona trusts")
        _save()
        if REGISTRY.get(rec.id) is not None and _norm(REGISTRY.source(rec.id)) == _norm(rec.folder):
            REGISTRY.unregister(rec.id)
        if rec.package:
            _forget_modules(rec.package)  # trusted again this run, it is imported afresh


def is_trusted_folder(folder: object) -> bool:
    """Whether a path is one of the trusted plugin folders (the window may look at one again, even after a restart)."""
    with _lock:
        return isinstance(folder, str) and _norm(folder) in _folders


def verify(plugin_id: str) -> bool:
    """A loaded folder plugin's files, checked against its trust; when they changed, it is switched off for the rest
    of this run (and not loaded at the next start). True for Pomona's own plugins, and while the files are the same."""
    src = REGISTRY.source(plugin_id)
    if not src:
        return True
    with _lock:
        rec = _folders.get(_norm(src))
    if rec is None:
        REGISTRY.switch_off(plugin_id, "its plugin folder is no longer trusted")
        return False
    try:
        sha, _files = digest(Path(src), read_manifest(Path(src)))
    except Refused as e:
        sha = f"refused: {e}"
    if sha == rec.sha256:
        return True
    rec.state, rec.why = "changed", "its files changed since you trusted it: look at them and trust it again"
    REGISTRY.switch_off(plugin_id, "its files changed since you trusted it")
    return False


def reset() -> None:
    """Forget what this run loaded (for tests): the registry entries of folder plugins and the records read."""
    with _lock:
        for rec in _folders.values():
            if REGISTRY.get(rec.id) is not None and REGISTRY.source(rec.id):
                REGISTRY.unregister(rec.id)
            if rec.package:
                _forget_modules(rec.package)
        _folders.clear()
        _unread["now"] = False
