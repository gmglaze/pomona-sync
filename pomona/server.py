"""Local API (127.0.0.1 only) shared by the desktop window, the command line and, later, the background service.
Every /api call needs the session token (header X-Token, or ?t= for images), so web pages can't drive it. The token
is never in a page: the window gets it in its URL fragment (#t=, which no request carries), scripts read it from
app.port."""
import gzip, json, logging, mimetypes, os, re, secrets, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, jobs, library

log = logging.getLogger("pomona")

UI = Path(__file__).resolve().parent / "ui"
MAX_BODY = 1 << 20          # 1 MB: the largest request the window ever sends is a list of paths
# Sent with every response (contract C6). Scripts only from the app's own files: no inline script, no on...=
# handlers, no eval, so markup that slips into a page (a tag value, a file name) can't run. Images from the app or
# data: URLs (the review sheet's cover). Inline style attributes stay allowed: the UI sets row positions, bar widths
# and theme swatches with them, and a style can't run code. frame-ancestors stops another page framing the window.
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; "
       "base-uri 'self'; frame-ancestors 'none'")
SECURITY_HEADERS = {"Content-Security-Policy": CSP, "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer"}



class App:
    def __init__(self, fake=False, watch=True):
        self.token = secrets.token_urlsafe(24)
        self.fetcher = library.ArtFetcher() if not fake else None
        self.jobs = jobs.Manager(art=self.fetcher, fake_device=fake, wait_for_device=True, keep_queue=True)
        self.window = None          # set by the desktop shell (pywebview) for native dialogs
        self.updater = None         # set by the desktop shell: updates from GitHub Releases
        self.on_theme = None        # set by the desktop shell: recolours the title bar when the theme changes
        self.pending = []           # paths handed over by a second launch or a drop
        self.fake = fake
        if watch: self.jobs.watch()

    # ---- actions ---------------------------------------------------------------------------------------
    def status(self):
        s = self.jobs.snapshot or {}
        active = [j.view() for j in self.jobs.list_jobs() if j.state in jobs.ACTIVE]
        pend, self.pending = self.pending, []
        from .updater import current_version
        return {"version": current_version(), "device": self.jobs.device, "itunes_running": jobs.itunes_running(),
                "rules_problem": config.rules_problem(),
                "snapshot": {k: s.get(k) for k in ("taken", "stats", "device", "space", "anchor")} if s else None,
                "active": active, "pending_paths": pend, "fake": self.fake,
                "update": self.updater.view() if self.updater else None}

    def library(self):
        s = self.jobs.snapshot or {"songs": [], "albums": []}
        return {"taken": s.get("taken"), "songs": s["songs"], "albums": s["albums"], "stats": s.get("stats")}

    def art_file(self, token, size=0):
        """Cover for an artwork token (360 px, cached); size 40..120 gives a small square thumbnail for list rows."""
        safe = re.sub(r'[^0-9A-Za-z_-]', '', token)
        if size:
            size = max(40, min(120, int(size)))
            small = config.ART / f"{safe}_s{size}.jpg"
            if small.exists(): return small
        cached = config.ART / f"{safe}.jpg"
        if not cached.exists():
            if not self.fetcher or not self.jobs.device.get("connected"): return None
            rel = ((self.jobs.snapshot or {}).get("art_paths") or {}).get(token)
            got = self.fetcher.get(token, rel)
            if not got: return None
            cached = got
        if not size: return cached
        try:
            small.write_bytes(library._thumb(cached.read_bytes(), size, quality=80)); return small
        except Exception:
            return cached

    def submit(self, kind, body):
        J = jobs.Job
        what = Path(body.get("folder") or "").name
        if body.get("files"):
            n = len(body["files"]); what = f"{n} song{'s' if n != 1 else ''} from {what}"
        if kind == "preview":
            j = J("preview", f"Check {what}", body, device=False)
        elif kind == "send":
            j = J("send", f"Send {what}", body)
        elif kind == "replace":
            j = J("replace", f"Replace a track with {Path(body['file']).name}", body)
        elif kind == "remove":
            n = len(body["ids"]); j = J("remove", f"Remove {n} track{'s' if n != 1 else ''}", body)
        elif kind == "refresh":
            j = J("refresh", "Read the iPod's library", {})
        elif kind == "flag_explicit":
            j = J("flag_explicit", "Flag explicit and clean songs on the iPod", body)
        elif kind == "fix_covers":
            if body.get("images"):
                n = len(body["images"]); j = J("fix_covers", f"Set the cover of {n} song{'s' if n != 1 else ''} from {Path(next(iter(body['images'].values()))).name}", body)
            else:
                n = len(body.get("ids") or []); j = J("fix_covers", f"Find covers for {n or 'all'} song{'s' if n != 1 else ''} without one", body)
        else:
            raise ValueError(kind)
        return self.jobs.submit(j).view()

    def resolve(self, names):
        """Browser drops give names only: find those folders/files under the library roots."""
        roots = [Path(r) for r in config.rules().get("library_roots") or [Path.home() / "Music"]]
        out = []
        for n in names:
            hit = next((str(r / n) for r in roots if (r / n).exists()), None)
            out.append({"name": n, "path": hit})
        return out

    def pick(self, kind):
        if not self.window: return None
        import webview
        FD = getattr(webview, "FileDialog", None)
        folder = FD.FOLDER if FD else webview.FOLDER_DIALOG
        opener = FD.OPEN if FD else webview.OPEN_DIALOG
        if kind == "folder":
            r = self.window.create_file_dialog(folder)
        elif kind == "image":
            r = self.window.create_file_dialog(opener, file_types=("Images (*.jpg;*.jpeg;*.png)",))
        elif kind == "files":
            r = self.window.create_file_dialog(opener, allow_multiple=True, file_types=("MP3 files (*.mp3)",))
            return list(r) if r else None
        else:
            r = self.window.create_file_dialog(opener, file_types=("MP3 files (*.mp3)",))
        return r[0] if r else None


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "Pomona"

        def log_message(self, *a):   # quiet
            pass

        def _send(self, code, body=b"", ctype="application/json", gz=False, cache=False):
            if isinstance(body, (dict, list)): body = json.dumps(body, default=str).encode()
            if gz and "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 2048:
                body = gzip.compress(body, 5); self.send_response(code); self.send_header("Content-Encoding", "gzip")
            else:
                self.send_response(code)
            self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            for k, v in SECURITY_HEADERS.items(): self.send_header(k, v)
            self.end_headers(); self.wfile.write(body)

        def _origins(self):
            port = self.server.server_address[1]
            return {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _host_ok(self):
            """Only requests addressed to this server by its own name: a web page that rebinds its own domain to
            127.0.0.1 (DNS rebinding) still sends its domain as Host, so it is refused before it reads anything."""
            return (self.headers.get("Host") or "").lower() in self._origins()

        def _origin_ok(self):
            """A POST from a page must come from the window itself (no Origin: the command line and scripts)."""
            o = self.headers.get("Origin")
            return o is None or o.lower() in {f"http://{h}" for h in self._origins()}

        def _authed(self, q):
            return secrets.compare_digest(self.headers.get("X-Token") or (q.get("t") or [""])[0], app.token)

        def do_GET(self):
            self._timed(self._get)

        def do_POST(self):
            self._timed(self._post)

        def _timed(self, fn):
            t0 = time.time()
            try:
                fn()
            finally:
                dt = time.time() - t0
                if dt > 1.0: log.info("slow request %s %s: %.1f s", self.command, urlparse(self.path).path, dt)

        def _get(self):
            u = urlparse(self.path); q = parse_qs(u.query)
            if not self._host_ok(): return self._send(421, {"error": "wrong host"})
            if u.path in ("/", "/index.html"):
                html = (UI / "index.html").read_text(encoding="utf-8")      # never the token (contract C6)
                html = html.replace('<html lang="en">', f'<html lang="en" data-theme="{config.theme()}">')
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            if u.path.startswith("/static/"):
                f = (UI / u.path[len("/static/"):]).resolve()
                if UI in f.parents and f.is_file():
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream", gz=True)
                return self._send(404, {"error": "not found"})
            if not u.path.startswith("/api/"): return self._send(404, {"error": "not found"})
            if not self._authed(q): return self._send(403, {"error": "forbidden"})
            try:
                if u.path == "/api/status": return self._send(200, app.status())
                if u.path == "/api/library": return self._send(200, app.library(), gz=True)
                if u.path == "/api/settings": return self._send(200, {"settings": config.settings(), "rules": config.rule_switches()})
                if u.path.startswith("/api/art/"):
                    size = int((q.get("s") or ["0"])[0] or 0)
                    f = app.art_file(u.path.rsplit("/", 1)[1], size)
                    return self._send(200, f.read_bytes(), "image/jpeg", cache=True) if f else self._send(404, {"error": "no cover"})
                if u.path == "/api/jobs":
                    return self._send(200, [j.view() for j in reversed(app.jobs.list_jobs())][:50])
                m = re.fullmatch(r"/api/jobs/(\d+)", u.path)
                if m:
                    j = app.jobs.get_job(int(m.group(1)))
                    return self._send(200, j.view(full=True)) if j else self._send(404, {"error": "no such job"})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
            return self._send(404, {"error": "not found"})

        def _post(self):
            u = urlparse(self.path)
            if not self._host_ok(): return self._send(421, {"error": "wrong host"})
            if not self._origin_ok(): return self._send(403, {"error": "forbidden origin"})
            if not self._authed({}): return self._send(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                self.close_connection = True
                return self._send(413 if n > MAX_BODY else 400, {"error": "request body too large" if n > MAX_BODY else "bad length"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                kind = u.path[len("/api/"):]
                if kind == "settings":
                    config.save_settings(body.get("settings", {}))
                    if body.get("settings", {}).get("theme") and app.on_theme:
                        try: app.on_theme(body["settings"]["theme"])
                        except Exception: pass
                    if body.get("rules"): config.save_rule_switches(body["rules"])
                    if app.updater and ({"update_channel", "update_minutes"} & set(body.get("settings", {}))): app.updater.check_soon()
                    return self._send(200, {"settings": config.settings(), "rules": config.rule_switches()})
                if kind in ("preview", "send", "replace", "remove", "refresh", "flag_explicit", "fix_covers"):
                    return self._send(200, app.submit(kind, body))
                if kind == "cancel": return self._send(200, {"ok": app.jobs.cancel(int(body["id"]))})
                if kind == "update":
                    if not app.updater: return self._send(200, {"result": "updates are off in this mode"})
                    if body.get("action") == "apply": return self._send(200, {"result": app.updater.apply()})
                    app.updater.check_soon(); return self._send(200, {"result": "checking"})
                if kind == "resolve": return self._send(200, app.resolve(body.get("names", [])))
                if kind == "pick": return self._send(200, {"path": app.pick(body.get("kind", "folder"))})
                if kind == "open":
                    app.pending.extend(body.get("paths", [])); return self._send(200, {"ok": True})
                if kind == "reveal":
                    p = Path(body["path"])
                    if os.name == "nt" and p.exists():
                        import subprocess; subprocess.Popen(["explorer", "/select,", str(p)])
                    return self._send(200, {"ok": True})
            except Exception as e:
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
            return self._send(404, {"error": "not found"})
    return H


def serve(app: App, port: int = 0) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True, name="http").start()
    from .core import fsutil
    fsutil.atomic_write_json(config.DATA / "app.port", {"port": httpd.server_address[1], "token": app.token, "pid": os.getpid()})
    return httpd
