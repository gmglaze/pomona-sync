"""Plugin API 2, settings (base.Setting): a validator of the plugin's own, and settings kept at the top of
settings.json where they were before a feature became a plugin (stored_as, Pomona's own plugins only)."""

import json

import pytest

from pomona import config
from pomona.plugins import REGISTRY, Plugin, Setting, base, registry

# The plugin framework's own tests: Pomona's own Explicit content plugin is registered but stays off
pytestmark = [pytest.mark.explicit_off, pytest.mark.auto_import_off]


def _tool(v):
    if v == "":
        return ""
    if not isinstance(v, str) or not v.endswith(".tool"):
        raise ValueError("the tool must be a .tool file")
    return v


class Kept(Plugin):
    id = "kept"
    name = "Kept"
    description = "Keeps two settings where they always were (a plugin for tests)."
    settings = (
        Setting("scan", "Scan", "Scan things.", "bool", False, stored_as="kept_scan"),
        Setting("tool", "Tool", "The tool.", "path", "", validate=_tool, stored_as="kept_tool"),
        Setting("level", "Level", "How much.", "int", 3, lo=1, hi=5),
    )


@pytest.fixture
def kept():
    p = REGISTRY.register(Kept())
    yield p
    REGISTRY.unregister("kept")


def test_its_settings_are_read_where_they_always_were_with_their_defaults(kept):
    assert config.settings()["kept_scan"] is False and config.settings()["kept_tool"] == ""
    config.SETTINGS.write_text(json.dumps({"kept_scan": True, "kept_tool": "/x/a.tool"}), encoding="utf-8")
    c = registry.config_of(kept)
    assert c.settings == {"scan": True, "tool": "/x/a.tool", "level": 3}
    REGISTRY.unregister("kept")
    try:
        assert "kept_tool" in config.settings()  # what the file holds stays readable
        assert "kept_scan" not in config._defaults()
    finally:
        REGISTRY.register(kept)


def test_they_are_saved_at_the_top_whether_named_there_or_under_the_plugin(kept):
    s = config.save_settings({"kept_scan": True})
    assert s["kept_scan"] is True and "kept" not in s["plugins"]
    s = config.save_settings({"plugins": {"kept": {"enabled": True, "settings": {"tool": "/x/b.tool", "level": 4}}}})
    assert s["kept_tool"] == "/x/b.tool" and s["plugins"]["kept"] == {"enabled": True, "settings": {"level": 4}}
    assert registry.config_of(kept).settings == {"scan": True, "tool": "/x/b.tool", "level": 4}


def test_its_validator_refuses_a_value_and_nothing_is_saved(kept):
    with pytest.raises(ValueError, match=r"setting kept_tool: the tool must be a \.tool file"):
        config.save_settings({"kept_tool": "/x/a.exe", "theme": "forest"})
    with pytest.raises(ValueError, match=r"Tool: the tool must be a \.tool file"):
        config.save_settings({"plugins": {"kept": {"settings": {"tool": "relative.exe"}}}})
    assert not config.SETTINGS.exists()


def test_the_validator_checks_instead_of_the_kind(kept):
    assert config.save_settings({"kept_tool": "relative/a.tool"})["kept_tool"] == "relative/a.tool"


def test_a_stored_value_that_no_longer_checks_reads_as_its_default(kept, caplog):
    config.SETTINGS.write_text(json.dumps({"kept_tool": "/x/a.exe", "kept_scan": "yes"}), encoding="utf-8")
    assert registry.config_of(kept).settings == {"scan": False, "tool": "", "level": 3}
    assert "setting tool: the tool must be a .tool file" in caplog.text


def test_with_the_plugin_gone_its_keys_are_ignored_as_any_unknown_setting():
    s = config.save_settings({"kept_tool": "/x/a.exe"})
    assert "kept_tool" not in s


class _Other(Plugin):
    id = "other"
    name = "Other"
    description = "For tests."


@pytest.mark.parametrize("key", ["theme", "kept_scan"])
def test_stored_as_may_not_name_another_setting(kept, key):
    cls = type("O", (_Other,), {"settings": (Setting("x", "X", "x", "bool", False, stored_as=key),)})
    with pytest.raises(ValueError, match="names another setting"):
        REGISTRY.register(cls())
    assert REGISTRY.get("other") is None


def test_a_plugin_from_a_folder_may_not_keep_a_setting_at_the_top():
    cls = type("O", (_Other,), {"settings": (Setting("x", "X", "x", "bool", False, stored_as="other_x"),)})
    with pytest.raises(ValueError, match="only Pomona's own plugins"):
        REGISTRY.register(cls(), source="C:/plugins/other")


@pytest.mark.parametrize(
    "setting, why",
    [
        (Setting("x", "X", "x", "bool", False, stored_as="Not A Key"), "stored_as"),
        (Setting("x", "X", "x", "bool", False, validate="no"), "validate must be a function"),  # type: ignore[arg-type]
        (Setting("x", "X", "x", "text", "bad", validate=_tool), "a .tool file"),  # its default must pass
    ],
)
def test_a_setting_that_doesnt_describe_itself_properly_is_refused(setting, why):
    cls = type("O", (_Other,), {"settings": (setting,)})
    with pytest.raises(ValueError, match=why):
        base.check_plugin(cls)
