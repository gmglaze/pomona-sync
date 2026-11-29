"""tools/smoke_test.py, the release build's last check: a selfcheck that hangs or fails says why."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name == "nt", reason="the fake Pomona.exe is a POSIX script")


def _smoke():
    spec = importlib.util.spec_from_file_location("smoke_test", ROOT / "tools" / "smoke_test.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _build(tmp_path, body):
    d = tmp_path / "dist" / "Pomona"
    (d / "_internal" / "pomona" / "ui").mkdir(parents=True)
    (d / "_internal" / "pomona" / "ui" / "index.html").write_text("<!doctype html>", encoding="utf-8")
    exe = d / "Pomona.exe"
    exe.write_text(f"#!{sys.executable}\nimport os, sys, time\nout = sys.argv[3]\n{body}\n", encoding="utf-8")
    exe.chmod(0o755)
    return d


def test_a_selfcheck_that_passes_passes(tmp_path, capsys):
    d = _build(tmp_path, "open(out, 'w').write('Pomona 9 selfcheck: 3/3 modules ok\\n')")
    assert _smoke().main(str(d)) == 0
    assert "3/3 modules ok" in capsys.readouterr().out


def test_a_selfcheck_that_hangs_fails_and_prints_where_it_hung(tmp_path, capsys, monkeypatch):
    d = _build(
        tmp_path,
        "open(out + '.stacks', 'w').write('Thread 0x1 (most recent call first):\\n  File clr.py')\ntime.sleep(30)",
    )
    m = _smoke()
    monkeypatch.setattr(m, "TIMEOUT", 2)
    assert m.main(str(d)) == 1
    got = capsys.readouterr().out
    assert "did not finish in 2 s" in got and "where it hung" in got and "File clr.py" in got


def test_a_startup_error_in_app_log_is_printed(tmp_path, capsys):
    body = (
        "d = os.environ['POMONA_DATA']; os.makedirs(d)\n"
        "open(os.path.join(d, 'app.log'), 'w').write('ImportError: no clr')\nsys.exit(1)"
    )
    assert _smoke().main(str(_build(tmp_path, body))) == 1
    got = capsys.readouterr().out
    assert "wrote no report" in got and "ImportError: no clr" in got
