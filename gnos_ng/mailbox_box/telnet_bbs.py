"""Telnet-Zugang fuer die BBS-Mailbox auf Port 4719 (Benutzer und Store & Forward).

Bildet die Anmeldung und den Prompt im Stil von OpenBCM 1.13 nach:
- Leerzeilen vor dem Rufzeichen werden ueberlesen, vorgeeilte Zeilen gepuffert.
- Telnet-IAC-Steuerfolgen werden ausgefiltert; CR, CRLF und LF akzeptiert.
- Anmeldung nur gegen ``bbs_users.ini`` (PBKDF2-SHA256), Sperre nach
  Fehlversuchen je IP (LoginThrottle), hoechstens 10 gleichzeitige Sitzungen.
- Nach erfolgreicher Anmeldung: eigene SID ``[GNOS-<version>-FHM$]`` und ``>``.
  Folgt eine Partner-SID ``[...$]`` bei ``role = forward``, startet eine
  Forward-Sitzung; sonst laeuft die normale ``BoxSession``.
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .. import __version__
from ..web.auth import LoginThrottle
from .conn import clean, decode
from .session import BoxLimits, BoxSession
from .store import BoxStore
from .users import BbsUsers

MAX_CLIENTS = 10
MAX_PER_IP = 2
LOGIN_TIMEOUT = 30.0
MAX_LINE = 1024
MAX_BUF = MAX_LINE * 4
DEFAULT_PORT = 4719


def strip_telnet_iac(data: bytes, state: Optional[dict] = None) -> bytes:
    """Filtert Telnet-IAC-Sequenzen (0xFF ...) aus einem Bytestrom."""
    if state is None:
        state = {"mode": 0}
    out = bytearray()
    mode = state.get("mode", 0)
    # mode 0: normal, 1: nach IAC, 2: 3-Byte-Option (WILL/WONT/DO/DONT),
    # 3: in SB, 4: in SB nach IAC
    for b in data:
        if mode == 0:
            if b == 0xFF:
                mode = 1
            else:
                out.append(b)
        elif mode == 1:
            if b == 0xFF:
                out.append(0xFF)
                mode = 0
            elif b in (251, 252, 253, 254):  # WILL, WONT, DO, DONT
                mode = 2
            elif b == 250:  # SB
                mode = 3
            else:
                mode = 0
        elif mode == 2:
            mode = 0
        elif mode == 3:
            if b == 0xFF:
                mode = 4
        elif mode == 4:
            if b == 240:  # SE
                mode = 0
            elif b == 0xFF:
                mode = 4
            else:
                mode = 3
    state["mode"] = mode
    return bytes(out)


class TelnetLineChannel:
    """Gepufferter Zeilen- und Rohdaten-Adapter auf einem TCP-Socket."""

    def __init__(self, sock: socket.socket, ip: str = "") -> None:
        self.sock = sock
        self.ip = ip
        self._buf = b""
        self._skip_lf = False
        self._iac_state = {"mode": 0}
        self._lock = threading.Lock()
        self.closed = False

    def send_line(self, line: str) -> bool:
        return self.send_raw((line + "\r\n").encode("latin-1", errors="replace"))

    def send_raw(self, data: bytes) -> bool:
        if self.closed:
            return False
        with self._lock:
            try:
                self.sock.sendall(data)
                return True
            except OSError:
                self.closed = True
                return False

    def _format_line(self, raw: bytes, preserve_ctrl_z: bool) -> str:
        text = decode(raw[:MAX_BUF])
        if preserve_ctrl_z:
            # Forward/Rohtext: nur C0-Steuerzeichen und DEL entfernen (Strg-Z bleibt).
            # 0x80-0x9F bleiben erhalten: 7PLUS ist 8-bit und nutzt diese Bytes,
            # clean() wuerde sie loeschen und jede Zeile zerstoeren.
            text = "".join(ch for ch in text
                           if ch == "\x1a" or (ord(ch) >= 32 and ch != "\x7f"))
        else:
            text = clean(text)
        return text[:MAX_LINE]

    def read_line(self, timeout: float, preserve_ctrl_z: bool = False) -> Optional[str]:
        """Liest eine Zeile (CR, CRLF oder LF) oder gibt None bei EOF/Timeout zurueck."""
        deadline = time.monotonic() + timeout
        while True:
            idx = self._find_eol()
            if idx is not None:
                raw, sep_len = self._buf[:idx], 1
                self._buf = self._buf[idx + sep_len:]
                return self._format_line(raw, preserve_ctrl_z)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.sock.settimeout(min(remaining, 1.0))
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                self.closed = True
                if self._buf:
                    raw = self._buf
                    self._buf = b""
                    return self._format_line(raw, preserve_ctrl_z)
                return None
            if not chunk:
                self.closed = True
                if self._buf:
                    raw = self._buf
                    self._buf = b""
                    return self._format_line(raw, preserve_ctrl_z)
                return None
            filtered = strip_telnet_iac(chunk, self._iac_state)
            if self._skip_lf and filtered.startswith(b"\n"):
                filtered = filtered[1:]
            self._skip_lf = False
            self._buf += filtered
            # Puffer ohne Zeilenende begrenzen, um unbegrenztes Wachstum zu verhindern
            if len(self._buf) > MAX_BUF and self._find_eol() is None:
                raw, self._buf = self._buf[:MAX_BUF], self._buf[MAX_BUF:]
                return self._format_line(raw, preserve_ctrl_z)

    def _find_eol(self) -> Optional[int]:
        for i, b in enumerate(self._buf):
            if b == 13:  # CR
                if i + 1 < len(self._buf) and self._buf[i + 1] == 10:
                    # CRLF: \n im Puffer gleich mit entfernen
                    self._buf = self._buf[:i + 1] + self._buf[i + 2:]
                elif i + 1 == len(self._buf):
                    self._skip_lf = True
                return i
            if b == 10:  # LF
                return i
        return None

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class _TelnetBoxIO:
    """Anbindung von ``BoxSession`` an einen Telnet-Client (nur Klartext)."""

    def __init__(self, channel: TelnetLineChannel, store: BoxStore,
                 log_fn: Callable[[str], None],
                 check_call=None, private_check=None, private_mail=None,
                 internet=None) -> None:
        self.ch = channel
        self.store = store
        self._log_fn = log_fn
        self._check_call = check_call
        self._private_check = private_check
        self._private_mail = private_mail
        self._internet = internet
        self.closed = False

    def send(self, lines: list[str]) -> None:
        for line in lines:
            if not self.ch.send_line(clean(str(line))):
                self.closed = True
                break

    def disconnect(self) -> None:
        self.closed = True
        self.ch.close()

    def log(self, text: str) -> None:
        self._log_fn(text)

    def can_download(self) -> bool:
        return False

    def can_upload(self) -> bool:
        return False

    def request_upload(self, max_bytes: int) -> None:
        pass

    def start_download(self, path, name: str) -> bool:
        return False

    def describe_transfer(self, path) -> str:
        return ""

    def check_call(self, call: str) -> str:
        return self._check_call(call) if self._check_call else ""

    def private_check(self, sender: str, title: str, body: str) -> str:
        return self._private_check(sender, title, body) if self._private_check else "Private mail is not available here."

    def private_mail(self, sender: str, to: str, title: str, body: str) -> str:
        if not self._private_mail:
            return "Private mail is not available here."
        return self._private_mail(sender, to, title, body)

    def internet_check(self, call: str, to: str, sysop: bool) -> str:
        if self._internet and getattr(self._internet, "mailgw_box_check", None):
            return self._internet.mailgw_box_check(call, to, sysop)
        return "Internet-Mail ist an dieser Station nicht eingerichtet."

    def internet_mail(self, call: str, to: str, title: str, body: str, sysop: bool) -> tuple[bool, str]:
        if self._internet and getattr(self._internet, "mailgw_box_mail", None):
            res = self._internet.mailgw_box_mail(call, to, title, body, sysop)
            return res.ok, res.message(True)
        return False, "Internet-Mail ist an dieser Station nicht eingerichtet."

    def internet_command(self, call: str, arg: str, sysop: bool) -> list[str]:
        if self._internet and getattr(self._internet, "mailgw_box_command", None):
            return self._internet.mailgw_box_command(call, arg, sysop)
        return ["Internet-Mail ist an dieser Station nicht eingerichtet."]


class BbsTelnetServer:
    """TCP-Server fuer BBS-Benutzer und Store & Forward auf Port 4719."""

    def __init__(
        self,
        host: str,
        port: int,
        mycall: str,
        store: BoxStore,
        users: BbsUsers,
        limits: BoxLimits,
        log: Callable[[str], None],
        monitor: Optional[Callable[[str], None]] = None,
        forward_handler: Optional[Callable[[str, TelnetLineChannel, str], None]] = None,
        private_check=None,
        private_mail=None,
        internet=None,
        on_store_changed: Optional[Callable[[], None]] = None,
        version: str = __version__,
    ) -> None:
        self.host = host or "0.0.0.0"
        self.port = int(port)
        self.mycall = (mycall or "GNOS-10").strip().upper()
        self.store = store
        self.users = users
        self.limits = limits
        self._log = log
        self._monitor = monitor or (lambda _m: None)
        self._forward_handler = forward_handler
        self._private_check = private_check
        self._private_mail = private_mail
        self._internet = internet
        self._on_store_changed = on_store_changed
        self.version = version
        self.throttle = LoginThrottle()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._clients_lock = threading.Lock()
        self._clients: set[TelnetLineChannel] = set()
        self.bound_port: int = 0
        self.error: str = ""

    def start(self) -> bool:
        self._stop.clear()
        self.error = ""
        if not self.users.exists or self.users.count() == 0:
            msg = "BBS telnet: no bbs_users.ini - nobody can log in"
            self._log(msg)
            self._monitor(msg)
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.port))
            sock.listen(16)
            sock.settimeout(0.5)
        except OSError as exc:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self.error = str(exc)
            msg = f"BBS telnet: cannot listen on {self.host}:{self.port} ({exc}) - disabled."
            self._log(msg)
            self._monitor(msg)
            return False
        self._sock = sock
        self.bound_port = sock.getsockname()[1]
        self._thread = threading.Thread(
            target=self._accept_loop, name="bbs-telnet", daemon=True
        )
        self._thread.start()
        self._log(f"BBS telnet: listening on {self.host}:{self.bound_port}")
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._clients_lock:
            clients = list(self._clients)
        for ch in clients:
            ch.close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def active_count(self) -> int:
        with self._clients_lock:
            return len(self._clients)

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            ip = addr[0]
            ch = TelnetLineChannel(conn, ip=ip)
            with self._clients_lock:
                per_ip = sum(1 for c in self._clients if c.ip == ip)
                busy = len(self._clients) >= MAX_CLIENTS or per_ip >= MAX_PER_IP
                if not busy:
                    self._clients.add(ch)
            if busy:
                ch.send_line("*** busy - try later")
                ch.close()
                continue
            t = threading.Thread(
                target=self._handle_client,
                args=(ch, ip),
                name=f"bbs-telnet-{ip}",
                daemon=True,
            )
            t.start()

    def _handle_client(self, ch: TelnetLineChannel, ip: str) -> None:
        try:
            self._serve_client(ch, ip)
        except Exception as exc:
            self._log(f"BBS telnet error ({ip}): {exc}")
        finally:
            ch.close()
            with self._clients_lock:
                self._clients.discard(ch)

    def _serve_client(self, ch: TelnetLineChannel, ip: str) -> None:
        if self.throttle.locked_for(ip) > 0:
            ch.send_line("*** too many failed logins - try later")
            return
        ch.send_line(f"OpenBCM/GNOS Mailbox {self.mycall}")
        ch.send_raw(b"login: ")
        # OpenBCM-Forward-Partner senden oft eine Leerzeile vor dem Rufzeichen
        call = ""
        deadline = time.monotonic() + LOGIN_TIMEOUT
        while time.monotonic() < deadline:
            rem = max(0.1, deadline - time.monotonic())
            line = ch.read_line(rem)
            if line is None:
                self.throttle.failed(ip)
                return
            stripped = line.strip()
            if stripped:
                call = stripped.upper()
                break
        if not call:
            self.throttle.failed(ip)
            return
        ch.send_raw(b"Password: ")
        rem = max(0.1, deadline - time.monotonic())
        password = ch.read_line(rem)
        if password is None:
            self.throttle.failed(ip)
            return
        user = self.users.authenticate(call, password)
        if user is None:
            self.throttle.failed(ip)
            ch.send_line("*** pw failure")
            ch.send_line("Login incorrect")
            self._log(f"BBS telnet: login failed for {call} from {ip}")
            return
        self.throttle.success(ip)
        self._log(f"BBS telnet: {call} ({user.role}) logged in from {ip}")
        ch.send_line("")
        ch.send_line(f"[GNOS-{self.version}-FHM$]")
        ch.send_line(">")

        # Naechste Zeile entscheidet: Forward-SID [..$] oder Benutzersitzung
        idle = float(self.limits.timeout or 600.0)
        first: Optional[str] = None
        if user.role == "forward":
            fwd_deadline = time.monotonic() + LOGIN_TIMEOUT
            while time.monotonic() < fwd_deadline:
                rem = max(0.1, fwd_deadline - time.monotonic())
                cand = ch.read_line(rem, preserve_ctrl_z=True)
                if cand is None:
                    self._log(f"BBS telnet: {call} (forward) closed before SID")
                    return
                if cand.strip():
                    first = cand
                    break
            if first is None:
                self._log(f"BBS telnet: {call} (forward) timeout waiting for SID")
                return
        else:
            first = ch.read_line(idle, preserve_ctrl_z=True)
            if first is None:
                return
        sid_cand = first.lstrip(">").strip()
        if sid_cand.startswith("[") and "$" in sid_cand:
            if user.role != "forward":
                ch.send_line("*** not authorized for forward")
                self._log(f"BBS telnet: {call} tried forward with role={user.role}")
                return
            if self._forward_handler is None:
                ch.send_line("*** forward not configured")
                return
            self._forward_handler(call, ch, sid_cand)
            return
        if user.role == "forward":
            self._log(f"BBS telnet: {call} (forward) non-SID line: {first!r}")

        # Benutzersitzung (wie ueber Funk)
        io = _TelnetBoxIO(
            ch,
            self.store,
            log_fn=self._log,
            private_check=self._private_check,
            private_mail=self._private_mail,
            internet=self._internet,
        )
        session = BoxSession(self.store, call, self.limits, io, sysop=False)
        session.start()
        if first.strip():
            session.line(first)
        while not ch.closed and not io.closed and session.state != "closed" and not self._stop.is_set():
            line = ch.read_line(idle)
            if line is None:
                ch.send_line("*** timeout")
                break
            session.line(line)
        if self._on_store_changed:
            self._on_store_changed()
