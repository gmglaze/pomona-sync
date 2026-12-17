"""Store purchases' rows in Activity (the activity_rows hook): what became of the songs it joined or left, in plain
words, in the Done group for a fortnight ("Bought: Cike Cike (clean, iTunes) joined DIRTY BLONDE: CHEMICAL CUT as track
04; the explicit version is in _to_delete"). A song waiting for the owner ("Is this the clean version?") and one under
way are the plan's own rows, with their Go and Skip buttons; nothing here is drawn by a script of the plugin's: the
row's chip, colour, title and line are the ordinary ones."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import state

LABELS = {"bought": ("Bought", "green"), "left": ("Left alone", "amber"), "failed": ("Not joined", "red")}


def rows(state_dir: Path) -> list[dict[str, Any]]:
    """Each kept outcome as an Activity row in the Done group."""
    out = []
    for r in state.results(state_dir):
        label, tone = LABELS.get(str(r.get("state")), ("Bought", ""))
        out.append(
            {
                "id": f"purchases:{r['id']}",
                "state": str(r.get("state") or "bought"),
                "group": "done",
                "label": label,
                "tone": tone,
                "title": str(r.get("title") or ""),
                "sub": str(r.get("sub") or ""),
                "line": str(r.get("line") or ""),
                "links": {"folder": r.get("folder")} if r.get("folder") else {},
                "when": float(r.get("at") or 0.0),
            }
        )
    return out
