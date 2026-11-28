"""Helpers for the pure-logic tests (WP7): the synthetic MP3 builder, a fake clock for the rate limiters, and a
fake HTTP layer that answers the catalogue and lyrics requests from recorded JSON fixtures.

No test using these touches the internet: the fake replaces urllib.request.urlopen for the test's duration, and any
request it has no answer for fails as a network error would."""

import importlib.util
import io
import json
import urllib.error
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_make_fixtures():
    """tools/make_fixtures.py as a module (tools/ is not a package)."""
    spec = importlib.util.spec_from_file_location("make_fixtures", ROOT / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ape(header=False, items=b"\x05\x00\x00\x00\x00\x00\x00\x00Title\x00Hello") -> bytes:
    """An APEv2 tag: optional header, the items, then the footer (whose size counts items + footer)."""
    size = len(items) + 32
    flags = (1 << 31) if header else 0

    def block(is_header):
        f = flags | ((1 << 29) if is_header else 0)
        return (
            b"APETAGEX"
            + (2000).to_bytes(4, "little")
            + size.to_bytes(4, "little")
            + (1).to_bytes(4, "little")
            + f.to_bytes(4, "little")
            + bytes(8)
        )

    return (block(True) if header else b"") + items + block(False)


def fixture_json(*parts):
    return json.loads(FIXTURES.joinpath(*parts).read_text(encoding="utf-8"))


class FakeClock:
    """Stands in for a module's `time`: time() starts at the real time and moves only when sleep() is called, so a
    rate limiter's waits are recorded instead of slept."""

    def __init__(self, start=None):
        import time as _t

        self.now = _t.time() if start is None else start
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(round(s, 3))
        self.now += s

    def advance(self, s):
        self.now += s


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def http_error(url, code):
    return urllib.error.HTTPError(url, code, {404: "Not Found", 429: "Too Many Requests"}.get(code, "Error"), {}, None)


class FakeHTTP:
    """A fake urlopen. answer(url) -> a JSON-able object, an Exception to raise, or None (-> 404). Records each URL
    and the timeout it was called with."""

    def __init__(self, answer):
        self.answer, self.calls, self.timeouts = answer, [], []

    def __call__(self, req, timeout=None, **k):
        url = req.full_url if hasattr(req, "full_url") else req
        self.calls.append(url)
        self.timeouts.append(timeout)
        a = self.answer(url)
        if isinstance(a, BaseException):
            raise a
        if a is None:
            raise http_error(url, 404)
        if isinstance(a, bytes):
            return _Resp(a)
        return _Resp(json.dumps(a).encode("utf-8"))

    def queries(self):
        return [dict(urllib.parse.parse_qsl(urllib.parse.urlparse(u).query)) for u in self.calls]


def itunes_router(fixture: dict, default_empty=True):
    """Answers iTunes Search API URLs from a fixture shaped like
    {"search": {"<term>|<entity>": response}, "lookup": {"<id>|<entity>": response}}."""

    def answer(url):
        u = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        kind = u.path.rsplit("/", 1)[-1]
        key = f"{q.get('term') if kind == 'search' else q.get('id')}|{q.get('entity')}"
        got = fixture.get(kind, {}).get(key)
        if got is None and default_empty:
            return {"resultCount": 0, "results": []}
        return got

    return answer
