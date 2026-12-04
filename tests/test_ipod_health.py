"""Songs on an iPod that can't play, and putting them right (3 Dec 2026): a send gives a song whose audio file is
gone its file back, keeping its plays; the health check finds such songs on every library read."""

import pytest

from pomona import jobs
from sim import album_folder


def run(kind, params):
    m = jobs.Manager()
    return m.run_now(jobs.Job(kind, kind, params)), m


def passed(j):
    assert j.state == "done", (j.error, j.log[-8:])
    assert j.verdict == "PASS", j.log[-8:]


def _sent(sim_ipod, tmp_path, name="Album One"):
    # songs of their own for each album: the same songs under another album name would be a rename of the first
    src = album_folder(tmp_path / name, [f"{w} Song of {name}" for w in ("First", "Second", "Third")], album=name)
    passed(run("send", {"folder": str(src)})[0])
    return src, sim_ipod.tracks(name)


def test_a_send_gives_back_a_song_whose_file_is_gone_keeping_its_plays(sim_ipod, tmp_path):
    """The file the iPod's database names isn't there (an interrupted sync, a crash): the song is replaced."""
    src, before = _sent(sim_ipod, tmp_path)
    sim_ipod.play(before[1]["sync_id"], 5)
    sim_ipod.tree.remove(before[1]["path"])
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert any("lost their file" in line for line in j.log)
    assert [a["action"] for a in j.result["plan"]["actions"]] == ["same", "replace", "same"]
    after = sim_ipod.tracks("Album One")
    assert len(after) == 3 and sim_ipod.tree.exists(after[1]["path"])
    assert after[1]["plays"] == 5 and after[1]["date_added"] == before[1]["date_added"]


def test_a_send_gives_back_a_song_the_ipod_has_no_file_for(sim_ipod, tmp_path):
    """No file recorded at all (3 Dec 2026: a send to an iPod that fell asleep left one song like this)."""
    src, before = _sent(sim_ipod, tmp_path)
    pid = before[2]["item_pid"]
    with sim_ipod.db.edit() as e:
        e.c.execute("update item_extra set location='' where item_pid=?", (pid,))
        e.c.execute("update item set base_location_id=0 where item_pid=?", (pid,))
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    after = sim_ipod.tracks("Album One")
    assert len(after) == 3 and all(t["path"] and sim_ipod.tree.exists(t["path"]) for t in after)


def test_a_send_with_every_file_there_looks_but_changes_nothing(sim_ipod, tmp_path):
    src, _ = _sent(sim_ipod, tmp_path)
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["ops"] == 0 and not any("lost their file" in line for line in j.log)


# ---- the health check ---------------------------------------------------------------------------------------------
from pomona import config, server  # noqa: E402 - the check's own part of this file
from pomona.devices import health  # noqa: E402


def _lose(sim_ipod, track, keep_path=False):
    """A song's file goes: deleted (the database still names it), or never recorded (keep_path False)."""
    if keep_path:
        sim_ipod.tree.remove(track["path"])
        return
    with sim_ipod.db.edit() as e:
        e.c.execute("update item_extra set location='' where item_pid=?", (track["item_pid"],))
        e.c.execute("update item set base_location_id=0 where item_pid=?", (track["item_pid"],))
    sim_ipod.tree.remove(track["path"])


def _bought(sim_ipod, track, synced=False):
    """A store purchase never downloaded: a store id and no file; added by the iPod itself from the owner's account
    (no sync id, as on a real iPod), or synced by a computer once (synced)."""
    _lose(sim_ipod, track)
    with sim_ipod.db.edit() as e:
        e.c.execute("update item_store set store_item_id=915794181 where item_pid=?", (track["item_pid"],))
        if not synced:
            e.c.execute("update item_store set sync_id=0 where item_pid=?", (track["item_pid"],))


def test_a_library_read_finds_songs_that_cant_play_and_spare_files(sim_ipod, tmp_path):
    _sent(sim_ipod, tmp_path, "Album One")
    _, b = _sent(sim_ipod, tmp_path, "Album Two")
    a = sim_ipod.tracks("Album One")  # as they are now
    _lose(sim_ipod, a[0])  # no file recorded
    _lose(sim_ipod, a[2], keep_path=True)  # the recorded one gone
    _bought(sim_ipod, b[1])
    sim_ipod.tree.write("iTunes_Control/Music/F07/ZZZZ.mp3", b"no song names me")
    j, m = run("refresh", {})
    passed(j)
    assert j.result["health"] == {"lost": 2, "cloud": 1, "spare": 1}
    songs = m.library_of(sim_ipod.serial)["songs"]
    found = health.problems(sim_ipod.serial, songs)
    assert [(g["kind"], g["album"], [s["title"] for s in g["songs"]]) for g in found] == [
        ("lost", "Album One", ["First Song of Album One", "Third Song of Album One"]),
        ("cloud", "Album Two", ["Second Song of Album Two"]),
    ]
    assert health.summary(sim_ipod.serial, songs)["spare"] == 1


def test_a_healthy_ipod_has_nothing_to_show(sim_ipod, tmp_path):
    _sent(sim_ipod, tmp_path)
    j, m = run("refresh", {})
    passed(j)
    assert j.result["health"] == {"lost": 0, "cloud": 0, "spare": 0}
    assert health.problems(sim_ipod.serial, m.library_of(sim_ipod.serial)["songs"]) == []


def test_the_window_offers_to_send_a_lost_album_again_and_that_puts_it_right(sim_ipod, tmp_path):
    src, a = _sent(sim_ipod, tmp_path)
    _lose(sim_ipod, a[1])
    app = server.App(watch=False)
    passed(app.jobs.run_now(jobs.Job("refresh", "Read", {})))
    view = app.health_view({})
    (g,) = view["problems"]
    assert g["kind"] == "lost" and g["folder"] == str(src) and isinstance(view["auto"], bool)
    held = []
    app.jobs.submit = lambda j: held.append(j) or j
    app.health_act({"action": "fix", "key": g["key"]})
    (send,) = held
    assert send.kind == "send" and send.params["folder"] == str(src)
    del app.jobs.submit
    passed(app.jobs.run_now(send))
    passed(app.jobs.run_now(jobs.Job("refresh", "Read", {})))
    assert app.health_view({})["problems"] == []


def test_a_store_album_a_computer_synced_is_removed_or_kept_as_the_owner_says_never_sent(sim_ipod, tmp_path):
    _, a = _sent(sim_ipod, tmp_path)
    _bought(sim_ipod, a[0], synced=True)
    _bought(sim_ipod, a[1], synced=True)
    app = server.App(watch=False)
    passed(app.jobs.run_now(jobs.Job("refresh", "Read", {})))
    (g,) = app.health_view({})["problems"]
    assert g["kind"] == "cloud" and g["folder"] is None and g["synced"] is True
    assert g["artist"] == "Example Artist" and g["album"] == "Album One"
    with pytest.raises(ValueError, match="can't fix"):
        app.health_act({"action": "fix", "key": g["key"]})
    held = []
    app.jobs.submit = lambda j: held.append(j) or j
    app.health_act({"action": "remove", "key": g["key"]})
    assert held[0].kind == "remove" and sorted(held[0].params["ids"]) == sorted(s["id"] for s in g["songs"])
    app.health_act({"action": "keep", "key": g["key"]})
    assert app.health_view({})["problems"] == []


def test_a_store_album_the_ipod_added_itself_is_never_sent_to_a_sync_to_remove(sim_ipod, tmp_path):
    """3 Dec 2026: Remove on a store album the iPod had added itself failed with "-10 of the selected tracks are no
    longer on the iPod": its 11 songs had no sync id, so all were "0". Each now has an id of its own, the window
    says how to remove them on the iPod and in the account, and a remove job asked for one says why it can't."""
    _, a = _sent(sim_ipod, tmp_path)
    for t in a:
        _bought(sim_ipod, t)
    app = server.App(watch=False)
    passed(app.jobs.run_now(jobs.Job("refresh", "Read", {})))
    (g,) = app.health_view({})["problems"]
    ids = [s["id"] for s in g["songs"]]
    assert g["synced"] is False and len(set(ids)) == 3 and all(i.startswith("p") for i in ids)
    held = []
    app.jobs.submit = lambda j: held.append(j) or j
    for action in ("remove", "fix"):
        with pytest.raises(ValueError, match="weren't put on the iPod by a computer"):
            app.health_act({"action": action, "key": g["key"]})
    assert held == []
    del app.jobs.submit
    j = app.jobs.run_now(jobs.Job("remove", "Remove", {"ids": ids}))
    assert j.state == "failed" and "3 of these songs weren't put on the iPod by a computer" in j.error
    assert sim_ipod.sessions == [] or all(o.get("pid") != 0 for s in sim_ipod.sessions for o in s.ops[1:])
    app.health_act({"action": "keep", "key": g["key"]})  # Hide here
    assert app.health_view({})["problems"] == []


def test_a_send_never_pairs_with_songs_the_ipod_added_itself(sim_ipod, tmp_path):
    """The owner buys an album, makes his own MP3s of it and sends them while the iPod still shows the purchase
    under the same name. No sync can name the purchase's songs, so the plan never pairs with them, and the send
    stops before anything is written, saying what to do, rather than making a second album of that name."""
    sim_ipod.add_album(album="Album One", tracks=[{"title": "First Song of Album One", "sync_id": 0}])
    titles = ["First Song of Album One", "Second Song of Album One"]
    src = album_folder(tmp_path / "Album One", titles, album="Album One")
    j, _ = run("send", {"folder": str(src)})
    assert j.state == "failed" and "store purchase the iPod added itself" in j.error, j.error
    assert sim_ipod.sessions == []


def test_hands_off_sends_a_lost_album_again_by_itself_once_a_day(sim_ipod, tmp_path):
    src, _ = _sent(sim_ipod, tmp_path)
    _, b = _sent(sim_ipod, tmp_path, "Album Two")
    _lose(sim_ipod, sim_ipod.tracks("Album One")[0])
    _bought(sim_ipod, b[0])  # a store purchase is the owner's to decide: never sent by itself
    config.save_settings({"import_without_review": True})
    m = jobs.Manager()
    held = []
    m.submit = lambda j: held.append(j) or j
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    passed(j)
    sends = [h for h in held if h.kind == "send"]
    assert [s.params for s in sends] == [{"folder": str(src), "auto": True}]
    held.clear()
    passed(m.run_now(jobs.Job("refresh", "Read", {})))
    assert not [h for h in held if h.kind == "send"]  # tried within the day: not again
    config.save_settings({"import_without_review": False})
    passed(m.run_now(jobs.Job("refresh", "Read", {})))


# ---- store purchases with an MP3 copy (4 Dec 2026) -----------------------------------------------------------------
def _store(sim_ipod, titles, album="Album One (iTunes)", synced=True, downloaded=False):
    """Store purchases on the iPod: a store id, synced by a computer (a sync id) or added by the iPod itself (none),
    downloaded (a file) or not."""
    specs = [{"title": t, **({} if synced else {"sync_id": 0})} for t in titles]
    tracks = sim_ipod.add_album(album=album, tracks=specs)
    for t in tracks:
        if not downloaded:
            _lose(sim_ipod, t)
        with sim_ipod.db.edit() as e:
            e.c.execute("update item_store set store_item_id=915794181 where item_pid=?", (t["item_pid"],))
            if not synced:
                e.c.execute("update item_store set sync_id=0 where item_pid=?", (t["item_pid"],))
    return tracks


def _song(i, title, artist="Example Artist", store=None, path="iTunes_Control/Music/F00/x.mp3", album_artist=None):
    return {"id": str(i), "title": title, "artist": artist, "album_artist": album_artist, "store": store, "path": path}


def test_a_store_song_is_converted_once_its_mp3_copy_is_on_the_ipod():
    songs = [
        _song(1, "First Song", store=91),  # its copy: same title, same artist
        _song(2, "Second Song (feat. Guest)", store=92),  # the copy has the marker, not the guest
        _song(3, "Third Song", store=93),  # no copy
        _song(4, "Fourth Song", store=94, artist="Someone Else"),  # a copy by another artist is not its copy
        _song(11, "First Song"),
        _song(12, "Second Song EXPLICIT", album_artist="Example Artist", artist="Example Artist feat. Guest"),
        _song(14, "Fourth Song"),
        _song(15, "Third Song", path=""),  # no file: not a copy
        _song(16, "Third Song", store=99),  # another store song: not a copy
    ]
    assert sorted(s["id"] for s in health.converted(songs)) == ["1", "2"]
    assert health.song_key("Second Song EXPLICIT", "Example Artist") == health.song_key("second song", "EXAMPLE ARTIST")


def test_store_purchases_with_an_mp3_copy_are_removed_after_a_read_when_switched_on(sim_ipod, tmp_path):
    """The owner buys an album, downloads it, converts it to MP3s and sends those (here under another album name);
    the store songs are no longer wanted. With the setting on, a library read removes the ones a computer synced,
    downloaded or not, once a day at most; the ones the iPod added itself it can't, and the window says the copy is
    there. Off (the default), nothing is removed."""
    _sent(sim_ipod, tmp_path)
    mine = [t["title"] for t in sim_ipod.tracks("Album One")]
    synced = _store(sim_ipod, mine[:2])  # never downloaded
    kept = _store(sim_ipod, mine[2:], album="Album One (Downloaded)", downloaded=True)  # downloaded, with a file
    _store(sim_ipod, mine[:1], album="Album One (On the iPod)", synced=False)  # the iPod added it itself
    m = jobs.Manager()
    held = []
    m.submit = lambda j: held.append(j) or j
    passed(m.run_now(jobs.Job("refresh", "Read", {})))
    assert not [h for h in held if h.kind == "remove"]  # off by default
    config.save_settings({"remove_converted_store": True})
    j = m.run_now(jobs.Job("refresh", "Read", {}))
    passed(j)
    [rm] = [h for h in held if h.kind == "remove"]
    assert sorted(rm.params["ids"]) == sorted(str(t["sync_id"]) for t in synced + kept)
    assert rm.title == "Remove 3 store purchases with an MP3 copy" and j.result["store_removed"] == 3
    held.clear()
    passed(m.run_now(jobs.Job("refresh", "Read", {})))
    assert not [h for h in held if h.kind == "remove"]  # tried within the day: not again
    del m.submit
    passed(m.run_now(rm))
    assert sim_ipod.tracks("Album One (iTunes)") == [] and sim_ipod.tracks("Album One (Downloaded)") == []
    assert [t["title"] for t in sim_ipod.tracks("Album One")] == mine  # the MP3s stay
    app = server.App(watch=False)
    passed(app.jobs.run_now(jobs.Job("refresh", "Read", {})))
    (g,) = app.health_view({})["problems"]  # the one the iPod added itself
    assert g["kind"] == "cloud" and g["synced"] is False and g["converted"] is True


def test_the_setting_is_a_switch():
    config.save_settings({"remove_converted_store": True})
    assert config.settings()["remove_converted_store"] is True
    with pytest.raises(ValueError, match="true or false"):
        config.save_settings({"remove_converted_store": "yes"})
