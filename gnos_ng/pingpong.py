"""Client fuer das Ping-Pong-Convers-Protokoll (conversd, TCP-Port 3600).

Implementiert den Zeilenparser, Abfragen ohne Anmeldung (/online l)
sowie eine zustandsbehaftete Sitzungsklasse (PPSession) mit eigenem
Lese-Thread und optionalem Wiederverbinden.

Quelle Protokoll: SPECS (Tampa PingPong conversd).
"""

from __future__ import annotations

import re
import socket
import threading
import time
from typing import Callable, Optional

_TAG_RE = re.compile(r"^<([^<>]+)>: ?(.*)$")
_SYS_RE = re.compile(r"^\*\*\*\s*(?:\(\d{1,2}:\d{2}\)\s*)?(.*)$")

_MAX_SEND_LEN = 250
_MAX_LINE = 8192            # Bytes ohne Zeilenende, danach verwerfen
_CONT_HOLD = 0.5            # Sekunden, die eine Nachricht auf Fortsetzungen wartet
_CONT_MAX = 2048            # Zeichen, ab denen eine gehaltene Nachricht gemeldet wird


def _strip_ctrl(text: str) -> str:
    """Entfernt Steuerzeichen ausser dem normalen Leerzeichen."""
    return "".join(
        ch for ch in text if ch == " " or (ord(ch) >= 32 and ord(ch) != 127)
    )


def _decode_bytes(data: bytes) -> str:
    """Dekodiert Bytes bevorzugt als UTF-8, bei Fehler als latin-1."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def parse_line(text: str) -> tuple[str, str, str, str]:
    """Zerlegt eine Serverzeile in (kind, nick, channel, body).

    kind ist eine von: "msg", "priv", "sys", "cont", "other".
    """
    if not text:
        return ("other", "", "", "")

    # Fortsetzungszeilen beginnen mit Leerzeichen oder Tabulator
    if text[0] in (" ", "\t"):
        body = _strip_ctrl(text.lstrip(" \t"))
        return ("cont", "", "", body)

    line = _strip_ctrl(text)
    if not line:
        return ("other", "", "", "")

    sys_match = _SYS_RE.match(line)
    if sys_match:
        return ("sys", "", "", sys_match.group(1))

    tag_match = _TAG_RE.match(line)
    if tag_match:
        tag, body = tag_match.group(1), tag_match.group(2)
        if tag.startswith("*") and tag.endswith("*") and len(tag) > 2:
            nick = "".join(tag[1:-1].split()).lower()
            if nick:
                return ("priv", nick, "", body)
        elif ":" in tag:
            chan_part, nick_part = tag.split(":", 1)
            chan = chan_part.strip()
            nick = "".join(nick_part.split()).lower()
            if nick:
                return ("msg", nick, chan, body)
        else:
            nick = "".join(tag.split()).lower()
            if nick:
                return ("msg", nick, "", body)

    return ("other", "", "", line)


def parse_online(text: str) -> dict[int, list[str]]:
    """Parst die Ausgabe von '/online l' in {kanal: [sortierte_namen]}."""
    channels: dict[int, set[str]] = {}
    for raw_line in text.splitlines():
        line = _strip_ctrl(raw_line).strip()
        if not line:
            continue
        # Begruessung (* ...) und Summenzeilen (*** ...) ueberspringen
        if line.startswith("*"):
            continue

        tokens = line.split()
        if len(tokens) < 4:
            continue
        # Kopfzeile ueberspringen
        if tokens[0].lower() == "user" and any(
            t.lower() == "channel" for t in tokens[1:]
        ):
            continue

        nick = tokens[0].rstrip("@").lower()
        if not nick:
            continue

        # Optionales '@' als eigenes Token fuer Kanaloperatoren beruecksichtigen
        rest = tokens[2:] if tokens[1] == "@" else tokens[1:]
        # rest = Host [Via] Kanal ...: Teilnehmer direkt auf dem Server
        # haben keine Via-Spalte ("dl4qb-11@ db0blo   4411  21:12")
        chan_tok = next((t for t in rest[1:3] if t.isdigit()), "")
        if not chan_tok:
            continue

        chan = int(chan_tok)
        channels.setdefault(chan, set()).add(nick)

    return {chan: sorted(channels[chan]) for chan in sorted(channels)}


def query(host: str, port: int, command: str, timeout: float = 8.0) -> str:
    """Sendet einen Einzelbefehl an conversd und liefert die Antwort als Text."""
    deadline = time.monotonic() + timeout
    payload = (command.rstrip("\r\n") + "\r\n").encode("utf-8")
    buf = bytearray()

    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(payload)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(2.0, remaining))
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf.extend(chunk)

    return _decode_bytes(bytes(buf))


def online_channels(
    host: str, port: int, timeout: float = 8.0
) -> dict[int, list[str]]:
    """Fragt '/online l' ab und liefert die aktiven Kanaele mit Teilnehmern."""
    return parse_online(query(host, port, "/online l", timeout=timeout))


class PPSession:
    """Zustandsbehaftete Ping-Pong-Convers-Sitzung mit eigenem Lese-Thread."""

    RETRY_FIRST = 30.0
    RETRY_MAX = 300.0

    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        channel: int | str,
        on_line: Callable[[str, str, str, str], None],
        on_state: Optional[Callable[[str, str], None]] = None,
        log: Optional[object] = None,
        reconnect: bool = False,
        connect_timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.name = name
        self.channel = channel
        self._on_line = on_line
        self._on_state = on_state
        self.log = log
        self.reconnect = reconnect
        self.connect_timeout = connect_timeout

        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._connected = False
        self._closed_emitted = False

    @property
    def connected(self) -> bool:
        """True, solange eine aktive Verbindung zum Server besteht."""
        with self._lock:
            return self._connected

    def start(self) -> None:
        """Startet den Hintergrund-Thread und verbindet zum Server."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._closed_emitted = False
            self._thread = threading.Thread(
                target=self._run,
                name=f"pp-{self.name}",
                daemon=True,
            )
            self._thread.start()

    def send(self, text: str) -> bool:
        """Sendet eine Zeile an den Server; False wenn nicht verbunden."""
        cleaned = _strip_ctrl(text)[:_MAX_SEND_LEN]
        data = (cleaned + "\r\n").encode("utf-8")
        with self._lock:
            if not self._connected or self._sock is None:
                return False
            sock = self._sock
        if not self._send_lock.acquire(timeout=1.0):
            return False
        try:
            if self._stop_event.is_set():
                return False
            sock.sendall(data)
            return True
        except OSError as exc:
            if self.log is not None:
                self.log.warning("PingPong send failed: %s", exc)
            return False
        finally:
            self._send_lock.release()

    def join(self, channel: int | str) -> bool:
        """Wechselt den Kanal und merkt den neuen Kanalnamen."""
        self.channel = channel
        return self.send(f"/join {channel}")

    def stop(self) -> None:
        """Beendet die Sitzung sauber und meldet 'closed' genau einmal."""
        self._stop_event.set()
        with self._lock:
            sock = self._sock
            was_connected = self._connected
            self._connected = False
            self._sock = None
            thread = self._thread

        if sock is not None:
            if was_connected and self._send_lock.acquire(blocking=False):
                try:
                    sock.settimeout(0.2)
                    sock.sendall(b"/quit\r\n")
                except OSError:
                    pass
                finally:
                    self._send_lock.release()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        self._emit_state("closed", "stopped")

    def _safe_on_line(
        self, kind: str, nick: str, channel: str, body: str
    ) -> None:
        try:
            self._on_line(kind, nick, channel, body)
        except Exception:
            if self.log is not None:
                self.log.exception("Unhandled exception in on_line callback")

    def _emit_state(self, state: str, detail: str) -> None:
        with self._state_lock:
            if state == "connected":
                self._closed_emitted = False
            elif state == "closed":
                if self._closed_emitted:
                    return
                self._closed_emitted = True

        if self._on_state is None:
            return
        try:
            self._on_state(state, detail)
        except Exception:
            if self.log is not None:
                self.log.exception("Unhandled exception in on_state callback")

    def _run(self) -> None:
        delay = self.RETRY_FIRST
        try:
            while not self._stop_event.is_set():
                sock: Optional[socket.socket] = None
                try:
                    sock = socket.create_connection(
                        (self.host, self.port), timeout=self.connect_timeout
                    )
                    # Auch Schreibvorgaenge muessen bei einer nicht mehr
                    # lesenden Gegenstelle zeitlich begrenzt bleiben.
                    sock.settimeout(1.0)
                    with self._lock:
                        if self._stop_event.is_set():
                            sock.close()
                            sock = None
                            break
                        self._sock = sock
                        self._connected = True

                    login = f"/NAME {self.name} {self.channel}\r\n".encode(
                        "utf-8"
                    )
                    sock.sendall(login)
                    delay = self.RETRY_FIRST
                    if self.log is not None:
                        self.log.info(
                            "PingPong connected to %s:%s as %s (channel %s)",
                            self.host,
                            self.port,
                            self.name,
                            self.channel,
                        )
                    self._emit_state("connected", f"{self.host}:{self.port}")
                    self._read_loop(sock)
                except OSError as exc:
                    if not self._stop_event.is_set():
                        if self.log is not None:
                            self.log.warning(
                                "PingPong connection error: %s", exc
                            )
                        self._emit_state("error", str(exc))
                except Exception:
                    if not self._stop_event.is_set():
                        if self.log is not None:
                            self.log.exception(
                                "Unexpected error in PingPong session"
                            )
                        self._emit_state("error", "unexpected error")
                finally:
                    with self._lock:
                        self._connected = False
                        if self._sock is sock and sock is not None:
                            self._sock = None
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass

                if self._stop_event.is_set() or not self.reconnect:
                    break

                if self.log is not None:
                    self.log.info("PingPong reconnecting in %.1f s", delay)
                if self._stop_event.wait(delay):
                    break
                delay = min(delay * 2.0, self.RETRY_MAX)
        finally:
            if self._stop_event.is_set():
                self._emit_state("closed", "stopped")

    def _flush_held(
        self, held: Optional[tuple[str, str, str, str]]
    ) -> Optional[tuple[str, str, str, str]]:
        """Meldet eine gehaltene Nachricht und liefert None zurueck."""
        if held is not None:
            self._safe_on_line(*held)
        return None

    def _handle_line(
        self,
        kind: str,
        nick: str,
        chan: str,
        body: str,
        held: Optional[tuple[str, str, str, str]],
    ) -> Optional[tuple[str, str, str, str]]:
        """Haelt msg/priv kurz und haengt folgende cont-Zeilen an.

        Liefert die (ggf. aktualisierte) gehaltene Nachricht zurueck.
        """
        if kind == "cont":
            if held is None:
                # Fortsetzungszeile ohne gehaltene Nachricht: wie bisher melden.
                self._safe_on_line(kind, nick, chan, body)
                return None
            held_kind, held_nick, held_chan, held_body = held
            held_body = f"{held_body} {body}"
            if len(held_body) > _CONT_MAX:
                # Grenze erreicht: sofort melden statt weiter anzuhaengen.
                self._safe_on_line(held_kind, held_nick, held_chan, held_body)
                return None
            return (held_kind, held_nick, held_chan, held_body)

        # Jede andere Zeile beendet die Wartezeit: erst gehaltene melden.
        held = self._flush_held(held)

        if kind in ("msg", "priv"):
            # Neue Nachricht halten und auf Fortsetzungen warten.
            return (kind, nick, chan, body)

        # sys/other werden nie gehalten.
        self._safe_on_line(kind, nick, chan, body)
        return None

    def _read_loop(self, sock: socket.socket) -> None:
        buf = bytearray()
        held: Optional[tuple[str, str, str, str]] = None
        try:
            while not self._stop_event.is_set():
                # Gehaltene Fortsetzungszeilen zeitnah ausliefern; auch
                # ohne gehaltene Zeile bleiben alle I/O-Aufrufe begrenzt.
                sock.settimeout(_CONT_HOLD if held is not None else 1.0)
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    # Keine Daten: gehaltene Nachricht jetzt melden.
                    held = self._flush_held(held)
                    continue
                if not data:
                    # Verbindung beendet: erst gehaltene Nachricht, dann Status.
                    held = self._flush_held(held)
                    if not self._stop_event.is_set():
                        if self.log is not None:
                            self.log.info("PingPong connection closed by peer")
                        self._emit_state("closed", "connection closed by peer")
                    break

                buf.extend(data)
                if b"\n" not in buf:
                    if len(buf) > _MAX_LINE:
                        buf = bytearray()       # Zeile ohne Ende verwerfen
                    continue

                parts = buf.split(b"\n")
                buf = bytearray(parts.pop())
                for raw_line in parts:
                    if raw_line.endswith(b"\r"):
                        raw_line = raw_line[:-1]
                    text = _decode_bytes(raw_line)
                    kind, nick, chan, body = parse_line(text)
                    held = self._handle_line(kind, nick, chan, body, held)
        finally:
            # Beim stop() oder OSError eine gehaltene Nachricht nicht verlieren.
            if held is not None:
                self._safe_on_line(*held)
