"""Send Pomona a request through its automation inbox and wait for the answer (see pomona/inbox.py).

For scripts and agents that can read and write Pomona's data folder but can't reach its local API, e.g. a shell in a
VM where the folder is shared. The inbox must be switched on in Pomona's Settings ("Accept automation requests").

    python tools/pomona_inbox.py --data <Pomona data folder> status
    python tools/pomona_inbox.py --data <folder> preview '{"folder": "C:\\\\Music\\\\Some Album"}'
    python tools/pomona_inbox.py --data <folder> send '{"folder": "...", "files": ["01 Song.mp3"]}' --wait 900

Paths in the body are paths on the PC running Pomona. Prints the answer as JSON; the exit code is 0 when the job
ended done with PASS (or a status or cancel was answered), 1 when it was refused, failed or didn't PASS, 2 on timeout.
"""

import argparse
import json
import secrets
import sys
import time
from pathlib import Path


def request(data: Path, kind: str, body: dict, wait: float = 600.0, poll: float = 1.0, rid: str | None = None) -> dict:
    """Drop one request and return the last answer: the job's end, or "refused",
    or the latest one when wait runs out."""
    port = json.loads((data / "app.port").read_text(encoding="utf-8"))
    rid = rid or f"{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
    inbox, outbox = data / "automation" / "inbox", data / "automation" / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    req = {"token": port["token"], "id": rid, "kind": kind, "body": body, "created": time.time()}
    tmp = inbox / f".{rid}.tmp"
    tmp.write_text(json.dumps(req), encoding="utf-8")
    tmp.replace(inbox / f"{rid}.json")  # appears whole: the inbox reads only *.json
    answer, deadline = None, time.time() + wait
    while time.time() < deadline:
        f = outbox / f"{rid}.json"
        if f.exists():
            try:
                answer = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass  # caught mid-write on a share: read it again next time
            if answer and answer.get("state") != "accepted":
                return answer
        time.sleep(poll)
    return answer or {"state": "timeout", "id": rid, "error": "no answer: is Pomona open with the inbox switched on?"}


def ok(answer: dict) -> bool:
    if answer.get("kind") in ("status", "cancel"):
        return answer.get("state") == "done"
    return answer.get("state") == "done" and (answer.get("job") or {}).get("verdict") == "PASS"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", required=True, type=Path, help="Pomona's data folder (holds app.port)")
    ap.add_argument(
        "kind", help="status, cancel, or a job: preview, send, replace, remove, refresh, flag_explicit, fix_covers"
    )
    ap.add_argument("body", nargs="?", default="{}", help="the request body as JSON")
    ap.add_argument("--wait", type=float, default=600.0, help="seconds to wait for the answer (default 600)")
    a = ap.parse_args(argv)
    answer = request(a.data, a.kind, json.loads(a.body), wait=a.wait)
    print(json.dumps(answer, indent=2, ensure_ascii=False))
    if answer.get("state") == "timeout":
        return 2
    return 0 if ok(answer) else 1


if __name__ == "__main__":
    sys.exit(main())
