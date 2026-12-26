"""Verbindungsorientierte AX.25-Schicht (Layer 2) fuer gnos-ng.

Mercury kann nur eine Gegenstelle gleichzeitig (1:1-ARQ).  Diese Klasse
implementiert deshalb genau eine virtuelle Verbindung:

  SABM -> UA            Verbindungsaufbau (mit Wiederholungen/T1)
  I-Frames              Nutzdaten, Fenster maxframe, N(S)/N(R)
  RR / REJ              Quittungen und Rueckforderung
  DISC -> UA            Abbau
  UI                    unbestätigte Beacons/Anzeige-Frames

Die App-Schicht bekommt einen Byte-Strom ueber on_data(); die Segmentierung
in App-Nachrichten (Zeilen) macht app.py.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from . import ax25
from .ax25 import Address, Frame


# AX.25 2.2: hoechstens acht Digipeater im Adressfeld; GNOS erlaubt bis 3
MAX_DIGIS = 3
FX25_FRAME = 263        # Byte in der Luft: FX.25-Block (255) plus Kennung (8)
SYNC_LINK_RETRY = 15   # AX.25-Wiederholungsgrenze fuer laufende Abgleiche


def path_back(frame: Frame) -> list:
    """Umgekehrter Digipeater-Pfad eines empfangenen Rahmens, H-Bits geloescht."""
    return [Address(d.call, d.ssid) for d in reversed(frame.digis or [])][:MAX_DIGIS]


def fully_repeated(frame: Frame) -> bool:
    """Alle Digipeater haben den Rahmen schon wiederholt (H-Bit gesetzt).
    Vorher ist er nicht fuer die Zielstation bestimmt (AX.25 2.2)."""
    return all(d.c_bit for d in (frame.digis or []))


class LinkError(Exception):
    pass


class LinkState:
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTING = "disconnecting"


class Ax25Channel:
    """Gemeinsamer Funkkanal mehrerer AX.25-Links auf einem Port.

    ``baud``/``tx_overhead`` und der belegte Sendezeitraum
    (``air_busy_until``) werden geteilt, damit T1 erst nach dem Ende JEDER
    eigenen Aussendung auf der Frequenz zaehlt (Halbduplex).  Jeder Link
    rechnet weiterhin seine eigenen V(S)/V(A)/V(R), T1/T3, Wiederholungen
    und Fenster.
    """

    def __init__(self, baud: int = 0, tx_overhead: float = 0.0) -> None:
        self.baud = max(0, int(baud))
        self.tx_overhead = max(0.0, float(tx_overhead))
        self.air_busy_until = 0.0
        self.connected_links = 1
        self._lock = threading.Lock()

    def note_airtime(self, nbytes: int) -> None:
        """Sendezeit eines Frames auf den belegten Kanal aufaddieren."""
        if self.baud <= 0:
            return
        now = time.time()
        duration = (nbytes + 10) * 8 / self.baud * 1.1
        with self._lock:
            if self.air_busy_until < now:
                start = now + self.tx_overhead
            else:
                start = self.air_busy_until
            self.air_busy_until = start + duration

    def note_rx_airtime(self, nbytes: int) -> None:
        """Fremde Sendezeit auf dem gemeinsamen Halbduplex-Kanal beruecksichtigen."""
        if self.baud <= 0:
            return
        now = time.time()
        duration = (max(0, int(nbytes)) + 10) * 8 / self.baud * 1.1
        with self._lock:
            base = max(now, self.air_busy_until)
            self.air_busy_until = base + duration

    def busy_until(self) -> float:
        return self.air_busy_until


class Ax25Link:
    def __init__(
        self,
        local_call: str,
        transport,
        paclen: int = 256,
        maxframe: int = 4,
        retry: int = 8,
        t1: float = 4.0,
        t3: float = 30.0,
        t2: float = 0.0,
        baud: int = 0,
        tx_overhead: float = 0.0,
        accept_incoming: bool = True,
        channel: Optional["Ax25Channel"] = None,
        on_data: Optional[Callable[[bytes], None]] = None,
        on_state: Optional[Callable[[str, dict], None]] = None,
        on_ui: Optional[Callable[[Frame], None]] = None,
        on_tx: Optional[Callable[[Frame], None]] = None,
        logger=None,
    ) -> None:
        self.local = ax25.parse_call(local_call)
        self._default_local = self.local
        self.transport = transport
        self.paclen = max(32, min(1024, paclen))
        self.maxframe = max(1, min(7, maxframe))
        self._max_maxframe = self.maxframe
        self._clean_acks = 0
        self.retry = max(1, retry)
        self._default_retry = self.retry
        self.t1 = max(0.1, t1)
        self.t3 = max(0.0, t3)
        # T2 (Antwortverzoegerung): ein I-Rahmen wird nicht sofort mit einem
        # eigenen RR quittiert.  Sendet die App innerhalb von T2 eine Antwort,
        # traegt deren I-Rahmen die Quittung (N(R)) mit; sonst geht nach T2
        # ein RR.  Mehrere I-Rahmen einer Aussendung bekommen ein RR.  0 =
        # sofort quittieren (bisheriges Verhalten).
        self.t2 = max(0.0, t2)
        self._ack_due = 0.0
        # Gegenstelle meldet RNR (Empfaenger voll): keine neuen I-Rahmen.
        self._peer_busy = False
        # Gemeinsamer Kanalzustand (Sendezeit): ohne ``channel`` legt der Link
        # wie bisher einen eigenen an (bestehende Tests bleiben gueltig).
        self.channel = (channel if channel is not None
                        else Ax25Channel(baud, tx_overhead))
        self._ukw_pace_ms = 0
        self._ukw_lease_until = 0.0
        self._ukw_next_data = 0.0
        # Sendzeit des Funkkanals: ``baud = 0`` schaltet die Schaetzung ab
        # (Verhalten wie bisher); ``tx_overhead`` ist TXDELAY + Modemlatenz.
        self.baud = self.channel.baud
        self.tx_overhead = self.channel.tx_overhead
        self.accept_incoming = accept_incoming
        self.on_data = on_data or (lambda data: None)
        self.on_state = on_state or (lambda state, info: None)
        self.on_ui = on_ui or (lambda frame: None)
        self.on_tx = on_tx or (lambda frame: None)
        self.log = logger

        self.state = LinkState.DISCONNECTED
        self.peer: Optional[Address] = None
        # Digipeater-Pfad zur Gegenstelle (hoechstens MAX_DIGIS = 3), ohne H-Bit.
        # Ausgehend aus ``connect(via=...)``, eingehend der umgekehrte Pfad
        # des SABM.  Jeder Rahmen an die Gegenstelle traegt ihn.
        self.path: list[Address] = []
        self._rx_reply: Optional[tuple] = None   # (Absender, Rueckpfad) im Empfang
        self.incoming = False
        self.last_error = ""

        self.vs = 0  # naechste Sende-Sequenz
        self.va = 0  # aelteste unquittierte Sequenz
        self.vr = 0  # naechste erwartete Empfangs-Sequenz
        self._sendq: list[bytes] = []
        self._unacked: list[dict] = []  # {ns, data, sent}
        self._retries = 0
        self._timer_start = 0.0
        self._last_rx = time.time()
        self._last_tx = time.time()
        self._poll_sent = 0.0
        self._timer_recovery = False
        self._reject_exception = False
        self._reconnecting = False
        # Auf der laufenden Verbindung flossen schon Daten bzw. Quittungen.
        self._session_used = False
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self.tx_frames = 0
        self.rx_frames = 0
        self.tx_data = 0
        self.rx_data = 0

    # -- Lebenszyklus ---------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_timer, name="ax25-timer", daemon=True)
        self._thread.start()

    def close(self) -> None:
        try:
            if self.state in (LinkState.CONNECTED, LinkState.CONNECTING):
                self.disconnect()
        finally:
            self._stop.set()

    @property
    def connected(self) -> bool:
        return self.state == LinkState.CONNECTED

    @property
    def peer_call(self) -> str:
        return str(self.peer) if self.peer else ""

    # -- Oeffentliche Aktionen -----------------------------------------
    def connect(self, target: str, tries: Optional[int] = None,
                via: Optional[list] = None) -> bool:
        """SABM an ``target``; ``tries`` begrenzt die Anrufversuche (sonst N2);
        ``via`` = Digipeater (Rufzeichen, hoechstens ``MAX_DIGIS``)."""
        try:
            addr = ax25.parse_call(target)
            path = [ax25.parse_call(str(d)) for d in (via or [])]
        except ValueError as exc:
            self.last_error = str(exc)
            return False
        if len(path) > MAX_DIGIS:
            self.last_error = f"at most {MAX_DIGIS} digipeaters"
            return False
        connected_event = None
        with self._lock:
            if self.state != LinkState.DISCONNECTED:
                self.last_error = f"busy ({self.state})"
                return False
            self.local = self._default_local
            self.retry = self._default_retry
            self.peer = addr
            self.path = path
            self.incoming = False
            self.vs = self.va = self.vr = 0
            self._session_used = False
            self._sendq.clear()
            self._unacked.clear()
            self._retries = 0
            self._poll_sent = 0.0
            self._timer_recovery = False
            self._reject_exception = False
            self._closing = None
            self._ack_due = 0.0
            self._peer_busy = False
            self._connect_retry = max(0, tries - 1) if tries else None
            self.last_data = time.time()
            self.state = LinkState.CONNECTING
            self.last_error = ""
            self._timer_start = time.time()
            frame = ax25.sabm(self.local, addr, poll=True)
            connected_event = True
        self._send_frame(frame)
        self._notify_state(LinkState.CONNECTING, {
            "peer": str(addr), "incoming": False, "reason": "connect",
        })
        return True

    def disconnect(self) -> None:
        aborted = False
        frame = None
        with self._lock:
            if self.state == LinkState.DISCONNECTED:
                return
            if self.state == LinkState.CONNECTING:
                # Noch keine Verbindung aufgebaut: nur den Aufbau abbrechen,
                # kein DISC an eine Gegenstelle senden, die nie bestaetigt hat.
                self.state = LinkState.DISCONNECTED
                self.local = self._default_local
                self.retry = self._default_retry
                self.peer = None
                self._unacked.clear()
                self._sendq.clear()
                self._timer_recovery = False
                self._reject_exception = False
                aborted = True
            elif self.state == LinkState.DISCONNECTING:
                # Das eine DISC ist bereits gesendet; T1 wiederholt es.  Ein
                # zweites DISC wuerde nur doppelt auf die Luft gehen.
                return
            else:
                # Auch in der Timer-Recovery wird genau ein DISC (P=1) gesendet
                # und der Recovery-/REJ-Zustand samt Sendepuffern zurueckgesetzt
                # (AX.25 2.2 Awaiting Release, Befund K8/M13).
                self.state = LinkState.DISCONNECTING
                self._unacked.clear()
                self._sendq.clear()
                self._retries = 0
                self._poll_sent = 0.0
                self._ack_due = 0.0
                self._peer_busy = False
                self._timer_recovery = False
                self._reject_exception = False
                self._timer_start = time.time()
                frame = ax25.disc(self.local, self.peer, poll=True)
        if aborted:
            # Rueckruf ausserhalb der Sperre (wie handle_frame): die App darf
            # dort senden/trennen, ohne mit dem Timer-Thread zu verklemmen.
            self._notify_state(LinkState.DISCONNECTED, {
                "peer": "", "incoming": False, "reason": "aborted",
            })
        elif frame is not None:
            self._send_frame(frame)

    def send_data(self, data: bytes) -> bool:
        if not data:
            return True
        with self._lock:
            if self.state != LinkState.CONNECTED:
                return False
            for i in range(0, len(data), self.paclen):
                self._sendq.append(data[i : i + self.paclen])
            fair = getattr(self.channel, "fair_scheduler", None)
            if fair is not None:
                fair.set_pending(self, bool(self._sendq))
            self._pump_locked()
            return True

    def set_ukw_pace(self, pace_ms: int, lease_s: int) -> None:
        """Setzt eine begrenzte Laufzeitpause zwischen neuen I-Frames."""
        with self._lock:
            pace = max(0, min(500, int(pace_ms)))
            lease = max(1, min(90, int(lease_s)))
            self._ukw_pace_ms = pace
            self._ukw_lease_until = time.monotonic() + lease
            self._ukw_next_data = 0.0

    def hard_disconnect(self, reason: str = "manual") -> None:
        """Verbindung sofort abbauen, aber noch genau ein DISC (P=1) senden.

        Anders als :meth:`force_disconnect` wird hier nicht auf ein UA
        gewartet: Sendeschlange und unquittierte Frames werden verworfen,
        Timer-Recovery und REJ-Zustand zurueckgesetzt, ein DISC (P=1)
        abgeschickt und der lokale Zustand sofort auf ``disconnected``
        gesetzt.  Die Gegenstelle antwortet mit UA (oder DM), was im
        Grundzustand ohne Wirkung bleibt.  ``force_disconnect`` bleibt fuer
        den Fall, dass der Transport selbst weg ist und kein Frame mehr
        gesendet werden kann.
        """
        frame: Optional[Frame] = None
        notify: Optional[tuple[str, dict]] = None
        with self._lock:
            if self.state == LinkState.DISCONNECTED:
                return
            peer = str(self.peer) if self.peer else ""
            incoming = self.incoming
            # Im Aufbau (nur SABM, nie bestaetigt) kein DISC senden - wie
            # ``disconnect()``; sonst ginge nach "no answer" noch ein DISC
            # an eine Station auf die Luft, die nie verbunden war (Review).
            if self.peer is not None and self.state != LinkState.CONNECTING:
                frame = ax25.disc(self.local, self.peer, poll=True)
                if self.path:
                    # 0.47.74: Via-Pfad auch beim harten Trennen in den DISC
                    # uebernehmen - _send_frame haengt ihn nur an, solange
                    # self.peer gesetzt ist (wird hier gleich genullt; sonst
                    # ging der DISC ohne Digipeater hinaus).
                    frame.digis = [Address(d.call, d.ssid) for d in self.path]
                # Lokal sofort getrennt, das DISC aber wiederholen, bis die
                # Gegenstelle UA/DM sendet (live 27.11.: ging das eine DISC
                # verloren, sendete sie noch lange weiter).
                self._closing = {"frame": frame, "peer": str(self.peer),
                                 "tries": 1, "sent": time.time()}
            self.state = LinkState.DISCONNECTED
            self.local = self._default_local
            self.retry = self._default_retry
            self.peer = None
            self._unacked.clear()
            self._sendq.clear()
            self._retries = 0
            self._poll_sent = 0.0
            self._timer_recovery = False
            self._reject_exception = False
            self.last_error = reason
            notify = (LinkState.DISCONNECTED, {
                "peer": peer, "incoming": incoming, "reason": reason,
            })
        if frame is not None:
            self._send_frame(frame)
        if notify:
            self._notify_state(*notify)

    def force_disconnect(self, reason: str = "transport disconnected") -> None:
        """Verbindung ohne AX.25-Austausch fuer beendet erklaeren.

        Wird genutzt, wenn der Transport (Mercury/KISS/VARA) wegbricht und
        keine DISC/UA-Sequenz mehr moeglich ist.
        """
        notify = None
        with self._lock:
            if self.state == LinkState.DISCONNECTED:
                return
            peer = str(self.peer) if self.peer else ""
            incoming = self.incoming
            self.state = LinkState.DISCONNECTED
            self.local = self._default_local
            self.retry = self._default_retry
            self.peer = None
            self._unacked.clear()
            self._sendq.clear()
            self._poll_sent = 0.0
            self._timer_recovery = False
            self._reject_exception = False
            self.last_error = reason
            notify = (LinkState.DISCONNECTED, {
                "peer": peer, "incoming": incoming, "reason": reason,
            })
        if notify:
            self._notify_state(*notify)

    def set_sync_retry(self, retry: int = SYNC_LINK_RETRY) -> None:
        """Erhoeht die Wiederholungsgrenze fuer laufende Abgleiche (nie senken)."""
        with self._lock:
            if retry > self.retry:
                self.retry = retry

    # DISC-Aussendungen nach einem harten Trennen (inklusive der ersten).
    CLOSING_TRIES = 3

    def closing_answered(self, frame: Frame) -> bool:
        """UA/DM der Gegenstelle auf das DISC eines harten Trennens."""
        closing = getattr(self, "_closing", None)
        if (closing and frame.type in ("UA", "DM")
                and str(frame.src).upper() == closing["peer"].upper()):
            self._closing = None
            return True
        return False

    def _repeat_closing(self, now: float) -> None:
        closing = getattr(self, "_closing", None)
        if not closing or self.state != LinkState.DISCONNECTED:
            return
        if not self._t1_expired(now, closing["sent"]):
            return
        if closing["tries"] >= self.CLOSING_TRIES:
            self._closing = None
            return
        closing["tries"] += 1
        closing["sent"] = now
        self._send_frame(closing["frame"])

    def pending_frames(self) -> int:
        """Noch nicht gesendete bzw. unquittierte I-Frames (Flow-Control)."""
        with self._lock:
            return len(self._sendq) + len(self._unacked)

    def send_ui(self, target: str, info: bytes, pid: int = ax25.PID_NO_L3,
                src: str = "") -> bool:
        try:
            addr = ax25.parse_call(target)
            # src: feste Absenderadresse (Mesh-Routing); sonst die aktuelle lokale
            # Adresse des Links, die waehrend einer Mailbox-Sitzung abweichen kann
            local = ax25.parse_call(src) if src else self.local
        except ValueError:
            return False
        frame = ax25.ui(local, addr, info=info, pid=pid)
        self._send_frame(frame)
        return True

    # -- Frame-Verarbeitung ---------------------------------------------
    def handle_frame(self, frame: Frame) -> None:
        self.closing_answered(frame)
        if frame.dst.call != self.local.call:
            if getattr(self.channel, "baud", 0) > 0:
                self.channel.note_rx_airtime(len(getattr(frame, "info", b"") or b"") + 16)
            return
        if getattr(self.channel, "baud", 0) > 0:
            self.channel.note_rx_airtime(len(getattr(frame, "info", b"") or b"") + 16)
        if frame.type == "UI":
            self.on_ui(frame)
            return

        dropped: Optional[tuple[str, dict]] = None
        notify: Optional[tuple[str, dict]] = None
        deliver: Optional[bytes] = None
        with self._lock:
            reconnect = (
                frame.type == "SABM" and self.state == LinkState.CONNECTED
                and self._session_used and self.peer is not None
                and frame.src == self.peer
            )
            if reconnect:
                # Neuer Anruf derselben Station, waehrend die alte Verbindung
                # noch steht und benutzt war (Neustart, Modemausfall): Slot
                # bleibt unter derselben Sperre bis zur Neuannahme belegt.
                self._reconnecting = True
                dropped = self._drop_for_reconnect_locked()
            self._rx_reply = (frame.src, path_back(frame)) if frame.digis else None
            try:
                notify, deliver = self._process_locked(frame)
            finally:
                self._rx_reply = None
                self._reconnecting = False

        # Callbacks bewusst ausserhalb des Locks: die App darf senden,
        # trennen oder die UI aktualisieren, ohne den Link zu blockieren.
        if dropped:
            self._notify_state(*dropped)
        if notify:
            self._notify_state(*notify)
        if deliver is not None:
            try:
                self.on_data(deliver)
            except Exception:
                if self.log:
                    self.log.exception("error in link data callback")

    def _process_locked(self, frame: Frame) -> tuple[Optional[tuple[str, dict]], Optional[bytes]]:
        deliver: Optional[bytes] = None
        notify: Optional[tuple[str, dict]] = None
        self.rx_frames += 1
        self._last_rx = time.time()

        if self.state == LinkState.DISCONNECTED:
            if frame.type == "SABM" and self.accept_incoming:
                self._accept_locked(frame)
                notify = (LinkState.CONNECTED, {
                    "peer": str(self.peer), "incoming": True,
                    "reason": "incoming", "dst_ssid": frame.dst.ssid,
                })
            elif frame.type == "SABM":
                self._send_frame(ax25.dm(self.local, frame.src))
            elif frame.type == "DISC":
                # AX.25 2.2: DISC im Grundzustand mit DM (F=1) beantworten.
                self._send_frame(ax25.dm(self.local, frame.src, final=True))
            elif frame.type == "I":
                # Kein verbindungsorientierter Zustand: I-Frame mit DM
                # ablehnen (F wie das P-Bit des Empfangs), max. 1× je 2 s,
                # damit Mehr-Frame-Bursts kein DM-Stakkato ausloesen.
                self._send_dm_throttled_locked(frame.src, final=frame.poll)
            elif frame.type in ("RR", "RNR", "REJ") and frame.poll:
                self._send_frame(ax25.dm(self.local, frame.src, final=True))
            return notify, deliver

        if self.peer is None or frame.src != self.peer:
            # Fremde Station waehrend einer Verbindung: hoeflich ablehnen.
            if frame.type == "SABM":
                self._send_frame(ax25.dm(self.local, frame.src))
            elif frame.type == "DISC":
                self._send_frame(ax25.dm(self.local, frame.src, final=True))
            elif frame.type == "I":
                self._send_dm_throttled_locked(frame.src, final=frame.poll)
            elif frame.type in ("RR", "RNR", "REJ") and frame.poll:
                self._send_frame(ax25.dm(self.local, frame.src, final=True))
            return notify, deliver

        if frame.type == "SABM":
            # AX.25 2.2: im Abbau mit DM ablehnen; bei gleichzeitiger oder
            # wiederholter Verbindungseroeffnung Sequenzzaehler auf 0 setzen
            # und offene Server-Begruessungen erneut senden (Befund K9).
            if self.state == LinkState.DISCONNECTING:
                self._send_frame(ax25.dm(self.local, frame.src,
                                         final=frame.poll))
                return notify, deliver
            if self.state == LinkState.CONNECTING:
                self.state = LinkState.CONNECTED
                self._reset_window_locked()
                self.vs = self.va = self.vr = 0
                self._retries = 0
                self._poll_sent = 0.0
                self._timer_recovery = False
                self._reject_exception = False
                self._peer_busy = False
                self._ack_due = 0.0
                self._timer_start = 0.0
                self.last_data = time.time()
                self._send_frame(ax25.ua(self.local, frame.src,
                                         final=frame.poll))
                self._pump_locked()
                notify = (LinkState.CONNECTED, {
                    "peer": str(self.peer), "incoming": False,
                    "reason": "ok", "dst_ssid": frame.dst.ssid,
                })
                return notify, deliver
            if self._unacked:
                self._sendq = [e["data"] for e in self._unacked] + self._sendq
                self._unacked.clear()
            self.vs = self.va = self.vr = 0
            self._retries = 0
            self._poll_sent = 0.0
            self._timer_recovery = False
            self._reject_exception = False
            self._peer_busy = False
            self._ack_due = 0.0
            self._timer_start = 0.0
            self.last_data = time.time()
            self._send_frame(ax25.ua(self.local, frame.src, final=frame.poll))
            self._pump_locked()
            return notify, deliver

        if frame.type == "UA":
            if self.state == LinkState.CONNECTING:
                self.state = LinkState.CONNECTED
                self._reset_window_locked()
                self._retries = 0
                self._timer_recovery = False
                self._reject_exception = False
                self._timer_start = time.time()
                notify = (LinkState.CONNECTED, {
                    "peer": str(self.peer), "incoming": False,
                    "reason": "ok", "dst_ssid": frame.dst.ssid,
                })
            elif self.state == LinkState.DISCONNECTING:
                peer = str(self.peer)
                self.state = LinkState.DISCONNECTED
                self.local = self._default_local
                self.retry = self._default_retry
                self.peer = None
                self._unacked.clear()
                self._sendq.clear()
                self._timer_recovery = False
                self._reject_exception = False
                notify = (LinkState.DISCONNECTED, {
                    "peer": peer, "incoming": self.incoming,
                    "reason": "disconnected",
                })
            return notify, deliver

        if frame.type == "DM":
            peer = str(self.peer) if self.peer else ""
            if self.state == LinkState.CONNECTING:
                self.last_error = "peer refuses"
            else:
                self.last_error = "connection closed by peer"
            self.state = LinkState.DISCONNECTED
            self.local = self._default_local
            self.retry = self._default_retry
            self.peer = None
            self._unacked.clear()
            self._sendq.clear()
            self._poll_sent = 0.0
            self._timer_recovery = False
            self._reject_exception = False
            notify = (LinkState.DISCONNECTED, {
                "peer": peer, "incoming": self.incoming,
                "reason": self.last_error,
            })
            return notify, deliver

        if frame.type == "DISC":
            # DISC wird in jedem Verbindungszustand beantwortet (AX.25 2.2):
            # verbunden/awaiting release -> UA, im Aufbau -> DM.  Laufende
            # Wiederholungen (T1) werden abgebrochen, der Link ist danach
            # getrennt.  Das gilt auch mitten in der Timer-Recovery.
            peer = str(self.peer) if self.peer else str(frame.src)
            if self.state == LinkState.CONNECTING:
                self._send_frame(ax25.dm(self.local, frame.src, final=True))
            else:
                self._send_frame(ax25.ua(self.local, frame.src, final=True))
            self._retries = 0
            self._poll_sent = 0.0
            self._timer_recovery = False
            self._reject_exception = False
            self.state = LinkState.DISCONNECTED
            self.local = self._default_local
            self.retry = self._default_retry
            self.peer = None
            self._unacked.clear()
            self._sendq.clear()
            notify = (LinkState.DISCONNECTED, {
                "peer": peer, "incoming": self.incoming,
                "reason": "peer disconnected",
            })
            return notify, deliver

        if frame.type == "I":
            if self.state != LinkState.CONNECTED:
                # Im Aufbau (CONNECTING) oder Abbau (DISCONNECTING) kein DM
                # auf I-Frames senden: bei verpasstem UA wuerde sonst ein
                # DM-Stakkato die eigene Gegenseite sofort wieder trennen.
                return notify, deliver
            # P/F-Klassifikation ueber die C/R-Bits: ein Final (Response mit
            # F=1) beendet die Timer-Recovery (Go-back-N), ein Poll (Command
            # mit P=1) wird mit F=1 beantwortet.  v1 faellt auf die bisherige
            # Heuristik zurueck.
            kind = self._pf_kind(frame)
            was_recovery = self._timer_recovery
            if kind == "final":
                self._timer_recovery = False
            # AX.25 2.2 Timer-Recovery: bis zur F=1-Antwort nur quittieren,
            # keine neuen I-Frames und den Wiederholungszaehler nicht
            # zuruecksetzen - sonst endete die Recovery nie (Review 27.11.).
            in_recovery = was_recovery and kind != "final"
            if not in_recovery:
                self._retries = 0
                self._poll_sent = 0.0
            if kind == "final" and was_recovery:
                nr_ok = self._nr_valid(frame.nr)
                self._ack_up_to_locked(frame.nr, pump=False)
                if nr_ok and not self._peer_busy:
                    self._retransmit_locked()
                    self._pump_locked()
            elif in_recovery:
                self._ack_up_to_locked(frame.nr, pump=False)
            else:
                self._ack_up_to_locked(frame.nr)
            if self._peer_busy and self._unacked:
                # RNR haelt den Fluss an: T1 fuer die naechste Abfrage neu
                # starten, auch wenn N(R) unveraendert blieb.
                self._timer_start = time.time()
            answer_f = kind == "poll"
            if frame.ns == self.vr:
                # In der Reihe: die REJ-Ausnahme ist beendet.
                self._reject_exception = False
                deliver = frame.info
                self.last_data = time.time()
                self.rx_data += len(frame.info)
                self._session_used = True
                self.vr = (self.vr + 1) % 8
                if answer_f or self.t2 <= 0:
                    self._send_frame(ax25.rr(self.local, self.peer, self.vr,
                                             final=answer_f, command=False))
                else:
                    # T2 je Rahmen neu: ein RR nach dem letzten Rahmen der
                    # Aussendung bzw. die Quittung im naechsten I-Rahmen.
                    self._ack_due = time.time() + self._t2_effective()
            elif frame.ns == (self.vr - 1) % 8:
                # Duplikat (z. B. Go-back-N): nur quittieren, nie REJ.
                self._send_frame(ax25.rr(self.local, self.peer, self.vr,
                                         final=answer_f, command=False))
            elif not self._reject_exception:
                # Erster Frame ausser der Reihe: genau ein REJ.  Danach
                # keine weiteren REJ bis wieder ein Frame in der Reihe kommt.
                self._send_frame(ax25.rej(self.local, self.peer, self.vr,
                                          final=answer_f, command=False))
                self._reject_exception = True
            elif answer_f:
                # Weitere Frames ausser der Reihe: nur noch RR (F=1), falls
                # die Gegenstelle mit P fragt.
                self._send_frame(ax25.rr(self.local, self.peer, self.vr,
                                         final=True, command=False))
            return notify, deliver

        if frame.type in ("RR", "RNR", "REJ"):
            if self.state != LinkState.CONNECTED:
                return notify, deliver
            # RNR: Gegenstelle kann gerade nichts annehmen -> nichts Neues
            # senden, bis RR/REJ kommt (Abfrage per T1 im Timer).
            self._peer_busy = frame.type == "RNR"
            kind = self._pf_kind(frame)
            was_recovery = self._timer_recovery
            if kind == "final":
                self._timer_recovery = False
            # Timer-Recovery (s. o.): ohne F=1 nur quittieren, Zaehler bleibt.
            in_recovery = was_recovery and kind != "final"
            if not in_recovery:
                self._retries = 0
                self._poll_sent = 0.0
            # Go-back-N: nur bei gueltigem N(R) und nicht-besetzter Gegenstelle
            # (Befund H12).
            nr_ok = self._nr_valid(frame.nr)
            retransmit = (
                nr_ok
                and not self._peer_busy
                and ((kind == "final" and was_recovery) or (frame.type == "REJ"))
            )
            if retransmit:
                self._shrink_window_locked("REJ" if frame.type == "REJ" else "timer recovery")
                self._ack_up_to_locked(frame.nr, pump=False)
                self._retransmit_locked()
                if not in_recovery:
                    self._pump_locked()
            elif in_recovery:
                self._ack_up_to_locked(frame.nr, pump=False)
            else:
                self._ack_up_to_locked(frame.nr)
            if self._peer_busy and self._unacked:
                # RNR haelt den Fluss an: T1 fuer die naechste Abfrage neu
                # starten, auch wenn N(R) unveraendert blieb.
                self._timer_start = time.time()
            if kind == "poll":
                # Eine Befehlsabfrage (P=1) braucht eine Antwort (F=1); die
                # F-Antwort auf unsere eigene Abfrage wird nicht beantwortet.
                self._send_frame(ax25.rr(self.local, self.peer, self.vr,
                                         final=True, command=False))
            return notify, deliver

        return notify, deliver

    def _pf_kind(self, frame: Frame) -> str:
        """Klassifiziere das P/F-Bit eines empfangenen S/I-Frames.

        AX.25 2.2: ein Command mit P=1 ist eine Abfrage (``"poll"``, wir
        antworten mit F=1), eine Response mit F=1 ist die Endantwort auf
        unsere Abfrage (``"final"``, beendet die Timer-Recovery).  Bei
        ``"v1"`` (beide C-Bits gleich) bleibt die bisherige Heuristik:
        waehrend einer offenen Abfrage (Timer-Recovery oder Keepalive) wird
        ein P/F=1 als ``"final"`` gewertet, sonst als ``"poll"``.
        """
        if not frame.poll:
            return "none"
        if frame.cr == "command":
            return "poll"
        if frame.cr == "response":
            return "final"
        if self._timer_recovery or bool(self._poll_sent):
            return "final"
        return "poll"

    # -- interne Zustandshelfer -----------------------------------------
    def _send_dm_throttled_locked(self, target: Address, final: bool = False) -> None:
        now_dm = time.monotonic()
        if now_dm - getattr(self, "_last_dm_sent_at", 0.0) >= 2.0:
            self._last_dm_sent_at = now_dm
            self._send_frame(ax25.dm(self.local, target, final=final))

    def _drop_for_reconnect_locked(self) -> tuple[str, dict]:
        peer = str(self.peer)
        incoming = self.incoming
        self.state = LinkState.DISCONNECTED
        self.local = self._default_local
        self.retry = self._default_retry
        self.peer = None
        self._unacked.clear()
        self._sendq.clear()
        self._session_used = False
        self.last_error = "peer reconnected"
        return (LinkState.DISCONNECTED, {
            "peer": peer, "incoming": incoming, "reason": self.last_error,
        })

    def _accept_locked(self, frame: Frame) -> None:
        self.peer = Address(frame.src.call, frame.src.ssid)
        # Ueber Digipeater gerufen: Antworten gehen den Pfad rueckwaerts
        self.path = path_back(frame)
        # Als gerufene Station mit dem gerufenen SSID antworten
        # (z. B. DL2ABC-7 fuer den SMTP-Dienst).
        self.local = Address(frame.dst.call, frame.dst.ssid)
        self.incoming = True
        self.state = LinkState.CONNECTED
        self._reset_window_locked()
        self.vs = self.va = self.vr = 0
        self._sendq.clear()
        self._unacked.clear()
        self._session_used = False
        self._retries = 0
        self._poll_sent = 0.0
        self._timer_recovery = False
        self._reject_exception = False
        self._reconnecting = False
        self._closing = None
        self._ack_due = 0.0
        self._peer_busy = False
        self._last_rx = time.time()
        self.last_data = time.time()
        self._send_frame(ax25.ua(self.local, frame.src))

    def _pump_locked(self) -> None:
        if self.state != LinkState.CONNECTED or self.peer is None:
            return
        if self._peer_busy:
            return
        was_empty = not self._unacked
        sent = False
        burst_payloads: list[bytes] = []
        while self._sendq and (len(self._unacked) + len(burst_payloads)) < self.maxframe:
            mono_now = time.monotonic()
            if self._ukw_lease_until and mono_now >= self._ukw_lease_until:
                self._ukw_pace_ms = 0
                self._ukw_lease_until = 0.0
                self._ukw_next_data = 0.0
            if self._ukw_pace_ms and mono_now < self._ukw_next_data:
                break
            data = self._sendq.pop(0)
            fair = getattr(self.channel, "fair_scheduler", None)
            if fair is not None and not fair.allow(self, len(data) + 18):
                self._sendq.insert(0, data)
                break
            burst_payloads.append(data)
            if self._ukw_pace_ms:
                frame_air = (((len(data) + 44) * 8 / self.baud * 1.15)
                             if self.baud > 0 else 0.0)
                self._ukw_next_data = (time.monotonic() + frame_air
                                       + self._ukw_pace_ms / 1000.0)
        # Auf geteiltem UKW-Kanal beendet P=1 Mehr-Frame-Bursts: Gegenstelle
        # quittiert sofort mit RR(F=1), ohne T2 (1,5 s) abzuwarten.
        poll_last = (getattr(self.channel, "connected_links", 1) > 1
                     and len(burst_payloads) >= 2)
        for idx, data in enumerate(burst_payloads):
            ns = self.vs
            is_last = idx == len(burst_payloads) - 1
            self._send_frame(ax25.iframe(
                self.local, self.peer, ns, self.vr, data,
                pid=ax25.PID_NO_L3, poll=(poll_last and is_last),
            ))
            self._unacked.append({"ns": ns, "data": data, "sent": time.time()})
            self.vs = (self.vs + 1) % 8
            self.tx_data += len(data)
            sent = True
        fair = getattr(self.channel, "fair_scheduler", None)
        if fair is not None:
            fair.set_pending(self, bool(self._sendq))
        # AX.25 2.2: T1 nur starten, wenn zuvor kein Rahmen offen war (oder
        # noch kein T1 lief).  Sonst verhungern offene Rahmen bei haeufigen
        # RR-Abfragen oder weiteren Sendungen (Befund V1/H11).
        if sent and (was_empty or self._timer_start <= 0.0):
            self._timer_start = time.time()

    def _t2_effective(self) -> float:
        """T2, mindestens die Sendezeit eines vollen Rahmens.

        Die Gegenstelle buendelt mehrere I-Rahmen in einer Aussendung; der
        naechste Rahmen kommt erst nach seiner eigenen Sendezeit.  War T2
        kuerzer (live 28.11., 2400 Bd: 0,5 s gegen 0,84 s je Rahmen), lief
        T2 schon zwischen den Rahmen ab: die ersten RR gingen gesammelt
        hinaus, das RR fuer den letzten Rahmen als zweite kurze Aussendung -
        genau dann, wenn die Gegenstelle schon die naechsten Daten sendete
        (Kollision).  Mit ``baud = 0`` (unbekannt) gilt T2 wie eingestellt.

        Direwolf sendet immer mit FX.25: Ein voller Rahmen belegt dann einen
        Block von 255 Byte plus 8 Byte Kennung.  Ohne diesen Zuschlag lief T2
        wieder knapp zu frueh ab (10.12.2026: ein RR je Rahmen).
        """
        baud = getattr(self.channel, "baud", 0) or 0
        if baud <= 0:
            return self.t2
        # Reserve fuer Schwankungen: bei 2400 Bd zusammen 1,25 s
        airtime = max(self.paclen + 20, FX25_FRAME) * 8 / baud * 1.43
        return max(self.t2, airtime)

    def _nr_valid(self, nr: int) -> bool:
        """N(R) liegt im Fenster V(A) .. V(S) (AX.25 2.2, Modulo 8)."""
        return (nr - self.va) % 8 <= (self.vs - self.va) % 8

    def _reset_window_locked(self) -> None:
        self.maxframe = self._max_maxframe
        self._clean_acks = 0

    def _shrink_window_locked(self, reason: str = "") -> None:
        self._clean_acks = 0
        floor = 2 if self._max_maxframe >= 2 else 1
        if self.maxframe > floor:
            old = self.maxframe
            self.maxframe = max(floor, self.maxframe // 2)
            if self.log:
                self.log.info("AX.25 %s: maxframe %d -> %d (%s)",
                              self.peer, old, self.maxframe, reason)

    def _grow_window_locked(self, count: int) -> None:
        if self.maxframe >= self._max_maxframe or count <= 0:
            return
        self._clean_acks += count
        need = max(4, self.maxframe * 2)
        if self._clean_acks >= need:
            old = self.maxframe
            self.maxframe = min(self._max_maxframe, self.maxframe + 1)
            self._clean_acks = 0
            if self.log:
                self.log.info("AX.25 %s: maxframe %d -> %d (clean acks)",
                              self.peer, old, self.maxframe)

    def _ack_up_to_locked(self, nr: int, pump: bool = True) -> None:
        if not self._nr_valid(nr):
            # Ungueltige Quittung: nicht alles als bestaetigt werten (sonst
            # gingen offene Rahmen stillschweigend verloren); die eigenen
            # Wiederholungen (T1) laufen weiter.
            if self.log:
                self.log.warning("AX.25 %s: invalid N(R)=%d (V(A)=%d, V(S)=%d) "
                                 "ignored", self.peer, nr, self.va, self.vs)
            if pump:
                self._pump_locked()
            return
        acked = 0
        while self.va != nr:
            idx = next((i for i, e in enumerate(self._unacked) if e["ns"] == self.va), None)
            if idx is None:
                # N(R) zeigt auf etwas, das wir nicht (mehr) haben.
                self.va = nr
                break
            self._unacked.pop(idx)
            self.last_data = time.time()
            self.va = (self.va + 1) % 8
            acked += 1
            self._session_used = True
        # T1 nur neu starten, wenn mindestens ein Rahmen neu quittiert wurde.
        if acked and self._unacked:
            self._timer_start = time.time()
        fair = getattr(self.channel, "fair_scheduler", None)
        if fair is not None and acked:
            fair.note_ack(self, acked)
        if acked and pump and not self._timer_recovery:
            self._grow_window_locked(acked)
        if pump:
            self._pump_locked()

    def _retransmit_locked(self) -> None:
        """Go-back-N: alle offenen I-Frames einmal erneut senden."""
        if not self.peer or self.state != LinkState.CONNECTED or self._peer_busy:
            return
        for entry in self._unacked:
            self._send_frame(ax25.iframe(
                self.local, self.peer, entry["ns"], self.vr, entry["data"],
                pid=ax25.PID_NO_L3,
            ))
            entry["sent"] = time.time()
        fair = getattr(self.channel, "fair_scheduler", None)
        if fair is not None and self._unacked:
            fair.note_retry(self, len(self._unacked))
        if self._unacked:
            self._timer_start = time.time()

    def _note_airtime(self, nbytes: int) -> None:
        """Sendezeit eines Frames auf den belegten Kanal aufaddieren.

        ``baud = 0`` bedeutet unbekannte Bitrate; dann bleibt die Schaetzung
        aus und T1 verhaelt sich wie bisher.  Sonst gilt
        ``(len + 10) * 8 / baud * 1,1`` (10 Byte Rahmen-/Modem-Overhead,
        10 % Reserve fuer Bitstuffing).  Ist der Kanal frei, beginnt die
        Rechnung erst nach ``tx_overhead`` (TXDELAY + Modemlatenz).  Der
        Kanalzustand wird mit allen Links eines Ports geteilt.
        """
        self.channel.note_airtime(nbytes)

    def _t1_expired(self, now: float, start: Optional[float] = None) -> bool:
        """T1 erst ab dem Ende der eigenen Aussendung zaehlen.

        Die Sendezeit verschiebt den Beginn aber nur begrenzt (ein T1 bzw. die
        Dauer der eigenen offenen Rahmen): sonst schiebt jede RR-Antwort auf
        eine haeufig fragende Gegenstelle T1 weiter hinaus und der verlorene
        Rahmen wird nie wiederholt (live 29./30.11., Mail #265 und #276).
        """
        base = self._timer_start if start is None else start
        t1 = self.t1_effective
        limit = t1
        if self.baud > 0:
            window = sum((len(e["data"]) + 26) * 8 / self.baud * 1.1
                         for e in self._unacked)
            limit = max(limit, self.tx_overhead + 1.5 * window)
        return now - max(base, min(self.channel.busy_until(), base + limit)) >= t1

    @property
    def t1_effective(self) -> float:
        """T1 ueber Digipeater oder bei geteiltem Funkkanal entsprechend laenger.

        Auf gemeinsam genutztem Halbduplex-UKW-Kanal verlängert sich eine
        Antwortrunde bei mehreren gleichzeitig aktiven Verbindungen.
        """
        base = self.t1 * (1 + 2 * len(self.path))
        shared = max(1, int(getattr(self.channel, "connected_links", 1) or 1))
        if self.baud > 0 and shared > 1 and not self.path:
            return min(base * 2.5, base + (shared - 1) * 3.5)
        return base

    def _send_frame(self, frame: Frame) -> None:
        if self.transport is None:
            return                  # HAMNET-Client ohne Schluessel: nichts senden
        if not frame.digis:
            if self.path and self.peer is not None and frame.dst == self.peer:
                frame.digis = [Address(d.call, d.ssid) for d in self.path]
            else:
                # Antwort auf den gerade bearbeiteten Rahmen (z. B. DM an
                # einen Anrufer ueber Digipeater): Pfad rueckwaerts
                rx = self._rx_reply
                if rx is not None and rx[0] == frame.dst and rx[1]:
                    frame.digis = [Address(d.call, d.ssid) for d in rx[1]]
        if getattr(frame, "type", "") in ("I", "RR", "RNR", "REJ"):
            # Jeder I-/S-Rahmen traegt N(R): die verzoegerte Quittung ist erledigt.
            self._ack_due = 0.0
        try:
            raw = frame.to_bytes()
            self.transport.send_ax25(raw)
            self.tx_frames += 1
            self._last_tx = time.time()
            self._note_airtime(len(raw))
            try:
                self.on_tx(frame)
            except Exception:
                pass
        except Exception as exc:
            if self.log:
                self.log.warning("AX.25 send error: %s", exc)

    def _notify_state(self, state: str, info: dict) -> None:
        try:
            self.on_state(state, info)
        except Exception:
            if self.log:
                self.log.exception("error in link state callback")

    # -- Timer ----------------------------------------------------------
    def _run_timer(self) -> None:
        while not self._stop.wait(0.1):
            notify: Optional[tuple[str, dict]] = None
            with self._lock:
                now = time.time()
                self._repeat_closing(now)
                if self.state == LinkState.CONNECTING:
                    if self._t1_expired(now):
                        self._retries += 1
                        limit = getattr(self, "_connect_retry", None)
                        if self._retries > (self.retry if limit is None else limit):
                            peer = str(self.peer) if self.peer else ""
                            self.state = LinkState.DISCONNECTED
                            self.local = self._default_local
                            self.retry = self._default_retry
                            self.peer = None
                            self._timer_recovery = False
                            self._reject_exception = False
                            self.last_error = "no answer (T1)"
                            notify = (LinkState.DISCONNECTED, {
                                "peer": peer, "incoming": False,
                                "reason": self.last_error,
                            })
                        else:
                            if self.peer:
                                self._send_frame(ax25.sabm(self.local, self.peer, poll=True))
                            self._timer_start = now
                elif self.state == LinkState.DISCONNECTING:
                    if self._t1_expired(now):
                        self._retries += 1
                        if self._retries > self.retry:
                            peer = str(self.peer) if self.peer else ""
                            self.state = LinkState.DISCONNECTED
                            self.local = self._default_local
                            self.retry = self._default_retry
                            self.peer = None
                            self._unacked.clear()
                            self._sendq.clear()
                            self._poll_sent = 0.0
                            self._ack_due = 0.0
                            self._peer_busy = False
                            self._timer_recovery = False
                            self._reject_exception = False
                            notify = (LinkState.DISCONNECTED, {
                                "peer": peer, "incoming": self.incoming,
                                "reason": "disconnected (no UA)",
                            })
                        else:
                            if self.peer:
                                self._send_frame(ax25.disc(self.local, self.peer, poll=True))
                            self._timer_start = now
                elif self.state == LinkState.CONNECTED:
                    ack_due_now = bool(self._ack_due and now >= self._ack_due and self.peer)
                    cap_due = False
                    pending = 0
                    mono_now = 0.0
                    if self.peer and getattr(self, "_ukw_client_enabled", False):
                        mono_now = time.monotonic()
                        queued = len(self._sendq)
                        pending = min(999, queued + len(self._unacked))
                        last_pending = getattr(self, "_ukw_last_cap_pending", 0)
                        last_sent = getattr(self, "_ukw_last_cap_sent_at", 0.0)
                        negotiated = getattr(self, "_ukw_negotiated", False)
                        if negotiated:
                            state_flipped = ((last_pending == 0 and queued > 0)
                                             or (last_pending > 0 and pending == 0))
                            refresh_at = getattr(self, "_ukw_refresh_at", 0.0)
                            cap_due = (
                                mono_now >= refresh_at
                                or (ack_due_now and mono_now >= refresh_at - 8.0)
                                or (state_flipped and mono_now - last_sent >= 10.0
                                    and (self._ack_due <= 0.0 or ack_due_now))
                            )
                        elif (getattr(self, "_ukw_init_retries", 0) < 2
                              and mono_now - last_sent >= 10.0):
                            self._ukw_init_retries = getattr(self, "_ukw_init_retries", 0) + 1
                            cap_due = True
                    if ack_due_now or (cap_due and self._ack_due > 0.0 and self.peer):
                        self._send_frame(ax25.rr(self.local, self.peer, self.vr,
                                                 final=False, command=False))
                    if cap_due:
                        try:
                            from .ukw import build_capability
                            self._ukw_cap_seq = getattr(self, "_ukw_cap_seq", 0) + 1
                            self._ukw_nonce_started = mono_now
                            self._ukw_refresh_at = mono_now + (20.0 if pending > 0 else 30.0)
                            self._ukw_last_cap_sent_at = mono_now
                            self._ukw_last_cap_pending = pending
                            self._send_frame(ax25.ui(
                                self.local, self.peer,
                                build_capability(self._ukw_nonce, self._ukw_cap_seq,
                                                 pending).encode("ascii")))
                        except (ValueError, RuntimeError):
                            if self.log:
                                self.log.exception("UKW capability update failed")
                    if self._peer_busy and self._t1_expired(now) and self.peer:
                        if self._poll_sent:
                            self._retries += 1
                            self._poll_sent = 0.0
                        if self._retries > self.retry:
                            peer = str(self.peer) if self.peer else ""
                            if self.peer:
                                self._send_frame(ax25.disc(self.local, self.peer, poll=True))
                            self.state = LinkState.DISCONNECTED
                            self.local = self._default_local
                            self.retry = self._default_retry
                            self.peer = None
                            self.last_error = ("timeout (no ack)" if self._unacked
                                               else "timeout (keepalive)")
                            self._unacked.clear()
                            self._sendq.clear()
                            self._timer_recovery = False
                            self._reject_exception = False
                            notify = (LinkState.DISCONNECTED, {
                                "peer": peer, "incoming": self.incoming,
                                "reason": self.last_error,
                            })
                        else:
                            # RNR: per Abfrage pruefen, ob die Gegenstelle wieder
                            # annimmt (Antwort RR beendet den Zustand), ohne das
                            # Fenster als T1-Verlust zu verkleinern.
                            self._send_frame(ax25.rr(self.local, self.peer, self.vr,
                                                     final=True, command=True))
                            self._poll_sent = now
                            self._timer_start = now
                    elif self._unacked and self._t1_expired(now):
                        self._retries += 1
                        if self._retries > self.retry:
                            peer = str(self.peer) if self.peer else ""
                            # AX.25 2.2: vor dem lokalen Trennen einmal DISC
                            # (P=1) senden, nicht auf UA warten.
                            if self.peer:
                                self._send_frame(ax25.disc(self.local, self.peer, poll=True))
                            self.state = LinkState.DISCONNECTED
                            self.local = self._default_local
                            self.retry = self._default_retry
                            self.peer = None
                            self._unacked.clear()
                            self._sendq.clear()
                            self._timer_recovery = False
                            self._reject_exception = False
                            self.last_error = "timeout (no ack)"
                            notify = (LinkState.DISCONNECTED, {
                                "peer": peer, "incoming": self.incoming,
                                "reason": self.last_error,
                            })
                        else:
                            self._shrink_window_locked("T1 timeout")
                            # Timer Recovery statt Komplett-Wiederholung: nur
                            # eine Abfrage (RR P=1) senden und den Zustand
                            # merken.  RR statt des aeltesten I-Frames, weil
                            # RR kuerzer ist, keine Nutzdaten doppelt auf die
                            # Luft bringt und die gleiche N(R)-Quittung
                            # erzwingt; die offenen I-Frames folgen erst nach
                            # der F=1-Antwort (Go-back-N).
                            self._timer_recovery = True
                            if self.peer:
                                self._send_frame(ax25.rr(self.local, self.peer,
                                                         self.vr, final=True,
                                                         command=True))
                            self._timer_start = now
                    elif not self._unacked:
                        self._timer_recovery = False
                        if (self._poll_sent
                                and self._t1_expired(now)):
                            self._retries += 1
                            self._poll_sent = 0.0
                            if self._retries > self.retry:
                                peer = str(self.peer) if self.peer else ""
                                # Auch beim Keepalive-Timeout: erst DISC,
                                # dann lokal trennen.
                                if self.peer:
                                    self._send_frame(ax25.disc(
                                        self.local, self.peer, poll=True))
                                self.state = LinkState.DISCONNECTED
                                self.local = self._default_local
                                self.retry = self._default_retry
                                self.peer = None
                                self._unacked.clear()
                                self._sendq.clear()
                                self._reject_exception = False
                                self.last_error = "timeout (keepalive)"
                                notify = (LinkState.DISCONNECTED, {
                                    "peer": peer, "incoming": self.incoming,
                                    "reason": self.last_error,
                                })
                            elif self.peer:
                                # AX.25 2.2: nach T3 Timer-Recovery - die
                                # Abfrage nach jedem T1 wiederholen (bis
                                # N2), nicht erst nach weiteren T3.  Sonst
                                # dauerte es bei retry 20 rund 12 min, bis
                                # eine tote Verbindung ihren Slot frei gab
                                # (live 26.11.).
                                self._send_frame(ax25.rr(self.local, self.peer,
                                                         self.vr, final=True,
                                                         command=True))
                                self._poll_sent = now
                                self._timer_start = now
                        elif (self.t3 > 0 and not self._poll_sent
                              and now - self._last_tx >= self.t3):
                            if self.peer:
                                self._send_frame(ax25.rr(self.local, self.peer,
                                                         self.vr, final=True,
                                                         command=True))
                            self._poll_sent = now
                            self._timer_start = now
                    if self._sendq and self.state == LinkState.CONNECTED:
                        self._pump_locked()
            if notify:
                self._notify_state(*notify)
