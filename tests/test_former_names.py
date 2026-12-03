"""Former album names (albumpolicy.former_names, syncplan.former_album) and update-only sends.

A plugin can say what names its album may have on an iPod from before its naming changed. A send whose album isn't on
the iPod by name, but is under one of those names, updates that album in place (each song keeping its date added and
its plays) even when the titles changed too, rather than putting a second copy beside it. An update-only send brings
the iPod's copy up to the folder and does nothing else: it never adds an album and never removes a song. Against the
simulated iPod (tests/sim), offline."""

import json

import pytest
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2

from pomona import config, plugins
from pomona.core import albumcheck
from pomona.core.albumpolicy import MAX_FORMER, AlbumPolicy, name_key
from sim import album_folder
from test_device_jobs import passed, run

OLD = ["First_Second", "Third", "Fourth"]  # as an earlier import titled them
NEW = ["XA3_01 First / Second", "XA3_02 Third", "XA3_03 Fourth"]  # as the plugin titles them now


@pytest.fixture(autouse=True)
def offline_rules():
    config.RULES.write_text(
        json.dumps({"catalog": {"enabled": False}, "lyrics_check": {"enabled": False}}), encoding="utf-8"
    )


def policy(monkeypatch, *former):
    """The album policy every folder gets in these tests: the given former names (a plugin's, in real use)."""
    pol = AlbumPolicy(owner="example", catalog=False, lyrics=False, keep_titles=True, former_names=tuple(former))
    monkeypatch.setattr(plugins, "album_policy", lambda folder, album_artist: pol)
    return pol


def retag(folder, album, titles, album_artist="Example Artist"):
    """The plugin's naming applied to the folder: a new album name, album artist and titles."""
    for f, title in zip(sorted(folder.glob("*.mp3")), titles, strict=True):
        t = ID3(str(f))
        t["TALB"], t["TIT2"], t["TPE2"] = (
            TALB(encoding=3, text=album),
            TIT2(encoding=3, text=title),
            TPE2(encoding=3, text=album_artist),
        )
        t.save(str(f), v2_version=3)


def new_folder(folder):
    """A folder as the plugin names it now (file names stay as shipped: a title's "/" can't be in one)."""
    src = album_folder(folder, OLD, album="EXAMPLE ALBUM 3")
    retag(src, "EXAMPLE ALBUM 3", NEW)
    return src


def sent_then_played(sim, folder):
    j, _ = run("send", {"folder": str(folder)})
    passed(j)
    for n, t in enumerate(sim.tracks(), 1):
        sim.play(t["sync_id"], n)
    return {t["track"]: (t["plays"], t["date_added"]) for t in sim.tracks()}


def albums(sim):
    return sorted({(t["album"], t["album_artist"]) for t in sim.tracks()})


def test_an_album_under_a_former_name_is_updated_in_place_even_with_new_titles(sim_ipod, tmp_path, monkeypatch):
    src = album_folder(tmp_path / "Example 3", OLD, album="Example Album™ 3", album_artist="Old Label")
    before = sent_then_played(sim_ipod, src)
    retag(src, "EXAMPLE ALBUM 3", NEW)
    policy(monkeypatch, "Example Album™ 3", "EXAMPLE ALBUM® 3")
    j, _ = run("send", {"folder": str(src), "remove_missing": True})
    passed(j)
    assert albums(sim_ipod) == [("EXAMPLE ALBUM 3", "Example Artist")]  # one album, renamed: no second copy
    after = sim_ipod.tracks("EXAMPLE ALBUM 3")
    assert [t["title"] for t in after] == NEW
    assert {t["track"]: (t["plays"], t["date_added"]) for t in after} == before  # each song's plays and date kept
    pl = j.result["plan"]
    assert pl["renamed_from"] == {"album": "Example Album™ 3", "album_artist": "Old Label", "former": True}
    assert pl["counts"] == {"update": 3}
    assert any("renaming 'Example Album™ 3' to 'EXAMPLE ALBUM 3' on the iPod (3 songs)" in m for m in j.log)


def test_without_former_names_the_same_change_adds_a_second_album(sim_ipod, tmp_path, monkeypatch):
    src = album_folder(tmp_path / "Example 3", OLD, album="Example Album™ 3")
    sent_then_played(sim_ipod, src)
    retag(src, "EXAMPLE ALBUM 3", NEW)
    policy(monkeypatch)  # no former names: titles and name both changed, so nothing says it's the same album
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert [a for a, _ in albums(sim_ipod)] == ["EXAMPLE ALBUM 3", "Example Album™ 3"]
    assert "renamed_from" not in j.result["plan"]


def test_a_former_name_whose_songs_sound_different_is_not_taken(sim_ipod, tmp_path, monkeypatch):
    album_folder(tmp_path / "Other", OLD, album="Example Album™ 3", repeat=3)  # longer songs under that name
    run("send", {"folder": str(tmp_path / "Other")})
    src = new_folder(tmp_path / "Example 3")
    policy(monkeypatch, "Example Album™ 3")
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert [a for a, _ in albums(sim_ipod)] == ["EXAMPLE ALBUM 3", "Example Album™ 3"]  # added beside it
    assert j.result["plan"]["mode"] == "new"


def test_two_albums_under_former_names_that_fit_as_well_are_neither_taken(sim_ipod, tmp_path, monkeypatch):
    other = ["Uno_Dos", "Tres", "Cuatro"]  # titled apart, so the second send doesn't take the first for itself
    for name, titles in (("Example Album™ 3", OLD), ("Example Album® 3", other)):
        passed(run("send", {"folder": str(album_folder(tmp_path / name, titles, album=name))})[0])
    assert len(albums(sim_ipod)) == 2
    src = new_folder(tmp_path / "Example 3")
    policy(monkeypatch, "Example Album™ 3", "Example Album® 3")
    j, _ = run("send", {"folder": str(src)})
    passed(j)
    assert j.result["plan"]["mode"] == "new" and len(albums(sim_ipod)) == 3


def test_an_update_only_send_never_adds_an_album(sim_ipod, tmp_path, monkeypatch):
    src = new_folder(tmp_path / "Example 3")
    policy(monkeypatch, "Example Album™ 3")
    j, _ = run("send", {"folder": str(src), "update_only": True, "remove_missing": True})
    passed(j)
    assert sim_ipod.tracks() == [] and j.result["not_there"] is True and j.result["ops"] == 0
    assert any("isn't on this iPod (by its name or an older one): an update never adds it" in m for m in j.log)


def test_an_update_only_send_updates_a_renamed_album_and_never_removes_a_song(sim_ipod, tmp_path, monkeypatch):
    src = album_folder(tmp_path / "Example 3", OLD, album="Example Album™ 3")
    before = sent_then_played(sim_ipod, src)
    (src / "03 Fourth.mp3").unlink()
    retag(src, "EXAMPLE ALBUM 3", NEW[:2])
    for f in sorted(src.glob("*.mp3")):  # and a medley's artists joined the new way
        t = ID3(str(f))
        t["TPE1"] = TPE1(encoding=3, text="One / Two")
        t.save(str(f), v2_version=3)
    policy(monkeypatch, "Example Album™ 3")
    j, _ = run("send", {"folder": str(src), "update_only": True, "remove_missing": True})
    passed(j)
    renamed = sim_ipod.tracks("EXAMPLE ALBUM 3")
    assert [(t["title"], t["artist"]) for t in renamed] == [(NEW[0], "One / Two"), (NEW[1], "One / Two")]
    assert {t["track"]: (t["plays"], t["date_added"]) for t in renamed} == {k: before[k] for k in (1, 2)}
    left = sim_ipod.tracks("Example Album™ 3")  # the song the folder lacks stays as it was
    assert [(t["title"], t["plays"]) for t in left] == [("Fourth", before[3][0])]
    assert [a["action"] for a in j.result["plan"]["actions"]] == ["update", "update", "keep"]


def test_the_policy_checks_its_former_names_and_says_it_has_some():
    pol = AlbumPolicy(owner="example", former_names=("Example Album™ 3", "EXAMPLE ALBUM® 3"))
    assert pol.describe() == "example album policy: found on an iPod under 2 older names too"
    assert hash(pol) and not pol.general
    for bad in (["a list"], ("",), ("  ",), ("x" * 201,), (3,), tuple(f"n{i}" for i in range(MAX_FORMER + 1))):
        with pytest.raises(ValueError, match="former_names"):
            AlbumPolicy(former_names=bad)
    assert name_key("  Example   Album™ 3 ") == name_key("EXAMPLE ALBUM™ 3") == "example album™ 3"


def test_the_checks_pass_the_former_names_on_to_the_plan(tmp_path):
    src = new_folder(tmp_path / "Example 3")
    pol = AlbumPolicy(owner="example", catalog=False, lyrics=False, former_names=("Example Album™ 3",))
    _, checks = albumcheck.decide(src, config.rules(), cache_dir=tmp_path, log=lambda s: None, policy=lambda aa: pol)
    assert checks["former_names"] == ["Example Album™ 3"]
    _, checks = albumcheck.decide(src, config.rules(), cache_dir=tmp_path, log=lambda s: None)
    assert "former_names" not in checks
