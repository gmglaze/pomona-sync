"""The scan service (tools/scan_service.py) run in this process for a test, on a free port of 127.0.0.1, with the fake
audio worker (helpers_explicit.FAKE_WORKER) as its worker script and this test's Python as the worker's Python.

  svc = start(tmp_path, monkeypatch)        its config, its folders under tmp_path / "server", and the token
  svc.call("GET", "/v1/health")             (status, JSON) with the token; token=None sends none
  svc.stop()                                (the fixtures do it)

The server's own music share is tmp_path / "server" / "nas" (a root, read only), which Pomona's side names
tmp_path / "laptop" / "music" (path_map)."""

import http.client
import importlib.util
import json
import secrets
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from helpers_explicit import FAKE_WORKER

ROOT = Path(__file__).resolve().parent.parent


def module():
    """tools/scan_service.py, imported once (it is a script, not part of the app)."""
    if "scan_service" in sys.modules:
        return sys.modules["scan_service"]
    spec = importlib.util.spec_from_file_location("scan_service", ROOT / "tools" / "scan_service.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["scan_service"] = m
    spec.loader.exec_module(m)
    return m


@dataclass
class Running:
    httpd: object
    thread: threading.Thread
    token: str
    folder: Path  # the server's folder: config.json, token.txt, work/, nas/, worker/
    nas: Path  # the music share it reads
    laptop: Path  # the same share as Pomona's PC names it

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def service(self):
        return self.httpd.service

    @property
    def work(self) -> Path:
        return self.folder / "work"

    def call(self, method, path, body=None, token="", headers=None, raw=None):
        """(status, the JSON answer or the bytes) of one request; token "" is the right one, None none at all."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = dict(headers or {})
        tok = self.token if token == "" else token
        if tok is not None:
            h["Authorization"] = f"Bearer {tok}"
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            h.setdefault("Content-Type", "application/json")
        try:
            c.request(method, path, body=data, headers=h)
            r = c.getresponse()
            out = r.read()
        finally:
            c.close()
        if r.getheader("Content-Type") == "application/json":
            return r.status, json.loads(out)
        return r.status, out

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.service.stop()
        self.httpd.server_close()
        self.thread.join(timeout=10)


def start(tmp_path: Path, monkeypatch, data=None, mode="ok", worker_line="", **config) -> Running:
    """A scan service on a free port, its worker the fake one (answering from data, misbehaving as mode says)."""
    m = module()
    folder = tmp_path / "server"
    (folder / "worker").mkdir(parents=True, exist_ok=True)
    script = folder / "worker" / "explicit_worker.py"
    script.write_text(worker_line + FAKE_WORKER, encoding="utf-8")
    data_file = folder / "worker" / "data.json"
    data_file.write_text(json.dumps(data or {}), encoding="utf-8")
    monkeypatch.setenv("FAKE_WORKER_DATA", str(data_file))
    monkeypatch.setenv("FAKE_WORKER_MODE", mode)
    monkeypatch.setenv("FAKE_WORKER_LOG", str(folder / "worker" / "requests.jsonl"))
    nas, laptop = folder / "nas", tmp_path / "laptop" / "music"
    nas.mkdir(exist_ok=True)
    laptop.mkdir(parents=True, exist_ok=True)
    (folder / "models").mkdir(exist_ok=True)
    token = secrets.token_urlsafe(32)
    (folder / "token.txt").write_text(token + "\n", encoding="utf-8")
    cfg = {
        "bind": "127.0.0.1",
        "port": 0,
        "token_file": "token.txt",
        "work_dir": "work",
        "python": sys.executable,
        "script": str(script),
        "models": "models",
        "roots": [str(nas)],
        "path_map": {str(laptop): str(nas)},
        **config,
    }
    (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    httpd = m.make_server(m.load_config(folder / "config.json"))
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    return Running(httpd, t, token, folder, nas, laptop)


def requests_seen(svc: Running, language: bool = False) -> list[dict]:
    """What the fake worker was asked, as it logged it; the question of a song's language only when wanted."""
    log = svc.folder / "worker" / "requests.jsonl"
    got = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return [r for r in got if language or r["op"] != "language"]
