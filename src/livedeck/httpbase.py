"""A small localhost HTTP server: static files, JSON GET/POST routes, and a long-poll revision counter so the
browser redraws the instant something changed (no WebSocket, no dependency).

It listens on 127.0.0.1 only.  Two kinds of request are served:

* **local**: a browser on this Mac; ``Host`` is a loopback name and no Tailscale identity header is present;
* **tailnet**: another device reaching this Mac through ``tailscale serve`` (``https://<node>.ts.net:8781/`` ->
  ``http://127.0.0.1:8781``).  ``Host`` is this node's MagicDNS name and Tailscale adds ``Tailscale-User-Login``,
  which must be this node's owner (the apps-dashboard's check).

Anything else (a foreign ``Host`` from DNS rebinding, another tailnet user) gets 403."""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

mimetypes.add_type("font/ttf", ".ttf")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("image/svg+xml", ".svg")


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Revision:
    """A counter the server bumps on every change; ``wait`` blocks until it moves (long poll)."""

    def __init__(self):
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.rev = 1
        self.messages: list[dict] = []

    def bump(self, message: str | None = None, kind: str = "info") -> int:
        with self.cond:
            self.rev += 1
            if message:
                self.messages.append({"rev": self.rev, "text": message, "kind": kind, "at": time.time()})
                self.messages = self.messages[-40:]
            self.cond.notify_all()
            return self.rev

    def wait(self, rev: int, timeout: float = 25.0) -> int:
        with self.cond:
            self.cond.wait_for(lambda: self.rev != rev, timeout=timeout)
            return self.rev


LOOPBACK = {"127.0.0.1", "localhost", "::1"}
TAILSCALE = ("/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")


class Tailnet:
    """This node's MagicDNS name and owner login, from ``tailscale status --json``: read on the first request that
    is not local, and again every 30 s until found (``owner`` and ``names`` given fix them, as in the tests)."""

    def __init__(self, owner: str | None = None, names=()):
        self._fixed = owner is not None
        self._owner = owner
        self._names = {n.lower().rstrip(".") for n in names if n}
        self._checked: float | None = None
        self._lock = threading.Lock()

    def _read(self) -> tuple[str | None, str | None]:
        exe = next((c for c in TAILSCALE if os.access(c, os.X_OK)), None)
        if exe is None:
            return None, None
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5).stdout
            data = json.loads(out)
            me = data["Self"]
            dns = (me.get("DNSName") or "").rstrip(".").lower() or None
            return dns, data.get("User", {}).get(str(me.get("UserID")), {}).get("LoginName")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            return None, None

    def _refresh(self) -> None:
        with self._lock:
            if self._fixed or (self._owner and self._names):
                return
            if self._checked is not None and time.monotonic() - self._checked < 30:
                return
            self._checked = time.monotonic()
            dns, login = self._read()
            if dns and login:
                self._names.add(dns)
                self._owner = login
            else:
                sys.stderr.write("tailnet: `tailscale status --json` gave no node name and owner; tailnet requests are refused\n")

    def allows(self, host: str, login: str | None) -> bool:
        """A request through ``tailscale serve``: ``Host`` this node's name and the login its owner's."""
        self._refresh()
        if host not in LOOPBACK and host not in self._names:
            return False
        return bool(self._owner) and login is not None and hmac.compare_digest(login.encode(), self._owner.encode())


class App:
    """Routes: ``get[path] = fn(query) -> obj``; ``post[path] = fn(body) -> obj``; static roots served by prefix."""

    def __init__(self):
        self.get: dict[str, Callable[[dict], object]] = {}
        self.post: dict[str, Callable[[dict], object]] = {}
        self.static: dict[str, Path] = {}             # url prefix -> folder
        self.raw: dict[str, Callable[[str, dict], tuple[int, bytes, str, dict]]] = {}   # prefix -> fn(rest, query)
        self.stream: dict[str, Callable] = {}         # exact path -> fn(handler, query): writes the response itself
        self.header = "X-Livedeck"
        self.tailnet = Tailnet()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "livedeck/0.1"

        def log_message(self, fmt, *args):        # quiet, except failures
            if len(args) > 1 and str(args[1])[:1] in ("4", "5"):
                sys.stderr.write(f"{self.command} {self.path}: {args[1]}\n")

        def _host_ok(self) -> bool:
            """A local request, or this tailnet node's owner through ``tailscale serve`` (module docstring)."""
            host = (urlsplit("//" + self.headers.get("Host", "")).hostname or "").lower()
            login = self.headers.get("Tailscale-User-Login")
            if host in LOOPBACK and login is None:
                return True
            return app.tailnet.allows(host, login)

        def _send(self, status: int, body: bytes, ctype: str, cache: str = "no-store", extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            try:
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except ConnectionError:                    # the browser dropped the connection: nobody to answer
                self.close_connection = True

        def _json(self, obj, status: int = 200):
            self._send(status, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                       "application/json; charset=utf-8")

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            url = urlparse(self.path)
            route, query = url.path, {k: v[-1] for k, v in parse_qs(url.query).items()}
            try:
                if route in app.stream:
                    try:
                        return app.stream[route](self, query)
                    except ConnectionError:            # the page went away before its stream began
                        self.close_connection = True
                        return
                if route in app.get:
                    return self._json(app.get[route](query))
                for prefix, folder in app.static.items():
                    if route == prefix.rstrip("/") or route.startswith(prefix):
                        rel = unquote(route[len(prefix):]) or "index.html"
                        return self._static(folder, rel)
                for prefix, fn in sorted(app.raw.items(), key=lambda kv: -len(kv[0])):   # longest prefix wins
                    if route.startswith(prefix):
                        status, body, ctype, extra = fn(unquote(route[len(prefix):]), query)
                        return self._send(status, body, ctype, cache=extra.pop("Cache-Control", "no-store"), extra=extra)
                return self._send(404, b"not found", "text/plain")
            except HttpError as error:
                return self._json({"ok": False, "error": str(error)}, error.status)
            except Exception as error:                 # noqa: BLE001
                traceback.print_exc()
                return self._json({"ok": False, "error": f"{type(error).__name__}: {error}"}, 500)

        do_HEAD = do_GET

        def _static(self, folder: Path, rel: str):
            target = (folder / rel).resolve()
            if folder.resolve() not in target.parents and target != folder.resolve():
                return self._send(403, b"forbidden", "text/plain")
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript") or ctype.endswith("json"):
                ctype += "; charset=utf-8"
            cache = "max-age=86400" if target.suffix in (".ttf", ".woff2", ".woff") else "no-cache"
            return self._send(200, target.read_bytes(), ctype, cache=cache)

        def do_POST(self):
            if not self._host_ok() or self.headers.get(app.header) != "1":
                return self._send(403, b"forbidden", "text/plain")
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json({"ok": False, "error": "bad JSON"}, 400)
            route = urlparse(self.path).path
            fn = app.post.get(route)
            if fn is None:
                return self._json({"ok": False, "error": "not found"}, 404)
            try:
                result = fn(body)
                return self._json({"ok": True, **(result or {})})
            except HttpError as error:
                return self._json({"ok": False, "error": str(error)}, error.status)
            except Exception as error:                 # noqa: BLE001
                traceback.print_exc()
                return self._json({"ok": False, "error": f"{type(error).__name__}: {error}"}, 500)

    return Handler


DEFAULT_PORT = 8781
"""The editor's port (``livedeck serve`` and the ``.claude/launch.json`` that ``new --weekly`` writes): the one this
Mac publishes on the tailnet, ``tailscale serve --https=8781 http://127.0.0.1:8781``."""
PORT_TRIES = 20
"""``serve`` binds the first free port of ``port .. port + PORT_TRIES - 1``."""


class Server(ThreadingHTTPServer):
    """A browser that drops a connection (reset, broken pipe, aborted: a ``ConnectionError``) prints nothing; any
    other exception that escapes a request prints socketserver's traceback as before."""

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def serve(app: App, port: int, tries: int = PORT_TRIES) -> Server:
    """Bind the first free port from ``port``; the caller runs ``serve_forever`` (and says so when it is not ``port``)."""
    last = None
    for p in range(port, port + tries):
        try:
            server = Server(("127.0.0.1", p), make_handler(app))
            server.daemon_threads = True
            return server
        except OSError as error:
            last = error
    raise SystemExit(f"no free port in {port}..{port + tries - 1}: {last}")
