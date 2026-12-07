"""Where things live.

Everything belongs to the user's data folder, %LOCALAPPDATA%\\Pomona (or POMONA_DATA), never the install folder:
  rules.json      your tag rules: only what differs from pomona/default_rules.json (written by Settings)
  settings.json   window settings (theme, sorting, whether an import is reviewed first)
  state.json      the cover-id high-water mark (never reused, even after a song is removed)
  backups\\        iPod database backups taken before every write (about 40 MB each, newest kept)
  reports\\        one JSON report per job, and the old tags of every file written back
  work\\, cache\\, art\\, snapshot\\   working copies, catalogue cache, cover cache, the latest library snapshot
  worker\\        the Explicit content plugin's audio worker, when Set up audio scan made it
  unzipped\\      zips dropped while no incoming folder is set, extracted (pomona/zips.py)
  plugins\\       each plugin's own files: its plans waiting for Go, its state (pomona/plugins)
"""

import copy
import json
import logging
import os
import re
import shutil
import threading
from pathlib import Path

from .core import fsutil
from .core.models import JSONObject

log = logging.getLogger(__name__)

PKG_DIR = Path(__file__).resolve().parent
DEFAULT_RULES = PKG_DIR / "default_rules.json"
DATA = Path(os.environ.get("POMONA_DATA") or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Pomona")
WORK, CACHE = DATA / "work", DATA / "cache"
# Before 1.5.0, one iPod's library, backups, covers and cover-id mark; each iPod has its own now (devices/store.py),
# and these are only moved into the main iPod's folder (store.migrate).
BACKUPS, ART, SNAP = DATA / "backups", DATA / "art", DATA / "snapshot"
REPORTS = DATA / "reports"
UNZIPPED = DATA / "unzipped"  # a dropped zip's albums, when no incoming folder is set (pomona/zips.py)
RULES = DATA / "rules.json"
STATE = DATA / "state.json"
SETTINGS = DATA / "settings.json"

for d in (DATA, WORK, CACHE, REPORTS):
    d.mkdir(parents=True, exist_ok=True)


def _merge(base: JSONObject, over: JSONObject | None) -> JSONObject:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def default_rules() -> JSONObject:
    return json.loads(DEFAULT_RULES.read_text(encoding="utf-8"))


class RulesFileError(ValueError):
    """rules.json exists but can't be read: nothing may be written over it until the user fixes it."""


_rules_problem: dict[str, str | None] = {"msg": None}  # why rules.json is being ignored, if it is


def rules_problem() -> str | None:
    """Why the user's rules.json is being ignored (a parse error), or None. Shown in the window's status."""
    user_rules()
    return _rules_problem["msg"]


def _read_user_rules() -> JSONObject:
    if not RULES.exists():
        return {}
    try:
        r = json.loads(RULES.read_text(encoding="utf-8"))
        if not isinstance(r, dict):
            raise ValueError("the file must hold one {...} object")
        return r
    except (OSError, ValueError) as e:
        raise RulesFileError(f"{RULES.name} can't be read ({e}); a copy is kept as {RULES.name}.bad") from e


def user_rules() -> JSONObject:
    """The user's own rules. If the file doesn't parse, the defaults are used, the problem is reported (never
    silently ignored), a copy is kept beside it as rules.json.bad, and nothing writes over it until it's fixed."""
    try:
        r = _read_user_rules()
        _rules_problem["msg"] = None
        return r
    except RulesFileError as e:
        if _rules_problem["msg"] != str(e):
            log.warning("%s", e)
            try:
                bad = RULES.with_name(RULES.name + ".bad")
                if not bad.exists() or bad.read_bytes() != RULES.read_bytes():
                    shutil.copyfile(RULES, bad)
            except OSError as e2:
                log.warning("could not keep a copy of the unreadable rules file: %s", e2)
        _rules_problem["msg"] = str(e)
        return {}


def rules() -> JSONObject:
    """The defaults with the user's own rules laid over them (the user's values win, key by key)."""
    return _merge(default_rules(), user_rules())


def library_roots() -> list[Path]:
    """The music folders the API may use without asking (rules.json "library_roots"; your Music folder when none
    are set). Anything else needs picking or dropping in the window first (see server.App.allowed)."""
    given = rules().get("library_roots")
    roots = [
        Path(r).expanduser() for r in (given if isinstance(given, list) else []) if isinstance(r, str) and r.strip()
    ]
    return roots or [Path.home() / "Music"]


def _save_user_rules(r: JSONObject) -> None:
    fsutil.atomic_write_json(RULES, r)


def share_state() -> None:
    """Kept for callers; there is only one state file now."""
    return None


DEFAULTS: JSONObject = {  # settings.json without the user's changes
    "theme": "midnight",
    "auto_refresh_minutes": 5,
    "show_plays": False,
    "song_sort": {"k": "album", "dir": 1},
    "album_sort": "artist",
    "update_channel": "production",
    "update_minutes": 0,  # 0: 5 minutes on staging, 4 hours on production
    "automation_inbox": False,  # requests as files (pomona/inbox.py): off until switched on
    "import_without_review": True,  # a drop or Import is sent unless something needs the owner (jobs/concerns.py)
    "main_device": "",  # the main iPod's UDID: the only iPod Pomona reads or writes (devices/main.py)
    "main_device_name": "",  # its name, for the window
    "shown_device": "",  # the iPod the window showed last: it opens on it again (devices/main.py last_shown)
    "wifi_sync": False,  # reach the main iPod over Wi-Fi when it isn't plugged in (devices/main.reachable)
    "file_done": False,  # move a finished album's folder from file_from to file_to (pomona/filing.py)
    "remove_converted_store": False,  # remove store purchases with an MP3 copy on the iPod (devices/health.py)
    "file_from": "",  # the incoming folder: albums in it are filed once finished
    "file_to": "",  # the done folder
    "archive_folder": "",  # where every album ends up (the NAS, say): read for scans (localcopies); only the Archive
    # plugin, while it is switched on, writes there (pomona/plugins/archive)
    "plugins": {},  # each plugin's switches and settings, by its id (pomona/plugins/registry.py)
}


_settings_problem: dict[str, str | None] = {"msg": None}  # the last problem logged, so a poll doesn't repeat it
_last_good: dict[Path, JSONObject] = {}  # settings.json as this run last read or wrote it, by its path


class SettingsBusy(OSError):
    """settings.json is there but can't be opened now (another program has it open): nothing was saved."""


def _defaults() -> JSONObject:
    """DEFAULTS, and the settings Pomona's own plugins keep at the top of settings.json (Setting.stored_as)."""
    from .plugins import registry

    return {**DEFAULTS, **registry.stored_defaults()}


def _saved_settings() -> JSONObject:
    """settings.json as saved, read with retries: {} when there is none yet. OSError when it is there but can't be
    opened now; ValueError when it isn't one {...} object."""
    try:
        raw = fsutil.read_json(SETTINGS)
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("it doesn't hold one {...} object")
    return raw


def settings() -> JSONObject:
    """The settings: the defaults with the saved ones laid over them. When settings.json can't be read, the last
    settings this run read or saved are used (the defaults only before any), and the problem is logged once."""
    try:
        saved = _saved_settings()
    except (OSError, ValueError) as e:
        had = _last_good.get(SETTINGS)
        msg = f"{SETTINGS.name} can't be read ({type(e).__name__}: {e}); " + (
            "the settings last read are used" if had is not None else "the default settings are used"
        )
        if _settings_problem["msg"] != msg:
            log.warning("%s", msg)
            _settings_problem["msg"] = msg
        return {**_defaults(), **(had or {})}
    _settings_problem["msg"] = None
    _last_good[SETTINGS] = saved
    return {**_defaults(), **saved}


_SETTINGS_LOCK = threading.Lock()
THEMES = ("midnight", "graphite", "daylight", "aurora", "forest")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")


def _int_in(v: object, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not lo <= v <= hi:
        raise ValueError(f"must be a whole number from {lo} to {hi}")
    return int(v)


_TEXT = {  # the settings that are one string of a given shape
    "album_sort": (_KEY, "must be a sort key"),
    # a UDID: letters, digits and dashes (40 hex digits, or 8 and 16 with a dash since 2018)
    "main_device": (re.compile(r"[0-9A-Za-z-]{0,64}"), "must be an iPod's UDID"),
    "main_device_name": (re.compile(r"[^\x00-\x1f]{0,100}"), "must be a name of up to 100 characters"),
    "shown_device": (re.compile(r"[0-9A-Za-z-]{0,64}"), "must be an iPod's UDID"),
}


def check_music_folder(v: object) -> str:
    """A folder setting (filing, an iPod's keep rules): empty, or the full path of a folder inside the music folders
    Pomona may use."""
    if v == "":
        return ""
    if not isinstance(v, str) or "\x00" in v or len(v) > 1024 or not os.path.isabs(v) or not os.path.isdir(v):
        raise ValueError("must be the full path of a folder")
    key = os.path.normcase(os.path.normpath(v))
    roots = [os.path.normcase(os.path.normpath(r)) for r in library_roots()]
    if not any(key == r or key.startswith(r.rstrip(os.sep) + os.sep) for r in roots):
        raise ValueError("must be inside one of the music folders (library_roots in rules.json)")
    return v


def check_archive_folder(v: object) -> str:
    """The archive folder setting: empty, or the full path of a folder (a network drive's may be offline when it is
    set). Pomona reads it (and only the Archive plugin, switched on, copies albums into it), so it needn't be one of
    the music folders."""
    if v == "":
        return ""
    if not isinstance(v, str) or "\x00" in v or len(v) > 1024 or not os.path.isabs(v):
        raise ValueError("must be the full path of a folder")
    return v


def archive_folder() -> Path | None:
    """The archive folder (Settings, Import and filing), or None when none is set."""
    v = settings().get("archive_folder")
    return Path(v) if isinstance(v, str) and v.strip() else None


def in_archive(path: str | os.PathLike[str]) -> bool:
    """Whether a file or folder is inside the archive folder and outside the music folders: Pomona reads it there (a
    scan) but never writes there (a clean copy, a tag write-back). The Archive plugin, which copies albums there, is
    the one writer, and only while it is switched on."""
    arch = archive_folder()
    if arch is None:
        return False

    def under(p: str, root: str) -> bool:
        a, b = os.path.normcase(os.path.normpath(p)), os.path.normcase(os.path.normpath(root))
        return a == b or a.startswith(b.rstrip(os.sep) + os.sep)

    p = os.fspath(path)
    return under(p, str(arch)) and not any(under(p, str(r)) for r in library_roots())


def _check_setting(k: str, v: object) -> object:
    """The one value a setting may take (anything else is refused, never stored: settings are written into pages)."""
    if k == "theme":
        if v not in THEMES:
            raise ValueError(f"must be one of {', '.join(THEMES)}")
        return v
    if k in (
        "show_plays",
        "automation_inbox",
        "import_without_review",
        "wifi_sync",
        "file_done",
        "remove_converted_store",
    ):
        if not isinstance(v, bool):
            raise ValueError("must be true or false")
        return v
    if k == "auto_refresh_minutes":
        return _int_in(v, 0, 1440)
    if k == "update_minutes":
        return _int_in(v, 0, 10080)
    if k == "update_channel":
        if v not in ("production", "staging"):
            raise ValueError("must be production or staging")
        return v
    if k in _TEXT:
        pattern, why = _TEXT[k]
        if not isinstance(v, str) or not pattern.fullmatch(v):
            raise ValueError(why)
        return v
    if k == "song_sort":
        if not (
            isinstance(v, dict) and isinstance(v.get("k"), str) and _KEY.fullmatch(v["k"]) and v.get("dir") in (1, -1)
        ):
            raise ValueError('must be {"k": key, "dir": 1 or -1}')
        return {"k": v["k"], "dir": v["dir"]}
    if k in ("file_from", "file_to"):
        return check_music_folder(v)
    if k == "archive_folder":
        return check_archive_folder(v)
    raise ValueError("unknown setting")


def save_settings(changes: object) -> JSONObject:
    """Save the known settings in changes, each checked first; raises ValueError (nothing saved) on a bad value, and
    SettingsBusy (nothing saved) when settings.json is there but can't be opened now: a save never writes the
    defaults over settings it couldn't read. A file that opens but isn't settings is kept aside (set_aside) and the
    save starts from the settings last read."""
    if not isinstance(changes, dict):
        raise ValueError("settings must be an object")
    from .plugins import registry

    clean: dict[str, object] = {}
    plugs: dict[str, dict[str, object]] = {}
    theirs = registry.stored_keys()  # Pomona's own plugins' settings kept at the top (Setting.stored_as)
    for k, v in changes.items():
        if k not in DEFAULTS and k not in theirs:
            continue
        try:
            if k == "plugins":  # each plugin's switches and settings, checked by its own declarations
                plugs = registry.check_changes(v)
                continue
            clean[k] = theirs[k].check(v) if k in theirs else _check_setting(k, v)
        except ValueError as e:
            raise ValueError(f"setting {k}: {e}") from None
    clean.update(registry.take_stored(plugs))  # named under the plugin's entry, saved where they are kept
    with _SETTINGS_LOCK:
        try:
            saved = _saved_settings()
        except OSError as e:
            raise SettingsBusy(f"{SETTINGS.name} can't be opened now ({e}), so nothing was saved: try again") from e
        except ValueError as e:
            fsutil.set_aside(SETTINGS, e)
            saved = dict(_last_good.get(SETTINGS) or {})
        s = {**_defaults(), **saved}
        if plugs:  # a change names only what changes: laid over what is stored, plugin by plugin
            clean["plugins"] = registry.merge(s.get("plugins"), plugs)
        s.update(clean)
        fsutil.atomic_write_json(SETTINGS, s)
        _last_good[SETTINGS] = s
        _settings_problem["msg"] = None
        return s


def import_without_review() -> bool:
    """Whether a drop or Import goes onto the iPod on its own (unless something needs a look), or waits for a review
    first: the Settings switch "Import without review", on unless switched off."""
    return settings().get("import_without_review") is not False


def theme() -> str:
    """The saved theme, if it's one the app has (an older or hand-edited settings file can't put markup in a page)."""
    t = settings().get("theme")
    return t if t in THEMES else DEFAULTS["theme"]


def rule_switches() -> dict[str, bool]:
    r = rules()
    return {
        "write_back": r.get("write_back_to_source", True),
        "catalog": r.get("catalog", {}).get("enabled", True),
        "lyrics": r.get("lyrics_check", {}).get("enabled", True),
        "fetch_cover": r.get("catalog", {}).get("fetch_missing_cover", True),
    }


def keep_bytes() -> int | None:
    """How many bytes of MP3s a send or replace keeps in memory between its steps (beyond that it streams from disk),
    when the rules file sets it: {"upload": {"keep_in_memory_mb": 0}} streams every upload (used to test that path).
    None (not set, or not a number): trackfiles.KEEP, 512 MiB."""
    try:
        mb = rules().get("upload", {}).get("keep_in_memory_mb")
        return None if mb is None else max(0, int(float(mb) * 1024 * 1024))
    except TypeError, ValueError, AttributeError:
        return None


def apple_covers() -> bool:
    """Whether a cover may be fetched from Apple: only while both the Apple catalogue and its covers are switched on."""
    s = rule_switches()
    return s["catalog"] and s["fetch_cover"]


def save_rule_switches(ch: dict[str, object]) -> None:
    """Settings switches go into the user's rules file only; the defaults file is never edited."""
    r = _read_user_rules()  # raises RulesFileError rather than write over a file it couldn't read
    if "write_back" in ch:
        r["write_back_to_source"] = bool(ch["write_back"])
    if "catalog" in ch:
        r.setdefault("catalog", {})["enabled"] = bool(ch["catalog"])
    if "fetch_cover" in ch:
        r.setdefault("catalog", {})["fetch_missing_cover"] = bool(ch["fetch_cover"])
    if "lyrics" in ch:
        r.setdefault("lyrics_check", {})["enabled"] = bool(ch["lyrics"])
    _save_user_rules(r)
