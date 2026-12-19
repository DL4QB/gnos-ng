"""Mercury-only Link fuer den VARA-ARQ-Betrieb.

Kein AX.25: Verbindungsaufbau und -abbau laufen ueber die VARA-Control-
Schnittstelle (`CONNECT`/`DISCONNECT`), Nutzdaten gehen direkt ueber den
Data-Port (Laengenpraefix wird vom VaraTransport gerahmt).

Die Klasse bietet dieselbe schmale Schnittstelle, die GnosApp von
Ax25Link erwartet:
    connect, disconnect, force_disconnect, send_data, send_ui,
    pending_frames, state, connected, peer_call, tx_frames, rx_frames
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional


class MercuryLinkState:
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTING = "disconnecting"


class MercuryLink:
    def __init__(
        self,
        local_call: str,
        transport,
        on_data: Optional[Callable[[bytes], None]] = None,
        on_state: Optional[Callable[[str, dict], None]] = None,
        on_ui: Optional[Callable] = None,
        on_tx: Optional[Callable] = None,
        logger=None,
    ) -> None:
        self.local = local_call.upper()
        self.transport = transport
        self.on_data = on_data or (lambda data: None)
        self.on_state = on_state or (lambda state, info: None)
        self.on_ui = on_ui or (lambda frame: None)
        self.on_tx = on_tx or (lambda frame: None)
        self.log = logger
        self.state = MercuryLinkState.DISCONNECTED
        self.peer: Optional[str] = None
        self.incoming = False
        self.last_error = ""
        self.tx_frames = 0
        self.rx_frames = 0
        self.tx_data = 0
        self.rx_data = 0
        # letzter Nutzdatenfortschritt (Mail-Waechter)
        self.last_data = time.time()
        self._buffer_seen = 0
        self._lock = threading.RLock()
        transport.on_session_change = self._on_session

    @property
    def connected(self) -> bool:
        return self.state == MercuryLinkState.CONNECTED

    @property
    def peer_call(self) -> str:
        return self.peer or ""

    def start(self) -> None:
        pass

    def close(self) -> None:
        try:
            self.disconnect()
        except Exception:
            pass

    def connect(self, target: str) -> bool:
        target = target.upper().strip()
        with self._lock:
            if self.state != MercuryLinkState.DISCONNECTED:
                self.last_error = f"busy ({self.state})"
                return False
            self.peer = target
            self.incoming = False
            self.state = MercuryLinkState.CONNECTING
            self.last_error = ""
            self.last_data = time.time()
        if not self.transport.connect_peer(target):
            with self._lock:
                if self.state == MercuryLinkState.CONNECTING:
                    self.state = MercuryLinkState.DISCONNECTED
                    self.peer = None
            self.last_error = "CONNECT could not be sent"
            return False
        self._notify(MercuryLinkState.CONNECTING, {
            "peer": target, "incoming": False, "reason": "connect",
        })
        return True

    def disconnect(self) -> None:
        aborted = False
        with self._lock:
            if self.state == MercuryLinkState.DISCONNECTED:
                return
            if self.state == MercuryLinkState.CONNECTING:
                self.state = MercuryLinkState.DISCONNECTED
                self.peer = None
                aborted = True
            elif self.state == MercuryLinkState.DISCONNECTING:
                return
            else:
                self.state = MercuryLinkState.DISCONNECTING
        # Transport und App ausserhalb der Sperre: der VARA-Control-Thread
        # ruft _on_session mit derselben Sperre (sonst Verklemmung).
        self.transport.disconnect_peer()
        if aborted:
            self._notify(MercuryLinkState.DISCONNECTED, {
                "peer": "", "incoming": False, "reason": "aborted",
            })

    def hard_disconnect(self, reason: str = "manual") -> None:
        """Harter Abbau: ABORT an Mercury, lokalen Zustand sofort freigeben."""
        with self._lock:
            if self.state == MercuryLinkState.DISCONNECTED:
                return
            peer = self.peer or ""
            incoming = self.incoming
            self.state = MercuryLinkState.DISCONNECTED
            self.peer = None
            self.last_error = reason
        try:
            if hasattr(self.transport, "abort_peer"):
                self.transport.abort_peer()
        except Exception:
            if self.log:
                self.log.exception("error on hard Mercury disconnect")
        self._notify(MercuryLinkState.DISCONNECTED, {
            "peer": peer, "incoming": incoming, "reason": reason,
        })

    def force_disconnect(self, reason: str = "Mercury disconnected") -> None:
        with self._lock:
            if self.state == MercuryLinkState.DISCONNECTED:
                return
            peer = self.peer or ""
            incoming = self.incoming
            self.state = MercuryLinkState.DISCONNECTED
            self.peer = None
            self.last_error = reason
        self._notify(MercuryLinkState.DISCONNECTED, {
            "peer": peer, "incoming": incoming, "reason": reason,
        })

    def send_data(self, data: bytes) -> bool:
        if not data:
            return True
        if not self.connected:
            return False
        if not self.transport.send_payload(data):
            return False
        with self._lock:
            self.tx_frames += 1
            self.last_data = time.time()
            self.tx_data += len(data)
        try:
            self.on_tx(data)
        except Exception:
            if self.log:
                self.log.exception("error in MercuryLink TX callback")
        return True

    def send_ui(self, target: str, info: bytes, pid: int = 0, src: str = "") -> bool:
        # Mercury-only: keine AX.25-UI-Frames.
        return False

    def pending_frames(self) -> int:
        return self.transport.pending_payloads()

    @property
    def buffer_bytes(self) -> int:
        """Sendeueberhang fuer die Flusskontrolle (Queue + Mercury-Puffer)."""
        backlog = getattr(self.transport, "tx_backlog_bytes", None)
        if callable(backlog):
            return int(backlog())
        return int(getattr(self.transport, "buffer_bytes", 0) or 0)

    def note_buffer_progress(self) -> None:
        """Abnehmender Mercury-Sendepuffer zaehlt als Datenfluss."""
        size = self.buffer_bytes
        if size < self._buffer_seen:
            self.last_data = time.time()
        self._buffer_seen = size

    # -- Transport-Callbacks -------------------------------------------
    def on_transport_data(self, data: bytes) -> None:
        with self._lock:
            self.rx_frames += 1
            self.last_data = time.time()
            self.rx_data += len(data)
        try:
            self.on_data(data)
        except Exception:
            if self.log:
                self.log.exception("error in MercuryLink data callback")

    def _on_session(self, active: bool, peer: str, incoming: bool) -> None:
        notify = None
        with self._lock:
            if active:
                self.last_data = time.time()
                self.peer = peer.upper().strip()
                self.incoming = incoming
                self.state = MercuryLinkState.CONNECTED
                notify = (MercuryLinkState.CONNECTED, {
                    "peer": self.peer, "incoming": incoming, "reason": "ok",
                    "dst": getattr(self.transport, "session_dst", ""),
                })
            else:
                if self.state == MercuryLinkState.DISCONNECTED:
                    return
                old_peer = self.peer or peer
                self.state = MercuryLinkState.DISCONNECTED
                self.peer = None
                notify = (MercuryLinkState.DISCONNECTED, {
                    "peer": old_peer, "incoming": self.incoming,
                    "reason": "disconnected",
                })
        if notify:
            self._notify(*notify)

    def _notify(self, state: str, info: dict) -> None:
        try:
            self.on_state(state, info)
        except Exception:
            if self.log:
                self.log.exception("error in MercuryLink state callback")
