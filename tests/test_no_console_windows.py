"""Pomona is a window without a console, so on Windows every console program it starts (ffmpeg, ffprobe, Python,
PowerShell) opens a console window of its own unless it is started with CREATE_NO_WINDOW. 1 Dec 2026: tempo detection
started ffmpeg once per song without it, and a release's songs flashed a window each. This reads every module and
checks each subprocess call passes creationflags, except the few that start a windowed program on purpose."""

import ast
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "pomona"
CALLS = {"run", "Popen", "call", "check_call", "check_output"}
# (module, program): windowed programs, started to be seen
WINDOWED = {
    ("app.py", "Edge"): "the app window itself, in Edge when pywebview can't open one",
    ("server.py", "explorer"): "Show in folder",
}


def _calls():
    for f in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"), str(f))
        for node in ast.walk(tree):
            fn = node.func if isinstance(node, ast.Call) else None
            target = fn.value if isinstance(fn, ast.Attribute) else None
            if isinstance(target, ast.Name) and target.id == "subprocess" and fn.attr in CALLS:
                yield f.relative_to(ROOT).as_posix(), node


def _program(node):
    """A short name for what the call starts, for the allow list: Edge or explorer."""
    text = ast.unparse(node.args[0]) if node.args else ""
    return "explorer" if "explorer" in text else "Edge" if "--app=" in text else text[:40]


def test_every_console_program_starts_without_a_window():
    found = list(_calls())
    assert len(found) >= 6  # the walk sees the app's calls (ffmpeg, the worker, PowerShell, the updater...)
    missing = [
        f"{where}:{node.lineno} {_program(node)}"
        for where, node in found
        if not any(k.arg == "creationflags" for k in node.keywords) and (where, _program(node)) not in WINDOWED
    ]
    assert missing == [], "start these with creationflags=CREATE_NO_WINDOW (or add a windowed program to WINDOWED)"


def test_the_allow_list_names_only_calls_that_exist():
    seen = {(where, _program(node)) for where, node in _calls()}
    assert set(WINDOWED) <= seen


def test_tempo_detection_decodes_without_a_window(tmp_path, monkeypatch):
    from pomona.core import tempo

    seen = {}

    def run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, b"\x00\x00" * 8000, b"")

    monkeypatch.setattr(tempo.subprocess, "run", run)
    song = tmp_path / "01 Song.mp3"
    song.write_bytes(b"ID3")
    tempo.decode(song, "ffmpeg", 1.0)
    assert seen["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert seen["stdin"] is subprocess.DEVNULL


@pytest.mark.skipif(not hasattr(subprocess, "CREATE_NO_WINDOW"), reason="Windows only")
def test_on_windows_the_flag_is_the_real_one():
    from pomona.core import tempo

    assert tempo.NO_WINDOW == subprocess.CREATE_NO_WINDOW != 0
