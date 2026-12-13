"""Small authenticated, loopback-only rAi7 console for an SSH tunnel over WLAN/LAN.

No public listener, root shell, WebSocket dependency or separate database.
The native GUI and this service use the same local state and job supervisor.
"""
from __future__ import annotations

import argparse
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import threading
from urllib.parse import parse_qs, urlsplit

from .jobs import JobManager
from .system import (SystemMonitor, contained_path, list_services, list_workspace,
                     network_status, now, read_journal, service_action)
from . import PRODUCT, __version__

MAX_BODY = 64 * 1024
MAX_PREVIEW = 256 * 1024
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def access_token(state_root: Path | None = None) -> str:
    root = Path(state_root or Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "rai7")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_uid != os.getuid():
        raise PermissionError("Ungültiges Benutzerverzeichnis für den Zugriffsschlüssel.")
    root.chmod(0o700)
    lock_fd = os.open(root / "token.lock", os.O_CREAT | os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError("Ungültige Token-Sperrdatei.")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        return _locked_token(root / "web-token")
    finally:
        os.close(lock_fd)


def _locked_token(path: Path) -> str:
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "r", encoding="ascii") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("Zugriffsschlüssel muss eine private Datei (0600) des Benutzers sein.")
            token = stream.read(256).strip()
        if len(token) < 40 or len(token) > 128 or not all(c.isalnum() or c in "_-" for c in token):
            raise ValueError("Zugriffsschlüssel ist ungültig.")
        return token
    token = secrets.token_urlsafe(48)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(token + "\n")
    return token


def request_origin_allowed(host: str | None, origin: str | None, port: int) -> bool:
    authorities = {f"127.0.0.1:{port}", f"localhost:{port}"}
    return host in authorities and (origin is None or origin == f"http://{host}")


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], workspace: Path, token: str,
                 state_dir: Path | None = None):
        if address[0] != "127.0.0.1":
            raise ValueError("Fernkonsole bindet ausschließlich an 127.0.0.1. SSH-Tunnel verwenden.")
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.monitor = SystemMonitor(self.workspace)
        self.jobs = JobManager(self.workspace, state_dir)
        self.slots = threading.BoundedSemaphore(12)
        self.app_lock = threading.Lock()
        super().__init__(address, ConsoleHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class ConsoleHandler(BaseHTTPRequestHandler):
    server: ConsoleServer
    server_version = "rAi7"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, _format, *args):
        # Never put bearer tokens, file contents or request query strings in logs.
        return

    def _send(self, status_code: int, data, mime: str = "application/json; charset=utf-8"):
        payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status_code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def _authorize(self, *, api: bool) -> bool:
        if len(self.headers.get_all("Host", [])) != 1:
            self._send(400, {"error": "Host fehlt oder ist mehrdeutig."})
            return False
        if len(self.headers.get_all("Origin", [])) > 1:
            self._send(400, {"error": "Origin ist mehrdeutig."})
            return False
        if not request_origin_allowed(self.headers.get("Host"), self.headers.get("Origin"), self.server.server_port):
            self._send(403, {"error": "Lokalen SSH-Tunnel und dieselbe Browser-Origin verwenden."})
            return False
        if api:
            values = self.headers.get_all("Authorization", [])
            expected = "Bearer " + self.server.token
            if len(values) != 1 or not hmac.compare_digest(values[0].encode(), expected.encode()):
                self._send(401, {"error": "Zugriffsschlüssel erforderlich. Auf der Workstation: rai7 access-token"})
                return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        if url.scheme or url.netloc:
            self._send(400, {"error": "Absolute Request-URLs sind nicht erlaubt."})
            return
        route = url.path
        if not self._authorize(api=route not in ASSETS):
            return
        try:
            if route in ASSETS:
                name, mime = ASSETS[route]
                self._send(200, (Path(__file__).parent / "webui" / name).read_bytes(), mime)
                return
            params = parse_qs(url.query, max_num_fields=12)
            def value(name: str, default: str = "") -> str:
                values = params.get(name, [default])
                if len(values) != 1:
                    raise ValueError("Doppelte Parameter sind nicht erlaubt.")
                return values[0]
            if route == "/api/status":
                data = self.server.monitor.sample()
            elif route == "/api/network":
                data = network_status()
            elif route == "/api/recipes":
                data = self.server.jobs.recipes()
            elif route == "/api/jobs":
                with self.server.app_lock:
                    data = self.server.jobs.list()
            elif route == "/api/services":
                data = list_services()
            elif route == "/api/logs":
                data = {"text": read_journal(value("unit") or None)}
            elif route == "/api/job-log":
                data = {"text": self.server.jobs.read_log(value("id"))}
            elif route == "/api/files":
                directory = contained_path(value("path", "."), self.server.workspace)
                data = {"path": str(directory.relative_to(self.server.workspace)) or ".",
                        "entries": list_workspace(directory, self.server.workspace)}
            elif route == "/api/file":
                path = contained_path(value("path"), self.server.workspace)
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Nur reguläre Dateien können angezeigt werden.")
                    if info.st_size > MAX_PREVIEW:
                        raise ValueError("Vorschau ist auf 256 KiB begrenzt.")
                    content = stream.read(MAX_PREVIEW + 1)
                    if len(content) > MAX_PREVIEW or b"\0" in content:
                        raise ValueError("Datei ist zu groß oder binär.")
                data = {"path": str(path.relative_to(self.server.workspace)), "text": content.decode("utf-8", "replace")}
            elif route == "/api/report":
                with self.server.app_lock:
                    jobs = self.server.jobs.list()
                data = {"schema": "resonarch.rai7.report.v1", "product": PRODUCT,
                        "version": __version__, "exported_at": now(),
                        "system": self.server.monitor.sample(), "jobs": jobs}
            else:
                self._send(404, {"error": "Nicht gefunden."})
                return
            self._send(200, data)
        except (OSError, ValueError, RuntimeError) as exc:
            self._send(400, {"error": str(exc)})

    def do_POST(self):
        if not self._authorize(api=True):
            return
        try:
            url = urlsplit(self.path)
            if url.scheme or url.netloc or url.query:
                raise ValueError("POST benötigt einen einfachen API-Pfad.")
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                raise ValueError("Eindeutige Content-Length erforderlich.")
            if self.headers.get_content_type() != "application/json":
                raise ValueError("JSON-Anfrage erforderlich.")
            length = int(self.headers["Content-Length"])
            if not 0 < length <= MAX_BODY:
                self._send(413, {"error": "Anfrage überschreitet 64 KiB."})
                return
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("Unvollständige Anfrage.")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("JSON-Objekt erforderlich.")
            route = url.path
            if route == "/api/jobs":
                if not isinstance(body.get("recipe"), str) or not isinstance(body.get("project", "."), str):
                    raise ValueError("Rezept und Projekt müssen Text sein.")
                with self.server.app_lock:
                    data = self.server.jobs.start(body["recipe"], body.get("project", "."), body.get("timeout", 300))
                self._send(202, data)
                return
            if route == "/api/cancel":
                if not isinstance(body.get("id"), str):
                    raise ValueError("Testlauf-ID fehlt.")
                data = {"requested": self.server.jobs.cancel(body["id"])}
            elif route == "/api/service":
                if body.get("confirm") is not True:
                    raise ValueError("Dienstaktion muss bestätigt werden.")
                if not isinstance(body.get("unit"), str) or not isinstance(body.get("action"), str):
                    raise ValueError("Dienst und Aktion fehlen.")
                ok, message = service_action(body["unit"], body["action"])
                data = {"ok": ok, "message": message}
            else:
                self._send(404, {"error": "Nicht gefunden."})
                return
            self._send(200, data)
        except socket.timeout:
            self._send(408, {"error": "Anfrage hat das Zeitlimit überschritten."})
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            self._send(400, {"error": str(exc)})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="rAi7 Fernkonsole hinter einem SSH-Tunnel")
    parser.add_argument("--workspace", type=Path, default=Path.home() / "workspace")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("Port muss zwischen 1024 und 65535 liegen.")
    if os.geteuid() == 0:
        parser.error("Fernkonsole darf nicht als root laufen.")
    with ConsoleServer(("127.0.0.1", args.port), args.workspace, access_token()) as server:
        print(f"rAi7 Fernkonsole: http://127.0.0.1:{args.port} · SSH-Tunnel für WLAN/LAN verwenden", flush=True)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
