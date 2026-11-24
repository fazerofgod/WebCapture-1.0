"""Pont local temporaire entre Web Capture et le plugin Figma.

Sert le paquet Figma (bundle.json + details_NNN.json) en HTTP sur
localhost, pendant une fenêtre courte, pour que le plugin l'importe sans
sélection de fichier. Figma ne permet pas de lancer un plugin depuis
l'extérieur : l'utilisateur lance le plugin lui-même.

Sécurité (voir docs/FIGMA_CONTRACT.md, section « Pont local ») :
- liaison 127.0.0.1 (et ::1 si disponible) uniquement, jamais 0.0.0.0 ;
- GET/OPTIONS seulement ; liste blanche de noms de fichiers ;
- en-tête Host contrôlé (anti DNS rebinding) ; Origin contrôlé ;
- arrêt automatique après service complet (+ marge) ou au délai.

Risque résiduel : l'iframe du plugin a l'origine « null » ; pendant la
fenêtre, toute autre page locale à origine « null » (iframe sandbox,
fichier local) peut aussi lire le paquet. Il n'y a ni cookie ni jeton
possible côté plugin sans allonger l'exposition ; on limite donc la durée,
les ports et les fichiers servis.
"""

from __future__ import annotations

import json
import logging
import math
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

LOGGER = logging.getLogger("figma_bridge")

BRIDGE_PORTS = (47815, 47816, 47817)
MAX_FILE_BYTES = 200 * 1024 * 1024
GRACE_AFTER_SERVED_S = 5.0
CHUNK = 64 * 1024
ALLOWED_ORIGINS = frozenset({
    "null", "https://www.figma.com", "https://figma.com",
})
_LOT_NAME = re.compile(r"^details_\d{3}\.json$")


class BridgeUnavailable(RuntimeError):
    """Aucun port local libre pour le pont."""


class _Server(ThreadingHTTPServer):
    # SO_REUSEADDR : sans lui, les connexions en TIME_WAIT d'un pont
    # précédent bloquent le port ~30 s. L'occupation réelle est détectée
    # par _port_in_use() avant la liaison.
    allow_reuse_address = True
    daemon_threads = True
    bridge = None


class _Server6(_Server):
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(
                socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1
            )
        except (OSError, AttributeError):
            pass
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    server_version = "WebCaptureBridge"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # -- utilitaires ------------------------------------------------------
    def log_message(self, fmt, *args):  # pas de chemin/requête brute
        LOGGER.debug("pont : %s", fmt % args if args else fmt)

    def _reply(self, code, body=b"", ctype="text/plain; charset=utf-8",
               extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _common_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.close_connection = True
        origin = getattr(self, "_origin", None)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _check_host(self):
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").strip().lower()
        allowed = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
        if not host:
            self._reply(400, b"Host manquant")
            return False
        if host not in allowed:
            self._reply(403, b"Host refuse")
            return False
        return True

    def _check_origin(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        if origin not in ALLOWED_ORIGINS:
            self._reply(403, b"Origin refusee")
            return False
        self._origin = origin
        return True

    def _guard(self):
        self._origin = None
        return self._check_host() and self._check_origin()

    def _method_not_allowed(self):
        self._origin = None
        self._reply(405, b"Methode non autorisee", extra={
            "Allow": "GET, OPTIONS"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _method_not_allowed

    # -- méthodes autorisées ---------------------------------------------
    def do_OPTIONS(self):
        if not self._guard():
            return
        extra = {
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "60",
        }
        if self.headers.get("Access-Control-Request-Private-Network"):
            extra["Access-Control-Allow-Private-Network"] = "true"
        self._reply(204, extra=extra)

    def do_GET(self):
        if not self._guard():
            return
        bridge = self.server.bridge
        path = urlsplit(self.path).path
        if path == "/session":
            body = json.dumps(bridge._session(), ensure_ascii=False).encode()
            self._reply(200, body, "application/json; charset=utf-8")
            return
        prefix = "/files/"
        name = path[len(prefix):] if path.startswith(prefix) else None
        target = bridge._files.get(name) if name else None
        if target is None:
            self._reply(404, b"Introuvable")
            return
        self._stream(bridge, name, target)

    def _stream(self, bridge, name, target):
        try:
            size = target.stat().st_size
            if size > MAX_FILE_BYTES:
                self._reply(413, b"Fichier trop volumineux")
                return
            handle = target.open("rb")
        except OSError:
            self._reply(404, b"Introuvable")
            return
        complete = False
        with handle:
            try:
                self.send_response(200)
                self.send_header(
                    "Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(size))
                self._common_headers()
                self.end_headers()
                sent = 0
                while sent < size:
                    chunk = handle.read(min(CHUNK, size - sent))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                complete = sent == size
            except (BrokenPipeError, ConnectionError, OSError):
                complete = False
        if complete:
            bridge._mark_served(name)
        else:
            LOGGER.info("pont : transfert interrompu (%s)", name)


class FigmaBridge:
    """Serveur HTTP local éphémère pour le plugin Figma."""

    def __init__(self, bundle_path, lot_paths=(), timeout=300.0):
        self._bundle_path = Path(bundle_path)
        lots = tuple(lot_paths) or tuple(
            getattr(bundle_path, "lots", ()) or ())
        self._lot_paths = tuple(Path(p) for p in lots)
        self._timeout = float(timeout)
        self._files: dict[str, Path] = {}
        self._served: set[str] = set()
        self._servers: list[_Server] = []
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._started = False
        self._stopped = False
        self._deadline = 0.0
        self._finished_at: float | None = None
        self._error: str | None = None
        self._site = ""
        self._pages = 0
        self.port: int | None = None
        self.url: str | None = None

    # -- API publique ----------------------------------------------------
    def start(self) -> "FigmaBridge":
        with self._lock:
            if self._started:
                return self
        self._build_whitelist()
        self._read_summary()
        for port in BRIDGE_PORTS:
            servers = self._bind(port)
            if servers:
                break
        else:
            raise BridgeUnavailable(
                "Aucun port local libre pour le pont Figma "
                f"({', '.join(map(str, BRIDGE_PORTS))})."
            )
        self._servers = servers
        self.port = servers[0].server_address[1]
        self.url = f"http://localhost:{self.port}"
        for server in servers:
            server.bridge = self
            threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.1},
                daemon=True, name="figma-bridge-http",
            ).start()
        with self._lock:
            self._started = True
            self._deadline = time.monotonic() + self._timeout
        threading.Thread(
            target=self._monitor, daemon=True, name="figma-bridge-timer"
        ).start()
        LOGGER.info(
            "Pont Figma actif sur le port %d (%d fichier(s), %s).",
            self.port, len(self._files),
            "IPv4+IPv6" if len(servers) > 1 else "IPv4",
        )
        return self

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            servers, self._servers = self._servers, []
        self._stop_event.set()
        for server in servers:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
        LOGGER.info("Pont Figma arrêté.")

    def status(self) -> dict:
        with self._lock:
            active = self._started and not self._stopped
            remaining = (
                max(0, math.ceil(self._deadline - time.monotonic()))
                if active else 0
            )
            return {
                "active": active,
                "port": self.port if active else None,
                "url": self.url if active else None,
                "remaining_s": remaining,
                "served": len(self._served),
                "total": len(self._files),
                "finished": bool(self._files)
                and len(self._served) >= len(self._files),
                "error": self._error,
            }

    # -- interne ---------------------------------------------------------
    def _build_whitelist(self) -> None:
        files: dict[str, Path] = {}
        candidates = [("bundle.json", self._bundle_path)]
        candidates += [(p.name, p) for p in self._lot_paths]
        for name, path in candidates:
            if name != "bundle.json" and not _LOT_NAME.match(name):
                LOGGER.warning("pont : nom de lot ignoré (%s)", name)
                continue
            try:
                size = path.stat().st_size
            except OSError:
                self._error = f"Fichier introuvable : {name}"
                continue
            if size > MAX_FILE_BYTES:
                self._error = f"Fichier trop volumineux (> 200 Mio) : {name}"
                continue
            files[name] = path
        if "bundle.json" not in files:
            raise BridgeUnavailable(
                self._error or "bundle.json introuvable pour le pont Figma."
            )
        self._files = files

    def _read_summary(self) -> None:
        """Site et nombre de pages (lecture unique, libérée aussitôt)."""
        try:
            data = json.loads(
                self._files["bundle.json"].read_text(encoding="utf-8"))
            nodes = (data.get("graph") or {}).get("nodes") or []
            self._pages = len(nodes)
            site = ""
            if nodes and isinstance(nodes[0], dict):
                site = urlsplit(str(nodes[0].get("url") or "")).hostname or ""
            self._site = site or str(data.get("site_id") or "")
        except (OSError, ValueError, AttributeError):
            self._error = "bundle.json illisible"
            self._site, self._pages = "", 0

    @staticmethod
    def _port_in_use(port) -> bool:
        for family, host in ((socket.AF_INET, "127.0.0.1"),
                             (socket.AF_INET6, "::1")):
            if family == socket.AF_INET6 and not socket.has_ipv6:
                continue
            try:
                with socket.socket(family, socket.SOCK_STREAM) as probe:
                    probe.settimeout(0.3)
                    if probe.connect_ex((host, port)) == 0:
                        return True
            except OSError:
                continue
        return False

    @classmethod
    def _bind(cls, port):
        if cls._port_in_use(port):
            return []
        servers = []
        try:
            servers.append(_Server(("127.0.0.1", port), _Handler))
        except OSError:
            return []
        if socket.has_ipv6:
            try:
                servers.append(_Server6(("::1", port), _Handler))
            except OSError:
                pass  # IPv4 seul : acceptable
        return servers

    def _session(self) -> dict:
        with self._lock:
            remaining = max(0, math.ceil(self._deadline - time.monotonic()))
        return {
            "schema": 1,
            "site": self._site,
            "pages": self._pages,
            "files": [
                {"name": name, "bytes": path.stat().st_size}
                for name, path in self._files.items()
            ],
            "expires_in": remaining,
        }

    def _mark_served(self, name: str) -> None:
        with self._lock:
            self._served.add(name)
            if (self._finished_at is None
                    and len(self._served) >= len(self._files)):
                self._finished_at = time.monotonic()

    def _monitor(self) -> None:
        while not self._stop_event.wait(0.05):
            now = time.monotonic()
            with self._lock:
                finished_at = self._finished_at
                expired = now >= self._deadline
            if finished_at is not None and (
                    now - finished_at >= GRACE_AFTER_SERVED_S):
                break
            if expired:
                with self._lock:
                    if self._finished_at is None and self._error is None:
                        self._error = "Délai du pont expiré"
                break
        self.stop()
