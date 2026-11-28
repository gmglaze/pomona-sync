"""The local pre-commit hooks run the same ruff as CI, so a commit that passes here passes the lint job too."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_pre_commit_runs_the_ruff_that_ci_pins():
    pinned = re.search(r"^ruff==(\S+)$", (ROOT / "requirements-dev.txt").read_text(encoding="utf-8"), re.M)
    hook = re.search(
        r"ruff-pre-commit\n\s+rev: ([0-9a-f]{40})  # frozen: v(\S+)$",
        (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"),
        re.M,
    )
    assert pinned and hook, "ruff's pin in requirements-dev.txt or its frozen rev in .pre-commit-config.yaml is missing"
    assert hook.group(2) == pinned.group(1), "bump the ruff-pre-commit rev with ruff in requirements-dev.txt"


def test_blame_skips_only_named_commits():
    lines = (ROOT / ".git-blame-ignore-revs").read_text(encoding="utf-8").splitlines()
    revs = [ln for ln in lines if ln.strip() and not ln.startswith("#")]
    assert revs and all(re.fullmatch(r"[0-9a-f]{40}", r) for r in revs), "full commit hashes only, one per line"
