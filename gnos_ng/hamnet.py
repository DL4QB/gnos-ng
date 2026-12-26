"""HAMNET-Schnittstelle: AX.25 ueber KISS/TCP wie ein Funkkanal.

Betreibervorgabe 05.12.2026: Entfernte Stationen verbinden sich ueber
HAMNET (oder jedes andere IP-Netz) mit der zentralen Station (CSL) und
arbeiten dort genau wie ueber Funk: Connect, Mailbox, Convers, Mail an -7,
Broadcasts, Baken, MHeard, Monitor.

- ``modem = hamnet`` (Client): normaler ``KissClient`` zu ``host:kiss_port``
  (Vorgabe Port 8093).  Nach jedem Verbinden schickt der Port einen
  UI-Rahmen an ``ID`` (meldet das Rufzeichen beim Server an).
- ``modem = hamnet-server`` (zentrale Station): ``HamnetServer`` nimmt bis zu
  ``MAX_CLIENTS`` TCP-Verbindungen an und bildet daraus *einen* gemeinsamen
  Kanal: Was ein Client sendet, geht in den eigenen AX.25-Stack und an alle
  anderen angemeldeten Clients; was die Station sendet, geht an alle.

Zugang: alle IP-Adressen.  Standardmaessig offen fuer jedes gueltige
Rufzeichen (Schluesselpflicht aus, ``require_key = no``); mit
``require_key = yes`` gilt wieder ``allow``/``secrets`` (siehe unten).  Das erste gueltige Quellrufzeichen bindet die
Verbindung; spaetere Rahmen mit anderem Grundrufzeichen werden verworfen.
Ausnahme Digipeat (Betreiber 26.12.2026): Reicht ein angemeldeter Knoten
einen AX.25-Rahmen einer fremden Station weiter und steht dabei selbst mit
H-Bit im Digipeater-Pfad, wird der Rahmen durchgelassen (z.B. Rueckantwort
eines UKW-Clients ueber einen ueber HAMNET angebundenen Knoten).
Eine Verbindung bekommt erst Rahmen, wenn sie angemeldet ist.  Keine
Verschluesselung (Amateurfunk).

Anmeldung mit Schluessel (Betreiber 05.12.2026): Steht fuer das Rufzeichen
in ``secrets`` (``CALL:key, ...``) ein Schluessel, gilt die Verbindung erst
nach einem Anmelderahmen (UI an ``ID``) mit ``auth=<HMAC>``.  Der HMAC
(SHA-256, 32 Hex) geht ueber ``<nonce>|<Grundrufzeichen>``; die Nonce steht
in der Kennzeile und gilt nur fuer diese TCP-Verbindung (kein Wiederholen
einer mitgeschnittenen Anmeldung).  Der Schluessel selbst geht nie uebers
Netz.  Rahmen vor der Anmeldung werden verworfen; ohne Anmeldung nach
``LOGIN_TIMEOUT`` oder mit falschem Code: Zeile ``GNOS-HAMNET-ERR <grund>``
und Trennen.  Angenommen: Zeile ``GNOS-HAMNET-OK <call>``.  Rufzeichen nur
in ``allow`` (ohne Schluessel) melden sich wie bisher ohne Code an.

Beim Annehmen schickt der Server eine Kennzeile (ASCII, vor dem ersten
FEND); KISS-Decoder ignorieren sie, das Setup prueft damit, dass dort
wirklich gnos antwortet.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import queue
import secrets as _secrets
import select
import socket
import threading
import time
from typing import Callable, Iterable, Optional

from . import ax25
from .kiss import CMD_DATA, KissDecoder, make_frame
from .web.auth import LoginThrottle

DEFAULT_PORT = 8093
MAX_CLIENTS = 16
MAX_PENDING_PER_IP = 2
CLIENT_SENDQ_MAX = 256
GREETING_PREFIX = "GNOS-HAMNET"
ID_DEST = "ID"
OK_PREFIX = "GNOS-HAMNET-OK"
ERR_PREFIX = "GNOS-HAMNET-ERR"
LOGIN_TIMEOUT = 15.0
SECRET_ENV = "GNOS_HAMNET_SECRET"


def parse_allow(value) -> set[str]:
    """``"DL3MC, df4qb"`` -> ``{"DL3MC", "DF4QB"}`` (Grundrufzeichen)."""
    if isinstance(value, (set, list, tuple)):
        items: Iterable[str] = value
    else:
        items = str(value or "").replace(";", ",").replace(" ", ",").split(",")
    out = set()
    for item in items:
        item = item.strip().upper()
        if not item:
            continue
        out.add(item.split("-")[0])
    return out


def parse_secrets(value) -> dict:
    """``"DL3MC:abc, df4qb:xyz"`` -> ``{"DL3MC": "abc", "DF4QB": "xyz"}``.

    Eintraege ohne ``:`` oder mit leerem Schluessel werden uebergangen."""
    out: dict = {}
    for item in str(value or "").replace(";", ",").replace(" ", ",").split(","):
        call, sep, key = item.strip().partition(":")
        call = call.strip().upper().split("-")[0]
        key = key.strip()
        if sep and call and key:
            out[call] = key
    return out


def new_key() -> str:
    """Neuer Schluessel fuer eine Station (24 Hex-Zeichen)."""
    return _secrets.token_hex(12)


def auth_code(secret: str, nonce: str, call: str) -> str:
    """HMAC-SHA256 ueber ``<nonce>|<Grundrufzeichen>``, 32 Hex-Zeichen."""
    base = str(call or "").upper().split("-")[0]
    msg = f"{nonce}|{base}".encode("ascii", "replace")
    return hmac.new(str(secret).encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def greeting(local_call: str, version: str = "", nonce: str = "") -> bytes:
    text = f"{GREETING_PREFIX} {local_call} {version}".strip()
    if nonce:
        text += f" nonce={nonce}"
    return text.encode("ascii", "replace") + b"\r\n"


def parse_nonce(text: str) -> str:
    """Nonce aus der Kennzeile (``nonce=<hex>``), sonst leer."""
    for part in (text or "").split():
        if part.startswith("nonce="):
            return part[6:]
    return ""


def parse_auth(info: bytes) -> str:
    """``auth=<hex>`` aus dem Text des Anmelderahmens, sonst leer."""
    for part in bytes(info or b"").decode("ascii", "replace").split():
        if part.startswith("auth="):
            return part[5:]
    return ""


def parse_greeting(text: str) -> str:
    """Rufzeichen aus der Kennzeile ``GNOS-HAMNET <call> <version>`` (gross),
    sonst leer."""
    parts = (text or "").split()
    if len(parts) >= 2 and parts[0] == GREETING_PREFIX:
        return parts[1].upper()
    return ""


def parse_greeting_version(text: str) -> str:
    """Version aus der Kennzeile ``GNOS-HAMNET <call> <version>``, sonst leer."""
    from .mheard import validate_version
    parts = (text or "").split()
    if (len(parts) >= 3 and parts[0] == GREETING_PREFIX
            and not parts[2].startswith("nonce=")):
        return validate_version(parts[2])
    return ""


def parse_id_version(info: bytes) -> str:
    """Version aus dem Anmelderahmen ``gnos <version> hamnet``, sonst leer."""
    from .mheard import validate_version
    parts = bytes(info or b"").decode("ascii", "replace").split()
    if (len(parts) >= 3 and parts[0].lower() == "gnos"
            and parts[2].lower() == "hamnet"):
        return validate_version(parts[1])
    return ""


def reachable_bases(port) -> set:
    """Grundrufzeichen, die ueber diesen HAMNET-Port gerade erreichbar sind.

    Server: alle angemeldeten Clients.  Client: das Rufzeichen des Servers
    aus der Kennzeile, solange die TCP-Verbindung steht.  Die Verbindung
    selbst ist der Beweis - kein MHeard noetig (Betreiber 05.12.2026)."""
    modem = getattr(getattr(port, "cfg", None), "modem", "")
    transport = getattr(port, "transport", None)
    if transport is None or not getattr(port, "running", True):
        return set()
    if modem == "hamnet-server" and hasattr(transport, "clients"):
        return {c["call"].split("-")[0].upper() for c in transport.clients() if c.get("call")}
    if modem == "hamnet":
        try:
            if not transport.is_connected():
                return set()
        except Exception:
            return set()
        call = parse_greeting(getattr(transport, "greeting", ""))
        return {call.split("-")[0]} if call else set()
    return set()


def id_frame(local_call: str, version: str = "", auth: str = "") -> bytes:
    """UI-Rahmen, mit dem sich ein Client beim Server anmeldet."""
    text = f"gnos {version} hamnet".replace("  ", " ")
    if auth:
        text += f" auth={auth}"
    text = text.encode("ascii", "replace")
    return ax25.ui(ax25.parse_call(local_call), ax25.Address(ID_DEST), text).to_bytes()


class _Client:
    def __init__(self, sock: socket.socket, addr,
                 max_queue: int = CLIENT_SENDQ_MAX) -> None:
        self.sock = sock
        self.ip = addr[0] if isinstance(addr, tuple) else str(addr)
        self.addr = f"{addr[0]}:{addr[1]}" if isinstance(addr, tuple) else str(addr)
        self.call = ""                 # angemeldetes Grundrufzeichen
        self.lock = threading.Lock()
        self._tx_lock = threading.Lock()
        self._sendq: queue.Queue[Optional[bytes]] = queue.Queue(
            maxsize=max(1, int(max_queue)))
        self.decoder = KissDecoder()
        self.alive = True
        self.nonce = _secrets.token_hex(16)
        self.since = time.monotonic()

    def send(self, data: bytes) -> bool:
        with self.lock:
            if not self.alive:
                return False
            try:
                self._sendq.put_nowait(data)
                return True
            except queue.Full:
                self.alive = False
                return False

    def send_sync(self, data: bytes) -> bool:
        with self._tx_lock:
            if not self.alive:
                return False
            try:
                self.sock.sendall(data)
                return True
            except OSError:
                self.alive = False
                return False

    def next_send(self, timeout: float = 0.5) -> Optional[bytes]:
        return self._sendq.get(timeout=timeout)

    def close(self) -> None:
        with self.lock:
            self.alive = False
            while True:
                try:
                    self._sendq.get_nowait()
                except queue.Empty:
                    break
            try:
                self._sendq.put_nowait(None)
            except queue.Full:
                pass
        for fn in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                fn()
            except OSError:
                pass


class HamnetServer:
    """KISS-ueber-TCP-Server als gemeinsamer Kanal (Schnittstelle wie
    ``KissClient``: ``start``, ``stop``, ``is_connected``, ``send_ax25``,
    ``send_command``; Rueckrufe ``on_packet(port, cmd, payload)`` und
    ``on_status(state, detail)``)."""

    def __init__(self, host: str, port: int, local_call: str, allow,
                 on_packet: Callable[[int, int, bytes], None],
                 on_status: Optional[Callable[[str, str], None]] = None,
                 logger=None, max_clients: int = MAX_CLIENTS,
                 version: str = "", send_timeout: float = 5.0,
                 secrets=None, login_timeout: float = LOGIN_TIMEOUT,
                 filter_ui=None,
                 client_queue_size: int = CLIENT_SENDQ_MAX,
                 require_key: bool = False,
                 blocked=None) -> None:
        self.host = host or "0.0.0.0"
        self.port = int(port or DEFAULT_PORT)
        self.local_call = local_call
        self.keys = parse_secrets(secrets)
        self.allow = parse_allow(allow) | set(self.keys)
        # Schluesselpflicht: bei False ist HAMNET offen fuer jedes gueltige
        # Rufzeichen; mitgelieferte (gueltige) Schluessel werden weiter
        # akzeptiert und als "with key" gemeldet.
        self.require_key = bool(require_key)
        self.login_timeout = float(login_timeout)
        self.on_packet = on_packet
        self.on_status = on_status or (lambda state, detail: None)
        self.filter_ui = filter_ui
        # Sperrliste (nur Zentrale): Callable -> Liste gesperrter
        # Grundrufzeichen oder fertige Menge; wird bei jeder Anmeldung gelesen.
        self.blocked = blocked
        self.log = logger
        self.max_clients = max(1, int(max_clients))
        self.version = version
        self.send_timeout = send_timeout
        self.client_queue_size = max(1, int(client_queue_size))
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._listening = threading.Event()
        self._clients: list[_Client] = []
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.tx_frames = 0
        self.rx_frames = 0
        self.dropped = 0
        self.digipeated = 0
        self.rejected = 0
        self.throttle = LoginThrottle()

    # -- Lebenszyklus ---------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_accept,
                                         name="hamnet-accept", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock:
            try:
                sock.close()
            except OSError:
                pass
        with self._lock:
            clients, self._clients = self._clients, []
        for client in clients:
            client.close()
        self._listening.clear()

    def is_connected(self) -> bool:
        """Bereit, solange der Server lauscht (auch ohne Clients)."""
        return self._listening.is_set()

    def clients(self) -> list[dict]:
        """Angemeldete und wartende Verbindungen (fuer Status/Web)."""
        with self._lock:
            return [{"call": c.call, "addr": c.addr} for c in self._clients]

    def _blocked_calls(self) -> set:
        raw = self.blocked
        if raw is None:
            return set()
        try:
            values = raw() if callable(raw) else raw
        except Exception:
            return set()
        out = set()
        for value in values or ():
            base = str(value or "").strip().upper().split("-", 1)[0]
            if base:
                out.add(base)
        return out

    def _is_blocked(self, call) -> bool:
        base = str(call or "").strip().upper().split("-", 1)[0]
        return bool(base) and base in self._blocked_calls()

    def set_blocked(self, blocked) -> None:
        """Sperrliste im Betrieb ersetzen (Callable oder Menge)."""
        self.blocked = blocked

    def set_access(self, allow, secrets, require_key=None) -> None:
        """Zugangsliste, Schluessel und Schluesselpflicht im Betrieb ersetzen.

        Angemeldete Verbindungen von Rufzeichen, die nicht mehr erlaubt
        sind, werden getrennt; ohne Schluesselpflicht bleibt jede gueltige
        Verbindung offen."""
        keys = parse_secrets(secrets)
        with self._lock:
            old_keys = self.keys
            self.keys = keys
            self.allow = parse_allow(allow) | set(keys)
            if require_key is not None:
                self.require_key = bool(require_key)
            if self.require_key:
                gone = [c for c in self._clients if c.call and
                        (c.call not in self.allow or old_keys.get(c.call) != keys.get(c.call))]
            else:
                gone = []
            for client in gone:
                client.alive = False
        for client in gone:
            self._drop(client, "access requirements changed")

    def drop_call(self, call: str, reason: str = "key renewed") -> int:
        """Alle Verbindungen eines Grundrufzeichens trennen; Anzahl."""
        base = str(call or "").upper().split("-")[0]
        with self._lock:
            hit = [c for c in self._clients if c.call == base]
        for client in hit:
            self._drop(client, reason)
        return len(hit)

    def wait_listening(self, timeout: float = 5.0) -> bool:
        return self._listening.wait(timeout)

    @property
    def bound_port(self) -> int:
        sock = self._sock
        try:
            return sock.getsockname()[1] if sock else self.port
        except OSError:
            return self.port

    # -- Senden ---------------------------------------------------------
    def send_ax25(self, payload: bytes, port: int = 0) -> bool:
        """Eigene Aussendung: an alle angemeldeten Clients (wie Funk)."""
        self.tx_frames += 1
        self._relay(make_frame(payload, port=0, command=CMD_DATA), None)
        return True

    def send_command(self, cmd: int, value_bytes: bytes, port: int = 0) -> bool:
        return False          # keine Modemparameter

    def _relay(self, data: bytes, origin: Optional[_Client]) -> None:
        with self._lock:
            targets = [c for c in self._clients if c is not origin and c.call]
        for client in targets:
            if not client.send(data):
                self.dropped += 1
                self._drop(client, "send queue full")

    # -- Threads --------------------------------------------------------
    def _note(self, text: str, level: str = "info") -> None:
        if self.log:
            getattr(self.log, level, self.log.info)("HAMNET: %s", text)
        try:
            self.on_status("hamnet", text)
        except Exception:
            pass

    def _run_accept(self) -> None:
        while not self._stop.is_set():
            try:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind((self.host, self.port))
                srv.listen(8)
                srv.settimeout(0.5)
            except OSError as exc:
                self._note(f"cannot listen on {self.host}:{self.port}: {exc}", "warning")
                try:
                    srv.close()
                except (OSError, UnboundLocalError):
                    pass
                if self._stop.wait(10):
                    return
                continue
            self._sock = srv
            self._listening.set()
            self.on_status("connected", f"listening on {self.host}:{self.bound_port}")
            if self.log:
                self.log.info("HAMNET: listening on %s:%s, allowed: %s (with key: %s, require key: %s)",
                              self.host, self.bound_port,
                              ", ".join(sorted(self.allow)) or "nobody",
                              ", ".join(sorted(self.keys)) or "none",
                              "yes" if self.require_key else "no")
            while not self._stop.is_set():
                try:
                    conn, addr = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                self._accept(conn, addr)
            self._listening.clear()
            try:
                srv.close()
            except OSError:
                pass

    def _accept(self, conn: socket.socket, addr) -> None:
        conn.settimeout(self.send_timeout)
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        client = _Client(conn, addr, max_queue=self.client_queue_size)
        if self.throttle.locked_for(client.ip) > 0:
            self.rejected += 1
            client.send_sync(f"{ERR_PREFIX} too many failed logins - try later\r\n".encode("ascii", "replace"))
            self._note(f"{client.addr} refused: too many failed logins", "warning")
            client.close()
            return
        with self._lock:
            full = len(self._clients) >= self.max_clients
            pending_busy = (not full and sum(
                1 for c in self._clients if not c.call and c.ip == client.ip
            ) >= MAX_PENDING_PER_IP)
            if not full and not pending_busy:
                self._clients.append(client)
        if full:
            self.rejected += 1
            self._note(f"{client.addr} refused: {self.max_clients} connections in use", "warning")
            client.close()
            return
        if pending_busy:
            self.rejected += 1
            client.send_sync(f"{ERR_PREFIX} busy\r\n".encode("ascii", "replace"))
            self._note(f"{client.addr} refused: too many pending connections", "warning")
            client.close()
            return
        client.send(greeting(self.local_call, self.version, client.nonce))
        self._note(f"{client.addr} connected")
        threading.Thread(target=self._run_client_writer, args=(client,),
                         name="hamnet-writer", daemon=True).start()
        threading.Thread(target=self._run_client, args=(client,),
                         name="hamnet-client", daemon=True).start()

    def _reject(self, client: _Client, reason: str, text: str) -> None:
        """Anmeldung ablehnen: Grund an den Client, Meldung, danach trennen."""
        self.rejected += 1
        client.send_sync(f"{ERR_PREFIX} {reason}\r\n".encode("ascii", "replace"))
        self._note(f"{client.addr}: {text} - connection closed", "warning")

    def _drop(self, client: _Client, reason: str) -> None:
        with self._lock:
            if client not in self._clients:
                return
            self._clients.remove(client)
        client.close()
        who = f"{client.call} ({client.addr})" if client.call else client.addr
        self._note(f"{who} disconnected ({reason})")

    def _run_client_writer(self, client: _Client) -> None:
        drop_needed = False
        try:
            while not self._stop.is_set() and client.alive:
                try:
                    data = client.next_send(timeout=0.5)
                except queue.Empty:
                    continue
                if data is None:
                    break
                if not client.send_sync(data):
                    drop_needed = True
                    break
        finally:
            if drop_needed:
                self._drop(client, "send failed")

    def _run_client(self, client: _Client) -> None:
        reason = "closed"
        try:
            # Lese-Wartezeit per select(), damit self.send_timeout auf dem
            # Socket fuer den Writer-Thread erhalten bleibt.
            while not self._stop.is_set() and client.alive:
                data = b""
                timed_out = False
                try:
                    ready, _, _ = select.select([client.sock], [], [], 1.0)
                except (OSError, ValueError, TypeError):
                    ready = [client.sock]
                if not ready:
                    timed_out = True
                else:
                    try:
                        data = client.sock.recv(4096)
                    except socket.timeout:
                        timed_out = True
                    except OSError:
                        reason = "error"
                        break
                if not timed_out and not data:
                    break
                # Anmeldefrist nach jedem recv pruefen, damit Dauer-Daten sie nicht umgehen
                if (not client.call and self.login_timeout > 0
                        and time.monotonic() - client.since > self.login_timeout):
                    self.throttle.failed(client.ip)
                    self._reject(client, "no login", "no login in time")
                    reason = "no login"
                    break
                if timed_out:
                    continue
                for _port, cmd, payload in client.decoder.feed(data):
                    if cmd != CMD_DATA:
                        continue
                    if not self._handle(client, payload):
                        reason = "not allowed"
                        client.alive = False
                        break
        finally:
            self._drop(client, reason)

    @staticmethod
    def _digipeated_by(frame, base: str) -> bool:
        """True = der Client (Basisruf) steht mit H-Bit im AX.25-Pfad."""
        want = (base or "").upper()
        return any(d.c_bit and d.call.upper() == want for d in frame.digis)

    def _handle(self, client: _Client, payload: bytes) -> bool:
        """Einen Rahmen eines Clients pruefen und verteilen; False = trennen."""
        try:
            frame = ax25.Frame.from_bytes(payload)
        except Exception:
            self.dropped += 1
            return True
        base = frame.src.base.upper()
        if not client.call:
            if self._is_blocked(base):
                from . import blocklist
                self._reject(client, blocklist.BLOCK_NOTICE,
                             f"{frame.src} is blocked")
                return False
            with self._lock:
                allowed, keys, require_key = self.allow, self.keys, self.require_key
            is_id = frame.type == "UI" and frame.dst.call == ID_DEST
            key = keys.get(base)
            got = parse_auth(frame.info) if is_id else ""
            valid_key = bool(key and got and hmac.compare_digest(
                got.lower(), auth_code(key, client.nonce, base)))
            if require_key:
                if base not in allowed:
                    self.throttle.failed(client.ip)
                    self._reject(client, "not on the allow list",
                                 f"{frame.src} is not on the allow list")
                    return False
                if key:
                    if not is_id:
                        # Vor der Anmeldung (z. B. alte Rahmen aus der Sendeschlange)
                        self.dropped += 1
                        return True
                    if not valid_key:
                        self.throttle.failed(client.ip)
                        self._reject(client, "authentication failed",
                                     f"{frame.src} authentication failed (wrong or missing key)")
                        return False
            # Bestaetigung vor dem ersten weitergeleiteten Rahmen (Vorrede)
            with self._lock:
                if keys is not self.keys or not client.alive:
                    return False
                if not client.send(f"{OK_PREFIX} {frame.src}\r\n".encode("ascii", "replace")):
                    return False
                client.call = base
            self.throttle.success(client.ip)
            if require_key:
                how = "with key" if key else "without key"
            else:
                how = "with key" if valid_key else "without key"
            self._note(f"{frame.src} logged in from {client.addr} ({how})")
        elif not client.alive:
            return False
        elif base != client.call:
            # Fremdes Rufzeichen auf einer angemeldeten Verbindung: verwerfen.
            # Ausnahme Digipeat: Hat der Client den Rahmen als Digipeater
            # weitergeleitet (eigenes Rufzeichen mit H-Bit im Pfad), darf die
            # fremde Quelle durch (z.B. Antwort eines UKW-Clients).
            if not self._digipeated_by(frame, client.call):
                self.dropped += 1
                return True
            self.digipeated += 1
        self.rx_frames += 1
        # Anmelde-Rahmen (UI an ID) nur durchreichen, nicht weiter verteilen
        if not (frame.type == "UI" and frame.dst.call == ID_DEST):
            if self.filter_ui is None or self.filter_ui(frame):
                self._relay(make_frame(payload, port=0, command=CMD_DATA), client)
        try:
            self.on_packet(0, CMD_DATA, payload)
        except Exception:
            if self.log:
                self.log.exception("error in HAMNET callback")
        return True


def probe(host: str, port: int = DEFAULT_PORT, timeout: float = 5.0) -> tuple[bool, str]:
    """Setup-Pruefung: antwortet dort ein gnos-HAMNET-Server?

    Liefert ``(ok, text)``; ``text`` ist die Kennzeile oder der Fehler."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            data = b""
            while b"\n" not in data and len(data) < 200:
                chunk = sock.recv(200)
                if not chunk:
                    break
                data += chunk
    except OSError as exc:
        return False, str(exc)
    line = data.split(b"\n", 1)[0].decode("ascii", "replace").strip()
    if line.startswith(GREETING_PREFIX):
        return True, line
    return False, f"no gnos HAMNET server answered ({line[:60]!r})"


def login_test(host: str, port: int, call: str, secret: str = "",
               timeout: float = 5.0) -> tuple[str, str]:
    """Setup-Pruefung der Anmeldung: ``(ok|warn|err, Text)``.

    Meldet sich wie der Client an (Anmelderahmen mit ``auth=`` aus Nonce und
    Schluessel) und wartet auf ``GNOS-HAMNET-OK``/``-ERR``.  Der Schluessel
    geht nicht uebers Netz."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            data = b""
            while b"\n" not in data and len(data) < 512:
                chunk = sock.recv(512)
                if not chunk:
                    break
                data += chunk
            first = data.split(b"\n", 1)[0].decode("ascii", "replace").strip()
            if not first.startswith(GREETING_PREFIX):
                return "err", f"no gnos HAMNET server answered ({first[:60]!r})"
            nonce = parse_nonce(first)
            auth = auth_code(secret, nonce, call) if (secret and nonce) else ""
            sock.sendall(make_frame(id_frame(call, "setup", auth), port=0,
                                    command=CMD_DATA))
            rest = data.split(b"\n", 1)[1] if b"\n" in data else b""
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                for raw in rest.split(b"\n"):
                    line = raw.decode("ascii", "replace").strip()
                    if line.startswith(OK_PREFIX):
                        how = "with key" if auth else "without key"
                        return "ok", f"login of {call.upper()} accepted ({how})"
                    if line.startswith(ERR_PREFIX):
                        why = line[len(ERR_PREFIX):].strip() or "refused"
                        hint = (" - is the key right?" if "authentication" in why
                                else " - ask the sysop to put your callsign on the list")
                        return "err", f"login of {call.upper()} refused: {why}{hint}"
                try:
                    chunk = sock.recv(512)
                except socket.timeout:
                    break
                if not chunk:
                    return "err", f"login of {call.upper()} refused (connection closed)"
                rest += chunk
            if not nonce:
                return "warn", "the central station runs an older gnos without key check"
            return "warn", f"no answer to the login of {call.upper()}"
    except OSError as exc:
        return "err", f"login test failed: {exc}"


HAMNET_NET = "44."          # HAMNET-Adressen (44.0.0.0/8)


def check(host: str, port: int = DEFAULT_PORT, timeout: float = 5.0,
          call: str = "", secret: str = "") -> list[tuple[str, str]]:
    """Setup-Pruefung in drei Stufen; Liste ``(ok|warn|err, Text)``.

    1. Name aufloesbar, Ziel im HAMNET (44.x)?
    2. Eigener Weg: welche eigene Adresse benutzt der Rechner zum Ziel
       (44.x = HAMNET aktiv, sonst LAN/Internet - erlaubt, aber Hinweis)?
    3. Antwortet dort ein gnos-HAMNET-Server (Kennzeile)?
    4. Mit ``call``: wird die Anmeldung (mit ``secret``) angenommen?
    """
    out: list[tuple[str, str]] = []
    try:
        infos = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_STREAM)
        addr = infos[0][4][0]
    except (OSError, ValueError, IndexError) as exc:
        return [("err", f"{host}: name not found ({exc}) - is the HAMNET VPN up?")]
    if addr.startswith(HAMNET_NET):
        out.append(("ok", f"{host} = {addr} (HAMNET)"))
    else:
        out.append(("warn", f"{host} = {addr} (not a HAMNET address, e.g. LAN)"))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.connect((addr, int(port)))
            own = udp.getsockname()[0]
    except OSError as exc:
        out.append(("err", f"no route to {addr} ({exc}) - HAMNET not active?"))
        return out
    if own.startswith(HAMNET_NET):
        out.append(("ok", f"own address {own}: HAMNET is active"))
    elif addr.startswith(HAMNET_NET):
        out.append(("warn", f"own address {own} is not in HAMNET (44.x): "
                            "HAMNET/VPN is probably not active"))
    else:
        out.append(("ok", f"own address {own}"))
    ok, text = probe(addr, port, timeout=timeout)
    if ok:
        out.append(("ok", f"gnos answers on {host}:{port}: {text}"))
    else:
        out.append(("err", f"{host}:{port} does not answer as gnos HAMNET server: {text}"))
        return out
    if call:
        out.append(login_test(addr, port, call, secret, timeout=timeout))
    return out


USAGE = ("usage: python3 -m gnos_ng.hamnet check HOST [PORT] [--call CALL]"
         f"  (key in ${SECRET_ENV})\n"
         "       python3 -m gnos_ng.hamnet newkey")


def main(argv: Optional[list] = None) -> int:
    """``python3 -m gnos_ng.hamnet check HOST [PORT] [--call CALL]`` (Setup
    Linux/Windows; Schluessel nur ueber die Umgebung ``GNOS_HAMNET_SECRET``,
    nie als Argument) und ``newkey`` (Schluessel fuer eine Station).

    Ausgabe je Zeile ``OK|WARN|ERR <Text>``; Rueckgabe 0 = Server antwortet
    (mit ``--call``: und nimmt die Anmeldung an)."""
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["newkey"]:
        print(new_key())
        return 0
    call = ""
    if "--call" in args:
        i = args.index("--call")
        if i + 1 >= len(args):
            print(USAGE, file=sys.stderr)
            return 2
        call = args[i + 1].strip()
        del args[i:i + 2]
    if len(args) < 2 or args[0] != "check":
        print(USAGE, file=sys.stderr)
        return 2
    try:
        port = int(args[2]) if len(args) > 2 else DEFAULT_PORT
    except ValueError:
        print(USAGE, file=sys.stderr)
        return 2
    secret = os.environ.get(SECRET_ENV, "").strip()
    result = check(args[1], port, call=call, secret=secret)
    for level, text in result:
        print(f"{level.upper()} {text}")
    if not result:
        return 1
    if call:
        return 0 if result[-1][0] == "ok" else 1
    return 0 if result[-1][0] == "ok" and "answers" in result[-1][1] else 1


if __name__ == "__main__":
    raise SystemExit(main())
