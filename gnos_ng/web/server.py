"""HTTP-Server der Weboberflaeche (nur Standardbibliothek).

- statische Dateien nur aus ``gnos_ng/web/static`` (kein Pfad-Traversal)
- JSON-API unter ``/api/...``; Anmeldung mit Passwort, Sitzungs-Cookie
  (HttpOnly, SameSite=Strict, Secure bei HTTPS), CSRF-Token im Kopf
  ``X-CSRF-Token`` fuer alle schreibenden Anfragen
- ``/api/events``: Server-Sent Events mit Wiederaufnahme (``Last-Event-ID``)
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
import socket
import sys
import ssl
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from . import auth
from .. import chat_files
from . import aprs as webaprs
from . import blocklist as webblocklist
from . import hamnetkeys
from . import mailviews
from . import meshgroups
from . import meshroute
from . import pages
from . import selfcert
from . import state as webstate
from . import stats as webstats
from . import stationsetup as websetup
from . import update as webupdate
from . import backup as webbackup
from . import radios as webradios
from . import audio as webaudio
from .events import EventHub, StatePoller

STATIC = Path(__file__).resolve().parent / "static"
_LANG_CODE_RE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
COOKIE = "gnos_sid"
MAX_BODY = 64 * 1024
THEMES = ("auto", "light", "dark")
# Ports anderer Dienste von gnos (Mercury, Broadcast, Direwolf-KISS,
# Telnet, MeshCom-EXTUDP)
RESERVED_PORTS = (8300, 8301, 8100, 8001, 2323, 1799, 4719)
# Seiten, die es im Profil meshcom nicht gibt (Funk)
RADIO_ONLY = ("/api/chat/voice", "/api/bbs", "/api/convers", "/api/broadcast", "/api/beacon", "/api/files",
              "/api/ports", "/api/modem", "/api/digipeat", "/api/radios", "/api/audio",
              "/api/meshroute")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".avif": "image/avif",
    ".webp": "image/webp",
    ".wasm": "application/wasm",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'self'; img-src 'self' data: blob: https://tile.openstreetmap.org; "
     "media-src 'self' blob:; style-src 'self'; "
     "script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
     "form-action 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("Cache-Control", "no-store"),
)


def theme_value(cfg) -> str:
    value = (cfg.get("web", "theme", "auto") or "").strip().lower()
    return value if value in THEMES else "auto"


def discover_languages(i18n_dir: Optional[Path] = None) -> list[dict[str, str]]:
    """Ermittelt verfuegbare Sprachdateien unter static/i18n/*.json."""
    root = i18n_dir or (STATIC / "i18n")
    if not root.is_dir():
        return []
    langs: list[dict[str, str]] = []
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.suffix != ".json":
            continue
        code = path.stem
        if not _LANG_CODE_RE.match(code):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        name = data.get("_lang.name")
        if not isinstance(name, str) or not name.strip():
            name = code
        langs.append({"code": code, "name": name.strip()})
    order = {"de": 0, "en": 1}
    langs.sort(key=lambda item: (order.get(item["code"], 2), item["code"]))
    return langs


def lan_address() -> str:
    """Eigene Heimnetz-Adresse (Route ins Netz, es wird nichts gesendet)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # TEST-NET, nur Routenwahl
            ip = s.getsockname()[0]
        return "" if ip.startswith("127.") else ip
    except OSError:
        return ""


def static_path(url_path: str) -> Optional[Path]:
    """Datei unter STATIC zu einem URL-Pfad, sonst None (kein Traversal)."""
    rel = url_path.lstrip("/") or "index.html"
    # eigenstaendiges Monitorfenster (Ausdocken, Lesezeichen, zweiter Bildschirm)
    if rel == "monitor":
        rel = "monitor.html"
    # eigenstaendiges Rundruf-Fenster (Ausdocken, Lesezeichen, zweiter Bildschirm)
    if rel == "broadcast":
        rel = "broadcast.html"
    # alternative kompakte Weboberflaeche fuer kleine Aufloesungen
    if rel in ("compact", "compact/"):
        rel = "compact.html"
    if "\\" in rel or "\x00" in rel:
        return None
    try:
        path = (STATIC / rel).resolve()
        path.relative_to(STATIC)
    except (ValueError, OSError):
        return None
    if path.suffix.lower() not in MIME or not path.is_file():
        return None
    return path


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Ein Browser oeffnet beim ersten Laden viele Verbindungen zugleich; die
    # Vorgabe 5 ist dafuer knapp (einmal Seite ohne Stylesheet, VM 10.12.2026).
    request_queue_size = 64
    max_connections = 48
    max_per_address = 16
    request_deadline = 120.0

    def __init__(self, addr, handler, web: "WebServer") -> None:
        self.web = web
        self._active = {}
        self._active_lock = threading.Lock()
        self.ssl_ctx: Optional[ssl.SSLContext] = None
        family = socket.AF_INET6 if ":" in addr[0] else socket.AF_INET
        self.address_family = family
        super().__init__(addr, handler)

    def process_request(self, request, client_address) -> None:
        with self._active_lock:
            address = client_address[0]
            full = len(self._active) >= self.max_connections
            per_address = sum(entry[0] == address for entry in self._active.values())
            if not full and per_address < self.max_per_address:
                self._active[request] = (address, request, time.monotonic() + self.request_deadline)
            else:
                full = True
        if full:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self._active_lock:
                self._active.pop(request, None)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._active_lock:
                self._active.pop(request, None)

    def service_actions(self) -> None:
        now = time.monotonic()
        with self._active_lock:
            expired = [sock for _, sock, until in self._active.values() if now >= until]
        for sock in expired:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def drain_requests(self, deadline: float) -> bool:
        with self._active_lock:
            sockets = [sock for _, sock, _ in self._active.values()]
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        while time.monotonic() < deadline:
            with self._active_lock:
                if not self._active:
                    return True
            time.sleep(0.02)
        with self._active_lock:
            return not self._active

    def extend_stream(self, connection) -> None:
        with self._active_lock:
            for request, (address, sock, _) in self._active.items():
                if sock is connection:
                    self._active[request] = (address, sock, time.monotonic() + 1800.0)
                    return

    def finish_request(self, request, client_address) -> None:
        if self.ssl_ctx is None:
            super().finish_request(request, client_address)
            return
        try:
            request.settimeout(2.0)
            first = request.recv(1, socket.MSG_PEEK)
        except OSError:
            return
        if not first:
            return
        if first == b"\x16":
            try:
                request.settimeout(30.0)    # Handshake begrenzen
                tls_sock = self.ssl_ctx.wrap_socket(request, server_side=True,
                                                    do_handshake_on_connect=False)
                with self._active_lock:
                    ip, _, until = self._active[request]
                    self._active[request] = (ip, tls_sock, until)
                tls_sock.do_handshake()
            except (OSError, ssl.SSLError):
                if "tls_sock" in locals():
                    tls_sock.close()
                return
            try:
                super().finish_request(tls_sock, client_address)
            finally:
                try:
                    tls_sock.close()
                except OSError:
                    pass
            return
        self._redirect_https(request)

    def _redirect_https(self, request) -> None:
        """Klartext-HTTP auf dem HTTPS-Port mit 301 auf https:// umleiten."""
        buf = bytearray()
        try:
            while len(buf) < 8192:
                chunk = request.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                if b"\r\n\r\n" in buf or b"\n\n" in buf:
                    break
        except OSError:
            pass
        text = buf.decode("latin-1", errors="replace")
        lines = text.splitlines()
        path = "/"
        if lines:
            parts = lines[0].split()
            if len(parts) >= 2 and parts[1].startswith("/"):
                path = parts[1]
        host = ""
        for line in lines[1:]:
            if not line.strip():
                break
            if line.lower().startswith("host:"):
                host = line.split(":", 1)[1].strip()
                break
        if not host:
            h = self.web.host
            if h in ("0.0.0.0", "::"):
                h = lan_address() or "127.0.0.1"
            if ":" in h:
                h = f"[{h}]"
            host = f"{h}:{self.web.port}"
        host = host.replace("\r", "").replace("\n", "")
        path = path.replace("\r", "").replace("\n", "")
        resp = (
            f"HTTP/1.1 301 Moved Permanently\r\n"
            f"Location: https://{host}{path}\r\n"
            f"Content-Length: 0\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("latin-1")
        try:
            request.sendall(resp)
        except OSError:
            pass

    def handle_error(self, request, client_address) -> None:
        # Browser hat die Verbindung abgebrochen (Neuladen, Seitenwechsel):
        # kein Stacktrace auf der Konsole
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)


def is_loopback(host: str) -> bool:
    host = host.strip()
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.casefold() == "localhost"


class WebServer:
    def __init__(self, app, cfg, log) -> None:
        self.app = app
        self.cfg = cfg
        self.log = log
        self.host = (cfg.get("web", "host", "0.0.0.0") or "0.0.0.0").strip()
        self.port = cfg.getint("web", "port", 8780)
        self.cert = (cfg.get("web", "cert_file", "") or "").strip()
        self.key = (cfg.get("web", "key_file", "") or "").strip()
        self.want_https = cfg.getbool("web", "https", True)
        raw_mins = cfg.get("web", "session_minutes", str(auth.DEFAULT_SESSION_MINUTES))
        self.sessions = auth.Sessions(raw_mins, log=log)
        self.throttle = auth.LoginThrottle()
        self.streams = threading.BoundedSemaphore(12)
        self.hub = EventHub()
        self.errors: list = []          # Zeitpunkte interner Fehler (Ampel)
        self.poller: Optional[StatePoller] = None
        self._httpd: Optional[_Server] = None
        self._thread: Optional[threading.Thread] = None
        self.stopping = threading.Event()
        self._lang_cache: Optional[tuple[Path, int, list[dict[str, str]]]] = None

    def languages(self) -> list[dict[str, str]]:
        """Zwischengespeicherte Liste der verfuegbaren Sprachen."""
        root = STATIC / "i18n"
        try:
            mtime = root.stat().st_mtime_ns
        except OSError:
            return []
        if (self._lang_cache is not None
                and self._lang_cache[0] == root
                and self._lang_cache[1] == mtime):
            return list(self._lang_cache[2])
        langs = discover_languages(root)
        self._lang_cache = (root, mtime, langs)
        return list(langs)

    # -- Zustand -----------------------------------------------------------
    @property
    def https(self) -> bool:
        return bool(self.cert and self.key)

    @property
    def url(self) -> str:
        """Adresse fuer Meldungen: bei 0.0.0.0 die Heimnetz-Adresse."""
        host = self.host
        if host in ("0.0.0.0", "::"):
            host = lan_address() or "127.0.0.1"
        return self._url(host)

    @property
    def local_url(self) -> str:
        host = self.host
        if self._httpd is not None:
            host = self._httpd.server_address[0]
        return self._url({"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host))

    def _url(self, host: str) -> str:
        if ":" in host:
            host = f"[{host}]"
        return f"{'https' if self.https else 'http'}://{host}:{self.port}/"

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def problem(self) -> str:
        """Grund, warum der Server nicht starten darf (leer = ok)."""
        stored = self.cfg.get("web", "password_hash", "")
        if not self._local_bind():
            if not (self.want_https or self.https):
                return "Network access requires HTTPS - web interface off."
        if not auth.uses_default(stored) and not auth.valid_hash(stored):
            return ("password_hash invalid - web interface off. Set a password with "
                    "'web passwd' or 'python3 -m gnos_ng --web-passwd'.")
        if not 1 <= self.port <= 65535:
            return f"TCP port {self.port} invalid - web interface off."
        others = set(RESERVED_PORTS)
        for section, key in (("telnet", "port"), ("meshcom", "port")):
            try:
                others.add(self.cfg.getint(section, key, 0))
            except Exception:
                pass
        if self.port in others:
            return (f"TCP port {self.port} not usable (reserved for another gnos "
                    f"service) - web interface off.")
        if bool(self.cert) != bool(self.key):
            return "cert_file and key_file must both be set for HTTPS - web interface off."
        return ""

    def _local_bind(self) -> bool:
        return is_loopback(self.host)

    def password_change_required(self) -> bool:
        return auth.password_change_required(
            self.cfg.get("web", "password_hash", ""),
            self.cfg.getbool("web", "password_change_required", False),
        )

    # -- Start/Stopp -------------------------------------------------------
    def start(self) -> str:
        """Startet den Server; liefert "" oder den Grund des Scheiterns."""
        if self.running:
            return ""
        why = self.problem()
        if why:
            return why
        if not self.cert and not self.key and self.want_https:
            try:
                cfg_dir = Path(self.cfg.path).resolve().parent
                cert_path, key_path = selfcert.ensure_self_signed(cfg_dir, log=self.log)
                self.cert = str(cert_path)
                self.key = str(key_path)
            except Exception as exc:
                if not self._local_bind():
                    return f"HTTPS certificate unavailable ({exc}) - web interface off."
                self.log.warning("web: self-signed certificate failed (%s) - falling back to HTTP", exc)
        try:
            httpd = _Server((self.host, self.port), _Handler, self)
        except OSError as exc:
            return f"TCP port {self.port} not usable ({exc.strerror or exc}) - web interface off."
        if self.https:
            try:
                ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
                ctx.load_cert_chain(self.cert, self.key)
                httpd.ssl_ctx = ctx
            except (OSError, ssl.SSLError) as exc:
                httpd.server_close()
                return f"certificate not usable ({exc}) - web interface off."
        self.stopping.clear()
        self._httpd = httpd
        self.poller = StatePoller(self.app, self.hub)
        self.poller.start()
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="web-server", daemon=True)
        self._thread.start()
        self.log.info("web: listening on %s", self.url)
        return ""

    def stop(self) -> bool:
        httpd, self._httpd = self._httpd, None
        self.stopping.set()
        poller, self.poller = self.poller, None
        drained = True
        if httpd is not None:
            try:
                httpd.shutdown()
            finally:
                httpd.server_close()
            drained = httpd.drain_requests(time.monotonic() + 3.0)
            self.log.info("web: stopped")
        self.sessions.clear()
        poller_done = poller is None or poller.stop()
        return drained and poller_done


class _Handler(BaseHTTPRequestHandler):
    server_version = "gnos-ng-web"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    # -- Hilfen ------------------------------------------------------------
    @property
    def web(self) -> WebServer:
        return self.server.web

    def log_message(self, fmt, *args) -> None:          # nie auf stderr
        self.web.log.debug("web: %s %s", self.client_address[0], fmt % args)

    @property
    def ip(self) -> str:
        return self.client_address[0]

    def _headers(self, status: int, ctype: str, length: Optional[int],
                 extra: tuple = ()) -> None:
        self.send_response(status)
        if self.command == "POST" and not getattr(self, "_post_body_read", False):
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        for key, value in SECURITY_HEADERS:
            self.send_header(key, value)
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()

    def _json(self, status: int, data, extra: tuple = ()) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status: int, code: str, **more) -> None:
        self._json(status, {"error": code, **more})

    def _sid(self) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie(raw)
        except Exception:
            return ""
        morsel = jar.get(COOKIE)
        return morsel.value if morsel else ""

    def _session(self, touch: bool = True):
        return self.web.sessions.get(self._sid(), touch=touch)

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        try:
            target = urlsplit("//" + host)
            scheme = "https" if self.web.https else "http"
            port = 443 if self.web.https else 80
            if (not target.hostname or target.username is not None
                    or target.path or target.query or target.fragment):
                return False
            if self.web._local_bind():
                hostname = target.hostname
                try:
                    same_host = ipaddress.ip_address(hostname).is_loopback
                except ValueError:
                    same_host = hostname == "localhost"
                if not same_host:
                    return False
            if not origin:
                # Kommandozeilenclients senden keinen Browser-Origin.
                return True
            parsed = urlsplit(origin)
            return (parsed.scheme == scheme and parsed.username is None
                    and parsed.hostname == target.hostname
                    and (parsed.port or port) == (target.port or port)
                    and not (parsed.path or parsed.query or parsed.fragment))
        except ValueError:
            return False

    def _body(self) -> Optional[dict]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        limit = 128 * 1024 if urlsplit(self.path).path in ("/api/mail/send", "/api/internet/send") else MAX_BODY
        if length < 0 or length > limit:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large")
            self.close_connection = True
            return None
        raw = self.rfile.read(length) if length else b""
        self._post_body_read = len(raw) == length
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self._error(HTTPStatus.BAD_REQUEST, "bad_json")
            return None
        if not isinstance(data, dict):
            self._error(HTTPStatus.BAD_REQUEST, "bad_json")
            return None
        return data

    def _cookie(self, value: str, max_age: Optional[int] = None) -> tuple:
        parts = [f"{COOKIE}={value}", "Path=/", "HttpOnly", "SameSite=Strict"]
        if max_age is not None:
            parts.append(f"Max-Age={max_age}")
        if self.web.https:
            parts.append("Secure")
        return ("Set-Cookie", "; ".join(parts))

    # -- GET/HEAD ----------------------------------------------------------
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        if path.startswith("/api/"):
            self._api_get(path, parse_qs(url.query))
            return
        file = static_path(path)
        if file is None:
            self._error(HTTPStatus.NOT_FOUND, "not_found")
            return
        data = file.read_bytes()
        self._headers(HTTPStatus.OK, MIME[file.suffix.lower()], len(data))
        if self.command != "HEAD":
            self.wfile.write(data)

    def _api_get(self, path: str, query: dict) -> None:
        if path == "/api/languages":
            self._json(HTTPStatus.OK, {
                "languages": self.web.languages(),
                "default": "de",
            })
            return
        if path == "/api/ping":
            self._json(HTTPStatus.OK, webupdate.ping_payload(self.web.app))
            return
        if path == "/api/session":
            sess = self._session(touch=False)
            pw_required = self.web.password_change_required()
            data = {
                "authenticated": sess is not None,
                "theme": theme_value(self.web.cfg),
                "session_minutes": self.web.sessions.minutes,
                "password_change_required": pw_required,
            }
            if sess is not None:
                data.update(csrf=sess.csrf, station=self.web.cfg.local_call)
                data["default_password"] = auth.uses_default(
                    self.web.cfg.get("web", "password_hash", ""))
            self._json(HTTPStatus.OK, data)
            return
        sess = self._session(touch=path != "/api/events")
        if sess is None:
            self._error(HTTPStatus.UNAUTHORIZED, "login")
            return
        if self.web.password_change_required() and not (path == "/api/backup" and is_loopback(self.ip)):
            self._error(HTTPStatus.FORBIDDEN, "password_change_required")
            return
        if path == "/api/status":
            data = webstate.status(self.web.app)
            # erst die Ereignisnummer, dann die Liste: der Browser holt ab
            # dieser Nummer weiter (keine Luecke, kein Wiederabspielen)
            data["event_id"] = self.web.hub.last_id
            data["recent"] = self.web.poller.recent() if self.web.poller else []
            data["sessions"] = len(self.web.sessions.active())
            data["theme"] = theme_value(self.web.cfg)
            data["default_password"] = auth.uses_default(
                self.web.cfg.get("web", "password_hash", ""))
            data["password_change_required"] = False
            self._json(HTTPStatus.OK, data)
        elif path == "/api/events":
            if self.command == "HEAD":
                self._headers(HTTPStatus.OK, "text/event-stream; charset=utf-8", None)
                return
            if not self.web.streams.acquire(blocking=False):
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "streams_busy")
                return
            try:
                self.server.extend_stream(self.connection)
                self._events(sess, query)
            finally:
                self.web.streams.release()
        else:
            self._guarded(self._api_get_data, path, query)

    def _api_get_data(self, path: str, query: dict) -> None:
        app = self.web.app
        q = {k: v[0] for k, v in query.items() if v}
        if path == "/api/backup":
            if self.web.password_change_required():
                self._json(HTTPStatus.OK, {"ok": True, "backups": [],
                           "max_upload": webbackup.MAX_UPLOAD_BYTES,
                           "auto_restart": webbackup.auto_restart_available(app)})
                return
            self._json(HTTPStatus.OK, webbackup.status_payload(app))
        elif path == "/api/backup/download":
            path_b = webbackup.backup_path(app, q.get("file", ""))
            if path_b is None:
                self._error(HTTPStatus.NOT_FOUND, "file")
            else:
                self._stream_download(path_b, path_b.name, "application/octet-stream")
        elif path == "/api/windows":
            self._json(HTTPStatus.OK, {"windows": app.web_windows()})
        elif path == "/api/window":
            if meshgroups.is_group_index(q.get("index")) is not None:
                view = app._web_meshgroups().view(q.get("index"))
                if view is None:
                    self._error(HTTPStatus.NOT_FOUND, "window")
                else:
                    self._json(HTTPStatus.OK, view)
                return
            win = app.web_find_window(q.get("index"))
            if win is None:
                self._error(HTTPStatus.NOT_FOUND, "window")
                return
            chat_only = q.get("chat_only") in ("1", "true", "yes")
            self._json(HTTPStatus.OK, app.web_window_view(win, chat_only=chat_only))
        elif path == "/api/mail":
            folder = q.get("folder", "inbox")
            if folder not in webstate.FOLDERS:
                self._error(HTTPStatus.BAD_REQUEST, "folder")
                return
            self._json(HTTPStatus.OK, {"folder": folder,
                                       "mails": webstate.mail_folder(app, folder),
                                       "counts": webstate.mail_counts(app)})
        elif path == "/api/mail/addressbook":
            self._json(HTTPStatus.OK, pages.mailbook_get(app))
        elif path == "/api/mail/item":
            msg = app.store.get(_int(q.get("id")))
            if msg is None:
                self._error(HTTPStatus.NOT_FOUND, "mail")
                return
            self._json(HTTPStatus.OK, webstate.mail_item(msg, body=True, app=app))
        elif path == "/api/mail/attachment":
            from ..mail_attachment import unpack
            msg = app.store.get(_int(q.get("id")))
            attachment = unpack(msg.body)[1] if msg is not None else None
            if attachment is None:
                self._error(HTTPStatus.NOT_FOUND, "attachment")
                return
            self._download_data(attachment["data"], attachment["name"])
        elif path == "/api/mail/reply":
            data = app.web_reply_target(_int(q.get("id")))
            if not data:
                self._error(HTTPStatus.NOT_FOUND, "mail")
                return
            self._json(HTTPStatus.OK, data)
        elif path == "/api/mail/forward":
            data = app.web_forward_target(_int(q.get("id")))
            if not data:
                self._error(HTTPStatus.NOT_FOUND, "mail")
                return
            self._json(HTTPStatus.OK, data)
        elif path == "/api/search":
            self._json(HTTPStatus.OK, webstate.search(app, str(q.get("q", ""))[:100]))
        elif self._profile_blocked(path):
            return
        else:
            self._api_get_pages(path, q)

    def _profile_blocked(self, path: str) -> bool:
        if self.web.app.simple_ui and path.startswith(RADIO_ONLY):
            self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "profile", "lines": [
                {"text": "Not available in the MeshCom client.", "tag": "warn"}]})
            return True
        return False

    def _api_get_pages(self, path: str, q: dict) -> None:
        app = self.web.app
        if path.startswith("/api/bbs") and not pages.bbs_available(app):
            self._error(HTTPStatus.NOT_FOUND, "bbs")
            return
        if path == "/api/bbs":
            self._json(HTTPStatus.OK, pages.bbs_overview(app))
        elif path == "/api/bbs/list":
            data = pages.bbs_list(app, _int(q.get("rubric")))
            if data is None:
                self._error(HTTPStatus.NOT_FOUND, "rubric")
            else:
                self._json(HTTPStatus.OK, data)
        elif path == "/api/bbs/check":
            try:
                since = float(q.get("since") or 0)
            except ValueError:
                since = 0.0
            self._json(HTTPStatus.OK, pages.bbs_check(app, since, _int(q.get("last"))))
        elif path == "/api/bbs/msg":
            msg = pages.bbs_message(app, _int(q.get("rubric")), _int(q.get("no")))
            if msg is None:
                self._error(HTTPStatus.NOT_FOUND, "message")
            else:
                self._json(HTTPStatus.OK, pages._box_item(app, msg, body=True))
        elif path == "/api/bbs/attachment":
            hit = pages.bbs_attachment(app, _int(q.get("rubric")), _int(q.get("no")))
            if hit is None:
                self._error(HTTPStatus.NOT_FOUND, "attachment")
            else:
                self._download(hit[0], hit[1])
        elif path == "/api/bbs/7plus":
            self._json(HTTPStatus.OK, pages.bbs_7plus_list(app))
        elif path == "/api/bbs/7plus/download":
            hit = pages.bbs_7plus_download(app, q.get("id", ""))
            if hit is None:
                self._error(HTTPStatus.NOT_FOUND, "7plus")
            else:
                self._download(hit[0], hit[1])
        elif path == "/api/convers":
            self._json(HTTPStatus.OK, pages.convers_state(app))
        elif path == "/api/broadcasts":
            try:
                flt = pages.broadcast_filter(q)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
            else:
                self._json(HTTPStatus.OK, pages.broadcasts(app, call=flt["call"],
                                                           call2=flt["call2"],
                                                           query=flt["q"],
                                                           from_day=flt["from"],
                                                           to_day=flt["to"]))
        elif path == "/api/mailmonitor":
            data = mailviews.mail_monitor_data(app, _int(q.get("limit")))
            if data is None:
                self._error(HTTPStatus.NOT_FOUND, "off")
            else:
                self._json(HTTPStatus.OK, data)
        elif path == "/api/mailreview":
            data = mailviews.mail_review_data(app)
            if data is None:
                self._error(HTTPStatus.NOT_FOUND, "off")
            else:
                self._json(HTTPStatus.OK, data)
        elif path == "/api/sf":
            if not webstate.bbs_admin_enabled(app):
                self._error(HTTPStatus.NOT_FOUND, "off")
            else:
                from . import sfadmin
                self._json(HTTPStatus.OK, sfadmin.sf_overview(app))
        elif path == "/api/sf/inbox":
            if not webstate.bbs_admin_enabled(app):
                self._error(HTTPStatus.NOT_FOUND, "off")
            else:
                from . import sfadmin
                self._json(HTTPStatus.OK, sfadmin.sf_inbox(
                    app,
                    scope=q.get("scope", "all"),
                    limit=_int(q.get("limit")),
                ))
        elif path == "/api/files":
            self._json(HTTPStatus.OK, {"dir": str(pages.receive_dir(app)),
                                       "files": pages.received_files(app),
                                       "max_size": min(app.cfg.getint("files", "max_size", 1048576),
                                                       chat_files.MAX_CHAT_FILE_BYTES),
                                       "text_only": True,
                                       "transfers": pages.transfers(app)})
        elif path == "/api/chat/voice":
            file = pages.voice_file(app, q.get("name", ""))
            if file is None:
                self._error(HTTPStatus.NOT_FOUND, "file")
            else:
                data = file.read_bytes()
                self._headers(HTTPStatus.OK, "application/octet-stream", len(data))
                if self.command != "HEAD":
                    self.wfile.write(data)
        elif path == "/api/files/get":
            file = pages.received_file(app, q.get("name", ""))
            if file is None:
                self._error(HTTPStatus.NOT_FOUND, "file")
            else:
                self._download(file, file.name)
        elif path == "/api/internet":
            if not webstate.internet_available(app):
                self._error(HTTPStatus.NOT_FOUND, "internet")
                return
            data = pages.internet_state(app)
            data["status"] = _lines(app.web_command("mi status"))
            data["queue"] = _lines(app.web_command("mi queue")) if data["local"] else []
            self._json(HTTPStatus.OK, data)
        elif path == "/api/stats":
            self._json(HTTPStatus.OK, webstats.stats(app))
        elif path == "/api/mheard":
            self._json(HTTPStatus.OK, pages.mheard_full(app))
        elif path == "/api/meshroute":
            self._json(HTTPStatus.OK, meshroute.get_state(app))
        elif path == "/api/hamnet":
            self._json(HTTPStatus.OK, hamnetkeys.state(app))
        elif path == "/api/blocklist":
            self._json(HTTPStatus.OK, webblocklist.state(app))
        elif path == "/api/setup":
            self._json(HTTPStatus.OK, websetup.get_setup(app))
        elif path == "/api/aprs/status":
            self._json(HTTPStatus.OK, webaprs.status(app))
        elif path == "/api/aprs/config":
            self._json(HTTPStatus.OK, webaprs.config_get(app))
        elif path == "/api/aprs/stations":
            if not webaprs.enabled(app):
                self._error(HTTPStatus.CONFLICT, "disabled")
            else:
                try:
                    hours = float((q.get("hours") or ["24"])[0])
                except (TypeError, ValueError):
                    hours = 24.0
                res = webaprs.stations(app, since_hours=max(0.1, min(hours, 24.0 * 30)))
                self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT, res)
        elif path == "/api/aprs/packets":
            if not webaprs.enabled(app):
                self._error(HTTPStatus.CONFLICT, "disabled")
            else:
                limit = _int((q.get("limit") or ["100"])[0]) or 100
                offset = _int((q.get("offset") or ["0"])[0]) or 0
                res = webaprs.packets(app, limit=limit, offset=max(0, offset))
                self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT, res)
        elif path == "/api/radios":
            self._json(HTTPStatus.OK, webradios.get_radios(app))
        elif path == "/api/audio":
            self._json(HTTPStatus.OK, webaudio.get_audio(app))
        elif path == "/api/audio/txtest":
            code, res = webaudio.txtest_status(app)
            self._json(HTTPStatus(code), res)
        elif path == "/api/update":
            data = webupdate.update_status(app)
            if data is None:
                self._error(HTTPStatus.NOT_FOUND, "off")
            else:
                self._json(HTTPStatus.OK, data)
        elif path == "/api/update/report":
            rpath = webupdate.report_path(app)
            if rpath is None:
                self._error(HTTPStatus.NOT_FOUND, "report")
            else:
                self._stream_download(rpath, f"gnos-update-report-{int(time.time())}.zip",
                                      "application/zip")
        elif path == "/api/monitor":
            want = _int(q.get("limit"))
            limit = min(pages.MONITOR_MAX, want) if want > 0 else pages.MONITOR_LIMIT
            event_id = self.web.hub.last_id          # vor der Liste (keine Luecke)
            self._json(HTTPStatus.OK, {"items": pages.monitor_items(app, limit),
                                       "enabled": bool(app.monitor_enabled),
                                       "event_id": event_id})
        elif path == "/api/log":
            self._json(HTTPStatus.OK, pages.log_tail(app, _int(q.get("lines")) or 300))
        elif path == "/api/config":
            self._json(HTTPStatus.OK, {"path": str(app.cfg.path),
                                       "sections": pages.config_sections(app)})
        elif path == "/api/ukw":
            self._json(HTTPStatus.OK, pages.ukw_state(app))
        elif path == "/api/meshcom/node":
            from . import meshnode
            self._json(HTTPStatus.OK, meshnode.node_status(app))
        elif path == "/api/images":
            store = getattr(app, "image_store", None)
            if store is None:
                self._json(HTTPStatus.OK, {"items": [], "counts": {"count": 0, "unread": 0, "urgent": 0}, "config": {}})
                return
            is_central_sysop = bool(
                app.cfg.bbs_enabled
                and not (hasattr(app, "_imgsync_target") and app._imgsync_target())
            )
            self._json(HTTPStatus.OK, {
                "items": store.list_images(),
                "counts": store.counts(),
                "own_call": app.cfg.local_call,
                "can_delete_all": is_central_sysop,
                "bbs_admin": webstate.bbs_admin_enabled(app),
                "progress": app.get_img_progress() if hasattr(app, "get_img_progress") else {},
                "config": {
                    "enabled": app.cfg.getbool("images", "enabled", True),
                    "max_bytes": app.cfg.getint("images", "max_bytes", 6144),
                    "max_body_bytes": app.cfg.getint("images", "max_body_bytes", 32768),
                    "max_thumb_bytes": app.cfg.getint("images", "max_thumb_bytes", 4096),
                    "retention_days": app.cfg.getint("images", "retention_days", 7),
                    "ukw_offline_limit": app.cfg.getint("images", "ukw_offline_limit", 5),
                    "poll_minutes": app.cfg.getint("images", "poll_minutes", 60),
                },
            })
        elif path == "/api/images/thumb":
            store = getattr(app, "image_store", None)
            iid = (q.get("id") or "").strip().lower()
            raw, mime = store.get_thumb_bytes(iid) if store else (None, "")
            if raw is None:
                self._error(HTTPStatus.NOT_FOUND, "not_found")
                return
            self._headers(HTTPStatus.OK, mime or "image/avif", len(raw))
            if self.command != "HEAD":
                self.wfile.write(raw)
        elif path == "/api/images/body":
            store = getattr(app, "image_store", None)
            iid = (q.get("id") or "").strip().lower()
            raw, mime = store.get_body_bytes(iid) if store else (None, "")
            if raw is None:
                self._error(HTTPStatus.NOT_FOUND, "not_found")
                return
            ext = "c2" if mime == "audio/codec2" else ("avif" if mime == "image/avif" else "webp")
            hdrs = ()
            if (q.get("download") or "") in ("1", "true", "yes"):
                hdrs = (("Content-Disposition", f'attachment; filename="gnos-{iid[:12]}.{ext}"'),)
            self._headers(HTTPStatus.OK, mime or "image/avif", len(raw), hdrs)
            if self.command != "HEAD":
                self.wfile.write(raw)
        elif path == "/api/images/synclog":
            if not webstate.bbs_admin_enabled(app):
                self._error(HTTPStatus.NOT_FOUND, "off")
                return
            store = getattr(app, "image_store", None)
            iid = (q.get("id") or "").strip().lower()
            item = store.get_image(iid) if store else None
            if item is None:
                self._error(HTTPStatus.NOT_FOUND, "not_found")
                return
            entries = store.get_sync_log(iid)
            complete_count = sum(1 for e in entries if e.get("status") == "complete")
            self._json(HTTPStatus.OK, {
                "ok": True,
                "id": iid,
                "complete_count": complete_count,
                "entries": entries,
            })
        else:
            self._error(HTTPStatus.NOT_FOUND, "not_found")

    def _download(self, path: Path, name: str) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self._error(HTTPStatus.NOT_FOUND, "file")
            return
        self._download_data(data, name)

    def _download_data(self, data: bytes, name: str) -> None:
        from urllib.parse import quote
        ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name)
        disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"
        self._headers(HTTPStatus.OK, "application/octet-stream", len(data),
                      (("Content-Disposition", disp),))
        if self.command != "HEAD":
            self.wfile.write(data)

    def _stream_download(self, path: Path, name: str, ctype: str = "application/octet-stream") -> None:
        try:
            size = path.stat().st_size
            fh = path.open("rb")
        except OSError:
            self._error(HTTPStatus.NOT_FOUND, "file")
            return
        try:
            ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name)
            self._headers(HTTPStatus.OK, ctype, size,
                          (("Content-Disposition", f'attachment; filename="{ascii_name}"'),))
            if self.command != "HEAD":
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        finally:
            fh.close()

    def _events(self, sess, query: dict) -> None:
        hub = self.web.hub
        raw = self.headers.get("Last-Event-ID") or (query.get("last") or ["0"])[0]
        try:
            last = int(raw)
        except ValueError:
            last = 0
        self._headers(HTTPStatus.OK, "text/event-stream; charset=utf-8", None,
                      (("Connection", "keep-alive"), ("X-Accel-Buffering", "no")))
        self.close_connection = True
        try:
            # Neustart des Servers oder zu alt: Browser laedt den Zustand neu
            if last < 0:
                last = 0
            resync = last > hub.last_id
            if resync:
                last = 0
            self.wfile.write(f"retry: 3000\nevent: hello\ndata: {json.dumps({'last': hub.last_id})}\n\n"
                             .encode("utf-8"))
            if resync:
                self.wfile.write(b"event: resync\ndata: {}\n\n")
            self.wfile.flush()
            quiet = time.time()
            while not self.web.stopping.is_set():
                if self.web.sessions.get(sess.sid, touch=False) is None:
                    self.wfile.write(b"event: logout\ndata: {}\n\n")
                    break
                events = hub.since(last, 1.0)
                if events and events[0][0] > last + 1 and last:
                    self.wfile.write(b"event: resync\ndata: {}\n\n")
                for eid, kind, data in events:
                    self.wfile.write(f"id: {eid}\nevent: {kind}\ndata: {data}\n\n".encode("utf-8"))
                    last = eid
                if events:
                    quiet = time.time()
                elif time.time() - quiet >= 15:
                    self.wfile.write(b": keepalive\n\n")
                    quiet = time.time()
                self.wfile.flush()
        except (OSError, ValueError):
            pass                                   # Browser weg

    # -- POST --------------------------------------------------------------
    def do_POST(self) -> None:
        self._post_body_read = False
        path = urlsplit(self.path).path
        if not self._same_origin():
            self._error(HTTPStatus.FORBIDDEN, "origin")
            return
        if path == "/api/login":
            self._login()
            return
        sess = self._session()
        if sess is None:
            self._error(HTTPStatus.UNAUTHORIZED, "login")
            return
        token = self.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(token.encode("utf-8"), sess.csrf.encode("utf-8")):
            self._error(HTTPStatus.FORBIDDEN, "csrf")
            return
        if self.web.app.quit_requested and path != "/api/quit":
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "shutting_down")
            return
        if path not in ("/api/logout", "/api/web/password") \
                and not (path in ("/api/backup/upload", "/api/backup/restore") and is_loopback(self.ip)) \
                and self.web.password_change_required():
            self._error(HTTPStatus.FORBIDDEN, "password_change_required")
            return
        if path == "/api/backup/upload":
            self._backup_upload()
            return
        if path == "/api/files/upload":
            if not self._profile_blocked(path):
                self._upload()
            return
        if path == "/api/bbs/upload":
            if not self._profile_blocked(path):
                self._guarded(self._bbs_upload)
            return
        body = self._body()
        if body is None:
            return
        if path == "/api/logout":
            self.web.sessions.drop(sess.sid)
            self._json(HTTPStatus.OK, {"ok": True}, (self._cookie("", 0),))
        elif path == "/api/command":
            line = str(body.get("line", ""))[:500]
            lines = self.web.app.web_command(line)
            self._json(HTTPStatus.OK, {"lines": _lines(lines)})
        else:
            self._guarded(self._api_post, path, body)

    def _api_post(self, path: str, body: dict) -> None:
        app = self.web.app
        if path == "/api/window/input":
            idx = body.get("index")
            if meshgroups.is_group_index(idx) is not None:
                res = app._web_meshgroups().input(idx, str(body.get("text", ""))[:1000])
            else:
                res = app.web_window_input(idx, str(body.get("text", ""))[:1000])
            self._result(res)
        elif path == "/api/window/cancel":
            idx = body.get("index")
            if meshgroups.is_group_index(idx) is not None:
                self._result(app._web_meshgroups().cancel(idx))
            else:
                self._result(app.web_window_cancel(idx))
        elif path == "/api/window/typing":
            self._result(app.web_window_typing(body.get("index")))
        elif path == "/api/window/seen":
            idx = body.get("index")
            if meshgroups.is_group_index(idx) is not None:
                app._web_meshgroups().seen(idx)
            else:
                app.web_window_seen(idx)
            self._json(HTTPStatus.OK, {"ok": True})
        elif path == "/api/meshgroup/set":
            self._result(app._web_meshgroups().set_group(
                body.get("slot"), str(body.get("group", ""))[:500]))
        elif path == "/api/radio/connect":
            self._result(app.web_connect(str(body.get("call", ""))[:20],
                                         str(body.get("port", ""))[:40],
                                         str(body.get("via", ""))[:40],
                                         relay=bool(body.get("relay", False))))
        elif path == "/api/mail/send":
            reply = body.get("reply_to")
            res = pages.mailbook_send(
                app, body.get("recipients", body.get("to", "")),
                str(body.get("subject", "")), str(body.get("body", "")),
                _int(reply) if reply not in (None, "") else None,
                attachment=body.get("attachment"))
            self._result(res)
        elif path == "/api/mail/addressbook":
            self._result(pages.mailbook_save(app, body.get("contacts"), body.get("lists")))
        elif path == "/api/mail/read":
            msg = app.store.get(_int(body.get("id")))
            if msg is not None and msg.direction == "in":
                app.store.mark_read(msg.id)
            self._json(HTTPStatus.OK, {"ok": msg is not None})
        elif path == "/api/mail/delete":
            msg = app.store.get(_int(body.get("id")))
            if msg is None:
                self._error(HTTPStatus.NOT_FOUND, "mail")
            elif msg.direction == "out" and msg.state in ("queued", "deferred"):
                self._json(HTTPStatus.CONFLICT, {"ok": False, "error": "waiting",
                                                 "lines": _lines([("A waiting mail can only be "
                                                                   "blocked (del).", "warn")])})
            else:
                app.store.delete(msg.id)
                self.web.log.info("web: mail #%s deleted", msg.id)
                self._json(HTTPStatus.OK, {"ok": True})
        elif path == "/api/mail/delete_all":
            folder = str(body.get("folder", ""))
            if folder not in webstate.FOLDERS:
                self._error(HTTPStatus.BAD_REQUEST, "folder")
            elif folder == "queue":
                self._json(HTTPStatus.CONFLICT, {"ok": False, "error": "waiting",
                                                 "lines": _lines([("Waiting mails can only be "
                                                                   "blocked (del).", "warn")])})
            else:
                if folder == "inbox":
                    ids = [m.id for m in app.store.list_inbox(100000)]
                else:
                    out = app.store.list_outbox(100000)
                    mstate = "failed" if folder == "blocked" else "sent"
                    ids = [m.id for m in out if m.state == mstate]
                for mid in ids:
                    app.store.delete(mid)
                self.web.log.info("web: %s mails deleted from %s", len(ids), folder)
                self._json(HTTPStatus.OK, {"ok": True, "deleted": len(ids)})
        elif path == "/api/mail/queue":
            action = str(body.get("action", ""))
            mid = _int(body.get("id"))
            cmds = {"kick": f"kick {mid}", "block": f"del {mid}", "kick_all": "kick all",
                    "check": "check"}
            if action not in cmds or (action in ("kick", "block") and mid <= 0):
                self._error(HTTPStatus.BAD_REQUEST, "action")
                return
            self._json(HTTPStatus.OK, {"ok": True, "lines": _lines(app.web_command(cmds[action]))})
        elif self._profile_blocked(path):
            return
        else:
            self._api_post_pages(path, body)

    def _api_post_pages(self, path: str, body: dict) -> None:
        app = self.web.app
        cmd = app.web_command
        text = lambda key, n=500: str(body.get(key, ""))[:n]
        if path == "/api/backup/create":
            code, res = webbackup.start_export(app, bool(body.get("include_logs", True)))
            self._json(HTTPStatus(code), res)
            return
        if path == "/api/backup/set_dir":
            res = webbackup.set_dir(app, body.get("path", ""))
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
            return
        if path == "/api/backup/restore":
            if self.web.password_change_required() and body.get("file"):
                self._error(HTTPStatus.FORBIDDEN, "password_change_required")
                return
            code, res = webbackup.request_restore(app, body)
            self._json(HTTPStatus(code), res)
            return
        if path == "/api/backup/delete":
            code, res = webbackup.delete_backup(app, str(body.get("file", "")))
            self._json(HTTPStatus(code), res)
            return
        if path == "/api/backup/delete_all":
            code, res = webbackup.delete_all_backups(app)
            self._json(HTTPStatus(code), res)
            return
        if path.startswith("/api/bbs") and not pages.bbs_available(app):
            self._error(HTTPStatus.NOT_FOUND, "bbs")
            return
        if path == "/api/bbs/post":
            self._result(pages.bbs_post(app, _int(body.get("rubric")), text("title", 300),
                                        str(body.get("body", "")), text("attachment", 64),
                                        text("att_name", 200), text("dist", 16)))
        elif path == "/api/bbs/7plus/post":
            self._result(pages.bbs_7plus_post(
                app,
                _int(body.get("rubric")),
                text("title", 300),
                str(body.get("body", "")),
                text("attachment", 64),
                text("att_name", 200),
                text("dist", 16),
                _int(body.get("parts")),
                _int(body.get("max_lines")),
            ))
        elif path == "/api/bbs/7plus/scan":
            self._json(HTTPStatus.OK, pages.bbs_7plus_list(app))
        elif path == "/api/bbs/7plus/delete":
            self._result(pages.bbs_7plus_delete(app, text("id", 120)))
        elif path == "/api/bbs/visit":
            self._json(HTTPStatus.OK, pages.bbs_visit(app))
        elif path == "/api/bbs/delete":
            self._result(pages.bbs_delete(app, _int(body.get("rubric")), _int(body.get("no"))))
        elif path == "/api/bbs/rubric":
            self._result(pages.bbs_create_rubric(app, text("name", 40)))
        elif path == "/api/bbs/sync":
            self._result({"ok": True, "lines": cmd("mb now")})
        elif path == "/api/bbs/sync_rubrics":
            raw = body.get("rubrics", [])
            self._result(pages.bbs_save_sync_rubrics(app, raw if isinstance(raw, list) else []))
        elif path == "/api/bbs/mybbs":
            self._result(pages.bbs_set_mybbs(app, str(body.get("mybbs", ""))))
        elif path in ("/api/sf/kick", "/api/sf/schedule", "/api/sf/ini", "/api/sf/user"):
            if not webstate.bbs_admin_enabled(app):
                self._error(HTTPStatus.NOT_FOUND, "off")
                return
            from . import sfadmin
            if path == "/api/sf/kick":
                self._json(HTTPStatus.OK, sfadmin.sf_kick(app, text("partner", 30)))
            elif path == "/api/sf/schedule":
                self._json(HTTPStatus.OK, sfadmin.sf_set_schedule(app, text("partner", 30), text("schedule", 20)))
            elif path == "/api/sf/ini":
                self._json(HTTPStatus.OK, sfadmin.sf_save_fwd_ini(app, str(body.get("content", ""))))
            elif path == "/api/sf/user":
                self._json(HTTPStatus.OK, sfadmin.sf_user_action(
                    app, text("action", 16), text("call", 30), str(body.get("password", "")), text("role", 16)))
        elif path == "/api/convers/join":
            self._result(pages.convers_join(app))
        elif path == "/api/convers/leave":
            self._result(pages.convers_leave(app))
        elif path == "/api/broadcast/send":
            msg = pages._clean(text("text"))
            if not msg:
                self._result({"ok": False, "lines": [("Broadcast empty.", "warn")]})
                return
            prio = bool(body.get("prio"))
            wire_msg = f"[PRIO] {msg}" if (prio and msg[:7].lower() != "[prio] ") else msg
            self._result({"ok": True, "lines": pages.run_in_window(app, app.windows[2],
                                                                   f"broadcast {wire_msg}")})
        elif path == "/api/broadcast/seen":
            pages.broadcasts_seen(app)
            self._json(HTTPStatus.OK, {"ok": True})
        elif path == "/api/broadcast/clear":
            self._result({"ok": True, "lines": pages.run_in_window(app, app.windows[2], "bcclear")})
        elif path == "/api/broadcast/delete":
            self._result(app._bcadmin_delete_web(str(body.get("call", "")),
                                                 str(body.get("text", "")), body.get("ts")))
        elif path == "/api/broadcast/block":
            if not app._bcadmin_is_admin():
                self._error(HTTPStatus.NOT_FOUND, "not_found")
                return
            self._result(app._bcadmin_block_web(text("call"), str(body.get("text", ""))))
        elif path == "/api/broadcast/unblock":
            if not app._bcadmin_is_admin():
                self._error(HTTPStatus.NOT_FOUND, "not_found")
                return
            self._result(app._bcadmin_unblock_web(text("pattern", 200)))
        elif path == "/api/beacon/send":
            msg = pages._clean(text("text"))
            self._result({"ok": True, "lines": cmd(f"beacon {msg}".strip())})
        elif path == "/api/digipeat":
            self._result({"ok": True, "lines": cmd("digipeat " + ("on" if body.get("on") else "off"))})
        elif path == "/api/ports/action":
            port, action = pages._clean(text("port", 40)), text("action", 10)
            if (port not in app.ports and port not in app.cfg.configured_port_names()) \
                    or action not in ("on", "off"):
                self._error(HTTPStatus.BAD_REQUEST, "port")
                return
            self._result({"ok": True, "lines": cmd(f"port {port} {action}")})
        elif path == "/api/modem":
            port, mode = pages._clean(text("port", 40)), text("mode", 10)
            if port not in app.ports or mode not in ("auto", "mercury", "direwolf"):
                self._error(HTTPStatus.BAD_REQUEST, "modem")
                return
            self._result({"ok": True, "lines": cmd(f"modem {port} {mode}")})
        elif path == "/api/hamnet/station":
            res = hamnetkeys.station_action(app, text("action", 10), text("call", 20))
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/hamnet/secret":
            res = hamnetkeys.set_secret(app, str(body.get("secret", ""))[:200])
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/blocklist":
            res = webblocklist.action(app, text("action", 10), text("call", 20))
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/mheard/clear":
            self._result({"ok": True, "lines": cmd("mhclear")})
        elif path == "/api/mheard/request":
            self._result(pages.mheard_request(app))
        elif path == "/api/meshroute/kick":
            self._json(HTTPStatus.OK, meshroute.kick(app))
        elif path == "/api/meshroute/find":
            self._json(HTTPStatus.OK, meshroute.find(app, body.get("call")))
        elif path == "/api/internet/send":
            if not webstate.internet_available(app):
                self._error(HTTPStatus.NOT_FOUND, "internet")
                return
            self._result(pages.internet_send(app, text("to", 200), text("subject", 300),
                                             str(body.get("body", "")),
                                             attachment=body.get("attachment")))
        elif path == "/api/internet/action":
            action, arg = text("action", 20), pages._clean(text("arg", 100))
            tokens = arg.split()
            safe = all(re.fullmatch(r"[A-Za-z0-9@._%+\-]{1,80}", tok) for tok in tokens)
            bad = (action not in pages.INTERNET_ACTIONS or not safe
                   or (action in ("grant", "reject") and len(tokens) != 1)
                   or (action in ("allow", "deny") and len(tokens) not in (1, 2))
                   or (action == "list" and len(tokens) > 1))
            if bad:
                self._error(HTTPStatus.BAD_REQUEST, "action")
                return
            self._result({"ok": True, "lines": cmd(f"mi {action} {arg}".strip())})
        elif path == "/api/monitor/clear":
            self._result({"ok": True, "lines": cmd("monitor clear")})
        elif path == "/api/config/set":
            self._result(pages.config_set(app, text("section", 60), text("key", 60),
                                          text("value", 1000)))
        elif path == "/api/ukw/set":
            if not isinstance(body.get("enabled"), bool):
                self._error(HTTPStatus.BAD_REQUEST, "enabled")
                return
            res = pages.set_ukw(app, body["enabled"])
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.FORBIDDEN, res)
        elif path == "/api/audio/volume":
            code, res = webaudio.set_volume(app, body)
            self._json(HTTPStatus(code), res)
        elif path == "/api/audio/agc":
            code, res = webaudio.set_agc(app, body)
            self._json(HTTPStatus(code), res)
        elif path == "/api/audio/txtest/start":
            code, res = webaudio.txtest_start(app, body)
            self._json(HTTPStatus(code), res)
        elif path == "/api/audio/txtest/stop":
            code, res = webaudio.txtest_stop(app)
            self._json(HTTPStatus(code), res)
        elif path == "/api/radios/scan":
            code, res = webradios.scan_radios(app)
            self._json(HTTPStatus(code), res)
        elif path == "/api/radios/test":
            code, res = webradios.test_radio(app, body)
            self._json(HTTPStatus(code), res)
        elif path == "/api/radios/add":
            res = webradios.add_radio(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/radios/activate":
            code, res = webradios.activate_radio(app, body, force=bool(body.get("force")))
            self._json(HTTPStatus(code), res)
        elif path == "/api/radios/confirm":
            self._json(HTTPStatus.OK, webradios.confirm_radio(app))
        elif path == "/api/radios/revert":
            code, res = webradios.revert_radio(
                app, force=bool(body.get("force")),
                accept_missing=bool(body.get("accept_missing")))
            self._json(HTTPStatus(code), res)
        elif path == "/api/radios/rename":
            res = webradios.rename_radio(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/radios/ident":
            res = webradios.set_ident_radio(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/radios/delete":
            res = webradios.delete_radio(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/setup/preview":
            res = websetup.preview_setup(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/setup/hamnet-check":
            res = websetup.check_hamnet(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/setup/apply":
            res = websetup.apply_setup(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/setup/restart":
            code, res = websetup.request_restart(app, force=bool(body.get("force")))
            self._json(HTTPStatus(code), res)
        elif path == "/api/quit":
            code, res = websetup.request_quit(app)
            try:
                self._json(HTTPStatus(code), res)
            finally:
                if res.get("quitting"):
                    websetup.start_quit(app)
        elif path in ("/api/update/check", "/api/update/prepare", "/api/update/restart",
                      "/api/update/cancel", "/api/update/dismiss"):
            action = path.rsplit("/", 1)[-1]
            try:
                data = webupdate.run_action(app, action, force=bool(body.get("force")))
            except Exception as exc:
                if webupdate.is_state_error(exc):
                    self._json(HTTPStatus.CONFLICT, {"error": str(exc) or "invalid state"})
                else:
                    raise
            else:
                if data is None:
                    self._error(HTTPStatus.NOT_FOUND, "off")
                else:
                    self._json(HTTPStatus.OK, data)
        elif path == "/api/aprs/config":
            res = webaprs.config_save(app, body)
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/aprs/send":
            if not webaprs.enabled(app):
                self._json(HTTPStatus.CONFLICT, {"ok": False, "sent": [],
                                                 "errors": ["APRS is disabled."]})
            else:
                res = webaprs.send(app, body)
                self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/aprs/igate/check":
            res = webaprs.igate_check(app, body)
            self._json(HTTPStatus.OK, res)
        elif path == "/api/meshcom/node":
            from . import meshnode
            res = meshnode.save_meshcom_node(
                app,
                enabled=bool(body.get("enabled", True)),
                node_call=text("node_call", 20),
                node_ip=text("node_ip", 80),
                port=body.get("port", 1799),
                password=str(body.get("password", ""))[:100],
            )
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/meshcom/node/validate":
            from . import meshnode
            res = meshnode.validate_meshcom_node(
                enabled=bool(body.get("enabled", True)),
                node_call=text("node_call", 20),
                node_ip=text("node_ip", 80),
                port=body.get("port", 1799),
            )
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/meshcom/node/check":
            from . import meshnode
            res = meshnode.probe_node(
                app,
                node_ip=text("node_ip", 80),
                node_call=text("node_call", 20),
                password=str(body.get("password", ""))[:100],
            )
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/meshcom/node/configure":
            from . import meshnode
            res = meshnode.configure_node_extudp(
                app,
                node_ip=text("node_ip", 80),
                extudp_ip=text("extudp_ip", 80),
                password=str(body.get("password", ""))[:100],
                reboot=bool(body.get("reboot", True)),
            )
            self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        elif path == "/api/images/upload":
            import base64 as _b64
            store = getattr(app, "image_store", None)
            if store is None:
                self._error(HTTPStatus.NOT_FOUND, "off")
                return
            try:
                img_bytes = _b64.b64decode(str(body.get("image_b64", "")).encode("ascii"), validate=True)
                raw_thumb = str(body.get("thumb_b64", "") or "")
                thumb_bytes = _b64.b64decode(raw_thumb.encode("ascii"), validate=True) if raw_thumb else b""
            except Exception:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid_base64"})
                return
            max_body = app.cfg.getint("images", "max_body_bytes", 32768)
            max_thumb = app.cfg.getint("images", "max_thumb_bytes", 4096)
            if not img_bytes or len(img_bytes) > max_body:
                self.web.log.warning("images: upload rejected (image_too_large: %d > %d)",
                                     len(img_bytes), max_body)
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "image_too_large"})
                return
            if len(thumb_bytes) > max_thumb:
                self.web.log.warning("images: upload rejected (thumb_too_large: %d > %d)",
                                     len(thumb_bytes), max_thumb)
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "thumb_too_large"})
                return
            try:
                dur = float(body.get("duration") or 0.0)
            except (TypeError, ValueError):
                dur = 0.0
            try:
                entry = store.add_local_image(
                    sender=app.cfg.local_call,
                    image_bytes=img_bytes,
                    mime=text("mime", 30) or "image/avif",
                    thumb_bytes=thumb_bytes,
                    thumb_mime=text("thumb_mime", 30) or "",
                    text=text("text", 240),
                    priority=text("priority", 16) or "normal",
                    duration=dur,
                )
            except ValueError as exc:
                self.web.log.warning("images: upload rejected (%s)", exc)
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self.web.log.info("images: uploaded %s (%d B, prio=%s)",
                              entry.get("id", ""), len(img_bytes),
                              entry.get("priority", "normal"))
            changed = bool(entry.pop("_changed", True))
            if changed and hasattr(app, "trigger_imgsync_now"):
                app.trigger_imgsync_now()
            self._json(HTTPStatus.OK, {"ok": True, "item": {k: v for k, v in entry.items() if k != "thumb_b64"}})
        elif path == "/api/images/fetch":
            iid = text("id", 80).lower()
            if hasattr(app, "start_image_fetch"):
                status, detail = app.start_image_fetch(iid)
                if status == "accepted":
                    self._json(HTTPStatus.OK, {"ok": True, "started": True, "status": status, "id": iid})
                elif status == "already_present":
                    self._json(HTTPStatus.OK, {"ok": True, "started": False, "status": status, "detail": detail, "id": iid})
                elif status == "already_running":
                    self._json(HTTPStatus.CONFLICT, {"ok": False, "started": False, "status": status, "error": detail, "detail": detail, "id": iid})
                else:
                    http_status = HTTPStatus.NOT_FOUND if detail == "not_found" else HTTPStatus.BAD_REQUEST
                    self._json(http_status, {"ok": False, "started": False, "status": "rejected", "error": detail, "detail": detail, "id": iid})
                return
            if not hasattr(app, "fetch_image_body_now"):
                self._error(HTTPStatus.NOT_FOUND, "off")
                return
            import threading as _thr
            _thr.Thread(
                target=app.fetch_image_body_now,
                args=(iid,),
                name=f"img-fetch-{iid[:8]}",
                daemon=True,
            ).start()
            self._json(HTTPStatus.OK, {"ok": True, "started": True, "status": "accepted", "id": iid})
        elif path == "/api/images/cancel":
            prog = app.cancel_imgsync() if hasattr(app, "cancel_imgsync") else {}
            self._json(HTTPStatus.OK, {"ok": True, "progress": prog})
        elif path == "/api/images/delete":
            store = getattr(app, "image_store", None)
            iid = text("id", 80).lower()
            if store is None:
                self._error(HTTPStatus.NOT_FOUND, "off")
                return
            is_central_sysop = bool(
                app.cfg.bbs_enabled
                and not (hasattr(app, "_imgsync_target") and app._imgsync_target())
            )
            ok, detail = store.delete_image(iid, app.cfg.local_call, is_sysop=is_central_sysop)
            if ok and hasattr(app, "trigger_imgsync_now"):
                app.trigger_imgsync_now()
            self._json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok, "detail": detail})
        elif path == "/api/images/sync":
            if hasattr(app, "trigger_imgsync_now"):
                app.trigger_imgsync_now()
            self._json(HTTPStatus.OK, {"ok": True})
        elif path == "/api/images/seen":
            store = getattr(app, "image_store", None)
            if store is not None:
                store.mark_seen()
            self._json(HTTPStatus.OK, {"ok": True})
        elif path == "/api/web/password":
            res = pages.change_password(app, text("current", 200), text("new", 200),
                                        text("repeat", 200))
            if res.get("ok"):
                self.web.log.info("web: password changed from %s", self.ip)
            self._result(res)
        else:
            self._error(HTTPStatus.NOT_FOUND, "not_found")

    def _backup_upload(self) -> None:
        """Backup-Datei (roher Inhalt) hochladen und pruefen."""
        app = self.web.app
        q = parse_qs(urlsplit(self.path).query)
        name = q.get("name", ["backup.gnosbackup"])[0]
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length <= 0 or length > webbackup.MAX_UPLOAD_BYTES:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > 0 else HTTPStatus.BAD_REQUEST,
                       {"ok": False, "error": "too_large" if length > 0 else "empty",
                        "lines": [{"text": "Backup file too large or empty.", "tag": "warn"}]})
            self.close_connection = True
            return
        try:
            res = webbackup.save_upload(app, self.rfile, length, name)
        except webbackup.UploadError as exc:
            lines = exc.lines or [{"text": f"Backup upload failed: {exc}", "tag": "warn"}]
            self._json(HTTPStatus(exc.status), {"ok": False, "error": str(exc),
                       "lines": lines})
            return
        self._post_body_read = True
        self._json(HTTPStatus.OK, res)

    def _upload(self) -> None:
        """Datei aus dem Browser (roher Inhalt) an die Verbindung eines
        Funkfensters senden: ``send <datei>`` wie an der Konsole."""
        app = self.web.app
        q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items() if v}
        limit = min(app.cfg.getint("files", "max_size", 1048576),
                    chat_files.MAX_CHAT_FILE_BYTES)
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length < 0 or length > limit:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "too_large",
                       "lines": [{"text": f"File too large (max. {limit} bytes).", "tag": "warn"}]})
            self.close_connection = True
            return
        data = self.rfile.read(length) if length else b""
        if len(data) != length:
            self.close_connection = True
            self._error(HTTPStatus.BAD_REQUEST, "upload_incomplete")
            return
        self._post_body_read = True
        win = app.web_find_window(q.get("index"))
        if win is None or app.web_window_kind(win) != "radio":
            self._error(HTTPStatus.NOT_FOUND, "window")
            return
        name = pages._clean(q.get("name", ""))[:120]
        if not name or not data:
            self._result({"ok": False, "lines": [("No file.", "warn")]})
            return
        reason = chat_files.reject_reason(name, data)
        if reason is not None:
            self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE if reason == chat_files.REJECT_TEXT
                       else HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                       {"ok": False, "error": "not_text" if reason == chat_files.REJECT_TEXT else "too_large",
                        "lines": [{"text": reason[0].upper() + reason[1:] + ".", "tag": "warn"}]})
            return
        try:
            path = pages.store_upload(app, name, data)
        except OSError as exc:
            self._result({"ok": False, "lines": [(f"File could not be stored: {exc}", "err")]})
            return
        self.web.log.info("web: file %s (%d B) uploaded for sending", path.name, len(data))
        self._result(app.web_window_input(win.index, f':send "{path}"'))

    def _bbs_upload(self) -> None:
        """Anhang fuer eine Mailbox-Nachricht (roher Inhalt); danach
        /api/bbs/post mit der Kennung (wie /upload im Mailbox-Fenster)."""
        app = self.web.app
        if not pages.bbs_available(app):
            self._error(HTTPStatus.NOT_FOUND, "bbs")
            return
        q = parse_qs(urlsplit(self.path).query)
        is_7plus = (q.get("mode", [""])[0] == "7plus")
        limit = pages.bbs_7plus_limit(app) if is_7plus else pages.bbs_attach_limit(app)
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length <= 0 or length > limit:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > 0 else HTTPStatus.BAD_REQUEST,
                       {"ok": False, "error": "too_large" if length > 0 else "empty",
                        "lines": [{"text": f"Attachment too large (max. {limit // 1024} KB)."
                                   if length > 0 else "No file.", "tag": "warn"}]})
            self.close_connection = True
            return
        data = self.rfile.read(length)
        if len(data) != length:
            self.close_connection = True
            self._error(HTTPStatus.BAD_REQUEST, "upload_incomplete")
            return
        self._post_body_read = True
        self._json(HTTPStatus.OK, {"ok": True, "token": pages.bbs_store_upload(app, data),
                                   "size": len(data)})

    def _guarded(self, fn, *args) -> None:
        """Fehler im Kern beantworten statt die Verbindung wortlos zu schliessen."""
        try:
            fn(*args)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception:
            self.web.log.exception("web: error in %s", args[0] if args else "?")
            now = time.time()
            self.web.errors = [t for t in self.web.errors if now - t < 3600] + [now]
            try:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "internal",
                           "lines": [{"text": "Internal error - see gnos.log.", "tag": "err"}]})
            except OSError:
                pass

    def _result(self, res: dict) -> None:
        data = dict(res)
        data["lines"] = _lines(data.get("lines", []))
        status = HTTPStatus.OK if data.get("ok") else (
            HTTPStatus.NOT_FOUND if data.get("error") == "window" else HTTPStatus.OK)
        self._json(status, data)

    def _login(self) -> None:
        ip = self.ip
        body = self._body()
        if body is None:
            return
        password = str(body.get("password", ""))
        throttle = self.web.throttle
        rest = throttle.begin(ip)
        if rest:
            self._error(HTTPStatus.TOO_MANY_REQUESTS, "locked", seconds=rest)
            return
        try:
            authenticated = auth.verify_password(password, auth.effective_hash(
                self.web.cfg.get("web", "password_hash", "")))
            if authenticated:
                throttle.success(ip)
            else:
                lock = throttle.failed(ip)
        finally:
            throttle.end(ip)
        if authenticated:
            sess = self.web.sessions.create(ip)
            self.web.log.info("web: login from %s", ip)
            self._json(HTTPStatus.OK, {
                "ok": True,
                "csrf": sess.csrf,
                "password_change_required": self.web.password_change_required(),
            }, (self._cookie(sess.sid),))
            return
        self.web.log.warning("web: failed login from %s%s", ip,
                             f" - locked for {lock // 60} min" if lock else "")
        if lock:
            self._error(HTTPStatus.TOO_MANY_REQUESTS, "locked", seconds=lock)
        else:
            self._error(HTTPStatus.UNAUTHORIZED, "wrong_password")


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _lines(lines) -> list:
    return [{"text": t, "tag": g} for t, g in lines]
