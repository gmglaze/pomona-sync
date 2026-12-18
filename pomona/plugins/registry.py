"""The plugins Pomona ships, and their settings in settings.json.

Every plugin's settings live under one key, "plugins", one entry per plugin id:

    "plugins": {"example": {"enabled": true, "hands_off": false, "drop_go": false, "settings": {"watch": "C:\\\\..."}}}

enabled, hands_off and drop_go are the framework's own (every plugin has them; off by default, drop_go defaulting
to the plugin's drop_go_default); settings holds the plugin's declared ones. A change names only what changes and is
checked as config checks every setting: an unknown plugin, an unknown key or a bad value refuses the whole change,
and nothing is saved. Read back, a stored value that no longer checks (a folder since removed, a hand-edited file)
reads as its default, and the problem is logged once."""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import ntpath
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.albummatch import MatchAnswer, MatchAsk
from ..core.albumpolicy import GENERAL, AlbumPolicy
from ..core.boughtsong import BoughtSong, BoughtUse
from ..core.models import AlbumData, AlbumFindings, Contributor
from .base import API, MAX_TEXT, JobKind, Plugin, SentAlbum, Setting, check_plugin

if TYPE_CHECKING:
    from ..cleanup.registry import CleanupTool

log = logging.getLogger(__name__)

# the folders of the data folder that are Pomona's own: a plugin's data_folders may not name one
POMONAS_FOLDERS = frozenset(
    {"work", "cache", "backups", "art", "snapshot", "reports", "unzipped", "plugins", "devices"}
)
FRAMEWORK = ("enabled", "hands_off", "drop_go")  # the keys every plugin's entry has besides its settings


@dataclass(frozen=True)
class Config:
    """A plugin's settings as read back and checked."""

    enabled: bool
    hands_off: bool  # what it finds on its own goes straight through, without waiting for Go
    drop_go: bool  # a drop of its files goes straight through
    settings: dict[str, object]


class Registry:
    """The plugins in the order they were registered: the order Settings lists them and drops are offered to them.

    source: where each came from ("" for Pomona's own, else the plugin folder it was loaded from, external.py).
    A plugin can be switched off for the rest of this run (switch_off): one whose hook or job raised something other
    than ValueError or OSError, or whose folder's files changed since the owner trusted them. It stays registered,
    so Settings can say why, and its stored switch is left as the owner set it: the next run tries it again."""

    def __init__(self) -> None:
        self._plugins: dict[str, Plugin] = {}
        self._source: dict[str, str] = {}
        self._api: dict[str, int] = {}
        self._off: dict[str, str] = {}

    def register(self, plugin: Plugin, source: str = "", api: int = API) -> Plugin:
        """api: the plugin API version it was written for (a plugin folder's manifest says; Pomona's own: this one)."""
        if not isinstance(plugin, Plugin):
            raise ValueError(f"a plugin must be a Plugin, not {type(plugin).__name__}")
        check_plugin(type(plugin))
        if plugin.id in self._plugins:
            raise ValueError(f"a plugin named {plugin.id} is already registered")
        self._check_own_only(plugin, source)
        self._plugins[plugin.id] = plugin
        self._source[plugin.id] = source
        self._api[plugin.id] = api
        self._off.pop(plugin.id, None)
        return plugin

    def _check_own_only(self, plugin: Plugin, source: str) -> None:
        """The parts of API 2 only Pomona's own plugins may use, and aliases that name no other kind."""
        aliases = [a for k in plugin.jobs for a in k.aliases]
        stored = [s.stored_as for s in plugin.settings if s.stored_as]
        starts = type(plugin).starts_on is not Plugin.starts_on
        notes = type(plugin).activity is not Plugin.activity  # Activity's rows: not part of a published API yet
        if source and (aliases or stored or plugin.data_folders or plugin.part_of_pomona or plugin.shipped or starts):
            raise ValueError(
                f"plugin {plugin.id}: only Pomona's own plugins may use aliases, stored_as, data_folders, shipped, "
                "starts_on or part_of_pomona"
            )
        if source and notes:
            raise ValueError(f"plugin {plugin.id}: only Pomona's own plugins may use the activity hook")
        if source and type(plugin).keeps_off is not Plugin.keeps_off:  # Ready to import: not a published API yet either
            raise ValueError(f"plugin {plugin.id}: only Pomona's own plugins may use the keeps_off hook")
        if source and (
            type(plugin).match_album is not Plugin.match_album or type(plugin).housekeeping is not Plugin.housekeeping
        ):
            raise ValueError(
                f"plugin {plugin.id}: only Pomona's own plugins may use the match_album and housekeeping hooks"
            )
        if source and any(
            getattr(type(plugin), h) is not getattr(Plugin, h)
            for h in ("after_send", "zip_folder", "activity_rows", "bought_song", "join_bought", "kept_folders")
        ):
            raise ValueError(
                f"plugin {plugin.id}: only Pomona's own plugins may use the after_send, zip_folder, activity_rows, "
                "bought_song, join_bought and kept_folders hooks"
            )
        if source and plugin.hands_off_default:
            raise ValueError(f"plugin {plugin.id}: only Pomona's own plugins may start hands-off")
        theirs = {d for p in self._plugins.values() for d in p.data_folders}
        if set(plugin.data_folders) & (theirs | POMONAS_FOLDERS):
            raise ValueError(f"plugin {plugin.id}: a data folder of its own is another's")
        if stored:
            from .. import config

            taken_keys = set(config.DEFAULTS) | set(stored_keys())
            if len(set(stored)) != len(stored) or taken_keys & set(stored):
                raise ValueError(f"plugin {plugin.id}: a setting's stored_as names another setting")
        if plugin.cleanup_tools:
            from ..cleanup import registry as cleanup

            tools = {t.id for t in cleanup.tools()} | {t.id for p in self._plugins.values() for t in p.cleanup_tools}
            if tools & {t.id for t in plugin.cleanup_tools}:
                raise ValueError(f"plugin {plugin.id}: a cleanup tool of its own has another's id")
        if not aliases:
            return
        from ..jobs import model

        taken = set(model.DEVICE_KINDS | model.LOCAL_KINDS)
        for p in self._plugins.values():
            taken |= {f"{p.id}.{k.name}" for k in p.jobs} | {a for k in p.jobs for a in k.aliases}
        if len(set(aliases)) != len(aliases) or taken & set(aliases):
            raise ValueError(f"plugin {plugin.id}: an alias of its job kinds names another kind")

    def kind(self, name: object) -> tuple[Plugin, JobKind] | None:
        """A plugin's kind of job by its name ("<plugin id>.<name>") or one of its aliases; None for any other."""
        if not isinstance(name, str):
            return None
        pid, dot, short = name.partition(".")
        for p in self.plugins():
            for k in p.jobs:
                if (dot and p.id == pid and k.name == short) or name in k.aliases:
                    return p, k
        return None

    def unregister(self, plugin_id: str) -> None:
        self._plugins.pop(plugin_id, None)
        self._source.pop(plugin_id, None)
        self._api.pop(plugin_id, None)
        self._off.pop(plugin_id, None)

    def api(self, plugin_id: str) -> int:
        """The plugin API version a registered plugin was written for."""
        return self._api.get(plugin_id, API)

    def source(self, plugin_id: str) -> str:
        """The plugin folder it was loaded from; "" for one of Pomona's own."""
        return self._source.get(plugin_id, "")

    def switch_off(self, plugin_id: str, why: str) -> None:
        """Off for the rest of this run, with why (shown in Settings and logged once)."""
        if plugin_id in self._plugins and plugin_id not in self._off:
            log.warning("plugin %s is switched off for this run: %s", plugin_id, why)
            self._off[plugin_id] = why[:300]

    def off(self, plugin_id: str) -> str:
        """Why it is switched off for this run ("" while it isn't)."""
        return self._off.get(plugin_id, "")

    def plugins(self) -> list[Plugin]:
        return list(self._plugins.values())

    def get(self, plugin_id: object) -> Plugin | None:
        return self._plugins.get(plugin_id) if isinstance(plugin_id, str) else None


REGISTRY = Registry()
_said: set[str] = set()  # stored values already reported as unusable, so a poll doesn't repeat them


def _stored() -> Mapping[str, object]:
    from .. import config

    raw = config.settings().get("plugins")
    return raw if isinstance(raw, dict) else {}


def stored_keys() -> dict[str, Setting]:
    """The settings Pomona's own plugins keep at the top of settings.json (Setting.stored_as), by that key: every
    registered plugin's, switched on or not, so they are always checked when saved."""
    return {s.stored_as: s for p in REGISTRY.plugins() for s in p.settings if s.stored_as}


def stored_defaults() -> dict[str, object]:
    return {k: s.default for k, s in stored_keys().items()}


def take_stored(changes: dict[str, dict[str, object]]) -> dict[str, object]:
    """The checked changes to settings kept at the top of settings.json (stored_as), taken out of changes (from
    check_changes) and keyed where they are saved."""
    out: dict[str, object] = {}
    for pid, ch in changes.items():
        p, own = REGISTRY.get(pid), ch.get("settings")
        if p is None or not isinstance(own, dict):
            continue
        for s in p.settings:
            if s.stored_as and s.key in own:
                out[s.stored_as] = own.pop(s.key)
        if not own:
            ch.pop("settings", None)
    return out


def config_of(plugin: Plugin, stored: Mapping[str, object] | None = None) -> Config:
    """A plugin's settings, each checked; an unusable stored value reads as its default (logged once)."""
    entry = (stored if stored is not None else _stored()).get(plugin.id)
    entry = entry if isinstance(entry, dict) else {}
    own = entry.get("settings")
    own = own if isinstance(own, dict) else {}
    if any(s.stored_as for s in plugin.settings):  # kept at the top of settings.json (Setting.stored_as)
        from .. import config

        top = config.settings()
        own = {**own, **{s.key: top[s.stored_as] for s in plugin.settings if s.stored_as and s.stored_as in top}}
    values: dict[str, object] = {}
    for s in plugin.settings:
        v = own.get(s.key, s.default)
        try:
            values[s.key] = s.check(v)
        except ValueError as e:
            why = f"plugin {plugin.id}: setting {s.key}: {e}; its default is used"
            if why not in _said:
                _said.add(why)
                log.warning("%s", why)
            values[s.key] = s.default
    return Config(
        enabled=entry.get("enabled") is True,
        hands_off=entry["hands_off"] if isinstance(entry.get("hands_off"), bool) else plugin.hands_off_default,
        drop_go=entry["drop_go"] if isinstance(entry.get("drop_go"), bool) else plugin.drop_go_default,
        settings=values,
    )


def first_start() -> list[str]:
    """At start-up, before anything reads the switches: each of Pomona's own plugins that has a say in its first
    switch (Plugin.starts_on) and has no switch stored yet gets one, decided once and saved, so the owner's switch
    decides from then on. Nothing is decided while settings.json can't be read (it would be written over). Returns
    what was decided, as logged."""
    from .. import config

    try:
        stored = json.loads(config.SETTINGS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        stored = {}
    except (OSError, ValueError) as e:
        log.warning("plugins' first switches not decided: %s can't be read (%s)", config.SETTINGS.name, e)
        return []
    if not isinstance(stored, dict):  # JSON, but not one {...} object: the settings can't be read either
        log.warning("plugins' first switches not decided: %s isn't one object", config.SETTINGS.name)
        return []
    plugs = stored.get("plugins")
    plugs = plugs if isinstance(plugs, dict) else {}
    changes: dict[str, dict[str, object]] = {}
    said = []
    for p in REGISTRY.plugins():
        entry = plugs.get(p.id)
        if REGISTRY.source(p.id) or type(p).starts_on is Plugin.starts_on:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("enabled"), bool):
            continue
        try:
            why = p.starts_on()
        except Exception:  # broad on purpose: asked again at the next start rather than decided wrongly
            log.warning("plugin %s: its first switch wasn't decided", p.id, exc_info=True)
            continue
        changes[p.id] = {"enabled": bool(why)}
        said.append(f"{p.name} starts switched {'on: ' + str(why) if why else 'off'}"[:MAX_TEXT])
    if changes:
        config.save_settings({"plugins": changes})
        for line in said:
            log.info("%s", line)
    return said


def enabled() -> list[tuple[Plugin, Config]]:
    """The plugins switched on (and not switched off for this run), each with its settings, in registry order."""
    stored = _stored()
    out = []
    for p in REGISTRY.plugins():
        c = config_of(p, stored)
        if c.enabled and not REGISTRY.off(p.id):
            out.append((p, c))
    return out


def failed(plugin: Plugin, what: str, e: BaseException) -> str:
    """A plugin's hook or job raised e: logged with its traceback, and what to show. A ValueError or an OSError is
    the plugin saying it can't (a folder not set, a file gone, a zip refused): the plugin stays on. Anything else is
    a mistake in the plugin: it is switched off for the rest of this run, and Pomona carries on."""
    why = f"{what}: {type(e).__name__}: {e}"[:300]
    log.warning("plugin %s: %s failed", plugin.id, what, exc_info=e)
    if not isinstance(e, (ValueError, OSError)):
        REGISTRY.switch_off(plugin.id, f"it raised an error in {why}")
    return why


def check_changes(changes: object) -> dict[str, dict[str, object]]:
    """A change to the "plugins" setting, checked: {id: {"enabled"?, "hands_off"?, "drop_go"?, "settings"?: {...}}}.
    ValueError naming the plugin and key for anything it may not hold."""
    if not isinstance(changes, dict):
        raise ValueError("must be an object of plugin ids")
    out: dict[str, dict[str, object]] = {}
    for pid, ch in changes.items():
        p = REGISTRY.get(pid)
        if p is None:
            raise ValueError(f"no plugin {pid!r}")
        if not isinstance(ch, dict):
            raise ValueError(f"{pid}: must be an object")
        clean: dict[str, object] = {}
        for k, v in ch.items():
            if k in FRAMEWORK:
                if not isinstance(v, bool):
                    raise ValueError(f"{pid}: {k}: must be true or false")
                clean[k] = v
            elif k == "settings":
                clean["settings"] = _check_own(p, v)
            else:
                raise ValueError(f"{pid}: unknown setting {k!r}")
        out[pid] = clean
    return out


def _check_own(p: Plugin, v: object) -> dict[str, object]:
    if not isinstance(v, dict):
        raise ValueError(f"{p.id}: settings must be an object")
    known = {s.key: s for s in p.settings}
    clean: dict[str, object] = {}
    for k, val in v.items():
        s = known.get(k)
        if s is None:
            raise ValueError(f"{p.id}: unknown setting {k!r}")
        try:
            clean[k] = s.check(val)
        except ValueError as e:
            raise ValueError(f"{p.id}: {s.label}: {e}") from None
    return clean


def merge(stored: object, changes: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    """The "plugins" value to save: the stored one with the checked changes laid over it, plugin by plugin and key
    by key (a plugin's own settings too). Entries of plugins this version doesn't have stay as they were."""
    out: dict[str, object] = {k: v for k, v in stored.items()} if isinstance(stored, dict) else {}
    for pid, ch in changes.items():
        old = out.get(pid)
        entry: dict[str, object] = dict(old) if isinstance(old, dict) else {}
        for k, v in ch.items():
            if k == "settings" and isinstance(v, dict):
                prev = entry.get("settings")
                entry["settings"] = {**(prev if isinstance(prev, dict) else {}), **v}
            else:
                entry[k] = v
        out[pid] = entry
    return out


def album_policy(folder: Path | str, album_artist: str | None) -> AlbumPolicy:
    """The policy for an album: the first plugin switched on that owns it, else Pomona's general rules. A plugin
    whose hook fails is logged and passed over (its albums then get the general rules)."""
    folder = Path(folder)
    for p, c in enabled():
        try:
            pol = p.album_policy(folder, album_artist, c.settings)
            if pol is not None and not isinstance(pol, AlbumPolicy):
                raise TypeError(f"album_policy returned {type(pol).__name__}, not an AlbumPolicy")
        except Exception as e:  # noqa: BLE001 - a plugin's mistake must not stop the album (general rules)
            failed(p, f"album_policy for {folder.name}", e)
            continue
        if pol is not None:
            return pol if pol.owner else dataclasses.replace(pol, owner=p.id)
    return GENERAL


def view(plugin: Plugin, c: Config) -> dict[str, object]:
    """A plugin as Settings shows it: what it is, its switches, and each setting with its value."""
    return {
        "id": plugin.id,
        "name": plugin.name,
        "description": plugin.description,
        "enabled": c.enabled,
        "hands_off": c.hands_off,
        "drop_go": c.drop_go,
        "watches": bool(plugin.watch_every),
        "place": plugin.place,
        "claims_drops": plugin.claims_drops,
        "source": REGISTRY.source(plugin.id),
        "off": REGISTRY.off(plugin.id),
        "settings": [{**s.view(), "value": c.settings[s.key]} for s in plugin.settings],
    }


# ---- API 2: the hooks the app's own jobs ask (a send, a preview, a replace, filing), like album_policy -------------
def _failed_here(plugin: Plugin, what: str, e: BaseException) -> str:
    """A hook of the app's own jobs raised: a plugin's mistake switches it off (failed); one of Pomona's own plugins
    stays on, as the app's own code would, and the failure is logged."""
    if plugin.part_of_pomona:
        log.warning("plugin %s: %s failed", plugin.id, what, exc_info=e)
        return f"{what}: {type(e).__name__}: {e}"[:300]
    return failed(plugin, what, e)


def album_contributors() -> list[Contributor]:
    """The album check contributors of the plugins switched on, in registry order (core/albumcheck.decide)."""
    out = []
    for p, c in enabled():
        if type(p).album_checks is not Plugin.album_checks:
            out.append(Contributor(p.id, p.name, functools.partial(_album_checks, p, c.settings)))
    return out


def _album_checks(plugin: Plugin, settings: dict[str, object], album: AlbumData) -> AlbumFindings | None:
    try:
        return plugin.album_checks(album, settings)
    except Exception as e:
        _failed_here(plugin, f"album_checks for {album['folder'].name}", e)
        raise  # albumcheck notes it, and the album goes on without its findings


def holds_folder(folder: Path, flagged: tuple[str, ...]) -> str:
    """Why a plugin switched on holds a sent album's folder (the first that does, in registry order), or "". One
    that raises holds it, saying it couldn't check it."""
    for p, c in enabled():
        try:
            why = p.holds_folder(folder, flagged, c.settings)
            if not isinstance(why, str):
                raise TypeError(f"holds_folder returned {type(why).__name__}, not text")
        except Exception as e:  # noqa: BLE001 - fail closed: a folder held can be filed later, one moved too early can't
            _failed_here(p, f"holds_folder for {folder.name}", e)
            return f"{p.name} couldn't check it ({type(e).__name__})"
        if why:
            return why[:300]
    return ""


def folder_moved(old: Path, new: Path) -> None:
    """Tell each plugin switched on that a sent album's folder moved. One that raises is logged; the move stands."""
    for p, c in enabled():
        try:
            p.folder_moved(old, new, c.settings)
        except Exception as e:  # noqa: BLE001 - the move stands; the plugin's records are its own to find again
            _failed_here(p, f"folder_moved for {new.name}", e)


def after_send(sent: SentAlbum) -> dict[str, object]:
    """What the plugins switched on add to a send's result once its session has closed (Plugin.after_send), asked in
    registry order: the first to give a key keeps it. One that raises is logged and adds nothing (the send stands; a
    folder it didn't move can be filed later)."""
    out: dict[str, object] = {}
    for p, c in enabled():
        if type(p).after_send is Plugin.after_send:
            continue
        try:
            got = p.after_send(sent, c.settings)
            if got is not None and not isinstance(got, Mapping):
                raise TypeError(f"after_send returned {type(got).__name__}, not a mapping")
        except Exception as e:  # noqa: BLE001 - the send has ended well; a plugin's mistake is logged, never raised
            _failed_here(p, f"after_send for {sent.folder.name}", e)
            continue
        for k, v in (got or {}).items():
            out.setdefault(str(k), v)
    return out


def zip_folder() -> tuple[Path, str] | None:
    """Where a plugin switched on has dropped zips extracted (Plugin.zip_folder: the first to name a folder that is
    there, with why), or None for Pomona's own unzipped folder (zips.destination)."""
    for p, c in enabled():
        if type(p).zip_folder is Plugin.zip_folder:
            continue
        try:
            got = p.zip_folder(c.settings)
            if got is not None and not (isinstance(got, tuple) and len(got) == 2 and isinstance(got[1], str)):
                raise TypeError("zip_folder returned something other than (folder, why)")
        except Exception as e:  # noqa: BLE001 - a plugin's mistake: the zip goes to Pomona's own folder
            _failed_here(p, "zip_folder", e)
            continue
        if got is not None and Path(got[0]).is_dir():
            return Path(got[0]), got[1]
    return None


def own_setting(plugin_id: str, key: str) -> object | None:
    """One checked setting of a plugin that is switched on (and not off for this run), or None when it is off, isn't
    registered or has no such setting: for a plugin that reads another feature's folder only while it is on, without
    importing it (Convert to MP3 and the incoming folder)."""
    p = REGISTRY.get(plugin_id)
    if p is None or REGISTRY.off(plugin_id):
        return None
    c = config_of(p)
    return c.settings.get(key) if c.enabled else None


def program_folders(program: str) -> list[str]:
    """The folders the plugins switched on name for a program (programs.py), in registry order; "" ones left out."""
    out = []
    for p, c in enabled():
        try:
            f = p.program_folder(program, c.settings)
            if not isinstance(f, str):
                raise TypeError(f"program_folder returned {type(f).__name__}, not text")
        except Exception as e:  # noqa: BLE001 - a plugin's mistake: look elsewhere
            _failed_here(p, f"program_folder for {program}", e)
            continue
        if f:
            out.append(f)
    return out


def matching() -> bool:
    """Whether a plugin switched on matches albums (match_album): imports and Ready to import then ask it."""
    return any(type(p).match_album is not Plugin.match_album for p, _c in enabled())


def match_album(ask: MatchAsk) -> MatchAnswer | None:
    """The first answer a plugin switched on gives for an album (core/albummatch.resolve asks it through here), with the
    plugin's id and name on it. One that raises, or answers in another shape, gives an undecided answer saying so: the
    rules' answer then stands."""
    for p, c in enabled():
        if type(p).match_album is Plugin.match_album:
            continue
        try:
            got = p.match_album(ask, c.settings)
            if got is not None and not isinstance(got, MatchAnswer):
                raise TypeError(f"match_album returned {type(got).__name__}, not a MatchAnswer")
        except Exception as e:  # noqa: BLE001 - a plugin's mistake leaves the rules' answer, never stops the import
            why = f"{p.name} failed ({_failed_here(p, f'match_album for {ask.folder.name}', e)})"
            return MatchAnswer(False, why=why, plugin=p.id, by=p.name)
        if got is not None:
            return dataclasses.replace(got, plugin=p.id, by=p.name)
    return None


def kept_folders() -> list[Path]:
    """The folders the plugins switched on keep (Plugin.kept_folders): Pomona reads them and never writes there. Empty
    with every such plugin off or no folder set. One that raises, or names something that isn't a full path, adds
    nothing and is logged (the plugin's problem)."""
    out: list[Path] = []
    for p, c in enabled():
        if type(p).kept_folders is Plugin.kept_folders:
            continue
        try:
            got = [Path(f) for f in p.kept_folders(c.settings)]
        except Exception as e:  # noqa: BLE001 - a plugin's mistake: its folder isn't kept, and nothing stops
            _failed_here(p, "kept_folders", e)
            continue
        out += [f for f in got if f.is_absolute() or ntpath.isabs(os.fspath(f))]
    return out


def kept(path: str | os.PathLike[str]) -> bool:
    """Whether a file or folder is inside a kept folder (and outside the music folders, where Pomona works): the one
    rule the core and the plugins ask before they write, rename or move anything (17 Dec 2026). With no plugin
    switched on that keeps a folder, nothing is kept. Compared as the platform compares paths (Windows folds case and
    separators)."""
    from .. import config

    folders = kept_folders()
    if not folders:
        return False
    p = os.fspath(path)
    return any(_under(p, str(k)) for k in folders) and not any(_under(p, str(r)) for r in config.library_roots())


def _under(path: str, root: str) -> bool:
    a, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(root))
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def bought_song(song: BoughtSong) -> BoughtUse | None:
    """The first plugin switched on that wants a bought song (Plugin.bought_song), asked in registry order: its answer
    with the plugin's id on it. One that raises, or answers in another shape, is logged and passed over."""
    for p, c in enabled():
        if type(p).bought_song is Plugin.bought_song:
            continue
        try:
            got = p.bought_song(song, c.settings)
            if got is not None and not isinstance(got, BoughtUse):
                raise TypeError(f"bought_song returned {type(got).__name__}, not a BoughtUse")
        except Exception as e:  # noqa: BLE001 - a plugin's mistake leaves the song where it is, never stops the look
            _failed_here(p, f"bought_song for {song.name}", e)
            continue
        if got is not None:
            return dataclasses.replace(got, plugin=p.id)
    return None


def join_bought(
    use: BoughtUse, song: BoughtSong, mp3: Path, say: Callable[[str], object], backup_dir: Path
) -> dict[str, object]:
    """The plugin that wanted a bought song (use.plugin) places its MP3 (Plugin.join_bought) and says what it did.
    ValueError, in the owner's words, when it can't (it is switched off, or it refused the song, or it failed: a
    mistake in it is logged and shown as its problem, and says so here)."""
    found = next(((p, c) for p, c in enabled() if p.id == use.plugin), None)
    if found is None or type(found[0]).join_bought is Plugin.join_bought:
        raise ValueError(f"{use.plugin or 'the plugin that wanted it'} is switched off now: the song was left as it is")
    p, c = found
    try:
        got = p.join_bought(song, mp3, use, c.settings, say, backup_dir)
        if not isinstance(got, Mapping):
            raise TypeError(f"join_bought returned {type(got).__name__}, not a mapping")
    except ValueError, OSError:
        raise
    except Exception as e:
        raise ValueError(f"{p.name} failed ({_failed_here(p, f'join_bought for {song.name}', e)})") from e
    return dict(got)


def housekeeping(now: float) -> None:
    """Asks each plugin switched on to tidy its own state folder (Plugin.housekeeping). One that raises is logged."""
    for p, c in enabled():
        if type(p).housekeeping is Plugin.housekeeping:
            continue
        try:
            p.housekeeping(now, c.settings)
        except Exception as e:  # noqa: BLE001 - tidying is never worth stopping the app for
            _failed_here(p, "housekeeping", e)


def cleanup_tools() -> list[CleanupTool]:
    """The Cleanup tools of the plugins switched on, in registry order."""
    return [t for _p, t in placed_tools()]


def placed_tools() -> list[tuple[Plugin, CleanupTool]]:
    """Each Cleanup tool of the plugins switched on, with its plugin (whose place says whether its plans show there)."""
    return [(p, t) for p, _c in enabled() for t in p.cleanup_tools]


# ---- window files (Plugin.ui_scripts, ui_styles) and what the installed app carries (Plugin.shipped, selfcheck) ----
def home(plugin: Plugin) -> Path:
    """The folder of one of Pomona's own plugins' package (where its window files are)."""
    f = sys.modules[type(plugin).__module__].__file__
    if not f:
        raise ValueError(f"plugin {plugin.id}: its module has no file")
    return Path(f).resolve().parent


def ui_file(plugin_id: str, name: str) -> Path | None:
    """A window file a plugin switched on names, for /static/plugins/<id>/<name>: only a name it declares, inside its
    package (a plugin from a folder: still the files the owner trusted). None for anything else."""
    p = REGISTRY.get(plugin_id)
    if p is None or not config_of(p).enabled or REGISTRY.off(p.id):
        return None
    # the path is made from the plugin's own copy of the name, never the request's: only a name it declares
    own = next((n for n in (*p.ui_scripts, *p.ui_styles) if n == name), None)
    if own is None:
        return None
    if REGISTRY.source(p.id):
        from . import external

        return external.ui_file(p.id, own)
    pkg = home(p)
    f = (pkg / own).resolve()
    return f if pkg in f.parents and f.is_file() else None


def selfcheck(plugins: list[Plugin]) -> list[str]:
    """What the installed app is missing for these of Pomona's own plugins, switched on or not: their window files,
    and what each one's own selfcheck finds (a selfcheck that raises is a problem too)."""
    problems = []
    for p in plugins:
        try:
            pkg = home(p)
            problems += [f"{p.id}: {n}" for n in (*p.ui_scripts, *p.ui_styles) if not (pkg / n).is_file()]
            found = p.selfcheck()
            if not isinstance(found, list) or not all(isinstance(x, str) for x in found):
                raise TypeError(f"selfcheck returned {type(found).__name__}, not a list of text")
            problems += [f"{p.id}: {x}"[:MAX_TEXT] for x in found]
        except Exception as e:  # noqa: BLE001 - the selfcheck lists every problem, whatever it raises
            problems.append(f"{p.id}: its selfcheck failed ({type(e).__name__}: {e})"[:MAX_TEXT])
    return problems
