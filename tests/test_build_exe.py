"""tools/build_exe.py: the PyInstaller arguments the release build and CI's build check share."""

import importlib.util
import itertools
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _build():
    spec = importlib.util.spec_from_file_location("build_exe", ROOT / "tools" / "build_exe.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_python3t_dll_is_found_beside_python_when_this_python_has_one(tmp_path):
    b = _build()
    assert b.abi3t_dll(tmp_path) is None
    (tmp_path / "python3t.dll").write_bytes(b"MZ")
    assert b.abi3t_dll(tmp_path) == tmp_path / "python3t.dll"
    (tmp_path / "abi3t-compat").mkdir()
    (tmp_path / "abi3t-compat" / "python3t.dll").write_bytes(b"MZ")  # where python.org's 3.15 keeps it
    assert b.abi3t_dll(tmp_path) == tmp_path / "abi3t-compat" / "python3t.dll"


def test_python3t_dll_is_bundled_when_present(monkeypatch, tmp_path):
    b = _build()
    dll = tmp_path / "python3t.dll"
    monkeypatch.setattr(b, "abi3t_dll", lambda base=None: dll)
    a = b.args()
    i = a.index("--add-binary")
    assert a[i + 1].startswith(str(dll)) and a[i + 1].endswith(".")
    assert a[-1] == "Pomona.pyw"


def test_no_extra_binary_without_python3t_dll(monkeypatch):
    b = _build()
    monkeypatch.setattr(b, "abi3t_dll", lambda base=None: None)
    assert "--add-binary" not in b.args()


def test_every_plugin_module_and_what_a_plugin_may_import_is_bundled(monkeypatch):
    b = _build()
    monkeypatch.setattr(b, "abi3t_dll", lambda base=None: None)
    a = b.args()
    pairs = set(itertools.pairwise(a))
    for f in (ROOT / "pomona" / "plugins").glob("*.py"):
        if f.stem != "__init__":
            assert ("--hidden-import", f"pomona.plugins.{f.stem}") in pairs, f.stem
    from pomona.plugins import bundled

    assert all(("--hidden-import", m) in pairs for m in bundled.STDLIB_MODULES)
    assert all(("--collect-submodules", m) in pairs for m in bundled.STDLIB_PACKAGES)
    assert ("--collect-all", "pypdf") in pairs and "pypdf" in bundled.LIBRARIES
    assert not set(bundled.names()) & set(b.EXCLUDE)


def test_what_a_plugin_may_import_imports_here_and_the_selfcheck_tries_it(capsys):
    import importlib

    from pomona import cli
    from pomona.plugins import bundled

    for m in bundled.names():
        importlib.import_module(m)
    cli.main(["selfcheck"])
    out = capsys.readouterr().out
    n = int(out.split("modules ok")[0].split("/")[-1])
    assert n >= len(bundled.names()) + 2
