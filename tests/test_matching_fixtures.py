"""The recorded matching cases (tests/fixtures/matching): a slice of Apple's catalogue around albums from a real
incoming folder (14 Dec 2026), for the matching rules' tests. This only checks the fixtures hold together: every
case has songs and an expectation, and every album a case expects is in the recorded catalogue with its songs."""

import json
from pathlib import Path

HERE = Path(__file__).parent / "fixtures" / "matching"


def test_the_matching_fixtures_hold_together():
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"]
    apple = json.loads((HERE / "apple.json").read_text(encoding="utf-8"))
    names = {c.get("collectionName"): k for k, c in apple["collections"].items()}
    assert len(cases) == 24 and len({c["id"] for c in cases}) == 24
    for c in cases:
        assert c["songs"] and c["rule"] in {"R2", "R3", "R4", "R5", "R7", "regression", "leave", "investigate"}, c["id"]
        want = c["expect"]["match"]
        if want:
            assert want in names and apple["songs"].get(names[want]), (c["id"], want)
