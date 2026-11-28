"""The Settings switches and values as config.py stores them: each switch lands in the user's rules file as true or
false, a settings change that isn't an object or names a bad value saves nothing, and a rules file that parses but
isn't one object is reported and kept, like one that doesn't parse."""

import json

import pytest

from pomona import config


def test_each_switch_is_saved_as_true_or_false_beside_the_users_other_rules():
    config.RULES.write_text(json.dumps({"genre": "Pop", "catalog": {"country": "gb"}}), encoding="utf-8")
    config.save_rule_switches({"write_back": 0, "catalog": "yes", "fetch_cover": [], "lyrics": 1})
    saved = json.loads(config.RULES.read_text(encoding="utf-8"))
    assert saved == {
        "genre": "Pop",
        "write_back_to_source": False,
        "catalog": {"country": "gb", "enabled": True, "fetch_missing_cover": False},
        "lyrics_check": {"enabled": True},
    }
    assert config.rule_switches() == {"write_back": False, "catalog": True, "lyrics": True, "fetch_cover": False}


def test_a_switch_left_out_is_left_as_it_was():
    config.RULES.write_text(json.dumps({"lyrics_check": {"enabled": False}}), encoding="utf-8")
    config.save_rule_switches({"catalog": False})
    assert json.loads(config.RULES.read_text(encoding="utf-8")) == {
        "lyrics_check": {"enabled": False},
        "catalog": {"enabled": False},
    }


@pytest.mark.parametrize("changes", [["theme", "daylight"], "theme=daylight", None])
def test_settings_that_are_not_an_object_save_nothing(changes):
    before = config.settings()
    with pytest.raises(ValueError, match="settings must be an object"):
        config.save_settings(changes)
    assert config.settings() == before


def test_a_bad_sort_order_saves_nothing_else_either():
    before = config.settings()
    with pytest.raises(ValueError, match="setting song_sort"):
        config.save_settings({"theme": "daylight", "song_sort": {"k": "title", "dir": 2}})
    assert config.settings() == before
    assert config.save_settings({"song_sort": {"k": "title", "dir": -1}})["song_sort"] == {"k": "title", "dir": -1}


def test_a_rules_file_holding_a_list_is_reported_and_kept_aside():
    config.RULES.write_text("[1, 2]", encoding="utf-8")
    assert config.user_rules() == {}
    assert "must hold one {...} object" in config.rules_problem()
    assert config.RULES.with_name(config.RULES.name + ".bad").read_text(encoding="utf-8") == "[1, 2]"
    with pytest.raises(config.RulesFileError):
        config.save_rule_switches({"catalog": False})  # never written over while it can't be read
    assert config.RULES.read_text(encoding="utf-8") == "[1, 2]"
