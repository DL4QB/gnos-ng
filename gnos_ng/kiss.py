"""KISS-Framing und KISS-ueber-TCP-Client fuer das Mercury-Modem.

Mercury akzeptiert KISS auf TCP (Broadcast-Port 8100).  Der KISS-Rahmen ist:

    FEND  cmd  payload(escaped)  FEND

cmd = (port << 4) | typ; typ 0 = AX.25-Daten.  Sonderzeichen im Payload
werden mit FESC/TFEND/TFESC maskiert.
"""

from __future__ import annotations

import queue
import socket
import threading
import time
from typing import Callable, Optional

FEND = 0xC0
FESC = 0xDB
TFEND = 0xDC
TFESC = 0xDD

CMD_DATA = 0x00

# KISS-Parameterbefehle (RTFM: TXDELAY, PERSIST, SLOTTIME).
CMD_TXDELAY = 0x01
CMD_PERSIST = 0x02
CMD_SLOTTIME = 0x03


class KissError(Exception):
    pass


def make_frame(payload: bytes, port: int = 0, command: int = CMD_DATA) -> bytes:
    """Vollstaendiger KISS-Rahmen (FEND ... FEND) fuer beliebige Kommandos."""
    return encode_kiss(payload, port=port, command=command)


def encode_kiss(payload: bytes, port: int = 0, command: int = CMD_DATA) -> bytes:
    """Erzeugt einen vollstaendigen KISS-Rahmen inkl. FEND-Begrenzung."""
    out = bytearray([FEND, ((port & 0x0F) << 4) | (command & 0x0F)])
    for b in payload:
        if b == FEND:
            out += bytes([FESC, TFEND])
        elif b == FESC:
            out += bytes([FESC, TFESC])
        else:
            out.append(b)
    out.append(FEND)
    return bytes(out)


class KissDecoder:
    """Inkrementeller KISS-Parser fuer einen TCP-Bytestrom."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._escape = False
        self._in_frame = False
        # Text vor dem ersten FEND (HAMNET-Server: Kennzeile), begrenzt
        self.preamble = bytearray()
        self.frames = 0
        self.errors = 0

    def reset(self) -> None:
        self._buf.clear()
        self._escape = False
        self._in_frame = False
        self.preamble = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, int, bytes]]:
        result: list[tuple[int, int, bytes]] = []
        for b in data:
            if b == FEND:
                if self._in_frame and self._buf:
                    self.frames += 1
                    cmd = self._buf[0]
                    result.append(((cmd >> 4) & 0x0F, cmd & 0x0F, bytes(self._buf[1:])))
                elif self._in_frame:
                    self.errors += 1
                self._buf.clear()
                self._escape = False
                self._in_frame = True
                continue
            if not self._in_frame:
                # Muell vor dem ersten FEND ignorieren (aber merken: Kennzeile).
                if len(self.preamble) < 512:
                    self.preamble.append(b)
                continue
            if self._escape:
                if b == TFEND:
                    self._buf.append(FEND)
                elif b == TFESC:
                    self._buf.append(FESC)
                else:
                    self._buf.append(b)
                self._escape = False
            elif b == FESC:
                self._escape = True
            else:
                self._buf.append(b)
            if len(self._buf) > 4096:
                self.errors += 1
                self._buf.clear()
                self._in_frame = False
        return result


class KissClient:
    """Reconnectender KISS-TCP-Client.

    Callbacks laufen im Reader-Thread und muessen schnell und thread-safe sein.
    Senden ist nicht blockierend (Queue + Writer-Thread).
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_packet: Callable[[int, int, bytes], None],
        on_status: Optional[Callable[[str, str], None]] = None,
        reconnect_delay: float = 5.0,
        logger=None,
        on_line: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.host = host
        # Textzeilen der Gegenstelle vor dem ersten KISS-Rahmen (HAMNET:
        # Kennzeile mit Nonce, Anmeldung angenommen/abgelehnt)
        self.on_line = on_line
        self._lines_seen = 0
        self.port = port
        self.on_packet = on_packet
        self.on_status = on_status or (lambda state, detail: None)
        self.reconnect_delay = reconnect_delay
        self._fail_logged = False
        self._was_connected = False
        self.log = logger

        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._wake = threading.Event()       # Wartezeit vor Neuverbindung abbrechen
        self._sendq: queue.Queue[bytes] = queue.Queue(maxsize=512)
        self._reader: Optional[threading.Thread] = None
        self._writer: Optional[threading.Thread] = None
        self._decoder = KissDecoder()
        self._lock = threading.Lock()
        self.tx_frames = 0
        self.rx_frames = 0
        self.dropped = 0

    # -- Lebenszyklus ---------------------------------------------------
    def start(self) -> None:
        if self._reader and self._reader.is_alive():
            return
        self._stop.clear()
        self._reader = threading.Thread(target=self._run_reader, name="kiss-reader", daemon=True)
        self._writer = threading.Thread(target=self._run_writer, name="kiss-writer", daemon=True)
        self._reader.start()
        self._writer.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            sock = self._sock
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
        return self._connected.is_set()

    def reconnect(self) -> None:
        """Bestehende Verbindung schliessen; der Reader verbindet sofort neu."""
        self._wake.set()
        with self._lock:
            sock = self._sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _emit_lines(self) -> None:
        """Neue vollstaendige Zeilen der Vorrede an ``on_line`` melden."""
        lines = bytes(self._decoder.preamble).split(b"\n")[:-1]
        while self._lines_seen < len(lines):
            line = lines[self._lines_seen].decode("ascii", "replace").strip()
            self._lines_seen += 1
            if not line:
                continue
            try:
                self.on_line(line)
            except Exception:
                if self.log:
                    self.log.exception("error in KISS line callback")

    @property
    def greeting(self) -> str:
        """Erste Textzeile der Gegenstelle vor dem ersten KISS-Rahmen
        (HAMNET-Server: ``GNOS-HAMNET <call> <version>``), sonst leer."""
        raw = bytes(self._decoder.preamble).split(b"\n", 1)[0]
        return raw.decode("ascii", "replace").strip()

    # -- Senden ---------------------------------------------------------
    # Rahmen, die so lange nicht an das Modem gingen (Direwolf weg), werden
    # verworfen statt nach dem Wiederverbinden gesammelt auf die Luft zu gehen
    # (alte SABM, Abfragen und I-Rahmen laengst abgebauter Verbindungen).
    STALE_AFTER = 10.0

    def _enqueue(self, frame: bytes) -> bool:
        frame = (time.monotonic(), frame)
        try:
            self._sendq.put_nowait(frame)
            return True
        except queue.Full:
            try:
                self._sendq.get_nowait()
                self.dropped += 1
            except queue.Empty:
                pass
            try:
                self._sendq.put_nowait(frame)
            except queue.Full:
                self.dropped += 1
                return False
            return True

    def send_ax25(self, payload: bytes, port: int = 0) -> bool:
        return self._enqueue(make_frame(payload, port=port, command=CMD_DATA))

    def send_command(self, cmd: int, value_bytes: bytes, port: int = 0) -> bool:
        """KISS-Parameterbefehl (z. B. TXDELAY) ueber denselben Sendeweg."""
        return self._enqueue(make_frame(bytes(value_bytes), port=port,
                                        command=cmd))

    # -- Threads --------------------------------------------------------
    def _run_reader(self) -> None:
        while not self._stop.is_set():
            sock = None
            try:
                sock = socket.create_connection((self.host, self.port), timeout=10)
                sock.settimeout(0.5)
                with self._lock:
                    self._sock = sock
                self._decoder.reset()
                self._lines_seen = 0
                if self._stop.is_set():
                    break
                self._connected.set()
                self.on_status("connected", f"{self.host}:{self.port}")
                self._fail_logged = False
                self._was_connected = True
                if self.log:
                    self.log.info("KISS connected: %s:%s", self.host, self.port)
                while not self._stop.is_set():
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    frames = self._decoder.feed(data)
                    if self.on_line is not None:
                        self._emit_lines()
                    for port, cmd, payload in frames:
                        if cmd != CMD_DATA:
                            continue
                        self.rx_frames += 1
                        try:
                            self.on_packet(port, cmd, payload)
                        except Exception:
                            if self.log:
                                self.log.exception("error in KISS callback")
            except OSError as exc:
                if not self._stop.is_set() and self.log and not self._fail_logged:
                    self.log.warning("KISS connection failed: %s", exc)
                    self._fail_logged = True
            finally:
                self._connected.clear()
                with self._lock:
                    self._sock = None
                try:
                    if sock:
                        sock.close()
                except OSError:
                    pass
                if not self._stop.is_set():
                    self.on_status("disconnected", f"{self.host}:{self.port}")
                    if self.log and self._was_connected:
                        self.log.info("KISS disconnected: %s:%s", self.host, self.port)
                self._was_connected = False
            self._wake.wait(self.reconnect_delay)
            self._wake.clear()
            if self._stop.is_set():
                break

    def _requeue_front(self, item) -> None:
        """Rahmen vorn wieder einreihen (Reihenfolge bleibt erhalten)."""
        with self._sendq.mutex:
            if self._sendq.maxsize and self._sendq._qsize() >= self._sendq.maxsize:
                self.dropped += 1
                return
            self._sendq.queue.appendleft(item)
            self._sendq.unfinished_tasks += 1
            self._sendq.not_empty.notify()

    def _run_writer(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._sendq.get(timeout=0.5)
            except queue.Empty:
                continue
            queued_at, frame = (item if isinstance(item, tuple)
                                else (time.monotonic(), item))
            if time.monotonic() - queued_at > self.STALE_AFTER:
                self.dropped += 1
                continue
            if not self._connected.wait(0.5):
                # Noch nicht verbunden: vorn wieder einreihen und warten.
                self._requeue_front(item)
                continue
            with self._lock:
                sock = self._sock
            if not sock:
                self._requeue_front(item)
                continue
            try:
                sock.sendall(frame)
                self.tx_frames += 1
            except OSError:
                self._requeue_front(item)
                time.sleep(0.2)
