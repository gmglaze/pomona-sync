"""The languages the explicit-content check knows about, as data in one place (28 Dec 2026: a French rap album went
through as if nothing were wrong, the lyrics check having English words and the scan listening in English).

English is the base every song is checked for (its words are the policy's own, explicit/policy.py, and the lyrics
screen's, lyricscheck.py). A song in another language is checked for the English words and that language's, and a
language's words are never used for a song in another one: what is a strong word in French means nothing of the kind
in English or Spanish.

To add a language, give its entry in LANGUAGES: its words in the policy's compact pattern form (letters, a trailing *
for any ending, spellings apart with |), its stop words, its elided articles if it has them, and scan=True once the
audio scan has been tested on its songs. An entry without words is still recognised from its lyrics, so that its songs
are not taken for checked, or for another language's.

A label names a word without spelling it: the language's code, the class (s strong, c mild and cleaned, k mild and
kept) and a number in the order listed, as in fr-s1. A word English already labels keeps that label (the n-word).

Pure: no settings, no files, nothing kept."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

Cls = Literal["strong", "mild_clean", "mild_keep"]

BASE = "en"  # the language every song is checked for
MIN_WORDS = 12  # fewer words than this say nothing of a text's language
MIN_SHARE = 0.2  # at least this share of the words are the language's stop words
MIN_LEAD = 1.25  # its weighted score against the next language's

_LEET = str.maketrans({"1": "i", "0": "o", "3": "e", "@": "a", "$": "s"})
_KEEP = re.compile(r"[^\w'*]")
_CURLY = chr(0x2019)
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")
_SPLIT = re.compile("[\\s/" + chr(0x2013) + chr(0x2014) + "-]+")  # spaces, slashes, hyphens and dashes
_ANY_ELISION = re.compile(r"(?:qu|jusqu|lorsqu|puisqu|dell|nell|sull|dall|all|un|[cdjlmnst])'")


def norm(word: str) -> str:
    """A word as it is compared: NFKC, case folded, the curly apostrophe read as the straight one, digits that stand
    for letters read as letters, and only letters, digits, ' and * kept (the apostrophes at either end dropped). The
    worker's norm is the same function."""
    t = unicodedata.normalize("NFKC", word or "").casefold().replace(_CURLY, "'")
    if re.search(r"[a-z]", t) and re.search(r"[103@$]", t):
        t = t.translate(_LEET)
    return _KEEP.sub("", t).strip("'")


def unelide(normed: str, elision: str) -> str:
    """A normed word without its elided article (elision: a language's, as a regular expression): "d'abc" is "abc",
    and an article on its own (heard as a word of its own) is "" and left out. The worker does the same."""
    if not elision:
        return normed
    if re.fullmatch(f"(?:{elision})", normed):
        return ""
    m = re.match(f"(?:{elision})'", normed)
    return normed[m.end() :] if m else normed


@dataclass(frozen=True)
class Language:
    code: str
    name: str
    stopwords: frozenset[str]  # for telling the language, and never a hook word
    words: tuple[tuple[str, Cls, str], ...] = ()  # (label, class, compact pattern)
    scan: bool = False  # the audio scan has been tested on its songs
    elision: str = ""  # the articles written onto the next word with an apostrophe, as a regular expression
    compounds: tuple[tuple[str, str], ...] = ()  # (regular expression, replacement): words that are one, though split


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _numbered(code: str, cls: Cls, letter: str, patterns: tuple[str, ...]) -> tuple[tuple[str, Cls, str], ...]:
    return tuple((f"{code}-{letter}{n}", cls, p) for n, p in enumerate(patterns, 1))


# French, with and without the accents, as sung lyrics write it
_FR_STRONG = (
    "putain|putains|ptn",
    "pute|putes|tepu|tepus",
    "fdp",
    "salope|salopes|saloperie|saloperies|salopard|salopards|saloparde|salopardes|salaud|salauds",
    "connard|connards|connarde|connardes|connasse|connasses",
    "encul*|enkul*",
    "nique|niques|niquer|niqué|niquée|niqués|niquées|niquee|niquees|niquent|niquez|niquons|niquais|niquait|niquera"
    "|niquerai|nik|ntm",
    "bite|bites|teub|teubs|zgeg|zgegs",
    "couille|couilles|couillon|couillons",
    "bâtard*|batard*",
    "chatte|chattes|teuch",
    "pédé|pédés|pede|pedes|pd|pds|tapette|tapettes",
    "pétasse*|petasse*|tass|tassepé*|tassepe*|tchoin|tchoins|kehba|kehbas|kahba|kahbas",
    "merde|merdes|merdeux|merdeuse|merdique|merdiques|merdier|emmerd*",
)
_FR_KEPT = (
    "con|cons|conne|connes|connerie|conneries",
    "foutre|foutu|foutue|foutus|foutues",
    "chier|chie|chié|chiant*|chiasse",
    "cul|culs",
    "branl*",
    "bordel|bordels",
    "baise|baises|baisent|baiser|baisez|baisé|baisée|baisés|baisées",
)

LANGUAGES: tuple[Language, ...] = (
    Language(
        "en",
        "English",
        _set(
            "a an and are as at be but by do for from i i'm im in is it it's its me my no not of oh on or so that the "
            "this to up we what when with ya yeah you your you're he she they them his her their was were been have "
            "has had don't can't ain't just know like get got all if there here they're out now never gonna wanna "
            "our will would could one how why who because can them him than then"
        ),
        scan=True,
    ),
    Language(
        "fr",
        "French",
        _set(
            "je tu il elle nous vous ils elles le la les un une des du de et est es suis sont pas ne que qui quoi dans "
            "sur pour avec mon ma mes ton ta tes son sa ses ce cette ces au aux moi toi lui j qu c d l n s m t ça ca "
            "plus mais ou où comme tout tous fait as ai on y en si quand même meme très tres sans chez être etre"
        ),
        words=(
            *_numbered("fr", "strong", "s", _FR_STRONG),
            (
                "n-word",
                "strong",
                "négro|négros|negro|negros|nègre|nègres|negre|negres|négresse|négresses|negresse|negresses",
            ),
            *_numbered("fr", "mild_keep", "k", _FR_KEPT),
        ),
        scan=True,
        elision="qu|jusqu|lorsqu|puisqu|[cdjlmnst]",
        compounds=((r"(?i)\b(piques?)[- ](niques?)\b", r"\1\2"),),  # a picnic
    ),
    Language(
        "es",
        "Spanish",
        _set(
            "yo tú el la los las un una unos de del que y en es soy eres está esta estoy no me te se mi tu su con por "
            "para pero como más mas ya lo le si cuando porque qué muy todo nada aquí aqui"
        ),
    ),
    Language(
        "it",
        "Italian",
        _set(
            "io tu il lo la gli le un una di del della che e è sono sei non mi ti si mio mia tuo con per ma come più "
            "piu quando perché perche questo quello tutto niente nel nella al alla anche l d c"
        ),
    ),
    Language(
        "pt",
        "Portuguese",
        _set(
            "eu você voce ele ela o a os as um uma de do da que e é não nao sou está estou me te se meu minha teu com "
            "por para mas como mais já ja quando porque muito tudo nada aqui pra tá ta também tambem"
        ),
    ),
    Language(
        "de",
        "German",
        _set(
            "ich du er sie es wir ihr der die das ein eine und ist bin bist sind nicht kein mit für fur auf von zu dem "
            "den mir mich dir dich mein dein aber wie wenn weil auch noch schon nur so dass doch immer"
        ),
    ),
)
_BY_CODE = {x.code: x for x in LANGUAGES}
# Names of languages the scan may hear that Pomona has no entry for
_OTHER_NAMES = {
    "ar": "Arabic",
    "hi": "Hindi",
    "ja": "Japanese",
    "ko": "Korean",
    "nl": "Dutch",
    "pl": "Polish",
    "ru": "Russian",
    "sv": "Swedish",
    "tr": "Turkish",
    "zh": "Chinese",
}


def get(code: str | None) -> Language | None:
    return _BY_CODE.get(code or "")


def name_of(code: str) -> str:
    """A language's name as shown: the code itself for one Pomona has no name for."""
    lang = _BY_CODE.get(code)
    return lang.name if lang else _OTHER_NAMES.get(code, code)


def without_words(code: str | None) -> bool:
    """A language Pomona recognises and has no words for, so that its songs' lyrics say nothing."""
    lang = _BY_CODE.get(code or "")
    return lang is not None and lang.code != BASE and not lang.words


def is_label(label: str) -> bool:
    """Whether a label is one of a language's own (fr-s1), which only that language's songs are checked for."""
    return any(x.code != BASE and label.startswith(f"{x.code}-") for x in LANGUAGES)


def language_of(text: str) -> str | None:
    """The language a song's lyrics are in, by the share of its words that are each language's stop words, over the
    whole song; None when unsure, or too short. A word several languages have counts a part for each, so that the
    words only one language has decide between close ones."""
    tokens: list[str] = []
    for w in _WORD.findall(unicodedata.normalize("NFKC", text or "").casefold().replace(_CURLY, "'")):
        m = _ANY_ELISION.match(w)
        tokens += [w[: m.end() - 1], w[m.end() :]] if m else [w]
    if len(tokens) < MIN_WORDS:
        return None
    hits = dict.fromkeys(_BY_CODE, 0)
    score = dict.fromkeys(_BY_CODE, 0.0)
    for t in tokens:
        have = [x.code for x in LANGUAGES if t in x.stopwords]
        for code in have:
            hits[code] += 1
            score[code] += 1 / len(have)
    first, second = sorted(score, key=lambda c: -score[c])[:2]
    if hits[first] / len(tokens) < MIN_SHARE or score[first] < MIN_LEAD * score[second]:
        return None
    return first


def words_of(text: str, lang: Language) -> list[str]:
    """A text's words as a language's words are matched against them: compounds joined, split at spaces and hyphens,
    normed, and elided articles taken off."""
    for pattern, repl in lang.compounds:
        text = re.sub(pattern, repl, text)
    return [w for piece in _SPLIT.split(text) if (w := unelide(norm(piece), lang.elision))]


def _regex(pattern: str) -> re.Pattern[str]:
    parts = [re.escape(p.rstrip("*")) + (r"[\w']*" if p.endswith("*") else "") for p in pattern.split("|")]
    return re.compile("|".join(parts))


_RX = {x.code: tuple((label, cls, _regex(p)) for label, cls, p in x.words) for x in LANGUAGES}


def count(text: str, code: str) -> dict[str, tuple[Cls, int]]:
    """How many of each of a language's words a text has: label -> (class, how many), those it has only."""
    lang = _BY_CODE.get(code)
    if lang is None or not lang.words:
        return {}
    out: dict[str, tuple[Cls, int]] = {}
    for w in words_of(text, lang):
        for label, cls, rx in _RX[code]:
            if rx.fullmatch(w):
                out[label] = (cls, out.get(label, (cls, 0))[1] + 1)
                break
    return out
