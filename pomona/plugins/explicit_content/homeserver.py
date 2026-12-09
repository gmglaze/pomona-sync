"""Set up a home server (Settings, Explicit content): the setup folder Pomona makes for the server, and Find the server.

The setup folder holds what tools/server/setup_scan_service.ps1 needs, in the same places as in the repository, with
Setup.cmd beside them (double-click it there: Windows asks for an administrator's yes, then the script runs with -Kit)
and this PC's token for the server, made and saved here when there is none. Nothing has to be copied back: the script
takes the token, and removes the folder's copy once the service answers (8 Dec 2026: the manual setup took a clone
of the repository, a hand-made account, a firewall rule typed in and the token pasted back).

Find the server looks for the scan service on the home network: every address of this PC's own /24 networks in the
private ranges, at the service's port. Each is asked first without the token, and only one that answers as the service
does (401, "unauthorized") is then asked with it. What it finds is offered as the address to keep: the one that
answered, then a Meshnet address the service lists (100.64.0.0/10, scan_service.own_addresses), so scans reach it from
away too (explicit/worker.server_addresses)."""

from __future__ import annotations

import concurrent.futures
import contextlib
import datetime
import http.client
import ipaddress
import json
import secrets
import socket
from collections.abc import Callable, Iterable
from pathlib import Path

from ... import __version__, config
from ...core import fsutil
from ...core.models import JSONObject
from .explicit import service, worker

KIT_NAME = "Pomona scan server setup"
MARK = "pomona-setup-folder.json"  # a folder with it is one Pomona made, which making it again may write over
TOKEN_NAME = "token.txt"
PKG = Path(__file__).resolve().parent
ROOT = PKG.parents[2]  # the repository, when Pomona runs from source
# (where in the setup folder, where in the repository, where the built app carries it beside this module: the plugin's
# `shipped` files put them there)
FILES = (
    ("Setup.cmd", "tools/server/kit/Setup.cmd", "serverkit/Setup.cmd"),
    ("Read me first.html", "tools/server/kit/README.html", "serverkit/README.html"),
    ("tools/server/setup_scan_service.ps1", "tools/server/setup_scan_service.ps1", "serverkit/setup_scan_service.ps1"),
    (
        "tools/server/scan_service_status.ps1",
        "tools/server/scan_service_status.ps1",
        "serverkit/scan_service_status.ps1",
    ),
    ("tools/server/fetch_models.py", "tools/server/fetch_models.py", "serverkit/fetch_models.py"),
    ("tools/scan_service.py", "tools/scan_service.py", "serverkit/scan_service.py"),
    ("tools/explicit_worker.py", "tools/explicit_worker.py", "workersetup/explicit_worker.py"),
    (
        "pomona/plugins/explicit_content/workersetup/worker-lock.txt",
        "pomona/plugins/explicit_content/workersetup/worker-lock.txt",
        "workersetup/worker-lock.txt",
    ),
    (
        "pomona/plugins/explicit_content/workersetup/models.py",
        "pomona/plugins/explicit_content/workersetup/models.py",
        "serverkit/models.py",
    ),
)
CRLF = (".cmd",)  # written with Windows line ends whatever the copy it came from has

PROBE_S = 0.6  # a connection or an answer slower than this counts as nobody there
PROBE_THREADS = 64
MAX_NETWORKS = 4
MESHNET = ipaddress.ip_network("100.64.0.0/10")
_PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


# ---- the setup folder ----------------------------------------------------------------------------------------------
def source(repo: str, built: str) -> Path:
    """A file the setup folder takes: the built app's copy beside this module, else the repository's."""
    here = PKG / built
    return here if here.is_file() else ROOT / repo


def downloads() -> Path:
    """Where the setup folder goes when the window names no folder: the Downloads folder, else the home folder."""
    d = Path.home() / "Downloads"
    return d if d.is_dir() else Path.home()


def _folder(parent: Path) -> Path:
    """The setup folder in parent: Pomona's own from an earlier time (written over), else a name not taken."""
    for n in range(1, 10):
        f = parent / (KIT_NAME if n == 1 else f"{KIT_NAME} ({n})")
        if not f.exists() or (f / MARK).is_file():
            return f
    raise ValueError(f"{parent} has {KIT_NAME} folders 1 to 9 already: remove some, or choose another folder")


def make(parent: Path | None = None) -> JSONObject:
    """POST server_kit: the setup folder made in parent (Downloads when None); {"folder", "token_new"}. The token is
    the one saved for the server, so a server set up before keeps working; with none, a new one is made and saved."""
    tok, new = service.server_token(), False
    if not tok:
        tok, new = secrets.token_urlsafe(48), True
        service.save_server_token(tok)
    parent = parent if parent is not None else downloads()
    if not parent.is_dir():
        raise ValueError(f"{parent} isn't a folder")
    folder = _folder(parent)
    missing = [repo for _, repo, built in FILES if not source(repo, built).is_file()]
    if missing:
        raise OSError(f"this Pomona lacks {', '.join(missing)}: install it again")
    for where, repo, built in FILES:
        data = source(repo, built).read_bytes()
        if where.endswith(CRLF):
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        dest = folder / where
        dest.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_bytes(dest, data)
    fsutil.atomic_write_bytes(folder / TOKEN_NAME, tok.encode("ascii"))
    made = {"made": datetime.datetime.now().isoformat(timespec="seconds"), "pomona": __version__}
    fsutil.atomic_write_bytes(folder / MARK, json.dumps(made, indent=1).encode("utf-8"))
    return {"folder": str(folder), "token_new": new}


# ---- Find the server -----------------------------------------------------------------------------------------------
def own_ipv4() -> list[str]:
    """This PC's IPv4 addresses: its name's, and the one its traffic leaves by (a UDP socket's, nothing sent)."""
    found: list[str] = []
    with contextlib.suppress(OSError):
        found += [str(i[4][0]) for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET: no packet goes anywhere for a UDP connect
            found.append(str(s.getsockname()[0]))
    except OSError:
        pass
    return list(dict.fromkeys(found))


def networks(ips: Iterable[str]) -> list[ipaddress.IPv4Network]:
    """The /24 networks of the private addresses among ips (the home network), at most MAX_NETWORKS."""
    out: list[ipaddress.IPv4Network] = []
    for ip in ips:
        try:
            a = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        net = ipaddress.ip_network(f"{a}/24", strict=False)
        if any(a in p for p in _PRIVATE) and net not in out and isinstance(net, ipaddress.IPv4Network):
            out.append(net)
    return out[:MAX_NETWORKS]


def candidates(configured: str, ips: Iterable[str]) -> list[tuple[str, int]]:
    """Where to look: the addresses Settings have, then every host of this PC's home networks at the service's port."""
    out: list[tuple[str, int]] = []
    with contextlib.suppress(ValueError):
        out += worker.server_addresses(configured) if configured.strip() else []
    for net in networks(ips):
        out += [(str(h), worker.SERVER_PORT) for h in net.hosts()]
    return list(dict.fromkeys(out))


def _get(host: str, port: int, token: str | None) -> tuple[int, object] | None:
    """GET /v1/health: (status, its JSON) or None when nothing answers as a web service there."""
    c = http.client.HTTPConnection(host, port, timeout=PROBE_S)
    try:
        c.request("GET", "/v1/health", headers={"Authorization": f"Bearer {token}"} if token else {})
        r = c.getresponse()
        body = r.read(64 << 10)
        try:
            return r.status, json.loads(body)
        except ValueError:
            return r.status, None
    except OSError, http.client.HTTPException:
        return None
    finally:
        c.close()


def _shown(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def probe(host: str, port: int, token: str) -> JSONObject | None:
    """The scan service at host:port, if it is one: {"address", "service", "worker", "addresses"}, or {"address",
    "wrong_token": True} when it is one that has another token. The token is sent only to one that first refused a
    request without it as the service does."""
    first = _get(host, port, None)
    if first is None or first[0] != 401 or not isinstance(first[1], dict) or first[1].get("code") != "unauthorized":
        return None
    got = _get(host, port, token)
    if got is None:
        return None
    status, body = got
    if status == 401:
        return {"address": _shown(host, port), "wrong_token": True}
    if status != 200 or not isinstance(body, dict) or "service" not in body or "protocol" not in body:
        return None
    listed = body.get("addresses")
    return {
        "address": _shown(host, port),
        "service": str(body.get("service"))[:20],
        "worker": str(body.get("worker"))[:20],
        "addresses": [str(a)[:45] for a in listed[:16]] if isinstance(listed, list) else [],
    }


def suggest(hit: JSONObject) -> str:
    """The address to keep for a server found: where it answered, then a Meshnet address it lists, at its port."""
    port = int(str(hit["address"]).rsplit(":", 1)[1])
    out = [str(hit["address"])]
    listed = hit.get("addresses")
    for a in listed if isinstance(listed, list) else []:
        try:
            ip = ipaddress.ip_address(str(a))
        except ValueError:
            continue
        shown = _shown(str(ip), port)
        if ip in MESHNET and shown not in out:
            out.append(shown)
    return ", ".join(out)


def find(
    configured: str | None = None,
    token: str | None = None,
    ips: Iterable[str] | None = None,
    look: Callable[[str, int, str], JSONObject | None] = probe,
) -> JSONObject:
    """POST find_server: {"found": [what probe says, for each that answered], "suggested": the address to keep for
    the first with this PC's token, or "", "searched": how many addresses were asked, "networks": [...]}."""
    settings = config.settings()
    configured = str(settings.get("explicit_server") or "") if configured is None else configured
    token = service.server_token() if token is None else token
    if not token:
        raise ValueError("no token is saved for the server: make the setup folder first (or paste the server's token)")
    mine = own_ipv4() if ips is None else list(ips)
    where = candidates(configured, mine)
    with concurrent.futures.ThreadPoolExecutor(PROBE_THREADS) as pool:
        hits = [h for h in pool.map(lambda hp: look(hp[0], hp[1], token), where) if h is not None]
    good = [h for h in hits if not h.get("wrong_token")]
    return {
        "found": hits,
        "suggested": suggest(good[0]) if good else "",
        "searched": len(where),
        "networks": [str(n) for n in networks(mine)],
    }
