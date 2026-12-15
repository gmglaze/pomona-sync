"""tools/check_code.py's fences: pomona/core imports nothing from the app layers, and the explicit-content and
Auto-import code is imported only by its plugin (docs/explicit-plugin-design.html, step 1)."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("check_code", ROOT / "tools" / "check_code.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return tmp_path


def test_the_repository_keeps_inside_its_fences(check):
    assert check.fence_problems(ROOT) == []


def test_a_new_importer_of_explicit_content_is_refused(check, tmp_path):
    base = _tree(
        tmp_path,
        {
            "pomona/__init__.py": "",
            "pomona/library.py": "from .plugins.explicit_content.explicit import service\n",
            "pomona/server.py": "from .plugins.explicit_content.explicit import service\n",
            "pomona/plugins/explicit_content/explicit/__init__.py": "from . import service\n",
            "pomona/plugins/explicit_content/explicit/service.py": "from .. import config\n",
        },
    )
    got = check.fence_problems(base, allowed=("pomona.server",))
    assert got == [
        "pomona.library imports pomona.plugins.explicit_content.explicit: "
        "a plugin is reached only through the plugin API"
    ]


def test_nothing_of_the_app_imports_the_auto_import_plugin(check, tmp_path):
    """15 Dec 2026: the incoming folder is Auto-import's, and the app (zips, the send, the server, Activity, the other
    plugins) reaches it only through the plugin API (hooks), never by importing it."""
    assert "pomona.plugins.auto_import" in check.FENCED
    base = _tree(
        tmp_path,
        {
            "pomona/__init__.py": "",
            "pomona/zips.py": "def f():\n    from .plugins.auto_import import filing\n    return filing\n",
            "pomona/jobs/__init__.py": "",
            "pomona/jobs/kinds/__init__.py": "",
            "pomona/jobs/kinds/send.py": "from ...plugins.auto_import.readycheck import checker\n",
            "pomona/plugins/__init__.py": "from .auto_import import AutoImport\n",
            "pomona/plugins/auto_import/__init__.py": "from . import filing\n",
            "pomona/plugins/auto_import/filing.py": "from .. import registry\n",
        },
    )
    assert check.fence_problems(base) == [
        "pomona.jobs.kinds.send imports pomona.plugins.auto_import: a plugin is reached only through the plugin API",
        "pomona.zips imports pomona.plugins.auto_import: a plugin is reached only through the plugin API",
    ]


def test_an_import_inside_a_function_counts_too(check, tmp_path):
    base = _tree(
        tmp_path,
        {
            "pomona/__init__.py": "",
            "pomona/jobs/__init__.py": "",
            "pomona/jobs/album.py": (
                "def f():\n    from ..plugins.explicit_content.workersetup import ffmpeg\n    return ffmpeg\n"
            ),
        },
    )
    got = check.fence_problems(base, allowed=())
    assert got and got[0].startswith("pomona.jobs.album imports pomona.plugins.explicit_content.workersetup")


def test_core_importing_an_app_layer_is_refused(check, tmp_path):
    base = _tree(
        tmp_path,
        {
            "pomona/__init__.py": "",
            "pomona/core/__init__.py": "",
            "pomona/core/tagclean.py": "import json\nfrom . import fsutil\nfrom .. import config\n",
        },
    )
    assert check.fence_problems(base) == [
        "pomona.core.tagclean imports pomona.config: pomona/core imports nothing from the app layers"
    ]


def test_main_fails_on_a_fence(check, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        check, "fence_problems", lambda root: ["pomona.x imports pomona.plugins.explicit_content.explicit: no"]
    )
    assert check.main() == 1
    assert "FAIL pomona.x imports pomona.plugins.explicit_content.explicit: no" in capsys.readouterr().out
