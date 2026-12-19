"""Transport fuer die VARA-kompatible ARQ-Schnittstelle von Mercury.

Mercury bietet zwei TCP-Ports:

  8300  Control: Textkommandos und asynchrone Statuszeilen
  8301  Data:    roher Bytestrom der ARQ-Sitzung

gnos-ng legt die Anwendungsframes als Laengenpraefix (2 Byte, big endian) in
den Datenstrom.  Damit bleibt die Anwendungsschicht unveraendert, waehrend Mercury
die eigentliche HF-ARQ-Sicherung uebernimmt.

Der Transport ist ein Drop-in-Ersatz fuer KissClient:

  start(), stop(), is_connected(), send_ax25(bytes), tx_frames, rx_frames

Beim ersten ausgehenden Frame wird die VARA-Verbindung zur Zielstation
aufgebaut.  Kommt ein `CONNECTED` vom Modem, werden die wartenden Frames
freigegeben.  `DISCONNECT` wird nach dem Datenabbau bzw. per end_session()
gesendet.
"""

from __future__ import annotations

import queue
import socket
import struct
import threading
import time
from typing import Callable, Optional

from .ax25 import Frame

MAX_DATA_FRAME = 4096


class VaraTransport:
    def __init__(
        self,
        host: str,
        base_port: int,
        local_call: str,
        on_packet: Callable[[int, int, bytes], None],
        on_status: Optional[Callable[[str, str], None]] = None,
        logger=None,
        bandwidth: str = "2300",
        reconnect_delay: float = 5.0,
        service_ssid: int = 7,
        coalesce_ms: int = 200,
    ) -> None:
        self.host = host
        self.base_port = base_port
        self.control_port = base_port
        self.data_port = base_port + 1
        self.local = local_call.upper()
        self.base_call = self.local.split("-", 1)[0]
        self.extra_calls: list[str] = []
        self.session_dst = ""
        self.service_ssid = service_ssid
        self.on_packet = on_packet
        self.on_status = on_status or (lambda state, detail: None)
        self.on_session_lost: Optional[Callable[[], None]] = None
        self.on_session_change: Optional[Callable[[bool, str, bool], None]] = None
        self.log = logger
        self.bandwidth = bandwidth
        self.reconnect_delay = max(1.0, reconnect_delay)
        self.coalesce_s = max(0.0, min(2.0, coalesce_ms / 1000.0))

        self.tx_frames = 0
        self.rx_frames = 0
        self.dropped = 0
        self.tx_batches = 0
        self.tx_coalesced = 0

        # Telemetrie aus dem Control-Port (Mercury/VARA).
        self.ptt = False
        # Kanal belegt (DCD): Mercury meldet ``BUSY ON``/``BUSY OFF`` nur
        # mit ``[channel] busy_detect = true`` in mercury.ini.
        self.dcd = False
        self.buffer_bytes = 0
        self.snr_db = 0.0
        self.bitrate_bps = 0
        self.bitrate_mode = ""

        self._stop = threading.Event()
        self._connected = threading.Event()
        self._ctl_sock: Optional[socket.socket] = None
        self._data_sock: Optional[socket.socket] = None
        self._ctl_lock = threading.Lock()
        self._data_lock = threading.Lock()
        self._state_lock = threading.RLock()

        self._session_active = False
        self._session_peer: Optional[str] = None
        self._connect_target: Optional[str] = None
        self._connect_pending = False
        self._pending_frames: list[bytes] = []
        self._disconnect_sent = False
        self._peer_hint: Optional[str] = None

        # Drain-Steuerung: DISCONNECT erst nach den Restdaten senden.
        self._inflight = 0
        self._drain_disconnect = False
        # Flusskontrolle: Bytes in der eigenen Queue und an Mercury
        # uebergebene Bytes, die noch in keiner BUFFER-Meldung stecken.
        self._queued_bytes = 0
        self._unreported_bytes = 0
        self._unreported_since = 0.0
        # Erst wenn das Modem ueberhaupt BUFFER meldet, wird geschaetzt;
        # ohne BUFFER-Meldungen bliebe die Schaetzung sonst bis zur TTL stehen.
        self._buffer_seen = False

        # Daten, die vor der Session-Meldung am Control-Port eintreffen,
        # werden gepuffert und erst nach on_session_change ausgeliefert.
        self._rx_ready = threading.Event()
        self._early_rx: list[bytes] = []
        self._rx_lock = threading.Lock()

        self._sendq: queue.Queue[bytes] = queue.Queue(maxsize=512)
        self._carry: Optional[bytes] = None
        self._session_gen: int = 0
        self._send_wake = threading.Event()
        self._data_ready = threading.Event()
        self._threads: list[threading.Thread] = []
        self._rxbuf = bytearray()

    # -- Lebenszyklus ---------------------------------------------------
    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        for name, target in (
            ("vara-control", self._control_loop),
            ("vara-data", self._data_loop),
            ("vara-writer", self._writer_loop),
        ):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, drain_timeout: float = 20.0, *, abort: bool = False) -> None:
        # Mercury liefert gepufferte ARQ-Daten nur aus, solange der
        # Data-Port offen ist. Ein vorzeitiges Schliessen wertet Mercury
        # als zweites APP_DISCONNECT und verwirft den Rest.
        try:
            if abort:
                self.abort_peer()
            else:
                self.drain(drain_timeout)
        except Exception:
            pass
        self._stop.set()
        self._close_data()
        with self._ctl_lock:
            sock = self._ctl_sock
            self._ctl_sock = None
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._connected.clear()

    def is_connected(self) -> bool:
        """Modemverbindung (Control-Port) steht."""
        return self._connected.is_set()

    # -- Mercury-Link-Schnittstelle ------------------------------------
    @property
    def session_active(self) -> bool:
        with self._state_lock:
            return self._session_active

    @property
    def session_peer(self) -> Optional[str]:
        with self._state_lock:
            return self._session_peer

    def connect_peer(self, call: str) -> bool:
        call = call.upper().strip()
        with self._state_lock:
            if self._session_active or self._connect_pending:
                return False
            self._connect_target = call
            self._connect_pending = True
            self._disconnect_sent = False
            self._session_active = False
            self._session_peer = None
            self._pending_frames.clear()
            self._rx_ready.clear()
            if not self._send_control(f"CONNECT {self.local} {call}"):
                self._connect_pending = False
                self._connect_target = None
                return False
        # Sperr-Reihenfolge immer _rx_lock -> _state_lock (der Control-Thread
        # liefert unter _rx_lock aus und die Antwort braucht _state_lock):
        # deshalb hier erst nach dem Freigeben von _state_lock.
        with self._rx_lock:
            self._early_rx.clear()
        if self.log:
            self.log.info("VARA: CONNECT %s -> %s", self.local, call)
        self.on_status("connecting", call)
        return True

    def disconnect_peer(self) -> None:
        with self._state_lock:
            if not (self._session_active or self._connect_pending):
                return
            if self._disconnect_sent:
                return
            if self._inflight:
                # Restdaten zuerst ausliefern; der Writer sendet danach.
                self._drain_disconnect = True
                if self.log:
                    self.log.info("VARA: DISCONNECT after %d remaining payload(s)",
                                  self._inflight)
                return
            self._disconnect_sent = True
            self._send_control("DISCONNECT")
            if self.log:
                self.log.info("VARA: DISCONNECT")

    def send_payload(self, data: bytes) -> bool:
        if not data:
            return True
        with self._state_lock:
            if not self._session_active:
                return False
            queued = self._queue_payload(data)
            if queued:
                self.tx_frames += 1
            return queued

    def pending_payloads(self) -> int:
        with self._state_lock:
            return self._inflight

    # Nach dieser Zeit ohne neue BUFFER-Meldung wird die eigene Schaetzung
    # verworfen (Mercury meldet BUFFER nur bei Aenderung).
    UNREPORTED_TTL = 10.0

    def tx_backlog_bytes(self) -> int:
        """Noch nicht ausgesendete Bytes: eigene Queue + Mercury-Puffer.

        Direkt nach dem Schreiben an Mercury ist ``buffer_bytes`` noch der
        alte Wert; die seitdem uebergebenen Bytes werden bis zur naechsten
        BUFFER-Meldung (hoechstens UNREPORTED_TTL) mitgezaehlt.
        """
        with self._state_lock:
            queued = self._queued_bytes
            unreported = self._unreported_bytes if self._buffer_seen else 0
            if unreported and time.time() - self._unreported_since > self.UNREPORTED_TTL:
                unreported = self._unreported_bytes = 0
        return queued + int(self.buffer_bytes or 0) + unreported

    # -- Senden ---------------------------------------------------------
    def set_peer_hint(self, call: str) -> None:
        """Volles Gegenstellen-Rufzeichen fuer den naechsten Dienstaufbau.

        Fuer SMTP wird der Zielframe mit dem Dienst-SSID (z. B. -7)
        gebaut.  Die VARA-Ebene muss aber die volle Station (z. B.
        DL4QB-2) rufen, nicht den Basisruf.
        """
        with self._state_lock:
            self._peer_hint = call.upper().strip() or None

    def _target_for_frame(self, frame: Frame) -> str:
        if self.service_ssid and frame.dst.ssid == self.service_ssid:
            with self._state_lock:
                if self._session_active and self._session_peer:
                    return self._session_peer
                if self._connect_target:
                    return self._connect_target
                if self._peer_hint:
                    return self._peer_hint
            return frame.dst.call
        return str(frame.dst)

    def send_ax25(self, payload: bytes, port: int = 0) -> bool:
        target = None
        try:
            frame = Frame.from_bytes(payload)
            target = self._target_for_frame(frame)
        except Exception:
            target = None

        try:
            return self._send_ax25_locked(payload, target)
        finally:
            status = self.__dict__.pop("_status_after_lock", None)
            if status:
                self.on_status(*status)

    def _send_ax25_locked(self, payload: bytes, target) -> bool:
        with self._state_lock:
            if target is None:
                if not self._session_active:
                    self.dropped += 1
                    return False
                target = self._session_peer

            if self._session_active and self._session_peer == target:
                queued = self._queue_payload(payload)
                if queued:
                    self.tx_frames += 1
                return queued

            # Neuer Aufbau (oder Wechsel der Gegenstelle).
            if self._connect_target != target:
                self._connect_target = target
                self._pending_frames = [payload]
                self._connect_pending = False
                self._disconnect_sent = False
                self._session_active = False
                self._session_peer = None
                self._drain_sendq_locked()
                self._start_connect_locked(target)
            else:
                # SABM-Wiederholung waehrend des Aufbaus: nur den letzten
                # Frame aufheben, kein zweites CONNECT senden.
                if self._pending_frames:
                    self._pending_frames[-1] = payload
                else:
                    self._pending_frames.append(payload)
            self.tx_frames += 1
            return True

    def _requeue_front(self, payload: bytes) -> None:
        with self._sendq.mutex:
            if self._sendq._qsize() >= self._sendq.maxsize:
                self.dropped += 1
                dropped = True
            else:
                dropped = False
                self._sendq.queue.appendleft(payload)
                self._sendq.not_empty.notify()
                wake = getattr(self, "_send_wake", None)
                if wake is not None:
                    wake.set()
        if dropped:
            # Verworfen: Zaehler angleichen, sonst bliebe die Flusskontrolle
            # (und der Drain) auf einem Phantom-Rueckstand stehen.
            with self._state_lock:
                self._inflight = max(0, self._inflight - 1)
                self._queued_bytes = max(0, self._queued_bytes - len(payload))

    def _queue_payload(self, payload: bytes) -> bool:
        with self._state_lock:
            try:
                self._sendq.put_nowait(payload)
            except queue.Full:
                # Volle Warteschlange: der Aufrufer muss den Fehlschlag sehen.
                self.dropped += 1
                return False
            self._inflight += 1
            self._queued_bytes += len(payload)
            wake = getattr(self, "_send_wake", None)
            if wake is not None:
                wake.set()
        return True

    def _drain_sendq_locked(self) -> None:
        """Alte Sitzungsdaten verwerfen (Aufruf unter _state_lock)."""
        self._session_gen = getattr(self, "_session_gen", 0) + 1
        while True:
            try:
                self._sendq.get_nowait()
            except queue.Empty:
                break
        self._inflight = 0
        self._queued_bytes = 0
        self._unreported_bytes = 0
        self.buffer_bytes = 0
        self._buffer_seen = False
        self._unreported_since = 0.0
        self._drain_disconnect = False
        self._carry = None
        wake = getattr(self, "_send_wake", None)
        if wake is not None:
            wake.clear()

    def _start_connect_locked(self, target: str) -> None:
        if self._connect_pending:
            return
        self._connect_pending = True
        if self._send_control(f"CONNECT {self.local} {target}"):
            if self.log:
                self.log.info("VARA: CONNECT %s -> %s", self.local, target)
            # Meldung erst nach dem Freigeben von _state_lock (send_ax25).
            self._status_after_lock = ("connecting", target)
        else:
            self._connect_pending = False
            self._connect_target = None
            self._pending_frames.clear()

    def end_session(self) -> None:
        """ARQ-Sitzung kontrolliert beenden (nach Verbindungsabbau)."""
        with self._state_lock:
            if self._disconnect_sent:
                return
            if not (self._session_active or self._connect_pending):
                return
            self._disconnect_sent = True
            self._send_control("DISCONNECT")
            # Die alte Sitzung sofort freigeben, damit ein unmittelbar
            # folgender SMTP-Aufbau nicht in den abbauenden Datenstrom
            # geschrieben wird.  Mercury beendet die alte Sitzung bei einem
            # neuen CONNECT ohnehin.
            self._session_active = False
            self._session_peer = None
            self._connect_pending = False
            self._connect_target = None
            self._pending_frames.clear()
            self._peer_hint = None
            self._drain_sendq_locked()
            if self.log:
                self.log.info("VARA: DISCONNECT")

    def abort_peer(self) -> None:
        """Harter Abbau: ABORT (Mercury sendet sofort ein DISCONNECT)."""
        with self._state_lock:
            if not (self._session_active or self._connect_pending):
                return
            self._drain_disconnect = False
            self._disconnect_sent = True
            self._send_control("ABORT")
            self._session_active = False
            self._session_peer = None
            self._connect_pending = False
            self._connect_target = None
            self._pending_frames.clear()
            self._peer_hint = None
            self._drain_sendq_locked()
            if self.log:
                self.log.info("VARA: ABORT (hard disconnect)")

    # -- Control-Port ---------------------------------------------------
    def _send_control(self, line: str) -> bool:
        with self._ctl_lock:
            sock = self._ctl_sock
            if not sock:
                return False
            try:
                sock.sendall((line + "\r").encode("ascii", "replace"))
                return True
            except OSError:
                return False

    def _control_loop(self) -> None:
        while not self._stop.is_set():
            sock = None
            try:
                sock = socket.create_connection((self.host, self.control_port), timeout=10)
                sock.settimeout(0.5)
                with self._ctl_lock:
                    self._ctl_sock = sock
                if self._stop.is_set():
                    break
                self._connected.set()
                self.on_status("connected", f"{self.host}:{self.control_port} (VARA)")
                if self.log:
                    self.log.info("VARA control connected: %s:%s", self.host, self.control_port)
                # weitere Rufzeichen (Mailbox) meldet Mercury mit an
                self._send_control(" ".join(["MYCALL", self.local,
                                             *self.extra_calls]))
                self._send_control("LISTEN ON")
                self._send_control(f"BW{self.bandwidth}")
                self._read_control(sock)
            except OSError as exc:
                if not self._stop.is_set() and self.log:
                    self.log.warning("VARA control not reachable: %s", exc)
            finally:
                was_session = self._session_active or self._connect_pending
                with self._state_lock:
                    self._session_active = False
                    self._session_peer = None
                    self._connect_pending = False
                    self._connect_target = None
                    self._pending_frames.clear()
                    self._disconnect_sent = False
                    self._peer_hint = None
                    self._drain_sendq_locked()
                    self._rx_ready.clear()
                with self._rx_lock:
                    self._early_rx.clear()
                self._close_data()
                with self._ctl_lock:
                    self._ctl_sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                self._connected.clear()
                self.ptt = False
                self.dcd = False
                if not self._stop.is_set():
                    self.on_status("disconnected", f"{self.host}:{self.control_port} (VARA)")
                if was_session and self.on_session_change:
                    try:
                        self.on_session_change(False, "", False)
                    except Exception:
                        pass
                if was_session and self.on_session_lost:
                    try:
                        self.on_session_lost()
                    except Exception:
                        pass
            if self._stop.wait(self.reconnect_delay):
                break

    def _read_control(self, sock: socket.socket) -> None:
        buf = ""
        while not self._stop.is_set():
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            buf += data.decode("utf-8", "replace")
            while "\n" in buf or "\r" in buf:
                idx = min([i for i in (buf.find("\n"), buf.find("\r")) if i >= 0])
                line = buf[:idx].strip()
                buf = buf[idx + 1 :].lstrip("\r\n")
                if line:
                    self._handle_control_line(line)

    def _handle_busy_state(self, upper: str) -> bool:
        """``BUSY ON``/``BUSY OFF`` als DCD werten (auch mit Zusatzwoertern).

        Ein blosses ``BUSY`` (ohne ON/OFF) und ``WRONG`` bleiben der
        abgelehnte Anruf und werden hier nicht behandelt.
        """
        parts = upper.replace("\t", " ").split()
        if not parts or parts[0] != "BUSY":
            return False
        rest = parts[1:]
        if "OFF" in rest:
            state = False
        elif "ON" in rest:
            state = True
        else:
            return False
        self.dcd = state
        self.on_status("dcd", "on" if state else "off")
        return True

    def _handle_control_line(self, line: str) -> None:
        upper = line.upper()
        if upper.startswith("CONNECTED"):
            parts = line.split()
            remote = ""
            incoming = False
            self.session_dst = ""
            if len(parts) >= 3:
                src, dst = parts[1], parts[2]
                self.session_dst = dst.upper().strip()
                incoming = src.upper() != self.local
                remote = dst if not incoming else src
            with self._state_lock:
                self._session_active = True
                self._session_peer = remote.upper().strip()
                self._connect_pending = False
                self._connect_target = None
                pending, self._pending_frames = self._pending_frames, []
                self._drain_sendq_locked()
            for frame in pending:
                self._queue_payload(frame)
            if self.log:
                self.log.info("VARA: connected to %s", remote)
            self.on_status("session", remote)
            if self.on_session_change:
                try:
                    self.on_session_change(True, self._session_peer or remote, incoming)
                except Exception:
                    pass
            # Erst nach der Session-Meldung die vorgepufferten Daten
            # ausliefern; sonst antwortet die App ins Leere.
            with self._rx_lock:
                early, self._early_rx = self._early_rx, []
                if early and self.log:
                    self.log.info("VARA: %d buffered payload(s) delivered",
                                  len(early))
                for payload in early:
                    self._emit_payload(payload)
                self._rx_ready.set()
        elif upper.startswith("DISCONNECTED"):
            with self._state_lock:
                was = self._session_active or self._connect_pending
                old_peer = self._session_peer or ""
                self._session_active = False
                self._session_peer = None
                self._connect_pending = False
                self._connect_target = None
                self._pending_frames.clear()
                self._disconnect_sent = False
                self._rx_ready.clear()
                self._drain_sendq_locked()
            with self._rx_lock:
                self._early_rx.clear()
            if was and self.on_session_lost:
                try:
                    self.on_session_lost()
                except Exception:
                    pass
            if was and self.on_session_change:
                try:
                    self.on_session_change(False, old_peer, False)
                except Exception:
                    pass
            self.on_status("session-end", "")
        elif upper.startswith("PENDING"):
            self.on_status("pending", "")
        elif self._handle_busy_state(upper):
            # BUSY ON/OFF ist der Kanalstatus (DCD), kein abgelehnter Anruf.
            pass
        elif upper in ("BUSY", "WRONG") or upper.startswith("BUSY "):
            with self._state_lock:
                was_pending = self._connect_pending
                old_target = self._connect_target or ""
                self._connect_pending = False
                self._connect_target = None
                self._pending_frames.clear()
            if was_pending and self.on_session_lost:
                try:
                    self.on_session_lost()
                except Exception:
                    pass
            if was_pending and self.on_session_change:
                try:
                    self.on_session_change(False, old_target, False)
                except Exception:
                    pass
            self.on_status("busy", line)
        elif upper.startswith("REGISTERED"):
            self.on_status("registered", line)
        elif upper.startswith("PTT"):
            self.ptt = "ON" in upper
            self.on_status("ptt", line)
        elif upper.startswith("BUFFER"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    self.buffer_bytes = int(parts[1])
                except ValueError:
                    pass
                else:
                    with self._state_lock:
                        self._unreported_bytes = 0
                        self._buffer_seen = True
        elif upper.startswith("SN"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    self.snr_db = float(parts[1])
                except ValueError:
                    pass
        elif upper.startswith("BITRATE"):
            # BITRATE (<mode>) <bps> BPS
            nums = []
            for token in line.replace("(", " ").replace(")", " ").split():
                if token.isdigit():
                    nums.append(int(token))
            if nums:
                self.bitrate_bps = nums[-1]
                if len(nums) >= 2:
                    self.bitrate_mode = str(nums[0])
        # OK, IAMALIVE, MONITOR ... nur Telemetrie/Anzeige.

    # -- Data-Port ------------------------------------------------------
    def _data_loop(self) -> None:
        while not self._stop.is_set():
            sock = None
            try:
                sock = socket.create_connection((self.host, self.data_port), timeout=10)
                sock.settimeout(0.5)
                with self._data_lock:
                    self._data_sock = sock
                self._data_ready.set()
                self._rxbuf.clear()
                if self.log:
                    self.log.info("VARA data connected: %s:%s", self.host, self.data_port)
                while not self._stop.is_set():
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    self._feed_data(data)
            except OSError:
                pass
            finally:
                self._data_ready.clear()
                with self._data_lock:
                    self._data_sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            if self._stop.wait(self.reconnect_delay):
                break

    def _feed_data(self, data: bytes) -> None:
        self._rxbuf.extend(data)
        while len(self._rxbuf) >= 2:
            length = struct.unpack(">H", self._rxbuf[:2])[0]
            if length == 0 or length > MAX_DATA_FRAME:
                self.dropped += 1
                self._rxbuf.clear()
                return
            if len(self._rxbuf) < 2 + length:
                return
            payload = bytes(self._rxbuf[2 : 2 + length])
            del self._rxbuf[: 2 + length]
            with self._rx_lock:
                if not self._rx_ready.is_set():
                    self._early_rx.append(payload)
                    continue
            self._emit_payload(payload)

    def _emit_payload(self, payload: bytes) -> None:
        self.rx_frames += 1
        try:
            self.on_packet(0, 0, payload)
        except Exception:
            if self.log:
                self.log.exception("error in VARA data callback")

    def _writer_loop(self) -> None:
        while not self._stop.is_set():
            with self._state_lock:
                payload = self._carry
                self._carry = None
                if payload is None:
                    try:
                        payload = self._sendq.get_nowait()
                    except queue.Empty:
                        self._send_wake.clear()
                        payload = None
                batch_gen = self._session_gen
            if payload is None:
                self._send_wake.wait(0.1)
                continue
            if not self._data_ready.wait(0.5):
                with self._state_lock:
                    if self._session_gen == batch_gen:
                        self._requeue_front(payload)
                continue

            # Kurz sammeln: mehrere kleine App-Schreibvorgaenge gehen als
            # ein Block an Mercury, damit die naechste Aussendung gefuellt ist.
            batch = [payload]
            total = 2 + len(payload)
            deadline = time.time() + self.coalesce_s
            aborted = False
            while self.coalesce_s > 0:
                with self._state_lock:
                    if self._session_gen != batch_gen:
                        aborted = True
                        break
                    try:
                        nxt = self._sendq.get_nowait()
                    except queue.Empty:
                        nxt = None
                    if nxt is not None:
                        size = 2 + len(nxt)
                        if total + size > MAX_DATA_FRAME:
                            self._carry = nxt
                            break
                        batch.append(nxt)
                        total += size
                        if total >= MAX_DATA_FRAME:
                            break
                        continue
                if time.time() >= deadline:
                    break
                time.sleep(0.01)
            if aborted:
                continue

            data = b"".join(struct.pack(">H", len(p)) + p for p in batch)
            with self._state_lock:
                if self._session_gen != batch_gen:
                    continue
                with self._data_lock:
                    sock = self._data_sock
                    sent = False
                    if sock is not None:
                        try:
                            sock.sendall(data)
                            sent = True
                        except OSError:
                            # Unklar, wieviel gesendet wurde. Nicht erneut
                            # in denselben Datenstrom einreihen.
                            pass
                if sock is None:
                    carry, self._carry = self._carry, None
                    for item in reversed(batch + ([carry] if carry is not None else [])):
                        self._requeue_front(item)
            if sock is None:
                self._stop.wait(0.2)
                continue
            if not sent:
                self.dropped += len(batch)
            else:
                self.tx_batches += 1
                if len(batch) > 1:
                    self.tx_coalesced += len(batch) - 1
                if self.log and len(batch) > 1:
                    self.log.info("VARA: %d payloads (%d bytes) bundled",
                                  len(batch), total)
            drain_done = False
            with self._state_lock:
                if self._session_gen == batch_gen:
                    self._inflight = max(0, self._inflight - len(batch))
                    self._queued_bytes = max(
                        0, self._queued_bytes - sum(len(p) for p in batch))
                    if sent:
                        self._unreported_bytes += total
                        self._unreported_since = time.time()
                    drain_done = (
                        self._drain_disconnect
                        and self._inflight == 0
                        and not self._disconnect_sent
                    )
                    if drain_done:
                        self._disconnect_sent = True
                        self._drain_disconnect = False
                        self._send_control("DISCONNECT")
            if drain_done:
                if self.log:
                    self.log.info("VARA: DISCONNECT after drain")

    def drain(self, timeout: float = 20.0) -> bool:
        """Wartet, bis Restdaten an Mercury uebergeben und ausgeliefert sind.

        Der Data-Port bleibt dabei offen. Erst wenn die eigene Queue leer
        ist und Mercury keinen Puffer mehr meldet, wird DISCONNECT gesendet.
        """
        with self._state_lock:
            active = self._session_active or self._connect_pending
            pending = self._inflight
        if not active and not pending:
            return True
        self.disconnect_peer()
        deadline = time.time() + max(0.0, timeout)
        while time.time() < deadline and not self._stop.is_set():
            with self._state_lock:
                inflight = self._inflight
                session = self._session_active or self._connect_pending
            if inflight == 0 and not session:
                return True
            if inflight == 0 and not self.ptt and self.buffer_bytes == 0:
                # Mercury hat nichts mehr zu senden; DISCONNECT ist raus.
                if self._disconnect_sent:
                    return True
            time.sleep(0.1)
        with self._state_lock:
            return self._inflight == 0

    def _close_data(self) -> None:
        with self._data_lock:
            sock = self._data_sock
            self._data_sock = None
        self._data_ready.clear()
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


class NullTransport:
    """Platzhalter fuer ``[mercury] transport = none`` (reine MeshCom-Station
    ohne Funkgeraet und Mercury): nimmt nichts an, sendet nichts, meldet
    sich nie als verbunden.  Hat dieselbe Schnittstelle wie
    ``VaraTransport``, damit der Rest von gnos unveraendert bleibt."""

    def __init__(self) -> None:
        self.on_session_lost = None

    def start(self) -> None:
        pass

    def stop(self, drain_timeout: float = 0.0, *, abort: bool = False) -> None:
        pass

    def is_connected(self) -> bool:
        return False

    def connect_peer(self, call: str) -> bool:
        return False

    def disconnect_peer(self) -> None:
        pass

    def abort_peer(self) -> None:
        pass

    def send_payload(self, data: bytes) -> bool:
        return False

    def send_ax(self, *args, **kwargs) -> bool:
        return False

    def pending_payloads(self) -> int:
        return 0

    def set_peer_hint(self, call: str) -> None:
        pass

    def send_ax25(self, payload: bytes, port: int = 0) -> bool:
        return False

    def end_session(self) -> None:
        pass
