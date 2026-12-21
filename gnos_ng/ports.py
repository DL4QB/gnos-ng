"""Funk-Ports: ein Modem, ein Transport und ein Link pro Port.

Phase 3 des AX.25-Fork: mehrere Ports laufen parallel.  Jeder Port traegt
seinen eigenen Verbindungszustand (``Session``) und seine eigenen
Rueckrufe.  Die Rueckrufe setzen vor dem Aufruf den thread-lokalen
Port-Kontext von ``GnosApp``; dadurch bleiben alle bisherigen Felder
(``link``, ``chat``, ``smtp_client``, ...) als Properties auf dem Port des
aktuellen Kontexts erhalten, und bestehender Code sowie Tests mit nur einem
Port laufen unveraendert.

``functools.partial`` bleibt die aeussere Form der Rueckrufe (Tests pruefen
das), der Port steckt als Schluesselwort darin.
"""

from __future__ import annotations

import ctypes
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from . import rigmode
from .ax25 import SMTP_SSID
from .cat import CatError, RigctldClient, choose_modem, parse_rig
from .kiss import CMD_PERSIST, CMD_SLOTTIME, CMD_TXDELAY

if TYPE_CHECKING:  # pragma: no cover - nur fuer Typpruefungen
    from .app import GnosApp


# Faehigkeiten eines Modems statt Modem-Abfragen in app.py:
#   arq       verbindungsorientierte Sitzung (Chat, Mail, BBS, Dateien)
#   binary    binaere Dateiuebertragung (GNOS/1 FBIN), wenn die Gegenstelle
#             sie im HELLO meldet
#   broadcast eigener Broadcast-KISS-Kanal (Mercury-Bake/Rundruf)
#   ui        AX.25-UI-Frames direkt im Datenpfad (Bake ueber Ax25Link.send_ui)
#   vara      VARA-/Mercury-Protokoll (PENDING/BUSY/PTT/BUFFER-Meldungen,
#             gemultiplextes SMTP, Fensterabbau wie bisher)
CAPS_MERCURY = frozenset({"arq", "binary", "broadcast", "vara"})
CAPS_AX25 = frozenset({"arq", "binary", "ui"})

# Standard-KISS-Port von Direwolf (``KISSPORT`` in direwolf.conf).
DIREWOLF_KISS_PORT = 8001

# Betriebsarten, die zu einer laufenden Verbindung gehoeren (pro Port-Session).
CONNECTION_MODES = frozenset({"chat", "convers", "smtp-client", "smtp-server"})


class Session:
    """Verbindungszustand eines Ports.

    Alles, was zu genau einer laufenden Verbindung gehoert (Modus, Chat-
    Puffer, Convers, SMTP, Ping, Dateitransfer, Meldungszustand), liegt hier
    und nicht mehr global in ``GnosApp``.  ``GnosApp`` erreicht die Felder
    ueber Properties auf dem Port des aktuellen Kontexts.
    """

    def __init__(self) -> None:
        # Betriebsart der Verbindung (command/compose/bbs bleiben global).
        self.mode = "command"
        self.peer_caps: set[str] = set()
        self.hello_sent = False
        self.peer_hello_event = threading.Event()
        self.chat = None                  # ChatProtocol (app.py), lazy
        # Convers
        self.convers = None
        self.pending_invite = None
        self.convers_confirm_id: Optional[str] = None
        self.bridge_channel: Optional[str] = None
        # Cross-Convers (Phase 3, Runde 4): verworfene Weiterleitungen fuer
        # diesen langsamen Port, bis der Rueckstau wieder unter die Haelfte
        # von ``[convers] max_backlog`` faellt.
        self.convers_dropped = 0
        # SMTP
        self.smtp_client = None
        self.smtp_server = None
        self.smtp_call = ""
        self.smtp_messages: list = []
        self.smtp_index = 0
        self.smtp_timer = None
        self.mercury_smtp_pending = None
        self.mercury_mail_result = None
        self.mercury_mail_id = ""
        self.mercury_mail_event = threading.Event()
        self.mail_resume_replies = queue.Queue()
        # Ping
        self.ping_event = threading.Event()
        self.ping_nonce = ""
        self.ping_ms: Optional[float] = None
        self.ping_running = False
        self._ping_thread = None
        # ``:d`` hat einen Ping-/Probeanruf dieser Sitzung abgebrochen
        self.call_aborted = False
        # Mailbox-Sitzung dieser Verbindung (mailbox_box.conn), sonst None
        self.box = None
        # Eine Mailbox (Gegenstelle) wartet auf einen lokalen Dateipfad
        self.upload_req = 0
        # Dateitransfer
        self.file_sender = None
        self.file_receiver = None         # FileReceiver, lazy
        self.file_acks: dict = {}
        self.file_lock = threading.Lock()
        self.file_cancel = threading.Event()
        self.file_progress = ""
        self._file_progress_ts = 0.0
        # Transport-/Mail-Zustand der Verbindung
        self._kiss_state = None
        self._mail_parts: dict = {}
        self._mail_on_link = False
        self._send_waiting = False


def _link_active(link) -> bool:
    """True, wenn ``link`` verbunden ist oder sich im Auf-/Abbau befindet.

    ``Ax25Link`` hat ``state``; Mercury-Links und Test-Doubles werden ueber
    ``connected``/``peer_call`` beurteilt.
    """
    if link is None:
        return False
    if getattr(link, "_reconnecting", False):
        return True
    state = getattr(link, "state", None)
    if state is not None:
        from .link import LinkState
        return state != LinkState.DISCONNECTED
    return bool(getattr(link, "connected", False)
                or getattr(link, "peer_call", ""))


class SlotEndpoint:
    """Eine Verbindung (Slot) als eigener Teilnehmer, z. B. im Convers.

    Verhaelt sich fuer den Convers-Code wie ein Port: ``link``, ``session``
    und ``backlog_bytes()`` gehoeren zum Slot, alles andere (``name``,
    ``caps``, ``cfg`` ...) liefert der Port.  ``key`` unterscheidet mehrere
    Verbindungen desselben Ports (``vhf``, ``vhf#2``, ``vhf#3``).  Je Slot
    gibt es genau ein Objekt, ``is``-Vergleiche bleiben also gueltig.
    """

    def __init__(self, port: "RadioPort", slot: "LinkSlot") -> None:
        self.__dict__["port"] = port
        self.__dict__["slot"] = slot

    @property
    def key(self) -> str:
        index = self.slot.index
        return self.port.name if index == 0 else f"{self.port.name}#{index + 1}"

    @property
    def link(self):
        return self.slot.link

    @link.setter
    def link(self, value) -> None:
        self.slot.link = value

    @property
    def session(self):
        return self.slot.session

    @session.setter
    def session(self, value) -> None:
        self.slot.session = value

    def backlog_bytes(self) -> int:
        port = self.port
        if len(port.__dict__.get("slots") or []) <= 1:
            return port.backlog_bytes()
        link = self.slot.link
        if link is None:
            return 0
        try:
            return int(port._ax25_backlog(link) or 0)
        except Exception:
            return 0

    def __getattr__(self, name):
        return getattr(self.__dict__["port"], name)

    def __setattr__(self, name, value) -> None:
        if name in ("link", "session"):
            object.__setattr__(self, name, value)
        else:
            setattr(self.__dict__["port"], name, value)

    def __repr__(self) -> str:
        return f"<SlotEndpoint {self.key}>"


def _dm_back(frame):
    """DM an den Absender, ueber Digipeater den Pfad rueckwaerts."""
    from . import ax25
    from .link import path_back
    out = ax25.dm(frame.dst, frame.src, final=frame.poll)
    out.digis = path_back(frame)
    return out


class LinkSlot:
    """Eine Verbindung eines AX.25-Ports (Link + Session + Flags).

    Jeder Slot traegt seinen eigenen ``Ax25Link``, seine eigene ``Session``
    und die bisher portweiten Verbindungsflags (``busy``, ``purpose``,
    ``connected_event``, ``disconnected_event``).  Mercury-Ports haben genau
    einen Slot (Slot 0); AX.25-Ports bis zu ``max_links``.
    """

    def __init__(self, port: "RadioPort", index: int) -> None:
        self.port = port
        self.index = index
        self.link = None                 # MercuryLink | Ax25Link
        self.session = Session()
        self.busy = False
        self.purpose = "chat"
        self.connected_event = threading.Event()
        self.disconnected_event = threading.Event()
        self.disconnected_event.set()
        # Vorgemerkt (Uhrzeit, bis zu der der Platz frei gehalten wird): ein
        # Anruf (Mail, Chat) hat ihn gewaehlt, aber noch nicht gestartet.
        # Andere (eingehender SABM, zweite Zustellung) nehmen ihn solange nicht.
        self.reserved_until = 0.0
        self.endpoint = SlotEndpoint(port, self)


@dataclass
class PortConfig:
    """Konfiguration eines Funk-Ports (aus ``[port:<name>]`` bzw. Alt-INIs).

    Die Standardwerte entsprechen ``gnos_ng.config.PORT_DEFAULTS``;
    ``tests/test_ports.py`` haelt beide zusammen.  ``kiss_port = 0`` bedeutet
    bei ``modem = direwolf`` den Direwolf-Standard 8001.
    """

    name: str = "hf"
    modem: str = "mercury"
    host: str = "127.0.0.1"
    port: int = 8100
    broadcast_port: int = 0
    kiss_port: int = 0
    autostart: bool = False
    command: str = ""
    rig: str = ""
    civ: str = ""
    cat_set_mode: bool = True
    # CAT-Automatik (``modem = auto``).  Die Zeiten sind in Sekunden; in
    # Tests sind auch Bruchteile erlaubt (float wird beim Lesen akzeptiert).
    cat_poll: int = 5
    cat_settle: int = 10
    # Startbefehle der beiden Modems fuer ``modem = auto``.  Bei ``auto``
    # gilt ``command`` nicht; klassische Ports nutzen weiter ``command``.
    mercury_command: str = ""
    direwolf_command: str = ""
    paclen: int = 200
    maxframe: int = 4
    retry: int = 8
    t1_ms: int = 4000
    t3_ms: int = 180000
    # T2 Antwortverzoegerung (ms): Quittung im Antwort-I-Rahmen statt eines
    # eigenen RR davor (weniger kurze Einzelaussendungen); 0 = sofort.
    t2_ms: int = 1500
    baud: int = 0
    tx_overhead_ms: int = 0
    # DCD: vor eigenem Anruf/eigener Bake so lange auf freien Kanal warten
    # (0 = nicht warten).  Bruchteile sind in Tests erlaubt.
    dcd_max_wait: int = 30
    # Optionale KISS-Parameter fuer Direwolf; leer = nichts senden und die
    # Konfiguration von Direwolf (direwolf.conf) gilt.
    kiss_txdelay: str = ""
    kiss_persist: str = ""
    kiss_slottime: str = ""
    accept_incoming: bool = True
    # Mehrere gleichzeitige AX.25-Verbindungen je Port (Mercury: immer 1).
    max_links: int = 3
    beacon_enabled: bool = False
    beacon_interval: int = 900
    beacon_text: str = ""
    # HAMNET-Server: erlaubte Grundrufzeichen (Komma-getrennt)
    allow: str = ""
    # HAMNET-Server: Schluessel je Rufzeichen; Client: eigener Schluessel
    secrets: str = ""
    secret: str = ""


def caps_for_modem(modem: str) -> set[str]:
    """Faehigkeiten eines Modems (``app.py`` fragt danach statt ``link_mode``)."""
    modem = (modem or "").strip().lower()
    if modem == "mercury":
        return set(CAPS_MERCURY)
    if modem in ("none", "auto"):
        # Vor der ersten CAT-Abfrage ist noch kein Modem wirksam.
        return set()
    # ax25/direwolf/kiss: AX.25 mit UI-Frames.
    return set(CAPS_AX25)


def _pdeathsig() -> None:
    """Linux: Kind bekommt SIGTERM, wenn gnos stirbt (auch SIGKILL)."""
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, 15)       # PR_SET_PDEATHSIG, SIGTERM
    except Exception:
        pass


class _ModemLauncher:
    """Ein dauerhafter Thread zum Starten von Modem-Kindprozessen unter Linux.

    Unter Linux bindet ``PR_SET_PDEATHSIG`` an den startenden Thread, nicht an
    den Prozess.  Endete ein kurzlebiger Thread (z. B. ``cat-<name>`` beim
    Beenden eines ``modem = auto``-Ports oder ein Watchdog-Thread), bekam das
    Modem sofort SIGTERM noch vor DISC und SIGINT (PTT-Haenger, Befund K7).
    Ueber diesen einen Daemon-Thread ueberleben Modems jedes Thread-Ende,
    sterben aber bei einem Absturz oder SIGKILL weiter mit gnos.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: "queue.Queue[tuple]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="modem-launcher", daemon=True
                )
                self._thread.start()

    def _run(self) -> None:
        while True:
            fn, done, box = self._queue.get()
            try:
                box["res"] = fn()
            except BaseException as exc:
                box["exc"] = exc
            finally:
                done.set()

    def call(self, fn):
        if not sys.platform.startswith("linux"):
            return fn()
        if threading.current_thread() is self._thread:
            return fn()
        self._ensure_thread()
        done = threading.Event()
        box: dict = {}
        self._queue.put((fn, done, box))
        done.wait()
        if "exc" in box:
            raise box["exc"]
        return box.get("res")


_MODEM_LAUNCHER = _ModemLauncher()


def run_in_modem_launcher(fn):
    """Fuehrt ``fn`` im dauerhaften Modem-Starter-Thread aus (Linux)."""
    return _MODEM_LAUNCHER.call(fn)


# Windows: Kindprozess stirbt mit gnos, auch bei einem Absturz/SIGKILL.
# Windows kennt kein PR_SET_PDEATHSIG; stattdessen kommt das Modem in ein
# Job-Objekt mit JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.  Das Handle bleibt am
# Port offen: schliesst es (Prozessende, auch Absturz), beendet Windows die
# zugeordneten Prozesse.
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _JobBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JobExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInformation),
        ("IoInfo", _JobIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def assign_job_kill_on_close(proc, platform=None,
                             ctypes_module=None) -> Optional[int]:
    """Windows: ``proc`` einem Job mit ``KILL_ON_JOB_CLOSE`` zuordnen.

    Rueckgabe ist das Job-Handle (muss offen bleiben) oder ``None``.  Unter
    Nicht-Windows wird nichts aufgerufen.  Fehler (fehlende Rechte, Prozess
    schon in einem Job, ...) werden nur gemeldet, nie geworfen; der
    Modemstart laeuft in jedem Fall weiter.
    """
    platform = sys.platform if platform is None else platform
    if not str(platform).startswith("win"):
        return None
    ct = ctypes_module or ctypes
    windll = getattr(ct, "WinDLL", None)
    if windll is None:
        return None
    job = None
    kernel32 = None
    try:
        kernel32 = windll("kernel32", use_last_error=True)
        create = kernel32.CreateJobObjectW
        create.restype = ctypes.c_void_p
        create.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        job = create(None, None)
        if not job:
            return None
        info = _JobExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        set_info = kernel32.SetInformationJobObject
        set_info.restype = ctypes.c_int
        set_info.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                             ctypes.c_ulong]
        if not set_info(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                        ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        handle = int(getattr(proc, "_handle", 0) or 0)
        if not handle:
            kernel32.CloseHandle(job)
            return None
        assign = kernel32.AssignProcessToJobObject
        assign.restype = ctypes.c_int
        assign.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        if not assign(job, ctypes.c_void_p(handle)):
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        if job and kernel32 is not None:
            try:
                kernel32.CloseHandle(job)
            except Exception:
                pass
        return None


class RadioPort:
    """Ein Funk-Port: Modem, Transport, Link und Belegt-Status."""

    MODEM_START_TIMEOUT = 15.0   # s warten, bis host:kiss_port annimmt
    MODEM_STOP_TIMEOUT = 10.0    # s offene Sendungen vor dem Beenden abwarten
    modem_stop_grace = 2.0       # s Nachlauf nach DISC, bevor Modem endet

    def __init__(self, app: "GnosApp", cfg: PortConfig) -> None:
        self.app = app
        self.cfg = cfg
        self.name = cfg.name
        self.modem = cfg.modem
        # Wirksames Modem: vor der ersten CAT-Abfrage bei ``auto`` keines.
        self.effective_modem = ("none" if cfg.modem == "auto"
                                else self._static_effective(cfg.modem))
        # ``cat_fixed`` = per Befehl fest gewaehltes Modem; ``None`` heisst
        # Automatik (nur bei ``modem = auto`` ausgewertet).
        self.cat_fixed: Optional[str] = None
        self.cat_client = None
        self.last_freq: Optional[int] = None
        self.last_mode: str = ""
        # Frequenz und Mode immer als Paar aus einer Abfrage (Anzeige).
        self._cat_reading: Optional[tuple[int, str]] = None
        # Sendesperre bei Bandwechsel: solange das CAT-Ziel nicht zum
        # laufenden Modem passt, geht kein Frame mehr auf die Luft.
        self.tx_hold = False
        self._tx_held_frames = 0
        self._cat_thread = None
        self._cat_stop = threading.Event()
        self._cat_warned = False
        self._cat_unknown_key = None
        self._cat_candidate: Optional[str] = None
        self._cat_candidate_since = 0.0
        self._cat_decision_lock = threading.RLock()
        self._cat_pending_notice: Optional[str] = None
        self._switch_lock = threading.RLock()
        # Werte wie die bisherigen Felder in GnosApp.__init__ (ein Default-Port
        # existiert auch ohne start()).
        self.link_mode = ("none" if cfg.modem == "auto"
                          else "ax25")    # "mercury" | "ax25" | "none"
        self.transport = None            # VaraTransport | KissClient | NullTransport
        self.beacon_kiss = None          # nur Mercury (Broadcast/Bake)
        self.modem_proc = None           # selbst gestartetes Modem (Autostart)
        # Windows: Job-Objekt mit KILL_ON_JOB_CLOSE fuer den Modemprozess.
        # Das Handle bleibt offen, solange der Prozess laeuft; beim
        # Prozessende (auch Absturz) beendet Windows das Modem.
        self.job_handle = None
        # DCD dieses Ports: "unknown" (Standard), "free" oder "busy".
        self.dcd = "unknown"
        self.dcd_changed = time.time()
        self._dcd_cond = threading.Condition()
        self.caps = caps_for_modem(self.effective_modem)
        self.modem_start_timeout = self.MODEM_START_TIMEOUT
        self.modem_stop_timeout = self.MODEM_STOP_TIMEOUT
        self.modem_stop_grace = type(self).modem_stop_grace
        self._lock = threading.RLock()
        # Mehrere gleichzeitige AX.25-Verbindungen (Phase 6): Slots und der
        # geteilte Funkkanal.  Mercury/VARA kann nur eine Sitzung.
        self.channel = None              # Ax25Channel (je Port einer)
        self.slots: list[LinkSlot] = [LinkSlot(self, 0)]
        self.running = False

    def max_links_for(self, modem: str) -> int:
        top = 16 if modem == "hamnet" else 8
        return max(1, min(top, int(getattr(self.cfg, "max_links", 3) or 3)))

    @property
    def max_links(self) -> int:
        """Anzahl gleichzeitiger Verbindungen je Port.

        Mercury/VARA und ``none`` koennen nur eine Sitzung; nur der
        AX.25/Direwolf-Pfad nutzt ``[port:<name>] max_links`` (1-8).  Ein
        ``auto``-Port liefert im Direwolf-Zustand ``max_links``, im
        Mercury-Zustand 1.
        """
        modem = self.effective_modem
        if modem in ("mercury", "none"):
            return 1
        top = 16 if modem == "hamnet" else 8
        return max(1, min(top, int(getattr(self.cfg, "max_links", 3) or 3)))

    # -- Slot-Aufloesung -------------------------------------------------
    def _current_slot(self) -> LinkSlot:
        """Slot aus dem thread-lokalen App-Kontext, sonst Slot 0.

        Robust auch fuer teilweise aufgebaute Ports (Tests mit
        ``object.__new__``) und Apps ohne Slot-Kontext (Test-Doubles).
        """
        slots = self.__dict__.get("slots")
        if not slots:
            slots = [LinkSlot(self, 0)]
            self.__dict__["slots"] = slots
        app = self.__dict__.get("app")
        slot_for = getattr(app, "_slot_for", None) if app is not None else None
        if callable(slot_for):
            slot = slot_for(self)
            if slot is not None and slot in slots:
                return slot
        return slots[0]

    # -- Kompatibilitaets-Properties (bisherige Einzelfelder) ------------
    # ``link``, ``session`` und die Verbindungsflags zeigen auf den aktuellen
    # Slot: den Slot aus dem thread-lokalen App-Kontext, wenn er zu diesem
    # Port gehoert, sonst Slot 0.  So bleiben alle bisherigen ``port.link``/
    # ``self.link``-Zugriffe in app.py gueltig.
    @property
    def link(self):
        return self._current_slot().link

    @link.setter
    def link(self, value) -> None:
        self._current_slot().link = value

    @property
    def session(self) -> Session:
        return self._current_slot().session

    @session.setter
    def session(self, value) -> None:
        self._current_slot().session = value

    @property
    def busy(self) -> bool:
        return self._current_slot().busy

    @busy.setter
    def busy(self, value) -> None:
        self._current_slot().busy = value

    @property
    def purpose(self) -> str:
        return self._current_slot().purpose

    @purpose.setter
    def purpose(self, value) -> None:
        self._current_slot().purpose = value

    @property
    def connected_event(self) -> threading.Event:
        return self._current_slot().connected_event

    @connected_event.setter
    def connected_event(self, value) -> None:
        self._current_slot().connected_event = value

    @property
    def disconnected_event(self) -> threading.Event:
        return self._current_slot().disconnected_event

    @disconnected_event.setter
    def disconnected_event(self, value) -> None:
        self._current_slot().disconnected_event = value

    @staticmethod
    def _static_effective(modem: str) -> str:
        """Konfiguriertes Modem auf ``mercury``/``direwolf``/``none`` bringen."""
        modem = (modem or "").strip().lower()
        if modem == "mercury":
            return "mercury"
        if modem == "none":
            return "none"
        if modem in ("hamnet", "hamnet-server"):
            return "hamnet"
        return "direwolf"

    # -- Sendesperre bei Bandwechsel ------------------------------------
    def _install_tx_guard(self) -> None:
        """Sendemethoden des Transports mit ``tx_hold`` umhuellen.

        Gilt fuer Link-Frames, UI-Frames und Baken; die Implementierungen in
        ``link.py``/``vara.py``/``kiss.py`` bleiben unveraendert.  Bei
        gesperrtem Sender liefert die Methode ``False`` (kein Frame)."""
        app = self.app
        gate = getattr(app, "_transmit_gate", None)
        for target in (self.transport, self.beacon_kiss):
            if target is None or getattr(target, "_tx_guard_port", None) is self:
                continue
            for name in ("send_ax25", "send_payload", "connect_peer"):
                original = getattr(target, name, None)
                if not callable(original):
                    continue

                def guarded(*args, _orig=original, _target=target,
                            _method=name, **kwargs):
                    if self.tx_hold:
                        self._tx_held_frames += 1
                        return False
                    if gate is None:
                        result = _orig(*args, **kwargs)
                    else:
                        with gate.lock:
                            if gate.closed or getattr(app, "quit_requested", False):
                                return False
                            result = _orig(*args, **kwargs)
                            if result is not False and self.effective_modem != "hamnet":
                                app._last_tx_ts = time.time()
                    if _method == "send_ax25" and result is not False and args:
                        mirror = getattr(app, "_mirror_ax25_to_hamnet", None)
                        if callable(mirror):
                            try:
                                mirror(args[0], self,
                                       include_broadcast=(
                                           _target is self.beacon_kiss))
                            except Exception:
                                app.log.exception("HAMNET frame mirror failed")
                    return result

                try:
                    setattr(target, name, guarded)
                except Exception:
                    continue
            try:
                target._tx_guard_port = self
            except Exception:
                pass

    def _hold_transmit(self) -> None:
        """Sofort keine Frames mehr senden; Meldung genau einmal."""
        if self.tx_hold:
            return
        self.tx_hold = True
        modem = self.effective_modem or "modem"
        self._announce(f"{self.name}: radio left the band of {modem} - "
                       f"transmit held", "warn")

    def _release_tx_hold(self) -> None:
        self.tx_hold = False

    def _drain_transport_queue(self) -> None:
        """Noch nicht gesendete Frames verwerfen (Bandwechsel)."""
        for target in (self.transport, self.beacon_kiss):
            if target is None:
                continue
            queue_obj = getattr(target, "_sendq", None)
            if queue_obj is not None and hasattr(queue_obj, "get_nowait"):
                while True:
                    try:
                        queue_obj.get_nowait()
                    except Exception:
                        break
            pending = getattr(target, "_pending_frames", None)
            if isinstance(pending, list):
                try:
                    pending.clear()
                except Exception:
                    pass

    def _drop_for_band_change(self, reason: str = "band change") -> None:
        """Bestehende Verbindungen lokal beenden, ohne DISC zu senden.

        Der Transceiver steht bereits auf einem anderen Band; ein DISC oder
        eine Wiederholung auf dem alten Band waere falsch.  Danach duerfen
        die Belegt-Sperren (``connection``/``pending frames``) den Wechsel
        nicht mehr verhindern, weil die Verbindungen lokal nicht mehr
        bestehen.  Betrifft alle Slots (Phase 6: mehrere Links je Port).
        """
        for slot in self.slots:
            link = slot.link
            if link is not None and bool(getattr(link, "connected", False)):
                force = getattr(link, "force_disconnect", None)
                if callable(force):
                    try:
                        force(reason)
                    except Exception:
                        pass
        app = self.app
        had_transfer = False
        for slot in self.slots:
            session = slot.session
            if session is None:
                continue
            had_transfer = had_transfer or bool(
                session.smtp_client is not None
                or session.smtp_server is not None
                or session.file_sender is not None)
        if app is not None:
            try:
                for slot in self.slots:
                    with app.port_context(self, slot.index):
                        abort = getattr(app, "_abort_files", None)
                        if callable(abort):
                            abort(reason)
                        session = slot.session
                        if session is not None:
                            session.smtp_client = None
                            session.smtp_server = None
                            session.mercury_smtp_pending = None
                            session.mercury_mail_result = None
            except Exception:
                pass
        if had_transfer:
            # Der abgebrochene SMTP-/Dateiweg hat den Port belegt; die
            # Belegt-Sperre gilt nach dem Abbruch nicht mehr.
            for slot in self.slots:
                slot.busy = False
                slot.purpose = "chat"
        self._drain_transport_queue()

    # -- Anzeige des Modemzustands --------------------------------------
    def modem_text(self) -> str:
        """Modem fuer ``status``/``ports``, bei ``auto`` mit CAT-Zustand."""
        if self.cfg.modem != "auto":
            return self.modem
        if self.cat_fixed:
            return f"fixed {self.cat_fixed}"
        text = f"auto -> {self.effective_modem}"
        cat = self._cat_display()
        if cat:
            text += f" ({cat})"
        return text

    def _remember_cat(self, freq: int, mode: str) -> None:
        """Frequenz und Mode als Paar derselben Abfrage merken."""
        self._cat_reading = (int(freq), mode or "")
        self.last_freq = int(freq)
        self.last_mode = mode or ""

    def _cat_display(self) -> str:
        if self._cat_reading is None:
            return ""
        freq, mode = self._cat_reading
        text = f"{freq / 1_000_000:.3f} MHz"
        if mode:
            text += f" {mode}"
        return text

    def cat_state_text(self) -> str:
        """Ausfuehrlicher Zustand fuer den Befehl ``modem`` ohne Argument."""
        if self.cfg.modem != "auto":
            if self.blocked_by_force():
                return (f"{self.name}: modem {self.modem} - off, start "
                        f"parameter --modem")
            return (f"{self.name}: modem {self.modem} (no CAT automation; "
                    f"fixed)")
        mode = f"fixed {self.cat_fixed}" if self.cat_fixed else "auto"
        if self.forced_modem():
            mode += " (start parameter --modem)"
        cat = self._cat_display() or "no CAT reading yet"
        caps = ",".join(sorted(self.caps)) or "-"
        return (f"{self.name}: modem {mode} | effective {self.effective_modem} "
                f"| last CAT {cat} | caps {caps}")

    # -- Rueckrufe ------------------------------------------------------
    def callback(self, method, keyword: str = "port", slot: Optional[int] = None):
        """Rueckruf, der vor dem Aufruf diesen Port (und ggf. Slot) als
        Kontext setzt.

        Bleibt ein ``functools.partial`` (bestehende Tests pruefen das) und
        traegt den Port als Schluesselwort (``port`` bzw. ``radio_port``).
        ``slot`` bindet den Link-Rueckruf an genau einen Slot (Phase 6);
        ``None`` setzt Slot 0 (Transport-/Portweite Rueckrufe).
        """
        def invoke(*args, **kwargs):
            context = getattr(self.app, "port_context", None)
            if context is None:
                return method(*args, **kwargs)
            with context(self, 0 if slot is None else slot):
                kwargs[keyword] = self
                return method(*args, **kwargs)
        return partial(invoke, **{keyword: self})


    # -- Endpunkt -------------------------------------------------------
    def modem_endpoint(self) -> tuple[str, int]:
        """``host:port``, auf dem das Modem dieses Ports erreichbar ist.

        Mercury: ARQ-Basisport; AX.25/Direwolf: ``kiss_port`` (0 =
        Direwolf-Standard 8001); Alt-Modem ``ax25`` ohne ``kiss_port``:
        wie bisher ``[mercury] port``.
        """
        p = self.cfg
        if p.modem == "auto":
            if self.effective_modem == "mercury":
                return p.host, p.port
            if self.effective_modem == "direwolf":
                return p.host, p.kiss_port or DIREWOLF_KISS_PORT
            return p.host, p.kiss_port or p.port
        if p.modem == "mercury":
            return p.host, p.port
        if p.modem == "direwolf":
            return p.host, p.kiss_port or DIREWOLF_KISS_PORT
        if p.modem in ("hamnet", "hamnet-server"):
            from .hamnet import DEFAULT_PORT
            return p.host, p.kiss_port or DEFAULT_PORT
        return p.host, p.kiss_port or p.port

    # -- Lebenszyklus ---------------------------------------------------
    @staticmethod
    def modem_kind(modem: str) -> str:
        """Betriebsart eines Modems: ``mercury``, ``ax25`` oder ``""``."""
        if modem == "mercury":
            return "mercury"
        if modem in ("direwolf", "ax25"):
            return "ax25"
        return ""

    def forced_modem(self) -> str:
        """Per ``--modem`` erzwungenes Modem (``mercury``/``direwolf``)."""
        app = self.__dict__.get("app")
        cfg = getattr(app, "cfg", None) if app is not None else None
        return getattr(cfg, "force_modem", "") or ""

    def blocked_by_force(self) -> bool:
        """Fester Port der anderen Betriebsart bleibt bei ``--modem`` aus."""
        forced = self.forced_modem()
        if not forced or self.cfg.modem in ("auto", "none"):
            return False
        return self.modem_kind(self.cfg.modem) != self.modem_kind(forced)

    def start(self) -> None:
        """Transport und Link aufbauen; bei ``auto`` zuerst CAT fragen."""
        p = self.cfg
        forced = self.forced_modem()
        if p.autostart:
            self._release_hf_ptt()
        self._prepare_radio(forced)
        self._prepare_cm108_ptt()
        if p.modem == "auto":
            if forced:
                # --modem: fest auf dieses Modem, keine CAT-Umschaltung.
                self.cat_fixed = forced
            self._start_auto()
            return
        if self.blocked_by_force():
            label = "ax25" if forced == "direwolf" else forced
            self.effective_modem = "none"
            self.running = False
            self._announce(f"{self.name}: off - start parameter --modem {label} "
                           f"(port uses {p.modem})", "warn")
            return
        self.effective_modem = self._static_effective(p.modem)
        self._activate_modem(p.modem)
        self.running = True

    def _prepare_radio(self, forced: str) -> None:
        """Einmal je Programmstart: auf UKW das Geraet auf FM-D/FM stellen.

        Nur fuer AX.25-Ports (direwolf/auto); ein Mercury-Port bleibt wie
        eingestellt (z. B. 2 m SSB).  Im Betrieb wird nie geschaltet.
        """
        p = self.cfg
        if (getattr(self, "_radio_prepared", False) or not p.cat_set_mode
                or p.modem not in ("direwolf", "ax25", "auto")
                or forced == "mercury" or not (p.rig or p.civ)):
            return
        self._radio_prepared = True
        message = rigmode.prepare(rig=p.rig, civ=p.civ, hf=False, vhf=True)
        if message:
            self._announce(f"{self.name}: {message}",
                           "warn" if "not checked" in message else "sys")
            log = getattr(self.app, "log", None)
            if log:
                log.info("%s: %s", self.name, message)

    def _start_auto(self) -> None:
        """CAT einmal abfragen, passendes Modem starten, Poll-Thread starten."""
        freq, mode = self._read_cat(warn=True)
        self.last_freq = freq
        self.last_mode = mode or ""
        if self.cat_fixed is not None:
            # Nach port off/on bleibt ein fest gewaehltes Modem bestehen.
            target = self.cat_fixed
        else:
            target = choose_modem(freq, mode) if freq is not None else None
        if target is None:
            self.effective_modem = "none"
        self._activate_modem(target or "none")
        self.running = True
        if freq is not None and target is None:
            self._warn_unknown(freq, mode)
        elif target is not None:
            self._announce_switch(target, freq, mode)
        self._start_cat_thread()

    def _activate_modem(self, modem: str) -> None:
        """Transport, Link, Bake-Kanal und ggf. Prozess eines Modems aufbauen."""
        app = self.app
        cfg = app.cfg
        p = self.cfg
        modem = (modem or "none").strip().lower()
        if modem == "auto":
            modem = self.effective_modem
        effective = self._static_effective(modem)
        # Neues Modem, neuer Kanalzustand: erst wieder eine Meldung abwarten.
        self.set_dcd("unknown", announce=False)
        # Verbindungs-Slots zuruecksetzen: Mercury/none hat genau einen Slot,
        # AX.25/Direwolf behaelt Slot 0 (weitere entstehen bei Bedarf).  Die
        # Session von Slot 0 bleibt erhalten (sie wurde in app.start()
        # vorbereitet); nur Link-Objekt und Flags werden zurueckgesetzt.
        self.slots = self.slots[:1]
        self.slots[0].link = None
        self.slots[0].busy = False
        self.slots[0].purpose = "chat"
        self.slots[0].connected_event.clear()
        self.slots[0].disconnected_event.set()

        if modem == "none":
            # Kein Funkmodem: nichts senden, keine ARQ-Faehigkeit.
            from .vara import NullTransport
            self.transport = NullTransport()
            self.link_mode = "none"
            if p.modem == "auto":
                app.system(f"{p.name}: no modem selected (modem = auto)")
            elif getattr(cfg, "no_mercury_override", False):
                app.system("Started with --no-mercury: no Mercury, no radio/HF "
                           "(gnos.ini unchanged; start without the option for HF).",
                           "warn")
            else:
                app.system("Transport: none (MeshCom only, no radio/Mercury)")
        elif modem == "mercury":
            from .kiss import KissClient
            from .vara import VaraTransport
            host = p.host
            base_port = p.port
            if p.modem == "auto":
                self._autostart_process(p.mercury_command, host, base_port,
                                        "Mercury")
            self.transport = VaraTransport(
                host=host,
                base_port=base_port,
                local_call=cfg.local_call,
                on_packet=self.callback(app.on_transport_packet,
                                        keyword="radio_port"),
                on_status=self.callback(app.on_kiss_status),
                logger=app.log,
                bandwidth=cfg.get("mercury", "vara_bandwidth", "2300"),
                reconnect_delay=cfg.getfloat("mercury", "reconnect_delay", 5.0),
                service_ssid=SMTP_SSID,
                coalesce_ms=cfg.getint("mercury", "coalesce_ms", 200),
            )
            self.transport.on_session_lost = self.callback(app.on_transport_lost)
            extra = [cfg.bbs_call] if getattr(cfg, "bbs_enabled", False) is True else []
            if getattr(cfg, "room_enabled", False) is True:
                extra.append(cfg.room_call)
            if extra:
                self.transport.extra_calls = extra
            self.link_mode = "mercury"
            app.system(f"Transport: VARA-ARQ {host}:{base_port}/{base_port + 1} "
                       f"(Mercury link, no AX.25)")
            bport = p.broadcast_port or (base_port - 200)
            if p.modem != "auto":
                # Die Warnung vergleicht [mercury] command; fuer auto gilt
                # mercury_command, nicht der klassische Startbefehl.
                app._warn_broadcast_port(bport)
            self.beacon_kiss = KissClient(
                host=host, port=bport,
                on_packet=self.callback(app.on_broadcast_packet,
                                        keyword="radio_port"),
                on_status=lambda s, d: None,
                reconnect_delay=cfg.getfloat("mercury", "reconnect_delay", 5.0),
                logger=app.log,
            )
            self.beacon_kiss.start()
            app.system(f"broadcast channel on {host}:{bport}")
        elif modem == "hamnet-server":
            from . import __version__
            from .hamnet import DEFAULT_PORT, HamnetServer
            kiss_port = p.kiss_port or DEFAULT_PORT
            self.transport = HamnetServer(
                host=p.host, port=kiss_port, local_call=cfg.local_call,
                allow=p.allow, secrets=p.secrets,
                on_packet=self.callback(app.on_transport_packet,
                                        keyword="radio_port"),
                on_status=self.callback(app.on_kiss_status),
                logger=app.log, max_clients=self.max_links_for("hamnet"),
                version=__version__,
                filter_ui=app._bcadmin_relay_ok,
            )
            self.link_mode = "ax25"
            app.system(f"Transport: HAMNET server {p.host}:{kiss_port} "
                       f"(port {p.name}, allowed: {p.allow or 'nobody'})")
        else:
            host = p.host
            if modem == "hamnet":
                from .hamnet import DEFAULT_PORT
                kiss_port = p.kiss_port or DEFAULT_PORT
            else:
                kiss_port = p.kiss_port or DIREWOLF_KISS_PORT
            if p.modem == "auto":
                self._autostart_process(p.direwolf_command, host, kiss_port,
                                        "Direwolf")
            elif modem == "direwolf":
                # Klassischer Direwolf-Port: eigener command.
                self._autostart_modem()
            if modem == "hamnet" and not (p.secret or "").strip():
                # HAMNET-Client ohne Schluessel: keine TCP-Verbindung, kein
                # KissClient, kein Wiederverbinden.  Der Port bleibt "idle:
                # no key", bis ueber die Weboberflaeche ein Schluessel gesetzt
                # wird (set_hamnet_secret baut dann den KissClient auf).
                self.transport = None
                self.link_mode = "ax25"
                app.system(f"Transport: HAMNET {host}:{kiss_port} "
                           f"(port {p.name}, no key - idle)")
            else:
                self._start_hamnet_client(host, kiss_port)
                self.link_mode = "ax25"
                if modem == "direwolf":
                    app.system(f"Transport: KISS/TCP {host}:{kiss_port} "
                               f"(Direwolf, port {p.name})")
                elif modem == "hamnet":
                    app.system(f"Transport: HAMNET {host}:{kiss_port} "
                               f"(port {p.name})")
                else:
                    app.system(f"Transport: KISS/TCP {host}:{kiss_port}")

        if modem in ("mercury", "none"):
            from .mercury_link import MercuryLink
            self.slots[0].link = MercuryLink(
                local_call=cfg.local_call,
                transport=self.transport,
                on_data=self.callback(app.on_link_data, slot=0),
                on_state=self.callback(app.on_link_state, slot=0),
                on_ui=self.callback(app.on_ui_frame, slot=0),
                on_tx=self.callback(app.on_mercury_tx, slot=0),
                logger=app.log,
            )
        else:
            from .link import Ax25Channel
            self.channel = Ax25Channel(baud=p.baud,
                                       tx_overhead=p.tx_overhead_ms / 1000.0)
            from .ukw import FairScheduler
            authorized = bool(getattr(app, "_ukw_controller_authorized", lambda: False)())
            self.channel.fair_scheduler = FairScheduler(
                baud=p.baud,
                enabled=(authorized and cfg.getbool("ukw", "dynamic", False)),
                logger=app.log,
            )
            self.slots[0].link = self._make_ax25_link(0)

        self.effective_modem = effective
        self.caps = caps_for_modem(effective)
        # Sendesperre: jede Sendemethode des Transports (und des
        # Mercury-Bake-Kanals) laeuft ueber einen Waechter.  Link- und
        # UI-Frames gehen denselben Weg, link.py/vara.py bleiben unberuehrt.
        self._install_tx_guard()
        if self.transport is not None:
            self.transport.start()
        for slot in self.slots:
            if slot.link is not None:
                slot.link.start()
        # Der klassische Mercury-Autostart liegt in GnosApp; den Prozess
        # trotzdem am Port merken, damit stop() ihn mitbeendet.  Ein
        # auto-Port verwaltet seinen Prozess selbst (Phase 4).
        if self.modem == "mercury":
            self.modem_proc = getattr(app, "_mercury_proc", None)

    def _make_ax25_link(self, slot: int):
        """Einen ``Ax25Link`` fuer ``slot`` mit geteiltem Kanal bauen."""
        app = self.app
        cfg = app.cfg
        p = self.cfg
        from .link import Ax25Link
        return Ax25Link(
            local_call=cfg.local_call,
            transport=self.transport,
            paclen=p.paclen,
            maxframe=p.maxframe,
            retry=p.retry,
            t1=p.t1_ms / 1000.0,
            t3=p.t3_ms / 1000.0,
            t2=max(0, int(getattr(p, "t2_ms", 0) or 0)) / 1000.0,
            baud=p.baud,
            tx_overhead=p.tx_overhead_ms / 1000.0,
            accept_incoming=p.accept_incoming,
            channel=self.channel,
            on_data=self.callback(app.on_link_data, slot=slot),
            on_state=self.callback(app.on_link_state, slot=slot),
            on_ui=self.callback(app.on_ui_frame, slot=slot),
            on_tx=self.callback(app.on_tx_frame, slot=slot),
            logger=app.log,
        )

    def _new_slot(self) -> LinkSlot:
        """Einen weiteren Link-Slot anlegen (Verbindung noch getrennt)."""
        slot = LinkSlot(self, len(self.slots))
        self.slots.append(slot)
        slot.link = self._make_ax25_link(slot.index)
        app = self.app
        if app is not None:
            prepare = getattr(app, "_prepare_slot", None)
            if callable(prepare):
                prepare(slot)
        if slot.link is not None:
            slot.link.start()
        return slot

    # -- Frame-Verteilung (mehrere Links je Port) ------------------------
    def dispatch_frame(self, frame) -> None:
        """Empfangenen AX.25-Frame einem Link zuordnen oder beantworten.

        Wird von ``GnosApp.on_kiss_packet`` fuer Frames an die eigene
        Basisstation gerufen (MHeard/UI/Bake bleiben portweit davor).
        Mercury-Ports haben genau einen Slot; dort entspricht das dem
        bisherigen ``link.handle_frame(frame)``.
        """
        if frame.type in ("UA", "DM"):
            # Antwort auf das DISC eines hart getrennten Links.
            for candidate in self.slots:
                closing = getattr(candidate.link, "closing_answered", None)
                if callable(closing) and closing(frame):
                    return
        slot = self._slot_for_frame(frame)
        if slot is not None:
            slot.link.handle_frame(frame)
            return
        if not self._addressed_to_us(frame):
            # Andere SSID des eigenen Grundrufzeichens (z. B. eine zweite
            # gnos-Station DL4QB-3 neben DL4QB-2 auf derselben Frequenz):
            # weder annehmen noch mit DM antworten, sonst wuerden fremde
            # Verbindungen gestoert.
            return
        if frame.type == "SABM":
            self._accept_sabm(frame)
            return
        self._answer_disconnected(frame)

    def _addressed_to_us(self, frame) -> bool:
        """Ziel ist eine eigene Adresse: Stations- oder SMTP-Rufzeichen.

        Ohne App-Konfiguration (Test-Doubles) gilt wie bisher jede SSID des
        Grundrufzeichens.
        """
        app = self.__dict__.get("app")
        cfg = getattr(app, "cfg", None) if app is not None else None
        if cfg is None:
            return True
        from . import ax25
        if self._is_box_address(frame.dst):
            return True
        own = []
        for name in ("local_call", "smtp_call"):
            try:
                own.append(ax25.parse_call(getattr(cfg, name)))
            except Exception:
                continue
        # Basisrufzeichen (SSID 0) zusaetzlich als 1:1-Chat-Adresse annehmen,
        # auch wenn die Station eine eigene SSID nutzt.  Andere SSIDs des
        # eigenen Grundrufs bleiben fuer zweite Instanzen reserviert.
        try:
            if cfg.getbool("ax25", "chat_base_alias", True):
                own.append(ax25.parse_call(cfg.base_call))
        except Exception:
            pass
        if not own:
            return True
        return any(frame.dst == addr for addr in own)

    def _slot_for_frame(self, frame) -> Optional[LinkSlot]:
        """Link, dessen Peer/lokale Adresse (inkl. SSID) zum Frame passt."""
        for slot in self.slots:
            link = slot.link
            if link is None:
                continue
            if (_link_active(link) and getattr(link, "peer", None) == frame.src
                    and getattr(link, "local", None) == frame.dst):
                return slot
        return None

    def _accept_sabm(self, frame) -> None:
        """Eingehenden SABM auf einen freien/neuen Slot legen, sonst DM."""
        if self._is_box_address(frame.dst):
            slot = self.acquire_slot(box=True)
            if slot is not None:
                # Das Mailbox-Rufzeichen darf ein anderes Grundrufzeichen
                # haben; der Link prueft es gegen seine lokale Adresse.
                slot.link.local = frame.dst
        else:
            slot = self.acquire_slot()
        if slot is None:
            self._reject_sabm(frame)
            return
        slot.link.handle_frame(frame)
        link = slot.link
        if (getattr(link, "state", None) == "disconnected"
                and hasattr(link, "_default_local")):
            link.local = link._default_local      # nicht angenommen

    def _service_addresses(self) -> list:
        """Adressen der eingeschalteten Dienste mit eigenem Rufzeichen:
        Mailbox und Convers-Raum, je (Adresse, hoechstens Verbindungen)."""
        app = self.__dict__.get("app")
        cfg = getattr(app, "cfg", None) if app is not None else None
        if cfg is None:
            return []
        from . import ax25
        found = []
        for enabled, call, section, key in (
                ("bbs_enabled", "bbs_call", "bbs", "max_sessions"),
                ("room_enabled", "room_call", "convers", "room_max_sessions")):
            if getattr(cfg, enabled, False) is not True:
                continue
            try:
                found.append((ax25.parse_call(getattr(cfg, call)),
                              cfg.getint(section, key, 5)))
            except ValueError:
                continue
        return found

    def _is_box_address(self, address) -> bool:
        """Ruft jemand die Mailbox oder den Convers-Raum an?"""
        return any(address == own for own, _limit in self._service_addresses())

    def _is_box_link(self, link) -> bool:
        """Verbindung, die an das Mailbox-Rufzeichen ging."""
        return (bool(getattr(link, "incoming", False))
                and self._is_box_address(getattr(link, "local", None)))

    def _slot_mutex(self):
        lock = self.__dict__.get("_slot_lock")
        if lock is None:
            lock = self.__dict__.setdefault("_slot_lock", threading.RLock())
        return lock

    @staticmethod
    def _slot_reserved(slot, now: float) -> bool:
        return getattr(slot, "reserved_until", 0.0) > now

    def acquire_slot(self, reserve: float = 0.0,
                     box: bool = False) -> Optional[LinkSlot]:
        """Freien Slot (Link getrennt) liefern oder neu anlegen; None = voll.

        ``max_links`` gilt immer, auch beim Wiederverwenden eines getrennten
        Slots (live 26.11.: nach Senken von ``max_links`` wurde ein alter
        freier Slot ohne Pruefung wieder belegt, Anzeige ``links 3/2``).
        Vorgemerkte Slots zaehlen als belegt.  ``reserve`` (Sekunden) merkt
        den gelieferten Slot vor, bis :meth:`release_slot` ihn freigibt oder
        die Frist ablaeuft.  Alles unter einer Sperre: Zustellung, Bedienung
        und ein eingehender SABM bekommen nie denselben Slot (Review 28.11.).
        """
        with self._slot_mutex():
            now = time.time()
            reserved = [s for s in self.slots
                        if self._slot_reserved(s, now)
                        and not _link_active(s.link)]
            # Verbindungen zur Mailbox und zum Convers-Raum zaehlen nicht gegen
            # max_links, sondern gegen deren Hoechstzahl (plus je einen fuer
            # die Belegt-Meldung).
            active = self.active_links()
            boxed = [l for l in active if self._is_box_link(l)]
            if box:
                limit = sum(count + 1 for _a, count in self._service_addresses())
                if len(boxed) >= limit:
                    return None
            elif len(active) - len(boxed) + len(reserved) >= self.max_links:
                return None
            extra = len(boxed) + (1 if box else 0)
            chosen = None
            for slot in self.slots:
                link = slot.link
                if (link is not None and not _link_active(link)
                        and not self._slot_reserved(slot, now)):
                    chosen = slot
                    break
            if chosen is None and len(self.slots) < self.max_links + extra:
                chosen = self._new_slot()
            if chosen is not None and reserve > 0:
                chosen.reserved_until = now + reserve
            return chosen

    def release_slot(self, slot) -> None:
        """Vormerkung eines Slots aufheben."""
        if slot is None:
            return
        with self._slot_mutex():
            slot.reserved_until = 0.0

    def find_slot_for_call(self, call: str) -> Optional[LinkSlot]:
        """Slot, dessen laufende Verbindung exakt zu ``call`` passt."""
        want = (call or "").strip().upper()
        if not want:
            return None
        for slot in self.slots:
            link = slot.link
            if link is None or not _link_active(link):
                continue
            if (getattr(link, "peer_call", "") or "").upper() == want:
                return slot
        return None

    def active_links(self) -> list:
        """Verbundene/aufbauende Links (fuer Anzeige und Sperren)."""
        out = []
        for slot in self.slots:
            link = slot.link
            if link is not None and _link_active(link):
                out.append(link)
        return out

    def _reject_sabm(self, frame) -> None:
        """DM (F=P) an genau diesen Absender; kein anderer Link wird gestoert."""
        from . import ax25
        self._send_raw(_dm_back(frame))
        self._announce(
            f"{self.name}: SABM from {frame.src} rejected - "
            f"all {self.max_links} links busy", "warn")

    def _answer_disconnected(self, frame) -> None:
        """AX.25 2.2 Grundzustand ohne passenden Link.

        DISC sowie jedes I-/S-Command werden mit DM (F = P) beantwortet;
        Responses (UA, DM, RR/RNR/REJ als Response) werden ignoriert.  Ein
        v1-Frame (C/R unbekannt) gilt als Command.  Verbundene Links werden
        dabei nicht angefasst.
        """
        from . import ax25
        if frame.type == "DISC":
            self._send_raw(_dm_back(frame))
            return
        if frame.type in ("I", "RR", "RNR", "REJ"):
            if getattr(frame, "cr", "v1") == "response":
                return
            self._send_raw(_dm_back(frame))

    def _send_raw(self, frame) -> None:
        """Frame ohne Link direkt ueber den Transport senden (DM-Helfer).

        Laeuft ueber ``self.transport`` (damit greift die Sendesperre) und
        wird in die Sendezeit des geteilten Kanals eingerechnet.
        """
        transport = self.__dict__.get("transport")
        if transport is None:
            return
        raw = frame.to_bytes()
        transport.send_ax25(raw)
        channel = self.__dict__.get("channel")
        note = getattr(channel, "note_airtime", None)
        if callable(note):
            try:
                note(len(raw))
            except Exception:
                pass
        app = self.__dict__.get("app")
        monitor = getattr(app, "_log_monitor", None) if app is not None else None
        if callable(monitor):
            try:
                monitor("TX", frame)
            except Exception:
                pass

    # -- Modem-Autostart ------------------------------------------------
    MODEM_RESTART_AFTER = 15.0   # Sekunden ohne KISS, bevor neu gestartet wird
    MODEM_RESTART_MAX = 300.0    # laengster Abstand bei wiederholtem Scheitern

    def _watched_modem(self) -> Optional[tuple[str, str]]:
        """``(Betriebsart, Startbefehl)`` des Modems, das laufen soll.

        Bei ``modem = auto`` das zur aktuellen Frequenz gehoerende (UKW
        Direwolf, KW Mercury); sonst nur der klassische Direwolf-Port.
        """
        p = self.cfg
        if p.modem == "direwolf":
            modem, command = "direwolf", p.command
        elif p.modem == "auto" and self.effective_modem == "mercury":
            modem, command = "mercury", p.mercury_command
        elif p.modem == "auto" and self.effective_modem == "direwolf":
            modem, command = "direwolf", p.direwolf_command
        else:
            return None
        command = (command or "").strip()
        return (modem, command) if command else None

    def ensure_modem(self, now: Optional[float] = None) -> bool:
        """Ein Modem mit ``autostart`` wieder starten, wenn es verschwunden ist.

        Live 26.11.: Startet gnos neu, waehrend die alte Instanz noch
        herunterfaehrt, findet die neue den alten Direwolf auf dem KISS-Port
        und startet keinen eigenen; endet die alte Instanz, nimmt sie ihren
        Direwolf mit und die neue bleibt ohne Modem.  Live 30.11.: ein
        beendeter Direwolf kam bei ``modem = auto`` nie wieder.  Ist der
        Modem-Port ``MODEM_RESTART_AFTER`` Sekunden nicht erreichbar und
        laeuft kein eigener Modemprozess, wird der Autostart wiederholt (im
        Hintergrund, der Aufrufer wird nicht blockiert).  Liefert True, wenn
        ein Neustart angestossen wurde.
        """
        p = self.cfg
        watched = self._watched_modem() if self.running and p.autostart else None
        if watched is None:
            self._modem_down_since = None
            return False
        now = time.monotonic() if now is None else now
        transport = self.__dict__.get("transport")
        connected = False
        try:
            connected = bool(transport and transport.is_connected())
        except Exception:
            connected = False
        proc = self.__dict__.get("modem_proc")
        own_alive = proc is not None and proc.poll() is None
        if connected:
            self._modem_failures = 0
        if connected or own_alive or self.__dict__.get("_modem_restarting"):
            self._modem_down_since = None
            return False
        since = self.__dict__.get("_modem_down_since")
        if since is None:
            self._modem_down_since = now
            return False
        # Scheitert es immer wieder (Geraet aus), Abstand verdoppeln.
        failures = self.__dict__.get("_modem_failures", 0)
        wait = min(self.MODEM_RESTART_AFTER * 2 ** min(failures, 8),
                   max(self.MODEM_RESTART_MAX, self.MODEM_RESTART_AFTER))
        if now - since < wait:
            return False
        self._modem_failures = failures + 1
        self._modem_down_since = None
        self._modem_restarting = True
        self._announce(f"{self.name}: modem not reachable - starting it again",
                       "warn")
        modem, command = watched

        def run() -> None:
            try:
                # Nicht gleichzeitig mit Bandwechsel oder Stopp.
                with self._switch_lock:
                    if not self.running or self._watched_modem() != watched:
                        return
                    if self.cfg.modem == "auto":
                        host, port = self.modem_endpoint()
                        label = "Mercury" if modem == "mercury" else "Direwolf"
                        self._autostart_process(command, host, port, label)
                    else:
                        self._autostart_modem()
            finally:
                self._modem_restarting = False
            # Linux: PR_SET_PDEATHSIG (_pdeathsig) haengt am startenden
            # THREAD, nicht am Prozess.  Endete dieser Thread, bekam das neu
            # gestartete Modem sofort das Signal und starb (live 27.11.,
            # CSL).  Deshalb bleibt der Thread, solange das Modem laeuft.
            proc = self.__dict__.get("modem_proc")
            if proc is not None:
                try:
                    proc.wait()
                except Exception:
                    pass

        threading.Thread(target=run, name=f"{self.name}-modem-restart",
                         daemon=True).start()
        return True

    def _autostart_modem(self) -> None:
        """Klassischer Direwolf-Autostart aus ``[port:<name>] command``."""
        if self.cfg.modem != "direwolf":
            return
        host, port = self.modem_endpoint()
        self._autostart_process(self.cfg.command, host, port, "Direwolf")

    def _autostart_process(self, command: str, host: str, port: int,
                           label: str) -> None:
        """Startet ein Modem gemaess ``autostart`` und wartet auf den Port.

        Plattformneutral: unter POSIX mit ``shlex.split`` und eigener
        Sitzung, unter Windows ohne POSIX-Splitting (die Befehlszeile geht
        direkt an CreateProcess).  Kein Shell.  Laeuft bereits ein fremder
        Prozess am Endpunkt, wird nichts gestartet und nichts beendet.
        """
        p = self.cfg
        command = (command or "").strip()
        if not p.autostart or not command:
            return
        if self.app._port_open(host, port):
            return
        if sys.platform.startswith("win") and label == "Direwolf":
            from .winsound_guard import check_direwolf_sound
            start, message = check_direwolf_sound(command)
            if message:
                self.app.system(f"{p.name}: {message}", "warn")
            if not start:
                return
        logfile = self.app.cfg.log_path.parent / f"{p.name}-modem-autostart.log"
        try:
            logfile.parent.mkdir(parents=True, exist_ok=True)
            out = open(logfile, "ab", buffering=0)
        except OSError:
            out = subprocess.DEVNULL
        try:
            if sys.platform.startswith("win"):
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                    creationflags=getattr(subprocess,
                                          "CREATE_NEW_PROCESS_GROUP", 0),
                )
            else:
                # Eigene leere Eingabe: Direwolf 1.7 schreibt beim Beenden
                # "?WATCH={...};" (gpsd-Abmeldung ohne gpsd) auf seine
                # Standardeingabe - sonst stand das im Terminal (live 29.11.).
                # Start im dauerhaften Launcher-Thread, damit PR_SET_PDEATHSIG
                # nicht am CAT- oder Watchdog-Thread haengt (Befund K7).
                proc = run_in_modem_launcher(lambda: subprocess.Popen(
                    shlex.split(command),
                    stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                    start_new_session=True,
                    preexec_fn=_pdeathsig if sys.platform.startswith("linux")
                    else None,
                ))
        except Exception as exc:
            self.app.system(f"{p.name}: {label} start failed: {exc}", "warn")
            return
        finally:
            # Das Kind haelt die Datei selbst; im Elternprozess schliessen.
            if hasattr(out, "close"):
                try:
                    out.close()
                except Exception:
                    pass
        self.modem_proc = proc
        if sys.platform.startswith("win"):
            handle = assign_job_kill_on_close(proc)
            if handle:
                self.job_handle = handle
            elif self.app.log:
                self.app.log.warning(
                    "%s: %s started without a job object - it may survive "
                    "a crash of gnos", p.name, label)
        if self.app.log:
            self.app.log.info("%s: %s started: %s", p.name, label, command)
        deadline = time.time() + max(0.0, self.modem_start_timeout)
        while time.time() < deadline:
            if self.app._port_open(host, port):
                self.app.system(f"{p.name}: modem is listening on {host}:{port}")
                return
            time.sleep(0.25)
        self.app.system(f"{p.name}: modem does not accept connections on "
                        f"{host}:{port} - continuing without it", "warn")

    # -- CAT-Automatik --------------------------------------------------
    def _get_cat_client(self):
        """RigctldClient aus ``rig`` (einmal je Port, sonst ``None``)."""
        if self.cat_client is not None:
            return self.cat_client
        parsed = parse_rig(self.cfg.rig)
        if parsed is None:
            return None
        self.cat_client = RigctldClient(parsed[0], parsed[1])
        return self.cat_client

    def _read_cat(self, warn: bool = True):
        """Frequenz und Mode lesen; bei Fehler ``(None, None)``."""
        client = self._get_cat_client()
        if client is None:
            if warn and not self._cat_warned:
                self._cat_warned = True
                self._announce(
                    f"{self.name}: modem = auto needs rig = host:port "
                    f"(rigctld); no modem selected", "warn")
            return None, None
        try:
            state = getattr(client, "read_state", None)
            if callable(state):
                # Frequenz und Mode in einer Verbindung/Abfrage: keine
                # Mischung aus zwei Zeitpunkten (CAT-Anzeige).
                freq, mode = state()
            else:
                freq = client.frequency()
                mode, _passband = client.mode()
        except CatError:
            if warn and not self._cat_warned:
                self._cat_warned = True
                self._announce(
                    f"{self.name}: CAT not reachable ({self.cfg.rig}); "
                    f"keeping {self.effective_modem}", "warn")
            return None, None
        if self._cat_warned:
            self._cat_warned = False
            self._announce(f"{self.name}: CAT reachable again "
                           f"({self.cfg.rig})", "info")
        # Beide Werte stammen aus derselben Abfrage und werden gemeinsam
        # angezeigt (nie "7.074 MHz FM-D" aus zwei Zeitpunkten).
        self._remember_cat(freq, mode)
        return freq, mode

    def _announce(self, text: str, tag: str = "info") -> None:
        """Meldung im Fenster und als SYS-Zeile im Monitor."""
        app = self.app
        if app is None:
            return
        app.system(text, tag)
        monitor = getattr(app, "_log_monitor", None)
        if callable(monitor):
            try:
                monitor("SYS", None, error=text)
            except Exception:
                pass

    def _warn_unknown(self, freq: int, mode: str) -> None:
        """Einmal je neuem unbekannten Zustand warnen, Modem bleibt stehen."""
        key = (int(freq), (mode or "").upper())
        if key == self._cat_unknown_key:
            return
        self._cat_unknown_key = key
        self._announce(
            f"{self.name}: {freq / 1_000_000:.3f} MHz {mode or '?'} -> "
            f"no modem (unknown band/mode); keeping {self.effective_modem}",
            "warn")

    def _announce_switch(self, target: str, freq: Optional[int],
                         mode: str) -> None:
        label = "Mercury" if target == "mercury" else "Direwolf"
        if freq is None:
            text = f"{self.name}: modem -> {label}"
        else:
            text = (f"{self.name}: {freq / 1_000_000:.3f} MHz "
                    f"{mode or '?'} -> {label}")
        self._announce(text, "info")

    def _start_cat_thread(self) -> None:
        self._cat_stop.clear()
        self._cat_thread = threading.Thread(
            target=self._cat_loop, name=f"cat-{self.name}", daemon=True)
        self._cat_thread.start()

    def _stop_cat_thread(self) -> None:
        self._cat_stop.set()
        thread = self._cat_thread
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=2.0)
        self._cat_thread = None

    def _cat_loop(self) -> None:
        while not self._cat_stop.is_set():
            try:
                self._cat_poll_once()
            except Exception as exc:
                if self.app is not None and getattr(self.app, "log", None):
                    self.app.log.exception("CAT poll failed: %s", exc)
            try:
                delay = max(0.01, float(self.cfg.cat_poll))
            except (TypeError, ValueError):
                delay = 5.0
            if self._cat_stop.wait(delay):
                return

    def _cat_poll_once(self) -> None:
        """Eine CAT-Abfrage und ggf. ein Modemwechsel mit Stabilitaetszeit."""
        with self._cat_decision_lock:
            self._cat_poll_locked()

    def _cat_poll_locked(self) -> None:
        if not self.running:
            return
        freq, mode = self._read_cat(warn=True)
        if freq is not None:
            self.last_freq = freq
            self.last_mode = mode or ""
        if self.cat_fixed is not None:
            # Handbetrieb: CAT wird nur angezeigt, nicht ausgewertet.
            desired: Optional[str] = self.cat_fixed
        else:
            if freq is None:
                # Ohne gueltige Abfrage ist das Ziel nicht mehr als stabil
                # anzusehen; nach der Rueckkehr laeuft cat_settle neu.
                self._cat_candidate = None
                return
            desired = choose_modem(freq, mode)
            if desired is None:
                # Unbekanntes Band/Mode: wie bisher nur warnen, keine Sperre.
                self._cat_candidate = None
                self._release_tx_hold()
                self._warn_unknown(freq, mode)
                return
            self._cat_unknown_key = None
        if desired == self.effective_modem:
            # Frequenz passt (wieder) zum laufenden Modem: Sperre aufheben,
            # ein laufender Link setzt mit seinen Wiederholungen fort.
            self._cat_candidate = None
            self._cat_pending_notice = None
            self._release_tx_hold()
            return
        # Das CAT-Ziel passt nicht zum laufenden Modem: sofort keine Frames
        # mehr senden (auch nicht das DISC der alten Verbindung auf dem
        # falschen Band).
        self._hold_transmit()
        now = time.monotonic()
        if self._cat_candidate != desired:
            self._cat_candidate = desired
            self._cat_candidate_since = now
        try:
            settle = max(0.0, float(self.cfg.cat_settle))
        except (TypeError, ValueError):
            settle = 10.0
        if now - self._cat_candidate_since < settle:
            return
        # Abweichung stabil: bestehende Verbindung lokal ohne DISC beenden,
        # Uebertragungen abbrechen, dann umschalten.  Die Sperre "nie bei
        # Verbindung umschalten" gilt hier nicht, weil die Verbindung auf dem
        # alten Band nicht mehr besteht (der Transceiver steht schon woanders).
        self._drop_for_band_change()
        if self._switch_modem(desired, freq, mode or "",
                              ignore_activity=True):
            self._cat_candidate = None
            self._cat_pending_notice = None
            self._release_tx_hold()

    def set_cat_mode(self, mode: str) -> bool:
        """Handbetrieb: ``auto`` | ``mercury`` | ``direwolf`` (Phase 4)."""
        with self._cat_decision_lock:
            return self._set_cat_mode_locked(mode)

    def _set_cat_mode_locked(self, mode: str) -> bool:
        mode = (mode or "").strip().lower()
        if mode not in ("auto", "mercury", "direwolf"):
            return False
        forced = self.forced_modem()
        if forced and mode != forced:
            # --modem sperrt die Betriebsart fuer diesen Lauf.
            return False
        if mode == "auto":
            self.cat_fixed = None
            self._cat_candidate = None
            self._cat_pending_notice = None
            if self.running and self.cfg.modem == "auto":
                self._cat_poll_once()
            return True
        self.cat_fixed = mode
        self._cat_unknown_key = None
        if not self.running:
            return True
        if self.effective_modem == mode:
            self._cat_candidate = None
            self._cat_pending_notice = None
            return True
        # Ein ausdruecklicher Befehl wartet nicht auf cat_settle, aber auf
        # dieselben Belegt-Sperren wie die Automatik.
        if self._switch_modem(mode, self.last_freq, self.last_mode):
            self._cat_candidate = None
            self._cat_pending_notice = None
        else:
            try:
                settle = max(0.0, float(self.cfg.cat_settle))
            except (TypeError, ValueError):
                settle = 10.0
            self._cat_candidate = mode
            self._cat_candidate_since = time.monotonic() - settle
        return True

    # -- Umschalten -----------------------------------------------------
    def _switch_block_reason(self, ignore_activity: bool = False) -> Optional[str]:
        """Grund, warum jetzt nicht umgeschaltet werden darf (None = frei).

        ``ignore_activity`` gilt nach einem stabilen Bandwechsel: Verbindungen
        und Uebertragungen wurden lokal bereits abgebrochen, ihre Sperren
        duerfen den Wechsel nicht mehr verhindern.  PTT und ein belegter
        Port bleiben Sperren.  Alle Slots werden beruecksichtigt (Phase 6)."""
        for slot in self.slots:
            if slot.busy:
                return "port busy"
        try:
            if bool(getattr(self.transport, "ptt", False)):
                return "PTT"
        except Exception:
            pass
        if ignore_activity:
            return None
        for slot in self.slots:
            link = slot.link
            if link is not None and bool(getattr(link, "connected", False)):
                return "connection"
        for slot in self.slots:
            link = slot.link
            pending = getattr(link, "pending_frames", None) if link else None
            try:
                if callable(pending) and int(pending()) > 0:
                    return "pending frames"
            except Exception:
                pass
        try:
            if self.backlog_bytes() > 0:
                return "backlog"
        except Exception:
            pass
        for slot in self.slots:
            session = slot.session
            if session is None:
                continue
            if session.file_sender is not None:
                return "file transfer"
            receiver = session.file_receiver
            if receiver is not None:
                try:
                    if receiver.ids():
                        return "file transfer"
                except Exception:
                    pass
            if (session.smtp_client is not None
                    or session.smtp_server is not None
                    or getattr(session, "mode", "") in
                    ("smtp-client", "smtp-server")):
                return "SMTP session"
        return None

    def _notify_pending(self, target: str) -> None:
        if self._cat_pending_notice == target:
            return
        self._cat_pending_notice = target
        self._announce(f"{self.name}: band change to {target} pending "
                       f"(port busy)", "info")

    def _switch_modem(self, target: str, freq: Optional[int] = None,
                      mode: str = "", ignore_activity: bool = False) -> bool:
        """Altes Modem vollstaendig beenden, dann das neue starten."""
        target = (target or "").strip().lower()
        if target not in ("mercury", "direwolf"):
            return False
        with self._switch_lock:
            if target == self.effective_modem:
                return True
            if not self.running or getattr(self.app, "quit_requested", False):
                return False
            reason = self._switch_block_reason(ignore_activity)
            if reason:
                self._notify_pending(target)
                return False
            self._shutdown_modem(self.modem_proc, grace=False, clear=True)
            if getattr(self.app, "quit_requested", False):
                return False
            self._activate_modem(target)
            self._announce_switch(target, freq, mode)
            return True

    def _shutdown_modem(self, proc, grace: bool = True,
                        clear: bool = False, immediate: bool = False) -> bool:
        """Link, Transport und einen selbst gestarteten Prozess beenden.

        ``proc`` wird beendet und sein Ende abgewartet, bevor der Aufrufer
        ein neues Modem startet (Soundkarte).  ``clear`` entfernt danach die
        alten Objekte am Port (Umschalten); beim normalen Stopp bleiben sie
        wie bisher erhalten.
        """
        app = self.app
        stopping_modem = proc is not None
        if stopping_modem and not immediate:
            self._await_send_idle()
        had_link = False
        if not immediate:
            for slot in self.slots:
                if slot.link is not None:
                    had_link |= bool(getattr(slot.link, "connected", False))
                    slot.link.close()
        if not immediate and not stopping_modem and had_link:
            # Fremdes/gemeinsames Modem (z. B. Direwolf einer anderen
            # Instanz): den DISC wenigstens noch an das Modem uebergeben,
            # bevor der Transport schliesst (live 27.11.: beim Beenden ging
            # kein DISC hinaus, die Gegenstelle hielt die Verbindung).
            self._await_transport_flush()
        if stopping_modem and not immediate:
            # Der DISC liegt jetzt erst in der Sendeschlange von
            # Transport/Modem: erneut abwarten und nachlaufen lassen, bevor
            # der Prozess beendet wird.
            self._await_send_idle()
            if grace:
                self._await_modem_grace()
                # Erst nach dem Ende der eigenen Aussendung beenden (DISC,
                # TXDELAY, TXTAIL), nie mitten in einer Sendung.
                self._await_channel_idle()
        end_session = getattr(app, "_end_transport_session", None)
        if not immediate and callable(end_session):
            end_session(self.transport)
        done = True
        try:
            if self.beacon_kiss:
                self.beacon_kiss.stop()
                self.beacon_kiss = None
            if self.transport:
                if immediate and callable(getattr(self.transport, "abort_peer", None)):
                    self.transport.stop(abort=True)
                else:
                    self.transport.stop()
        finally:
            if proc is not None:
                # SIGINT gibt Direwolf Gelegenheit, seine PTT freizugeben.
                done = self._stop_modem_process(
                    proc, prefer_sigint=self.effective_modem == "direwolf"
                    or self.cfg.modem == "direwolf", timeout=1.0 if immediate else 3.0)
                ptt_released = self._release_hf_ptt(timeout=0.5 if immediate else 2.0)
                cm108_released = self._release_cm108_ptt()
                done = done and ptt_released and cm108_released
            self.modem_proc = None
            if self.job_handle is not None:
                ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.job_handle))
                self.job_handle = None
        if immediate:
            for slot in self.slots:
                if slot.link is not None:
                    try:
                        slot.link.force_disconnect("GNOS stopped")
                    finally:
                        slot.link.close()
        if clear:
            for slot in self.slots:
                slot.link = None
            self.transport = None
            self.beacon_kiss = None
        return done

    def _release_hf_ptt(self, timeout: float = 2.0) -> bool:
        """Kurzwellen-PTT ueber rigctld loslassen.

        Befund CSL 10.12.2026: Mercury wurde beim Neustart mitten in einer
        Aussendung beendet, der Sender blieb getastet.  Aufruf nach dem Ende
        des Modems und vor dem Start (falls das Ende hart war).
        """
        if self.cfg.modem not in ("mercury", "auto"):
            return True
        parsed = parse_rig(self.cfg.rig) if self.cfg.rig else None
        if not parsed:
            return True
        try:
            response = RigctldClient(*parsed, timeout=timeout)._request("T 0")
            if response != ["RPRT 0"]:
                raise CatError(f"PTT off: {response}")
            return True
        except CatError as exc:
            if getattr(self.app, "log", None):
                self.app.log.warning("%s: could not confirm PTT off: %s", self.name, exc)
            return False

    # -- CM108-PTT (GPIO ueber /dev/hidrawN) -----------------------------
    def _direwolf_conf_path(self) -> Optional[Path]:
        """Pfad der direwolf.conf des aktiven Ports, sonst ``None``."""
        app = getattr(self, "app", None)
        cfg = getattr(app, "cfg", None) if app is not None else None
        if cfg is None:
            return None
        from . import stationsetup
        try:
            return stationsetup.resolve_direwolf_path(cfg)
        except Exception:
            return None

    def _read_cm108_ptt(self, path: Path) -> dict:
        """``{usb_path, hid_device, gpio}`` aus der direwolf.conf (leer ohne CM108)."""
        info = {"usb_path": "", "hid_device": "", "gpio": ""}
        if not path or not path.is_file():
            return info
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return info
        for raw in lines:
            s = raw.strip()
            m = re.match(r"^#\s*GNOS-CM108\s+usb=(\S+)\s*$", s)
            if m:
                info["usb_path"] = m.group(1)
                continue
            if s.upper().startswith("PTT CM108"):
                from . import stationsetup
                parts = stationsetup._cm108_from_value(s)
                info["hid_device"] = parts["hid_device"]
                info["gpio"] = parts["gpio"]
        return info

    def _owns_running_direwolf(self) -> bool:
        """``True``, wenn GNOS einen eigenen Direwolf-Prozess am Laufen hat."""
        proc = getattr(self, "modem_proc", None)
        if proc is None:
            return False
        poll = getattr(proc, "poll", None)
        if not callable(poll):
            return True
        try:
            return poll() is None
        except Exception:
            return True

    def _cm108_ptt_off(self, hid: str, gpio: str) -> bool:
        """CM108-PTT-GPIO best effort auf "aus" setzen (Fehler nur loggen)."""
        from . import hwdetect
        try:
            g = int(gpio)
        except (TypeError, ValueError):
            g = 3
        try:
            hwdetect.cm108_ptt_write(hid, g, 0)
            return True
        except OSError as exc:
            if getattr(self.app, "log", None):
                self.app.log.warning("%s: could not release CM108 PTT %s: %s",
                                     self.name, hid, exc)
            return False

    def _rewrite_cm108_device(self, path: Path, old_device: str,
                              new_device: str) -> bool:
        """Ersetzt das hidraw-Geraet in der ``PTT CM108``-Zeile (nur diese Zeile)."""
        from . import stationsetup
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        except OSError:
            return False
        changed = False
        out: list[str] = []
        for line in lines:
            if (not changed and old_device in line
                    and line.lstrip().upper().startswith("PTT CM108")):
                out.append(line.replace(old_device, new_device, 1))
                changed = True
            else:
                out.append(line)
        if not changed:
            return False
        stationsetup._atomic_write(path, "".join(out))
        return True

    def _prepare_cm108_ptt(self) -> None:
        """Vor dem Direwolf-Start: Geraetename stabilisieren, PTT sicher aus."""
        if getattr(self, "_cm108_prepared", False):
            return
        self._cm108_prepared = True
        if not self.cfg.autostart or self.cfg.modem not in ("direwolf", "ax25", "auto"):
            return
        path = self._direwolf_conf_path()
        if not path or not path.is_file():
            return
        info = self._read_cm108_ptt(path)
        if not info["hid_device"]:
            return
        # Linux: stabiles Geraet wiederfinden, wenn das hidraw umbenannt wurde
        if not sys.platform.startswith("win") and info["usb_path"]:
            from . import hwdetect
            current = hwdetect.resolve_hidraw(info["usb_path"])
            if current and current != info["hid_device"]:
                if self._rewrite_cm108_device(path, info["hid_device"], current):
                    if getattr(self.app, "log", None):
                        self.app.log.info("CM108 PTT device moved from %s to %s",
                                          info["hid_device"], current)
                    info["hid_device"] = current
            elif not current:
                if getattr(self.app, "log", None):
                    self.app.log.warning("CM108 PTT device for usb=%s not found",
                                         info["usb_path"])
        # Punkt 4: PTT vor dem Start aus (nur wenn kein GNOS-Direwolf laeuft)
        if not self._owns_running_direwolf():
            self._cm108_ptt_off(info["hid_device"], info["gpio"])

    def _release_cm108_ptt(self) -> bool:
        """CM108-PTT nach dem Direwolf-Stopp sicher aus (best effort)."""
        if self.cfg.modem not in ("direwolf", "ax25", "auto"):
            return True
        if self._owns_running_direwolf():
            return False
        path = self._direwolf_conf_path()
        if not path or not path.is_file():
            return True
        info = self._read_cm108_ptt(path)
        if not info["hid_device"]:
            return True
        return self._cm108_ptt_off(info["hid_device"], info["gpio"])

    TRANSPORT_FLUSH_TIMEOUT = 3.0

    def _await_transport_flush(self) -> None:
        """Warten, bis die Sendeschlange des Transports an das Modem ging.

        Kurz begrenzt (``TRANSPORT_FLUSH_TIMEOUT``); unquittierte I-Frames
        werden hier nicht abgewartet, nur die Uebergabe (z. B. ein DISC).
        """
        transport = self.__dict__.get("transport")
        sendq = getattr(transport, "_sendq", None)
        connected = getattr(transport, "is_connected", None)
        if sendq is None or not hasattr(sendq, "qsize"):
            return
        deadline = time.time() + self.TRANSPORT_FLUSH_TIMEOUT
        while time.time() < deadline and not getattr(self.app, "quit_requested", False):
            try:
                if callable(connected) and not connected():
                    return
                if sendq.qsize() <= 0:
                    break
            except Exception:
                return
            time.sleep(0.05)
        # Der Sende-Thread hat den Rahmen evtl. gerade aus der Schlange
        # genommen, aber noch nicht geschrieben.
        time.sleep(0.2)

    def _await_send_idle(self) -> None:
        """Offene Sendungen vor dem Beenden des Modems abwarten (Hoechstzeit)."""
        pending_links = [slot.link for slot in self.slots if slot.link is not None]
        if not pending_links:
            return
        deadline = time.time() + max(0.0, self.modem_stop_timeout)
        while time.time() < deadline and not getattr(self.app, "quit_requested", False):
            in_flight = 0
            for link in pending_links:
                pending = getattr(link, "pending_frames", None)
                if callable(pending):
                    try:
                        in_flight += int(pending())
                    except Exception:
                        pass
            # Noch nicht an das Modem uebergebene Rahmen (Sendeschlange), nur
            # solange der Transport ueberhaupt verbunden ist.
            sendq = getattr(self.transport, "_sendq", None)
            try:
                connected = getattr(self.transport, "is_connected", None)
                if (sendq is not None and hasattr(sendq, "qsize")
                        and (not callable(connected) or connected())):
                    in_flight += int(sendq.qsize())
            except Exception:
                pass
            ptt = bool(getattr(self.transport, "ptt", False))
            if in_flight <= 0 and not ptt:
                return
            time.sleep(0.1)

    MODEM_AIRTIME_WAIT_MAX = 10.0

    def _await_channel_idle(self) -> None:
        """Warten, bis die geschaetzte eigene Sendezeit vorbei ist.

        Grundlage ist der geteilte ``Ax25Channel`` (Sendezeit aller Links
        dieses Ports inkl. TXDELAY); hoechstens ``MODEM_AIRTIME_WAIT_MAX``.
        """
        channel = self.__dict__.get("channel")
        busy_until = getattr(channel, "busy_until", None)
        if not callable(busy_until):
            return
        deadline = time.time() + self.MODEM_AIRTIME_WAIT_MAX
        while time.time() < deadline and not getattr(self.app, "quit_requested", False):
            try:
                if busy_until() <= time.time():
                    return
            except Exception:
                return
            time.sleep(0.1)

    @staticmethod
    def _stop_modem_process(proc, prefer_sigint: bool = True,
                            timeout: float = 3.0) -> bool:
        """Modemprozess so beenden, dass er seine PTT loslaesst.

        Live 27.11. (CSL, Direwolf 1.7, ``PTT RIG`` ueber rigctld): nach
        ``terminate()`` (SIGTERM) blieb die PTT des IC-7100 stehen - Traeger
        ohne Modulation, bis sie von Hand abgeschaltet wurde.  Direwolf raeumt
        die PTT bei SIGINT auf (Strg+C).  Daher unter POSIX fuer Direwolf
        zuerst SIGINT, dann SIGTERM, dann SIGKILL.  Unter Windows gibt das
        System DTR/RTS mit dem Prozess frei.
        """
        import signal as _signal

        def alive() -> bool:
            poll = getattr(proc, "poll", None)
            if not callable(poll):
                return True
            try:
                return poll() is None
            except Exception:
                return True

        steps = []
        if (prefer_sigint and not sys.platform.startswith("win")
                and callable(getattr(proc, "send_signal", None))):
            steps.append(lambda: proc.send_signal(_signal.SIGINT))
        if callable(getattr(proc, "terminate", None)):
            steps.append(proc.terminate)
        if callable(getattr(proc, "kill", None)):
            steps.append(proc.kill)
        for step in steps:
            if not alive():
                return True
            try:
                step()
            except Exception:
                continue
            try:
                proc.wait(timeout=timeout)
                return True
            except Exception:
                continue
        return not alive()

    def _await_modem_grace(self) -> None:
        """Nachlaufzeit nach dem DISC, bevor das Modem beendet wird.

        Direwolf schickt den DISC erst nach der Nachlaufzeit wirklich auf
        die Luft; ein sofortiges ``terminate()`` schneidet ihn ab.  ``0``
        schaltet die Wartezeit ab (Tests).
        """
        if self.modem_stop_grace > 0:
            time.sleep(self.modem_stop_grace)

    def stop(self, immediate: bool = False) -> bool:
        """Link, Transport und ein selbst gestartetes Modem beenden.

        Reihenfolge wie bisher in ``GnosApp.stop()``: Link schliessen,
        ARQ-Sitzung beenden, Broadcast-KISS, Transport, Modem-Prozess.
        Beim normalen Stopp werden offene Frames (und PTT) bis zu
        ``modem_stop_timeout`` abgewartet, dann ``terminate()``, danach
        ``kill()``.  Nach ``link.close()`` (DISC) wird erneut gewartet und
        ``modem_stop_grace`` Sekunden nachgelaufen, damit der DISC noch aus
        dem Sendepuffer des Modems geht.
        """
        app = self.app
        if immediate:
            self.running = False
            self._cat_stop.set()
        elif self.cfg.modem == "auto":
            # Erst den CAT-Thread anhalten; er darf nicht mitten im Stopp
            # noch ein Modem umschalten.
            self._stop_cat_thread()
        with self._switch_lock:
            with self._lock:
                proc = self.modem_proc
                if proc is None and self.cfg.modem == "mercury":
                    # Klassischer Mercury-Autostart aus GnosApp.
                    proc = getattr(app, "_mercury_proc", None)
                done = self._shutdown_modem(proc, grace=True, clear=False,
                                            immediate=immediate)
                self.running = False
                return done

    # -- Anzeige --------------------------------------------------------
    def backlog_bytes(self) -> int:
        """Noch nicht gesendete Bytes dieses Ports (Cross-Convers, 3.7).

        AX.25: Bytes in der Sendeschlange und in unquittierten I-Frames
        (``Ax25Link`` fuehrt beides als Liste), Summe aller Links (Phase 6).
        Mercury/VARA: die vorhandene Pufferangabe des Links bzw. Transports,
        sonst 0.  Es wird nur abgelesen, ohne die Link-Sperre zu nehmen
        (kein Warten hinter einem laufenden Senden).
        """
        total = 0
        for slot in self.slots:
            link = slot.link
            if link is None:
                continue
            try:
                total += self._ax25_backlog(link)
            except Exception:
                pass
        if total:
            return total
        for slot in self.slots:
            link = slot.link
            if link is None:
                continue
            buffer_bytes = getattr(link, "buffer_bytes", None)
            if callable(buffer_bytes):
                try:
                    total += max(0, int(buffer_bytes() or 0))
                except Exception:
                    pass
        if total:
            return total
        backlog = getattr(self.transport, "tx_backlog_bytes", None)
        if callable(backlog):
            try:
                return max(0, int(backlog() or 0))
            except Exception:
                return 0
        return 0

    @staticmethod
    def _ax25_backlog(link) -> int:
        """Bytes in ``_sendq`` und ``_unacked`` eines ``Ax25Link``.

        Die Listen werden ohne Link-Sperre kopiert: das Ablesen soll nie
        hinter einem laufenden Senden warten (Cross-Convers, 3.7).
        """
        sendq = getattr(link, "_sendq", None)
        unacked = getattr(link, "_unacked", None)
        if not isinstance(sendq, list) or not isinstance(unacked, list):
            return 0
        total = sum(len(item) for item in list(sendq))
        for entry in list(unacked):
            data = entry.get("data", b"") if isinstance(entry, dict) else b""
            total += len(data)
        return total

    # -- DCD / Kanal belegt --------------------------------------------
    def set_dcd(self, value: str, announce: bool = True) -> None:
        """Kanalstatus setzen und beim Wechsel eine SYS-Monitorzeile schreiben.

        ``unknown`` ist der Ausgangswert; Direwolf meldet ueber KISS kein DCD
        und bleibt deshalb dort (CSMA macht Direwolf selbst).
        """
        value = (value or "").strip().lower()
        if value not in ("unknown", "free", "busy"):
            return
        with self._dcd_cond:
            if value == self.dcd:
                return
            self.dcd = value
            self.dcd_changed = time.time()
            self._dcd_cond.notify_all()
        if announce and value in ("free", "busy"):
            app = self.app
            monitor = getattr(app, "_log_monitor", None)
            if callable(monitor):
                try:
                    monitor("SYS", None,
                            error=f"{self.name}: channel {value}")
                except Exception:
                    pass

    def wait_free_channel(self, timeout=None) -> bool:
        """Auf ``free`` warten, hoechstens ``timeout`` Sekunden.

        ``None`` nimmt ``[port:<name>] dcd_max_wait``.  ``0`` wartet nicht.
        Rueckgabe ``True``, wenn der Kanal frei ist (oder nie belegt war).
        """
        if timeout is None:
            timeout = self.cfg.dcd_max_wait
        try:
            timeout = max(0.0, float(timeout))
        except (TypeError, ValueError):
            timeout = 0.0
        if self.dcd != "busy" or timeout <= 0:
            return self.dcd != "busy"
        deadline = time.monotonic() + timeout
        with self._dcd_cond:
            while self.dcd == "busy":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._dcd_cond.wait(min(remaining, 0.2))
            return self.dcd != "busy"

    @staticmethod
    def _kiss_units(raw, per_10ms: bool) -> Optional[int]:
        """KISS-Wert pruefen und auf 0..255 begrenzen (leer = ``None``)."""
        text = "" if raw is None else str(raw).strip()
        if not text:
            return None
        try:
            value = float(text)
        except (TypeError, ValueError):
            return None
        if per_10ms:
            value /= 10.0
        try:
            units = int(round(value))
        except (ValueError, OverflowError):
            return None
        if units < 0:
            units = 0
        elif units > 255:
            units = 255
        return units

    # Nach einer Ablehnung seltener neu verbinden (falscher Schluessel)
    HAMNET_REJECT_DELAY = 60.0

    def _hamnet_login(self) -> bool:
        """Anmelderahmen an den HAMNET-Server, mit HMAC, wenn ein Schluessel
        gesetzt ist und der Server eine Nonce schickt."""
        from . import __version__
        from .hamnet import auth_code, id_frame, parse_nonce
        call = self.app.cfg.local_call
        nonce = parse_nonce(getattr(self.transport, "greeting", ""))
        secret = (getattr(self.cfg, "secret", "") or "").strip()
        auth = auth_code(secret, nonce, call) if (secret and nonce) else ""
        try:
            return bool(self.transport.send_ax25(id_frame(call, __version__, auth)))
        except Exception:
            return False

    # Zustand der Anmeldung beim HAMNET-Server: "" (offen), "ok", "refused"
    hamnet_login = ""
    hamnet_error = ""

    def _start_hamnet_client(self, host: str, kiss_port: int) -> None:
        """KissClient fuer einen HAMNET-Client-Port bauen (ohne start).

        Fuer ``modem = hamnet`` mit Schluessel; der Aufrufer startet den
        Transport ueber ``start()`` bzw. meldet die Uebergabe per system()."""
        from .kiss import KissClient
        app = self.app
        self.transport = KissClient(
            host=host,
            port=kiss_port,
            on_packet=self.callback(app.on_transport_packet,
                                    keyword="radio_port"),
            on_status=self.callback(app.on_kiss_status),
            reconnect_delay=app.cfg.getfloat("mercury", "reconnect_delay", 5.0),
            logger=app.log,
            on_line=self._hamnet_line,
        )

    def _update_link_transports(self) -> None:
        """Transport-Referenz der Links an ``self.transport`` angleichen.

        Beim nachtraeglichen Setzen/Entfernen des Schluessels halten die
        bereits gebauten Links noch den alten (leeren bzw. gestoppten)
        Transport; ohne dieses Nachziehen gingen SABM/UI ins Leere."""
        for slot in self.slots:
            link = slot.link
            if link is not None:
                link.transport = self.transport

    def set_hamnet_secret(self, secret: str) -> None:
        """Eigenen Schluessel im Betrieb setzen/entfernen und sofort umschalten.

        Ohne Schluessel baut der Port keine TCP-Verbindung auf ("idle: no
        key").  Wird ein Schluessel gesetzt, entsteht der KissClient und
        verbindet sofort; wird er entfernt, trennt der Port und geht zurueck
        auf "no key"."""
        secret = (secret or "").strip()
        self.cfg.secret = secret
        self._hamnet_last_err = ""
        self.hamnet_login = ""
        self.hamnet_error = ""
        if self.cfg.modem != "hamnet":
            return
        if not secret:
            # Schluessel entfernt: Verbindung trennen, zurueck auf "no key".
            transport = self.transport
            if transport is not None:
                try:
                    transport.stop()
                except Exception:
                    pass
                self.transport = None
                self._update_link_transports()
            return
        # Schluessel gesetzt: KissClient ggf. nachholen und sofort verbinden.
        if self.transport is None:
            from .hamnet import DEFAULT_PORT
            kiss_port = self.cfg.kiss_port or DEFAULT_PORT
            self._start_hamnet_client(self.cfg.host, kiss_port)
            self._install_tx_guard()
            self.transport.start()
            self._update_link_transports()
            self.app.system(f"Transport: HAMNET {self.cfg.host}:{kiss_port} "
                            f"(port {self.name})")
            return
        transport = self.transport
        if hasattr(transport, "reconnect_delay"):
            transport.reconnect_delay = self.app.cfg.getfloat("mercury", "reconnect_delay", 5.0)
        reconnect = getattr(transport, "reconnect", None)
        if callable(reconnect):
            reconnect()

    def _hamnet_line(self, line: str) -> None:
        """Textzeilen des HAMNET-Servers (Reader-Thread des KissClient)."""
        from .hamnet import (
            ERR_PREFIX, GREETING_PREFIX, OK_PREFIX,
            parse_greeting, parse_greeting_version,
        )
        transport = self.transport
        greeting_text = getattr(transport, "greeting", "")
        srv_call = parse_greeting(greeting_text)
        server = srv_call or self.cfg.host
        srv_ver = parse_greeting_version(greeting_text)
        if srv_call and srv_ver:
            self.app.mheard.set_version(srv_call, srv_ver)
        if line.startswith(ERR_PREFIX):
            why = line[len(ERR_PREFIX):].strip() or "refused"
            self.hamnet_login = "refused"
            self.hamnet_error = why
            text = f"login refused by {server}: {why}"
            if "authentication" in why:
                text += f" - check 'secret' in [port:{self.name}]"
            if hasattr(transport, "reconnect_delay"):
                transport.reconnect_delay = max(transport.reconnect_delay,
                                                self.HAMNET_REJECT_DELAY)
            if text != getattr(self, "_hamnet_last_err", ""):
                self._hamnet_last_err = text
                if self.app.log:
                    self.app.log.warning("HAMNET: %s", text)
                self.app.on_kiss_status("hamnet", text, port=self)
        elif line.startswith(OK_PREFIX):
            if getattr(self, "_hamnet_last_err", "") and hasattr(transport, "reconnect_delay"):
                transport.reconnect_delay = self.app.cfg.getfloat(
                    "mercury", "reconnect_delay", 5.0)
            self._hamnet_last_err = ""
            self.hamnet_login = "ok"
            self.hamnet_error = ""
            self.app.on_kiss_status("hamnet", f"logged in at {server}", port=self)
        elif line.startswith(GREETING_PREFIX):
            self.hamnet_login = ""
            self._hamnet_login()

    def send_kiss_params(self) -> bool:
        """Optionale KISS-Parameter nach jedem (Wieder-)Verbinden senden.

        Nur gesetzte Werte gehen als ``TXDELAY`` (0x01, 10-ms-Einheiten),
        ``PERSIST`` (0x02) und ``SLOTTIME`` (0x03, 10-ms-Einheiten) an den
        KISS-Client.  Leere Werte lassen Direwolfs eigene Konfiguration
        unberuehrt.
        """
        if self.cfg.modem == "hamnet":
            # HAMNET-Client: beim Server anmelden (UI an ID), statt KISS-Parameter.
            # Die Nonce steht in der Kennzeile; kommt sie erst spaeter, meldet
            # sich der Port in _hamnet_line an.
            if not getattr(self.transport, "greeting", ""):
                return True
            return self._hamnet_login()
        send = getattr(self.transport, "send_command", None)
        if not callable(send):
            return False
        sent = False
        for cmd, key, per_10ms in (
            (CMD_TXDELAY, "kiss_txdelay", True),
            (CMD_PERSIST, "kiss_persist", False),
            (CMD_SLOTTIME, "kiss_slottime", True),
        ):
            units = self._kiss_units(getattr(self.cfg, key, ""), per_10ms)
            if units is None:
                continue
            try:
                if send(cmd, bytes([units])):
                    sent = True
            except Exception:
                continue
        if sent:
            self._ukw_kiss_state = None
        return sent

    def _base_kiss_backoff(self) -> tuple[int, int]:
        """Liefert die Basiswerte (SLOTTIME in 10-ms-Einheiten, PERSIST) dieses Ports."""
        cached = getattr(self, "_ukw_kiss_base", None)
        if isinstance(cached, tuple) and len(cached) == 2:
            return cached
        slottime = self._kiss_units(getattr(self.cfg, "kiss_slottime", ""), True)
        persist = self._kiss_units(getattr(self.cfg, "kiss_persist", ""), False)
        if slottime is None or persist is None:
            cmd = str(getattr(self.cfg, "command", "") or "")
            m = re.search(r'(?:^|\s)-c\s+(?:"([^"]+)"|(\S+))', cmd)
            conf_path = Path(m.group(1) or m.group(2)) if m else None
            if conf_path is None:
                log_path = getattr(getattr(self.app, "cfg", None), "log_path", None)
                if log_path:
                    conf_path = Path(log_path).parent.parent / "direwolf.conf"
            if conf_path and conf_path.is_file():
                try:
                    for raw_line in conf_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                        line = raw_line.split("#", 1)[0].strip()
                        parts = line.split()
                        if len(parts) >= 2:
                            key = parts[0].upper()
                            if key == "SLOTTIME" and slottime is None:
                                slottime = self._kiss_units(parts[1], False)
                            elif key == "PERSIST" and persist is None:
                                persist = self._kiss_units(parts[1], False)
                except OSError:
                    pass
        base = (slottime if slottime is not None else 20,
                persist if persist is not None else 35)
        self._ukw_kiss_base = base
        return base

    def apply_ukw_kiss_backoff(self, pace_ms: int) -> bool:
        """Passt SLOTTIME/PERSIST fuer UKW-Fairness per KISS an bzw. stellt Basis wieder her."""
        if getattr(self, "effective_modem", "") != "direwolf":
            return False
        send = getattr(self.transport, "send_command", None)
        if not callable(send):
            return False
        from . import ukw
        base_slot, base_persist = self._base_kiss_backoff()
        pace = max(0, int(pace_ms or 0))
        prev = getattr(self, "_ukw_kiss_state", None)
        if pace <= 0 and prev is None:
            return False
        target = ukw.compute_kiss_backoff(pace, base_slot, base_persist)
        desired_state = None if pace <= 0 else target
        if prev == target and pace > 0:
            return False
        ok = False
        try:
            if send(CMD_SLOTTIME, bytes([target[0]])):
                ok = True
            if send(CMD_PERSIST, bytes([target[1]])):
                ok = True
        except Exception:
            return False
        if ok:
            self._ukw_kiss_state = desired_state
            log = getattr(getattr(self, "app", None), "log", None)
            if log is not None:
                if pace > 0:
                    log.info(
                        "UKW fairness KISS %s: pace=%d ms -> SLOTTIME=%d PERSIST=%d",
                        self.name, pace, target[0], target[1],
                    )
                else:
                    log.info(
                        "UKW fairness KISS %s: reset -> SLOTTIME=%d PERSIST=%d",
                        self.name, target[0], target[1],
                    )
        return ok

    def dcd_status(self) -> str:
        """Kanalstatus fuer ``status``/``ports``: free, busy oder unknown."""
        return self.dcd

    def _hamnet_no_key(self) -> bool:
        """True, wenn dieser HAMNET-Client ohne Schluessel laeuft (kein TCP)."""
        return (self.cfg.modem == "hamnet"
                and not (getattr(self.cfg, "secret", "") or "").strip())

    def status_text(self) -> str:
        """Kurze Beschreibung fuer ``status``/``ports`` (Phase 3, 6).

        AX.25-Ports zeigen ``links N/M: DL1ABC-1, DL2XYZ``; Mercury hat
        genau einen Slot.  Ein HAMNET-Client ohne Schluessel zeigt
        ``idle: no key``.
        """
        active = self.active_links()
        if self._hamnet_no_key():
            state = "idle: no key"
        elif active:
            peers = ", ".join((l.peer_call or "?") for l in active)
            state = f"links {len(active)}/{self.max_links}: {peers}"
        else:
            state = f"links 0/{self.max_links}"
        flags = "busy" if any(s.busy for s in self.slots) else "free"
        if not self.running:
            flags += ", stopped"
        caps = ",".join(sorted(self.caps)) or "-"
        return (f"{self.name}: modem {self.modem_text()}/{self.link_mode} "
                f"{state} ({flags}, DCD: {self.dcd_status()}, caps {caps})")


def build_port(app: "GnosApp", cfg: PortConfig) -> RadioPort:
    """Erzeugt einen (noch nicht gestarteten) Port."""
    return RadioPort(app, cfg)
