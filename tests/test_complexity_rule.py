"""The complexity limit (WP13): ruff's C90 is on at 15, and no file but jobs.py (until its split lands) is excused,
so a long function anywhere else fails the lint job instead of growing back."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_complexity_rule_is_on_at_15_and_excuses_only_jobs_py():
    lint = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]["lint"]
    assert "C90" in lint["select"] and lint["mccabe"]["max-complexity"] == 15
    assert not {"C90", "C901"} & set(lint.get("ignore", []))
    excused = {f for f, rules in lint.get("per-file-ignores", {}).items() if {"C90", "C901"} & set(rules)}
    assert excused <= {"pomona/jobs.py"}, excused
