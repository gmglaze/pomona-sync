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
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..core.albumpolicy import GENERAL, AlbumPolicy
from .base import Plugin, check_plugin

log = logging.getLogger(__name__)

FRAMEWORK = ("enabled", "hands_off", "drop_go")  # the keys every plugin's entry has besides its settings


@dataclass(frozen=True)
class Config:
    """A plugin's settings as read back and checked."""

    enabled: bool
    hands_off: bool  # what it finds on its own goes straight through, without waiting for Go
    drop_go: bool  # a drop of its files goes straight through
    settings: dict[str, object]


class Registry:
    """The plugins in the order they were registered: the order Settings lists them and drops are offered to them."""

    def __init__(self) -> None:
        self._plugins: dict[str, Plugin] = {}

    def register(self, plugin: Plugin) -> Plugin:
        check_plugin(type(plugin))
        if plugin.id in self._plugins:
            raise ValueError(f"a plugin named {plugin.id} is already registered")
        self._plugins[plugin.id] = plugin
        return plugin

    def unregister(self, plugin_id: str) -> None:
        self._plugins.pop(plugin_id, None)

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


def config_of(plugin: Plugin, stored: Mapping[str, object] | None = None) -> Config:
    """A plugin's settings, each checked; an unusable stored value reads as its default (logged once)."""
    entry = (stored if stored is not None else _stored()).get(plugin.id)
    entry = entry if isinstance(entry, dict) else {}
    own = entry.get("settings")
    own = own if isinstance(own, dict) else {}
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
        hands_off=entry.get("hands_off") is True,
        drop_go=entry["drop_go"] if isinstance(entry.get("drop_go"), bool) else plugin.drop_go_default,
        settings=values,
    )


def enabled() -> list[tuple[Plugin, Config]]:
    """The plugins switched on, each with its settings, in registry order."""
    stored = _stored()
    out = []
    for p in REGISTRY.plugins():
        c = config_of(p, stored)
        if c.enabled:
            out.append((p, c))
    return out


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
        except Exception:  # broad on purpose: a plugin's mistake must not stop the album; it gets the general rules
            log.exception("plugin %s: album_policy failed for %s", p.id, folder.name)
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
        "claims_drops": plugin.claims_drops,
        "settings": [{**s.view(), "value": c.settings[s.key]} for s in plugin.settings],
    }
