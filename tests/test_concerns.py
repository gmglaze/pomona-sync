"""The concern check (pomona/jobs/concerns.py): what about an import needs the owner before it is sent, and what
doesn't. Pure functions, tested on plans and findings shaped as the preparation and syncplan make them."""

import pytest

from pomona.jobs import concerns

FLAG_TWO_EDITIONS = (
    "03 Loud Song: explicit in Apple's original; Apple also sells a clean version, so run the explicit detector "
    "to tell which this copy is"
)
FLAG_BATCH = "04 Party Song: explicit in Apple's original; download batch, so run the explicit detector to tell"
FLAG_LYRICS = (
    "05 Quiet Song: published lyrics have 2 strong word(s) (s-word) but Apple doesn't flag it; "
    "run the explicit detector"
)


def act(action, n, **k):
    a = {"action": action, "n": n, "title": f"Song {n}", "reasons": k.pop("reasons", [])}
    if action not in ("remove", "keep"):
        a["path"] = f"/work/{n:02d} Song {n}.mp3"
    return {**a, **k}


def new_album(*ns):
    return {"mode": "new", "album_id": None, "actions": [act("add", n) for n in ns], "counts": {"add": len(ns)}}


def update(actions, split=False):
    return {
        "mode": "update",
        "album_id": None if split else 7,
        "split_on_ipod": split,
        "actions": actions,
        "counts": {},
    }


def codes(found):
    return [c["code"] for c in found]


# ---- what needs the owner ------------------------------------------------------------------------------------------


def test_a_clean_new_album_needs_nobody():
    assert (
        concerns.concerns(new_album(1, 2, 3), {"flags": [], "notes": ["year: the files say 2023, Apple says 2024"]})
        == []
    )


def test_each_kind_of_flag_is_a_concern_with_a_short_reason_and_its_song():
    found = concerns.concerns(new_album(3, 4, 5), {"flags": [FLAG_TWO_EDITIONS, FLAG_BATCH, FLAG_LYRICS]})
    assert found == [
        {
            "code": "explicit",
            "reason": "03 Loud Song: may be explicit: Apple sells an explicit and a clean version",
            "song": 3,
        },
        {"code": "explicit", "reason": "04 Party Song: may be explicit: Apple's original is", "song": 4},
        {
            "code": "lyrics",
            "reason": "05 Quiet Song: may be explicit: its published lyrics have strong words",
            "song": 5,
        },
    ]
    assert all(len(c["reason"]) < 100 for c in found)


def test_a_flag_worded_another_way_is_still_a_concern():
    found = concerns.concerns(new_album(1), {"flags": ["01 First Song: something new to check"]})
    assert found == [{"code": "flag", "reason": "01 First Song: something new to check", "song": 1}]
    assert concerns.flag_concern("a flag about no song")["code"] == "flag"
    assert "song" not in concerns.flag_concern("-- No Number: explicit in Apple's original; download batch")


@pytest.mark.parametrize("action, stops", [("add", True), ("replace", True), ("update", False), ("same", False)])
def test_a_flag_stops_an_import_only_for_a_song_it_sends(action, stops):
    """A flagged song already on the iPod (the same, or only retagged) keeps its audio: nothing new to decide."""
    plan = update([act("same", 1), act(action, 3)])
    assert codes(concerns.concerns(plan, {"flags": [FLAG_TWO_EDITIONS]})) == (["explicit"] if stops else [])


def test_without_a_plan_or_a_number_every_flag_counts():
    assert codes(concerns.concerns(None, {"flags": [FLAG_LYRICS]})) == ["lyrics"]
    no_number = "-- Untitled: explicit in Apple's original; download batch, so run the explicit detector"
    assert codes(concerns.concerns(update([act("same", 1)]), {"flags": [no_number]})) == ["explicit"]


def test_an_album_split_on_the_ipod_needs_a_rebuild_but_a_selection_never_rebuilds():
    split = update([act("same", 1), act("update", 2)], split=True)
    assert concerns.concerns(split, {}) == [
        {"code": "split", "reason": "This album is split into several albums on the iPod: sending rebuilds it as one"}
    ]
    assert concerns.concerns(split, {}, partial=True) == []
    assert concerns.concerns(new_album(1), {}) == []


def test_two_songs_with_one_number_are_a_concern():
    found = concerns.concerns(new_album(1, 2, 2, 3, 3, 3), None)
    assert found == [
        {
            "code": "duplicate_numbers",
            "reason": "2 songs are numbered 02: fix the track numbers in the folder",
            "song": 2,
        },
        {
            "code": "duplicate_numbers",
            "reason": "3 songs are numbered 03: fix the track numbers in the folder",
            "song": 3,
        },
    ]
    # the iPod's own leftover copies (keep, remove) are not the folder's songs
    assert concerns.concerns(update([act("same", 2), act("keep", 2), act("remove", 2)]), {}) == []


def test_replacing_songs_with_plays_and_removing_songs_are_not_concerns():
    plan = update(
        [
            act("replace", 1, plays=40, ipod_id=11, reasons=["different audio"]),
            act("update", 2, fields={"title": "x"}),
            act("remove", 3, plays=12, ipod_id=13, reasons=["not in the folder"]),
            act("keep", 4, plays=3, ipod_id=14),
            act("add", 5),
        ]
    )
    checks = {"flags": [], "notes": ["Apple's album also has: Bonus Song", "no cover in the files, and ..."]}
    assert concerns.concerns(plan, checks) == []


# ---- a preparation that stopped ------------------------------------------------------------------------------------


def test_what_the_cleaner_could_not_settle_reads_as_one_reason_each():
    error = (
        "ValueError: album not identical or missing: {'Album One', 'Album Two'}; "
        "album artist not identical or missing: set()"
    )
    assert concerns.from_error(error) == [
        {"code": "failed", "reason": "The songs don't share one album artist"},
        {"code": "failed", "reason": "The songs don't share one album name: is this more than one album?"},
    ]
    assert concerns.from_error("ValueError: genre missing on every track; give a default") == [
        {
            "code": "failed",
            "reason": "No song has a genre, and neither your library nor Apple has one for this artist: choose one",
            "ask": "genre",
        }
    ]
    assert concerns.from_error("ValueError: 07 Untitled.mp3: no track number") == [
        {"code": "failed", "reason": "07 Untitled.mp3 has no track number"}
    ]


@pytest.mark.parametrize(
    "error, reason",
    [
        (
            "SyncError: 'Album One' is split into several albums on the iPod; drop the whole album folder",
            "This album is split on the iPod: import the whole album folder to rebuild it as one",
        ),
        ("SyncError: not a folder: /music/Gone", "The folder isn't there any more"),
        ("SyncError: not found in Album One: 03 Third.mp3", "Some of the songs aren't in the folder any more"),
        ("SyncError: anchor 1400 is not iTunes' 1399", "anchor 1400 is not iTunes' 1399"),
        (
            "RuntimeError: 01 x.mp3: audio changed during tagging; stopping",
            "01 x.mp3: audio changed during tagging; stopping",
        ),
        ("", "It stopped without saying why"),
        (None, "It stopped without saying why"),
    ],
)
def test_other_errors_read_without_their_class_name(error, reason):
    assert concerns.from_error(error) == [{"code": "failed", "reason": reason}]


def test_a_long_error_is_cut_short():
    assert len(concerns.from_error("OSError: " + "x" * 1000)[0]["reason"]) == concerns.MAX_REASON


# ---- a job's view or report ----------------------------------------------------------------------------------------


def test_of_job_reads_every_outcome():
    assert codes(
        concerns.of_job({"kind": "send", "state": "failed", "error": "ValueError: genre missing on every track"})
    )
    assert (
        concerns.of_job({"kind": "send", "state": "done", "verdict": "PASS", "result": {"ops": {"insert_track": 2}}})
        == []
    )
    assert concerns.of_job({"kind": "send", "state": "running", "verdict": None, "result": None}) == []
    stopped = [{"code": "split", "reason": "split"}]
    assert (
        concerns.of_job({"kind": "send", "state": "done", "verdict": "REVIEW", "result": {"concerns": stopped}})
        == stopped
    )
    check = concerns.of_job(
        {"kind": "send", "state": "done", "verdict": "CHECK", "result": {"problems": ["#2: no cover", "anchor moved"]}}
    )
    assert check == [{"code": "check", "reason": "The iPod didn't show what was sent: #2: no cover; anchor moved"}]
    assert concerns.of_job({"kind": "send", "state": "done", "verdict": "CHECK", "result": {}})[0]["reason"] == (
        "The iPod didn't show what was sent"
    )


def test_a_preview_that_failed_or_is_not_ready_is_a_concern_and_a_ready_one_is_read_for_its_own():
    assert codes(concerns.of_job({"kind": "preview", "state": "failed", "error": "SyncError: not a folder: x"})) == [
        "failed"
    ]
    for state, verdict in (("done", None), ("running", None), ("cancelled", None), ("done", "CHECK")):
        assert concerns.of_job({"kind": "preview", "state": state, "verdict": verdict}) == [
            {"code": "not_ready", "reason": "The check did not finish"}
        ]
    ready = {"plan": new_album(5), "checks": {"flags": [FLAG_LYRICS]}, "files": None}
    assert codes(concerns.of_job({"kind": "preview", "state": "done", "verdict": "READY", "result": ready})) == [
        "lyrics"
    ]
    split = {"plan": update([act("same", 1)], split=True), "checks": {}, "files": ["01 Song 1.mp3"]}
    assert concerns.of_job({"kind": "preview", "state": "done", "verdict": "READY", "result": split}) == []
