"""The sync planner's steps (WP13 split plan_album into them): how folder tracks pair with iPod tracks, rule by
rule, and what each pairing becomes. test_sync_plan.py and test_syncplan_rules.py check whole plans; these pin the
pairing order and each action's rule where it now lives."""

from pomona import syncplan


def local(n, title, path=None, ms=200000, br=256, **k):
    return {"track": n, "title": title, "path": path or f"{n:02d}.mp3", "total_time_ms": ms, "bit_rate": br, **k}


def ipod(sid, n, title, size=100, ms=200000, br=256, **k):
    row = {
        "sync_id": sid,
        "album_pid": 1,
        "track": n,
        "title": title,
        "file_size": size,
        "total_time_ms": ms,
        "bit_rate": br,
        "play_count_user": 2,
        "art_token": "a",
    }
    row.update(k)
    return row


def test_same_audio_is_60_ms_and_the_same_bit_rate():
    t = local(1, "One")
    assert syncplan._same_audio(t, ipod("a", 1, "One", ms=200060))
    assert not syncplan._same_audio(t, ipod("a", 1, "One", ms=200061))
    assert not syncplan._same_audio(t, ipod("a", 1, "One", br=128))
    assert not syncplan._same_audio(t, ipod("a", 1, "One", br=None))
    assert syncplan._same_audio(local(1, "One", ms=30), ipod("a", 1, "One", ms=None))  # no length on the iPod: 0


def test_each_rule_pairs_by_its_own_measure():
    t, sizes = local(2, "Two"), {"02.mp3": {100, 150}}
    assert syncplan._pairable("bytes", t, ipod("a", 7, "Other", size=150), sizes)
    assert not syncplan._pairable("bytes", t, ipod("a", 2, "Two", size=99), sizes)
    assert not syncplan._pairable("bytes", local(2, "Two", path="x.mp3"), ipod("a", 2, "Two"), sizes)
    assert syncplan._pairable("audio", t, ipod("a", 9, "two (feat. Guest Star)"), sizes)
    assert not syncplan._pairable("audio", t, ipod("a", 2, "Two", ms=1000), sizes)
    assert syncplan._pairable("slot", t, ipod("a", 2, "Something Else", ms=1000), sizes)


def test_bytes_pair_first_wherever_they_are_numbered_then_audio_then_slot():
    cleaned = [local(1, "One"), local(2, "Two"), local(3, "Three", ms=1000)]
    rows = [
        ipod("slot1", 1, "Old One", size=1, ms=5000),  # only the slot matches track 1...
        ipod("bytes1", 5, "Renamed", size=111),  # ...but these are its bytes, numbered 5
        ipod("audio2", 8, "Two", size=2),
        ipod("slot3", 3, "Old Three", size=3, ms=9000),
    ]
    pairs = syncplan._pairs(cleaned, {"01.mp3": {111}}, rows)
    assert {p: r["sync_id"] for p, r in pairs.items()} == {"01.mp3": "bytes1", "02.mp3": "audio2", "03.mp3": "slot3"}


def test_among_candidates_the_same_slot_wins_then_the_closest_length():
    cleaned = [local(2, "Two")]
    rows = [ipod("far", 6, "Two", ms=200050), ipod("near", 7, "Two", ms=200010), ipod("slot", 2, "Two", ms=200059)]
    assert syncplan._pairs(cleaned, {}, rows)["02.mp3"]["sync_id"] == "slot"
    assert syncplan._pairs(cleaned, {}, rows[:2])["02.mp3"]["sync_id"] == "near"


def test_a_switch_between_clean_and_explicit_is_new_audio_even_at_the_same_size():
    sizes = {"01.mp3": {100}}
    a = syncplan._track_action(local(1, "One CLEAN"), ipod("x", 1, "One", size=100), sizes)
    assert a["action"] == "replace" and a["reasons"] == ["clean version replaces the explicit one"]
    a = syncplan._track_action(local(1, "One"), ipod("x", 1, "One", size=100, content_rating=2), sizes)
    assert a["action"] == "replace" and a["reasons"] == ["explicit original replaces the clean version"]


def test_the_same_size_is_the_same_bytes_whatever_the_length_says():
    old = ipod("x", 1, "One", size=100, ms=205000)  # the iPod's length can be seconds off for iTunes' songs
    a = syncplan._track_action(local(1, "One"), old, {"01.mp3": {100}})
    assert a["action"] == "same" and a["ipod_id"] == "x" and a["plays"] == 2
    a = syncplan._track_action(local(1, "One"), old, {"01.mp3": {101}})
    assert a["action"] == "replace" and a["reasons"] == [
        "different audio (3:25 256 kbps on the iPod, 3:20 256 kbps here)"
    ]


def test_no_pair_is_an_add():
    assert syncplan._track_action(local(4, "Four"), None, {}) == {
        "action": "add",
        "n": 4,
        "title": "Four",
        "path": "04.mp3",
        "reasons": ["not on the iPod"],
    }


def test_changed_fields_and_their_reasons():
    t = local(2, "Two", artist="Nova", genre="Pop", has_cover=True)
    old = ipod("x", 3, "Two", artist="NOVA", genre="Rock", art_token=None)
    fields, reasons = syncplan._changed_fields(t, old)
    assert fields == {"genre": "Pop", "track": 2, "cover": True}  # artists compare without case
    assert reasons == ["genre: 'Rock' -> 'Pop'", "track number: 3 -> 2", "cover missing on the iPod"]
    assert syncplan._changed_fields(local(3, "Two"), ipod("x", 3, "Two")) == ({}, [])


def test_leftovers_are_kept_unless_asked_and_say_why():
    rows = [ipod("a", 1, "One"), ipod("b", 1, "One Copy"), ipod("c", 9, "Nine")]
    pairs = {"01.mp3": rows[0]}
    kept = syncplan._leftover_actions(rows, pairs, [local(1, "One")], False)
    assert [(a["action"], a["ipod_id"], a["reasons"][0]) for a in kept] == [
        ("keep", "b", "another copy with a track number the folder uses"),
        ("keep", "c", "not in the folder"),
    ]
    assert {a["action"] for a in syncplan._leftover_actions(rows, pairs, [local(1, "One")], True)} == {"remove"}


def test_counts():
    assert syncplan._counts([{"action": "add"}, {"action": "same"}, {"action": "add"}]) == {"add": 2, "same": 1}
    assert syncplan._counts([]) == {}
