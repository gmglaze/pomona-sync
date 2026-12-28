"""Synthetic evidence for the explicit pipeline's tests: made-up lyrics (invented words and masked tokens such as
"f***", never real lyrics), a sung timeline built from them, and ASR reads shaped as the worker returns them
(protocol.Read), with each word as its key, label and mask, never as text.

  ref = lyrics(["alba brio cello", "dune f*** ember"])       S2: the masked map and the alignment tokens
  tl = sing(ref_lines)                                          (time, word, p) for every word, 0.5 s apart
  reads = full_pass("base0", tl, 200) + full_pass("base8", tl, 200, start=8)
  al = align.align(ref.tokens, reads, POL, SALT)
"""

from pomona.plugins.explicit_content.explicit import align, policy, reconcile, reference

SALT = "test-salt"
POL = policy.load({})
WORDS = [
    *("alba", "brio", "cello", "dune", "ember", "fable", "gleam", "harbor", "isle", "jade", "kite", "lumen", "mosaic"),
    *("nimbus", "opal", "prism", "quill", "rune", "sable", "tidal", "umber", "vale", "wisp", "yarrow", "zephyr"),
    *("amber", "birch", "coral", "delta", "fjord", "grove", "heron", "indigo", "juniper", "kelp", "lotus", "marble"),
]


def word(t0, w, p=0.9, length=0.3):
    """One heard word as the worker returns it: its key, and for a listed word its label and mask."""
    n = policy.norm(w)
    hit = POL.classify(n)
    label = hit[0] if hit else None
    return {
        "t0": round(t0, 3),
        "t1": round(t0 + length, 3),
        "p": p,
        "k": policy.token_key(n, label, SALT),
        "label": label,
        "m": policy.mask(n) if label else None,
    }


def lyrics(lines):
    return reference.from_lines(lines, POL, SALT)


def sing(lines, start=10.0, gap=0.5, stanza_gap=3.0):
    """The timeline of a performance of these lines: [(t0, word)], gap apart, a pause between stanzas."""
    out, t = [], start
    for line in lines:
        if not line.strip():
            t += stanza_gap
            continue
        for w in line.split():
            out.append((round(t, 3), w))
            t += gap
    return out


def full_pass(name, tl, duration, start=0.0, win=20.0, step=16.0, model="base", hear=None, p=0.9):
    """A full ASR pass over the timeline: windows win long, step apart, from start. hear(win, t0, w) may return
    another (word, p) for what this window heard there, or None for nothing heard."""
    reads, s = [], start
    while s < duration:
        a, b = s, min(duration, s + win)
        ws = []
        for t0, w in tl:
            if a <= t0 < b:
                got = hear((a, b), t0, w) if hear else (w, p)
                if got:
                    ws.append(word(t0, got[0], got[1]))
        reads.append({"pass": name, "model": model, "win": [a, b], "words": ws})
        s += step
    return reads


def window_reads(windows, tl, hear=None, p=0.9, model="small"):
    """Targeted re-reads of the timeline over the given windows."""
    reads = []
    for a, b in windows:
        ws = []
        for t0, w in tl:
            if a <= t0 < b:
                got = hear((a, b), t0, w) if hear else (w, p)
                if got:
                    ws.append(word(t0, got[0], got[1]))
        reads.append({"pass": "small", "model": model, "win": [a, b], "words": ws})
    return reads


def run(lines, heard_full, duration, heard_small=None, apple=None, lyrics_found=True):
    """S4 and S5 over two full passes (and targeted re-reads if heard_small is given): (candidates, unplaced, al)."""
    ref = lyrics(lines) if lyrics_found else reference.Reference(reference._empty("no published lyrics found"))
    tl = sing(lines)
    reads = full_pass("base0", tl, duration, hear=heard_full) + full_pass("base8", tl, duration, 8, hear=heard_full)
    al = align.align(ref.tokens, reads, POL, SALT) if ref.usable else None
    if heard_small is not None:
        said = [c for c in policy.CLASSES if ref.lyrics["totals"].get(c)] if ref.usable else []  # as the pipeline
        reads += window_reads(reconcile.targets(reads, al, POL, duration, said=said), tl, hear=heard_small)
        al = align.align(ref.tokens, reads, POL, SALT) if ref.usable else None
    cands, unplaced = reconcile.reconcile(reads, al, ref.lyrics, apple, POL, duration)
    return cands, unplaced, al


def time_of(lines, line_no, word_no):
    """When the timeline sings word word_no (from 0) of non-blank line line_no (from 0)."""
    tl, n = sing(lines), 0
    for i, line in enumerate(x for x in lines if x.strip()):
        k = len(line.split())
        if i == line_no:
            return tl[n + word_no][0]
        n += k
    raise IndexError(line_no)


# ---- a fake audio worker: the protocol without any ML ---------------------------------------------------------------

FAKE_WORKER = r'''
"""A stand-in for tools/explicit_worker.py: answers each op from what the test put in FAKE_WORKER_DATA (a JSON file),
and misbehaves on purpose when FAKE_WORKER_MODE says so."""
import json, os, shutil, sys, time
from pathlib import Path

req = json.loads(sys.stdin.buffer.read().decode("utf-8"))
op, mode = req.get("op"), os.environ.get("FAKE_WORKER_MODE", "ok")
data = json.loads(Path(os.environ["FAKE_WORKER_DATA"]).read_text()) if os.environ.get("FAKE_WORKER_DATA") else {}
log = os.environ.get("FAKE_WORKER_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({k: v for k, v in req.items() if k != "words"}) + "\n")


def answer(obj):
    print(json.dumps({"protocol": 1, "op": op, **obj}), flush=True)


print("a library talking on stdout", flush=True)
print(json.dumps({"progress": f"{op} started"}), file=sys.stderr, flush=True)
print("a warning a library printed", file=sys.stderr, flush=True)
if mode == "crash":
    print("Traceback (most recent call last):\nImportError: no module named torch", file=sys.stderr)
    sys.exit(3)
if mode == "slow":
    time.sleep(30)
if mode == "error":
    answer({"ok": False, "error": "RuntimeError: no faster-whisper model in the model folder"})
    sys.exit(1)
if mode == "wrong_op":
    op = "render"
    answer({"ok": True})
    sys.exit(0)
if op == "ping":
    answer({"ok": True, "worker": "fake", "python": "3.12.1", "packages": {"numpy": "2.0", "torch": None},
            "ffmpeg": True, "models": {"faster-whisper-base": True}, "ready": True, "missing": []})
elif op == "language":
    answer({"ok": True, "languages": data.get("languages", [["en", 0.99]])})
elif op == "asr":
    passes = req["passes"]
    reads = [r for r in data.get("reads", []) if any(r["pass"] == p["name"] for p in passes)]
    if mode == "text":
        reads = [{"pass": "base0", "model": "base", "win": [0, 20], "words": [
            {"t0": 1.0, "t1": 1.2, "p": 0.9, "k": "hello", "label": None, "m": None}]}]
    answer({"ok": True, "duration": data.get("duration", 30.0), "reads": reads})
elif op == "locate":
    items = [{"id": it["id"], "vocal_share": data.get("vocal_share", 0.1), "shares": {"vocals": 0.1, "drums": 0.9},
              "onset_found": True, "t0": round(it["t0"] - 0.2, 3), "t1": round(it["t1"] + 0.07, 3),
              "onset_shift_ms": -155, "local_peak": 0.5} for it in req["items"]]
    if req.get("donor"):  # each word gets the donors the test gave
        for it in items:
            it["donors"] = data.get("donors", [])
    answer({"ok": True, "ceiling": 0.9, "items": items})
elif op == "probes":
    out = Path(req["out_dir"])
    items = []
    for it in req["items"]:
        got = []
        for r in it["renders"]:
            name = f"{it['id']}_{r['name']}.mp3" if mode != "bad_probe" else "../escape.mp3"
            if mode != "bad_probe":
                (out / name).write_bytes(b"ID3 probe")
            got.append({"name": r["name"], "file": name, "peak": 0.5, "over": False})
            if r.get("tech") in data.get("donor_db", {}):  # how loud a replacement's source was, as the test says
                got[-1]["donor_db"] = data["donor_db"][r.get("tech")]
        items.append({"id": it["id"], "probes": got})
    answer({"ok": True, "items": items})
elif op == "render":
    shutil.copyfile(req["file"], req["out"])
    ok = mode != "bad_render"
    answer({"ok": True, "out": req["out"], "verify": {"identity": ok, "edited_fraction": 0.004, "decode_ok": True,
            "lag": 0, "duration_in": 30.0, "duration_out": 30.0, "limiter": [],
            "techniques": sorted({e["tech"] for e in req.get("edits", [])})}})
else:
    answer({"ok": False, "error": f"unknown op {op}"})
'''


def install_fake_worker(tmp_path, monkeypatch, data=None, mode="ok", on=True):
    """Write the fake worker, point Settings at it (with this test's Python) and return the request log's path."""
    import json
    import sys

    from pomona import config

    script = tmp_path / "worker" / "fake_worker.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(FAKE_WORKER, encoding="utf-8")
    models = tmp_path / "models"
    models.mkdir(exist_ok=True)
    data_file = tmp_path / "worker" / "data.json"
    data_file.write_text(json.dumps(data or {}), encoding="utf-8")
    log = tmp_path / "worker" / "requests.jsonl"
    monkeypatch.setenv("FAKE_WORKER_DATA", str(data_file))
    monkeypatch.setenv("FAKE_WORKER_MODE", mode)
    monkeypatch.setenv("FAKE_WORKER_LOG", str(log))
    config.save_settings(
        {
            "explicit_scan": on,
            "explicit_python": sys.executable,
            "explicit_worker": str(script),
            "explicit_models": str(models),
        }
    )
    return log
