"""A cover the window asked for while a job used the iPod is asked for again once the iPod is free (3 Dec 2026: albums
just sent showed no cover in Albums until the view was drawn again, because the cover reader waits during a job and
the new library is shown while its refresh is still finishing)."""

import re
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "pomona" / "ui"


def _app() -> str:
    return (UI / "app.js").read_text(encoding="utf-8")


def test_a_cover_that_fails_is_kept_and_hidden_not_removed_until_its_last_try():
    js = _app()
    handler = re.search(r'document\.addEventListener\("error", e => \{(.*?)\}, true\);', js, re.S)
    assert handler, "one capture-phase error handler for covers"
    body = handler.group(1)
    assert "if (n >= ART_TRIES) { t.remove(); return; }" in body  # given up only after its tries
    assert 't.classList.add("art-wait"); artRetry.add(t);' in body
    assert re.search(r"const ART_TRIES = [2-5]\b", js)
    assert "img.art-wait{display:none" in (UI / "app.css").read_text(encoding="utf-8")


def test_covers_are_asked_for_again_when_no_job_is_running():
    js = _app()
    assert "artPoll(st);" in re.search(r"async function poll\(\) \{(.*?)\n\}", js, re.S).group(1)
    art_poll = re.search(r"function artPoll\(st\) \{(.*?)\n\}", js, re.S).group(1)
    assert 'j.state === "running"' in art_poll and "retryArt()" in art_poll and "S.artBusy" in art_poll
    retry = re.search(r"function retryArt\(\) \{(.*?)\n\}", js, re.S).group(1)
    assert "t.isConnected" in retry  # a cover no longer on screen isn't fetched
    assert 'searchParams.set("r"' in retry  # a new address, so the failed answer isn't reused
    assert 't.loading = "eager"' in retry  # a hidden lazy image would never load
    assert 'classList.remove("art-wait")' in retry
