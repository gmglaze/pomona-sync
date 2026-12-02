"""The outside world, behind thin seams that the tests replace: running a program (its output line by line, with a
time limit, killed when the job is cancelled), opening an https address (redirects only to https), finding a
program on PATH, the environment, and the worker's own ping. Nothing here decides anything."""

import logging
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from email.message import Message
from http.client import HTTPMessage
from pathlib import Path
from types import TracebackType
from typing import IO, Protocol, Self, cast
from urllib.parse import urlsplit

from ....core.models import JSONObject
from ..explicit import worker
from .errors import Cancelled, SetupError

log = logging.getLogger(__name__)

TAIL = 40  # output lines kept for a failure's message


@dataclass(frozen=True)
class Ran:
    code: int
    lines: list[str]  # the last TAIL lines of its output


class Response(Protocol):
    """What open_url gives: an HTTP response (urllib's, or a test's stand-in)."""

    status: int
    headers: Message

    def read(self, n: int = -1, /) -> bytes: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, t: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None) -> None: ...


class RunFn(Protocol):
    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cancelled: Callable[[], bool],
        env: Mapping[str, str] | None = None,
        on_line: Callable[[str], object] | None = None,
    ) -> Ran: ...


class OpenFn(Protocol):
    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> Response: ...


def _lines(stream: IO[bytes], on_line: Callable[[str], object] | None, tail: list[str]) -> None:
    for raw in iter(stream.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip()
        if not line:
            continue
        tail.append(line[:500])
        del tail[:-TAIL]
        if on_line:
            on_line(line)


def _stop(proc: subprocess.Popen[bytes]) -> None:
    proc.kill()
    proc.wait()


def run(
    argv: Sequence[str],
    *,
    timeout: float,
    cancelled: Callable[[], bool],
    env: Mapping[str, str] | None = None,
    on_line: Callable[[str], object] | None = None,
) -> Ran:
    """Run a program (an argument list, never a shell), its stdout and stderr read as lines."""
    name = Path(argv[0]).name
    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,  # nothing may wait for an answer from the keyboard
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=dict(env) if env is not None else None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as e:
        raise SetupError(f"{name} could not be started: {e}") from e
    tail: list[str] = []
    reader = threading.Thread(target=_lines, args=(cast(IO[bytes], proc.stdout), on_line, tail), daemon=True)
    reader.start()
    limit = time.monotonic() + timeout
    while proc.poll() is None:
        if cancelled():
            _stop(proc)
            raise Cancelled()
        if time.monotonic() > limit:
            _stop(proc)
            raise SetupError(f"{name} took longer than {round(timeout / 60)} minutes and was stopped")
        time.sleep(0.2)
    reader.join(timeout=5)
    return Ran(proc.returncode, tail)


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Redirects are followed (Hugging Face sends its files from a CDN) only to https addresses."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urlsplit(newurl).scheme != "https":
            raise urllib.error.URLError(f"refused a redirect to a {urlsplit(newurl).scheme or 'relative'} address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_HttpsOnly)


def open_url(url: str, headers: Mapping[str, str], timeout: float) -> Response:
    if urlsplit(url).scheme != "https":
        raise SetupError(f"only https addresses are downloaded, not {url}")
    return cast(Response, _OPENER.open(urllib.request.Request(url, headers=dict(headers)), timeout=timeout))


@dataclass(frozen=True)
class Seams:
    run: RunFn = run
    open_url: OpenFn = open_url
    which: Callable[[str], str | None] = shutil.which
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    windows: bool = os.name == "nt"
    ping: Callable[[worker.Worker], JSONObject] = worker.ping
