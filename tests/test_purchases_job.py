"""Store purchases' job and its plans (owner, 17 Dec 2026): a new store file is read, asked about, planned, and
joined by the job: its MP3 made and checked, placed in its album by Explicit content, the store file moved to
_to_delete (or left), the update to the main iPod queued. Made-up songs; ffmpeg is used only where a test says so."""

from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from mutagen.id3 import ID3

from helpers_purchases import ALBUM, Ctx, album, ffmpeg, record, settings, store_m4a, store_mp3
from pomona.core import tagclean
from pomona.plugins.purchases import job, look, rows, state
from pomona.plugins.purchases.deepwatch import Seen
from pomona.plugins.runtime import Cancelled

TWO = ("Opener", "Rude Song EXPLICIT", "Third Song", "Other Rude EXPLICIT", "Closer")


@pytest.fixture(autouse=True)
def on():
    settings(explicit={}, purchases={})


def seen_of(path: Path, root: Path) -> Seen:
    st = path.stat()
    return Seen(str(path), st.st_size, st.st_mtime_ns / 1e9, str(root))


def host(tmp_path, **settings_):
    return SimpleNamespace(state_dir=tmp_path / "state", settings={"after": "to_delete", **settings_})


def plan(tmp_path, path: Path, root: Path):
    return look.examine(host(tmp_path), seen_of(path, root))


def run(tmp_path, proposal, owner=False, **k):
    ctx = Ctx(dict(proposal.params), tmp_path / "state", k.pop("settings", None), owner)
    ctx.state_dir = tmp_path / "state"
    return ctx, job.run(ctx)


# ---- the plan ------------------------------------------------------------------------------------------------------
def test_a_store_file_that_is_a_clean_version_of_my_song_gets_a_plan_that_goes_straight_through(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    p = plan(tmp_path, f, dl)
    assert p is not None and p.kind == "join" and not p.owner_only and p.go_label == ""
    assert p.title == "Bought: Rude Song joins Example Album"
    kinds = [s.action for s in p.steps]
    assert kinds[:3] == ["convert", "tag", "file"] and "move" in kinds and kinds[-1] == "send"
    assert all(len(s.text) <= 300 for s in p.steps) and "\u2014" not in p.title + p.summary
    assert p.params["total"] == 1 and p.params["songs"][0]["title"] == "Rude Song [Clean]"


def test_an_unconfirmed_clean_waits_for_the_owner_with_its_own_buttons(tmp_path):
    record(album(tmp_path))
    dl = tmp_path / "dl"
    p = plan(tmp_path, store_mp3(dl / "Rude Song.mp3", title="Rude Song"), dl)
    assert p.owner_only and p.go_label == "Use it as the clean version" and p.skip_label == "Leave it"
    assert p.title.startswith("Is this the clean version?")


def test_a_file_nobody_wants_is_left_exactly_where_it_is_and_never_asked_again(tmp_path):
    record(album(tmp_path))
    dl = tmp_path / "dl"
    f = store_mp3(dl / "New Album Song.mp3", title="A Brand New Song", artist="Somebody Else")
    h = host(tmp_path)
    s = seen_of(f, dl)
    assert look.examine(h, s) is None and f.is_file()
    assert state.seen(h.state_dir, s.key)


def test_a_song_rated_explicit_in_the_store_is_never_planned(tmp_path):
    record(album(tmp_path))
    dl = tmp_path / "dl"
    assert plan(tmp_path, store_mp3(dl / "Rude Song [Explicit].mp3", title="Rude Song [Explicit]"), dl) is None


def test_an_album_only_on_the_nas_gets_a_row_and_no_plan(tmp_path, monkeypatch):
    from pomona.plugins import registry

    record(album(tmp_path))
    monkeypatch.setattr(registry, "kept", lambda p: True)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    assert plan(tmp_path, f, dl) is None and f.is_file()
    [row] = rows.rows(tmp_path / "state")
    assert row["group"] == "done" and row["label"] == "Left alone" and "changes nothing" in row["line"]


# ---- the job -------------------------------------------------------------------------------------------------------
def test_the_job_joins_the_song_files_the_store_file_away_and_updates_the_ipod(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Artist" / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    p = plan(tmp_path, f, dl)
    ctx, out = run(tmp_path, p)
    assert (folder / "04 Rude Song CLEAN.mp3").is_file() and not f.exists()
    assert (dl / "_to_delete" / "Artist" / "Rude Song [Clean].mp3").is_file()  # its path under the watched folder
    assert ctx.sent == [(folder, {"title": "Store purchases: update Example Album", "update_only": True})]
    assert ctx.held == [folder] and out["albums"] == [ALBUM] and out["failed"] == [] and out["used"] == 1
    assert any("joined Example Album as track 04" in line and "_to_delete" in line for line in ctx.lines)
    [row] = rows.rows(tmp_path / "state")
    assert row["label"] == "Bought" and row["group"] == "done" and "joined Example Album" in row["line"]
    assert "\u2014" not in " ".join(ctx.lines)


def test_after_leave_the_store_file_stays_where_it_is(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    p = look.examine(host(tmp_path, after="leave"), seen_of(f, dl))
    assert not any(s.action == "move" and s.src == str(f) for s in p.steps)
    assert any(s.action == "move" and s.src == str(f) for s in plan(tmp_path, f, dl).steps)
    _, _ = run(tmp_path, p, settings={"after": "leave"})
    assert f.is_file() and not (dl / "_to_delete").exists() and (folder / "04 Rude Song CLEAN.mp3").is_file()


def test_an_unconfirmed_song_is_joined_only_on_the_owners_go(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song.mp3", title="Rude Song")
    p = plan(tmp_path, f, dl)
    _, out = run(tmp_path, p, owner=False)  # nobody said it is clean
    assert out["left"] == ["Rude Song"] and f.is_file() and not (folder / "04 Rude Song CLEAN.mp3").exists()
    _, out = run(tmp_path, p, owner=True)  # the owner pressed "Use it as the clean version"
    assert (folder / "04 Rude Song CLEAN.mp3").is_file() and not f.exists() and out["failed"] == []


def test_a_whole_album_zip_joins_each_of_its_songs_and_goes_whole_to_to_delete(tmp_path):
    folder = album(tmp_path, titles=TWO)
    record(folder)
    dl = tmp_path / "dl"
    a = store_mp3(tmp_path / "a.mp3", title="Rude Song [Clean]")
    b = store_mp3(tmp_path / "b.mp3", title="Other Rude [Clean]")
    z = dl / "Example Album.zip"
    z.parent.mkdir(parents=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(a, "Example Album/01 Rude Song [Clean].mp3")
        zf.write(b, "Example Album/02 Other Rude [Clean].mp3")
        zf.writestr("Example Album/cover.jpg", b"not a song")
    p = plan(tmp_path, z, dl)
    assert p.params["total"] == 2 and [s["member"] for s in p.params["songs"]] == [
        "Example Album/01 Rude Song [Clean].mp3",
        "Example Album/02 Other Rude [Clean].mp3",
    ]
    ctx, out = run(tmp_path, p)
    assert sorted(x.name for x in folder.glob("*CLEAN.mp3")) == ["02 Rude Song CLEAN.mp3", "04 Other Rude CLEAN.mp3"]
    assert not z.exists() and (dl / "_to_delete" / "Example Album.zip").is_file()
    assert ctx.sent[0][0] == folder and len(ctx.sent) == 1  # one update for the album
    assert out["used"] == 2


def test_a_zip_with_a_song_that_is_not_ours_stays_whole_in_its_place(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    a = store_mp3(tmp_path / "a.mp3", title="Rude Song [Clean]")
    b = store_mp3(tmp_path / "b.mp3", title="A Different Song", artist="Somebody Else")
    z = dl / "Mixed.zip"
    z.parent.mkdir(parents=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(a, "01 Rude Song [Clean].mp3")
        zf.write(b, "02 A Different Song.mp3")
    _, out = run(tmp_path, plan(tmp_path, z, dl))
    assert (folder / "04 Rude Song CLEAN.mp3").is_file() and z.is_file()  # the other song still has to be imported
    assert out["moved_to"] == ""


def test_a_send_that_cant_be_queued_is_said_and_the_join_stands(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    p = plan(tmp_path, f, dl)
    ctx = Ctx(dict(p.params), tmp_path / "state")
    ctx.send_error = "Pomona doesn't know a main iPod yet"
    out = job.run(ctx)  # joined and filed already: Go again would find nothing, so the job doesn't fail
    assert (folder / "04 Rude Song CLEAN.mp3").is_file()
    assert out["unsent"] and out["failed"] == []
    assert any("wasn't sent" in line for line in ctx.lines)


def test_a_store_file_that_cant_be_read_any_more_is_not_joined_and_the_job_says_so(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    p = plan(tmp_path, f, dl)
    f.write_bytes(b"not a song at all" * 100)  # damaged between the plan and Go
    with pytest.raises(ValueError, match="Press Go again"):
        job.run(Ctx(dict(p.params), tmp_path / "state"))
    assert f.is_file() and not list(folder.glob("*CLEAN.mp3"))
    assert any(r["state"] == "failed" for r in state.results(tmp_path / "state"))


def test_a_cancelled_job_changes_nothing(tmp_path):
    folder = album(tmp_path)
    record(folder)
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    ctx = Ctx(dict(plan(tmp_path, f, dl).params), tmp_path / "state")
    ctx.cancel = True
    with pytest.raises(Cancelled):
        job.run(ctx)
    assert f.is_file() and not list(folder.glob("*CLEAN.mp3"))


def test_a_store_file_gone_before_go_changes_nothing(tmp_path):
    record(album(tmp_path))
    dl = tmp_path / "dl"
    f = store_mp3(dl / "Rude Song [Clean].mp3", title="Rude Song [Clean]")
    p = plan(tmp_path, f, dl)
    f.unlink()
    with pytest.raises(ValueError, match="isn't there any more"):
        job.run(Ctx(dict(p.params), tmp_path / "state"))


@pytest.mark.skipif(ffmpeg() is None, reason="needs ffmpeg to make the AAC fixture and the 320 kbps MP3")
def test_an_itunes_purchase_is_made_a_320_kbps_mp3_and_joins_by_its_apple_id(tmp_path):
    folder = album(tmp_path)
    record(folder, apple_track=4242)
    dl = tmp_path / "iTunes Media" / "Music" / "Example Artist" / "Single Version"
    f = store_m4a(dl / "01 Rude Song.m4a", track_id=4242, album_id=77, rating=2)
    root = tmp_path / "iTunes Media"
    p = plan(tmp_path, f, root)
    assert p is not None and not p.owner_only
    _, out = run(tmp_path, p)
    placed = folder / "04 Rude Song CLEAN.mp3"
    from pomona.core import mp3info

    info = mp3info.analyse(placed)
    assert info["bit_rate"] == 320 * 1000 or info["bit_rate"] == 320
    t = ID3(placed)
    assert str(t["TIT2"]) == "Rude Song CLEAN" and tagclean.advisory(t) == 2
    assert "apID" not in str(t) and "A Buyer" not in str(t) and "buyer-account-id" not in str(t)
    assert (root / "_to_delete" / "Music" / "Example Artist" / "Single Version" / "01 Rude Song.m4a").is_file()
    assert out["failed"] == []


def test_the_bought_line_says_to_hide_an_itunes_purchase_and_only_an_itunes_one():
    """An iTunes purchase also shows up on the iPods by itself, as a store song no sync can remove, so its line says
    to hide it in iTunes (owner, 17 Dec 2026); an Amazon one doesn't."""
    from types import SimpleNamespace

    use = SimpleNamespace(title="Rude Song", album="Example Album")
    got = {"track": "04", "original": "moved"}
    line = job.sentence(SimpleNamespace(store="itunes"), use, got)
    assert line.startswith("Bought: Rude Song (clean, iTunes) joined Example Album as track 04; the explicit version")
    assert line.endswith("hide it in iTunes (Account > Purchased)")
    assert "hide" not in job.sentence(SimpleNamespace(store="amazon"), use, got)
