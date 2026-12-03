"""Step 5: the models the worker loads, from Hugging Face at a pinned revision, every file checked against its pinned
size and SHA-256 before it counts (download.py). The policy's ASR runs faster-whisper base (the full passes) and
small (the targeted re-reads); the stems come from Demucs htdemucs, a bag of one model whose weights file is named
by its signature (955717e8, the one the worker prefers and was tested with).

PINS is the one table of what is downloaded. To move a model on: pick the new revision on Hugging Face, take each
file's size and SHA-256 from https://huggingface.co/api/models/<repo>/revision/<revision>?blobs=true (lfs.sha256
for the large files; for the small ones, hash the file at that revision), and update its row here."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .... import __version__
from ....core import fsutil
from . import download
from .context import Ctx


@dataclass(frozen=True)
class File:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Model:
    folder: str  # its folder in the model folder, as the worker looks for it
    what: str  # for the user
    repo: str
    revision: str  # a Hugging Face commit: what is downloaded never changes under the pin
    files: tuple[File, ...]

    def pin(self, f: File) -> download.Pin:
        return download.Pin(f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{f.name}", f.size, f.sha256)

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


# Read from Hugging Face on 29 Nov 2026 (the API's blob list at each revision; the small files hashed as downloaded).
_TOKENIZER = File("tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab")
_VOCABULARY = File("vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913")
PINS: tuple[Model, ...] = (
    Model(
        "faster-whisper-base",
        "speech model (base)",
        "Systran/faster-whisper-base",
        "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        (
            File("config.json", 2309, "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a"),
            File("model.bin", 145217532, "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
            _TOKENIZER,
            _VOCABULARY,
        ),
    ),
    Model(
        "faster-whisper-small",
        "speech model (small)",
        "Systran/faster-whisper-small",
        "536b0662742c02347bc0e980a01041f333bce120",
        (
            File("config.json", 2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
            File("model.bin", 483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
            _TOKENIZER,
            _VOCABULARY,
        ),
    ),
    Model(
        "demucs",
        "music model (Demucs htdemucs)",
        "adefossez/HTDemucs",
        "cbc8a9b1a87023b7fd74e7b3412e6321c0eab003",
        (File("955717e8.safetensors", 84025440, "d9fa14133cfcc034a6758923bb3a8ca9f8dfd0b582134643bbf83f72c17576dd"),),
    ),
)
USER_AGENT = f"Pomona/{__version__}"
BIG = 20 << 20  # a file this large says how far it has come, every quarter


def _mb(n: int) -> str:
    return f"{max(1, round(n / 1048576))} MB"


def _progress(ctx: Ctx, m: Model, f: File) -> Callable[[int, int], None]:
    """Say how far a large file has come, every quarter."""
    said = [0]

    def tell(got: int, size: int) -> None:
        q = got * 4 // size
        if size >= BIG and q > said[0] and got < size:
            said[0] = q
            ctx.say(f"Models: {m.folder}: {f.name} {_mb(got)} of {_mb(size)}")

    return tell


def dest(models: Path, m: Model, f: File) -> Path:
    """Where a pinned file goes: built through fsutil.within, so a name in the table can't lead out of the folder."""
    return fsutil.within(models, m.folder, f.name)


def step(ctx: Ctx) -> dict[str, int]:
    """Every pinned file in place and checked; returns how many were downloaded and how many were already there."""
    got = had = 0
    headers = {"User-Agent": USER_AGENT}
    for m in PINS:
        ctx.check()
        missing = [f for f in m.files if not download.matches(dest(ctx.layout.models, m, f), m.pin(f))]
        if not missing:
            ctx.say(f"Models: {m.folder}: already downloaded and checked")
            had += len(m.files)
            continue
        ctx.say(f"Models: {m.folder}, the {m.what}: downloading {_mb(sum(f.size for f in missing))}")
        fetched = sum(
            download.fetch(
                m.pin(f), dest(ctx.layout.models, m, f), ctx.seams, headers, ctx.cancelled, _progress(ctx, m, f)
            )
            for f in missing
        )
        got, had = got + fetched, had + len(m.files) - fetched
        ctx.say(f"Models: {m.folder}: downloaded and checked")
    return {"downloaded": got, "already": had}


def total() -> int:
    return sum(m.size for m in PINS)
