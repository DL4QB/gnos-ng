"""APRS-IS-TCP-Client (RX und manuelles verified-TX ohne Sendepuffer)."""

from __future__ import annotations

import re
import socket
import threading
import time
from typing import Callable, Optional

from .net import connect_abortable

_MAX_LINE_BYTES = 512
_CALL_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,8}$")


class IsClient:
    """Reconnectender APRS-IS-Client ueber TCP."""

    def __init__(
        self,
        host: str,
        port: int,
        callsign: str,
        passcode: str,
        filter_text: str,
        version: str,
        on_packet: Callable[[str], None],
        on_status: Optional[Callable[[str, str], None]] = None,
        logger=None,
        reconnect_delay: float = 10.0,
        connect_timeout: float = 10.0,
        idle_timeout: float = 180.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        # Keine Steuerzeichen/Zeilenumbrueche in die Login-Zeile lassen.
        self.callsign = "".join(
            ch for ch in (callsign or "").strip().upper()
            if 33 <= ord(ch) <= 126)[:9]
        self._passcode = "".join(
            ch for ch in str(passcode or "").strip()
            if 33 <= ord(ch) <= 126)[:10]
        filter_clean = " ".join(
            "".join(ch if 33 <= ord(ch) <= 126 else " " for ch in (filter_text or "")).split())
        self.filter_text = filter_clean[:300]
        self.version = "".join(
            ch for ch in (version or "0.0.0").strip()
            if 33 <= ord(ch) <= 126)[:20] or "0.0.0"
        self.on_packet = on_packet
        self.on_status = on_status or (lambda _state, _detail: None)
        self.log = logger
        self.reconnect_delay = float(reconnect_delay)
        self.connect_timeout = float(connect_timeout)
        self.idle_timeout = float(idle_timeout)

        self._stop = threading.Event()
        self._wake = threading.Event()
        self._connected = threading.Event()
        self._verified = threading.Event()
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._reader: Optional[threading.Thread] = None

        self._state = "disconnected"
        self._server = ""
        self._last_error = ""
        self._last_rx_ts = 0.0
        self._rx_count = 0
        self._tx_count = 0
        self._fail_logged = False
        self._was_connected = False

    def start(self) -> None:
        with self._lock:
            if self._reader and self._reader.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            self._reader = threading.Thread(
                target=self._run_reader,
                name="aprs-is-reader",
                daemon=True,
            )
            self._reader.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            sock = self._sock
            reader = self._reader
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if reader is not None and reader.is_alive():
            reader.join(timeout=2.0)
        self._connected.clear()
        self._verified.clear()
        with self._lock:
            self._sock = None
            self._reader = None
            self._state = "disconnected"

    def is_connected(self) -> bool:
        return self._connected.is_set()

    def is_verified(self) -> bool:
        return self._connected.is_set() and self._verified.is_set()

    def send_line(self, line: str) -> bool:
        if not isinstance(line, str) or not line:
            return False
        if "\r" in line or "\n" in line:
            return False
        raw = (line + "\r\n").encode("utf-8", errors="replace")
        if len(raw) > _MAX_LINE_BYTES:
            return False

        with self._send_lock:
            if not self.is_verified():
                return False
            with self._lock:
                sock = self._sock
            if sock is None:
                return False
            try:
                sock.sendall(raw)
            except OSError:
                return False
            with self._lock:
                self._tx_count += 1
            return True

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "connected": self._connected.is_set(),
                "verified": self._verified.is_set(),
                "server": self._server,
                "last_error": self._last_error,
                "last_rx_ts": self._last_rx_ts,
                "rx_count": self._rx_count,
                "tx_count": self._tx_count,
            }

    def _emit_status(self, state: str, detail: str = "") -> None:
        with self._lock:
            self._state = state
            if state == "error":
                self._last_error = detail
            elif state == "connected" and detail not in ("unverified",
                                                         "login mismatch"):
                self._last_error = ""
        try:
            self.on_status(state, detail)
        except Exception:
            if self.log:
                self.log.exception("error in APRS-IS status callback")

    def _build_login_line(self) -> str:
        line = f"user {self.callsign} pass {self._passcode} vers gnos-ng {self.version}"
        if self.filter_text:
            line += f" filter {self.filter_text}"
        return line + "\r\n"

    def _handle_server_comment(self, line: str) -> None:
        text = "".join(ch for ch in line[1:].strip()
                       if 32 <= ord(ch) < 127)
        if not text:
            return
        parts = text.split()
        if parts and parts[0].lower() == "logresp":
            if len(parts) < 3:
                return
            call = parts[1].upper()
            verdict = parts[2].lower().rstrip(",")
            if call != self.callsign or not _CALL_RE.match(call):
                self._verified.clear()
                with self._lock:
                    self._last_error = "login mismatch"
                self._emit_status("connected", "login mismatch")
                return
            if verdict == "unverified":
                self._verified.clear()
                with self._lock:
                    self._last_error = "unverified"
                self._emit_status("connected", "unverified")
            elif verdict == "verified":
                self._verified.set()
                with self._lock:
                    self._last_error = ""
                self._emit_status("connected", "verified")
            return
        # Serverbanner nur einmal, gekuerzt und ohne Passcode uebernehmen.
        with self._lock:
            if not self._server:
                banner = text[:80]
                if self._passcode and self._passcode in banner:
                    banner = banner.replace(self._passcode, "***")
                self._server = banner

    def _set_socket(self, sock: Optional[socket.socket]) -> None:
        with self._lock:
            self._sock = sock

    def _run_reader(self) -> None:
        while not self._stop.is_set():
            sock: Optional[socket.socket] = None
            self._verified.clear()
            with self._lock:
                self._server = ""
            self._emit_status("connecting", f"{self.host}:{self.port}")
            try:
                sock = connect_abortable(
                    self.host, self.port, self.connect_timeout, self._stop,
                    on_socket=self._set_socket)
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                sock.settimeout(0.5)
                if self._stop.is_set():
                    break

                # Login senden, ohne Passcode zu loggen.
                login_bytes = self._build_login_line().encode("ascii", errors="replace")
                sock.sendall(login_bytes)

                self._connected.set()
                self._was_connected = True
                self._fail_logged = False
                self._emit_status("connected", f"{self.host}:{self.port}")
                if self.log:
                    self.log.info("APRS-IS connected: %s:%s", self.host, self.port)

                buf = bytearray()
                last_activity = time.monotonic()
                while not self._stop.is_set():
                    if time.monotonic() - last_activity > self.idle_timeout:
                        if self.log:
                            self.log.warning("APRS-IS idle timeout, reconnecting")
                        break
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError as exc:
                        if not self._stop.is_set():
                            self._emit_status("error", str(exc))
                        break
                    if not chunk:
                        break
                    last_activity = time.monotonic()
                    buf.extend(chunk)

                    while b"\n" in buf:
                        raw_line, _, rest = buf.partition(b"\n")
                        buf = bytearray(rest)
                        if len(raw_line) > _MAX_LINE_BYTES:
                            continue
                        line = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")
                        if not line:
                            continue
                        if line.startswith("#"):
                            self._handle_server_comment(line)
                            continue
                        with self._lock:
                            self._rx_count += 1
                            self._last_rx_ts = time.time()
                        try:
                            self.on_packet(line)
                        except Exception:
                            if self.log:
                                self.log.exception("error in APRS-IS packet callback")

                    if len(buf) > _MAX_LINE_BYTES * 2:
                        # Ueberlange unvollstaendige Zeile verwerfen.
                        buf.clear()
            except OSError as exc:
                if not self._stop.is_set():
                    self._emit_status("error", str(exc))
                    if self.log and not self._fail_logged:
                        self.log.warning("APRS-IS connection failed: %s", exc)
                        self._fail_logged = True
            finally:
                self._connected.clear()
                self._verified.clear()
                with self._lock:
                    self._sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                if not self._stop.is_set() and self._was_connected:
                    self._emit_status("disconnected", f"{self.host}:{self.port}")
                    if self.log:
                        self.log.info("APRS-IS disconnected: %s:%s", self.host, self.port)
                self._was_connected = False

            if self._stop.is_set():
                break
            self._wake.wait(self.reconnect_delay)
            self._wake.clear()
