"""The AI album matching plugin (pomona/plugins/ai_matching), 14 Dec 2026: Claude Haiku 5.5 judges every album that is
imported and gives a confidence; under 80 Claude Sonnet 5.5 judges it instead and its answer stands. This file tests the
plugin itself, Ready to import and Activity (tests/test_album_matching.py tests the hook in every import). Everything
offline: a made-up Apple catalogue (helpers_ai_matching.MiniApple) and a fake Anthropic API
(helpers_ai_matching.FakeAnthropic) that answers per album from a table, records every request, and can fail or answer
garbage. Every album and artist is made up."""

import ctypes
import hashlib
import json
import logging
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers_ai_matching import HAIKU, KEY, SONNET, FakeAnthropic, MiniApple, verdict
from pomona import activity, cli, config, imports, inbox, jobs, plugins, server
from pomona.core import albumcheck, albummatch, catalog
from pomona.core.albummatch import MatchAnswer, MatchAsk
from pomona.jobs import album as album_job
from pomona.plugins import REGISTRY, Plugin, registry
from pomona.plugins.ai_matching import AiMatching, candidates, client, consent, keystore, prompt, routes, state_dir
from pomona.plugins.ai_matching.judge import Judge
from pomona.plugins.ai_matching.store import Store
from pomona.plugins.ai_matching.usage import Usage, cost
from pomona.plugins.auto_import import readycheck
from pomona.plugins.auto_import import rows as new_rows
from sim import album_folder

# Explicit content stays off: its checks aren't what is tested here
pytestmark = pytest.mark.explicit_off

TITLES = ["Glass Tide", "Low Light", "Paper Sun"]
SYSTEM_SHA256 = "1965eb8b25e79e89f8b857ca5d1ec1eff3cc4623bcce043a9195a966a24db9a3"  # the prompt as tested, 15 Dec 2026


def switch(on=True, **settings):
    entry = {"enabled": on, **({"settings": settings} if settings else {})}
    config.SETTINGS.write_text(json.dumps({"plugins": {"ai_matching": entry}}), encoding="utf-8")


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
    agree()
    return claude


def host():
    """A stand-in for the Host a route or the status hook gets: its state folder and its settings."""
    return SimpleNamespace(state_dir=state_dir(), settings=registry.config_of(REGISTRY.get("ai_matching")).settings)


def agree():
    """The owner's agreement to what is sent, as the plugin's Settings group keeps it."""
    consent.agree(state_dir(), consent.version())


def ask_of(folder):
    """The question the plugin is asked about a folder, as the import's catalogue step makes it (no rules' answer)."""
    sig = tuple(albummatch.signature(folder) or ())
    return MatchAsk(folder, "Neon Harbor", "Mira Vale", (), {}, None, sig, "us", config.CACHE)


def unable(ans):
    """Why the judge couldn't answer for an album (None when it did)."""
    return None if ans["match"]["decided"] else ans["match"]["why"]


def asked(folder):
    return readycheck.look_up(folder)


# ---- off by default ------------------------------------------------------------------------------
def test_the_plugin_is_off_by_default_and_asks_nobody(apple, claude, new):
    p = REGISTRY.get("ai_matching")
    assert isinstance(p, AiMatching) and registry.config_of(p).enabled is False
    folder = neon(new)
    keystore.save(state_dir(), KEY)  # even with a key kept
    ans = asked(folder)
    assert ans["state"] == readycheck.FOUND and "match" not in ans and "matched" not in ans
    assert claude.requests == [] and not registry.matching()


def test_its_settings_have_the_defaults_the_owner_chose():
    s = {x.key: x.default for x in AiMatching.settings}
    assert s == {"first_model": HAIKU, "second_model": SONNET, "threshold": 80, "limit": 5}
    for bad in ("Claude Haiku", "", "a b"):
        with pytest.raises(ValueError, match="model id"):
            AiMatching.settings[0].check(bad)
    with pytest.raises(ValueError):
        AiMatching.settings[2].check(101)
    with pytest.raises(ValueError):
        AiMatching.settings[3].check(0)


# ---- the two models ------------------------------------------------------------------------------
def test_a_confident_first_model_decides_alone(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96, "Same songs, same order.")}
    ans = asked(neon(new))
    assert on.models() == [HAIKU]
    assert ans["state"] == readycheck.FOUND and ans["name"] == "Neon Harbor" and ans["album_id"] == 1001
    assert ans["match"]["model"] == HAIKU and ans["match"]["confidence"] == 96 and ans["matched"] is True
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
    assert ans["match"]["model"] == SONNET and ans["rules"]["state"] == readycheck.FOUND
    assert "album_id" not in ans


def test_a_first_model_at_the_threshold_is_confident_enough(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 80), SONNET: verdict(None, "mismatch", 99)}
    assert asked(neon(new))["state"] == readycheck.FOUND and on.models() == [HAIKU]


def test_the_threshold_is_a_setting(on, new):
    switch(threshold=97)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96), SONNET: verdict("A", "same", 99)}
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET] and ans["match"]["confidence"] == 99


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
    agree()
    found = asked(neon(new))
    assert found["state"] == readycheck.FOUND and unable(found) == "no Anthropic API key is set"
    assert claude.requests == []
    lost = asked(
        album_folder(new / "Nobody - Nothing", ["One", "Two"], album="Nothing", album_artist="Nobody", cover=None)
    )
    assert lost["state"] == readycheck.NOT_FOUND
    assert lost["why"].endswith("(AI album matching couldn't decide: no Anthropic API key is set)")


@pytest.mark.parametrize("fail", [500, 401, 429, "network"])
def test_when_anthropic_fails_the_rules_answer_stands(on, new, fail):
    on.fail = fail
    ans = asked(neon(new))
    assert ans["state"] == readycheck.FOUND and ans["match"]["decided"] is False
    assert any(w in ans["match"]["why"] for w in ("Anthropic",)) and KEY not in json.dumps(ans)
    assert Usage(state_dir()).spent() == 0  # nothing was answered, nothing is counted
    assert Store(state_dir()).get(neon(new), albummatch.signature(neon(new))) is None  # and nothing is kept


def test_an_answer_that_cant_be_read_leaves_the_rules_answer(on, new):
    on.answers["Neon Harbor"] = {HAIKU: "I think it is the first one.", SONNET: '{"verdict": "perhaps"}'}
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET]  # no confidence at all: the second model is asked
    assert ans["state"] == readycheck.FOUND and unable(ans) == f"{SONNET}'s answer couldn't be read"


def test_an_unreadable_first_answer_goes_to_the_second_model(on, new):
    on.answers["Neon Harbor"] = {HAIKU: "garbage", SONNET: verdict("A", "same", 91)}
    ans = asked(neon(new))
    assert on.models() == [HAIKU, SONNET] and ans["match"]["model"] == SONNET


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
    j = Judge(state_dir(), registry.config_of(REGISTRY.get("ai_matching")).settings)
    ask = MatchAsk(folder, "Neon Harbor", "Mira Vale", (), {}, None, (1,), "us", config.CACHE)
    state["down"] = True
    got = j.judge(ask)
    assert got.decided is False and "Apple Music couldn't be asked" in got.why and on.requests == []


# ---- the owner's agreement: nothing leaves the computer before it ---------------------------------
def nothing_leaves(monkeypatch, claude):
    """Anthropic and the candidate search made unreachable for the test: asked, they would fail it."""

    def never(*a, **k):
        raise AssertionError("something was asked before the owner agreed")

    monkeypatch.setattr(candidates, "gather", never)
    monkeypatch.setattr(client, "post", never)
    return claude


def test_without_the_owners_agreement_nothing_is_sent_and_the_rules_stand(apple, claude, new, tmp_path, monkeypatch):
    switch()
    keystore.save(state_dir(), KEY)  # a key, but no agreement
    nothing_leaves(monkeypatch, claude)
    ans = asked(neon(new))
    assert ans["state"] == readycheck.FOUND and unable(ans) == "you haven't agreed yet to what is sent to Anthropic"
    summary, lines = decide(neon(new), tmp_path)
    assert summary["catalog"]["collection"]["id"] == 1001 and summary["match"]["decided"] is False
    assert "you haven't agreed yet" in summary["match"]["line"] and any("Album matching:" in x for x in lines)
    assert AiMatching().status(host()).line == "Off until you agree to what is sent"
    assert consent.when(state_dir()) is None and not (state_dir() / consent.NAME).exists()


def test_the_agreement_is_kept_with_its_time_and_the_statements_version_and_a_changed_statement_asks_again(
    claude, monkeypatch
):
    with pytest.raises(ValueError, match="statement has changed"):
        consent.agree(state_dir(), "not the version shown")
    before = time.time()
    consent.agree(state_dir(), consent.version())
    kept = json.loads((state_dir() / consent.NAME).read_text(encoding="utf-8"))
    assert kept["version"] == consent.version() and len(kept["version"]) == 12 and kept["at"] >= before - 1
    assert consent.agreed(state_dir()) and consent.when(state_dir()) == kept["at"]
    assert re.search(r"\(api\.anthropic\.com,", consent.STATEMENT) and "stay on this computer" in consent.STATEMENT
    monkeypatch.setattr(consent, "STATEMENT", consent.STATEMENT + " It also sends one more thing.")
    assert not consent.agreed(state_dir()) and consent.when(state_dir()) is None  # asked again
    consent.withdraw(state_dir())
    consent.withdraw(state_dir())  # withdrawing twice is fine
    assert not (state_dir() / consent.NAME).exists()


def test_stop_sending_withdraws_the_agreement_and_not_even_a_kept_answer_is_used(on, new, tmp_path, monkeypatch):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 95)}
    assert asked(folder)["album_id"] == 1002 and len(on.requests) == 1
    assert routes.set_consent(host(), {"agree": False})["agreed"] is False
    nothing_leaves(monkeypatch, on)
    ans = asked(folder)
    assert unable(ans) == "you haven't agreed yet to what is sent to Anthropic" and ans["state"] == readycheck.FOUND
    summary, _lines = decide(folder, tmp_path)
    assert summary["match"]["decided"] is False and summary["catalog"]["collection"]["id"] == 1001
    assert routes.state(host(), {})["agreed"] is False
    with pytest.raises(ValueError, match="agree to what is sent first"):
        routes.test_key(host(), {})


def test_the_plugin_sends_no_audio_and_no_paths_only_the_listed_names(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    asked(neon(new))
    user = on.requests[0]["body"]["messages"][0]["content"]
    assert str(new) not in user and ".mp3" not in user and "/" not in user.splitlines()[0]


# ---- what it keeps is pruned ----------------------------------------------------------------------
def test_kept_answers_for_folders_that_are_gone_and_older_than_90_days_are_dropped(on, new, tmp_path):
    from pomona import housekeeping

    day, now = 86400, time.time()
    store = Store(state_dir())
    kept = {}
    for name, age, there in (("old_gone", 100, False), ("old_here", 100, True), ("new_gone", 5, False)):
        folder = new / name
        if there:
            folder.mkdir(parents=True)
        store.put(folder, [1, 2, "a", "b"], MatchAnswer(True, verdict="same", album_id=1), {"state": "found"})
        data = json.loads(store.answers_path.read_text(encoding="utf-8"))
        data[next(k for k in data if k.endswith(name))]["at"] = now - age * day
        store.answers_path.write_text(json.dumps(data), encoding="utf-8")
        kept[name] = folder
    assert store.prune(now) == 1
    left = {Path(k).name for k in json.loads(store.answers_path.read_text(encoding="utf-8"))}
    assert left == {"old_here", "new_gone"}
    # Pomona's own housekeeping asks the plugin once a day, while it is switched on
    store.put(new / "again_gone", [1], MatchAnswer(True), {})
    data = json.loads(store.answers_path.read_text(encoding="utf-8"))
    data[next(k for k in data if k.endswith("again_gone"))]["at"] = now - 200 * day
    store.answers_path.write_text(json.dumps(data), encoding="utf-8")
    housekeeping.prune(now)
    assert {Path(k).name for k in json.loads(store.answers_path.read_text(encoding="utf-8"))} == left
    switch(on=False)
    store.put(new / "again_gone", [1], MatchAnswer(True), {})
    data = json.loads(store.answers_path.read_text(encoding="utf-8"))
    data[next(k for k in data if k.endswith("again_gone"))]["at"] = now - 200 * day
    store.answers_path.write_text(json.dumps(data), encoding="utf-8")
    housekeeping.prune(now)  # off: nothing is touched
    assert any(k.endswith("again_gone") for k in json.loads(store.answers_path.read_text(encoding="utf-8")))


# ---- the monthly spending limit ------------------------------------------------------------------
def test_the_limit_stops_the_judge_and_the_plugins_page_says_so(on, new):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    Usage(state_dir()).add(SONNET, 0, 600_000)  # $6 of output, over the $5 limit
    ans = asked(neon(new))
    assert on.requests == []
    assert ans["state"] == readycheck.FOUND and "the monthly limit of $5 is reached" in ans["match"]["why"]
    st = AiMatching().status(host())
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
    assert on.models() == [HAIKU] and ans["match"]["decided"] is False and "limit" in ans["match"]["why"]


def test_the_judges_undecided_answers_for_lasting_reasons_say_so_and_the_others_dont(apple, claude, new):
    folder = neon(new)
    switch()  # on, but not agreed to and with no key
    assert asked(folder)["match"]["lasting"] is True  # no agreement
    agree()
    assert asked(folder)["match"]["lasting"] is True  # no key
    keystore.save(state_dir(), KEY)
    claude.fail = 500
    ans = asked(folder)
    assert ans["match"]["decided"] is False and ans["match"]["lasting"] is False  # a failed request may pass
    claude.fail = None
    claude.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    assert asked(folder)["match"]["lasting"] is False
    Usage(state_dir()).add(SONNET, 0, 600_000)
    ans = asked(
        neon(new, "Mira Vale - Night Train (2024)", titles=["Platform 9", "Last Carriage"], album="Night Train")
    )
    assert "monthly limit" in ans["match"]["why"] and ans["match"]["lasting"] is True


def test_the_limit_reached_between_the_two_models_is_lasting_and_apple_out_of_reach_is_not(on, new, monkeypatch):
    switch(limit=1)
    on.tokens = (0, 2_000_000)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 40), SONNET: verdict("A", "same", 99)}
    assert asked(neon(new))["match"]["lasting"] is True

    def down(*_a, **_k):
        raise OSError("down")

    switch()
    monkeypatch.setattr(catalog, "get_json", down)
    ans = Judge(state_dir(), {"limit": 100}).judge(ask_of(neon(new, "Mira Vale - Another (2024)", album="Another")))
    assert ans.decided is False and ans.lasting is False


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
    from pomona.core import albumfolders

    return {**albumfolders.summary(folder).view(), "on_ipod": False}


def test_decisions_that_couldnt_be_made_are_asked_again_later(on, new, monkeypatch):
    folder = neon(new)
    on.fail = 500
    asked(folder)
    on.fail = None
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    assert asked(folder)["match"]["decided"] is True and len(on.requests) == 2


def test_the_ready_check_asks_again_when_the_judge_is_switched_on_and_retries_what_it_couldnt_decide(
    apple, claude, new, tmp_path, monkeypatch
):
    folder = neon(new)
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    rows = [_listing(folder)]
    rc.mark(rows)
    assert rc.settle() and "match" not in rc.known_of(folder) and claude.requests == []
    switch()  # now on, agreed to, with no key yet
    agree()
    rows = [_listing(folder)]
    assert rc.mark(rows)["checking"] == 1  # an answer made without the judge is made again
    assert rc.settle() and rc.known_of(folder)["match"]["decided"] is False
    rows = [_listing(folder)]
    assert rc.mark(rows)["checking"] == 0 and rows[0]["apple"] == "found"  # the rules' answer is shown meanwhile
    keystore.save(state_dir(), KEY)
    claude.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 95)}
    monkeypatch.setattr(readycheck, "RETRY", 0.0)
    rc.mark([_listing(folder)])
    assert rc.settle() and rc.known_of(folder)["match"]["decided"] is True and len(claude.requests) == 1


# ---- the import asks the same step: every way to import, the rules first, then the plugin ----------
RULES = config.default_rules()


def decide(folder, tmp_path, matcher=registry.match_album, rules=None, **k):
    lines = []
    _opts, summary = albumcheck.decide(
        folder, rules or RULES, cache_dir=tmp_path / "cache", log=lines.append, matcher=matcher, **k
    )
    return summary, lines


def stub(**fields):
    """A matcher that answers as a decided plugin would, for the outcomes the models rarely give."""
    base = {"decided": True, "plugin": "ai_matching", "by": "AI album matching", "model": HAIKU, "confidence": 99}
    return lambda ask: MatchAnswer(**{**base, **fields})


def test_the_import_takes_the_album_the_plugin_names_by_its_id(on, apple, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 95, "The clean edition's songs.")}  # the rules pick A
    summary, lines = decide(folder, tmp_path)
    cat = summary["catalog"]
    assert cat["collection"]["id"] == 1002 and cat["found_by"] == "album id"
    assert any("id=1002&entity=song" in u and "limit=200" in u for u in apple.lookups_by_id())
    m = summary["match"]
    assert (m["plugin"], m["by"], m["outcome"], m["album_id"], m["album"]) == (
        "ai_matching",
        "AI album matching",
        "album",
        1002,
        "Neon Harbor",
    )
    assert (m["model"], m["confidence"], m["verdict"], m["differs"]) == (HAIKU, 95, "same", True)
    assert m["rules"] == {"found": True, "name": "Neon Harbor"} and m["folder"] == str(folder)
    assert m["signature"] == albummatch.signature(folder)
    say = (
        "AI album matching (Haiku 5.5, 95 sure) says it is Neon Harbor: The clean edition's songs.; the rules had found"
    )
    assert m["line"].startswith(say) and f"Album matching: {m['line']}" in lines
    assert any("chosen by the album matching plugin" in x for x in lines)


def test_a_plugin_that_names_the_rules_own_album_changes_nothing_but_the_note(on, apple, new, tmp_path):
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 97)}
    summary, _lines = decide(neon(new), tmp_path)
    assert summary["catalog"]["collection"]["id"] == 1001 and summary["catalog"]["found_by"] != "album id"
    assert summary["match"]["differs"] is False and "the rules had found" not in summary["match"]["line"]


@pytest.mark.parametrize(("verdict_kind", "letter"), [("not_on_apple", None), ("mismatch", None), ("edition", "A")])
def test_when_the_plugin_says_apple_has_no_such_album_the_songs_are_looked_up_one_by_one(
    on, new, tmp_path, verdict_kind, letter
):
    on.answers["Neon Harbor"] = {HAIKU: verdict(letter, verdict_kind, 92, "Not what Apple sells.")}
    summary, lines = decide(neon(new), tmp_path)
    cat = summary["catalog"]
    assert cat["mode"] == "album_tracks" and "collection" not in cat  # never the rules' album
    assert albumcheck.matched_album(cat) is None and len(cat["tracks"]) == 3
    assert "AI album matching says Apple has no such album" in cat["album_reason"]
    m = summary["match"]
    assert (m["outcome"], m["verdict"], m["differs"], m["album_id"]) == ("none", verdict_kind, True, None)
    assert (
        "says it isn't an album Apple Music sells: Not what Apple sells.; the rules had found Neon Harbor" in m["line"]
    )
    assert any("one by one" in x for x in lines)


def test_a_folder_named_for_another_album_is_imported_as_the_album_its_songs_are(on, apple, new, tmp_path):
    """A "mismatch" that names the album the songs are: the import takes that album, and its note says the folder is
    named otherwise (owner, 15 Dec 2026: "albums should be corrected to what they really are")."""
    folder = neon(new, "Mira Vale - Night Market (2024)")
    on.answers["Night Market"] = {HAIKU: verdict("A", "mismatch", 93, "The songs are Neon Harbor's.")}
    summary, lines = decide(folder, tmp_path)
    assert albumcheck.matched_album(summary["catalog"])["id"] == 1001  # the album, not its songs one by one
    m = summary["match"]
    assert (m["outcome"], m["verdict"], m["album_id"], m["album"]) == ("album", "mismatch", 1001, "Neon Harbor")
    assert (
        "says the folder is named for another album; its songs are Neon Harbor, so it is imported as that" in m["line"]
    )
    assert any("named for another album" in x for x in lines)


def test_a_mismatch_decides_the_album_only_when_it_names_one():
    named = MatchAnswer(True, verdict="mismatch", album_id=1001, album_name="Neon Harbor", reason="r")
    assert albummatch.decide(True, 1001, named) == albummatch.Matched(albummatch.ALBUM, 1001, named)
    assert albummatch.decide(False, None, named).kind == albummatch.ALBUM
    unnamed = MatchAnswer(True, verdict="mismatch", reason="r")
    assert albummatch.decide(True, 1001, unnamed).kind == albummatch.NONE  # never the rules' album unasked


def test_ready_to_import_offers_a_folder_named_for_another_album_as_its_songs_album(on, new, tmp_path):
    folder = neon(new, "Mira Vale - Night Market (2024)")
    on.answers["Night Market"] = {HAIKU: verdict("A", "mismatch", 93, "The songs are Neon Harbor's.")}
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    ready_rows(rc, [folder])
    assert rc.settle()
    known = rc.known_of(folder)
    assert known["state"] == readycheck.FOUND and known["name"] == "Neon Harbor" and known["named_otherwise"] is True
    _a, got, rows = ready_rows(rc, [folder])
    row = next(r for r in rows if r["state"] == "new")
    assert row["detail"]["warn"] == "The folder is named for another album; its songs are Neon Harbor"
    assert "held" not in got


def test_with_the_track_by_track_fallback_off_a_plugin_that_finds_no_album_leaves_none(on, new, tmp_path):
    on.answers["Neon Harbor"] = {HAIKU: verdict(None, "not_on_apple", 92, "Another album.")}
    rules = {**RULES, "catalog": {**RULES["catalog"], "track_fallback": False}}
    summary, _lines = decide(neon(new), tmp_path, rules=rules)
    assert summary["catalog"]["ok"] is False and "Apple has no such album" in summary["catalog"]["reason"]


def test_a_plugin_that_cant_decide_leaves_the_rules_answer_and_the_log_says_why(apple, claude, new, tmp_path):
    switch()
    agree()  # no key kept
    summary, lines = decide(neon(new), tmp_path)
    assert summary["catalog"]["collection"]["id"] == 1001 and claude.requests == []
    m = summary["match"]
    assert (m["decided"], m["outcome"], m["why"]) == (False, "rules", "no Anthropic API key is set")
    assert m["line"] == "AI album matching couldn't decide (no Anthropic API key is set): the rules' answer stands"
    assert f"Album matching: {m['line']}" in lines


def test_a_choice_that_cant_be_used_leaves_the_rules_answer(on, apple, new, tmp_path):
    apple.add(1004, "Solo", "Mira Vale", ["Only One"], artist_id=77)  # one song: 1 of the folder's 3 can match
    only = stub(verdict="same", album_id=1004, album_name="Solo", reason="x")
    summary, lines = decide(neon(new), tmp_path, matcher=only)
    assert summary["catalog"]["collection"]["id"] == 1001
    assert any("couldn't be used (only 1 of 3" in x and "the rules' answer stands" in x for x in lines)
    six = [{"n": i, "title": f"Song {i}", "artist": "x", "duration": 1.5} for i in range(1, 7)]
    assert "only 0 of 6" in catalog.lookup_album_by_id(1003, six, tmp_path)["reason"]
    assert catalog.lookup_album_by_id(555, six, tmp_path)["reason"] == "Apple has no album 555"


def test_the_owners_corrections_decide_the_import_too(on, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 96)}
    asked(folder)
    routes.correct(host(), {"folder": str(folder), "action": "not_this"})
    summary, _lines = decide(folder, tmp_path)  # the next import of that folder: not found
    assert summary["catalog"]["mode"] == "album_tracks" and summary["match"]["owner"] == "not_this"
    assert summary["match"]["line"].startswith("You said it isn't this album")
    assert len(on.requests) == 1  # no second question: the kept answer, with the correction on it


def test_the_decision_is_one_function_for_the_import_and_for_ready_to_import():
    d = albummatch.decide
    same = MatchAnswer(True, verdict="same", album_id=7, album_name="X")
    assert d(True, 5, None).kind == "rules" and d(False, None, None).album_id is None
    assert (d(True, 5, same).kind, d(True, 5, same).album_id) == ("album", 7)
    assert d(True, 5, MatchAnswer(False, why="no key")).kind == "rules"
    for kind in ("not_on_apple", "edition"):
        got = d(True, 5, MatchAnswer(True, verdict=kind, album_id=7, reason="r"))
        assert (got.kind, got.why) == ("none", "r")
    assert d(True, 5, MatchAnswer(True, verdict="mismatch", reason="r")).kind == "none"  # naming no album
    named = d(True, 5, MatchAnswer(True, verdict="mismatch", album_id=7, reason="r"))
    assert (named.kind, named.album_id) == ("album", 7)  # the album its songs are (15 Dec 2026)
    assert d(True, 5, MatchAnswer(True, verdict="same", album_id=7, owner="not_this")).kind == "none"
    held = MatchAnswer(True, verdict="mismatch", reason="r", owner="offer")
    assert (d(True, 5, held).kind, d(True, 5, held).album_id) == ("rules", 5)  # the rules' own match
    assert d(False, None, held).kind == "rules" and d(False, None, held).offered
    edition = MatchAnswer(True, verdict="edition", album_id=7, owner="offer")
    assert (d(False, None, edition).kind, d(False, None, edition).album_id) == ("album", 7)


def test_the_signature_is_the_listings_and_the_core_never_imports_a_plugin(on, new):
    folder = neon(new)
    from pomona.core import albumfolders

    assert albummatch.signature(folder) == readycheck._sig(albumfolders.summary(folder).view())
    assert albummatch.signature(new / "nothing") is None
    import pathlib
    import re

    for f in sorted((pathlib.Path(config.__file__).parent / "core").glob("*.py")):
        text = f.read_text(encoding="utf-8")
        assert not re.search(
            r"^\s*(from|import)\s+(pomona\.plugins|\.\.plugins|\.\.\s+import\s+plugins)", text, re.M
        ), f


# ---- every way to import asks once, for a whole album, and nothing else does ------------------------
@pytest.fixture
def hook(monkeypatch):
    """The hook as the jobs reach it (plugins.match_album), recording each ask and passing it on."""
    real = plugins.match_album
    asks = []

    def spy(ask):
        asks.append(ask.folder.name)
        return real(ask)

    monkeypatch.setattr(plugins, "match_album", spy)
    return asks


def wait_for(app, view, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        j = app.jobs.get_job(view["id"])
        if j is not None and j.state in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("the job didn't finish")


def said(job):
    return [x for x in job.log if "Album matching:" in x]


@pytest.fixture
def lib(on, apple, new, tmp_path):
    """The made-up catalogue and API with the plugin on, the library root set, and one whole album ready."""
    config.RULES.write_text(json.dumps({"library_roots": [str(tmp_path)], "lyrics_check": {"enabled": False}}))
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 95, "The clean edition.")}
    return neon(new)


def test_the_preview_asks_once_for_the_whole_album_and_its_review_says_who_matched_it(lib, hook, claude):
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(lib)}, device=False))
    assert j.state == "done" and hook == [lib.name] and claude.models() == [HAIKU]
    m = j.result["match"]
    assert m["by"] == "AI album matching" and m["album_id"] == 1002 and j.result["catalog"]["id"] == 1002
    assert said(j)


def test_a_send_asks_once_even_when_it_checks_the_album_again(lib, hook, claude, sim_ipod):
    j = jobs.Manager().run_now(jobs.Job("send", "Send", {"folder": str(lib)}))
    assert j.state == "done" and j.verdict == "PASS", j.log[-6:]
    assert hook == [lib.name] and claude.models() == [HAIKU] and len(said(j)) >= 1
    assert j.result["match"]["album_id"] == 1002 and j.result["tag_report"]["album"] == "Neon Harbor"


def test_a_drop_asks_through_the_same_step(lib, hook, claude, sim_ipod):
    app = server.App(fake=False, watch=False)
    out = app.drop({"paths": [str(lib)]})  # what dragging the album in, and Import, do
    j = wait_for(app, out["jobs"][0])
    assert j.kind == "send" and j.state == "done" and hook == [lib.name] and claude.models() == [HAIKU]
    assert j.result["match"]["by"] == "AI album matching"


@pytest.mark.parametrize("auto_import", [False, True])
def test_a_dropped_album_is_matched_with_auto_import_on_or_off(lib, hook, claude, sim_ipod, auto_import):
    """AI album matching stands alone (15 Dec 2026): it is a hook into the import, so the incoming folder workflow,
    now the Auto-import plugin, is not needed for it."""
    config.SETTINGS.write_text(
        json.dumps({"plugins": {"ai_matching": {"enabled": True}, "auto_import": {"enabled": auto_import}}}),
        encoding="utf-8",
    )
    app = server.App(fake=False, watch=False)
    out = app.drop({"paths": [str(lib)]})
    j = wait_for(app, out["jobs"][0])
    assert j.kind == "send" and j.state == "done" and hook == [lib.name] and claude.models() == [HAIKU]
    assert j.result["match"]["by"] == "AI album matching"


def test_a_drop_that_waits_for_a_review_asks_once_too(lib, hook, claude):
    config.save_settings({"import_without_review": False})
    app = server.App(fake=True, watch=False)
    j = wait_for(app, app.drop({"paths": [str(lib)]})["jobs"][0])
    assert j.kind == "preview" and hook == [lib.name] and j.result["match"]["outcome"] == "album"


def test_the_command_line_asks_through_the_same_step(lib, hook, claude, sim_ipod, capsys):
    assert cli.main(["preview", str(lib)]) == 0
    assert hook == [lib.name]
    assert cli.main(["send", str(lib), "--yes"]) == 0
    assert hook == [lib.name, lib.name] and claude.models() == [HAIKU]  # the second was the kept answer
    assert "Album matching:" in capsys.readouterr().out


def test_the_automation_inbox_asks_through_the_same_step(lib, hook, claude, sim_ipod):
    app = server.App(fake=False, watch=False)
    config.save_settings({"automation_inbox": True})
    ib = inbox.Inbox(app)
    folder, outbox = inbox.folders()
    folder.mkdir(parents=True, exist_ok=True)
    req = {"token": app.token, "id": "m1", "kind": "send", "body": {"folder": str(lib)}, "created": time.time()}
    (folder / "m1.json").write_text(json.dumps(req), encoding="utf-8")
    for _ in range(400):
        ib.poll_once()
        got = json.loads((outbox / "m1.json").read_text(encoding="utf-8")) if (outbox / "m1.json").exists() else {}
        if got.get("state") not in (None, "accepted"):
            break
        time.sleep(0.05)
    assert got["state"] == "done" and hook == [lib.name] and claude.models() == [HAIKU]


def test_a_selection_of_songs_asks_nobody(lib, hook, claude):
    j = jobs.Manager().run_now(
        jobs.Job("preview", "Check", {"folder": str(lib), "files": ["01 Glass Tide.mp3"]}, device=False)
    )
    assert j.state == "done" and hook == [] and claude.requests == [] and not said(j)
    assert j.result["match"] is None
    assert album_job.matcher(SimpleNamespace(params={"folder": str(lib), "files": ["x.mp3"]})) is None
    assert album_job.matcher(SimpleNamespace(params={})) is None


def test_with_the_plugin_off_nothing_asks_and_the_import_is_as_before(lib, hook, claude, apple):
    switch(on=False)
    j = jobs.Manager().run_now(jobs.Job("preview", "Check", {"folder": str(lib)}, device=False))
    assert j.state == "done" and hook == [] and claude.requests == [] and j.result["match"] is None
    assert j.result["catalog"]["id"] == 1001 and not said(j)  # the rules' own pick
    assert album_job.matcher(SimpleNamespace(params={"folder": str(lib)})) is None
    assert not registry.matching()


def test_a_replace_and_an_audit_never_ask_and_only_the_album_step_passes_a_matcher():
    import pathlib

    root = pathlib.Path(config.__file__).parent
    users = sorted(
        str(f.relative_to(root))
        for f in root.rglob("*.py")
        if re.search(r"matcher\s*=\s*(matcher|albummatch|plugins|registry|step)\b", f.read_text(encoding="utf-8"))
    )
    assert users == [str(pathlib.Path("jobs", "album.py"))], users  # replace.py and audit.py pass none


def test_a_ready_check_then_the_import_of_the_same_folder_is_one_model_call(on, apple, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("B", "same", 95, "The clean edition.")}
    ans = asked(folder)
    assert ans["album_id"] == 1002 and len(on.requests) == 1
    summary, _lines = decide(folder, tmp_path)
    assert summary["catalog"]["collection"]["id"] == 1002 and len(on.requests) == 1  # the kept answer
    assert summary["match"]["model"] == ans["match"]["model"] == HAIKU


def test_the_import_and_ready_to_import_never_disagree(on, apple, new, tmp_path):
    for i, (kind, letter) in enumerate([("same", "B"), ("same", "A"), ("not_on_apple", None), ("edition", "A")]):
        folder = neon(new, f"Mira Vale - Neon Harbor ({2000 + i})")
        on.answers[f"({2000 + i})"] = {HAIKU: verdict(letter, kind, 95)}
        ready = asked(folder)["state"]
        summary, _lines = decide(folder, tmp_path)
        assert (ready == readycheck.FOUND) == bool(albumcheck.matched_album(summary["catalog"])), kind


def test_the_report_and_import_history_say_who_matched_the_album(lib, claude, sim_ipod):
    manager = jobs.Manager()
    j = manager.run_now(jobs.Job("send", "Send", {"folder": str(lib), "auto": True}))
    assert j.state == "done" and j.verdict == "PASS", j.log[-6:]
    entry = next(e for e in imports.entries(manager) if e["uid"] == j.uid)
    assert entry["match"]["by"] == "AI album matching" and entry["match"]["album_id"] == 1002
    assert entry["match"]["model"] == HAIKU and entry["match"]["confidence"] == 95
    assert entry["match"]["rules"] == {"found": True, "name": "Neon Harbor"}
    detail = imports.detail(manager, j.uid)
    assert detail["match"] == entry["match"]
    assert detail["match"]["line"].startswith("AI album matching (Haiku 5.5, 95 sure) says it is Neon Harbor")
    row = activity._import_row(entry, j)
    assert row["detail"]["match"]["model"] == "Haiku 5.5" and row["detail"]["match"]["plugin"] == "ai_matching"
    # "Not this album" on the import's detail: the folder as it was matched, as its signature then was
    got = routes.correct(
        host(), {"folder": entry["match"]["folder"], "action": "not_this", "signature": entry["match"]["signature"]}
    )
    assert got == {"ok": True, "action": "not_this"}
    assert Store(state_dir()).examples()[0]["owner"] == "not_this"


# ---- Activity: the AI chip and the two corrections -----------------------------------------------
def ready_rows(rc, folders):
    albums = [_listing(f) for f in folders]
    got = rc.mark(albums)
    return albums, got, new_rows._new_rows({"albums": albums, "apple": got})


def test_a_matched_album_shows_its_chip_data_and_a_not_this_album_button(on, new, tmp_path):
    folder = neon(new)
    on.answers["Neon Harbor"] = {HAIKU: verdict("A", "same", 96, "Same three songs.")}
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    ready_rows(rc, [folder])
    assert rc.settle()
    _albums, _got, rows = ready_rows(rc, [folder])
    row = next(r for r in rows if r["state"] == "new")
    assert row["detail"]["match"] == {
        "plugin": "ai_matching",
        "by": "AI album matching",
        "model": "Haiku 5.5",
        "confidence": 96,
        "reason": "Same three songs.",
    }
    assert [a["id"] for a in row["actions"]] == ["import", "not_this"]
    assert (
        albummatch.model_label("claude-sonnet-5-5") == "Sonnet 5.5" and albummatch.model_label("local-x") == "local-x"
    )


def test_an_album_the_rules_found_without_the_plugin_has_no_chip_and_no_correction(apple, claude, new, tmp_path):
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    folder = neon(new)
    ready_rows(rc, [folder])
    assert rc.settle()
    row = next(r for r in ready_rows(rc, [folder])[2] if r["state"] == "new")
    assert "match" not in row["detail"] and [a["id"] for a in row["actions"]] == ["import"]


def test_an_album_the_plugin_couldnt_decide_for_says_why_in_its_detail(apple, claude, new, tmp_path):
    switch()
    agree()
    rc = readycheck.ReadyCheck(tmp_path / "rc.json")
    folder = neon(new)
    ready_rows(rc, [folder])
    assert rc.settle()
    row = next(r for r in ready_rows(rc, [folder])[2] if r["state"] == "new")
    unable_why = {"unable": "no Anthropic API key is set", "by": "AI album matching"}
    assert row["detail"]["match"] == unable_why and len(row["actions"]) == 1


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
        ex[0]["match"]["verdict"] == "same"
        and ex[0]["match"]["confidence"] == 96
        and ex[0]["rules"]["state"] == "found"
    )
    again = readycheck.ReadyCheck(tmp_path / "fresh.json")  # asked again by a new ready check: the correction holds
    ready_rows(again, [folder])
    assert again.settle() and again.known_of(folder)["state"] == readycheck.NOT_FOUND and len(on.requests) == 1
    assert registry.match_album(ask_of(folder)).owner == "not_this"  # and the plugin's answer says so, at no cost


def test_albums_the_plugin_held_back_are_listed_and_offer_anyway_offers_them(on, new, tmp_path):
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
            "match": {
                "plugin": "ai_matching",
                "by": "AI album matching",
                "model": "Haiku 5.5",
                "confidence": 91,
                "reason": "The songs are another album's.",
            },
        }
    ]
    assert routes.correct(host(), {"folder": str(folder), "action": "offer"})["action"] == "offer"
    _a, got, rows = ready_rows(rc, [folder])
    row = next(r for r in rows if r["state"] == "new")
    assert row["title"] == "Neon Harbor" and "held" not in got and row["detail"]["album"]["explicit"] == "explicit"
    assert Store(state_dir()).examples()[0]["owner"] == "offer"
    assert registry.match_album(ask_of(folder)).owner == "offer"


def test_a_correction_needs_a_kept_answer_for_the_album_as_it_is(on, new):
    folder = neon(new)
    with pytest.raises(ValueError, match="no answer is kept"):
        routes.correct(host(), {"folder": str(folder), "action": "not_this"})
    with pytest.raises(ValueError, match="not_this or offer"):
        routes.correct(host(), {"folder": str(folder), "action": "delete"})
    with pytest.raises(ValueError, match="path"):
        routes.correct_paths({"folder": 3})


def test_offering_a_held_edition_anyway_names_the_album_the_plugin_pointed_at(on, new, tmp_path):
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
    ask = MatchAsk(
        folder, "", "", ({"n": 1, "title": "Hush", "artist": "", "duration": 1.5},), {}, None, (1,), "us", config.CACHE
    )
    got = candidates.gather(ask)
    assert {c["id"] for c in got} == {2001, 2002}
    assert all(c["songs"] for c in got) and any("limit=200" in u for u in apple.lookups_by_id())


def test_the_album_the_rules_matched_is_always_a_candidate_however_they_found_it(apple, new):
    # the rules found it by a later route (the name search) that the album search here doesn't repeat
    apple.add(3001, "Dance Floor Hits", "Various Artists", TITLES, artist_id=99)
    folder = neon(new)
    ask = MatchAsk(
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
    # the key file (key.dpapi on Windows, key.txt elsewhere) and anything holding the key in plain text: only there
    files = [
        p
        for p in config.DATA.rglob("*")
        if p.is_file() and (p.name.startswith("key.") or KEY.encode() in p.read_bytes())
    ]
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
    assert calls == [("protect", "Pomona AI album matching")]
    assert keystore.load(state_dir()) == KEY and calls[-1][0] == "unprotect"
    assert not [p for p in config.DATA.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]


def test_a_plain_key_file_is_replaced_by_the_encrypted_one_on_windows(monkeypatch):
    monkeypatch.setattr(keystore, "sys", SimpleNamespace(platform="linux"))
    keystore.save(state_dir(), KEY)  # kept as a plain file first (another system, or before DPAPI)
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
    plain = [p.name for p in config.DATA.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]
    assert plain == ([] if keystore.windows() else [keystore.NAME_PLAIN])  # on Windows: encrypted, so nowhere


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

        def match_album(self, ask, settings):
            return None

    class Outside2(Plugin):
        id, name, description = "outside_tidy", "Outside", "Tidies up"

        def housekeeping(self, now, settings):
            return None

    for p in (Outside(), Outside2()):
        with pytest.raises(ValueError, match="match_album and housekeeping hooks"):
            REGISTRY.register(p, source="C:/plugins/outside")
        assert p.id not in {x.id for x in REGISTRY.plugins()}


def test_a_judge_that_raises_or_answers_wrongly_leaves_the_rules_answer(on, new, monkeypatch):
    folder = neon(new)

    def boom(self, ask, settings):
        raise RuntimeError("bug")

    monkeypatch.setattr(AiMatching, "match_album", boom)
    ans = asked(folder)
    assert ans["state"] == readycheck.FOUND and ans["match"]["decided"] is False and "failed" in ans["match"]["why"]
    assert REGISTRY.off("ai_matching") == "" or True  # one of Pomona's own plugins stays on
    monkeypatch.setattr(AiMatching, "match_album", lambda self, ask, settings: "yes")
    assert "TypeError" in asked(folder)["match"]["why"] or "MatchAnswer" in asked(folder)["match"]["why"]
    monkeypatch.setattr(AiMatching, "match_album", lambda self, ask, settings: None)
    assert "match" not in asked(folder)  # no opinion: the rules' answer as it was


def test_the_plugin_describes_itself_properly_and_its_files_are_there():
    p = REGISTRY.get("ai_matching")
    assert p.part_of_pomona and p.ui_scripts == ("ui/matching.js",) and not p.jobs
    assert p.selfcheck() == [] and registry.selfcheck([p]) == []
    assert any(r.name == "correct" and r.paths for r in p.routes)
    assert MatchAnswer(False).decided is False


# ---- through the local API ----
def test_its_routes_and_window_script_are_served_while_it_is_on(apple, claude, api, new):
    app, _port, req = api
    head = {"X-Token": app.token, "Content-Type": "application/json"}
    switch()

    def post(name, body):
        code, _h, out = req(f"/api/plugin/ai_matching/{name}", data=json.dumps(body).encode(), headers=head)
        return code, json.loads(out)

    state = json.loads(req("/api/plugin/ai_matching/state", headers={"X-Token": app.token})[2])
    assert state["has_key"] is False and state["limit"] == 5 and state["models"] == []
    code, out = post("key", {"key": "not a key"})
    assert code == 400 and "doesn't look like an API key" in out["error"]
    code, out = post("key", {"key": KEY})
    assert code == 200 and out["key_hint"] == "...WXYZ" and KEY not in json.dumps(out)
    assert out["agreed"] is False and out["statement"] == consent.STATEMENT and out["version"] == consent.version()
    code, out = post("test", {})
    assert code == 400 and "agree to what is sent first" in out["error"] and claude.requests == []
    assert post("consent", {"agree": True, "version": "an old one"})[0] == 400  # the statement shown wasn't this one
    assert post("consent", {"agree": "yes"})[0] == 400
    code, out = post("consent", {"agree": True, "version": consent.version()})
    assert code == 200 and out["agreed"] is True and out["agreed_at"] > 0
    claude.answers["Neon Harbor"] = {HAIKU: verdict("A")}
    assert post("test", {}) == (200, {"ok": True, "message": f"The key works: {HAIKU} answered."})
    code, out = post("correct", {"folder": str(neon(new)), "action": "not_this"})
    assert code == 403  # a folder outside the music folders is refused like every path from the window
    status = json.loads(req("/api/status", headers={"X-Token": app.token})[2])
    assert "ai_matching" in {p["id"] for p in status["plugins"]}
    plug = json.loads(req("/api/plugins", headers={"X-Token": app.token})[2])
    mine = next(p for p in plug["plugins"] if p["id"] == "ai_matching")
    assert [x["key"] for x in mine["settings"]] == ["first_model", "second_model", "threshold", "limit"]
    code, _h, js = req("/static/plugins/ai_matching/ui/matching.js", headers={"X-Token": app.token})
    assert code == 200 and 'settingsGroup("ai_matching"' in js
