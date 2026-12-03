"""Set up audio scan's files and the outside world: one download (pinned, size-capped, hash-checked, resumed after a
cut), the hash-pinned lock (only exact pins and hashes) and the tool that makes it, and the real seams (a program
run with its output, its time limit and a cancel; https only, redirects too). No network: downloads come from
helpers_workersetup.FakeNet and the programs run are this test's own Python."""

import importlib.util
import json
import sys
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from helpers_workersetup import FakeNet, Response
from pomona.plugins.explicit_content.workersetup import Seams, SetupError, download, layout, lockfile, seams
from pomona.plugins.explicit_content.workersetup.errors import Cancelled

ROOT = Path(__file__).resolve().parent.parent
DATA = bytes(range(256)) * 40  # 10240 bytes
URL = "https://huggingface.co/example/model/resolve/abc/model.bin"


def _pin(data=DATA, url=URL):
    import hashlib

    return download.Pin(url, len(data), hashlib.sha256(data).hexdigest())


def _fetch(net, dest, pin=None, **k):
    return download.fetch(pin or _pin(), dest, Seams(open_url=net), {"User-Agent": "Pomona/test"}, **k)


# ---- one download --------------------------------------------------------------------------------------------------


def test_a_file_is_downloaded_checked_and_renamed_into_place(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "CHUNK", 1000)
    net, seen = FakeNet({URL: DATA}), []
    dest = tmp_path / "m" / "model.bin"
    assert _fetch(net, dest, progress=lambda got, size: seen.append(got)) is True
    assert dest.read_bytes() == DATA and not dest.with_name("model.bin.part").exists()
    assert seen[-1] == len(DATA) and len(seen) == 11 and net.asked == [(URL, {"User-Agent": "Pomona/test"})]
    assert _fetch(net, dest) is False and len(net.asked) == 1  # already there and right: not fetched again


def test_a_file_that_doesnt_match_its_pin_is_thrown_away(tmp_path):
    net = FakeNet({URL: DATA})
    net.wrong[URL] = DATA[:-1] + b"?"  # the same size, one byte off
    dest = tmp_path / "model.bin"
    with pytest.raises(download.HashMismatch, match="didn't match its pinned SHA-256"):
        _fetch(net, dest)
    assert not dest.exists() and not (tmp_path / "model.bin.part").exists()
    assert _fetch(net, dest) is True and dest.read_bytes() == DATA


def test_a_file_already_there_but_wrong_is_downloaded_again(tmp_path):
    dest = tmp_path / "model.bin"
    dest.write_bytes(b"\x00" * len(DATA))
    assert _fetch(FakeNet({URL: DATA}), dest) is True and dest.read_bytes() == DATA


def test_a_download_cut_short_keeps_its_part_and_the_next_run_asks_for_the_rest(tmp_path):
    net = FakeNet({URL: DATA})
    net.cut[URL] = 4000
    dest = tmp_path / "model.bin"
    with pytest.raises(SetupError, match="stopped at 0 of 0 MB; set up again to carry on"):
        _fetch(net, dest)
    part = tmp_path / "model.bin.part"
    assert part.read_bytes() == DATA[:4000] and not dest.exists()
    assert _fetch(net, dest) is True and dest.read_bytes() == DATA
    assert net.asked[1][1]["Range"] == "bytes=4000-"


def test_a_server_that_wont_resume_starts_the_file_again(tmp_path):
    part = tmp_path / "model.bin.part"
    part.write_bytes(DATA[:3000])
    net = FakeNet({URL: DATA}, ranges=False)  # answers 200 with the whole file
    assert _fetch(net, tmp_path / "model.bin") is True and (tmp_path / "model.bin").read_bytes() == DATA


def test_a_part_the_server_says_is_past_the_end_starts_again(tmp_path):
    part = tmp_path / "model.bin.part"
    part.write_bytes(DATA[:3000])
    net = FakeNet({URL: DATA[:3000] + DATA[3000:]})
    net.files[URL] = DATA
    net.error[URL] = urllib.error.HTTPError(URL, 416, "Range Not Satisfiable", Message(), None)
    assert _fetch(net, tmp_path / "model.bin") is True and len(net.asked) == 2 and "Range" not in net.asked[1][1]


def test_a_part_as_long_as_the_file_or_longer_is_started_again(tmp_path):
    part = tmp_path / "model.bin.part"
    part.write_bytes(DATA + b"extra")
    net = FakeNet({URL: DATA})
    assert _fetch(net, tmp_path / "model.bin") is True and "Range" not in net.asked[0][1]


def test_nothing_larger_than_its_pin_is_kept(tmp_path):
    net = FakeNet({URL: DATA + b"more"})
    with pytest.raises(SetupError, match="larger than its pinned size"):
        _fetch(net, tmp_path / "model.bin")
    net.length_header = False  # no Content-Length: refused as it runs past the size
    with pytest.raises(SetupError, match="ran past its pinned size"):
        _fetch(net, tmp_path / "model.bin")
    assert not (tmp_path / "model.bin.part").exists()


def test_a_cancel_stops_the_download_and_keeps_what_came(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "CHUNK", 1000)
    seen = []
    with pytest.raises(Cancelled):
        _fetch(
            FakeNet({URL: DATA}),
            tmp_path / "model.bin",
            cancelled=lambda: len(seen) >= 3,
            progress=lambda g, s: seen.append(g),
        )
    assert (tmp_path / "model.bin.part").stat().st_size == 3000


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("no route to host"),
        urllib.error.HTTPError(URL, 503, "Service Unavailable", Message(), None),
        TimeoutError("timed out"),
    ],
)
def test_a_network_error_says_to_set_up_again_and_keeps_the_part(tmp_path, error):
    part = tmp_path / "model.bin.part"
    part.write_bytes(DATA[:100])
    net = FakeNet({URL: DATA})
    net.error[URL] = error
    with pytest.raises(SetupError, match=r"couldn't be downloaded .*set up again to retry"):
        _fetch(net, tmp_path / "model.bin")
    assert part.read_bytes() == DATA[:100]


@pytest.mark.parametrize(
    "pin",
    [
        download.Pin(URL, 10240, ""),  # a pin still to fill: never downloaded
        download.Pin(URL, 10240, "TO FILL"),
        download.Pin(URL, 0, "a" * 64),
        download.Pin(URL, 10240, "A" * 64),
        download.Pin("http://huggingface.co/x/model.bin", 10240, "a" * 64),
    ],
)
def test_nothing_is_downloaded_without_a_full_https_pin(tmp_path, pin):
    net = FakeNet({URL: DATA, pin.url: DATA})
    with pytest.raises(SetupError, match="no pinned size and SHA-256"):
        _fetch(net, tmp_path / "models" / "model.bin", pin=pin)
    assert net.asked == [] and not (tmp_path / "models").exists()


# ---- the lock ------------------------------------------------------------------------------------------------------


def test_the_shipped_lock_is_exact_pins_and_hashes_for_the_workers_packages():
    text = layout.LOCK.read_text(encoding="utf-8")
    pins = {p.name: p for p in lockfile.parse(text)}
    assert {"numpy", "faster-whisper", "demucs", "torch", "ctranslate2", "onnxruntime", "sphn"} <= set(pins)
    assert pins["torch"].version.endswith("+cpu")  # the CPU build, from PyTorch's index
    assert all(p.hashes for p in pins.values()) and len(pins) >= 30
    assert "# from https://download.pytorch.org/whl/cpu" in text  # uv's note of where torch came from
    header = text.splitlines()[1]
    for flag in ("--python-platform x86_64-pc-windows-msvc", "--python-version 3.14", "--torch-backend cpu"):
        assert flag in header, flag
    assert "--only-binary :all:" in header and "--generate-hashes" in header


def _tool():
    spec = importlib.util.spec_from_file_location("lock_worker", ROOT / "tools" / "lock_worker.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_the_lock_was_made_by_the_lock_tool_with_its_flags():
    t = _tool()
    header = layout.LOCK.read_text(encoding="utf-8").splitlines()[1].strip("# ").strip()
    # The lock was made when it lived in pomona/workersetup. Its bytes are how an installed worker is known to be
    # current (packages.py), so the move left it as it was; the tool's next run writes the new folder.
    assert header.replace("pomona/workersetup/", f"{Path(t.OUT).parent.as_posix()}/") == " ".join(t.args())
    assert t.args(upgrade=True)[-1] == "--upgrade" and (ROOT / t.IN).is_file() and (ROOT / t.OUT) == layout.LOCK
    listed = [ln for ln in (ROOT / t.IN).read_text().splitlines() if ln and not ln.startswith("#")]
    assert listed == ["numpy", "faster-whisper", "demucs", "torch"]


def test_the_lock_tool_needs_uv(monkeypatch, capsys):
    t = _tool()
    monkeypatch.setattr(t.shutil, "which", lambda n: None)
    assert t.main([]) == 2 and "uv is not on PATH" in capsys.readouterr().err
    calls = []
    monkeypatch.setattr(t.shutil, "which", lambda n: "/usr/bin/uv")
    monkeypatch.setattr(t.subprocess, "call", lambda a, cwd: calls.append((a, cwd)) or 0)
    assert t.main(["--upgrade"]) == 0 and calls == [(t.args(True), t.ROOT)]


H = "--hash=sha256:" + "ab" * 32


@pytest.mark.parametrize(
    "text, error",
    [
        (f"--index-url https://elsewhere.example/simple\nnumpy==2.5.5 {H}\n", "not an exact pin: --index-url"),
        (f"--trusted-host example.org\nnumpy==2.5.5 {H}\n", "not an exact pin"),
        (f"-r other.txt\nnumpy==2.5.5 {H}\n", "not an exact pin"),
        (f"numpy>=2.0 {H}\n", "not an exact pin"),
        (f"numpy @ https://elsewhere.example/numpy.whl {H}\n", "not an exact pin: numpy"),
        ("numpy==2.5.5\n", "numpy has no hash"),
        ("numpy==2.5.5 --hash=md5:abc\n", "only --hash=sha256"),
        (f"numpy==2.5.5 {H} ; sys_platform == 'win32'\n", "only --hash=sha256"),
        (f"numpy==2.5.5 \\\n    {H} \\\n", "ends with a backslash"),
        (f"numpy==2.5.5 \\\n\n    {H}\n", "ends with a backslash and nothing after it"),
        (f"numpy==2.5.5 {H}\nNumPy==2.5.5 {H}\n", "listed twice"),
        ("# nothing but comments\n", "lists no packages"),
    ],
)
def test_a_lock_that_could_send_pip_elsewhere_or_loosen_a_check_is_refused(text, error):
    with pytest.raises(lockfile.LockError, match=error):
        lockfile.parse(text)


def test_a_lock_in_uvs_layout_is_read():
    text = f"# made by uv\nnumpy==2.5.5 \\\n    {H} \\\n    --hash=sha256:{'cd' * 32}\n    # via demucs\n"
    text += f"torch==2.15.0+cpu {H}\n"
    assert lockfile.parse(text) == [
        lockfile.Pin("numpy", "2.5.5", ("ab" * 32, "cd" * 32)),
        lockfile.Pin("torch", "2.15.0+cpu", ("ab" * 32,)),
    ]


# ---- the real seams ------------------------------------------------------------------------------------------------


def test_a_program_runs_with_its_lines_relayed_and_its_code_returned():
    seen = []
    code = "import sys; print('one'); print(); print('two', file=sys.stderr); sys.exit(3)"
    # -u: a child's stdout is block-buffered into a pipe, so without it "two" (stderr) can arrive before "one"
    ran = seams.run([sys.executable, "-u", "-c", code], timeout=60, cancelled=lambda: False, on_line=seen.append)
    assert ran.code == 3 and ran.lines == ["one", "two"] and seen == ["one", "two"]


def test_a_program_gets_the_environment_given_and_nothing_to_read():
    code = "import os, sys; print(os.environ.get('POMONA_T')); print(repr(sys.stdin.read()))"
    env = {**__import__("os").environ, "POMONA_T": "given"}
    ran = seams.run([sys.executable, "-c", code], timeout=60, cancelled=lambda: False, env=env)
    assert ran.lines == ["given", "''"]


def test_a_cancelled_or_slow_program_is_stopped():
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        seams.run(sleeper, timeout=60, cancelled=lambda: time.monotonic() - t0 > 0.5)
    with pytest.raises(SetupError, match="took longer than 0 minutes and was stopped"):
        seams.run(sleeper, timeout=0.5, cancelled=lambda: False)
    assert time.monotonic() - t0 < 30


def test_a_program_that_isnt_there_says_so(tmp_path):
    with pytest.raises(SetupError, match=r"nothing\.exe could not be started"):
        seams.run([str(tmp_path / "nothing.exe")], timeout=5, cancelled=lambda: False)


def test_only_https_is_opened_and_with_the_headers_given(monkeypatch):
    asked = []
    monkeypatch.setattr(seams._OPENER, "open", lambda req, timeout: asked.append((req, timeout)) or Response(b"ok"))
    with pytest.raises(SetupError, match="only https addresses"):
        seams.open_url("http://huggingface.co/x", {}, 5)
    with pytest.raises(SetupError, match="only https addresses"):
        seams.open_url("file:///etc/passwd", {}, 5)
    assert asked == []
    r = seams.open_url("https://huggingface.co/x", {"User-Agent": "Pomona/test", "Range": "bytes=5-"}, 7)
    req, timeout = asked[0]
    assert r.read() == b"ok" and timeout == 7 and req.full_url == "https://huggingface.co/x"
    assert req.get_header("User-agent") == "Pomona/test" and req.get_header("Range") == "bytes=5-"


def test_a_redirect_is_followed_only_to_https():
    h = seams._HttpsOnly()
    req = urllib.request.Request("https://huggingface.co/x/resolve/abc/model.bin")
    msg = __import__("http.client", fromlist=["HTTPMessage"]).HTTPMessage()
    for bad in ("http://cdn.example/model.bin", "ftp://cdn.example/model.bin"):
        with pytest.raises(urllib.error.URLError, match="refused a redirect"):
            h.redirect_request(req, None, 302, "Found", msg, bad)
    nxt = h.redirect_request(req, None, 302, "Found", msg, "https://cdn.example/model.bin")
    assert nxt.full_url == "https://cdn.example/model.bin"
    assert any(isinstance(x, seams._HttpsOnly) for x in seams._OPENER.handlers)


def test_the_default_seams_are_the_real_ones():
    s = Seams()
    assert s.run is seams.run and s.open_url is seams.open_url and s.ping.__name__ == "ping"
    assert s.which("definitely-not-a-program-here") is None and isinstance(s.environ, dict)
    assert json.loads(json.dumps(dict(s.environ)))  # a plain copy, not the live os.environ
