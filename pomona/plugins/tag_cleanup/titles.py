"""Tag cleanup's title rules, plain functions with no files: an underscore left in a song's title once Pomona has done
what it settles on its own. That is Apple's official title for a song the catalogue matched, and an underscore in an
English contraction or possessive made an apostrophe ("We_ll" -> "We'll", core/tagclean.fix_contractions). What is
left most often stands for a character a file name can't hold (' : / ? and so on), and which one depends on what the
title says, so the plugin lists the song with its choices, the likeliest first, for the owner to pick (4 Dec 2026).
No word list or service guesses further: what the rules don't settle, the owner does."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...core.models import AlbumData, AlbumFindings

ID = "tags"  # the plugin's id: its findings are kept in each import's report under it
MAX_CHOICES = 6
QUESTION = re.compile(  # the word may end at an underscore ("Why_ Not"), which \b doesn't see as an end
    r"^\W*(what|why|who|whose|how|where|when|is|are|am|do|does|did|can|could|will|would|should|was|were|have|has)"
    r"(?![^\W_])",
    re.I,
)
SHORT_CAPS = re.compile(r"(?<![^\W_])[A-Z0-9]{1,3}_[A-Z0-9]{1,3}(?![^\W_])")  # "AC_DC": a slash between initials


def leftover(title: str | None) -> bool:
    """Whether a title still has an underscore."""
    return bool(title) and "_" in str(title)


def _spaced(t: str, ch: str) -> str:
    """Each underscore, with the spaces around it, made ch (" / ", ": ")."""
    return re.sub(r"\s*_\s*", ch, t).strip()


def _tight(t: str, ch: str) -> str:
    """Each underscore made ch, a space after it kept ("Why_ Not" -> "Why? Not")."""
    return re.sub(r"\s*_", ch, t).strip()


CANDIDATES: dict[str, Callable[[str], str]] = {
    "apostrophe": lambda t: t.replace("_", "'"),
    "colon": lambda t: _spaced(t, ": "),
    "question": lambda t: _tight(t, "?"),
    "exclaim": lambda t: _tight(t, "!"),
    "slash": lambda t: _spaced(t, " / "),
    "slash_tight": lambda t: t.replace("_", "/"),
    "dash": lambda t: _spaced(t, " - "),
    "period": lambda t: _tight(t, "."),
    "space": lambda t: re.sub(r"\s+", " ", t.replace("_", " ")).strip(),
}


def _order(title: str) -> list[str]:
    """The candidates for this title, likeliest first, from where its underscores sit."""
    question = bool(QUESTION.match(title))
    if re.search(r"\s_\s", title):  # " _ ": a list of parts ("Song A _ Song B")
        return ["slash", "dash", "colon", "space"]
    if re.search(r"_\s", title):  # "Title_ Subtitle", "Why_ Because"
        first = ["question", "colon"] if question else ["colon", "question"]
        return [*first, "exclaim", "period", "dash", "apostrophe"]
    if title.rstrip().endswith("_"):  # "What Now_"
        return ["question", "exclaim", "period"] if question else ["exclaim", "question", "period"]
    if SHORT_CAPS.search(title):  # "AC_DC"
        return ["slash_tight", "apostrophe", "space", "dash"]
    return ["apostrophe", "space", "slash_tight", "dash", "colon"]


def choices(title: str) -> list[str]:
    """The titles its underscores could stand for, likeliest first, each once, at most MAX_CHOICES; never the title
    as it is (Keep as is is the owner's own choice) nor one that still has an underscore."""
    out: list[str] = []
    for name in _order(title):
        t = CANDIDATES[name](title)
        if t and t != title and "_" not in t and t not in out:
            out.append(t)
    return out[:MAX_CHOICES]


def findings(album: AlbumData) -> AlbumFindings | None:
    """The album's songs whose title, as the import will write it, keeps an underscore: a note for the review and
    History, and the songs (number, file, title) kept in the report for the plugin's Cleanup tab. An album a plugin's
    policy owns (with its own title rules) or one whose titles are kept as they are is left alone."""
    pol = album["policy"]
    if pol.owner or pol.keep_titles:
        return None
    titles = album["titles"]
    left = []
    for t in album["tracks"]:
        n = t["n"]
        title = (titles.get(n) or titles.get(str(n)) if n is not None else None) or t["title"]
        if n is not None and leftover(title):
            left.append({"n": n, "file": t["file"], "title": title})
    if not left:
        return None
    named = ", ".join(f"{x['n']:02d} {x['title']}" for x in left[:3]) + (", ..." if len(left) > 3 else "")
    many = f"{len(left)} titles keep" if len(left) > 1 else "1 title keeps"
    note = (
        f"Tag cleanup: {many} an underscore that may stand for another character ({named}); "
        "pick what it should be in Cleanup, Tag cleanup"
    )
    return {"notes": [note], "extra": {"leftovers": left}}
