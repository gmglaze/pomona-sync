"""The repository's PowerShell scripts parse in Windows PowerShell 5.1, the one every Windows computer has.

There is no PowerShell here, so these check the two mistakes that have stopped a script before it ran:
  - "$name:" in a double-quoted string, which PowerShell reads as a variable on a drive called name (as in
    $env:PATH) and refuses to parse unless name is one of its scopes or drives; "${name}:" is the way to write it.
  - a character beyond ASCII: Windows PowerShell reads a file without a byte order mark in the computer's own code
    page, so such a character turns into others and can break a string.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = sorted(p for p in ROOT.rglob("*.ps1") if ".git" not in p.parts and ".venv" not in p.parts)

# Scope modifiers and the drives PowerShell always has, which may come before a colon in a variable's name
_SCOPES = {"env", "global", "local", "private", "script", "using", "function", "variable", "alias", "workflow"}
_DRIVE_VAR = re.compile(r"(?<![{`$])\$([A-Za-z_][A-Za-z0-9_]*):")


def _code_lines(text: str):
    """(line number, line) outside comments: # lines and <# ... #> blocks."""
    in_block = False
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if in_block:
            if "#>" in s:
                in_block = False
            continue
        if s.startswith("<#"):
            in_block = "#>" not in s
            continue
        if s.startswith("#"):
            continue
        yield n, line


def drive_variables(text: str) -> list[str]:
    """Each "$name:" PowerShell would read as a variable on a drive it doesn't have, as "line: $name:"."""
    found = []
    for n, line in _code_lines(text):
        for m in _DRIVE_VAR.finditer(line):
            if m.group(1).lower() not in _SCOPES:
                found.append(f"{n}: ${m.group(1)}:")
    return found


def test_there_are_scripts_to_check():
    assert SCRIPTS, "no .ps1 files found: the checks below would pass on nothing"


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_variable_reads_as_a_drive(script: Path):
    assert drive_variables(script.read_text(encoding="ascii", errors="replace")) == []


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_ascii_only(script: Path):
    data = script.read_bytes()
    bad = [i for i, b in enumerate(data) if b > 0x7F]
    assert not bad, f"{len(bad)} byte(s) beyond ASCII, the first at offset {bad[0]}"


def test_the_check_finds_the_mistake():
    assert drive_variables('Say "no ffmpeg in $Ffmpeg: the worker looks on PATH"') == ["1: $Ffmpeg:"]
    assert drive_variables('Say "no ffmpeg in ${Ffmpeg}: the worker looks on PATH"') == []
    assert drive_variables('$p = "$env:ProgramData"; $u = "$env:USERDOMAIN\\$env:USERNAME"') == []
    assert drive_variables('$x = "$script:count and $Using:item"') == []
    assert drive_variables("# a comment about $Ffmpeg: is fine") == []
    assert drive_variables("<#\n$Help: text\n#>\n$a = 1") == []
