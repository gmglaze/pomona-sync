"""Songs in another language than English (28 Dec 2026, explicit_content/languages.py): the words, telling a text's
language, the policy for a song, and the scan in the song's language with the test worker.
Every line here is made up."""

import importlib.util
import json
import types
from pathlib import Path

import pytest

from helpers_explicit import POL, SALT, full_pass, install_fake_worker, sing, word
from helpers_scanservice import requests_seen, start
from pomona import config
from pomona.plugins.explicit_content import evidence, languages, lyricscheck, unchecked
from pomona.plugins.explicit_content.explicit import (
    albumchecks,
    pipeline,
    policy,
    progress,
    record,
    reference,
    service,
    worker,
)
from test_explicit_pipeline import DUR, ctx_for, original, requests

ROOT = Path(__file__).resolve().parent.parent
FR = policy.load({}).for_language("fr")

# Invented lines, a few in each language
FRENCH = [
    "je suis dans la rue avec mes amis et nous chantons",
    "tu ne sais pas ce que je veux pour le matin",
    "elle est partie sur un bateau qui ne revient pas",
]
ENGLISH = [
    "i was walking down the road and you were there",
    "we don't know what they want but it is all right",
    "you're the one that i have been waiting for",
]
SPANISH = [
    "yo quiero que tú estés aquí con los niños",
    "no me gusta cuando la noche es muy larga",
    "pero todo está como el día en que te vi",
]
ITALIAN = [
    "io non so perché tu sei così lontano da me",
    "il sole della sera è più bello quando sono con te",
    "questo mio cuore che non si ferma nella notte",
]
PORTUGUESE = [
    "eu não sei porque você está tão longe de mim",
    "o dia que a gente viu o mar com meu pai",
    "também quero tudo mas não tem nada aqui pra nós",
]
GERMAN = [
    "ich weiß nicht warum du so weit von mir bist",
    "die Nacht ist lang und der Weg ist auch nicht kurz",
    "wir sind noch immer hier wenn das Licht kommt",
]
INVENTED = {"fr": FRENCH, "en": ENGLISH, "es": SPANISH, "it": ITALIAN, "pt": PORTUGUESE, "de": GERMAN}
# A French song with one strong word (p-u-t-a-i-n), and the same lines with none
FR_LINES = [*FRENCH, "le soleil est parti putain de nuit"]
NAME = "03. Nova Bright - Glass Heart EXPLICIT.mp3"


def _text(lines):
    return "\n".join(lines)


# ---- the words -----------------------------------------------------------------------------------------------------

MATCH = {
    "fr-s1": ["putain", "Putains", "ptn"],
    "fr-s2": ["pute", "putes", "tepu", "tepus"],
    "fr-s3": ["fdp"],
    "fr-s4": ["salope", "salopes", "salopard", "salopards", "salaud", "salauds"],
    "fr-s5": ["connard", "connards", "connasse", "connasses"],
    "fr-s6": [
        "encule",
        "enculé",
        "enculée",
        "enculés",
        "enculées",
        "enculer",
        "d'enculé",
        "qu\u2019enculé",
        "l'enculé",
    ],
    "fr-s7": ["nique", "niquer", "niqué", "niquée", "niqués", "niquent", "niquez", "nik", "ntm"],
    "fr-s8": ["bite", "bites", "teub", "teubs", "zgeg", "zgegs"],
    "fr-s9": ["couille", "couilles"],
    "fr-s10": ["bâtard", "bâtarde", "bâtards", "bâtardes", "batard"],
    "fr-s11": ["chatte", "chattes", "teuch"],
    "fr-s12": ["pédé", "pédés", "pd", "tapette", "tapettes"],
    "fr-s13": ["pétasse", "pétasses", "tass", "tassepé", "tassepés", "tchoin", "tchoins", "kehba", "kahbas"],
    "fr-s14": ["merde", "merdes", "emmerde", "emmerdés", "emmerdeur"],
    "n-word": ["négro", "négros", "negro", "nègre", "nègres", "négresse", "négresses"],
    "fr-k1": ["con", "cons", "conne", "connes", "conneries"],
    "fr-k2": ["foutre"],
    "fr-k3": ["chier", "chiant", "chiante", "chiants"],
    "fr-k4": ["cul", "culs"],
    "fr-k5": ["branle", "branler", "branleur"],
    "fr-k6": ["bordel"],
    "fr-k7": ["baise", "baisent", "baiser"],
}
NOT_FRENCH = [
    *("niece", "nièce", "nice", "unique", "piquenique", "conte", "compte", "Nick", "niquel", "salopette", "culte"),
    *("chien", "baisser", "passe", "tasse", "pédale", "Putin", "concert", "bitume", "ébranler", "chat", "foutaise"),
]


@pytest.mark.parametrize("label, word_", [(k, w) for k, ws in MATCH.items() for w in ws])
def test_french_words_are_matched_in_their_forms(label, word_):
    cls = "mild_keep" if label.startswith("fr-k") else "strong"
    assert FR.classify(word_) == (label, cls)
    assert lyricscheck.scan(_text([*FRENCH, f"et le {word_} dans la nuit"]))["labels"] == [label]


@pytest.mark.parametrize("word_", NOT_FRENCH)
def test_words_that_look_like_them_are_not_matched(word_):
    assert FR.classify(word_) is None
    assert lyricscheck.scan(_text([*FRENCH, f"et le {word_} dans la nuit"]))["labels"] == []


def test_a_picnic_is_not_the_verb_though_it_is_split_at_its_hyphen():
    line = "un pique-nique avec des Pique-Niques dans le jardin"
    assert lyricscheck.scan(_text([*FRENCH, line]))["labels"] == []
    assert reference.from_lines([line], FR, SALT).lyrics["entries"] == []


@pytest.mark.parametrize("code", ["en", "es", "it"])
def test_french_words_say_nothing_in_another_languages_song(code):
    text = _text([*INVENTED[code], "con bite cul pd tass chatte baise nique"])
    got = lyricscheck.scan(text)
    assert got["lang"] == code and got["strong"] == 0 and got["mild"] == 0 and got["labels"] == []
    assert POL.for_language(code).classify("bite") is None and POL.classify("con") is None


def test_a_french_song_is_counted_for_english_words_too():
    got = lyricscheck.scan(_text([*FR_LINES, "what the fuck my con"]))
    assert got == {"strong": 2, "mild": 1, "labels": ["f-word", "fr-k1", "fr-s1"], "lang": "fr"}


def test_labels_are_masks_that_spell_nothing_and_french_has_classes():
    for label, cls, _ in languages.get("fr").words:
        assert policy._LABEL.fullmatch(label)
        assert label == "n-word" or label.startswith("fr-s" if cls == "strong" else "fr-k")
    assert languages.is_label("fr-s1") and not languages.is_label("n-word") and not languages.is_label("f-word")


# ---- telling the language ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("code", sorted(INVENTED))
def test_language_of_each_language(code):
    assert languages.language_of(_text(INVENTED[code])) == code


def test_language_of_mixed_and_unsure_texts():
    assert languages.language_of(_text([*FRENCH, *FRENCH, ENGLISH[0], ENGLISH[1]])) == "fr"  # a rap with English lines
    assert languages.language_of(_text([*ENGLISH, *ENGLISH, FRENCH[0]])) == "en"  # an English song, a French line
    assert languages.language_of("je suis la") is None  # too short
    assert languages.language_of("alba brio cello dune ember fable gleam harbor isle jade kite lumen mosaic") is None
    assert languages.language_of("씨발 그리고 존나 " * 10) is None and languages.language_of("") is None
    assert (
        languages.language_of("j\u2019ai vu l\u2019ami d\u2019un ami qu\u2019il est parti dans la nuit avec toi")
        == "fr"
    )


def test_names_of_languages():
    assert [languages.name_of(c) for c in ("fr", "es", "ko", "xx")] == ["French", "Spanish", "Korean", "xx"]
    assert languages.without_words("es") and languages.without_words("de")
    assert not any(languages.without_words(c) for c in ("fr", "en", "ko", None))
    assert [x.code for x in languages.LANGUAGES if x.scan] == ["en", "fr"]


# ---- the lyrics screen's cache -------------------------------------------------------------------------------------


def test_an_entry_of_the_version_before_is_looked_up_again(tmp_path):
    assert lyricscheck.RESULT_VERSION == 3
    f = lyricscheck._entry("A", "Song", 100, tmp_path)
    old = {"found": True, "instrumental": False, "strong": 0, "mild": 0, "labels": [], "match": None, "v": 2}
    f.write_text(json.dumps(old), encoding="utf-8")
    assert lyricscheck.cached("A", "Song", 100, tmp_path) is None
    f.write_text(json.dumps({**old, "v": 3, "lang": "es"}), encoding="utf-8")
    got = lyricscheck.cached("A", "Song", 100, tmp_path)
    assert got["lang"] == "es" and lyricscheck.unknown_words(got)
    assert evidence.lyrics_state(got) == "other_language"
    assert evidence.lyrics_state({**got, "strong": 1}) == "strong"  # an English strong word is still one
    assert evidence.lyrics_state({**got, "lang": "fr"}) == "clean"
    assert evidence.language(None, "es") == {"language": "Spanish"} and evidence.language("en") == {}


# ---- the policy and the lyric map ----------------------------------------------------------------------------------


def test_the_policy_of_a_song_adds_its_language_after_english():
    assert POL.for_language("en") is POL and POL.for_language("xx") is POL
    assert POL.language == "en" and FR.language == "fr" and FR.elision
    assert [r.label for r in FR.words][: len(POL.words)] == [r.label for r in POL.words]
    assert {"je", "the"} <= FR.stopwords and FR.stop_keys(SALT) > POL.stop_keys(SALT)
    es = POL.for_language("es")
    assert es.language == "en" and [r.label for r in es.words] == [r.label for r in POL.words]  # not scanned yet
    assert policy._PATTERN.fullmatch("bâtard*|batard*")


def test_the_users_own_words_and_classes_win():
    pol = policy.load(
        {
            "explicit_pipeline": {
                "words": {"fr-k4": "zzé*", "fr-s1": "Not A Pattern", "my-word": "putain"},
                "classes": {"mild_clean": ["fr-s14", "n-word"], "mild_keep": ["my-word", "dm-word"]},
            }
        }
    )
    assert [p for p in pol.problems if "fr-s1" in p]
    fr = pol.for_language("fr")
    assert fr.classify("putain") == ("my-word", "mild_keep")  # the user's word is tried first
    assert fr.classify("merde") == ("fr-s14", "mild_clean")
    assert fr.classify("négro") == ("n-word", "mild_clean")  # in the class the user put it
    assert fr.classify("zzéro") == ("fr-k4", "mild_keep") and fr.classify("cul") is None
    assert pol.classify("zzéro") is None and pol.classify("merde") is None  # never for an English song


def test_reference_tokens_align_with_the_workers_words_for_elisions():
    ref = reference.from_lines(["d'alba qu\u2019enculé l'ami brio"], FR, SALT)
    keys = [t["k"] for t in ref.tokens]
    assert keys == [policy.token_key(w, None, SALT) for w in ("alba",)] + ["#fr-s6"] + [
        policy.token_key(w, None, SALT) for w in ("ami", "brio")
    ]
    assert [e["masked"] for e in ref.lyrics["entries"]] == ["e*****"]
    wk = _real_worker()
    assert [wk.unelide(wk.norm(w), FR.elision) for w in ("d'", "alba", "qu\u2019enculé", "l'ami")] == [
        "",
        "alba",
        "enculé",
        "ami",
    ]
    assert wk.unelide("aujourd'hui", FR.elision) == languages.unelide("aujourd'hui", FR.elision) == "aujourd'hui"
    assert wk.unelide("d'alba", "") == "d'alba"


@pytest.mark.parametrize("raw", ["bâtard", "Enculé,", "d\u2019enculé", "qu'", "PÉTASSE!", "m***e", "négro"])
def test_the_worker_treats_french_words_as_pomona_does(raw):
    wk = _real_worker()
    n = policy.norm(raw)
    assert wk.norm(raw) == n
    hit = FR.classify(n)
    assert wk.Words(FR.worker_words()).label(n) == (hit[0] if hit else None)


def _real_worker():
    spec = importlib.util.spec_from_file_location("explicit_worker_lang", ROOT / "tools" / "explicit_worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- the worker's two changes (no models) --------------------------------------------------------------------------


def test_the_worker_hears_the_language_over_three_stretches(monkeypatch):
    wk = _real_worker()
    assert wk.stretches(20) == [(0.0, 20)] and len(wk.stretches(45)) == 2
    assert wk.stretches(200) == [(0.0, 30.0), (85.0, 115.0), (170.0, 200.0)]
    heard = iter([[("fr", 0.9), ("en", 0.1)], [("fr", 0.6), ("en", 0.3)], [("en", 0.8), ("fr", 0.2)]])

    class Model:
        def detect_language(self, audio):
            probs = next(heard)
            return probs[0][0], probs[0][1], probs

    monkeypatch.setattr(wk, "decode", lambda req, path, sr, ch: [0.0] * (sr * 200))
    monkeypatch.setattr(wk, "whisper", lambda req, name: Model() if name == "small" else None)
    assert wk.op_language({"file": "x.mp3"}) == {"languages": [["fr", 0.567], ["en", 0.4]]}
    assert "language" in wk.OPS


def test_the_workers_asr_leaves_elided_articles_out(monkeypatch):
    wk = _real_worker()
    said = [types.SimpleNamespace(word=w, start=i, end=i + 0.3, probability=0.9) for i, w in
            enumerate([" d'", "alba", " d'enculé"])]  # fmt: skip
    asked = []

    class Model:
        def transcribe(self, seg, **kw):
            asked.append(kw["language"])
            return [types.SimpleNamespace(words=said)], None

    monkeypatch.setattr(wk, "decode", lambda req, path, sr, ch: [0.0] * (sr * 10))
    monkeypatch.setattr(wk, "whisper", lambda req, name: Model())
    req = {"file": "x", "salt": SALT, "words": FR.worker_words(), "language": "fr", "elision": FR.elision}
    req["passes"] = [{"name": "base0", "model": "base", "windows": [[0, 10]]}]
    words = wk.op_asr(req)["reads"][0]["words"]
    assert [(w["k"], w["m"]) for w in words] == [(word(0, "alba")["k"], None), ("#fr-s6", "e*****")]
    assert asked == ["fr"]


@pytest.mark.parametrize(
    "answer", [{}, {"languages": [["French", 0.9]]}, {"languages": [["fr", 2]]}, {"languages": [["fr"]]}]
)
def test_a_malformed_language_answer_is_refused(answer):
    with pytest.raises(worker.WorkerError, match="malformed"):
        worker.heard_languages(answer)


# ---- the pipeline --------------------------------------------------------------------------------------------------


def _reads(lines):
    """Heard in French: the small model's full pass, the base one, and the re-reads."""
    tl = sing(lines, start=2.0)
    reads = []
    for name, model in (("small-full", "small"), ("base0", "base"), ("small", "small")):
        for r in full_pass(name, tl, DUR, model=model):
            hit = [FR.classify(w) for t0, w in tl if r["win"][0] <= t0 < r["win"][1]]
            for w, found in zip(r["words"], hit, strict=True):
                if found:
                    w.update(k=f"#{found[0]}", label=found[0], m="p*****")
            reads.append(r)
    return reads


@pytest.fixture
def song(tmp_path):
    return original(tmp_path / "Music" / "Nova Bright - Glass Album", NAME)


def _scan(tmp_path, monkeypatch, song, lines, said, *, data=None, script_line="", rescan=False, pol=POL):
    log = install_fake_worker(tmp_path, monkeypatch, data={"reads": _reads(FR_LINES), "duration": DUR, **(data or {})})
    if script_line:
        script = Path(config.settings()["explicit_worker"])
        script.write_text(script_line + script.read_text(encoding="utf-8"), encoding="utf-8")
    w, why = worker.setup(config.settings())
    assert w is not None, why
    ctx = ctx_for(tmp_path, w, lines=lines, pol=pol)
    ctx.say = said.append
    ctx.fetch_lyrics = lambda *a: {"found": bool(lines), "instrumental": False, "lines": lines}
    return ctx, pipeline.scan_track(ctx, song, rescan), log


def test_french_lyrics_are_listened_to_in_french(tmp_path, monkeypatch, song):
    said: list[str] = []
    _, rec, log = _scan(tmp_path, monkeypatch, song, FR_LINES, said)
    assert f"{NAME}: French, listening in French" in said
    asked = requests(log, language=True)
    assert [r["op"] for r in asked] == ["asr", "asr", "locate", "probes"]  # the lyrics say: the audio isn't asked
    assert [(p["name"], p["model"]) for p in asked[0]["passes"]] == [("small-full", "small"), ("base0", "base")]
    assert [p["name"] for p in asked[1]["passes"]] == ["small"]
    assert asked[0]["language"] == "fr" and asked[0]["elision"] == FR.elision and asked[0]["beam_size"] == 5
    assert rec["lang"] == "fr" and "lang_note" not in rec and rec["asr"]["language"] == "fr"
    assert [c["label"] for c in rec["candidates"]] == ["fr-s1"] and rec["asr"]["listed"]["fr-s1"] == ["strong", "clean"]
    view = service.track_view(rec)
    assert view["language"] == "French" and "language_note" not in view
    assert progress.stage_of("asr", asked[0]) == "passes" and progress.stage_of("asr", asked[1]) == "rereads"


def test_without_lyrics_the_audio_says_the_language(tmp_path, monkeypatch, song):
    said: list[str] = []
    heard = {"languages": [["fr", 0.83], ["en", 0.1]]}
    _, rec, log = _scan(tmp_path, monkeypatch, song, [], said, data=heard)
    assert [r["op"] for r in requests(log, language=True)][:2] == ["language", "asr"]
    assert rec["lang"] == "fr" and rec["asr"]["language"] == "fr" and f"{NAME}: French, listening in French" in said


@pytest.mark.parametrize(
    "heard, lang, note",
    [
        ([["fr", 0.59], ["en", 0.3]], None, False),  # unsure
        ([["en", 0.95]], "en", False),
        ([["es", 0.9]], "es", True),
        ([["ko", 0.9]], "ko", True),
        ([], None, False),
    ],
)
def test_an_unsure_or_unchecked_language_is_listened_to_in_english(tmp_path, monkeypatch, song, heard, lang, note):
    said: list[str] = []
    _, rec, log = _scan(tmp_path, monkeypatch, song, [], said, data={"languages": heard, "reads": []})
    asked = requests(log)
    assert asked[0]["language"] == "en" and [p["name"] for p in asked[0]["passes"]] == ["base0", "base8"]
    assert "elision" not in asked[0] and "language" not in rec["asr"]
    assert rec.get("lang") == lang and ("lang_note" in rec) is note
    if note:
        name = languages.name_of(lang)
        assert f"{name}, which Pomona doesn't check yet" in rec["lang_note"]
        assert service.track_view(rec)["language_note"] == rec["lang_note"]


def test_an_older_worker_is_not_asked_and_it_is_said_once(tmp_path, monkeypatch, song):
    said: list[str] = []
    ctx, rec, log = _scan(tmp_path, monkeypatch, song, [], said, data={"reads": []}, script_line='WORKER = "1.1"\n')
    pipeline.scan_track(ctx, song, rescan=True)
    assert [r["op"] for r in requests(log, language=True) if r["op"] == "language"] == []
    once = "the worker script is version 1.1: songs without published lyrics are listened to in English"
    once += " until it is updated"
    assert said.count(once) == 1 and rec["state"] != "failed" and "lang" not in rec
    assert service.worker_setup()[0] is not None  # no setup is broken by it


def test_a_worker_that_cannot_tell_the_language_still_scans(tmp_path, monkeypatch, song):
    said: list[str] = []
    bad = {"languages": "nonsense", "reads": []}
    _, rec, _log = _scan(tmp_path, monkeypatch, song, [], said, data=bad)
    assert rec["state"] != "failed" and any("couldn't be told" in s for s in said)


def test_a_language_the_rules_name_is_forced(tmp_path, monkeypatch, song):
    said: list[str] = []
    pol = policy.load({"explicit_pipeline": {"asr": {"language": "fr"}}})
    assert pol.forced == "fr" and POL.forced is None
    _, rec, log = _scan(tmp_path, monkeypatch, song, ENGLISH, said, pol=pol)
    asked = requests(log, language=True)
    assert asked[0]["op"] == "asr" and asked[0]["language"] == "fr" and rec["lang"] == "fr"


def test_a_song_scanned_in_english_and_now_known_as_french_is_scanned_whole(tmp_path, monkeypatch, song):
    said: list[str] = []
    _ctx, rec, _log = _scan(tmp_path, monkeypatch, song, [], said, data={"languages": [["en", 0.9]]})
    reads = [r for r in _reads(FR_LINES) if r["pass"] == "base0"]
    listed = pipeline.listed(FR)
    prev = {**rec, "state": "clean", "stage": "S7", "candidates": []}
    prev["asr"] = {"passes": {"base0": 2}, "words": 0, "hits": [], "listed": listed}
    quiet = [{**r, "words": []} for r in reads]
    assert not pipeline.nothing_new(prev, quiet, rec["lyrics"], listed, FR)  # it listened in English
    prev["asr"]["language"] = "fr"
    assert pipeline.nothing_new(prev, quiet, rec["lyrics"], listed, FR)
    assert not pipeline.nothing_new(prev, quiet, rec["lyrics"], listed, POL)


def test_a_record_with_a_language_goes_round_and_an_old_one_loads(tmp_path):
    st = record.Store(tmp_path / "explicit")
    rec = record.new("a" * 64, tmp_path / "x.mp3")
    st.save(rec)
    assert "lang" not in st.load("a" * 64) and service.track_view(st.load("a" * 64)).get("language") is None
    rec.update(lang="es", lang_note="why")
    st.save(rec)
    assert st.load("a" * 64)["lang"] == "es"
    assert service.track_view(st.load("a" * 64))["language"] == "Spanish"


def test_the_home_server_is_asked_the_language(tmp_path, monkeypatch, song):
    s = start(tmp_path, monkeypatch, data={"reads": [], "duration": DUR}, worker_line='WORKER = "1.2"\n')
    try:
        config.save_settings(
            {"explicit_scan": True, "explicit_where": "server", "explicit_server": f"127.0.0.1:{s.port}"}
        )
        service.save_server_token(s.token)
        w, why = service.worker_setup()
        assert w is not None, why
        assert worker.version(w) == "1.2"
        ctx = ctx_for(tmp_path, w)
        ctx.fetch_lyrics = lambda *a: {"found": False, "instrumental": False, "lines": []}
        pipeline.scan_track(ctx, song)
        assert [r["op"] for r in requests_seen(s, language=True)][:2] == ["language", "asr"]
    finally:
        s.stop()


# ---- what was not checked ------------------------------------------------------------------------------------------


def test_lyrics_in_a_language_without_words_leave_a_song_not_checked(tmp_path):
    folder = tmp_path / "Music" / "Album"
    original(folder, "01 Uno.mp3", "Uno")
    tracks = [{"n": n, "title": t, "file": f"{n:02d} {t}.mp3"} for n, t in enumerate(["Uno", "Dos", "Trois"], 1)]
    found = {
        1: {"found": True, "strong": 0, "lang": "es"},
        2: {"found": True, "strong": 0, "lang": "es"},
        3: {"found": True, "strong": 0, "lang": "fr"},
    }
    said: list[str] = []
    album = {"folder": folder, "tracks": tracks, "catalog": {"ok": True, "tracks": {2: {}}}, "log": said.append}
    got = albumchecks._unchecked(album, {"flags": [], "notes": [], "extra": {"lyrics": found}})
    assert got == [{"n": 1, "title": "Uno", "file": "01 Uno.mp3", "language": "Spanish"}]
    assert said == ["explicit: 1 of 3 songs not checked (not at Apple, no published lyrics Pomona can check)"]
    assert unchecked._song(got[0]) == got[0]


def test_the_import_row_says_the_language(tmp_path):
    songs = [{"n": 1, "title": "Uno", "file": "01 Uno.mp3", "language": "Spanish"}]
    unchecked.note_import(tmp_path, "Album", "A", songs, 1, set(), "uid", "IPOD", 1000.0)
    [note] = unchecked.activity(None)
    assert note.line.endswith("1 song in Spanish, which Pomona doesn't know the words of yet")


def test_the_window_shows_the_language(tmp_path):
    out = evidence._scan
    fake = types.SimpleNamespace(song=lambda *a: {"status": "nothing", "sha": "s", "pending": 0, "language": "French"})
    assert out(fake, tmp_path, None, None, None)["language"] == "French"
    ui = ROOT / "pomona" / "plugins" / "explicit_content" / "ui"
    assert "doesn't know ${e.language} words yet." in (ui / "songs.js").read_text(encoding="utf-8")
