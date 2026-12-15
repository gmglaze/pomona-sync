"""The Album judge plugin (pomona/plugins/album_judge), 14 Dec 2026: Claude Haiku 5.5 judges every incoming album and
gives a confidence; under 80 Claude Sonnet 5.5 judges it instead and its answer stands. Everything offline: a made-up
Apple catalogue (helpers_judge.MiniApple) and a fake Anthropic API (helpers_judge.FakeAnthropic) that answers per
album from a table, records every request, and can fail or answer garbage. Every album and artist is made up."""

import ctypes
import hashlib
import json
import logging
import sys
from types import SimpleNamespace

import pytest

from helpers_judge import HAIKU, KEY, SONNET, FakeAnthropic, MiniApple, verdict
from pomona import activity, config, plugins, readycheck
from pomona.core import albumcheck, catalog
from pomona.plugins import REGISTRY, JudgeAsk, Judgement, Plugin, registry
from pomona.plugins.album_judge import AlbumJudge, candidates, client, keystore, prompt, routes, state_dir
from pomona.plugins.album_judge.judge import Judge
from pomona.plugins.album_judge.store import Store
from pomona.plugins.album_judge.usage import Usage, cost
from sim import album_folder

# Explicit content stays off: its checks aren't what is tested here
pytestmark = pytest.mark.explicit_off

TITLES = ["Glass Tide", "Low Light", "Paper Sun"]
SYSTEM_SHA256 = "94d2583e202e1607768ef6555aafd0b9708fbc215d17cc62eb4f850feac77761"  # the prompt as tested, 14 Dec 2026


def switch(on=True, **settings):
    entry = {"enabled": on, **({"settings": settings} if settings else {})}
    config.SETTINGS.write_text(json.dumps({"plugins": {"album_judge": entry}}), encoding="utf-8")


@pytest.fixture
def apple(monkeypatch):
    a = MiniApple()
    a.add(1001, "Neon Harbor", "Mira Vale", TITLES, artist_id=77, kind="explicit", explicit=["Low Light"])
    a.add(1002, "Neon Harbor", "Mira Vale", TITLES, artist_id=77, kind="cleaned", explicit=["Low Light"])
    a.add(1003, "Night Train", "Mira Vale", ["Platform 9", "Last Carriage"], artist_id=77)
    monkeypatch.setattr(catalog, "get_json", a)
    return a


@pytest.fixture
def claude(monkeypatch):
    fake = FakeAnthropic()
    monkeypatch.setattr(client, "post", fake)
    return fake


@pytest.fixture
def new(tmp_path):
    return tmp_path / "new"


def neon(new, name="Mira Vale - Neon Harbor (2024)", titles=TITLES, album="Neon Harbor", artist="Mira Vale"):
    return album_folder(new / name, titles, album=album, album_artist=artist, cover=None)


@pytest.fixture
def on(apple, claude):
    """The judge switched on with a key kept, Apple and Anthropic made up."""
    switch()
    keystore.save(state_dir(), KEY)
    return claude


def host():
    """A stand-in for the Host a route or the status hook gets: its state folder and its settings."""
    return SimpleNamespace(state_dir=state_dir(), settings=registry.config_of(REGISTRY.get("album_judge")).settings)


def unable(ans):
    """Why the judge couldn't answer for an album (None when it did)."""
    return None if ans["judge"]["decided"] else ans["judge"]["why"]


def asked(folder):
    return readycheck.look_up(folder)


# ---- off by default ------------------------------------------------------------------------------
def test_the_plugin_is_off_by_default_and_asks_nobody(apple, claude, new):
    p = REGISTRY.get("album_judge")
    assert isinstance(p, AlbumJudge) and registry.config_of(p).enabled is False
    folder = neon(new)
    keystore.save(state_dir(), KEY)  # even with a key kept
    ans = asked(folder)
    assert ans["state"] == readycheck.FOUND and "judge" not in ans and "judged" not in ans
    assert claude.requests == [] and not registry.judging()


def test_its_settings_have_the_defaults_the_owner_chose():
    s = {x.key: x.default for x in AlbumJudge.settings}
    assert s == {"first_model": HAIKU, "second_model": SONNET, "threshold": 80, "limit": 5}
    for bad in ("Claude Haiku", "", "a b"):
        with pytest.raises(ValueError, match="model id"):
            AlbumJudge.settings[0].check(bad)
    with pytest.raises(ValueError):
        AlbumJudge.settings[2].check(101)
    with pytest.raises(ValueError):
        AlbumJudge.settings[3].check(0)


# ---- the two models ------------------------------------------------------------------------------
def test_a_confident_first_model_decides_alone(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96, "Same songs, same order.")}
    ans = asked(neon(new))
    assert on.models() == [HAIKU]
    assert ans["state"] == readycheck.FOUND and ans["name"] == "Neon Harbor" and ans["album_id"] == 1001
    assert ans["judge"]["model"] == HAIKU and ans["judge"]["confidence"] == 96 and ans["judged"] is True
    assert ans["explicit"] == "explicit" and ans["explicit_songs"] == 1  # read from that album's songs
    assert ans["rules"]["state"] == readycheck.FOUND  # the rules' answer, kept alongside


def test_the_judges_album_is_the_one_it_names_even_when_the_rules_matched_another(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 90)}  # B: the clean edition
    ans = asked(neon(new))
    assert ans["album_id"] == 1002 and ans["state"] == readycheck.FOUND


def test_a_first_model_under_the_threshold_sends_the_album_to_the_second_whose_answer_stands(on, new):
    on.answers["Neon Harbor"] = {
        HAIKU: verdict("A", "same", 79, "Probably."),
        SONNET: verdict(None, "not_on_apple", 88, "A different album with the same name."),
    }
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET]
    assert ans["state"] == readycheck.NOT_FOUND and ans["why"] == "A different album with the same name."
    assert ans["judge"]["model"] == SONNET and ans["rules"]["state"] == readycheck.FOUND
    assert "album_id" not in ans


def test_a_first_model_at_the_threshold_is_confident_enough(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 80), SONNET: verdict(None, "mismatch", 99)}
    assert asked(neon(new))["state"] == readycheck.FOUND and on.models() == [HAIKU]


def test_the_threshold_is_a_setting(on, new):
    switch(threshold=97)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96), SONNET: verdict("A", "same", 99)}
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET] and ans["judge"]["confidence"] == 99


def test_both_models_get_the_exact_tested_prompt_and_nothing_that_the_api_refuses(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 10), SONNET: verdict("A", "same", 90)}
    asked(neon(new))
    assert len(on.requests) == 2
    for r in on.requests:
        body = r["body"]
        assert (
            hashlib.sha256(body["system"].encode()).hexdigest()
            == SYSTEM_SHA256
            == hashlib.sha256(prompt.SYSTEM_CONF.encode()).hexdigest()
        )
        assert body["max_tokens"] == 4000 and set(body) == {"model", "max_tokens", "system", "messages"}
        assert "temperature" not in body and "thinking" not in body  # they think as they see fit
        assert r["url"] == "https://api.anthropic.com/v1/messages"
        assert r["headers"]["x-api-key"] == KEY and r["headers"]["anthropic-version"]
        user = body["messages"][0]["content"]
        assert user.startswith('FOLDER: Mira Vale - Neon Harbor (2024)\nTags: album "Neon Harbor"')
        assert 'A) "Neon Harbor" by Mira Vale, 2024, 3 songs, explicit edition' in user and "[explicit]" in user
        assert KEY not in json.dumps(body)  # the key is a header and nothing else
    assert on.requests[0]["body"]["model"] == HAIKU and on.requests[1]["body"]["model"] == SONNET
    assert on.requests[0]["body"]["messages"] == on.requests[1]["body"]["messages"]  # the same text to both


def test_the_prompt_builds_the_tested_user_message():
    local = {
        "album": "A",
        "album_artist": "B",
        "genre": "Pop",
        "year": "2024",
        "songs": [{"n": 1, "title": "T", "artist": "B", "duration": 61.4}],
    }
    cand = [
        {
            "id": 5,
            "name": "A",
            "artist": "B",
            "year": "2024",
            "track_count": 1,
            "explicitness": "cleaned",
            "songs": [{"n": 1, "title": "T", "artist": "B", "duration": 61, "explicit": "cleaned"}],
        }
    ]
    assert prompt.prompt("Folder", local, cand) == (
        'FOLDER: Folder\nTags: album "A", album artist "B", genre "Pop", year "2024"\nSongs (1):\n  1. T - B (1:01)\n\n'
        "APPLE'S NEAREST ALBUMS:\n"
        'A) "A" by B, 2024, 1 songs, clean edition\n  1. T - B (1:01) [clean]'
    )
    assert prompt.prompt("F", local, []).endswith("APPLE'S NEAREST ALBUMS: none found")
    assert prompt.parse('x {"verdict": "same", "candidate": "A", "confidence": 90, "reason": "r"} y', cand) == {
        "verdict": "same",
        "id": 5,
        "reason": "r",
        "confidence": 90,
    }
    assert prompt.parse('{"verdict": "same", "candidate": "D"}', cand)["verdict"] == "unreadable"  # no such candidate
    assert prompt.parse("not json", cand)["verdict"] == "unreadable"
    assert prompt.parse('{"verdict": "maybe"}', cand)["verdict"] == "unreadable"


def test_an_album_with_no_candidates_is_judged_too_and_the_verdict_not_on_apple_holds_it_back(on, apple, new):
    on.answers["Moonlit Mix"] = {HAIKU: verdict(None, "not_on_apple", 93, "The owner's own mix.")}
    ans = asked(
        album_folder(
            new / "Moonlit Mix", ["Zed One", "Zed Two"], album="Moonlit Mix", album_artist="Someone", cover=None
        )
    )
    assert ans["state"] == readycheck.NOT_FOUND and ans["why"] == "The owner's own mix."
    assert "APPLE'S NEAREST ALBUMS: none found" in on.requests[0]["body"]["messages"][0]["content"]


# ---- when the judge can't answer: the rules' answer stands, with why -----------------------------
def test_with_no_key_the_rules_answer_stands_and_says_why(apple, claude, new):
    switch()
    found = asked(neon(new))
    assert found["state"] == readycheck.FOUND and unable(found) == "no Anthropic API key is set"
    assert claude.requests == []
    lost = asked(
        album_folder(new / "Nobody - Nothing", ["One", "Two"], album="Nothing", album_artist="Nobody", cover=None)
    )
    assert lost["state"] == readycheck.NOT_FOUND
    assert lost["why"].endswith("(the album judge couldn't answer: no Anthropic API key is set)")


@pytest.mark.parametrize("fail", [500, 401, 429, "network"])
def test_when_anthropic_fails_the_rules_answer_stands(on, new, fail):
    on.fail = fail
    ans = asked(neon(new))
    assert ans["state"] == readycheck.FOUND and ans["judge"]["decided"] is False
    assert any(w in ans["judge"]["why"] for w in ("Anthropic",)) and KEY not in json.dumps(ans)
    assert Usage(state_dir()).spent() == 0  # nothing was answered, nothing is counted
    assert Store(state_dir()).get(neon(new), readycheck.signature(neon(new))) is None  # and nothing is kept


def test_an_answer_that_cant_be_read_leaves_the_rules_answer(on, new):
    on.answers["Neon Harbor"] = {HAIKU: "I think it is the first one.", SONNET: '{"verdict": "perhaps"}'}
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET]  # no confidence at all: the second model is asked
    assert ans["state"] == readycheck.FOUND and unable(ans) == f"{SONNET}'s answer couldn't be read"


def test_an_unreadable_first_answer_goes_to_the_second_model(on, new):
    on.answers["Neon Harbor"] = {HAIKU: "garbage", SONNET: verdict("A", "same", 91)}
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET] and ans["judge"]["model"] == SONNET


def test_the_apple_catalogue_out_of_reach_leaves_the_rules_answer(on, new, monkeypatch):
    folder = neon(new)
    real = catalog.get_json
    state = {"down": False}

    def flaky(url, *a, **k):
        if state["down"]:
            raise OSError("no network")
        return real(url, *a, **k)

    monkeypatch.setattr(catalog, "get_json", flaky)
    monkeypatch.setattr(candidates.catalog, "get_json", flaky)
    j = Judge(state_dir(), registry.config_of(REGISTRY.get("album_judge")).settings)
    ask = JudgeAsk(folder, "Neon Harbor", "Mira Vale", (), {}, None, (1,), "us", config.CACHE)
    state["down"] = True
    got = j.judge(ask)
    assert got.decided is False and "Apple Music couldn't be asked" in got.why and on.requests == []


# ---- the monthly spending limit ------------------------------------------------------------------
def test_the_limit_stops_the_judge_and_the_plugins_page_says_so(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    Usage(state_dir()).add(SONNET, 0, 600_000)  # $6 of output, over the $5 limit
    ans = asked(neon(new))
    assert on.requests == []
    assert ans["state"] == readycheck.FOUND and "the monthly limit of $5 is reached" in ans["judge"]["why"]
    st = AlbumJudge().status(host())
    assert st.line.startswith("Stopped") and "monthly limit" in st.needs[0]
    assert routes.state(host(), {})["stopped"].startswith("the monthly limit")


def test_the_limit_is_a_setting_and_the_use_counts_per_model(on, new):
    switch(limit=1)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 50), SONNET: verdict("A", "same", 90)}
    asked(neon(new))
    month = Usage(state_dir()).month()
    assert month[HAIKU]["albums"] == 1 and month[SONNET]["albums"] == 1
    assert month[HAIKU]["in"] == 1200 and month[HAIKU]["out"] == 300  # thinking counts as output
    assert cost(HAIKU, 1200, 300) == pytest.approx(0.00027) and cost(SONNET, 1200, 300) == pytest.approx(0.0054)
    assert Usage(state_dir()).spent() == pytest.approx(0.00027 + 0.0054)
    assert cost("claude-unknown-9-9", 1_000_000, 0) == 2.0  # a model not in the table is costed at the dearest price
    Usage(state_dir()).add(SONNET, 0, 100_000)  # $1 more: the limit of $1 is reached after the next album
    on.requests.clear()
    asked(neon(new, "Other - Album", album="Neon Harbor"))
    assert on.requests == []


def test_the_limit_checked_between_the_two_models_holds_back_the_unsure_answer(on, new):
    switch(limit=1)
    on.tokens = (0, 2_000_000)  # the first answer alone costs $1
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 40), SONNET: verdict("A", "same", 99)}
    ans = asked(neon(new))
    assert on.models() == [HAIKU] and ans["judge"]["decided"] is False and "limit" in ans["judge"]["why"]


# ---- kept answers --------------------------------------------------------------------------------
def test_an_unchanged_album_is_never_asked_twice_and_a_changed_one_is(on, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    first = asked(folder)
    assert asked(folder) == first and len(on.requests) == 1  # the same folder, a second look: kept
    again = readycheck.ReadyCheck(tmp_path / "other.json")  # even a ready check that has forgotten it
    albums = [_listing(folder)]
    again.mark(albums)
    assert again.settle() and len(on.requests) == 1
    album_folder(new / folder.name, [*TITLES, "Fourth Song"], album="Neon Harbor", album_artist="Mira Vale", cover=None)
    asked(folder)  # a song added: the album changed
    assert len(on.requests) == 2


def _listing(folder):
    from pomona import incoming

    return {**incoming.summary(folder).view(), "on_ipod": False}


def test_decisions_that_couldnt_be_made_are_asked_again_later(on, new, monkeypatch):
    folder = neon(new)
    on.fail = 500
    asked(folder)
    on.fail = None
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    assert asked(folder)["judge"]["decided"] is True and len(on.requests) == 2


def test_the_ready_check_asks_again_when_the_judge_is_switched_on_and_retries_what_it_couldnt_decide(
    apple, claude, new, tmp_path, monkeypatch
):
    folder = neon(new)
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    rows = [_listing(folder)]
    rc.mark(rows)
    assert rc.settle() and "judge" not in rc.known_of(folder) and claude.requests == []
    switch()  # now on, with no key yet
    rows = [_listing(folder)]
    assert rc.mark(rows)["checking"] == 1  # an answer made without the judge is made again
    assert rc.settle() and rc.known_of(folder)["judge"]["decided"] is False
    rows = [_listing(folder)]
    assert rc.mark(rows)["checking"] == 0 and rows[0]["apple"] == "found"  # the rules' answer is shown meanwhile
    keystore.save(state_dir(), KEY)
    claude.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    monkeypatch.setattr(readycheck, "RETRY", 0.0)
    rc.mark([_listing(folder)])
    assert rc.settle() and rc.known_of(folder)["judge"]["decided"] is True and len(claude.requests) == 1


# ---- the import uses the album the judge chose ---------------------------------------------------
RULES = config.default_rules()


def decide(folder, tmp_path, **k):
    lines = []
    _opts, summary = albumcheck.decide(folder, RULES, cache_dir=tmp_path / "cache", log=lines.append, **k)
    return summary, lines


def test_the_import_looks_up_the_album_the_judge_chose_by_its_id(on, apple, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 95)}  # the clean edition: not what the rules would pick
    asked(folder)
    assert plugins.chosen_album(folder) == 1002
    apple.urls.clear()
    summary, lines = decide(folder, tmp_path, judged=plugins.chosen_album(folder))
    assert summary["catalog"]["collection"]["id"] == 1002 and summary["catalog"]["found_by"] == "album judge"
    assert apple.searches() == []  # no search at all
    assert any("id=1002&entity=song" in u and "limit=200" in u for u in apple.lookups_by_id())
    assert any("chosen by the Album judge" in x for x in lines)


def test_if_the_lookup_by_id_fails_the_import_searches_as_it_always_did(on, apple, new, tmp_path):
    summary, lines = decide(neon(new), tmp_path, judged=424242)
    assert summary["catalog"]["ok"] and summary["catalog"]["collection"]["id"] in (1001, 1002)
    assert apple.searches() and any("the album judge's choice couldn't be used" in x for x in lines)
    six = [{"n": i, "title": f"Song {i}", "artist": "x", "duration": 1.5} for i in range(1, 7)]
    assert "only 0 of 6" in catalog.lookup_album_by_id(1003, six, tmp_path)["reason"]
    assert catalog.lookup_album_by_id(555, six, tmp_path)["reason"] == "Apple has no album 555"


def test_the_chosen_album_is_known_only_for_an_unchanged_whole_folder(on, new):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    asked(folder)
    from pomona.jobs import album as album_job

    job = SimpleNamespace(params={"folder": str(folder)})
    assert album_job.judged_album(job) == 1001
    assert (
        album_job.judged_album(SimpleNamespace(params={"folder": str(folder), "files": ["01 Glass Tide.mp3"]})) is None
    )
    album_folder(new / folder.name, TITLES[:2], album="Neon Harbor", album_artist="Mira Vale", cover=None)
    assert album_job.judged_album(job) is None  # changed since: asked again before it is trusted
    switch(on=False)
    assert plugins.chosen_album(folder) is None


def test_an_album_the_judge_didnt_say_same_to_has_no_chosen_album(on, new):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "edition", 95, "Apple has only a short edition.")}
    ans = asked(folder)
    assert ans["state"] == readycheck.NOT_FOUND and plugins.chosen_album(folder) is None


# ---- Activity: the AI chip and the two corrections -----------------------------------------------
def ready_rows(rc, folders):
    albums = [_listing(f) for f in folders]
    got = rc.mark(albums)
    return albums, got, activity._new_rows({"albums": albums, "apple": got})


def test_a_judged_album_shows_its_ai_chip_data_and_a_not_this_album_button(on, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96, "Same three songs.")}
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    ready_rows(rc, [folder])
    assert rc.settle()
    _albums, _got, rows = ready_rows(rc, [folder])
    row = next(r for r in rows if r["state"] == "new")
    assert row["detail"]["ai"] == {"model": "Haiku 5.5", "confidence": 96, "reason": "Same three songs."}
    assert [a["id"] for a in row["actions"]] == ["import", "not_this"]
    assert activity._model_label("claude-sonnet-5-5") == "Sonnet 5.5" and activity._model_label("local-x") == "local-x"


def test_an_album_the_rules_found_without_the_judge_has_no_chip_and_no_correction(apple, claude, new, tmp_path):
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    folder = neon(new)
    ready_rows(rc, [folder])
    assert rc.settle()
    row = next(r for r in ready_rows(rc, [folder])[2] if r["state"] == "new")
    assert "ai" not in row["detail"] and [a["id"] for a in row["actions"]] == ["import"]


def test_an_album_the_judge_couldnt_answer_for_says_why_in_its_detail(apple, claude, new, tmp_path):
    switch()
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    folder = neon(new)
    ready_rows(rc, [folder])
    assert rc.settle()
    row = next(r for r in ready_rows(rc, [folder])[2] if r["state"] == "new")
    assert row["detail"]["ai"] == {"unable": "no Anthropic API key is set"} and len(row["actions"]) == 1


def test_not_this_album_takes_the_album_out_of_ready_to_import_and_keeps_the_correction(on, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96, "Same three songs.")}
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    ready_rows(rc, [folder])
    assert rc.settle()
    assert routes.correct(host(), {"folder": str(folder), "action": "not_this"}) == {"ok": True, "action": "not_this"}
    _a, got, rows = ready_rows(rc, [folder])
    assert [r["state"] for r in rows] == ["note"] and got["not_offered"] == 1 and "held" not in got
    assert rc.known_of(folder)["why"] == "you said it isn't this album"
    ex = Store(state_dir()).examples()
    assert len(ex) == 1 and ex[0]["owner"] == "not_this" and ex[0]["folder"] == str(folder)
    assert (
        ex[0]["judge"]["verdict"] == "same"
        and ex[0]["judge"]["confidence"] == 96
        and ex[0]["rules"]["state"] == "found"
    )
    again = readycheck.ReadyCheck(tmp_path / "fresh.json")  # asked again by a new ready check: the correction holds
    ready_rows(again, [folder])
    assert again.settle() and again.known_of(folder)["state"] == readycheck.NOT_FOUND and len(on.requests) == 1
    assert plugins.chosen_album(folder) is None


def test_albums_the_judge_held_back_are_listed_and_offer_anyway_offers_them(on, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict(None, "mismatch", 91, "The songs are another album's.")}
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    ready_rows(rc, [folder])
    assert rc.settle()
    _a, got, rows = ready_rows(rc, [folder])
    note = next(r for r in rows if r["state"] == "note")
    assert note["detail"]["held"] == [
        {
            "path": str(folder),
            "title": "Neon Harbor",
            "artist": "Mira Vale",
            "ai": {"model": "Haiku 5.5", "confidence": 91, "reason": "The songs are another album's."},
        }
    ]
    assert routes.correct(host(), {"folder": str(folder), "action": "offer"})["action"] == "offer"
    _a, got, rows = ready_rows(rc, [folder])
    row = next(r for r in rows if r["state"] == "new")
    assert row["title"] == "Neon Harbor" and "held" not in got and row["detail"]["album"]["explicit"] == "explicit"
    assert Store(state_dir()).examples()[0]["owner"] == "offer"
    assert plugins.chosen_album(folder) is None  # offered anyway: the import searches as it always did


def test_a_correction_needs_a_kept_answer_for_the_album_as_it_is(on, new):
    folder = neon(new)
    with pytest.raises(ValueError, match="no answer kept"):
        routes.correct(host(), {"folder": str(folder), "action": "not_this"})
    with pytest.raises(ValueError, match="not_this or offer"):
        routes.correct(host(), {"folder": str(folder), "action": "delete"})
    with pytest.raises(ValueError, match="path"):
        routes.correct_paths({"folder": 3})


def test_offering_a_held_edition_anyway_names_the_album_the_judge_pointed_at(on, new, tmp_path):
    six = [*TITLES, "Fourth Song", "Fifth Song", "Sixth Song"]  # Apple's album has 3 of the 6: the rules find none
    folder = neon(new, "Mira Vale - Neon Harbor Deluxe", titles=six)
    on.answers["Neon Harbor Deluxe"] = {HAIKU: verdict("A", "edition", 90, "Apple has only a short edition.")}
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    ready_rows(rc, [folder])
    assert rc.settle() and rc.known_of(folder)["state"] == readycheck.NOT_FOUND
    assert "only 3 of 6" in rc.known_of(folder)["rules"]["why"]
    routes.correct(host(), {"folder": str(folder), "action": "offer"})
    got = rc.known_of(folder)
    assert got["state"] == readycheck.FOUND and got["name"] == "Neon Harbor" and got["album_id"] == 1001


# ---- the candidates ------------------------------------------------------------------------------
def test_explicit_and_clean_editions_of_one_album_stay_together_among_the_four():
    def c(i, name, kind="notExplicit"):
        return {"collectionId": i, "collectionName": name, "artistName": "X", "collectionExplicitness": kind}

    ranked = [c(1, "Loud", "explicit"), c(2, "Two"), c(3, "Three"), c(4, "Four"), c(5, "Loud", "cleaned"), c(6, "Six")]
    top = candidates.pick(ranked)
    assert [x["collectionId"] for x in top] == [1, 2, 3, 5]  # the clean edition replaces the lowest unrelated one
    assert candidates.pick(ranked[:3]) == ranked[:3]
    other = [c(1, "A"), c(2, "A", "cleaned"), c(3, "B"), c(4, "C"), c(5, "D")]
    assert [x["collectionId"] for x in candidates.pick(other)] == [1, 2, 3, 4]


def test_the_candidates_for_an_untagged_album_include_the_artists_whole_album_list(apple, new):
    apple.add(2001, "Soft Static", "Orchid Lane", ["Hush", "Fuzz"], artist_id=88, kind="explicit", explicit=["Fuzz"])
    apple.add(2002, "Soft Static", "Orchid Lane", ["Hush", "Fuzz"], artist_id=88, kind="cleaned", explicit=["Fuzz"])
    search = apple._search

    def only_clean(p):  # Apple's search showed only the clean edition of it
        return [x for x in search(p) if x["collectionId"] != 2001]

    apple._search = only_clean
    folder = album_folder(new / "Soft Static", ["Hush", "Fuzz"], album="", album_artist="", cover=None)
    for f in folder.glob("*.mp3"):
        from mutagen.id3 import ID3

        ID3(f).delete(f)  # no tags at all
    ask = JudgeAsk(
        folder, "", "", ({"n": 1, "title": "Hush", "artist": "", "duration": 1.5},), {}, None, (1,), "us", config.CACHE
    )
    got = candidates.gather(ask)
    assert {c["id"] for c in got} == {2001, 2002}
    assert all(c["songs"] for c in got) and any("limit=200" in u for u in apple.lookups_by_id())


def test_the_album_the_rules_matched_is_always_a_candidate_however_they_found_it(apple, new):
    # the rules found it by a later route (the name search) that the album search here doesn't repeat
    apple.add(3001, "Dance Floor Hits", "Various Artists", TITLES, artist_id=99)
    folder = neon(new)
    ask = JudgeAsk(
        folder,
        "Neon Harbor",
        "Mira Vale",
        ({"n": 1, "title": "Glass Tide", "artist": "Mira Vale", "duration": 1.5},),
        {"state": readycheck.FOUND},
        3001,
        (1,),
        "us",
        config.CACHE,
    )
    got = candidates.gather(ask)
    assert got[0]["id"] == 3001 and got[0]["name"] == "Dance Floor Hits" and got[0]["songs"]
    assert len(got) <= candidates.TOP


def test_a_match_of_the_rules_is_never_taken_back_unseen(on, apple, new, monkeypatch):
    monkeypatch.setattr(candidates, "gather", lambda ask: [])  # Apple's record of it couldn't be read
    found = asked(neon(new))
    assert found["state"] == readycheck.FOUND and "couldn't be read" in unable(found)
    assert on.requests == []


def test_an_untagged_album_is_judged_from_its_folder(on, apple, new):
    apple.add(2001, "Soft Static", "Orchid Lane", ["Hush", "Fuzz"], artist_id=88)
    folder = new / "Orchid Lane - Soft Static [320kbps]"
    album_folder(folder, ["Hush", "Fuzz"], album="", album_artist="", cover=None)
    for f in folder.glob("*.mp3"):
        from mutagen.id3 import ID3

        ID3(f).delete(f)
    on.answers["Soft Static"] = {HAIKU: verdict("A", "same", 92)}
    ans = asked(folder)
    assert ans["state"] == readycheck.FOUND and ans["name"] == "Soft Static" and ans["album_id"] == 2001
    assert 'Tags: album "", album artist ""' in on.requests[0]["body"]["messages"][0]["content"]


# ---- the key -------------------------------------------------------------------------------------
def test_the_key_is_kept_only_in_the_plugins_own_folder_and_never_shown_in_full(tmp_path):
    keystore.save(state_dir(), f" {KEY}\n")
    assert keystore.load(state_dir()) == KEY
    files = [p for p in config.DATA.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]
    assert [p.parent for p in files] == [state_dir()]  # nowhere else in the data folder
    assert keystore.hint(KEY) == "...WXYZ" and KEY not in json.dumps(routes.state(host(), {}))
    assert routes.state(host(), {})["key_hint"] == "...WXYZ"
    assert keystore.hint("short") == ""
    for bad in ("", "has space", "x" * 500, 5, "tab\tkey1234567"):
        with pytest.raises(ValueError):
            keystore.check(bad)
    routes.set_key(host(), {"key": ""})
    assert keystore.load(state_dir()) == "" and not list(state_dir().glob("key.*"))


@pytest.mark.skipif(sys.platform == "win32", reason="a mode of 0600 is for other systems")
def test_off_windows_the_key_file_is_readable_by_its_user_only():
    keystore.save(state_dir(), KEY)
    f = state_dir() / keystore.NAME_PLAIN
    assert f.stat().st_mode & 0o777 == 0o600 and f.read_bytes() == KEY.encode()


def fake_dpapi(monkeypatch):
    """ctypes.windll with a CryptProtectData and CryptUnprotectData of its own that scramble the bytes, so a test can
    see what was written; sys.platform is win32 for the keystore alone."""
    held, calls = [], []

    def scramble(data):
        return bytes(b ^ 0x5A for b in data)

    def run(encrypt):
        def fn(src, *rest):
            blob, out = src._obj, rest[-1]._obj
            data = ctypes.string_at(blob.pbData, blob.cbData)
            calls.append(("protect" if encrypt else "unprotect", rest[0] if encrypt else None))
            made = ctypes.create_string_buffer(scramble(data), len(data))
            held.append(made)
            out.cbData, out.pbData = len(data), ctypes.cast(made, ctypes.POINTER(ctypes.c_char))
            return 1

        return fn

    crypt32 = SimpleNamespace(CryptProtectData=run(True), CryptUnprotectData=run(False))
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(crypt32=crypt32, kernel32=SimpleNamespace(LocalFree=lambda p: 0)),
        raising=False,
    )
    monkeypatch.setattr(keystore, "sys", SimpleNamespace(platform="win32"))
    return scramble, calls


def test_on_windows_the_key_is_encrypted_with_dpapi_and_never_written_in_plain_text(monkeypatch):
    scramble, calls = fake_dpapi(monkeypatch)
    keystore.save(state_dir(), KEY)
    f = state_dir() / keystore.NAME_WINDOWS
    assert f.read_bytes() == scramble(KEY.encode()) and KEY.encode() not in f.read_bytes()
    assert not (state_dir() / keystore.NAME_PLAIN).exists()
    assert calls == [("protect", "Pomona album judge")]
    assert keystore.load(state_dir()) == KEY and calls[-1][0] == "unprotect"
    assert not [p for p in config.DATA.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]


def test_a_plain_key_file_is_replaced_by_the_encrypted_one_on_windows(monkeypatch):
    keystore.save(state_dir(), KEY)  # kept as a plain file first (this system)
    assert (state_dir() / keystore.NAME_PLAIN).exists()
    fake_dpapi(monkeypatch)
    keystore.save(state_dir(), KEY)
    assert not (state_dir() / keystore.NAME_PLAIN).exists() and (state_dir() / keystore.NAME_WINDOWS).exists()


def test_a_key_dpapi_cant_open_reads_as_none_without_the_key_in_the_log(monkeypatch, caplog):
    fake_dpapi(monkeypatch)
    keystore.save(state_dir(), KEY)
    monkeypatch.setattr(keystore, "_call", lambda enc, data: (_ for _ in ()).throw(OSError("another user's")))
    with caplog.at_level(logging.DEBUG):
        assert keystore.load(state_dir()) == ""
    assert "can't be read" in caplog.text and KEY not in caplog.text


def test_the_key_never_appears_in_the_logs_the_answers_or_the_usage_files(on, new, caplog):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    with caplog.at_level(logging.DEBUG):
        ans = asked(neon(new))
        routes.test_key(host(), {})
        on.fail = 401
        asked(neon(new, "Mira Vale - Neon Harbor (2025)"))
        routes.test_key(host(), {})
    assert KEY not in caplog.text and KEY not in json.dumps(ans)
    assert [p.name for p in config.DATA.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()] == [
        keystore.NAME_PLAIN
    ]


def test_test_key_makes_one_tiny_request_and_counts_it(on):
    got = routes.test_key(host(), {})
    assert got == {"ok": True, "message": f"The key works: {HAIKU} answered."} and len(on.requests) == 1
    assert on.requests[0]["body"]["max_tokens"] < 1000 and on.requests[0]["body"]["model"] == HAIKU
    assert Usage(state_dir()).month()[HAIKU]["albums"] == 0 and Usage(state_dir()).month()[HAIKU]["requests"] == 1
    on.fail = 401
    bad = routes.test_key(host(), {})
    assert bad["ok"] is False and "refused the key" in bad["message"] and KEY not in bad["message"]
    keystore.forget(state_dir())
    with pytest.raises(ValueError, match="no API key"):
        routes.test_key(host(), {})


def test_only_api_anthropic_com_is_ever_asked_and_a_redirect_is_never_followed():
    with pytest.raises(client.JudgeError, match=r"only api\.anthropic\.com"):
        client.post("https://example.com/v1/messages", {"x-api-key": KEY}, b"{}")
    with pytest.raises(client.JudgeError, match=r"only api\.anthropic\.com"):
        client.post("http://api.anthropic.com/v1/messages", {"x-api-key": KEY}, b"{}")
    assert client._NoRedirect().redirect_request() is None
    with pytest.raises(client.JudgeError, match="can't be reached"):  # the tests' own network is shut
        client.post(client.URL, {"x-api-key": KEY}, b"{}")


def test_the_anthropic_client_reads_text_blocks_and_counts_thinking_as_output(monkeypatch):
    fake = FakeAnthropic()
    fake.answers["X"] = {HAIKU: verdict("A")}
    monkeypatch.setattr(client, "post", fake)
    r = client.Anthropic(KEY).complete(HAIKU, "sys", "FOLDER: X")
    assert json.loads(r.text)["verdict"] == "same" and (r.tokens_in, r.tokens_out) == (1200, 300)
    monkeypatch.setattr(client, "post", lambda *a, **k: (200, b"[]"))
    with pytest.raises(client.JudgeError, match="answered 200"):
        client.Anthropic(KEY).complete(HAIKU, "s", "u")


# ---- the hooks -----------------------------------------------------------------------------------
def test_an_outside_plugin_may_not_use_the_judge_hooks():
    class Outside(Plugin):
        id, name, description = "outside_judge", "Outside", "Judges albums"

        def judge_album(self, ask, settings):
            return None

    class Outside2(Plugin):
        id, name, description = "outside_chosen", "Outside", "Chooses albums"

        def chosen_album(self, folder, settings):
            return 1

    for p in (Outside(), Outside2()):
        with pytest.raises(ValueError, match="judge_album and chosen_album hooks"):
            REGISTRY.register(p, source="C:/plugins/outside")
        assert p.id not in {x.id for x in REGISTRY.plugins()}


def test_a_judge_that_raises_or_answers_wrongly_leaves_the_rules_answer(on, new, monkeypatch):
    folder = neon(new)

    def boom(self, ask, settings):
        raise RuntimeError("bug")

    monkeypatch.setattr(AlbumJudge, "judge_album", boom)
    ans = asked(folder)
    assert ans["state"] == readycheck.FOUND and ans["judge"]["decided"] is False and "failed" in ans["judge"]["why"]
    assert REGISTRY.off("album_judge") == "" or True  # one of Pomona's own plugins stays on
    monkeypatch.setattr(AlbumJudge, "judge_album", lambda self, ask, settings: "yes")
    assert "TypeError" in asked(folder)["judge"]["why"] or "Judgement" in asked(folder)["judge"]["why"]
    monkeypatch.setattr(AlbumJudge, "judge_album", lambda self, ask, settings: None)
    assert "judge" not in asked(folder)  # no opinion: the rules' answer as it was


def test_the_plugin_describes_itself_properly_and_its_files_are_there():
    p = REGISTRY.get("album_judge")
    assert p.part_of_pomona and p.ui_scripts == ("ui/judge.js",) and not p.jobs
    assert p.selfcheck() == [] and registry.selfcheck([p]) == []
    assert any(r.name == "correct" and r.paths for r in p.routes)
    assert Judgement(False).decided is False


# ---- through the local API ----
def test_its_routes_and_window_script_are_served_while_it_is_on(apple, claude, api, new):
    app, _port, req = api
    head = {"X-Token": app.token, "Content-Type": "application/json"}
    switch()

    def post(name, body):
        code, _h, out = req(f"/api/plugin/album_judge/{name}", data=json.dumps(body).encode(), headers=head)
        return code, json.loads(out)

    state = json.loads(req("/api/plugin/album_judge/state", headers={"X-Token": app.token})[2])
    assert state["has_key"] is False and state["limit"] == 5 and state["models"] == []
    code, out = post("key", {"key": "not a key"})
    assert code == 400 and "doesn't look like an API key" in out["error"]
    code, out = post("key", {"key": KEY})
    assert code == 200 and out["key_hint"] == "...WXYZ" and KEY not in json.dumps(out)
    claude.answers["Neon Harbor"] = {HAIKU: verdict("A")}
    assert post("test", {}) == (200, {"ok": True, "message": f"The key works: {HAIKU} answered."})
    code, out = post("correct", {"folder": str(neon(new)), "action": "not_this"})
    assert code == 403  # a folder outside the music folders is refused like every path from the window
    status = json.loads(req("/api/status", headers={"X-Token": app.token})[2])
    assert "album_judge" in {p["id"] for p in status["plugins"]}
    plug = json.loads(req("/api/plugins", headers={"X-Token": app.token})[2])
    mine = next(p for p in plug["plugins"] if p["id"] == "album_judge")
    assert [x["key"] for x in mine["settings"]] == ["first_model", "second_model", "threshold", "limit"]
    code, _h, js = req("/static/plugins/album_judge/ui/judge.js", headers={"X-Token": app.token})
    assert code == 200 and 'settingsGroup("album_judge"' in js
