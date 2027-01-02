"""Reiner Empfangs-KISS-TCP-Client fuer APRS (ohne Sendeweg)."""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable, Optional

from .. import ax25, kiss
from . import ax25_codec
from .net import connect_abortable


class KissClient:
    """Reconnectender KISS-TCP-Client fuer APRS-RX."""

    def __init__(
        self,
        host: str,
        port: int,
        on_packet: Callable[[str], None],
        on_status: Optional[Callable[[str, str], None]] = None,
        logger=None,
        reconnect_delay: float = 5.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.on_packet = on_packet
        self.on_status = on_status or (lambda _state, _detail: None)
        self.log = logger
        self.reconnect_delay = float(reconnect_delay)

        self._stop = threading.Event()
        self._wake = threading.Event()
        self._connected = threading.Event()
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._reader: Optional[threading.Thread] = None
        self._decoder = kiss.KissDecoder()

        self._state = "disconnected"
        self._last_error = ""
        self._last_rx_ts = 0.0
        self._rx_count = 0
        self._frames = 0
        self._errors = 0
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
                name="aprs-kiss-reader",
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
        with self._lock:
            self._sock = None
            self._reader = None
            self._state = "disconnected"

    def is_connected(self) -> bool:
        return self._connected.is_set()

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "connected": self._connected.is_set(),
                "last_error": self._last_error,
                "last_rx_ts": self._last_rx_ts,
                "rx_count": self._rx_count,
                "frames": self._frames,
                "errors": self._errors,
            }

    def _emit_status(self, state: str, detail: str = "") -> None:
        with self._lock:
            self._state = state
            if state == "error":
                self._last_error = detail
            elif state == "connected":
                self._last_error = ""
        try:
            self.on_status(state, detail)
        except Exception:
            if self.log:
                self.log.exception("error in APRS KISS status callback")

    def _set_socket(self, sock: Optional[socket.socket]) -> None:
        with self._lock:
            self._sock = sock

    def _run_reader(self) -> None:
        while not self._stop.is_set():
            sock: Optional[socket.socket] = None
            self._emit_status("connecting", f"{self.host}:{self.port}")
            try:
                sock = connect_abortable(
                    self.host, self.port, 10.0, self._stop,
                    on_socket=self._set_socket)
                sock.settimeout(0.5)
                self._decoder.reset()
                # Zaehler des Decoders laufen ueber Reconnects weiter.
                prev_dec_frames = self._decoder.frames
                prev_dec_errors = self._decoder.errors
                if self._stop.is_set():
                    break
                self._connected.set()
                self._was_connected = True
                self._fail_logged = False
                self._emit_status("connected", f"{self.host}:{self.port}")
                if self.log:
                    self.log.info("APRS KISS connected: %s:%s", self.host, self.port)
                while not self._stop.is_set():
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError as exc:
                        if not self._stop.is_set():
                            self._emit_status("error", str(exc))
                        break
                    if not data:
                        break

                    decoded = self._decoder.feed(data)
                    df_delta = self._decoder.frames - prev_dec_frames
                    de_delta = self._decoder.errors - prev_dec_errors
                    prev_dec_frames = self._decoder.frames
                    prev_dec_errors = self._decoder.errors
                    if df_delta or de_delta:
                        with self._lock:
                            self._frames += df_delta
                            self._errors += de_delta

                    for _port, cmd, payload in decoded:
                        if cmd != kiss.CMD_DATA:
                            continue
                        try:
                            frame = ax25.Frame.from_bytes(payload)
                            tnc2 = ax25_codec.frame_to_tnc2(frame)
                        except Exception:
                            with self._lock:
                                self._errors += 1
                            continue
                        if not tnc2:
                            continue
                        with self._lock:
                            self._rx_count += 1
                            self._last_rx_ts = time.time()
                        try:
                            self.on_packet(tnc2)
                        except Exception:
                            if self.log:
                                self.log.exception("error in APRS KISS packet callback")
            except OSError as exc:
                if not self._stop.is_set():
                    self._emit_status("error", str(exc))
                    if self.log and not self._fail_logged:
                        self.log.warning("APRS KISS connection failed: %s", exc)
                        self._fail_logged = True
            finally:
                self._connected.clear()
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
                        self.log.info("APRS KISS disconnected: %s:%s", self.host, self.port)
                self._was_connected = False

            if self._stop.is_set():
                break
            self._wake.wait(self.reconnect_delay)
            self._wake.clear()
