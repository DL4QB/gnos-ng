"""Anwendungslogik von gnos-ng.

Verbindet AX.25-Link, KISS/Mercury, Mailbox, MHeard, SMTP und die
Terminal-UI.  Die UI ruft submit()/Key-Handler auf, alle Netzwerk-Callbacks
laufen in eigenen Threads und schreiben in thread-sichere Puffer.
"""

from __future__ import annotations

import configparser
import os
import queue
import shlex
import sys
import socket
import subprocess
import fnmatch
import json
import random
import re
import secrets
import signal
import threading
import time
import uuid
import zlib
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import ax25
from . import chat_files
from . import chat_voice
from . import backup
from . import blocklist
from . import bccheck
from . import mailroute
from . import platform_support
from .ax25 import Address, Frame
from .ax25 import SMTP_SSID
from .config import Config
from .files import FileReceiver, FileSender, ack_line, parse_ack_phase, b64d, b64e
from . import convers as convmod
from . import ip as ipmod
from .kiss import KissClient
from .link import MAX_DIGIS, Ax25Link, LinkState, fully_repeated
from .mercury_link import MercuryLink, MercuryLinkState
from .mail import MailStore, Message
from .mail_transfer import SendProgress, send_blocks
from .mailmonitor import MailMonitorLog
from .mheard import MheardEntry, MheardTable
from .convers_room import ConversRoomMixin
from .bcsync import (MAX_KEEP as BROADCAST_KEEP, SYNC_MARK,
                     BroadcastSyncMixin, prio_expired)
from .mheard_sync import MheardSyncMixin
from .imagesync import ImageSyncMixin
from .meshsync import MAX_KEEP as MESH_LIVE_KEEP, MeshSyncMixin
from .digipeat import PREFIX as DIGI_PREFIX, DigipeatMixin, repeated_by
from .bcadmin_mixin import BcAdminMixin
from .mailbox_box.mixin import MailboxMixin
from .mailgw.mixin import INTERNET_HINT_DE, INTERNET_HINT_EN, MailGatewayMixin
from .mailgw.address import gateway_sender_ok, gateway_subject
from .meshpromo import MeshPromoMixin
from .aprs.mixin import AprsMixin
from .rmesh.mixin import RMeshMixin
from .hourly import HourlyBroadcastMixin
from .web.mixin import WebMixin
from .stats import StatsMixin
from .notify import Notifier
from .ports import (DIREWOLF_KISS_PORT, LinkSlot, RadioPort, Session,
                    SlotEndpoint, build_port, caps_for_modem)
from .ports import _link_active as _port_link_active
from .smtp import SmtpClient, SmtpError, SmtpResult, SmtpServer
from .txguard import TransmitGate
from .startcheck import (StartCheckError, remove_instance_lock,
                         run_start_checks, write_instance_lock)
from .telnet import TelnetServer
from .util import human_age, now_hms
from .vara import VaraTransport

MAX_WINDOWS = 3
MAIL_CHUNK = 2048
MAX_MAIL_FRAME = 4096

# Betriebsarten einer Verbindung (pro Port-Session); command/compose/bbs
# bleiben global in der Oberflaeche.
CONNECTION_MODES = frozenset({"chat", "convers", "smtp-client", "smtp-server"})
# Eingabedialoge der Oberflaeche (nicht an eine Verbindung gebunden).
DIALOG_MODES = ("compose", "bbs")
# Fenster, die keinem Funk-Port gehoeren.
NON_RADIO_TRANSPORTS = frozenset({"mesh", "mesh_stream", "mesh_dm", "mheard", "mail", "review", "mailbox"})


@dataclass
class ViewEntry:
    """Ein Eintrag im mittleren Bereich (Gespräch oder Systemausgabe)."""
    kind: str            # "in" | "out" | "sys"
    text: str
    tag: str = "sys"
    sender: str = ""
    ts: float = field(default_factory=time.time)
    # Zustellstatus eigener Nachrichten (z. B. MeshCom-Ack); leer = keiner.
    status: str = ""
    # Kein Teilnehmer-Chat (System, Tabellen, Hilfe): Web zeigt Klartext
    # statt Sprechblase.
    plain: bool = False
    voice: Optional[dict] = None


@dataclass
class Window:
    index: int
    title: str
    target: Optional[str] = None
    lines: deque = field(default_factory=lambda: deque(maxlen=4000))
    scroll: int = 0
    history: list[str] = field(default_factory=list)
    hist_pos: int = 0
    readonly: bool = False
    newest_first: bool = False
    unread: int = 0
    # Monoton steigender Zaehler: bleibt auch korrekt, wenn die deque volle
    # 4000 Zeilen hat und neue Zeilen alte verdraengen.
    seq: int = 0
    # Vollstaendiges Rufzeichen inkl. SSID sowie Verbindungsstatus.
    full_call: str = ""
    status: str = "idle"          # idle | calling | incoming | connected | disconnected
    connected_at: Optional[float] = None
    # Zeitpunkt des letzten Statuswechsels (fuer Fristen im Link-Waechter).
    status_since: float = 0.0
    entries: deque = field(default_factory=lambda: deque(maxlen=4000))
    event: Optional[dict] = None
    # "hf" fuer klassische Chats, "mesh" fuer MeshCom-Chats (eigene Fenster).
    transport: str = "hf"
    last_activity: float = 0.0
    mesh_slot: int = 0
    # Portname fuer die Anzeige bei mehreren aktiven Ports (z. B. "vhf").
    port_prefix: str = ""
    # Schreib-Indikator: Gegenstelle schreibt (bis typing_until) bzw. wann
    # das eigene Signal zuletzt gesendet wurde.
    typing_until: float = 0.0
    typing_sent_at: float = 0.0
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @property
    def display_title(self) -> str:
        """Fenstertitel mit Port davor, wenn mehrere Ports aktiv sind."""
        prefix = self.port_prefix
        if prefix and not self.title.startswith(f"{prefix}:"):
            return f"{prefix}:{self.title}"
        return self.title

    def add(self, text: str, tag: str = "sys") -> None:
        with self._lock:
            self.lines.append((text, tag))
            self.entries.append(ViewEntry("sys", text, tag))
            self.seq += 1
            self.scroll = 0

    def add_chat(self, sender: str, text: str, own: bool = False,
                 plain: bool = False) -> ViewEntry:
        sender = "Me" if own else (sender or "?")
        entry = ViewEntry("out" if own else "in", text,
                          "tx" if own else "rx", sender, plain=plain)
        with self._lock:
            self.entries.append(entry)
            self.lines.append((f"{'Me' if own else sender}: {text}",
                               "tx" if own else "rx"))
            self.seq += 1
            self.scroll = 0
        return entry

    def add_voice(self, sender: str, voice: dict, own: bool = False) -> ViewEntry:
        text = f"Voice message ({voice['duration']:.1f} s)"
        sender = "Me" if own else (sender or "?")
        entry = ViewEntry("out" if own else "in", text, "tx" if own else "rx",
                          sender, voice=dict(voice, own=own))
        with self._lock:
            self.entries.append(entry)
            self.lines.append((f"{sender}: {text}", entry.tag))
            self.seq += 1
            self.scroll = 0
        return entry

    def set_entry_status(self, entry: ViewEntry, status: str) -> None:
        with self._lock:
            if entry.status != status:
                entry.status = status
                self.seq += 1

    def snapshot_entries(self) -> list[ViewEntry]:
        with self._lock:
            return list(self.entries)

    def snapshot_lines(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self.lines)

    def replace_lines(self, lines: list[tuple[str, str]]) -> None:
        with self._lock:
            self.lines.clear()
            self.lines.extend(lines)
            self.seq += 1

    def set_status(self, status: str, call: Optional[str] = None) -> None:
        if self.readonly:
            return
        with self._lock:
            if call:
                self.full_call = call.upper()
            if status != self.status:
                self.status_since = time.time()
            self.status = status
            self.connected_at = time.time() if status == "connected" else None

    def set_event(self, text: str, level: str = "info", detail: str = "") -> None:
        with self._lock:
            self.event = {"text": text, "level": level, "detail": detail,
                          "ts": time.time()}

    def clear_view(self) -> None:
        """Arbeitsflaeche leeren: Zeilen, Eintraege und Ereigniszeile werden
        geloescht.  Eingabeverlauf (``history``), Status und Kopfzeile
        bleiben."""
        with self._lock:
            self.lines.clear()
            self.entries.clear()
            self.event = None
            self.scroll = 0
            self.seq += 1

    def set_page(self, rows: list[tuple[str, str]]) -> None:
        """Inhalt vollstaendig ersetzen (Fenster "Pruefung")."""
        with self._lock:
            self.lines.clear()
            self.entries.clear()
            for text, tag in rows:
                self.lines.append((text, tag))
                self.entries.append(ViewEntry("sys", text, tag))
            self.seq += 1
            # Blaetterposition (PgUp/PgDn) bleibt bei einer Aktualisierung.

    def ensure_sep(self) -> None:
        """Leerzeile vor einem neuen Ausgabeblock, aber keine Doppelten."""
        with self._lock:
            if self.lines and self.lines[-1][0] and self.lines[-1][1] != "sep":
                self.lines.append(("", "sep"))
                self.entries.append(ViewEntry("sys", "", "sep"))
                self.seq += 1

    def update_call(self, call: str) -> None:
        """Gleiches Grundrufzeichen, andere SSID (DL4QB-3 -> DL4QB-2): Reiter
        und Prompt auf die aktuelle Gegenstelle setzen, Verlauf behalten."""
        if self.readonly or not call:
            return
        with self._lock:
            if self.full_call != call.upper():
                self.full_call = call.upper()
                self.title = self.full_call
                self.seq += 1

    def set_target(self, call: Optional[str]) -> None:
        if self.readonly:
            return
        new_target = call.upper().split("-")[0] if call else None
        with self._lock:
            if new_target != self.target:
                self.entries.clear()
                self.lines.clear()
                self.unread = 0
                self.event = None
                self.status = "idle"
                self.status_since = time.time()
                self.seq += 1
            self.full_call = call.upper() if call else ""
            self.target = new_target
            # Reiter mit vollem Rufzeichen (DL4QB-3 statt DL4QB): sonst bei
            # gleichem Grundrufzeichen wie die eigene Station missverstaendlich.
            self.title = self.full_call or f"G-Chat {self.index}"

    def release_call(self) -> None:
        """HF-Gegenstelle freigeben: Reiter zurueck auf den Grundzustand.

        Wird nach jedem Ende einer HF-Verbindung aufgerufen.  Der Verlauf
        bleibt lesbar; eine neue Gegenstelle raeumt das Fenster ueber
        ``set_target`` auf.  Dadurch steht das Fenster sofort wieder als
        freier Chatkanal ("Chat 1") zur Verfuegung.
        """
        if self.readonly:
            return
        with self._lock:
            self.target = None
            self.full_call = ""
            self.title = f"G-Chat {self.index}"
            self.status = "idle"
            self.status_since = time.time()
            self.connected_at = None
            self.event = None
            self.unread = 0
            self.seq += 1


@dataclass
class PendingInvite:
    id: str
    channel: str
    nick: str
    direction: str            # "in" | "out"
    origin: str = "hf"        # "hf" | "telnet"
    origin_channel: str = ""
    expires: float = 0.0


@dataclass
class ComposeState:
    stage: str  # to | subject | body
    to_call: str = ""
    subject: str = ""
    body: list[str] = field(default_factory=list)
    reply_to: Optional[int] = None
    # Modus nach Abschluss/Abbruch ("bbs", wenn aus der BBS heraus begonnen).
    return_mode: str = ""
    # Internet-Mail (mi): to_call ist dann die Mailadresse
    internet: bool = False
    # Weiterleitung: Betreff/Text sind vorbelegt, nach dem Empfaenger geht es
    # direkt zum Text (ohne erneute Betreffabfrage).
    prefilled: bool = False


def _gnos_version() -> str:
    from . import __version__
    return __version__


class MercurySmtpLink:
    """Kleiner Adapter: SMTP-Zeilen als GNOS/1 SMTP C ueber Mercury."""

    def __init__(self, app: "GnosApp") -> None:
        self.app = app

    def send_data(self, data: bytes) -> bool:
        line = data.decode("utf-8", "replace").rstrip("\r\n")
        if not self.app._send_mercury_smtp("C", line):
            raise SmtpError("Mercury link not ready to send")
        return True


# Funk-Abfrage nach Post (UI, ohne Verbindung): "gibt es Mail fuer mich?"
MAILQ = "GNOS/1 MAILQ"        # Station -> Mailserver
MAILQA = "GNOS/1 MAILQA"      # Antwort mit Anzahl
MAILQ_WAIT = 30.0             # s auf die Antwort
HELLO_CAPS = "caps=zlib,fbin,box,mailresume1,typing"
TYPING_INTERVAL = 10.0     # s: hoechstens ein Schreib-Signal je 10 s
TYPING_TTL = 15.0          # s: so lange bleibt "schreibt..." sichtbar


class ChatProtocol:
    """Zeilenprotokoll der App-Schicht ueber AX.25.

    GNOS/1 HELLO <call> <host>   Identifikation nach dem Connect
    GNOS/1 CHAT <text>           Chatzeile
    GNOS/1 NOTICE <text>         Hinweis an die Gegenstelle
    """

    def __init__(self, app: "GnosApp") -> None:
        self.app = app
        self.buf = b""
        # Laufender FBIN-Block: [tid, seq, noch fehlende Bytes, Puffer]
        self.bin: Optional[list] = None
        self.sync_bin: Optional[list] = None
        self.img_bin: Optional[list] = None
        self.skip_lf = False

    def reset(self) -> None:
        self.buf = b""
        self.bin = None
        self.sync_bin = None
        self.img_bin = None
        self.skip_lf = False

    def feed(self, data: bytes, peer: str) -> None:
        # Bytes sammeln: ein UTF-8-Zeichen kann an einer Blockgrenze liegen.
        self.buf += data
        while True:
            if self.sync_bin is not None:
                need = self.sync_bin[2]
                take, self.buf = self.buf[:need], self.buf[need:]
                self.sync_bin[3] += take
                self.sync_bin[2] -= len(take)
                if self.sync_bin[2] > 0:
                    return
                key, off, _n, payload = self.sync_bin
                self.sync_bin = None
                self.app.on_bbsync_binary(key, off, payload)
                continue
            if self.img_bin is not None:
                need = self.img_bin[2]
                take, self.buf = self.buf[:need], self.buf[need:]
                self.img_bin[3] += take
                self.img_bin[2] -= len(take)
                if self.img_bin[2] > 0:
                    return
                key, off, _n, payload = self.img_bin
                self.img_bin = None
                self.app.on_imgsync_binary(key, off, payload)
                continue
            if self.bin is not None:
                need = self.bin[2]
                take, self.buf = self.buf[:need], self.buf[need:]
                self.bin[3] += take
                self.bin[2] -= len(take)
                if self.bin[2] > 0:
                    return
                tid, seq, _n, payload = self.bin
                self.bin = None
                self.app.on_file_binary(tid, seq, payload)
                continue
            if self.skip_lf:
                # CR am Ende des letzten Blocks: zugehoeriges LF verwerfen
                if not self.buf:
                    break
                self.skip_lf = False
                if self.buf[:1] == b"\n":
                    self.buf = self.buf[1:]
                    continue
            # Zeilenende LF, CR+LF oder einzelnes CR (Packet-Terminals,
            # Convers-Raum vor dem HELLO); sonst klebte ein spaeteres
            # GNOS/1 HELLO an Klartext und ginge verloren (Befund 04.12.).
            ends = [i for i in (self.buf.find(b"\n"), self.buf.find(b"\r")) if i >= 0]
            if not ends:
                break
            end = min(ends)
            line, sep, self.buf = self.buf[:end], self.buf[end:end + 1], self.buf[end + 1:]
            if sep == b"\r":
                if self.buf[:1] == b"\n":
                    self.buf = self.buf[1:]
                elif not self.buf:
                    self.skip_lf = True
            if line.startswith(b"GNOS/1 BBSYNC BIN "):
                parts = line.decode("ascii", "replace").split()
                try:
                    key, off, n = parts[3], int(parts[4]), int(parts[5])
                except (IndexError, ValueError):
                    continue
                if 0 <= n <= 65536:
                    self.sync_bin = [key, off, n, b""]
                continue
            if line.startswith(b"GNOS/1 IMGSYNC BIN "):
                parts = line.decode("ascii", "replace").split()
                try:
                    key, off, n = parts[3], int(parts[4]), int(parts[5])
                except (IndexError, ValueError):
                    continue
                if 0 <= n <= 65536:
                    self.img_bin = [key, off, n, b""]
                continue
            if line.startswith(b"GNOS/1 FBIN "):
                parts = line.decode("ascii", "replace").split()
                try:
                    tid, seq, n = parts[2], int(parts[3]), int(parts[4])
                except (IndexError, ValueError):
                    continue
                if 0 <= n <= 65536:
                    self.bin = [tid, seq, n, b""]
                continue
            if line:
                self.handle(line.decode("utf-8", "replace"), peer)
        if len(self.buf) > 8192:
            self.buf = b""

    def handle(self, line: str, peer: str) -> None:
        if line.startswith("GNOS/1 "):
            rest = line[7:]
            cmd, _, arg = rest.partition(" ")
            cmd = cmd.upper()
            if cmd == "HELLO":
                self.app.on_remote_hello(peer, arg)
            elif cmd == "CHAT":
                self.app.on_chat_text(peer, arg)
            elif cmd == "TYPING":
                self.app.on_chat_typing(peer)
            elif cmd == "NOTICE":
                self.app.on_chat_text(peer, f"[note] {arg}")
            elif cmd == "FILE":
                self.app.on_file_start(arg)
            elif cmd == "FDATA":
                self.app.on_file_data(arg)
            elif cmd == "FEND":
                self.app.on_file_end(arg)
            elif cmd == "FACK":
                self.app.on_file_ack(arg)
            elif cmd == "CONVERS":
                self.app.on_convers(peer, arg)
            elif cmd == "SMTP":
                self.app.on_mercury_smtp(peer, arg)
            elif cmd == "MAIL":
                self.app.on_mercury_mail(peer, arg)
            elif cmd == "MAILB":
                self.app.on_mercury_mail_part(peer, arg)
            elif cmd == "MAILEND":
                self.app.on_mercury_mail_end(peer, arg)
            elif cmd == "MAILX":
                self.app.on_mail_resume(peer, arg)
            elif cmd == "MAILRES":
                self.app.on_mail_resume_reply(peer, arg)
            elif cmd == "PING":
                self.app.on_ping_request(peer, arg)
            elif cmd == "PONG":
                self.app.on_pong(peer, arg)
            elif cmd == "UPLOADREQ":
                self.app.on_upload_request(peer, arg)
            elif cmd == "BBSYNC":
                self.app.on_bbsync(peer, arg)
            elif cmd == "BCSYNC":
                self.app.on_bcsync(peer, arg)
            elif cmd == "MHSYNC":
                self.app.on_mhsync(peer, arg)
            elif cmd == "MESHSYNC":
                self.app.on_meshsync(peer, arg)
            elif cmd == "IMGSYNC":
                self.app.on_imgsync(peer, arg)
            elif cmd == "MAILOK":
                self.app.on_mercury_mailok(peer, arg)
            elif cmd == "MAILERR":
                self.app.on_mercury_mailerr(peer, arg)
            else:
                self.app.on_chat_text(peer, line)
        else:
            self.app.on_chat_text(peer, line)


class MailDispatcher:
    """Zustellwarteschlange fuer SMTP; parallele Zustellung je Port."""

    MAX_WORKERS = 8

    def __init__(self, app: "GnosApp") -> None:
        self.app = app
        self.q: queue.Queue[str] = queue.Queue()
        self.pending: list[str] = []
        self.scheduled: set[str] = set()
        self.lock = threading.Lock()
        self._cond = threading.Condition(self.lock)
        self.stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._workers: set[threading.Thread] = set()
        self._active_ports: dict[str, int] = {}
        self._state_epoch = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name="mail-dispatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        with self._cond:
            self._cond.notify_all()

    def join(self, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        if self._thread and self._thread.is_alive():
            self._thread.join(max(0.0, deadline - time.monotonic()))
        with self.lock:
            workers = list(self._workers)
        for worker in workers:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            if worker.is_alive():
                worker.join(rem)

    def is_alive(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        with self.lock:
            return any(worker.is_alive() for worker in self._workers)

    def schedule(self, call: str) -> None:
        # "@CALL" = Zustellung ueber Weiterleitungsstation (volle SSID).
        base = call.upper() if call.startswith("@") else call.upper().split("-")[0]
        with self.lock:
            if base in self.scheduled:
                return
            self.scheduled.add(base)
            self.pending.append(base)
            self._state_epoch += 1
            self._cond.notify_all()

    def _port_info(self, call: str) -> tuple[str, int]:
        dispatch_port = getattr(self.app, "_mail_dispatch_port", None)
        port = dispatch_port(call) if callable(dispatch_port) else None
        port_key = (getattr(port, "name", "") or "__default__") if port is not None else "__default__"
        limit_fn = getattr(self.app, "_mail_port_limit", None)
        limit = int(limit_fn(port)) if callable(limit_fn) else 1
        return port_key, max(1, limit)

    def _take_next_ready(self) -> tuple[Optional[str], str, int]:
        while not self.stop_event.is_set():
            with self.lock:
                epoch = self._state_epoch
                if len(self._workers) >= self.MAX_WORKERS or not self.pending:
                    return None, "", epoch
                candidates = list(self.pending)
                active_snapshot = dict(self._active_ports)
            chosen: Optional[tuple[str, str, int]] = None
            for call in candidates:
                port_key, limit = self._port_info(call)
                if active_snapshot.get(port_key, 0) < limit:
                    chosen = (call, port_key, limit)
                    break
            if chosen is None:
                return None, "", epoch
            call, port_key, limit = chosen
            with self.lock:
                if self.stop_event.is_set():
                    return None, "", self._state_epoch
                if (call in self.pending
                        and len(self._workers) < self.MAX_WORKERS
                        and self._active_ports.get(port_key, 0) < limit):
                    self.pending.remove(call)
                    self._active_ports[port_key] = self._active_ports.get(port_key, 0) + 1
                    return call, port_key, self._state_epoch

    def _release_dispatch(self, call: str, port_key: str,
                          worker: Optional[threading.Thread] = None) -> None:
        with self._cond:
            if worker is not None:
                self._workers.discard(worker)
            cur = self._active_ports.get(port_key, 0)
            if cur <= 1:
                self._active_ports.pop(port_key, None)
            else:
                self._active_ports[port_key] = cur - 1
            self.scheduled.discard(call)
            self._state_epoch += 1
            self._cond.notify_all()

    def _run_one(self, call: str, port_key: str) -> None:
        try:
            if call.startswith("@"):
                self.app.deliver_via(call[1:])
            else:
                self.app.deliver_mail(call)
        except Exception:
            self.app.log.exception("mail delivery failed")
        finally:
            self._release_dispatch(call, port_key, threading.current_thread())

    def _spawn_worker(self, call: str, port_key: str) -> None:
        worker = threading.Thread(
            target=self._run_one,
            args=(call, port_key),
            name=f"mail-dispatcher-{call}",
            daemon=True,
        )
        with self.lock:
            self._workers.add(worker)
        try:
            worker.start()
        except Exception:
            self._release_dispatch(call, port_key, worker)
            self.app.log.exception("failed to start mail delivery worker")

    def run(self) -> None:
        while not self.stop_event.is_set():
            call, port_key, epoch = self._take_next_ready()
            if call is None:
                with self._cond:
                    if not self.stop_event.is_set() and self._state_epoch == epoch:
                        self._cond.wait(timeout=0.5)
                continue
            self._spawn_worker(call, port_key)


def _session_field(attr: str) -> property:
    """Property auf einem Feld der Session des aktuellen Port-Kontexts."""
    def getter(self):
        return getattr(self._ctx_session(), attr)

    def setter(self, value) -> None:
        setattr(self._ctx_session(), attr, value)

    return property(getter, setter)


class GnosApp(ConversRoomMixin, MailboxMixin, DigipeatMixin, MailGatewayMixin,
              BroadcastSyncMixin, MheardSyncMixin, MeshSyncMixin, ImageSyncMixin,
              MeshPromoMixin, AprsMixin, HourlyBroadcastMixin, BcAdminMixin, WebMixin,
              StatsMixin, RMeshMixin):
    # Funkgeraete-Hintergrundpruefung: 60 s nach Start, danach alle 10 Minuten.
    _RADIO_CHECK_FIRST = 60.0
    _RADIO_CHECK_INTERVAL = 120.0
    _RADIO_CHECK_RETRY = 30.0
    _RADIO_CHECK_TX_QUIET = 15.0
    MESH_DM_KEEP = 10

    def __init__(self, cfg: Config, logger) -> None:
        self.cfg = cfg
        self.log = logger
        # Thread-lokaler Port-Kontext (Phase 3): Rueckrufe, Bedieneingabe und
        # Mailzustellung setzen hier ihren Port; die Properties unten lesen
        # ihn.  Vor dem Aufbau der Ports existiert noch keiner.
        self._local = threading.local()
        # Eine Bedieneingabe zur Zeit (Konsole und Weboberflaeche).
        self._input_lock = threading.RLock()
        # Sicherung vor dem Oeffnen: Stand, wie ihn der letzte Lauf hinterliess.
        # Danach taeglich im laufenden Betrieb (Zeitgeber).
        self._last_backup = 0.0
        self._backup_databases()
        # Selbst-Update (gnos_ng/updater): Ablaufsteuerung, Neustartplan,
        # Zeitpunkt der letzten Aussendung (kein Neustart waehrend TX)
        self.updater = None
        self.update_plan = None
        self._update_exiting = False
        self._last_tx_ts = 0.0
        self._transmit_gate = TransmitGate()
        self._trial_tx_hold = os.environ.pop("GNOS_TRIAL_TX_HOLD", "") == "1"
        self._transmit_gate.closed = self._trial_tx_hold
        # Funkgeraete-Profile: Neustart nach abgelaufener Probefrist steht aus.
        self._radio_restart_pending = False
        # Funkgeraete-Hintergrundpruefung: 60 s nach Start, dann alle 10 min.
        self._radio_check = None
        self._radio_check_next = time.time() + self._RADIO_CHECK_FIRST
        self.store = MailStore(cfg.mailbox_path)
        # Verkehrsstatistik (Lagezentrum): Mails ueber den Speicher zaehlen
        self._stats_init()
        self.store.on_event = self._stats_count
        self.mheard = MheardTable(
            max_entries=cfg.getint("ax25", "maxheard", 20),
            on_new=self.on_station_heard,
            port_provider=self._current_port_name,
            keep_seconds=cfg.getfloat("ax25", "mheard_keep_days", 7.0) * 86400,
            on_heard=self._stats_heard,
        )
        self.telnet: Optional[TelnetServer] = None
        self.mheard_path = Path(cfg.get("paths", "mheard")).expanduser()
        try:
            loaded = self.mheard.load(self.mheard_path)
            if loaded:
                logger.info("MHeard: %d stations loaded", loaded)
        except Exception:
            logger.exception("MHeard could not be loaded")
        self._last_mheard_save = 0.0

        self.windows: list[Window] = [
            Window(1, "G-Chat 1"),
            Window(2, "G-Chat 2"),
            Window(3, "Broadcasts", readonly=True, newest_first=True),
        ]
        self.meshcom = None
        self.mesh_stream = None
        self.mesh_presence = None
        self._aprs_init()
        self._mesh_mail_acked: dict[int, set[str]] = {}
        self._mesh_mail_noted: set[int] = set()
        # Blaettern im Mesh (Mailserver): gesendete Zeilen je Mail und
        # Stationen (Grundrufzeichen), die gerade blaettern.
        self._mesh_read_pos: dict[int, int] = {}
        self._mesh_paging: dict[str, dict] = {}
        # Einlieferung per Mesh: Empfang beim Mailserver (je Mesh-Absender)
        # und laufende Uebergabe an den Mailforwarder (entfernte Station).
        self._fwd_rx: dict[str, dict] = {}
        self._fwd_tx: Optional[dict] = None
        self._fwd_done: dict[str, int] = {}
        # Mailserver -> gnos-Station (Abholung m?g): je Empfaenger-Mesh-Call
        self._gm_out: dict[str, dict] = {}
        # Startzeit der letzten m?g-Uebertragung je (Basisrufzeichen, Mail-Id);
        # Bremse gegen erneutes Senden derselben Mail (resend_min_interval).
        self._gm_last_start: dict[tuple[str, int], float] = {}
        self._gm_ignored_note: set[tuple[str, int]] = set()
        # Vor dem Kopf angekommene gm:-Zeilen (Mesh ueberholt): je Absender
        self._fwd_early: dict[str, list] = {}
        self._gm_pickup_at = 0.0
        # Entfernte Station: eigenes Nachfragen m?g (Start + stuendlich)
        self._gm_poll_at = 0.0
        # Erste Abfrage m?g nicht sofort beim Start, sondern nach
        # pickup_poll_delay s + Zufall bis pickup_poll_jitter s (seit 0.22.3:
        # 2 bis 3,5 min; viele Stationen starten sonst gleichzeitig).
        import random as _random
        self._gm_first_poll = time.time() + max(0, cfg.getint("meshcom", "pickup_poll_delay", 120)) \
            + _random.uniform(0, max(0, cfg.getint("meshcom", "pickup_poll_jitter", 90)))
        self._gm_quiet_until = 0.0
        self._gm_restarts = 0
        # Abholpartner (fetch <call>, seit 0.22.17): Knoten -> {"prefix",
        # "t", "active", "notice"}; dazu die gelernte Zuordnung
        # Praefix-Call -> Knoten und eine 60-s-Sperre je Knoten.
        self._fetch_peers: dict[str, dict] = {}
        self._fetch_prefix: dict[str, str] = {}
        self._fetch_at: dict[str, float] = {}
        self._fetch_restarts: dict[str, int] = {}
        # Mailserver: Abholhinweise ohne Quittung -> neuer Versuch (je Call)
        self._notice_hold: dict[str, float] = {}
        self._notice_fails: dict[str, int] = {}
        # Bremse gegen Hinweis-Stuerme (seit 0.38.2): letzte Lesezeit (m?/w)
        # je Grundrufzeichen, letzter Hinweis; hold/read ueberstehen Neustarts
        self._notice_read: dict[str, float] = {}
        self._notice_last_tx = 0.0
        self._notice_state_load()
        # Befehl kick: sofort neu pruefen (Timer-Thread), Hinweis erzwingen
        self._kick_now = False
        self._kick_mail: set[int] = set()
        # MeshCom-Teilnehmer im HF-Convers (Rufzeichen) und deren Kanal.
        self.mesh_convers: set[str] = set()
        self._mesh_convers_channel = ""
        # Cross-Convers (Phase 3, Runde 4): kanalweite Teilnehmer und
        # Schleifenschutz.  channel -> {NICK: {quelle, ...}}; Quelle ist
        # "port:<name>", "mesh" oder "telnet".
        self._convers_members: dict[str, dict[str, set[str]]] = {}
        self._convers_seen_at: dict[tuple, tuple[float, str]] = {}
        self._convers_lock = threading.RLock()
        self._mesh_mail_lock = threading.Lock()
        # Oberflaeche "MeshCom-Client mit Mail" ([ui] profile = meshcom):
        # sichtbar nur 2 Mesh-Chats und das Mail-Fenster; die HF-/Broadcast-
        # Fenster bestehen intern weiter (nicht sichtbar).
        self.simple_ui = (cfg.get("ui", "profile", "advanced") or "").strip().lower() == "meshcom"
        if self.simple_ui:
            for i in range(2):
                idx = len(self.windows) + 1
                self.windows.append(Window(idx, f"Mesh {i + 1}", transport="mesh",
                                           mesh_slot=i + 1))
        else:
            if cfg.getbool("meshcom", "enabled", False):
                idx = len(self.windows) + 1
                self.windows.append(Window(idx, "Mesh 1", transport="mesh",
                                           mesh_slot=1))
                idx = len(self.windows) + 1
                self.windows.append(Window(idx, "Mesh Live", transport="mesh_stream"))
                idx = len(self.windows) + 1
                self.windows.append(Window(idx, "Mesh DM", transport="mesh_dm"))
            else:
                idx = len(self.windows) + 1
                self.windows.append(Window(idx, "Mesh Live", transport="mesh_stream"))
            self.windows.append(Window(len(self.windows) + 1, "MHeard",
                                       transport="mheard", readonly=True))
        # Statusmeldungen zur Mail in einem eigenen Fenster (0.19.4).
        # In der Vollansicht nur mit [ui] mail_monitor = yes; sonst stehen die
        # Meldungen im Monitor (nie in einem Chat).
        if self.simple_ui or cfg.getbool("ui", "mail_monitor", False):
            self.windows.append(Window(len(self.windows) + 1, "Mail Monitor",
                                       transport="mail"))
        self.mail_monitor_log: Optional[MailMonitorLog] = None
        if not self.simple_ui and cfg.getbool("ui", "mail_monitor", False):
            mm_path = Path(cfg.mailbox_path).expanduser().parent / "mail_monitor.jsonl"
            self.mail_monitor_log = MailMonitorLog(mm_path, log=logger)
            mm_win = self.mail_window()
            for entry in self.mail_monitor_log.load()[-2000:]:
                if mm_win is not None:
                    stamp = time.strftime("%d.%m. %H:%M", time.localtime(entry["ts"]))
                    mm_win.add(f"{stamp} {entry['text']}", entry.get("tag", "sys"))
        # Fenster "Pruefung": letzte 20 Mails mit Text (Aufsicht), nur mit
        # [ui] mail_review = yes (seit 0.21.0).
        if cfg.getbool("ui", "mail_review", False):
            self.windows.append(Window(len(self.windows) + 1, "Mail Review",
                                       transport="review"))
        if not self.simple_ui and cfg.getbool("bbs_sync", "local_window", True):
            self.windows.append(Window(len(self.windows) + 1, "Mailbox",
                                       transport="mailbox"))
        self._review_sig: Optional[tuple] = None
        self._last_mheard_refresh = 0.0
        self._mesh_stream_enabled = True
        self._mesh_stream_target = "*"
        self._pending_mesh_send: Optional[tuple[str, str]] = None
        self._mesh_stream_entries: deque[tuple[float, str, str, str, bool]] = deque(maxlen=MESH_LIVE_KEEP)
        self._mesh_stream_dedup = None
        self._mesh_dm_target = ""
        self._mesh_dm_lock = threading.Lock()
        self._mesh_dm_last_rx = ""
        self._mesh_dm_entries: deque[list] = deque(maxlen=self.MESH_DM_KEEP)
        self._mesh_dm_partners: list[str] = []
        self._mesh_dm_dedup = None
        # Internet-Mail ohne mi:-Praefix: Wiederholungen (APRS-FI) nur einmal
        self._mesh_bare_mail_seen: dict[tuple[str, str], float] = {}
        self._legacy_last: dict[str, float] = {}
        # m? ohne Post: je Grundrufzeichen [Zaehler, letzte Anfrage,
        # Sperre bis] und ob die Sperre schon gemeldet wurde (gegen
        # Log-Spam, seit 0.22.12).
        self._mesh_nomail: dict[str, list[float]] = {}
        self._mesh_nomail_logged: set[str] = set()
        # MeshCom-Einlieferungen je Grundrufzeichen: [Anzahl, Fensterstart]
        self._mesh_submit: dict[str, list[float]] = {}
        self._load_mesh_dm_history()
        self.active = self.visible_windows()[0].index - 1 if self.simple_ui else 0
        self.last_chat_index = 0
        self.broadcasts: deque[dict] = deque(maxlen=BROADCAST_KEEP)
        self._bc_lock = threading.RLock()
        self._broadcasts_path = Path(cfg.mailbox_path).expanduser().with_name("broadcasts.json")
        self._load_broadcasts()
        self._bcadmin_setup()
        self._bcsync_setup()
        self._mhsync_setup()
        self._welcome_setup()
        self._meshsync_setup()
        self._rmesh_setup()
        # 1:1-Chat-Relay (FlexNet-nah): Manager/Context lazy
        self._relay_manager = None
        self._relay_init_lock = threading.RLock()
        self._relay_ctx = {}
        self._imgsync_setup()
        self.monitor: deque[dict] = deque(maxlen=2000)
        self._monitor_seq = 0        # laufende Nummer je Eintrag (Weboberflaeche)
        self._monitor_lock = threading.Lock()
        self.monitor_enabled = cfg.getbool("ui", "monitor", True)
        self.monitor_height = cfg.getint("ui", "monitor_height", 10)
        self.fake_enabled = cfg.getbool("ui", "fake_traffic", True)

        # Oberflaeche: command | compose | bbs (global); Verbindungsmodi
        # (chat/convers/smtp-*) liegen in der Session des Ports.
        self._ui_mode = "command"
        self.bbs_return_mode = ""
        self.compose: Optional[ComposeState] = None
        # MeshCom-DM ohne Kennung: Rueckfrage "Chat annehmen?" (yes/no), nur
        # eine gleichzeitig (seit 0.22.18).  Weitere Absender warten in
        # _dm_waiting; _dm_blocked merkt Absender nach "no".
        self.pending_dm: Optional[dict] = None
        self._dm_waiting: dict[str, dict] = {}
        self._dm_blocked: dict[str, float] = {}
        self.local_rooms: dict[str, set[str]] = {}
        self.local_topics: dict[str, str] = {}
        self._invite_seq = 0
        self.bbs_list: list[Message] = []
        self.notice = ""
        self.notice_time = 0.0
        # Hinweistoene (Chat, Rundruf, neue Mail): erst wenn eine
        # Oberflaeche laeuft (``sound_ui``), nie in Tests/Werkzeugen.  Die
        # Terminal-Glocke laeutet die Oberflaeche (``bell_pending``).
        self.sound_ui = False
        self.bell_pending = 0
        self.notifier = Notifier(cfg, self._ring_bell, logger)

        self._link_lock = threading.RLock()
        self._mercury_proc = None
        self._init_mailbox()
        self._init_digipeat()
        self._init_room()
        self._init_mailgw()

        self.running = False

        # Funk-Ports (Phase 3: alle aktiven Ports).  Die bisherigen
        # Einzelfelder (link, kiss, chat, convers, smtp_client, ...) sind
        # Properties auf dem Port des aktuellen Kontexts.  Vor start()
        # existiert der Default-Port mit den Werten, die frueher direkt in
        # __init__ standen.
        port_cfgs = self.cfg.ports()
        by_name = {p.name: p for p in port_cfgs}
        initial = by_name.get(self.cfg.default_port_name()) or port_cfgs[0]
        port = build_port(self, initial)
        self.ports: dict[str, RadioPort] = {port.name: port}
        self.default_port_name = port.name
        self._prepare_session(port)
        # Freie Funk-Chatfenster gehoeren dem Default-Port, bis eine
        # Verbindung sie belegt.
        for win in self.windows[:2]:
            win.transport = port.name

        self.dispatcher = MailDispatcher(self)

        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.started_at = time.time()
        self._stopped = False
        self._shutdown_lock = threading.RLock()
        self.quit_requested = False
        self.web_quit_done = threading.Event()
        self.web_quit_exit_status = 0
        self._start_aborted = False

    # ==================================================================
    # Ports und Port-Kontext (Phase 3: mehrere Ports parallel)
    # ==================================================================
    def _default_port(self) -> RadioPort:
        """Default-Port, sonst der erste laufende Port."""
        port = self.ports.get(self.default_port_name)
        if port is not None and getattr(port, "running", False):
            return port
        for candidate in self.ports.values():
            if getattr(candidate, "running", False):
                return candidate
        return port if port is not None else next(iter(self.ports.values()))

    def _ukw_controller_authorized(self) -> bool:
        """Nur eine signierte, bekannte Zentrale darf die UKW-Regelung fuehren."""
        call = (self.cfg.local_call or "").strip().upper().split("-", 1)[0]
        if (call not in {"DL4QB", "DB0SEP"}
                or not bool(getattr(self.cfg, "bbs_enabled", False))
                or getattr(self, "_bc_secret", None) is None):
            return False
        return True

    def _ukw_refresh_scheduler(self) -> None:
        """Konfigurationswechsel ohne Neustart auf UKW-Kanaele uebernehmen."""
        enabled = (self._ukw_controller_authorized()
                   and self.cfg.getbool("ukw", "dynamic", False))
        for port in getattr(self, "ports", {}).values():
            channel = getattr(port, "channel", None)
            scheduler = getattr(channel, "fair_scheduler", None)
            if scheduler is not None:
                if scheduler.enabled != enabled and getattr(self, "log", None) is not None:
                    self.log.info("UKW fairness: dynamic distribution %s on port %s",
                                  "enabled" if enabled else "disabled",
                                  getattr(port, "name", "?"))
                if scheduler.enabled and not enabled:
                    from . import ukw
                    secret = getattr(self, "_bc_secret", None)
                    for slot in getattr(port, "slots", ()):
                        link = getattr(slot, "link", None)
                        if link is None:
                            continue
                        link._ukw_dl_pace_ms = 0
                        link._ukw_dl_lease_until = 0.0
                        if secret is not None:
                            nonce = getattr(link, "_ukw_remote_nonce", "")
                            if nonce and link.peer:
                                seq = getattr(link, "_ukw_remote_seq", 0)
                                try:
                                    msg = ukw.build_command(secret, str(link.peer),
                                                            nonce, max(1, seq), 0, 1)
                                    link.send_ui(str(link.peer), msg.encode("ascii"))
                                    link._ukw_last_pace = 0
                                    link._ukw_remote_lease_until = time.monotonic() + 1.0
                                except ValueError:
                                    pass
                scheduler.set_enabled(enabled)
                if enabled:
                    for slot in getattr(port, "slots", ()):
                        link = getattr(slot, "link", None)
                        if link is not None:
                            scheduler.set_pending(
                                link, link.state == LinkState.CONNECTED
                                and bool(getattr(link, "_sendq", ())))

    def _ukw_link(self, port=None):
        port = port or self._ctx_port()
        slots = getattr(port, "slots", ())
        index = self._ctx_slot(port)
        return slots[index].link if 0 <= index < len(slots) else None

    def _ukw_send_capability(self, link) -> None:
        from . import ukw
        if not link or not link.peer:
            return
        nonce = secrets.token_hex(8)
        now = time.monotonic()
        pending = min(999, link.pending_frames())
        link._ukw_client_enabled = True
        link._ukw_negotiated = False
        link._ukw_nonce = nonce
        link._ukw_seq = 0
        link._ukw_cap_seq = 1
        link._ukw_nonce_started = now
        link._ukw_refresh_at = 0.0
        link._ukw_last_cap_sent_at = now
        link._ukw_last_cap_pending = pending
        link._ukw_init_retries = 0
        link.send_ui(str(link.peer), ukw.build_capability(
            nonce, link._ukw_cap_seq, pending).encode("ascii"))

    @staticmethod
    def _ukw_sample_counter(link, now: float, total_attr: str,
                            last_attr: str, events_attr: str) -> int:
        from . import ukw
        total = getattr(link, total_attr, None)
        events = list(getattr(link, events_attr, []))
        if total is None:
            return sum(v for _, v in events)
        last = getattr(link, last_attr, total)
        delta = max(0, total - last)
        setattr(link, last_attr, total)
        if delta > 0 or not events:
            events.append((now, delta))
        cutoff = now - ukw.RATE_WINDOW_S
        kept = [e for e in events if e[0] >= cutoff]
        setattr(link, events_attr, kept)
        return sum(v for _, v in kept)

    @classmethod
    def _ukw_sample_rx(cls, link, now: float) -> int:
        return cls._ukw_sample_counter(
            link, now, "rx_data", "_ukw_rx_last", "_ukw_rx_events")

    @classmethod
    def _ukw_sample_tx(cls, link, now: float) -> int:
        return cls._ukw_sample_counter(
            link, now, "tx_data", "_ukw_tx_last", "_ukw_tx_events")

    @staticmethod
    def _ukw_station_key(link) -> str:
        peer = str(getattr(link, "peer", "") or "").strip().upper()
        return peer.split("-", 1)[0] or f"LINK-{id(link)}"

    def _ukw_collect_channel(self, port, now: float) -> dict:
        from . import ukw
        links = [slot.link for slot in getattr(port, "slots", ())
                 if getattr(slot, "link", None)
                 and slot.link.state == LinkState.CONNECTED]
        channel = getattr(port, "channel", None)
        if channel is not None:
            channel.connected_links = max(1, len(links))
        stations: dict[str, dict] = {}
        link_station: dict[object, str] = {}
        for link in links:
            ul_r = self._ukw_sample_rx(link, now)
            dl_r = self._ukw_sample_tx(link, now)
            key = self._ukw_station_key(link)
            link_station[link] = key
            st = stations.setdefault(key, {
                "links": [],
                "ul_rate": 0,
                "dl_rate": 0,
                "recent_bytes": 0,
                "ul_pending": False,
                "dl_pending": False,
                "has_demand": False,
                "combined_rate": 0,
            })
            st["links"].append(link)
            st["ul_rate"] += ul_r
            st["dl_rate"] += dl_r
            cutoff_recent = now - ukw.RECENT_DEMAND_S
            st["recent_bytes"] += sum(
                v for ts, v in (
                    list(getattr(link, "_ukw_rx_events", ()))
                    + list(getattr(link, "_ukw_tx_events", ()))
                )
                if ts >= cutoff_recent
            )
            if getattr(link, "_ukw_remote_pending", 0) > 0:
                st["ul_pending"] = True
            if (bool(getattr(link, "_sendq", ()))
                    or (len(getattr(link, "_unacked", ())) >= 2 and dl_r >= ukw.MIN_RATE_BYTES)):
                st["dl_pending"] = True
        for st in stations.values():
            st["combined_rate"] = st["ul_rate"] + st["dl_rate"]
            st["has_demand"] = bool(
                st["ul_pending"] or st["dl_pending"] or st["recent_bytes"] >= 100
            )
        demand_stations = {k: v for k, v in stations.items() if v["has_demand"]}
        total_rate = sum(v["combined_rate"] for v in demand_stations.values())
        target_rate = total_rate / max(1, len(demand_stations))
        return {
            "links": links,
            "stations": stations,
            "link_station": link_station,
            "demand_stations": demand_stations,
            "demand_count": len(demand_stations),
            "total_rate": total_rate,
            "target_rate": target_rate,
        }

    def _ukw_update_downlink_limits(self, port, info: dict | None = None,
                                    now: float | None = None) -> None:
        from . import ukw
        now = time.monotonic() if now is None else now
        if info is None:
            info = self._ukw_collect_channel(port, now)
        demand_count = info["demand_count"]
        total_rate = info["total_rate"]
        target_rate = info["target_rate"]
        lease_s = ukw.DEFAULT_LEASE_S
        for link in info["links"]:
            st = info["stations"][info["link_station"][link]]
            old_dl = int(getattr(link, "_ukw_dl_pace_ms", 0) or 0)
            changed_at = float(getattr(link, "_ukw_dl_pace_changed_at", 0.0) or 0.0)
            elapsed = (now - changed_at) if changed_at > 0.0 else ukw.ADJUST_INTERVAL_S
            if not self.cfg.getbool("ukw", "dynamic", False):
                new_dl = 0
            elif demand_count <= 1 or not st["dl_pending"]:
                new_dl = 0
            elif st["dl_rate"] >= st["ul_rate"] or st["dl_rate"] > target_rate:
                new_dl = ukw.compute_client_pace(
                    old_pace=old_dl,
                    own_rate=st["combined_rate"],
                    total_rate=total_rate,
                    demand_count=demand_count,
                    elapsed_since_change=elapsed,
                    max_pace=ukw.MAX_DOWNLINK_PACE_MS,
                )
            elif old_dl > 0:
                new_dl = ukw.compute_client_pace(
                    old_pace=old_dl,
                    own_rate=st["dl_rate"],
                    total_rate=total_rate,
                    demand_count=demand_count,
                    elapsed_since_change=elapsed,
                    max_pace=ukw.MAX_DOWNLINK_PACE_MS,
                )
            else:
                new_dl = 0
            link._ukw_dl_pace_ms = new_dl
            link._ukw_dl_lease_until = (now + lease_s) if new_dl > 0 else 0.0
            if new_dl != old_dl:
                link._ukw_dl_pace_changed_at = now
                self._ukw_log_pace_change(
                    link, old_pace=old_dl, new_pace=new_dl,
                    lease_s=(lease_s if new_dl > 0 else 1),
                    seq=int(getattr(link, "_ukw_remote_seq", 0) or 0),
                    demand_count=demand_count,
                    own_rate=st["combined_rate"],
                    target_rate=target_rate,
                    total_rate=total_rate,
                    direction="dl",
                )

    def _tick_ukw_fairness(self, port, now: float) -> None:
        if getattr(port, "effective_modem", "") != "direwolf":
            return
        last = float(getattr(port, "_ukw_last_tick_at", 0.0) or 0.0)
        if now - last < 4.0:
            return
        port._ukw_last_tick_at = now
        mono_now = time.monotonic()
        if not self._ukw_controller_authorized():
            self._ukw_sync_client_kiss(port, now=mono_now)
            return
        info = self._ukw_collect_channel(port, mono_now)
        self._ukw_update_downlink_limits(port, info=info, now=mono_now)
        if info["demand_count"] <= 1:
            self._ukw_release_uncontested(port, info=info)

    def _ukw_sync_client_kiss(self, port, *, pace_ms: int | None = None,
                              now: float | None = None) -> None:
        apply_backoff = getattr(port, "apply_ukw_kiss_backoff", None)
        if not callable(apply_backoff) or self._ukw_controller_authorized():
            return
        if pace_ms is None:
            mono_now = time.monotonic() if now is None else now
            active_pace = 0
            for slot in getattr(port, "slots", ()):
                link = getattr(slot, "link", None)
                if link is None or getattr(link, "state", "") != LinkState.CONNECTED:
                    continue
                lease_until = float(getattr(link, "_ukw_lease_until", 0.0) or 0.0)
                if lease_until and mono_now >= lease_until:
                    continue
                active_pace = max(active_pace, int(getattr(link, "_ukw_pace_ms", 0) or 0))
            pace_ms = active_pace
        apply_backoff(pace_ms)

    def _ukw_release_uncontested(self, port, info: dict | None = None) -> None:
        from . import ukw
        secret = getattr(self, "_bc_secret", None)
        if not self.cfg.getbool("ukw", "dynamic", False):
            return
        now = time.monotonic()
        if info is None:
            info = self._ukw_collect_channel(port, now)
        for link in info["links"]:
            if int(getattr(link, "_ukw_dl_pace_ms", 0) or 0) > 0 and info["demand_count"] <= 1:
                old_dl = int(getattr(link, "_ukw_dl_pace_ms", 0) or 0)
                link._ukw_dl_pace_ms = 0
                link._ukw_dl_lease_until = 0.0
                link._ukw_dl_pace_changed_at = now
                self._ukw_log_pace_change(
                    link, old_pace=old_dl, new_pace=0, lease_s=1,
                    seq=int(getattr(link, "_ukw_remote_seq", 0) or 0),
                    demand_count=info["demand_count"], own_rate=0,
                    target_rate=0.0, total_rate=0, direction="dl")
        if secret is None or info["demand_count"] > 1:
            return
        for link in info["links"]:
            if not getattr(link, "_ukw_remote_nonce", ""):
                continue
            old_pace = int(getattr(link, "_ukw_last_pace", 0) or 0)
            if old_pace <= 0 or not link.peer:
                continue
            seq = getattr(link, "_ukw_remote_seq", 1)
            try:
                text = ukw.build_command(secret, str(link.peer),
                                         link._ukw_remote_nonce, seq, 0, 1)
                link.send_ui(str(link.peer), text.encode("ascii"))
                link._ukw_last_pace = 0
                link._ukw_pace_changed_at = now
                link._ukw_last_set_at = now
                link._ukw_remote_lease_until = now + 1.0
                self._ukw_log_pace_change(
                    link, old_pace=old_pace, new_pace=0, lease_s=1,
                    seq=seq, demand_count=info["demand_count"], own_rate=0,
                    target_rate=0.0, total_rate=0, direction="ul")
            except (ValueError, OSError):
                pass

    def _ukw_handle_ui_frame(self, frame, port=None) -> bool:
        """Verarbeitet UKW-Steuerframes vor Broadcast-, Chat- und Brueckenlogik."""
        from . import ukw
        line = frame.text(240).strip()
        if not line.startswith(ukw.UKW_PREFIX):
            return False
        if frame.pid != ax25.PID_NO_L3:
            return True
        port = port or self._ctx_port()
        link = self._ukw_link(port)
        if link is None or getattr(port, "effective_modem", "") != "direwolf":
            return True
        source = str(frame.src).upper()
        peer = str(link.peer or "").upper()
        if link.state != LinkState.CONNECTED or source != peer:
            return True
        cap = ukw.parse_capability(line)
        if cap is not None:
            if not self._ukw_controller_authorized():
                return True
            nonce, cap_seq, pending = cap
            now = time.monotonic()
            if cap_seq <= getattr(link, "_ukw_remote_cap_seq", 0):
                return True
            if getattr(link, "_ukw_last_cap_at", 0.0) > now - 5.0:
                return True
            prev_pending = int(getattr(link, "_ukw_remote_pending", 0) or 0)
            link._ukw_remote_cap_seq = cap_seq
            link._ukw_last_cap_at = now
            link._ukw_remote_nonce = nonce
            link._ukw_remote_pending = pending
            link._ukw_remote_seq = cap_seq
            self._ukw_sample_rx(link, now)
            if getattr(self, "log", None) is not None and (
                cap_seq == 1 or (prev_pending == 0) != (pending == 0)
            ):
                rx_30s = sum(v for _, v in getattr(link, "_ukw_rx_events", []))
                self.log.info(
                    "UKW fairness CAP %s: seq=%d pending=%d rx_30s=%d B",
                    link.peer, cap_seq, pending, rx_30s)
            self._ukw_send_client_limit(port, link)
            return True
        command = ukw.parse_command(line)
        if command is None:
            return True
        target, nonce, seq, pace_ms, lease_s = command
        allowed_targets = {self.cfg.local_call.upper(), str(link.local).upper()}
        if (self._ukw_controller_authorized()
                or ukw.client_ignores_control(self.cfg.local_call, str(link.local))
                or getattr(link, "_ukw_client_enabled", False) is not True
                or target not in allowed_targets
                or nonce != getattr(link, "_ukw_nonce", "")):
            return True
        if seq <= getattr(link, "_ukw_seq", 0):
            if pace_ms == 0:
                link.set_ukw_pace(0, 1)
            return True
        if seq != getattr(link, "_ukw_cap_seq", 0):
            return True
        link._ukw_seq = seq
        link._ukw_negotiated = True
        link._ukw_refresh_at = time.monotonic() + (20.0 if link.pending_frames() > 0 else 30.0)
        link.set_ukw_pace(pace_ms, lease_s)
        self._ukw_sync_client_kiss(port, pace_ms=pace_ms)
        return True

    def _ukw_send_client_limit(self, port, target_link) -> None:
        from . import ukw
        secret = getattr(self, "_bc_secret", None)
        if secret is None or not target_link.peer:
            return
        if not self.cfg.getbool("ukw", "dynamic", False):
            target_link._ukw_dl_pace_ms = 0
            target_link._ukw_dl_lease_until = 0.0
            seq = getattr(target_link, "_ukw_remote_seq", 1)
            old_pace = int(getattr(target_link, "_ukw_last_pace", 0) or 0)
            try:
                text = ukw.build_command(secret, str(target_link.peer),
                                         target_link._ukw_remote_nonce, seq, 0, 5)
                target_link.send_ui(str(target_link.peer), text.encode("ascii"))
                target_link._ukw_last_pace = 0
                target_link._ukw_last_set_at = time.monotonic()
                target_link._ukw_remote_lease_until = time.monotonic() + 5.0
                if old_pace != 0:
                    self._ukw_log_pace_change(
                        target_link, old_pace=old_pace, new_pace=0, lease_s=5,
                        seq=seq, demand_count=0, own_rate=0, target_rate=0.0,
                        total_rate=0, direction="ul")
            except ValueError:
                pass
            return
        now = time.monotonic()
        info = self._ukw_collect_channel(port, now)
        self._ukw_update_downlink_limits(port, info=info, now=now)
        demand_count = info["demand_count"]
        total = info["total_rate"]
        target_rate = info["target_rate"]
        st_key = info["link_station"].get(target_link) or self._ukw_station_key(target_link)
        st = info["stations"].get(st_key, {
            "ul_rate": 0, "dl_rate": 0, "combined_rate": 0, "ul_pending": False,
        })
        own_rate = st["combined_rate"]
        seq = getattr(target_link, "_ukw_remote_seq", 1)
        old_pace = int(getattr(target_link, "_ukw_last_pace", 0) or 0)
        changed_at = float(getattr(target_link, "_ukw_pace_changed_at", 0.0) or 0.0)
        elapsed = (now - changed_at) if changed_at > 0.0 else ukw.ADJUST_INTERVAL_S
        if demand_count <= 1 or not st["ul_pending"]:
            pace = 0
        elif st["ul_rate"] >= st["dl_rate"] or st["ul_rate"] > target_rate:
            pace = ukw.compute_client_pace(
                old_pace=old_pace,
                own_rate=own_rate,
                total_rate=total,
                demand_count=demand_count,
                elapsed_since_change=elapsed,
                max_pace=ukw.MAX_PACE_MS,
            )
        elif old_pace > 0:
            own_rate = st["ul_rate"]
            pace = ukw.compute_client_pace(
                old_pace=old_pace,
                own_rate=own_rate,
                total_rate=total,
                demand_count=demand_count,
                elapsed_since_change=elapsed,
                max_pace=ukw.MAX_PACE_MS,
            )
        else:
            pace = 0
        lease_s = ukw.DEFAULT_LEASE_S
        first_set = float(getattr(target_link, "_ukw_last_set_at", 0.0) or 0.0) <= 0.0
        if old_pace == 0 and pace == 0 and seq > 2 and not first_set:
            target_link._ukw_last_pace = 0
            target_link._ukw_remote_lease_until = now + lease_s
            if demand_count <= 1:
                self._ukw_release_uncontested(port, info=info)
            return
        try:
            text = ukw.build_command(secret, str(target_link.peer),
                                     target_link._ukw_remote_nonce, seq, pace, lease_s)
            target_link.send_ui(str(target_link.peer), text.encode("ascii"))
            target_link._ukw_last_pace = pace
            target_link._ukw_last_set_at = now
            if pace != old_pace:
                target_link._ukw_pace_changed_at = now
                self._ukw_log_pace_change(
                    target_link, old_pace=old_pace, new_pace=pace, lease_s=lease_s,
                    seq=seq, demand_count=demand_count, own_rate=own_rate,
                    target_rate=target_rate, total_rate=total, direction="ul")
            elif pace > 0 and getattr(self, "log", None) is not None:
                self.log.info(
                    "UKW fairness SET %s: pace %d ms refreshed (lease=%ds, seq=%d, pending=%d, demand=%d, rate=%d/%.1f/%d B)",
                    target_link.peer, pace, lease_s, seq,
                    int(getattr(target_link, "_ukw_remote_pending", 0) or 0),
                    demand_count, own_rate, target_rate, total)
            target_link._ukw_remote_lease_until = now + lease_s
        except (ValueError, OSError):
            self.log.warning("UKW fairness command could not be sent to %s",
                             target_link.peer)
        if demand_count <= 1:
            self._ukw_release_uncontested(port, info=info)

    def _ukw_log_pace_change(
        self,
        target_link,
        *,
        old_pace: int,
        new_pace: int,
        lease_s: int,
        seq: int,
        demand_count: int,
        own_rate: int,
        target_rate: float,
        total_rate: int,
        direction: str = "ul",
    ) -> None:
        """Schreibt tatsaechliche UKW-Pace-Aenderungen ins gnos.log und Audit-Log."""
        logger = getattr(self, "log", None)
        label = "DL SET" if direction == "dl" else "SET"
        if logger is not None:
            try:
                logger.info(
                    "UKW fairness %s %s: pace %d -> %d ms (lease=%ds, seq=%d, pending=%d, demand=%d, rate=%d/%.1f/%d B)",
                    label, target_link.peer, int(old_pace), int(new_pace), int(lease_s), int(seq),
                    int(getattr(target_link, "_ukw_remote_pending", 0) or 0),
                    int(demand_count), int(own_rate), float(target_rate), int(total_rate),
                )
            except Exception:
                pass
        try:
            log_path = getattr(self.cfg, "log_path", None)
            if log_path is None:
                return
            audit_path = Path(log_path).expanduser().parent / "ukw_fairness.jsonl"
            entry = {
                "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                "dir": direction,
                "peer": str(target_link.peer),
                "old_pace_ms": int(old_pace),
                "new_pace_ms": int(new_pace),
                "lease_s": int(lease_s),
                "seq": int(seq),
                "remote_pending": int(getattr(target_link, "_ukw_remote_pending", 0) or 0),
                "demand_count": int(demand_count),
                "own_rate": int(own_rate),
                "target_rate": round(float(target_rate), 2),
                "total_rate": int(total_rate),
            }
            line = json.dumps(entry, ensure_ascii=False)
            lock = self.__dict__.setdefault("_ukw_audit_lock", threading.Lock())
            with lock:
                audit_path.parent.mkdir(parents=True, exist_ok=True)
                with open(audit_path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except Exception as exc:
            logger = getattr(self, "log", None)
            if logger is not None:
                try:
                    logger.warning("UKW fairness audit log failed: %s", exc)
                except Exception:
                    pass

    def _usable_ports(self) -> list[RadioPort]:
        """Ports fuer Erreichbarkeit, Wegwahl und Zustellung.

        Im Betrieb sind das die laufenden Ports.  Ist noch keiner gestartet
        (App vor ``start()``, Tests mit nur gesetzten Feldern), gelten die
        vorhandenen Ports - vor ``start()`` ist das der Default-Port.
        Eine App mit einem Port verhaelt sich damit auch ungestartet wie vor
        Phase 3.
        """
        running = [p for p in self.ports.values()
                   if getattr(p, "running", False)]
        return running or list(self.ports.values())

    def _explicit_port(self) -> Optional[RadioPort]:
        """Der ausdruecklich gesetzte Kontext-Port (None = keiner)."""
        return getattr(self._local, "port", None)

    def _ctx_port(self) -> RadioPort:
        """Port des aktuellen Kontexts, sonst der Default-Port."""
        return self._explicit_port() or self._default_port()

    def _ctx_session(self) -> Session:
        if self._explicit_port() is None and getattr(self, "windows", None):
            # UI-Thread ohne Kontext (Prompt, Statuszeile): die Session der
            # Verbindung im aktiven Fenster (Review 27.11.).
            try:
                session = self.window_session(self.win)
            except Exception:
                session = None
            if session is not None:
                return session
        port = self._ctx_port()
        if getattr(port, "session", None) is None:
            port.session = Session()
        return port.session

    def _prepare_slot(self, slot: "LinkSlot") -> Session:
        """Chat-Puffer und Dateiempfaenger eines Slots anlegen."""
        if slot.session is None:
            slot.session = Session()
        session = slot.session
        if session.chat is None:
            session.chat = ChatProtocol(self)
        if session.file_receiver is None:
            session.file_receiver = FileReceiver(
                receive_dir=self.cfg.get("files", "receive_dir"),
                max_size=min(self.cfg.getint("files", "max_size", 1048576),
                             chat_files.MAX_CHAT_FILE_BYTES),
                logger=self.log,
            )
        return session

    def _prepare_session(self, port: RadioPort) -> Session:
        """Chat-Puffer und Dateiempfaenger eines Ports (Slot 0) anlegen."""
        if getattr(port, "session", None) is None:
            port.session = Session()
        return self._prepare_slot(port.slots[0])

    @contextmanager
    def port_context(self, port, slot: int = 0):
        """Setzt den thread-lokalen Port- und Slot-Kontext fuer diesen Block."""
        if isinstance(port, str):
            port = self.ports.get(port)
        if isinstance(port, SlotEndpoint):
            slot = port.slot.index
            port = port.port
        if port is None:
            port = self._default_port()
        previous = getattr(self._local, "port", None)
        previous_slot = getattr(self._local, "slot", 0)
        self._local.port = port
        self._local.slot = 0 if slot is None else int(slot)
        try:
            yield port
        finally:
            self._local.port = previous
            self._local.slot = previous_slot

    def _slot_for(self, port: RadioPort) -> Optional[LinkSlot]:
        """Slot des thread-lokalen Kontexts, wenn er zu ``port`` gehoert."""
        if self._explicit_port() is port:
            index = getattr(self._local, "slot", 0) or 0
            slots = getattr(port, "slots", None)
            if slots and 0 <= index < len(slots):
                return slots[index]
            if slots:
                return slots[0]
        return None

    def _ctx_slot(self, port: Optional[RadioPort] = None) -> int:
        """Slot-Index des thread-lokalen Kontexts, sonst 0."""
        target = port if port is not None else self._ctx_port()
        slot = self._slot_for(target)
        return slot.index if slot is not None else 0

    def _ctx_endpoint(self) -> "SlotEndpoint":
        """Verbindung (Slot) des aktuellen Kontexts als Teilnehmer."""
        port = self._ctx_port()
        slot = self._slot_for(port)
        if slot is None:
            slots = getattr(port, "slots", None) or []
            if not slots:
                return port
            slot = slots[0]
        return slot.endpoint

    def _convers_endpoints(self) -> list:
        """Alle Verbindungen aller Ports (Slot 0 zuerst, Portreihenfolge)."""
        found = []
        for port in self.ports.values():
            slots = getattr(port, "slots", None)
            if not slots:
                found.append(port)
                continue
            for slot in slots:
                found.append(slot.endpoint)
        return found

    def _window_slot(self, win: Optional[Window] = None) -> int:
        """Slot-Index der Verbindung im aktiven Fenster, sonst 0."""
        win = self.win if win is None else win
        port = self.window_port(win)
        if win is not None and win.full_call:
            slot = port.find_slot_for_call(win.full_call)
            if slot is not None:
                return slot.index
            for slot in port.slots:
                if (getattr(slot, "purpose", "") == "relay"
                        and (getattr(slot, "relay_peer", "") or "").upper()
                        == win.full_call.upper()):
                    return slot.index
        if win is not None and win.target:
            for slot in port.slots:
                link = slot.link
                if link is None:
                    continue
                peer = (getattr(link, "peer_call", "") or "").upper()
                if peer and peer.split("-")[0] == win.target.upper():
                    return slot.index
        return 0

    # -- 1:1-Chat-Relay (FlexNet-nah, Knotenketten) ---------------------
    def _relay(self):
        """RelayManager lazy laden (Modul gnos_ng/relay.py)."""
        mgr = getattr(self, "_relay_manager", None)
        if mgr is None:
            lock = getattr(self, "_relay_init_lock", None)
            if lock is None:
                lock = threading.RLock()
                self._relay_init_lock = lock
            with lock:
                mgr = getattr(self, "_relay_manager", None)
                if mgr is None:
                    from .relay import RelayManager
                    mgr = RelayManager(self)
                    self._relay_manager = mgr
        return mgr

    def _relay_on(self) -> bool:
        try:
            # Relay braucht eine aktive Mesh-Routen-Topologie; ohne sie direkt rufen.
            if not getattr(self, "_rmesh_on", False):
                return False
            return bool(self.cfg.getbool("mesh_route", "chat_relay", False))
        except Exception:
            return False

    def _relay_slot(self, port_name, slot_index):
        port = self.ports.get(str(port_name or ""))
        if port is None:
            return None
        slots = getattr(port, "slots", None) or []
        try:
            index = int(slot_index)
        except (TypeError, ValueError):
            return None
        if not (0 <= index < len(slots)):
            return None
        return port, slots[index]

    def _relay_slot_current(self):
        port = self._ctx_port()
        slot = self._slot_for(port)
        if slot is None and getattr(self, "win", None) is not None:
            try:
                index = self._window_slot(self.win)
                slots = getattr(port, "slots", None) or []
                if 0 <= index < len(slots):
                    slot = slots[index]
            except Exception:
                slot = None
        return port, slot

    def _relay_slot_for_window(self, win):
        port = self.window_port(win)
        index = self._window_slot(win)
        slots = getattr(port, "slots", None) or []
        if 0 <= index < len(slots) and getattr(slots[index], "purpose", "") == "relay":
            return port, slots[index]
        return None

    def _slot_peer(self, port, slot) -> str:
        if slot is not None and getattr(slot, "purpose", "") == "relay":
            try:
                return (self._relay().peer_for_slot(port.name, slot.index) or "").upper()
            except Exception:
                return (getattr(slot, "relay_peer", "") or "").upper()
        link = (getattr(slot, "link", None) if slot is not None
                else getattr(port, "link", None))
        return (getattr(link, "peer_call", "") or "").upper() if link else ""

    def _relay_line_send(self, line: str) -> bool:
        """Eine GNOS/1-Zeile senden: ueber Relay-Slot oder normalen Link."""
        port, slot = self._relay_slot_current()
        if (port is not None and slot is not None
                and getattr(slot, "purpose", "") == "relay"):
            try:
                return bool(self._relay().send_from_endpoint(port.name, slot.index, line))
            except Exception:
                self.log.exception("relay send failed")
                return False
        link = self.link
        if not link or not link.connected:
            return False
        try:
            return bool(link.send_data((line + "\n").encode("utf-8", "replace")))
        except Exception:
            return False

    def _relay_incoming_slot(self, port, slot) -> None:
        try:
            self._relay().attach_incoming(port.name, slot.index)
        except Exception:
            self.log.exception("relay attach failed")

    # Hooks fuer gnos_ng.relay.RelayManager
    def relay_hook_resolve_port(self, next_call: str) -> str:
        try:
            return self.rmesh_relay_next_port(next_call) or ""
        except Exception:
            return ""

    def relay_hook_start_link(self, circuit, side: str, next_call: str):
        port_name = self.relay_hook_resolve_port(next_call)
        if not port_name:
            return None
        port = self.ports.get(port_name)
        if port is None or port not in self._usable_ports():
            return None
        if getattr(port, "link_mode", "") != "ax25" or self._has_cap("vara", port):
            return None
        try:
            slot = port.acquire_slot(reserve=30.0)
        except TypeError:
            slot = port.acquire_slot()
        if slot is None:
            return None
        from .relay import relay_address
        from . import ax25 as _ax25
        with self.port_context(port, slot.index):
            slot.purpose = "relay"
            slot.busy = True
            slot.relay_peer = (circuit.dst
                               if getattr(circuit, "role", "") == "caller" else "")
            link = slot.link
            ok = False
            if link is not None:
                try:
                    link._default_local = _ax25.parse_call(self.cfg.local_call)
                    ok = bool(link.connect(relay_address(next_call), tries=2))
                except Exception:
                    self.log.exception("relay connect failed")
            if not ok:
                self.log.info("relay: connect to %s failed (%s, sid=%s)",
                              next_call, port.name,
                              getattr(circuit, "sid", ""))
                slot.purpose = "chat"
                slot.busy = False
                slot.relay_peer = ""
                try:
                    port.release_slot(slot)
                except Exception:
                    pass
                return None
            self.log.info("relay: calling %s (%s, sid=%s, role=%s)",
                          relay_address(next_call), port.name,
                          getattr(circuit, "sid", ""),
                          getattr(circuit, "role", ""))
        try:
            port.release_slot(slot)
        except Exception:
            pass
        return (port.name, slot.index)

    def relay_hook_send_line(self, port_name: str, slot_index: int, text: str) -> bool:
        found = self._relay_slot(port_name, slot_index)
        if found is None:
            return False
        port, slot = found
        link = slot.link
        if link is None or not getattr(link, "connected", False):
            return False
        with self.port_context(port, slot.index):
            try:
                return bool(link.send_data((text + "\n").encode("utf-8", "replace")))
            except Exception:
                return False

    def relay_hook_pending(self, port_name: str, slot_index: int) -> int:
        found = self._relay_slot(port_name, slot_index)
        if found is None:
            return 999
        link = found[1].link
        if link is None or not getattr(link, "connected", False):
            return 999
        try:
            return int(link.pending_frames())
        except Exception:
            return 999

    def relay_hook_close_link(self, port_name: str, slot_index: int,
                              reason: str) -> None:
        found = self._relay_slot(port_name, slot_index)
        if found is None:
            return
        port, slot = found
        with self.port_context(port, slot.index):
            link = slot.link
            if link is not None and str(getattr(link, "state", "")) != "disconnected":
                try:
                    if getattr(link, "connected", False):
                        link.hard_disconnect(reason or "relay closed")
                    else:
                        link.disconnect()
                except Exception:
                    self.log.exception("relay close link")
            slot.purpose = "chat"
            slot.busy = False
            slot.relay_peer = ""
            try:
                slot.session.mode = "command"
            except Exception:
                pass
            try:
                port.release_slot(slot)
            except Exception:
                pass

    def relay_hook_endpoint(self, circuit, event: str, info: dict) -> None:
        info = dict(info or {})
        role = info.get("role") or getattr(circuit, "role", "")
        peer = info.get("peer") or (circuit.dst if role == "caller" else circuit.src)
        peer = (peer or "").upper()
        port_name = info.get("port", "")
        try:
            slot_index = int(info.get("slot", 0) or 0)
        except (TypeError, ValueError):
            slot_index = 0
        reason = str(info.get("reason", "") or "")
        found = self._relay_slot(port_name, slot_index)
        if found is None:
            return
        port, slot = found
        with self.port_context(port, slot.index):
            if event == "connected":
                slot.purpose = "relay"
                slot.busy = True
                slot.relay_peer = peer
                self._prepare_slot(slot)
                win = self.ensure_window(peer, port, exact=True,
                                         prefer=self.win if role == "caller" else None)
                win.set_target(peer)
                win.set_status("connected", peer)
                if role == "caller":
                    win.add(f"*** Connected to {peer} (relay).", "info")
                    self.set_active(win.index - 1)
                    self.mode = "chat"
                    self.sound("chat")
                    self.send_hello()
                else:
                    win.add(f"*** Relay incoming from {peer}.", "info")
                    self.mode = "chat"
                    self.sound("chat")
                self.link_busy = True
                self._stats_daily("conn_total")
                self._log_monitor("SYS", None,
                                  error=f"relay connected: {peer} ({role})")
                self.log.info("relay connected: peer=%s role=%s port=%s slot=%s sid=%s",
                              peer, role, port.name, slot.index,
                              getattr(circuit, "sid", ""))
                return
            if event in ("failed", "closed"):
                win = self.find_window(peer, port) if peer else None
                if win is not None:
                    win.set_status("disconnected", peer)
                    if event == "failed":
                        win.add(f"*** Relay connection to {peer} failed: "
                                f"{reason or 'error'}.", "warn")
                    else:
                        win.add(f"*** Relay connection closed ({reason or 'closed'}).",
                                "info")
                self._log_monitor("SYS", None,
                                  error=f"relay {event}: {peer} {reason}".strip())
                self.log.info("relay %s: peer=%s role=%s reason=%s port=%s slot=%s sid=%s",
                              event, peer, role, reason or "-", port.name,
                              slot.index, getattr(circuit, "sid", ""))
                slot.purpose = "chat"
                slot.busy = False
                slot.relay_peer = ""
                try:
                    slot.session.mode = "command"
                except Exception:
                    pass
                if role == "caller":
                    ctx = self._relay_ctx.pop(getattr(circuit, "sid", ""), None)
                    if (event == "failed" and ctx and not ctx.get("forced")
                            and reason != "manual"):
                        self._relay_retry_fallback(ctx, reason)
                return

    def relay_hook_deliver(self, circuit, port_name: str, slot_index: int,
                           line: str) -> None:
        found = self._relay_slot(port_name, slot_index)
        if found is None:
            return
        port, slot = found
        role = getattr(circuit, "role", "")
        peer = (circuit.dst if role == "caller" else circuit.src).upper()
        with self.port_context(port, slot.index):
            self._prepare_slot(slot)
            slot.relay_peer = peer
            cmd = line.split(" ", 2)[1] if line.startswith("GNOS/1 ") else line.split(" ", 1)[0]
            self.log.info("relay data: %s from %s (sid=%s)", cmd, peer,
                          getattr(circuit, "sid", ""))
            try:
                slot.session.chat.handle(line, peer)
            except Exception:
                self.log.exception("relay deliver failed")

    def _relay_fallback_via(self, target: str, explicit,
                            reason: str, routes: Optional[list] = None) -> None:
        routes = list(routes or [])
        if routes:
            if self._start_relay_connect(target, explicit, routes, forced=False):
                return
        attempts = []
        try:
            attempts = self._chat_route_attempts(target, explicit) or []
        except Exception:
            attempts = []
        if attempts:
            first = attempts[0]
            self.system(f"Relay failed ({reason or 'error'}); trying via "
                        f"{', '.join(first.get('digis') or [])}.", "warn")
            threading.Thread(
                target=self._connect_target,
                args=(target, first.get("port"), list(first.get("digis") or [])),
                kwargs={"attempts": attempts, "attempt_index": 0},
                name="relay-fallback-via", daemon=True).start()
            return
        self.system(f"Relay connection to {target} failed: {reason or 'error'}.",
                    "warn")

    def _relay_retry_fallback(self, ctx: dict, reason: str) -> None:
        target = ctx.get("target", "")
        explicit = ctx.get("port") or None
        routes = list(ctx.get("routes") or [])
        tried = set(ctx.get("tried") or ())
        base = dict(ctx)
        base["routes"] = routes
        base["tried"] = tried
        remaining = []
        for route in routes:
            key = tuple(route.get("intermediates") or ())
            if key and key not in tried:
                remaining.append(route)
        if remaining:
            if self._start_relay_connect(target, explicit, remaining,
                                         forced=False, base_ctx=base):
                return
        self._relay_fallback_via(target, explicit, reason)

    def _relay_target_direct(self, target: str) -> bool:
        """Ziel ist direkter Nachbar (dann kein Relay/keine Routensuche)."""
        try:
            routes = self._rmesh_routes_for((target or "").strip().upper())
            if any(route.hops < 2 for route in routes):
                return True
        except Exception:
            pass
        try:
            if self.rmesh_direct_ports((target or "").strip().upper()):
                return True
        except Exception:
            pass
        return False

    def _start_relay_route_search(self, target: str, explicit,
                                  forced: bool = False) -> None:
        """Ohne bekannte Mesh-Route: DSR-Suche starten und im Hintergrund auf
        die Route warten; danach Relay starten, sonst Via-Fallback."""
        target = (target or "").strip().upper()
        if not target:
            return
        lock = getattr(self, "_relay_search_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._relay_search_lock = lock
        searches = getattr(self, "_relay_searches", None)
        if searches is None:
            searches = set()
            self._relay_searches = searches
        with lock:
            if target in searches:
                self.system(f"Route search for {target} is already running.", "info")
                return
            searches.add(target)
        self.system(f"Searching mesh route to {target} (DSR) ...", "info")

        def worker() -> None:
            routes = []
            try:
                state = ""
                core = getattr(self, "_rmesh_core", None)
                if core is not None:
                    try:
                        res = core.find(target, reason="chat")
                        if isinstance(res, dict):
                            state = str(res.get("state", ""))
                    except Exception:
                        self.log.exception("relay route search failed")
                deadline = time.time() + 30.0
                while time.time() < deadline:
                    try:
                        routes = self.rmesh_relay_routes(target) or []
                    except Exception:
                        routes = []
                    if routes:
                        break
                    if state in ("backoff", "rate_limited"):
                        break
                    state = ""
                    time.sleep(0.25)
                if routes:
                    if not self._start_relay_connect(target, explicit, routes,
                                                     forced=forced):
                        if forced:
                            return
                        self._relay_fallback_via(target, explicit, "no_relay_route")
                    return
                if forced:
                    self.system(f"No relay route to {target} (DSR search without answer).",
                                "warn")
                    return
                attempts = []
                try:
                    attempts = self._chat_route_attempts(target, explicit) or []
                except Exception:
                    attempts = []
                if attempts:
                    first = attempts[0]
                    self.system(f"No relay route to {target} after DSR search; "
                                f"trying via {', '.join(first.get('digis') or [])}.",
                                "warn")
                    self._connect_target(
                        target, first.get("port"), list(first.get("digis") or []),
                        attempts=attempts,
                    )
                else:
                    self._connect_target(target, explicit)
            finally:
                with lock:
                    searches.discard(target)

        threading.Thread(target=worker, name="relay-route-search", daemon=True).start()

    def _start_relay_connect(self, target: str, explicit,
                             relay_routes: list, forced: bool = False,
                             base_ctx: Optional[dict] = None) -> bool:
        target = (target or "").strip().upper()
        routes = list(relay_routes or [])
        if not routes:
            return False
        route = routes[0]
        intermediates = [str(c).upper() for c in (route.get("intermediates") or [])]
        if not intermediates:
            return False
        try:
            res = self._relay().start_call(target, intermediates)
        except Exception:
            self.log.exception("relay start failed")
            res = {"ok": False, "error": "error"}
        if not res.get("ok"):
            err = str(res.get("error", "error") or "error")
            if forced:
                self.system(f"Relay connection to {target} not started: {err}.",
                            "warn")
                return True
            base = dict(base_ctx or {})
            base["intermediates"] = tuple(intermediates)
            base["tried"] = set(base.get("tried") or ()) | {tuple(intermediates)}
            base["routes"] = routes[1:] + list(base.get("routes") or [])
            next_routes = [r for r in base["routes"]
                           if tuple(r.get("intermediates") or ()) not in base["tried"]]
            if next_routes:
                base["routes"] = [r for r in base["routes"] if r not in next_routes]
                if self._start_relay_connect(target, explicit, next_routes,
                                             forced=False, base_ctx=base):
                    return True
            self._relay_fallback_via(target, explicit, err)
            return True
        sid = str(res.get("sid", "") or "")
        port_name = str(res.get("port", "") or "")
        try:
            slot_index = int(res.get("slot", 0) or 0)
        except (TypeError, ValueError):
            slot_index = 0
        ctx = dict(base_ctx or {})
        ctx.update({
            "target": target, "port": explicit or "", "forced": bool(forced),
            "intermediates": tuple(intermediates),
            "routes": list(routes[1:]) + list(ctx.get("routes") or []),
            "tried": set(ctx.get("tried") or ()) | {tuple(intermediates)},
            "sid": sid, "slot": (port_name, slot_index),
        })
        self._relay_ctx[sid] = ctx
        port = self.ports.get(port_name)
        if port is not None:
            with self.port_context(port, slot_index):
                win = self.ensure_window(target, port, exact=True, prefer=self.win)
                win.set_target(target)
                win.set_status("calling", target)
                win.add(f"*** Connecting to {target} (relay via "
                        f"{','.join(intermediates)}) ...", "info")
                self.set_active(win.index - 1)
        return True

    def _run_in_port(self, port: RadioPort, func, *args, **kwargs):
        return self._run_in_slot(port, 0, func, *args, **kwargs)

    def _run_in_slot(self, port: RadioPort, slot: int, func, *args, **kwargs):
        with self.port_context(port, slot):
            return func(*args, **kwargs)

    def _current_port_name(self) -> str:
        return self._ctx_port().name

    def window_port(self, win: Optional[Window] = None) -> RadioPort:
        """Port eines Fensters (Funkfenster: Fensterkennung = Portname)."""
        win = self.win if win is None else win
        if win is not None and self._is_radio_window(win):
            return self.ports.get(win.transport) or self._default_port()
        return self._default_port()

    def window_link(self, win: Optional[Window] = None):
        """Link des Slots, der zum aktiven Fenster gehoert (Statusleiste)."""
        win = self.win if win is None else win
        port = self.window_port(win)
        index = self._window_slot(win)
        slots = port.slots
        return slots[index].link if 0 <= index < len(slots) else None

    def window_session(self, win: Optional[Window] = None) -> Session:
        """Session des Slots, der zum aktiven Fenster gehoert."""
        win = self.win if win is None else win
        port = self.window_port(win)
        index = self._window_slot(win)
        slots = port.slots
        return slots[index].session if 0 <= index < len(slots) else None

    @staticmethod
    def _is_radio_window(win: Window) -> bool:
        return (not win.readonly
                and win.transport not in NON_RADIO_TRANSPORTS)

    def _apply_window_prefix(self, win: Window) -> None:
        multi = len([p for p in self.ports.values()
                     if getattr(p, "running", False)]) > 1
        win.port_prefix = (win.transport
                           if multi and self._is_radio_window(win) else "")

    def _refresh_port_prefixes(self) -> None:
        """Bei mehreren laufenden Ports den Port im Fenstertitel zeigen."""
        for win in self.windows:
            self._apply_window_prefix(win)

    def _has_cap(self, cap: str, port: Optional[RadioPort] = None) -> bool:
        """Faehigkeit eines Ports (statt ``link_mode``-Abfragen, auftrag.md 3.4).

        ``port`` ist der an den Rueckruf gebundene Port; ohne Angabe gilt der
        Port des aktuellen Kontexts.
        """
        target = port if port is not None else self._ctx_port()
        return cap in target.caps

    # Die bisherigen Einzelfelder bleiben als Properties erhalten, damit
    # unveraenderter Code und bestehende Tests weiterlaufen.  Sie wirken auf
    # den Port des aktuellen Kontexts (Rueckruf, Bedieneingabe, Mailzustellung).
    @property
    def link(self):
        return self._ctx_port().link

    @link.setter
    def link(self, value) -> None:
        self._ctx_port().link = value

    @property
    def kiss(self):
        return self._ctx_port().transport

    @kiss.setter
    def kiss(self, value) -> None:
        self._ctx_port().transport = value

    @property
    def beacon_kiss(self):
        return self._ctx_port().beacon_kiss

    @beacon_kiss.setter
    def beacon_kiss(self, value) -> None:
        self._ctx_port().beacon_kiss = value

    @property
    def link_mode(self) -> str:
        return self._ctx_port().link_mode

    @link_mode.setter
    def link_mode(self, value: str) -> None:
        port = self._ctx_port()
        port.link_mode = value
        if value in ("mercury", "ax25", "none"):
            # Faehigkeiten der Betriebsart.  Bestehende Tests setzen nur
            # link_mode; alle Abfragen richten sich seither nach caps.
            port.caps = caps_for_modem(value)

    @property
    def link_busy(self) -> bool:
        return self._ctx_port().busy

    @link_busy.setter
    def link_busy(self, value: bool) -> None:
        self._ctx_port().busy = value

    @property
    def link_purpose(self) -> str:
        return self._ctx_port().purpose

    @link_purpose.setter
    def link_purpose(self, value: str) -> None:
        self._ctx_port().purpose = value

    @property
    def connected_event(self) -> threading.Event:
        return self._ctx_port().connected_event

    @connected_event.setter
    def connected_event(self, value: threading.Event) -> None:
        self._ctx_port().connected_event = value

    @property
    def disconnected_event(self) -> threading.Event:
        return self._ctx_port().disconnected_event

    @disconnected_event.setter
    def disconnected_event(self, value: threading.Event) -> None:
        self._ctx_port().disconnected_event = value

    # -- Verbindungszustand (Session) ------------------------------------
    peer_caps = _session_field("peer_caps")
    convers = _session_field("convers")
    pending_invite = _session_field("pending_invite")
    convers_confirm_id = _session_field("convers_confirm_id")
    bridge_channel = _session_field("bridge_channel")
    smtp_client = _session_field("smtp_client")
    smtp_server = _session_field("smtp_server")
    smtp_call = _session_field("smtp_call")
    smtp_messages = _session_field("smtp_messages")
    smtp_index = _session_field("smtp_index")
    smtp_timer = _session_field("smtp_timer")
    mercury_smtp_pending = _session_field("mercury_smtp_pending")
    mercury_mail_result = _session_field("mercury_mail_result")
    mercury_mail_id = _session_field("mercury_mail_id")
    mercury_mail_event = _session_field("mercury_mail_event")
    ping_event = _session_field("ping_event")
    ping_nonce = _session_field("ping_nonce")
    ping_ms = _session_field("ping_ms")
    ping_running = _session_field("ping_running")
    _ping_thread = _session_field("_ping_thread")
    box = _session_field("box")
    upload_req = _session_field("upload_req")
    call_aborted = _session_field("call_aborted")
    file_sender = _session_field("file_sender")
    file_acks = _session_field("file_acks")
    file_lock = _session_field("file_lock")
    file_cancel = _session_field("file_cancel")
    file_progress = _session_field("file_progress")
    _file_progress_ts = _session_field("_file_progress_ts")
    _kiss_state = _session_field("_kiss_state")
    _mail_parts = _session_field("_mail_parts")
    _mail_on_link = _session_field("_mail_on_link")
    _send_waiting = _session_field("_send_waiting")
    _hello_sent = _session_field("hello_sent")

    @property
    def chat(self) -> ChatProtocol:
        session = self._ctx_session()
        if session.chat is None:
            session.chat = ChatProtocol(self)
        return session.chat

    @chat.setter
    def chat(self, value) -> None:
        self._ctx_session().chat = value

    @property
    def file_receiver(self) -> FileReceiver:
        session = self._ctx_session()
        if session.file_receiver is None:
            session.file_receiver = FileReceiver(
                receive_dir=self.cfg.get("files", "receive_dir"),
                max_size=min(self.cfg.getint("files", "max_size", 1048576),
                             chat_files.MAX_CHAT_FILE_BYTES),
                logger=self.log,
            )
        return session.file_receiver

    @file_receiver.setter
    def file_receiver(self, value) -> None:
        self._ctx_session().file_receiver = value

    def _peer_hello_event(self) -> threading.Event:
        return self._ctx_session().peer_hello_event

    def _mode_port(self) -> RadioPort:
        """Port, dessen Betriebsart die Oberflaeche zeigt."""
        explicit = self._explicit_port()
        if explicit is not None:
            return explicit
        return self.window_port(self.win)

    def _in_ui_context(self) -> bool:
        """True im UI-Thread ohne Port-Kontext oder innerhalb von submit()/cancel_mode()."""
        return self._explicit_port() is None or bool(
            getattr(self._local, "in_submit", False))

    @property
    def mode(self) -> str:
        """Eingabebetriebsart der Oberflaeche.

        ``compose``/``bbs`` gehoeren zu dem Fenster, in dem sie begonnen
        wurden (live 29.11.: jedes Fenster ist ein eigener Kanal - eine in
        Fenster 2 begonnene Mail schluckte die Chatzeile in Fenster 1); eine
        Verbindungsbetriebsart gehoert
        zur Session des Ports.  Im UI-Kontext zaehlt das aktive Fenster (samt
        offenem Eingabedialog), in Hintergrund-Rueckrufen immer nur die
        Verbindungs-Session des jeweiligen Slots (Befund H18/K12).
        """
        in_ui = self._in_ui_context()
        if in_ui and self._ui_mode in DIALOG_MODES and not self._dialog_elsewhere():
            return self._ui_mode
        if self._explicit_port() is None:
            # UI-Thread ohne Kontext: die Session der Verbindung im aktiven
            # Fenster, nicht Slot 0 (Review 27.11.: Convers auf Slot 1 zeigte
            # im Prompt "Chat 2>" statt "#gnos>").
            try:
                session = self.window_session(self.win)
            except Exception:
                session = None
            if session is None:
                session = self._mode_port().session
        else:
            session = self._mode_port().session
        if session is not None and session.mode in CONNECTION_MODES:
            return session.mode
        if not in_ui:
            return "command"
        return "command" if self._ui_mode in DIALOG_MODES else self._ui_mode

    @mode.setter
    def mode(self, value: str) -> None:
        port = self._mode_port()
        if port.session is None:
            port.session = Session()
        in_ui = self._in_ui_context()
        # Aendert sich etwas im Hintergrund oder an einem anderen Fenster,
        # bleibt ein offener Eingabedialog (compose/bbs) unberuehrt (H18).
        elsewhere = self._dialog_elsewhere()
        if value in CONNECTION_MODES:
            port.session.mode = value
            if in_ui and self._ui_mode in DIALOG_MODES and not elsewhere:
                self._ui_mode = "command"
        elif value in DIALOG_MODES:
            self._ui_mode = value
            self._dialog_window = self.win
        else:
            if in_ui and not elsewhere:
                self._ui_mode = value
            if value == "command":
                if not in_ui or not (self.link and self.link.connected):
                    port.session.mode = "command"
                elif (port.session.mode not in ("smtp-server", "smtp-client")
                      and self._link_in_active_window()):
                    port.session.mode = "command"

    # Fenster, in dem der offene Eingabedialog (Mail/Postfach) laeuft.
    _dialog_window = None

    def _dialog_elsewhere(self) -> bool:
        """Laeuft ein Dialog in einem anderen als dem aktiven Fenster?"""
        return (self._ui_mode in DIALOG_MODES and self._dialog_window is not None
                and self._dialog_window is not self.win)

    def _dialog_blocks_new(self) -> bool:
        """Nur ein Dialog zur selben Zeit: sonst ginge der erste verloren."""
        if not self._dialog_elsewhere():
            return False
        what = "A mail is being written" if self.compose else "The mailbox is open"
        self.system(f"{what} in window {self.window_number(self._dialog_window)} - "
                    f"finish it there first.", "warn")
        return True

    # ==================================================================
    # Start/Stop
    # ==================================================================
    @staticmethod
    def _modem_endpoint(pcfg) -> tuple[str, int]:
        """host:port, auf dem das Modem eines Ports erreichbar ist."""
        if pcfg.modem == "mercury":
            return pcfg.host, pcfg.port
        if pcfg.modem == "direwolf":
            return pcfg.host, pcfg.kiss_port or DIREWOLF_KISS_PORT
        return pcfg.host, pcfg.kiss_port or pcfg.port

    def _modem_endpoints(self, pcfg) -> list[tuple[str, int]]:
        """Alle Endpunkte, die ein Port im Betrieb belegen kann.

        ``auto`` hat zwei (Mercury-ARQ und Direwolf-KISS), unter ``--modem``
        nur den des erzwungenen Modems; ein von ``--modem`` abgeschalteter
        Port belegt keinen (Review 27.11.).
        """
        if pcfg.modem == "none":
            return []
        forced = getattr(self.cfg, "force_modem", "") or ""
        if pcfg.modem == "auto":
            mercury = (pcfg.host, pcfg.port)
            direwolf = (pcfg.host, pcfg.kiss_port or DIREWOLF_KISS_PORT)
            if forced == "mercury":
                return [mercury]
            if forced == "direwolf":
                return [direwolf]
            return [mercury, direwolf]
        if forced and (RadioPort.modem_kind(pcfg.modem)
                       != RadioPort.modem_kind(forced)):
            return []
        return [self._modem_endpoint(pcfg)]

    def _check_port_endpoints(self, port_cfgs) -> None:
        """Zwei aktive Ports mit demselben Modem-Endpunkt sind ein Fehler."""
        seen: dict[tuple[str, int], str] = {}
        for pcfg in port_cfgs:
            for endpoint in self._modem_endpoints(pcfg):
                if endpoint in seen and seen[endpoint] != pcfg.name:
                    raise StartCheckError(
                        f"ports {seen[endpoint]} and {pcfg.name} use the same "
                        f"modem endpoint {endpoint[0]}:{endpoint[1]}")
                seen[endpoint] = pcfg.name

    def _report_forced_modem(self, forced: str) -> None:
        """Startmeldung fuer ``--modem``; Warnung ohne passenden Port."""
        label = "ax25" if forced == "direwolf" else forced
        kind = RadioPort.modem_kind(forced)
        matching = [p.name for p in self.ports.values()
                    if p.cfg.modem == "auto"
                    or RadioPort.modem_kind(p.cfg.modem) == kind]
        if matching:
            self.system(f"Start parameter --modem {label}: radio only via "
                        f"{forced} ({', '.join(matching)}); CAT switching off.",
                        "info")
        else:
            self.system(f"Start parameter --modem {label}: no {label} port is "
                        f"configured - no radio operation (MeshCom/telnet "
                        f"only).", "warn")

    def _abort_start(self, exc: Exception) -> None:
        self.running = False
        self._start_aborted = True
        self.system(f"Start aborted: {exc}", "warn")
        if self.log:
            # Nicht jeder Test-Logger hat ``error``; Startabbrueche melden
            # wie die uebrigen Stellen eine Warnung.
            self.log.warning("start aborted: %s", exc)

    def start(self) -> None:
        # Ohne --msg-all bleiben die Startmeldungen im Log; auf den Schirm
        # kommen nur Probleme und am Ende eine Zusammenfassung.
        self._quiet_mode = bool(getattr(self.cfg, "quiet_start", False))
        self._quiet_start = self.simple_ui or self._quiet_mode
        self._quiet_until = 0.0
        self._start_problems = 0
        self.running = True
        self._stop.clear()

        # Alle aktiven Ports aufbauen und starten (Phase 3).
        port_cfgs = self.cfg.ports()
        try:
            self._check_port_endpoints(port_cfgs)
        except StartCheckError as exc:
            self._abort_start(exc)
            raise
        self.ports = {pcfg.name: build_port(self, pcfg) for pcfg in port_cfgs}
        default_name = self.cfg.default_port_name()
        if default_name not in self.ports:
            default_name = port_cfgs[0].name
        self.default_port_name = default_name
        if self.cfg.room_enabled:
            self.log.info("convers room enabled: %s -> %s (radio)",
                          self.cfg.room_call, self.cfg.room_channel)
            self.convers_room()          # Verlauf gleich laden und mitschreiben
        elif self.cfg.getbool("convers", "room_enabled", False):
            self.log.warning("convers room off: %s is already used by this station",
                             self.cfg.room_call)
        self._start_hamnet_watch()
        if self.cfg.bbs_enabled:
            self.log.info("mailbox enabled: %s (radio only)", self.cfg.bbs_call)
        self._init_bbs_sync_startup()
        self._init_bbs_fwd_startup()
        # Freie Funk-Chatfenster gehoeren dem Default-Port.
        for win in self.windows:
            if self._is_radio_window(win) and not win.target:
                win.transport = default_name
        for port in self.ports.values():
            if port.session is None:
                port.session = Session()
            self._prepare_session(port)
            port.disconnected_event.set()

        forced = getattr(self.cfg, "force_modem", "") or ""
        if forced:
            # --modem: Ports der anderen Betriebsart bleiben aus (RadioPort.
            # start), also auch kein Mercury-Autostart fuer sie.
            uses_mercury = forced == "mercury" and any(
                p.modem == "mercury" for p in port_cfgs)
        else:
            uses_mercury = any(p.modem == "mercury" for p in port_cfgs)

        # Startpruefung (auftrag.md 8.10): fremder Mercury, belegte
        # Listen-Ports, Datenpfad einer anderen laufenden Instanz.
        try:
            run_start_checks(self.cfg, uses_mercury=uses_mercury)
        except StartCheckError as exc:
            self._abort_start(exc)
            raise
        write_instance_lock(self.cfg)
        self._mailgw_start()

        if uses_mercury:
            # Mercury-Autostart gilt nur fuer den Mercury-Port; Direwolf
            # startet RadioPort selbst ([port:<name>] autostart).
            self._autostart_mercury()

        for port in self.ports.values():
            with self.port_context(port):
                port.start()
        if forced:
            self._report_forced_modem(forced)

        self.dispatcher.start()
        watchdog_thread = threading.Thread(target=self._file_watchdog, name="file-watchdog",
                                           daemon=True)
        watchdog_thread.start()
        self._threads.append(watchdog_thread)

        # MeshCom-Client: kein Convers, daher auch kein lokaler Telnet-Raum
        # (seine Zeilen haetten kein sichtbares Fenster).
        if self.cfg.getbool("telnet", "enabled", True) and not self.simple_ui:
            self.telnet = TelnetServer(self, self.cfg, self.log)
            if self.telnet.start():
                self.system(
                    f"Telnet/convers on {self.telnet.host}:{self.telnet.port} "
                    f"(login: callsign/callsign).",
                    "info",
                )
            else:
                self.system("Telnet server could not be started "
                            "(port in use?).", "warn")
                self.telnet = None

        self._start_meshcom()
        self._aprs_start()
        self._refresh_mheard()
        t = threading.Thread(target=self._run_timer, name="gnos-timer", daemon=True)
        t.start()
        self._threads.append(t)
        # Immer starten: fake on/off soll auch nachtraeglich wirken.
        t = threading.Thread(target=self._run_fake_traffic, name="fake-traffic", daemon=True)
        t.start()
        self._threads.append(t)

        self._refresh_port_prefixes()
        # Der Web-Stopp darf kein spaeter startendes Subsystem verpassen.
        with self._shutdown_lock:
            if self._web_wanted():
                self._web_start()
            else:
                # Neustart-Markierung auch bei deaktiviertem Web entfernen
                os.environ.pop("GNOS_NO_BROWSER", None)
            self._start_updater()

        if self.simple_ui:
            self._quiet_start = False
            node = (getattr(self.meshcom, "node_call", "") or
                    self.cfg.get("meshcom", "node_call", "") or "-")
            bbs = self._forwarder() or "-"
            self.system(f"OK - configuration loaded. {self.cfg.mesh_call}, node {node}, "
                        f"BBS {bbs}. 'help' shows the commands.", "ok")
            self._warn_invalid_config_callsigns()
            return
        if self._quiet_mode:
            self._finish_quiet_start()
            return
        if len(self.ports) > 1:
            listing = ", ".join(
                f"{name} ({p.effective_modem if p.cfg.modem == 'auto' else p.modem})"
                for name, p in self.ports.items())
            self.system(f"gnos-ng started - {self.cfg.local_call}, "
                        f"ports {listing}")
        elif (self.link_mode == "none"
              and self._default_port().cfg.modem != "auto"):
            self.system(f"gnos-ng started - {self.cfg.local_call}, MeshCom only "
                        f"(no radio/Mercury)")
        elif (self._default_port().cfg.modem == "auto"
              and not self._default_port().caps):
            self.system(f"gnos-ng started - {self.cfg.local_call}, no modem "
                        f"(modem = auto, CAT gave no usable band/mode)")
        elif self._has_cap("vara"):
            host, modem_port = self._default_port().modem_endpoint()
            self.system(f"gnos-ng started - {self.cfg.local_call}, Mercury "
                        f"{host}:{modem_port}")
        else:
            port = self._default_port()
            host, modem_port = port.modem_endpoint()
            kind = ("Direwolf" if port.effective_modem == "direwolf"
                    else "AX.25")
            self.system(f"gnos-ng started - {self.cfg.local_call}, {kind} "
                        f"{host}:{modem_port} (port {self.default_port_name})")
        self.system(f"Configuration: {self.cfg.path}")
        self.system("Help with 'help'." + ("" if not any(
            p.caps for p in self.ports.values())
            else " Connect with 'c <call>'."))
        self._warn_invalid_config_callsigns()

    # So lange nach dem Start bleiben Nachzuegler (Modem verbunden, Band
    # gewaehlt) still; die erste Eingabe beendet das sofort.
    QUIET_AFTER_START = 6.0

    def _finish_quiet_start(self) -> None:
        """Eine Zeile zum Start: alles in Ordnung oder wie viele Probleme."""
        self._warn_invalid_config_callsigns()
        radio = []
        deadline = time.time() + 3.0
        for name, port in self.ports.items():
            if port.cfg.modem == "none" or getattr(self.cfg, "force_modem", ""):
                continue
            if not port.caps:
                self.system(f"{name}: no radio modem active.", "warn")
                continue
            transport = port.transport
            while (transport is not None and not transport.is_connected()
                   and time.time() < deadline):
                time.sleep(0.1)
            if transport is not None and not transport.is_connected():
                host, number = port.modem_endpoint()
                self.system(f"{name}: modem not reachable ({host}:{number}).", "warn")
                continue
            kind = port.effective_modem if port.cfg.modem == "auto" else port.modem
            radio.append(f"{name} {kind}")
        parts = [self.cfg.local_call]
        if radio:
            parts.append("radio " + ", ".join(radio))
        if self.meshcom:
            node = (getattr(self.meshcom, "node_call", "")
                    or self.cfg.get("meshcom", "node_call", "") or "-")
            parts.append(f"MeshCom {node}")
        if self.web is not None and self.web.running:
            parts.append(f"web {self.web.url}")
        what = " | ".join(parts)
        problems = self._start_problems
        self._quiet_start = False
        if problems:
            self.system(f"Started with {problems} problem(s), see the messages "
                        f"above: {what}. 'help' shows the commands.", "warn")
        else:
            self.system(f"OK - all settings are fine: {what}. "
                        f"'help' shows the commands.", "ok")
        self._quiet_until = time.time() + self.QUIET_AFTER_START

    def _warn_invalid_config_callsigns(self) -> None:
        """Ungueltige Rufzeichen in gnos.ini beim Start deutlich melden (V2)."""
        if self.cfg.uses_mail_ssid(self.cfg.local_call):
            msg = (f"Station callsign {self.cfg.local_call}: SSID {SMTP_SSID} is "
                   f"reserved for mail - choose another SSID.")
            self.log.warning("%s", msg)
            self.system(msg, "warn")
        if self.cfg.getbool("ax25", "chat_base_alias", True):
            try:
                base = ax25.parse_call(self.cfg.base_call)
            except ValueError:
                base = None
            if base is not None:
                for label, value in (("Mailbox callsign", self.cfg.bbs_call),
                                     ("Convers room callsign", self.cfg.room_call)):
                    try:
                        if not value or ax25.parse_call(value) != base:
                            continue
                    except ValueError:
                        continue
                    msg = (f"{label} {value}: the station base callsign (SSID 0) "
                           f"is reserved for 1:1 chat - choose another SSID.")
                    self.log.warning("%s", msg)
                    self.system(msg, "warn")
        for key, value in self.cfg.obsolete_settings():
            msg = (f"[station] {key} = {value} has no effect any more: mail always "
                   f"uses <callsign>-{SMTP_SSID}.")
            self.log.warning("%s", msg)
            self.system(msg, "warn")
        checker = getattr(self.cfg, "invalid_callsigns", None)
        if not callable(checker):
            return
        for section, key, raw in checker():
            msg = (f"Invalid callsign in [{section}] {key} = '{raw}' "
                   f"(ignored; must contain letters and a digit, e.g. DL1ABC-1).")
            if self.log:
                self.log.warning("%s", msg)
            self.system(msg, "warn")

    def _warn_broadcast_port(self, bport: int) -> None:
        command = self.cfg.get("mercury", "command", "").strip()
        if not command:
            return
        try:
            parts = shlex.split(command)
            if "-C" not in parts:
                return
            ini = parts[parts.index("-C") + 1]
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(ini, encoding="utf-8")
            mercury_bport = cp.getint("main", "broadcast_tcp_port", fallback=0)
        except Exception:
            return
        if mercury_bport and mercury_bport != bport:
            msg = (f"KISS port {bport} does not match Mercury broadcast_tcp_port "
                   f"{mercury_bport} ({ini}). Broadcast/beacon stay separate.")
            self.log.warning(msg)
            self.system(msg, "warn")

    def _port_open(self, host: str, port: int, timeout: float = 0.3) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def _autostart_mercury(self) -> None:
        if not self.cfg.getbool("mercury", "autostart", False):
            return
        command = self.cfg.get("mercury", "command").strip()
        if not command:
            return
        host = self.cfg.get("mercury", "host")
        port = self.cfg.getint("mercury", "port", 8300)
        if self._port_open(host, port):
            return
        logfile = self.cfg.log_path.parent / "mercury-autostart.log"
        logfile.parent.mkdir(parents=True, exist_ok=True)

        from .ports import _pdeathsig, run_in_modem_launcher
        out = subprocess.DEVNULL
        try:
            out = open(logfile, "ab", buffering=0)
            self._mercury_proc = run_in_modem_launcher(lambda: subprocess.Popen(
                shlex.split(command), stdin=subprocess.DEVNULL,
                stdout=out, stderr=out,
                start_new_session=True,
                preexec_fn=_pdeathsig if sys.platform.startswith("linux") else None))
            if self.log:
                self.log.info("Mercury started: %s", command)
        except Exception as exc:
            self.system(f"Mercury start failed: {exc}", "warn")
            return
        finally:
            if hasattr(out, "close"):
                try:
                    out.close()
                except Exception:
                    pass
        for _ in range(40):
            if self._port_open(host, port):
                return
            time.sleep(0.25)
        self.system("Mercury does not start (port not open).", "warn")

    def _stop_managed_mercury(self) -> None:
        """Beendet die zur Station passende Mercury-Instanz (gekapselt)."""
        if self._start_aborted:
            # Startpruefung hat abgebrochen: einen fremden Mercury nicht anfassen.
            return
        if not self.cfg.getbool("mercury", "shutdown_process", False):
            return
        if not any(p.cfg.modem != "auto" and "arq" in p.caps
                   for p in self.ports.values()):
            # Kein klassischer Funkport (--no-mercury, transport none oder
            # nur auto-Ports): eine fremd laufende Mercury-Instanz nicht
            # beenden.  auto-Ports verwalten ihren Prozess selbst;
            # shutdown_process/shutdown_match gelten fuer sie nicht.
            return
        match = self.cfg.get("mercury", "shutdown_match", "").strip()
        if match:
            platform_support.terminate_mercury(match, self.log)

    def _all_sessions(self) -> list:
        """Sessions aller Slots aller Ports (ohne Doppelte, ohne None)."""
        out = []
        for port in list(self.ports.values()):
            slots = getattr(port, "slots", None)
            sessions = ([slot.session for slot in slots] if slots
                        else [getattr(port, "session", None)])
            for session in sessions:
                if session is not None and session not in out:
                    out.append(session)
        return out

    def _start_updater(self) -> None:
        """Selbst-Update (Menuepunkt Update in der Weboberflaeche)."""
        try:
            from .updater.manager import UpdateManager
            self.updater = UpdateManager(self)
            self.updater.start()
        except Exception:
            self.updater = None
            if self.log:
                self.log.exception("update: manager could not start")

    def begin_web_quit(self) -> bool:
        with self._shutdown_lock:
            if self._stopped or self.quit_requested:
                return False
            self.quit_requested = True
            # Auch bei einem blockierten Sendeaufruf keine neuen zulassen.
            self._transmit_gate.closed = True
            return True

    def _stop_radio_ports(self, immediate: bool = False) -> bool:
        ports = [port for port in self.ports.values()
                 if getattr(port, "running", False) or port.link]
        if not immediate:
            stopped = True
            for port in ports:
                try:
                    if port.stop() is False:
                        stopped = False
                except Exception:
                    self.log.exception("could not stop port %s", port.name)
                    stopped = False
            return stopped

        results = queue.Queue()

        def stop_port(port):
            try:
                results.put(port.stop(immediate=True))
            except Exception:
                self.log.exception("web quit: could not stop port %s", port.name)
                results.put(False)

        # Ein blockierter CAT-Zugriff darf die anderen Modems nicht festhalten.
        workers = [threading.Thread(target=stop_port, args=(port,),
                                    name=f"quit-{port.name}", daemon=True)
                   for port in ports]
        for worker in workers:
            worker.start()
        deadline = time.monotonic() + 6.0
        for worker in workers:
            worker.join(max(0.0, deadline - time.monotonic()))
        if any(worker.is_alive() for worker in workers):
            self.log.error("web quit: radio port shutdown timed out")
            return False
        return all(results.get_nowait() is not False for _ in workers)

    def stop(self, immediate: bool = False) -> None:
        with self._shutdown_lock:
            if self._stopped or (self.quit_requested and not immediate):
                return
            self._stopped = True
        self.running = False
        self._stop.set()
        try:
            self._aprs_stop()
        except Exception:
            self.log.exception("aprs shutdown")
        try:
            _relay = getattr(self, "_relay_manager", None)
            if _relay is not None:
                _relay.shutdown()
        except Exception:
            self.log.exception("relay shutdown")
        try:
            from . import txtest
            txtest.shutdown()     # laufender Sendepegel-Test: PTT sicher aus
        except Exception:
            self.log.exception("txtest shutdown")
        radio_done = self._stop_radio_ports(immediate=True) if immediate else True
        if self.updater is not None:
            self.updater.stop()
        web_done = self._web_stop()
        self._stop_bbs_telnet()
        self._shutdown_mailbox()
        mail_done = self._mailgw_stop()
        self._shutdown_room()
        self.notifier.close()
        self.dispatcher.stop()
        # Wartende SMTP-/Mercury-Mailuebertragungen sofort wecken (V3/H6).
        for session in self._all_sessions():
            if session.smtp_client is not None:
                session.smtp_client.abort("stopped")
            if session.mercury_mail_result is None:
                session.mercury_mail_result = (False, "stopped")
            session.mercury_mail_event.set()
        self.dispatcher.join(10.0)
        # Alle Slots, nicht nur Slot 0 (Review 27.11.).
        for session in self._all_sessions():
            if session._ping_thread:
                session._ping_thread.join(10.0)
            if session.smtp_timer:
                session.smtp_timer.cancel()
                session.smtp_timer = None
        try:
            if self.telnet:
                self.telnet.stop()
                self.telnet = None
            if self.meshcom:
                self.meshcom.stop()
                self._undo_unsent_notices()
                self.meshcom = None
            if self.mesh_presence:
                self.mesh_presence.stop()
            for port in list(self.ports.values()):
                for slot in list(getattr(port, "slots", None) or [None]):
                    index = slot.index if slot is not None else 0
                    with self.port_context(port, index):
                        self._abort_files("ended")
            if not immediate:
                radio_done = self._stop_radio_ports()
            self._mercury_proc = None
            self._stop_managed_mercury()
        finally:
            deadline = time.monotonic() + 5.0
            for worker in self._threads:
                if worker is not threading.current_thread():
                    worker.join(max(0.0, deadline - time.monotonic()))
            threads_alive = (not radio_done or web_done is False or mail_done is False
                             or any(t.is_alive() for t in self._threads)
                             or self.dispatcher.is_alive() or any(
                                 bool(session._ping_thread and session._ping_thread.is_alive())
                                 for session in self._all_sessions()))
            self._shutdown_incomplete = threads_alive
            # Nach abgewiesenem Start gehoeren die Datenpfade einer anderen
            # Instanz: deren mheard.json nicht ueberschreiben (Review).
            if not self._start_aborted and not threads_alive:
                try:
                    self.mheard.save(self.mheard_path)
                except Exception:
                    pass
                try:
                    self._save_mesh_live()
                except Exception:
                    pass
                try:
                    self.rmesh_stop()
                except Exception:
                    pass
                try:
                    self._stats_close()
                except Exception:
                    pass
            if threads_alive:
                if self.log:
                    self.log.warning("database stays open: background threads "
                                     "still running (dispatcher/ping).")
            else:
                try:
                    self.store.close()
                except Exception:
                    pass
                remove_instance_lock(self.cfg)

    # ==================================================================
    # Ausgabe
    # ==================================================================
    @property
    def win(self) -> Window:
        # Befehl aus der Weboberflaeche: eigenes, unsichtbares Ausgabefenster,
        # damit das aktive Fenster des Bedieners unberuehrt bleibt.
        web_win = getattr(self._local, "web_win", None)
        if web_win is not None:
            return web_win
        return self.windows[self.active]

    def _chat_window(self, port: Optional[RadioPort] = None) -> Window:
        if self.simple_ui:
            return self.win          # HF-Fenster sind dort nicht sichtbar
        port = port or self._ctx_port()
        slot = self._slot_for(port)
        if slot is not None and getattr(slot, "purpose", "") == "relay":
            peer = self._slot_peer(port, slot) or None
        else:
            peer = port.link.peer_call if port.link else None
        win = self.find_window(peer, port) if peer else None
        return win or self.windows[self.last_chat_index]

    def _link_in_active_window(self) -> bool:
        """True, wenn die laufende Verbindung im aktiven Fenster liegt.

        Nur dann ist die Gegenstelle als Empfaenger eindeutig.  In jedem
        anderen Fenster (auch im Broadcast-/Mailfenster) muss nach dem
        Rufzeichen gefragt werden.  Die einfache Oberflaeche hat nur ein
        sichtbares Chatfenster; dort bleibt die Vorbelegung wie bisher.
        """
        if self.simple_ui:
            port = self._ctx_port()
            return bool(port.link and port.link.connected)
        port = self.window_port(self.win)
        slot = None
        try:
            idx = self._window_slot(self.win)
            slots = getattr(port, "slots", None) or []
            if 0 <= idx < len(slots):
                slot = slots[idx]
        except Exception:
            slot = None
        link = (slot.link if slot is not None else None) or port.link
        if not (link and link.connected):
            return False
        peer = self._slot_peer(port, slot) if slot is not None else (link.peer_call or "")
        if not peer:
            return False
        win = self.find_window(peer, port)
        return win is self.win

    def _connection_elsewhere_hint(self) -> None:
        """Hinweis in einem HF-Fenster ohne die laufende Verbindung.

        Wird gerufen, wenn normaler Text dort weder Befehl noch Chat sein
        darf; es wird nichts gesendet.  Die Zeile nennt das Fenster der
        Verbindung, damit der Wechsel mit ``win <N>`` eindeutig ist.
        """
        port = self._ctx_port()
        peer = (port.link.peer_call if port.link else "") or "?"
        win = self.find_window(peer, port)
        number = win.index if win else self.windows[self.last_chat_index].index
        self.system(f"No connection in this window - the chat with {peer} "
                    f"is in window {number} (win {number})", "warn")

    # MeshCom-Client: Startmeldungen nur ins Log, danach eine kurze Zeile
    # (seit 0.22.3).  Warnungen bleiben sichtbar.
    _quiet_start = False
    _quiet_mode = False
    _quiet_until = 0.0
    _start_problems = 0

    def system(self, text: str, tag: str = "sys") -> None:
        """Systemmeldung mit Leerzeile zum vorherigen Block."""
        if tag not in ("warn", "err", "ok") and (
                self._quiet_start or time.time() < self._quiet_until):
            self.log.info("%s", text)
            return
        if self._quiet_start:
            if tag == "ok":
                self.log.info("%s", text)
                return
            self._start_problems += 1
        if tag in ("warn", "err") and self.log:
            self.log.info("screen %s: %s", tag, text)
        win = self._chat_window() if self.win.readonly else self.win
        win.ensure_sep()
        win.add(f"*** {text}", tag)

    def mail_window(self) -> Optional[Window]:
        for win in self.windows:
            if win.transport == "mail":
                return win
        return None

    def mail_status(self, text: str, tag: str = "sys") -> None:
        """Statusmeldung zur Mail (Zustellung, Abholung, Einlieferung, SMTP):
        im Fenster "Mail Monitor", ohne dieses im Monitor; nie in den Chats."""
        if self.log:
            self.log.info("mail: %s", text)
        if self.mail_monitor_log is not None:
            self.mail_monitor_log.add(text, tag)
        win = self.mail_window()
        if win is None:
            if getattr(self._local, "in_submit", False):
                self.system(text, tag)      # Antwort auf eine eigene Eingabe
            else:
                self._log_monitor("SYS", None, error=f"Mail: {text}")
            return
        stamp = time.strftime("%d.%m. %H:%M")
        # Reines Kontrollfenster: nie hervorgehoben (seit 0.21.2 auch in der
        # vollstaendigen Oberflaeche, Wunsch des Betreibers).
        win.add(f"{stamp} {text}", tag)

    def new_mail_status(self, text: str, tag: str = "ok") -> None:
        """Neue Mail: im aktuellen Fenster sichtbar (ausser Mesh Live/DM/MHeard) und im Mail-Fenster."""
        if self.win.transport not in ("mesh_stream", "mesh_dm", "mheard"):
            self.system(text, tag)
        win = self.mail_window()
        if win is not None and win is not self.win:
            self.mail_status(text, tag)

    def notify(self, text: str) -> None:
        self.notice = text
        self.notice_time = time.time()

    def _ring_bell(self) -> None:
        self.bell_pending += 1

    def sound(self, kind: str) -> None:
        """Hinweiston fuer Chat, Rundruf oder Post (``:notify on|off``)."""
        if self.sound_ui:
            self.notifier.play(kind)

    def cmd_notify(self, args: list[str]) -> None:
        arg = args[0].lower() if args else ""
        if arg in ("on", "1", "yes", "an", "ein"):
            value = "yes"
        elif arg in ("off", "0", "no", "aus"):
            value = "no"
        elif arg == "test":
            self.notifier.play("chat", force=True)
            threading.Timer(1.0, lambda: self.notifier.play("mail", force=True)).start()
            self.system(f"Notify test: chat and mail tone on {self.notifier.describe()}.")
            return
        elif arg:
            self.system("Usage: notify on|off|test", "warn")
            return
        else:
            state = "on" if self.notifier.enabled else "off"
            self.system(f"Notify tones {state} (chat connected, new mail) - "
                        f"output: {self.notifier.describe()}. "
                        f"Change: notify on|off, try: notify test.")
            return
        self.cfg.set("ui", "notify", value)
        try:
            self.cfg.save()
        except OSError as exc:
            self.system(f"Could not save the configuration: {exc}", "warn")
        state = "on" if value == "yes" else "off"
        self.system(f"Notify tones {state}"
                    + (f" - output: {self.notifier.describe()}." if value == "yes" else "."))

    @staticmethod
    def _fmt_kb(n: int) -> str:
        return f"{n / 1024:.1f} KB"

    @staticmethod
    def _fmt_kb_pair(done: int, total: int) -> str:
        return f"{done / 1024:.1f}/{total / 1024:.1f} kB"

    def set_file_progress(self, text: str) -> None:
        """Fortschritt im Statusstreifen, hoechstens alle 0,2 s neu."""
        now = time.time()
        if now - self._file_progress_ts < 0.2:
            return
        self._file_progress_ts = now
        self.file_progress = text

    def clear_file_progress(self) -> None:
        self.file_progress = ""
        self._file_progress_ts = 0.0

    def _log_monitor(self, direction: str, frame: Optional[Frame],
                     raw: bytes = b"", fake: bool = False, error: str = "") -> None:
        text = frame.describe(ax25.MONITOR_TEXT_LIMIT) if frame else error
        if frame and frame.pid == ax25.PID_IP and frame.info:
            decoded = ipmod.summarize(frame.info)
            if decoded:
                prefix = f"{frame.src}>{frame.dst} {frame.type}"
                if frame.type == "I":
                    prefix += f" N(S)={frame.ns} N(R)={frame.nr}"
                text = f"{prefix} IP : {decoded}"
        # Binaere I-Frames (z. B. fbin) enthalten NUL und andere
        # Steuerzeichen; die Oberflaeche darf daran nicht abstuerzen.
        text = ax25.sanitize_text(text, ax25.MONITOR_TEXT_LIMIT + 50)
        if "GNOS/1 BROADCAST " in text:
            text = bccheck.split(text.rstrip())[0]
        if frame is not None and not fake:
            self._stats_frame(direction, frame)
        if direction == "TX" and not fake:
            self._last_tx_ts = time.time()
        port_name = ""
        if frame is not None and len(getattr(self, "ports", {}) or {}) > 1:
            # Mehrere Ports (z. B. Funk und HAMNET): Port vor jede Rahmenzeile
            ctx = self._ctx_port()
            port_name = getattr(ctx, "name", "") or ""
            if port_name:
                text = f"[{port_name}] {text}"
        entry = {
            "ts": time.time(),
            "dir": direction,
            "frame": frame,
            "text": text,
            "type": frame.type if frame else "RAW",
            "fake": fake,
            "peer": frame.src.call if frame else "",
            "port": port_name,
        }
        with self._monitor_lock:
            self._monitor_seq += 1
            entry["seq"] = self._monitor_seq
            self.monitor.append(entry)

    def monitor_snapshot(self) -> list[dict]:
        with self._monitor_lock:
            return list(self.monitor)

    # ==================================================================
    # Transport / AX.25
    # ==================================================================
    def _describe_mercury_payload(self, data: bytes) -> str:
        """Klartextdarstellung einer Mercury-Payload fuer den Monitor."""
        text = data.decode("utf-8", "replace").rstrip("\r\n")
        if text.startswith("GNOS/1 FBIN "):
            return f"{len(data)} B  FBIN {' '.join(text.split()[2:5])}"
        if any((ord(c) < 32 and c not in "\r\n\t") or c == "\ufffd" for c in text):
            # Binaere Dateibloecke nicht als Text in den Monitor schreiben.
            return f"{len(data)} B  (binary)"
        line = text
        if text.startswith("GNOS/1 "):
            cmd, _, arg = text[7:].partition(" ")
            cmd = cmd.upper()
            if cmd == "SMTP":
                kind, _, b64 = arg.partition(" ")
                kind = kind.upper()
                try:
                    decoded = b64d(b64).decode("utf-8", "replace") if b64 else ""
                except Exception:
                    decoded = "?"
                if kind == "C":
                    line = f"SMTP> {decoded}"
                elif kind == "R":
                    line = f"SMTP< {decoded}"
                else:
                    line = f"SMTP {kind} {decoded}".strip()
            elif cmd in ("MAILOK", "MAILERR"):
                try:
                    decoded = b64d(arg).decode("utf-8", "replace")
                except Exception:
                    decoded = arg
                line = f"{cmd} {decoded}"
            elif cmd == "MAIL":
                try:
                    envelope = b64d(arg).decode("utf-8", "replace")
                except Exception:
                    envelope = ""
                parsed = self._parse_mail_envelope(envelope)
                if parsed:
                    frm, to, subject, _, _ = parsed
                    line = f"MAIL {frm}->{to} '{subject}' ({len(envelope)} B)"
                else:
                    line = f"MAIL ({len(arg)} B)"
            elif cmd in ("CHAT", "HELLO", "NOTICE", "CONVERS"):
                line = f"{cmd} {arg}"
            elif cmd == "FDATA":
                line = f"FDATA ({len(arg)} B)"
        return f"{len(data)} B  {line[:160]}"

    def _mercury_peer(self) -> str:
        return (getattr(self.link, "peer_call", "") or "").upper() if self.link else ""

    def on_mercury_tx(self, data: bytes, *, port=None) -> None:
        local = self.cfg.local_call.upper()
        peer = self._mercury_peer()
        label = f"{local}>{peer}" if peer else f"{local}>"
        self._log_monitor("TX", None,
                          error=f"{label}  {self._describe_mercury_payload(data)}")
        if data:
            self._stats_count("hf_tx")

    def on_transport_packet(self, port: int, cmd: int, payload: bytes, *,
                            radio_port=None) -> None:
        if self._has_cap("vara", radio_port):
            local = self.cfg.local_call.upper()
            peer = self._mercury_peer()
            label = f"{peer}>{local}" if peer else f">{local}"
            self._log_monitor("RX", None,
                              error=f"{label}  {self._describe_mercury_payload(payload)}")
            if payload:
                self._stats_count("hf_rx")
            if self.link:
                peer = self.link.peer_call
                if peer:
                    try:
                        self.mheard.heard(ax25.parse_call(peer), "VARA")
                    except ValueError:
                        pass
                self.link.on_transport_data(payload)
            return
        self.on_kiss_packet(port, cmd, payload, radio_port=radio_port)

    def on_kiss_packet(self, port: int, cmd: int, payload: bytes, *,
                       radio_port=None) -> None:
        try:
            frame = Frame.from_bytes(payload)
        except Exception as exc:
            self._log_monitor("RX", None, payload, error=f"RAW {len(payload)} B: {exc}")
            return
        self._log_monitor("RX", frame)
        mail_query = (frame.type == "UI" and frame.text().startswith(MAILQ)
                      and self._is_own_ui(frame))
        digi = repeated_by(frame) if frame.info.startswith(DIGI_PREFIX) else ""
        if digi:
            # Wiederholter Broadcast: gehoert wurde der Digipeater, nicht der
            # Absender (sonst riefe die Mail eine nicht erreichbare Station).
            self.mheard.heard(ax25.parse_call(digi), frame.type)
        elif frame.type == "UI" or frame.type == "I":
            self.mheard.heard(frame.src, frame.type,
                              via=",".join(str(d) for d in frame.digis))
        else:
            self.mheard.heard(frame.src, frame.type)
        if self._rmesh_rx(frame, radio_port or self._ctx_port()):
            return          # Mesh-Routing-Frame (GNOS/1 MESH) verbraucht
        if mail_query:
            self._on_mail_query_frame(frame, radio_port or self._ctx_port())
            return
        if frame.digis and not fully_repeated(frame):
            # Noch nicht ueber alle Digipeater gelaufen: nur der naechste
            # Digipeater darf ihn wiederholen, das Ziel nimmt ihn noch nicht an.
            self._digipeat_path(frame, radio_port or self._ctx_port())
            return
        if frame.type == "UI" and frame.dst.call != self.cfg.base_call:
            # Broadcasts/Beacons gehen an BEACON und erreichen uns ueber den
            # normalen KISS-Empfangspfad (nicht nur ueber den Broadcast-Port).
            self._handle_ui_text(frame)
        target = radio_port or self._ctx_port()
        ours = (frame.dst.call == self.cfg.base_call
                or (self.cfg.bbs_enabled and self._is_box_call(str(frame.dst)))
                or self._is_room_call(str(frame.dst)))
        if ours:
            dispatch = getattr(target, "dispatch_frame", None)
            if callable(dispatch):
                dispatch(frame)
            elif self.link:
                self.link.handle_frame(frame)
        elif frame.src.call != self.cfg.base_call:
            channel = getattr(target, "channel", None)
            note_rx = getattr(channel, "note_rx_airtime", None)
            if callable(note_rx):
                note_rx(len(payload))

    def on_tx_frame(self, frame: Frame, *, port=None) -> None:
        self._log_monitor("TX", frame)

    def on_ui_frame(self, frame: Frame, *, port=None) -> None:
        if self._ukw_handle_ui_frame(frame, port):
            return
        self._handle_ui_text(frame)

    def _handle_ui_text(self, frame: Frame) -> None:
        """UI-Nutzlast auswerten -- gemeinsamer Pfad fuer KISS und Broadcast.

        Vorher wurde GNOS/1 BROADCAST nur auf dem Broadcast-Port ausgewertet;
        im KISS/TCP-Betrieb landeten Rundrufe daher nur im Monitor.
        """
        text = frame.text().strip()
        if text.startswith("GNOS/1 UKW "):
            return
        if self._bcadmin_ui(frame):
            return
        if text.startswith("GNOS/1 BROADCAST"):
            text = frame.text(300).strip()      # nicht auf Monitorbreite kuerzen
            rest = text[16:].strip()
            call, _, msg = rest.partition(" ")
            call = (call or str(frame.src)).upper()
            # Pruefziffer ~NNNN (bccheck): falsch = fremder Rahmen, verwerfen
            # (auch nicht weiterreichen); fehlt = aeltere gnos, blass anzeigen
            check, msg = bccheck.check(call, msg)
            if check == "bad":
                self._log_monitor("RX", None,
                                  error=f"BROADCAST {call} dropped (invalid): {msg}")
                if self.log:
                    self.log.info("Broadcast from %s dropped: invalid (src %s)",
                                  call, frame.src)
                return
            if msg and self._bcadmin_handle_broadcast(call, msg):
                return
            if msg and self._broadcast_heard(frame):
                prio = msg[:7].lower() == "[prio] "
                clean_msg = msg[7:].lstrip() if prio else msg
                if not clean_msg:
                    return
                self._add_broadcast(call, clean_msg, "RX", prio=prio,
                                    unverified=(check == "none"))
                self._log_monitor("RX", None, error=f"BROADCAST {call}: {msg}"
                                  + (" (unverified)" if check == "none" else ""))
                self.notify(f"Broadcast from {call}")
                self.sound("broadcast")
            return
        if text.startswith("GNOS/1 BEACON"):
            full_text = frame.text(300).strip()
            rest = full_text[13:].strip()
            m_ver = re.search(
                r"\bgnos-ng\s+v(\d{1,3}\.\d{1,3}\.\d{1,3})(?=$|[\s)])",
                rest,
            )
            if m_ver:
                self.mheard.set_version(str(frame.src), m_ver.group(1))
            self._stats_daily("beacons")
            self._log_monitor("RX", None, error=f"BEACON {frame.src}: {rest or '-'}")
            if self.log:
                self.log.info("Beacon from %s: %s", frame.src, rest or "-")
            self.notify(f"Beacon from {frame.src}")
            return
        if frame.dst.call == "ID" and text.lower().startswith("gnos "):
            from .hamnet import parse_id_version
            ver = parse_id_version(frame.info)
            if ver:
                self.mheard.set_version(str(frame.src), ver)
            return
        if text.startswith("GNOS/1 MHEARD "):
            self.handle_mheard_ui_line(str(frame.src), text[14:])
            return
        if text.startswith("GNOS/1 "):
            # Protokoll anderer Stationen (Postfrage MAILQ/MAILQA u. a.):
            # steht im Monitor, nie in einem Fenster.
            return
        if frame.dst.call == "BEACON":
            self._stats_daily("beacons")
        # Fremder Text (z. B. Digipeater-Bake): nie in einen laufenden Chat.
        win = self._telnet_win()
        if win is not None:
            win.ensure_sep()
            win.add(f"*** UI from {frame.src}: {text}", "sys")

    def on_kiss_status(self, state: str, detail: str, *, port=None) -> None:
        if state == "hamnet":
            # Ereignisse des HAMNET-Servers (Anmeldung, Trennung, Ablehnung)
            self._log_monitor("SYS", None, error=f"HAMNET: {detail}")
            if " logged in from " in detail:
                call = detail.split(" ", 1)[0]
                self._stats_hamnet_login(call)
                target_port = port if port is not None else self._ctx_port()
                self._welcome_on_connect(call, target_port, "hamnet")
            return
        if state == "dcd":
            # Mercury: BUSY ON/OFF ist der Kanalstatus, kein Anruf-Fehlschlag.
            target = port if port is not None else self._ctx_port()
            busy = str(detail).strip().lower() in ("on", "busy", "1", "true")
            set_dcd = getattr(target, "set_dcd", None)
            if callable(set_dcd):
                set_dcd("busy" if busy else "free")
            return
        if state == "connected":
            # Nach jedem (Wieder-)Verbinden eines KISS-Clients die optionalen
            # Direwolf-Parameter setzen (leere Werte = nichts senden).
            target = port if port is not None else self._ctx_port()
            send_params = getattr(target, "send_kiss_params", None)
            if callable(send_params):
                send_params()
        known = getattr(self, "_kiss_state", None)
        self._kiss_state = state
        vara = self._has_cap("vara", port)
        transport = "Mercury" if vara else "AX.25"
        target_port = port if port is not None else self._ctx_port()
        if getattr(target_port, "effective_modem", "") == "hamnet":
            transport = "HAMNET"
        if state != known:
            if state == "connected":
                self.system(f"{transport} transport connected: {detail}")
            elif state == "disconnected":
                self.system(f"{transport} transport disconnected: {detail}", "warn")
            elif not vara:
                # KISS/AX.25 kennt die VARA-Meldungen (PENDING, BUSY, ...)
                # nicht; unbekannte Zustaende bleiben still.
                pass
            elif state == "connecting":
                self._log_monitor("SYS", None, error=f"VARA: calling {detail} ...")
            elif state == "session":
                self._log_monitor("SYS", None, error=f"VARA ARQ session with {detail}.")
            elif state == "session-end":
                self._log_monitor("SYS", None, error="VARA ARQ session ended.")
            elif state == "busy":
                self._log_monitor("SYS", None,
                                  error=f"VARA: channel busy/refused: {detail}")
            elif state == "pending":
                # PENDING ist eine VARA-Meldung (Mercury).
                peer = self.link.peer_call if self.link else None
                if peer:
                    win = self.ensure_window(peer)
                    win.set_status("incoming", peer)
                self._log_monitor("SYS", None,
                                  error="VARA: incoming call (PENDING).")
        if state == "disconnected":
            # Alle Links dieses Ports, nicht nur Slot 0 (Review 27.11.: bei
            # mehreren AX.25-Verbindungen blieben die uebrigen "connected").
            target = port if port is not None else self._ctx_port()
            slots = getattr(target, "slots", None) or []
            reason = f"{transport} transport disconnected"
            if not slots:
                if self.link and self.link.state != LinkState.DISCONNECTED:
                    self.link.force_disconnect(reason)
            for slot in list(slots):
                link = slot.link
                if link is None or getattr(link, "state", None) in (
                        None, LinkState.DISCONNECTED):
                    continue
                with self.port_context(target, slot.index):
                    link.force_disconnect(reason)

    def on_transport_lost(self, *, port=None) -> None:
        """Die ARQ-Sitzung ist ohne AX.25-Abbau weggebrochen."""
        if self.link and self.link.state != LinkState.DISCONNECTED:
            self.link.force_disconnect("VARA ARQ disconnected")

    def _end_transport_session(self, transport=None) -> None:
        if transport is None:
            transport = self.kiss
        if transport and hasattr(transport, "end_session"):
            try:
                transport.end_session()
            except Exception:
                pass

    def _abort_files(self, reason: str, peer: str = "") -> None:
        self._mail_parts.clear()
        self.file_cancel.set()
        self.clear_file_progress()
        try:
            aborted = self.file_receiver.abort_all()
        except Exception:
            aborted = []
            if self.log:
                self.log.exception("error while aborting incoming files")
        for name in aborted:
            if self.log:
                self.log.info("File transfer %s aborted (%s)", name, reason)
            self._log_monitor("SYS", None,
                              error=f"file transfer aborted ({reason}): {name}")
            # K1 (Live-Test 27.11.): auch der Empfaenger sieht, dass die
            # unvollstaendige Datei verworfen wurde (nicht nur der Sender).
            win = self.find_window(peer) if peer else None
            if win is None:
                win = self._file_window()
            if win is not None and not win.readonly:
                win.set_event(f"File transfer aborted \u00b7 {name} not saved",
                              "err", reason)
                win.ensure_sep()
                win.add(f"*** File transfer aborted ({reason}): {name} "
                        f"- incomplete file discarded.", "warn")
        with self.file_lock:
            sender = self.file_sender
            queues = list(self.file_acks.values())
            # Kein Rest-Zustand nach dem Verbindungsende: der Sender-Worker
            # kann noch in einem Timeout warten.  file_cancel weckt ihn; der
            # sichtbare Transfer-Zustand wird hier sofort freigegeben, damit
            # ein spaeteres :d nicht faelschlich als "Transfer laeuft" gilt.
            self.file_sender = None
            self.file_acks.clear()
        if sender is not None and self.log:
            self.log.info("File transfer %s aborted (%s)",
                          sender.filename, reason)
        for acks in queues:
            try:
                acks.put_nowait((False, reason))
            except Exception:
                pass

    def _file_watchdog(self) -> None:
        """Bricht Empfaenge ab, wenn die Gegenstelle nicht mehr liefert."""
        timeout = self.cfg.getint("files", "receive_timeout", 120)
        while self.running and not self._stop.wait(2):
            if timeout <= 0:
                continue
            for port, index in [(p, getattr(sl, "index", 0))
                                for p in list(self.ports.values())
                                if getattr(p, "running", False)
                                for sl in (getattr(p, "slots", None) or [None])]:
                # Jeder Slot hat seinen eigenen Empfaenger (Review 27.11.:
                # haengende Dateien auf Slot 1+ liefen nie ab).
                with self.port_context(port, index):
                    session = port.session
                    receiver = session.file_receiver if session else None
                    if receiver is None:
                        continue
                    try:
                        stale = receiver.abort_stale(self._hf_data_timeout(timeout))
                    except Exception:
                        continue
                    if stale:
                        if session.file_sender is None:
                            self.clear_file_progress()
                        win = self._file_window()
                        win.set_event("file transfer aborted \u00b7 timeout",
                                      "warn")
                        self._log_monitor(
                            "SYS", None,
                            error="file transfer aborted (no data): "
                                  + ", ".join(stale))

    # ==================================================================
    # Link-Zustand
    # ==================================================================
    def on_link_state(self, state: str, info: dict, *, port=None) -> None:
        peer = info.get("peer", "")
        reason = info.get("reason", "")
        incoming = info.get("incoming", False)
        relay_port = port or self._ctx_port()
        relay_slot = self._slot_for(relay_port)
        if state == LinkState.CONNECTED and peer:
            is_relay = (relay_slot is not None
                        and getattr(relay_slot, "purpose", "") == "relay")
            src = "relay" if is_relay else ("incoming" if incoming else "outgoing")
            self._welcome_on_connect(peer, port if port is not None else relay_port, src)
        if relay_slot is not None and getattr(relay_slot, "purpose", "") == "relay":
            try:
                self._relay().on_link_state(
                    relay_port.name, relay_slot.index, str(state).lower(),
                    dict(info or {}))
            except Exception:
                self.log.exception("relay link state")
            return
        if (state == LinkState.CONNECTED and self.log and peer
                and not self._has_cap("vara", port)):
            self.log.info("AX.25 connected: %s (%s) %s", peer,
                          "incoming" if incoming else "outgoing",
                          self._link_log_context())
        if state == LinkState.CONNECTING and self.log:
            self.log.info("calling %s %s", peer, self._link_log_context())
        if state == LinkState.CONNECTING:
            if (self._has_cap("vara", port) and peer
                    and self.link_purpose != "chat"):
                # Mercury hat nur eine Verbindung: jede neue Sitzung (auch
                # Mail/Ping) macht Zuordnungen zu anderen Stationen
                # ungueltig.  Chat-Verbindungen erledigen das in
                # ``ensure_window`` (dort bleibt die Trennzeile erhalten).
                self._release_stale_hf_windows(peer)
            if self.link_purpose == "chat":
                win = self.ensure_window(peer) if peer else self.win
                win.set_status("calling", peer or None)
            current = port or self._ctx_port()
            via = (f" via {current.name}"
                   if len([p for p in self.ports.values()
                           if getattr(p, "running", False)]) > 1 else "")
            self._log_monitor("SYS", None,
                              error=f"Connecting to {peer}{via} ...")
            if self._has_cap("vara", port) and peer:
                self._log_monitor("SYS", None,
                                  error=f"HF CONNECT {self.cfg.local_call.upper()} -> {peer}")
            return
        if state == LinkState.CONNECTED:
            self.link_busy = True
            self.connected_event.set()
            self.disconnected_event.clear()
            from . import ukw
            if ukw.should_advertise_capability(
                    peer, self._ukw_controller_authorized(),
                    getattr(port, "effective_modem", "")):
                self._ukw_send_capability(self._ukw_link(port))
            self._stats_daily("conn_total")
            self._log_monitor("SYS", None, error=f"link connected: {peer}")
            if incoming and peer:
                self._radio_ok(peer)       # Lebenszeichen: Funksperre aufheben
            if incoming and self._is_room_connect(info, port):
                self._room_connected(peer, port)
                return
            if incoming and self._is_box_connect(info, port):
                self._box_connected(peer, port)
                return
            if self._has_cap("vara", port) and peer:
                self._log_monitor("SYS", None,
                                  error=f"HF connected {self.cfg.local_call.upper()} <-> {peer}")
            if self._has_cap("vara", port):
                try:
                    self.mheard.heard(ax25.parse_call(peer), "CONNECT")
                except ValueError:
                    pass
                # Jede neue Mercury-Session beginnt mit frischem SMTP-Zustand.
                if not (not incoming and self.link_purpose == "smtp"):
                    self.smtp_server = None
                    self.smtp_client = None
                if incoming and self._is_smtp_connect(info):
                    # Eingehende Mail: kein Chatfenster, kein HELLO.  Eine
                    # alte Chat-Zuordnung ist damit ueberholt.
                    self._release_stale_hf_windows(peer)
                    self.mode = "smtp-server"
                    self._log_monitor("SYS", None,
                                      error=f"Incoming mail from {peer}")
                    return
                if not incoming and self.link_purpose in ("smtp", "ping", "bbsync", "imgsync"):
                    # Mail/Ping/Sync senden direkt nach connected_event; kein HELLO.
                    # Chatfenster anderer Stationen sind ueberholt.
                    self._release_stale_hf_windows(peer)
                    self.mode = "smtp-client" if self.link_purpose == "smtp" else "command"
                else:
                    self.mode = "chat"
                    win = self.ensure_window(peer)
                    win.set_status("connected", peer)
                    self.sound("chat")
                    if not incoming:
                        self.set_active(win.index - 1)
                        self.send_hello()
                return
            if port is not None and getattr(port, "channel", None) is not None:
                connected = [
                    slot.link for slot in getattr(port, "slots", ())
                    if getattr(slot, "link", None)
                    and slot.link.state == LinkState.CONNECTED
                ]
                port.channel.connected_links = max(1, len(connected))
            dst_ssid = info.get("dst_ssid", 0)
            if incoming and dst_ssid == SMTP_SSID:
                self._start_smtp_server(peer)
            elif not incoming and self.link_purpose == "smtp":
                self.mode = "smtp-client"
                self.mail_status(f"SMTP connection to {peer} is up.")
            elif not incoming and self.link_purpose in ("ping", "bbsync", "imgsync"):
                self.mode = "command"
            else:
                self.mode = "chat"
                win = self.ensure_window(peer)
                win.set_status("connected", peer)
                self.sound("chat")
                if not incoming:
                    self.set_active(win.index - 1)
                    self.send_hello()
            return
        if state in (LinkState.DISCONNECTED,):
            link = self._ukw_link(port)
            if link is not None:
                link._ukw_client_enabled = False
                link._ukw_negotiated = False
                link._ukw_nonce = ""
                link._ukw_seq = 0
                link._ukw_pace_ms = 0
                link._ukw_lease_until = 0.0
                link._ukw_next_data = 0.0
                link._ukw_remote_nonce = ""
                link._ukw_remote_cap_seq = 0
                link._ukw_remote_pending = 0
                link._ukw_rx_events = []
                link._ukw_tx_events = []
                link._ukw_remote_lease_until = 0.0
                link._ukw_last_pace = 0
                link._ukw_pace_changed_at = 0.0
                link._ukw_last_set_at = 0.0
                link._ukw_dl_pace_ms = 0
                link._ukw_dl_lease_until = 0.0
                link._ukw_dl_pace_changed_at = 0.0
            if port is not None and getattr(port, "channel", None) is not None:
                connected = [
                    slot.link for slot in getattr(port, "slots", ())
                    if getattr(slot, "link", None)
                    and slot.link.state == LinkState.CONNECTED
                ]
                port.channel.connected_links = max(1, len(connected))
            if self._ukw_controller_authorized() and port is not None:
                self._ukw_update_downlink_limits(port)
                self._ukw_release_uncontested(port)
            self.peer_caps = set()
            self._peer_hello_event().clear()
            self.chat.reset()
            self._hello_sent = False
            self._send_waiting = False
            self.upload_req = 0
            if self.box is not None:
                self._box_disconnected(peer, reason)
                return
            was_busy = self.link_busy
            ended_win: Optional[Window] = None
            # Vor der Freigabe von link_busy: der Link-Waechter im Timer
            # soll dasselbe Fenster nicht gleichzeitig abraeumen (sonst
            # zwei HF-DISCONNECT-Zeilen).
            if self._has_cap("vara", port):
                released = self._release_hf_windows(peer, reason)
                if peer and not released:
                    # Kein Chatfenster (z. B. reine SMTP-Sitzung): nur
                    # Monitor und Log.  Ein freigegebenes Fenster hat seine
                    # Zeile schon.
                    line = (f"HF DISCONNECT {self.cfg.local_call.upper()} <-> {peer}"
                            f" ({reason or 'disconnected'})")
                    self._log_monitor("SYS", None, error=line)
                    if self.log:
                        self.log.info("%s", line)
            elif peer:
                # AX.25: genau das Fenster dieses Links (volles Rufzeichen);
                # Fenster anderer Verbindungen bleiben unberuehrt.  Freigegeben
                # wird es erst am Ende, damit die letzten Meldungen noch dort
                # landen.
                current_port = port or self._ctx_port()
                if isinstance(current_port, str):
                    current_port = self.ports.get(current_port) or self._default_port()
                win = self.find_window(peer, current_port)
                if win and not self._call_active_on(current_port, win.full_call):
                    win.set_status("disconnected", peer)
                    ended_win = win
                if self.log:
                    self.log.info("AX.25 disconnected: %s (%s) %s", peer,
                                  reason or "disconnected",
                                  self._link_log_context())
            self.link_busy = False
            self.connected_event.clear()
            self.disconnected_event.set()
            # Eine laufende Mail- oder BBS-Eingabe nicht durch den
            # Verbindungsabbau zerstoeren.
            if self.mode in ("chat", "convers", "smtp-client", "smtp-server"):
                self.mode = "command"
            if self.pending_invite:
                self.pending_invite = None
            current = (port or self._ctx_port())
            if getattr(current, "slots", None):
                current = current._current_slot().endpoint
            current_state = getattr(getattr(current, "session", None),
                                    "convers", None)
            bridge_room = getattr(current.session, "bridge_channel", None)
            if bridge_room:
                self._notify_room(bridge_room,
                                  "*** Mercury disconnected - HF bridge ended.")
                current.session.bridge_channel = None
            if current_state:
                channel = current_state.channel
                self._convers_port_closed(current, channel, peer)
                if self._convers_ports_in_channel(channel):
                    self.system(f"Convers {channel} on {current.name} ended "
                                f"(connection closed). The other ports stay "
                                f"in the channel.", "warn")
                else:
                    self.system(f"Convers {channel} ended "
                                f"(connection closed).", "warn")
                    with self._convers_lock:
                        self._convers_members.pop(channel, None)
            if self.smtp_client is not None:
                self.smtp_client.abort(reason or "connection lost")
            if self.mercury_mail_result is None and self.link_purpose == "smtp":
                self.mercury_mail_result = (False, reason or "connection lost")
                self.mercury_mail_event.set()
            self.smtp_client = None
            self.smtp_server = None
            if ((was_busy or reason) and not self._has_cap("vara", port)
                    and self.link_purpose not in ("bbsync", "imgsync")):
                # Mercury meldet das Ende bereits als "HF DISCONNECT ..."
                # im Chatfenster; AX.25 behaelt die bisherige Zeile.
                tag = "warn" if reason not in ("disconnected", "peer disconnected", "aborted") else "sys"
                self._system_unless_other_chat(
                    f"connection ended: {peer or '-'} ({reason or 'disconnected'})",
                    tag, ended_win)
            if self.link_purpose == "smtp":
                self.disconnected_event.set()
            self._abort_files("connection closed", peer)
            if ended_win is not None:
                self._free_window(ended_win, peer, reason)
            self._end_transport_session()

    def _system_unless_other_chat(self, text: str, tag: str,
                                  win: Optional[Window] = None) -> None:
        """Meldung zu einer Verbindung: wie bisher ins aktive Fenster - aber
        nie, wenn dort eine andere Verbindung laeuft (jedes Fenster ist ein
        eigener Kanal).  ``win`` ist das Fenster der Verbindung."""
        active = self.win
        if active.transport in ("mesh_stream", "mesh_dm", "mheard"):
            if self.log:
                self.log.info("screen %s: %s", tag, text)
            return
        other = (not self.simple_ui and active is not win
                 and self._is_radio_window(active) and active.target
                 and active.status in ("connected", "calling", "incoming"))
        if other:
            if self.log:
                self.log.info("screen %s: %s", tag, text)
            return
        self.system(text, tag)

    def _link_log_context(self) -> str:
        """Port, Platz, Zweck und alle belegten Plaetze fuer ``gnos.log``."""
        try:
            port = self._ctx_port()
            links = []
            for slot in getattr(port, "slots", None) or []:
                link = slot.link
                state = getattr(link, "state", "")
                if link is None or state == "disconnected":
                    continue
                links.append(f"{slot.index}:{link.peer_call or '?'}/{state}")
            return (f"[port {port.name}, purpose {self.link_purpose}, "
                    f"links {', '.join(links) or 'none'}]")
        except Exception:
            return ""

    def _free_window(self, win: Window, peer: str, reason: str) -> None:
        """Beendete AX.25-Verbindung: Reiter zurueck auf "Chat N".

        Wie bei Mercury seit 0.22.24 (Betreiber 27.11.2026: nach einem
        sicheren Trennen soll kein Rufzeichen mehr in der Leiste stehen).
        Der Verlauf bleibt bis zur naechsten Belegung lesbar.
        """
        if win is not self.win:
            # die Zeile "connection ended" steht sonst nur im aktiven Fenster
            win.ensure_sep()
            win.add(f"*** connection ended: {peer} ({reason or 'disconnected'})",
                    "sys")
        unread = win.unread
        win.release_call()
        win.unread = unread

    def transport_telemetry(self, port: Optional[RadioPort] = None) -> str:
        """Kompakte VARA-Telemetrie fuer Statuszeile und status-Kommando."""
        t = (port or self._ctx_port()).transport
        if t is None or not hasattr(t, "bitrate_bps"):
            return ""
        parts = ["PTT" if t.ptt else "RX"]
        if t.snr_db:
            parts.append(f"SN {t.snr_db:.1f}")
        if t.buffer_bytes:
            parts.append(f"BUF {t.buffer_bytes}")
        if t.bitrate_bps:
            parts.append(f"{t.bitrate_bps}bps")
        return "  ".join(parts)

    def file_progress_middle(self, width: int,
                             port: Optional[RadioPort] = None) -> str:
        """Statusmitte bei laufender Dateiuebertragung.

        Fortschritt plus Modem-Telemetrie.  Reicht die Breite fuer beides
        nicht, wird der Fortschritt gekuerzt, damit die Telemetrie (vor
        allem der Durchsatz ``bps``) nicht durch ``fit_status``
        abgeschnitten wird.  Die einfache Oberflaeche zeigt wie bisher nur
        den Fortschrittstext.
        """
        progress = ((port or self._ctx_port()).session.file_progress
                    if port is not None else self.file_progress)
        telemetry = self.transport_telemetry(port)
        if self.simple_ui or not telemetry:
            return progress
        # "A|HH:MM:SS|CALL|" (12 Zeichen plus Rufzeichen) und
        # " v<version>" belegen den Rand; der Rest bleibt fuer die Mitte.
        budget = (width - len(_gnos_version()) - 14
                  - len(self.cfg.local_call))
        keep = budget - len(telemetry) - 2
        if keep < len(progress):
            if keep <= 0:
                progress = ""
            elif keep <= 3:
                progress = progress[:keep]
            else:
                progress = progress[: keep - 1] + "\u2026"
        return f"{progress}  {telemetry}" if progress else telemetry

    def send_hello(self) -> None:
        if not self.link or not self.link.connected:
            return
        self._hello_sent = True
        line = (f"GNOS/1 HELLO {self.cfg.local_call} "
                f"{self.cfg.get('station', 'hostname')} {HELLO_CAPS}")
        self._relay_line_send(line)

    def on_remote_hello(self, peer: str, arg: str) -> None:
        words = arg.split()
        caps: set[str] = set()
        for w in list(words):
            if w.lower().startswith("caps="):
                caps.update(c for c in w[5:].lower().split(",") if c)
                words.remove(w)
        self.peer_caps = caps
        self._peer_hello_event().set()
        if self.link_purpose == "smtp" or self.mode in ("smtp-client", "smtp-server"):
            if caps and not getattr(self, "_hello_sent", False):
                self.send_hello()
            return
        if self.link_purpose in ("bbsync", "imgsync"):
            self._sync_hello_event.set()
            return
        win = self.ensure_window(peer)
        win.add(f"*** peer: {' '.join(words) or peer}", "info")
        # Angerufene Seite antwortet einmal, damit auch der Anrufer die
        # Faehigkeiten kennt (nur an Stationen, die selbst caps melden).
        if caps and not getattr(self, "_hello_sent", False):
            self.send_hello()

    def on_link_data(self, data: bytes, *, port=None) -> None:
        relay_port = port or self._ctx_port()
        relay_slot = self._slot_for(relay_port)
        if relay_slot is not None and getattr(relay_slot, "purpose", "") == "relay":
            try:
                self._relay().on_link_data(relay_port.name, relay_slot.index, data)
            except Exception:
                self.log.exception("relay link data")
            return
        box = self.box
        if box is not None:
            box.feed(data)
            return
        if self._has_cap("vara", port):
            # Mercury-Link: Chat, SMTP, Datei und Convers laufen als
            # GNOS/1-Zeilen direkt ueber den Data-Port.
            self.chat.feed(data, self.link.peer_call if self.link else "")
            return
        if self.mode == "smtp-server" and self.smtp_server:
            self.smtp_server.feed(data)
        elif self.mode == "smtp-client" and self.smtp_client:
            self.smtp_client.feed(data)
        elif self.link:
            self.chat.feed(data, self.link.peer_call)

    # ==================================================================
    # Fenster
    # ==================================================================
    def find_window(self, call: str,
                    port: Optional[RadioPort] = None) -> Optional[Window]:
        """Chatfenster zu Gegenstelle und Port (dieselbe Station, zwei Ports
        = zwei Fenster).

        Bestehen auf dem Port mehrere Links (Phase 6), wird mit dem vollen
        Rufzeichen inkl. SSID verglichen (zwei SSIDs derselben Station = zwei
        Fenster); sonst weiter mit dem Grundrufzeichen.
        """
        port = port or self._ctx_port()
        if isinstance(port, str):
            port = self.ports.get(port) or self._default_port()
        name = port.name
        call_upper = (call or "").upper()
        base = call_upper.split("-")[0]
        radio = [w for w in self.windows
                 if self._is_radio_window(w) and w.transport == name
                 and not self._is_box_window(w)]
        # 1. Exakter Treffer auf das volle Rufzeichen.
        for win in radio:
            if call_upper and (win.full_call or "").upper() == call_upper:
                return win
        # 2. Grundrufzeichen - aber nie das Fenster einer anderen laufenden
        #    Verbindung: jedes Fenster ist ein eigener Kanal (live 29.11.:
        #    der Anruf an die Mailbox -10 uebernahm das Fenster des
        #    Convers-Raums -11).
        #    Gilt, wo mehrere Verbindungen moeglich sind (AX.25) und ein
        #    Rufzeichen mit SSID gesucht wird.
        strict = "-" in call_upper and not self._has_cap("vara", port)
        for win in radio:
            if win.target != base:
                continue
            if (strict and (win.full_call or "").upper() != call_upper
                    and self._call_active_on(port, win.full_call)):
                continue
            return win
        return None

    @staticmethod
    def _call_active_on(port: RadioPort, call: str) -> bool:
        """True, wenn auf ``port`` eine aktive Stationsverbindung zu ``call``
        besteht (BBS-/Convers-Raum-Slots bleiben unberuecksichtigt)."""
        want = (call or "").strip().upper()
        if not want:
            return False
        slots = getattr(port, "slots", None)
        if slots is not None:
            for slot in slots:
                link = getattr(slot, "link", None)
                if not _port_link_active(link):
                    continue
                if (getattr(link, "peer_call", "") or "").upper() != want:
                    continue
                if getattr(getattr(slot, "session", None), "box", None) is not None:
                    continue
                return True
            return False
        finder = getattr(port, "find_slot_for_call", None)
        if not callable(finder):
            return False
        try:
            slot = finder(call)
            return (slot is not None
                    and getattr(getattr(slot, "session", None), "box", None) is None)
        except Exception:
            return False

    def ensure_window(self, call: str, port: Optional[RadioPort] = None,
                      exact: bool = False,
                      prefer: Optional[Window] = None) -> Window:
        """Fenster fuer ``call``.  ``exact`` (eigener Anruf): nur das Fenster
        genau dieses Rufzeichens wiederverwenden, sonst ein freies - zuerst
        ``prefer`` (das, in dem der Befehl eingegeben wurde)."""
        port = port or self._ctx_port()
        if isinstance(port, str):
            port = self.ports.get(port) or self._default_port()
        name = port.name
        win = self.find_window(call, port)
        if win and exact and (win.full_call or "").upper() != (call or "").upper():
            win = None
        if win:
            win.update_call(call)
            return win
        # Mercury fuehrt nur eine Verbindung pro Port: Reiter dieses Ports,
        # die noch auf eine andere Gegenstelle zeigen, sind ueberholt.  Sie
        # werden freigegeben, damit die neue Verbindung bevorzugt Fenster 1
        # nutzt.  Fenster anderer Ports bleiben unberuehrt.
        released = self._release_stale_hf_windows(call, port)
        candidates = list(self.windows)
        if prefer is not None and prefer in candidates:
            candidates.insert(0, prefer)
        dialog_win = (self._dialog_window
                      if self._ui_mode in DIALOG_MODES else None)
        for win in candidates:
            if (self._is_radio_window(win) and not win.target
                    and not self._is_box_window(win)
                    and not (dialog_win is not None and win is dialog_win
                             and win is not prefer and not self.simple_ui)):
                win.transport = name
                win.set_target(call)
                self._apply_window_prefix(win)
                self._mark_released(win, released)
                return win
        # Kein freies Funkfenster: zuerst das am laengsten getrennte Fenster
        # einer beendeten Verbindung wiederverwenden (Review 27.11.: sonst
        # wuchs die Fensterliste mit jedem neuen AX.25-Anrufer).
        ended = [w for w in self.windows
                 if self._is_radio_window(w) and w.target
                 and getattr(w, "status", "") == "disconnected"
                 and not (dialog_win is not None and w is dialog_win
                          and w is not prefer and not self.simple_ui)
                 and not self._call_active_on(
                     self.ports.get(w.transport) or port, w.full_call)]
        if ended:
            win = min(ended, key=lambda w: getattr(w, "status_since", 0.0))
            win.transport = name
            win.set_target(call)
            self._apply_window_prefix(win)
            self._mark_released(win, released)
            return win
        # Alle Funkfenster aktiv: ein weiteres anlegen (wie die
        # Mesh-Fenster) und die Verweise auf die festen Fenster erhalten.
        win = Window(len(self.windows) + 1, f"G-Chat {len(self.windows) + 1}",
                     transport=name)
        self.windows.append(win)
        win.set_target(call)
        self._apply_window_prefix(win)
        self._mark_released(win, released)
        return win

    @staticmethod
    def _mark_released(win: Window, released: list[str]) -> None:
        """Ende der alten Gegenstelle im neu belegten Fenster sichtbar halten.

        ``set_target`` leert den Verlauf; ohne diese Zeile waere die zuvor
        freigegebene HF-Verbindung spurlos verschwunden.
        """
        for old in released:
            win.add(f"*** HF DISCONNECT {old}", "sys")

    def _hf_windows(self, port: Optional[RadioPort] = None) -> list[Window]:
        port = port or self._ctx_port()
        if isinstance(port, str):
            port = self.ports.get(port) or self._default_port()
        return [w for w in self.windows
                if self._is_radio_window(w) and w.transport == port.name
                and not self._is_box_window(w)]

    def _release_hf_windows(self, peer: str = "", reason: str = "",
                            port: Optional[RadioPort] = None) -> list[Window]:
        """HF-Chatfenster eines Ports nach dem Verbindungsende freigeben.

        Setzt Reiter und Kopfzeile auf den Grundzustand ("Chat 1") zurueck
        und laesst die SYS-Zeile ``HF DISCONNECT <call>`` stehen; der
        Verlauf bleibt bis zur naechsten Belegung lesbar.  Liefert die
        freigegebenen Fenster (leer, wenn keines zugeordnet war).
        """
        base = (peer or "").upper().split("-")[0]
        released: list[Window] = []
        for win in self._hf_windows(port):
            if base:
                if win.target != base:
                    continue
            elif not (win.target or win.status in ("calling", "incoming")):
                continue
            call = win.full_call or win.target or peer or "-"
            text = f"HF DISCONNECT {call}"
            normal = ("", "disconnected", "peer disconnected", "aborted",
                      "manual", "VARA ARQ disconnected")
            if reason and reason not in normal:
                text += f" ({reason})"
            win.ensure_sep()
            win.add(f"*** {text}", "sys" if reason in normal else "warn")
            win.release_call()
            line = (f"HF DISCONNECT {self.cfg.local_call.upper()} <-> {call}"
                    f" ({reason or 'disconnected'})")
            self._log_monitor("SYS", None, error=line)
            if self.log:
                self.log.info("%s", line)
            released.append(win)
        return released

    def _release_stale_hf_windows(self, call: str,
                                  port: Optional[RadioPort] = None) -> list[str]:
        """Zuordnungen zu anderen Gegenstellen auf demselben Port freigeben.

        Liefert die Rufzeichen der freigegebenen Fenster, damit sie im neu
        belegten Fenster als Zeile erhalten bleiben.
        """
        port = port or self._ctx_port()
        if not self._has_cap("vara", port):
            return []
        base = (call or "").upper().split("-")[0]
        released: list[str] = []
        for win in self._hf_windows(port):
            if win.target and win.target != base:
                old = win.full_call or win.target
                self._release_hf_windows(old, f"new connection to {call.upper()}",
                                         port)
                released.append(old)
        return released

    def _check_hf_link(self) -> None:
        """Haengende HF-Zuordnung ohne Modem-Meldung aufloesen.

        Mercury meldet das Sitzungsende normalerweise selbst; bleibt die
        Meldung aus (Linkverlust, Modem-/Mercury-Neustart), wuerde der
        Reiter sonst am alten Rufzeichen haengen.  Dann laeuft hier
        derselbe Abbau wie bei einer DISCONNECTED-Meldung (Fenster frei,
        Dateiuebertragung abgebrochen, Log).  Anrufe (``calling``/
        ``incoming``) bekommen eine Frist, damit ein laufender Aufbau
        nicht abgeraeumt wird.
        """
        if not self._has_cap("vara") or self.link_busy or not self.link:
            return
        if getattr(self.link, "state", "disconnected") != "disconnected":
            return
        now = time.time()
        stale = None
        for win in self._hf_windows():
            if not win.target or win.status in ("disconnected", "idle"):
                continue
            if win.status != "connected" and now - (win.status_since or now) < 60:
                continue
            stale = win
            break
        if stale is None:
            return
        peer = stale.full_call or stale.target or ""
        self.on_link_state(LinkState.DISCONNECTED,
                           {"peer": peer, "reason": "link lost"})

    def _chat_add(self, win: Window, text: str, tag: str) -> None:
        """Chatzeile mit Leerzeile zum vorherigen Block."""
        if (self.cfg.getbool("ui", "chat_spacing", True)
                and win.lines
                and win.lines[-1][0]
                and win.lines[-1][1] != "sep"):
            last_tag = win.lines[-1][1]
            if last_tag not in ("tx", "rx") or last_tag != tag:
                win.lines.append(("", "sep"))
        win.add(text, tag)

    def visible_windows(self) -> list[Window]:
        """Fenster in der Anzeige (Reiter, F-Tasten, win N)."""
        if self.simple_ui:
            return [w for w in self.windows if w.transport in ("mesh", "mail", "review")]
        return list(self.windows)

    def window_number(self, win: Window) -> int:
        """Angezeigte Nummer eines Fensters (1, 2, ...)."""
        vis = self.visible_windows()
        return vis.index(win) + 1 if win in vis else win.index

    def select_window(self, number: int) -> None:
        """Fenster nach angezeigter Nummer waehlen (F-Taste, Alt+N, win N)."""
        vis = self.visible_windows()
        if 1 <= number <= len(vis):
            self.set_active(vis[number - 1].index - 1)

    def simple_status(self) -> str:
        """Statuszeile des MeshCom-Clients (ohne HF-/Mercury-Angaben)."""
        gw = self.meshcom
        mesh = f"MeshCom {getattr(gw, 'node_call', '')}".rstrip() if gw else "MeshCom off"
        return (f"{mesh}  Mail {self.store.count_unread()}  "
                f"Queue {self.store.count_pending()}")

    def dm_status_text(self) -> str:
        """Statuszeilen-Zusatz fuer eine offene MeshCom-DM-Frage."""
        dm = self.pending_dm
        if not dm:
            return ""
        return (f"DM {dm.get('call')} ({dm.get('count', 1)}): yes | no")

    def status_callsign(self) -> str:
        """Rufzeichenfeld der oberen Statusleiste.

        Weicht das MeshCom-Rufzeichen ([meshcom] mesh_call) vom HF-
        Rufzeichen ab (SSID zaehlt), stehen beide da, HF zuerst:
        ``DL4QB-2 / DB0SEP-2``.  Sonst nur das HF-Rufzeichen.
        """
        local = self.cfg.local_call
        if not self.cfg.getbool("meshcom", "enabled", False):
            return local
        mesh = (self.cfg.get("meshcom", "mesh_call", "") or "").strip().upper()
        if not mesh or mesh.casefold() == local.casefold():
            return local
        return f"{local} / {mesh}"

    def monitor_hidden(self) -> bool:
        """MeshCom-Client ohne Protokoll: kein Bereich unter der Trennlinie."""
        return self.simple_ui and not self.monitor_enabled

    def set_active(self, index: int) -> None:
        if 0 <= index < len(self.windows):
            self.active = index
            win = self.windows[index]
            if self._is_radio_window(win):
                self.last_chat_index = index
                win.unread = 0
            elif win.transport in ("mesh", "mesh_stream", "mesh_dm", "mheard", "mail", "review", "mailbox"):
                win.unread = 0
                if win.transport == "mailbox":
                    self.ensure_local_box()
                if win.transport == "review":
                    self._refresh_review()
                elif win.transport == "mheard":
                    self._refresh_mheard()
            elif win.unread:
                for entry in list(self.broadcasts):
                    entry["seen"] = True
                self._rebuild_broadcasts()
                self._save_broadcasts()

    def cycle_window(self, delta: int) -> None:
        vis = self.visible_windows()
        if not vis:
            return
        pos = vis.index(self.win) if self.win in vis else 0
        self.set_active(vis[(pos + delta) % len(vis)].index - 1)

    def adjust_monitor(self, delta: int) -> None:
        self.monitor_height = max(4, min(30, self.monitor_height + delta))

    # ==================================================================
    # Chat
    # ==================================================================
    def _is_room_window(self, win: Optional[Window] = None) -> bool:
        if "room" in (self.peer_caps or ()):
            return True
        try:
            session = self.window_session(win)
            if session and "room" in (session.peer_caps or ()):
                return True
        except Exception:
            pass
        return False

    def on_chat_text(self, peer: str, text: str) -> None:
        if self.link_purpose in ("bbsync", "imgsync"):
            # Text einer Box waehrend des Abgleichs gehoert in kein Fenster
            self.log.info("bbsync: text from %s ignored: %s", peer, text[:80])
            return
        win = self.ensure_window(peer)
        win.typing_until = 0.0
        tag = "rx"
        if self._is_room_window(win):
            tag = "info" if text.startswith("***") else "rx"
            win.add(text, tag)
        else:
            win.add_chat(peer, text, own=False)
        is_radio_chat = tag == "rx" and not self._is_room_window(win)
        if win is not self.win:
            if tag == "rx":          # Raummeldungen (***) zaehlen nicht
                win.unread += 1
            self.notify(f"Message from {peer}")
        if is_radio_chat:
            self.sound("radio_chat")

    def on_chat_typing(self, peer: str) -> None:
        """Gegenstelle schreibt (kurzes Signal, kein Chattext)."""
        if self.link_purpose in ("bbsync", "imgsync"):
            return
        try:
            win = self.find_window(peer)
        except Exception:
            win = None
        if win is None or self._is_box_window(win) or self._is_room_window(win):
            return
        win.typing_until = time.time() + TYPING_TTL
        win.seq += 1

    def notify_local_typing(self, win: Optional[Window] = None) -> bool:
        """Schreib-Signal an die 1:1-Chat-Gegenstelle (hoechstens alle 10 s).

        Nur bei 1:1-Funk-Chat, wenn die Gegenstelle das Cap ``typing`` im
        HELLO gemeldet hat.  Alte Stationen bekommen dadurch kein Signal und
        keine unbekannte Zeile."""
        win = self.win if win is None else win
        if win is None or not self._is_radio_window(win) or self._is_box_window(win):
            return False
        if win.status != "connected" or self._is_room_window(win):
            return False
        try:
            link = self.window_link(win)
            session = self.window_session(win)
        except Exception:
            return False
        if not link or not getattr(link, "connected", False) or session is None:
            return False
        caps = set(getattr(session, "peer_caps", None) or ())
        if "typing" not in caps or "room" in caps or "mailbox" in caps:
            return False
        now = time.time()
        if now - getattr(win, "typing_sent_at", 0.0) < TYPING_INTERVAL:
            return False
        win.typing_sent_at = now
        try:
            port = self.window_port(win)
            idx = self._window_slot(win)
            with self.port_context(port, idx):
                return bool(self._relay_line_send("GNOS/1 TYPING"))
        except Exception:
            return False

    def send_chat(self, text: str) -> None:
        if not self.link or not self.link.connected or self.mode != "chat":
            self.system("Not connected. Connect with 'c <call>'.", "warn")
            return
        if not self._relay_line_send(f"GNOS/1 CHAT {text}"):
            self.system("Sending failed (link busy).", "warn")
            return
        # Die eigene Zeile gehoert immer in das Fenster der Verbindung, nie
        # in ein fremdes HF-Fenster (Befund 25.11.: der Chat lief dort
        # sichtbar weiter).
        win = self._chat_window()
        if win.readonly:
            # Schutz: nie in ein reines Anzeigefenster schreiben.
            win = self.windows[self.last_chat_index]
        if self.win.readonly:
            # Broadcast-Fenster ist nur zur Anzeige; Text geht an den
            # zuletzt aktiven Chat (bisheriges Verhalten).
            self.set_active(win.index - 1)
        if "mailbox" in (self.peer_caps or ()) and "room" not in (self.peer_caps or ()):
            # Dialog mit einer Mailbox: eigene Eingaben nicht wiederholen
            # (Vorgabe Betreiber 28.11.2026), nur die Antworten absetzen.
            win.ensure_sep()
        elif "room" in (self.peer_caps or ()):
            # Convers-Raum: eigene Eingabe direkt als Raumzeile anzeigen,
            # ohne den stoerenden Raum-Header "DL4QB-11" / "Me" zu erzeugen.
            nick = self.cfg.base_call
            if text.startswith("/me "):
                win.add(f"* {nick} {text[4:].strip()}", "tx")
            elif text.startswith("//"):
                win.add(f"{nick}> {text[1:]}", "tx")
            elif not text.startswith("/"):
                win.add(f"{nick}> {text}", "tx")
        else:
            win.add_chat("Me", text, own=True)
        if not self.simple_ui and win is not self.win:
            # Expliziter "chat <text>"/"say <text>" aus einem anderen
            # Fenster: die Zeile steht im Fenster der Verbindung, im aktiven
            # Fenster bleibt nur ein kurzer Hinweis.
            peer = (self.link.peer_call if self.link else "") or win.full_call or "?"
            self.system(f"-> sent to {peer} (window {win.index})", "info")

    # ==================================================================
    # Convers (Konferenzmodus)
    # ==================================================================
    def _convers_win(self) -> Window:
        """Fenster des HF-Convers: das Chatfenster der Gegenstelle.

        Convers-Zeilen gehoeren dorthin, auch wenn gerade ein anderes Fenster
        (z. B. ein Mesh-Chat) aktiv ist; sonst landeten sie im aktiven
        Fenster und fehlten im Convers-Verlauf (Befund 21.11.).
        """
        win = self._chat_window()
        if win is not self.win and self._is_radio_window(win):
            win.unread += 1
        return win

    def _telnet_show(self, channel: str, text: str, chat: bool = False) -> None:
        """Zeile eines lokalen Telnet-Raums anzeigen.

        Nur dort, wo sie hingehoert: im Fenster eines Funk-Convers in diesem
        Kanal (bzw. der Bruecke), sonst in einem freien Funkfenster - nie in
        einem Fenster mit laufendem 1:1-Chat (live 29.11.).  Ist keines frei,
        steht sie nur im Monitor."""
        anchor = self._bridge_anchor(channel)
        if anchor is None:
            ports = self._convers_ports_in_channel(channel)
            anchor = ports[0] if ports else None
        if anchor is not None:
            with self.port_context(anchor):
                self._telnet_add(self._convers_win(), text, chat)
            return
        win = self._telnet_win()
        if win is None:
            self._log_monitor("SYS", None, error=f"Telnet {text}")
            return
        self._telnet_add(win, text, chat)
        if chat and win is not self.win:
            win.unread += 1

    def _telnet_add(self, win: Window, text: str, chat: bool) -> None:
        if chat:
            self._chat_add(win, text, "rx")
        else:
            win.ensure_sep()
            win.add(text, "info")

    def _telnet_win(self) -> Optional[Window]:
        """Freies Funkfenster (aktives zuerst) fuer Zeilen, die niemand
        angefordert hat (Telnet-Raum, mitgehoerte UI-Rahmen): nie eines mit
        Verbindung, nie Mesh oder Broadcast; sonst ``None``."""
        if self.simple_ui:
            candidates = [self.win]
        else:
            candidates = [self.win, self.windows[self.last_chat_index], *self.windows]
        for win in candidates:
            if not (self.simple_ui or self._is_radio_window(win)):
                continue
            if win.target and win.status in ("connected", "calling"):
                continue
            return win
        return None

    def _conv_sys(self, text: str, tag: str = "sys") -> None:
        win = self._convers_win()
        win.ensure_sep()
        win.add(f"*** {text}", tag)

    def _send_convers(self, line: str) -> bool:
        if not self.link or not self.link.connected:
            return False
        return self.link.send_data(line.encode("utf-8", "replace"))

    # -- Cross-Convers: ein Kanal ueber mehrere Ports (auftrag.md 3.7) ----
    CONVERS_DEDUP_SECONDS = 10.0

    @staticmethod
    def _port_source(port) -> str:
        return f"port:{getattr(port, 'key', None) or port.name}"

    def _convers_channels_in_use(self) -> list[str]:
        """Kanaele aller Port-Sessions (Reihenfolge der Portliste)."""
        channels: list[str] = []
        for port in self._convers_endpoints():
            state = getattr(getattr(port, "session", None), "convers", None)
            if state is not None and state.channel not in channels:
                channels.append(state.channel)
        return channels

    def _convers_active_channel(self) -> str:
        """Der eine aktive Kanal; parallele Kanaele sind nicht erlaubt."""
        channels = self._convers_channels_in_use()
        return channels[0] if channels else ""

    def _convers_ports_in_channel(self, channel: str) -> list:
        """Alle Port-Sessions, die in ``channel`` sind."""
        if not channel:
            return []
        found = []
        for port in self._convers_endpoints():
            state = getattr(getattr(port, "session", None), "convers", None)
            if state is not None and state.channel == channel:
                found.append(port)
        return found

    def _convers_member_add(self, channel: str, nick: str,
                            source: str) -> None:
        if not channel or not nick or not source:
            return
        key = convmod.normalize_nick(nick).upper()
        with self._convers_lock:
            members = self._convers_members.setdefault(channel, {})
            members.setdefault(key, set()).add(source)

    def _convers_member_remove(self, channel: str, nick: str,
                               source: Optional[str] = None) -> None:
        if not channel or not nick:
            return
        key = convmod.normalize_nick(nick).upper()
        with self._convers_lock:
            members = self._convers_members.get(channel)
            if not members or key not in members:
                return
            if source is None:
                members.pop(key, None)
            else:
                members[key].discard(source)
                if not members[key]:
                    members.pop(key, None)
            if not members:
                self._convers_members.pop(channel, None)

    def _convers_member_sources(self, channel: str, nick: str) -> set[str]:
        key = convmod.normalize_nick(nick).upper()
        with self._convers_lock:
            return set(self._convers_members.get(channel, {}).get(key, set()))

    def _convers_member_nicks(self, channel: str, room: bool = True) -> list[str]:
        with self._convers_lock:
            names = set(self._convers_members.get(channel, {}))
        if room:
            names.update(self._room_nicks(channel))
        if channel == getattr(self, "_mesh_convers_channel", ""):
            names.update(convmod.normalize_nick(c).upper() for c in self.mesh_convers)
        return sorted(names)

    def _convers_drop_port(self, port, channel: str = "") -> None:
        """Alle Quellen ``port:<name>`` entfernen (Port-Session endet)."""
        source = self._port_source(port)
        with self._convers_lock:
            for name in list(self._convers_members):
                if channel and name != channel:
                    continue
                members = self._convers_members[name]
                for nick in list(members):
                    members[nick].discard(source)
                    if not members[nick]:
                        members.pop(nick, None)
                if not members:
                    self._convers_members.pop(name, None)

    @staticmethod
    def _convers_source_label(source: str) -> str:
        if source.startswith("port:"):
            return source[5:].split("#", 1)[0]
        return source

    def _convers_member_display_list(self, channel: str) -> list[str]:
        """``NICK (quelle)`` fuer alle Teilnehmer eines Kanals."""
        own = self.cfg.local_call.upper()
        entries = []
        with self._convers_lock:
            members = {nick: set(sources) for nick, sources
                       in self._convers_members.get(channel, {}).items()}
        for nick in self._room_nicks(channel):
            members.setdefault(nick, set()).add("room")
        if channel == getattr(self, "_mesh_convers_channel", ""):
            for call in self.mesh_convers:
                members.setdefault(convmod.normalize_nick(call).upper(), set()).add("mesh")
        for nick in sorted(members):
            if nick == own:
                entries.append(f"{nick} (local)")
                continue
            labels = sorted(self._convers_source_label(src)
                            for src in members[nick])
            entries.append(f"{nick} ({'+'.join(labels)})" if labels else nick)
        return entries

    def _convers_member_display(self, channel: str) -> str:
        return ", ".join(self._convers_member_display_list(channel))

    def _convers_names(self, channel: str) -> set[str]:
        """Alle bekannten Nicks eines Kanals (fuer WHO/NAMES)."""
        names = set(self._convers_member_nicks(channel))
        for port in self._convers_ports_in_channel(channel):
            state = port.session.convers
            if state is not None:
                names.update(state.members)
        return names

    def _convers_received_names(self, channel: str, members: str) -> str:
        """NAMES-Inhalt mit bekannter Quelle anzeigen (``NICK (hf)``)."""
        own = self.cfg.local_call.upper()
        shown = []
        for raw in (members or "").split(","):
            nick = convmod.normalize_nick(raw, "") if raw.strip() else ""
            if not nick:
                continue
            key = nick.upper()
            if key == own:
                shown.append(f"{key} (local)")
                continue
            sources = self._convers_member_sources(channel, key)
            if sources:
                labels = sorted(self._convers_source_label(src)
                                for src in sources)
                shown.append(f"{key} ({'+'.join(labels)})")
            else:
                shown.append(key)
        return ", ".join(shown)

    def _convers_target_ports(self, channel: str, nick: str) -> list:
        """Ports, ueber die ``nick`` in diesem Kanal erreichbar ist."""
        found = []
        for source in sorted(self._convers_member_sources(channel, nick)):
            if not source.startswith("port:"):
                continue
            port = next((ep for ep in self._convers_endpoints()
                         if self._port_source(ep) == source), None)
            if port is not None and port not in found:
                found.append(port)
        return found

    def _convers_seen(self, channel: str, verb: str, nick: str,
                      text: str, source: str = "local") -> bool:
        """Schleifenschutz: eine weitergeleitete Zeile nicht erneut verarbeiten.

        Eine Schleife liegt nur vor, wenn dieselbe Zeile innerhalb von
        ``CONVERS_DEDUP_SECONDS`` ueber einen ANDEREN Weg (``source``) wieder
        ankommt.  Wiederholt ein Teilnehmer seine Zeile ueber denselben Weg
        ("ok", 5 s spaeter "ok"), ist das eine echte neue Zeile (Review
        27.11.: sie wurde bisher verworfen, ebenso ein schnelles Verlassen
        und Wiederbetreten).
        """
        key = (channel, (verb or "").upper(),
               convmod.normalize_nick(nick).upper(), text)
        now = time.time()
        with self._convers_lock:
            for old, (stamp, _src) in list(self._convers_seen_at.items()):
                if now - stamp > self.CONVERS_DEDUP_SECONDS:
                    self._convers_seen_at.pop(old, None)
            previous = self._convers_seen_at.get(key)
            if previous is None or previous[1] == source:
                self._convers_seen_at[key] = (now, source)
        if previous is None:
            return False
        return previous[1] != source

    def _convers_forward(self, channel: str, line: str, origin=None,
                         targets=None) -> int:
        """Zeile an die anderen Port-Sessions eines Kanals weitergeben.

        ``origin`` ist die Port-Session, von der die Zeile kam; sie bekommt
        sie nie zurueck.  ``targets`` beschraenkt die Empfaenger (PRIV).
        """
        sent = 0
        for port in self._convers_ports_in_channel(channel):
            if origin is not None and port is origin:
                continue
            if targets is not None and port not in targets:
                continue
            if self._convers_send_port(port, channel, line):
                sent += 1
        return sent

    def _convers_send_port(self, port, channel: str, line: str) -> bool:
        """Zeile ueber den Link eines Ports senden, ohne andere zu warten.

        Liegt der Rueckstau ueber ``[convers] max_backlog``, wird die Zeile
        fuer diesen Port verworfen und gezaehlt.  Faellt er wieder unter die
        Haelfte, bekommt der Port einmal die ``text shortened``-Zeile.
        """
        link = getattr(port, "link", None)
        if link is None or not getattr(link, "connected", False):
            return False
        session = getattr(port, "session", None)
        limit = self.cfg.getint("convers", "max_backlog", 1024)
        if limit > 0 and session is not None:
            try:
                backlog = port.backlog_bytes()
            except Exception:
                backlog = 0
            if backlog > limit:
                session.convers_dropped = int(
                    getattr(session, "convers_dropped", 0)) + 1
                return False
            dropped = int(getattr(session, "convers_dropped", 0))
            if dropped and backlog < limit / 2:
                session.convers_dropped = 0
                state = session.convers
                nick = state.nick if state is not None else self.cfg.local_call
                notice = convmod.msg_line(
                    channel, nick,
                    f"*** text shortened: {dropped} line(s) dropped "
                    f"(slow link)")
                self._convers_send_raw(port, notice)
        return self._convers_send_raw(port, line)

    def _convers_send_raw(self, port, line: str) -> bool:
        link = getattr(port, "link", None)
        if link is None or not getattr(link, "connected", False):
            return False
        if port is self._ctx_endpoint() and self.link is link:
            # Im Kontext dieses Ports bleibt ``_send_convers`` (und damit
            # auch ein Test-Doppel) wirksam.
            return self._send_convers(line)
        return link.send_data(line.encode("utf-8", "replace"))

    def _convers_port_closed(self, port, channel: str = "",
                             lost_nick: str = "") -> Optional[str]:
        """Eine Port-Session aus dem Kanal nehmen (Link weg/Partner weg).

        Andere Port-Sessions im selben Kanal bleiben, bis auch sie den
        Kanal verlassen.
        """
        state = getattr(getattr(port, "session", None), "convers", None)
        if state is None:
            return
        channel = channel or state.channel
        nick = (lost_nick or state.peer_nick or
                (port.link.peer_call if port.link else "") or "")
        if nick:
            state.member_left(nick)
            self._convers_member_remove(channel, nick, self._port_source(port))
            self._convers_seen(channel, "LEAVE", nick, "")
            self._convers_forward(channel,
                                  convmod.leave_line(channel, nick),
                                  origin=port)
        self._convers_drop_port(port, channel)
        port.session.convers = None
        connected = bool(port.link and port.link.connected)
        port.session.mode = "chat" if connected else "command"
        return channel

    def cmd_convers(self, args: list[str]) -> None:
        if not self.link or not self.link.connected or self.mode not in ("chat", "convers"):
            self._conv_sys("Convers only in to active chat connection.", "warn")
            return
        _rport, _rslot = self._relay_slot_current()
        if _rslot is not None and getattr(_rslot, "purpose", "") == "relay":
            self._conv_sys("Convers is not available over relay yet.", "warn")
            return
        try:
            channel = convmod.normalize_channel(args[0] if args else convmod.DEFAULT_CHANNEL)
        except ValueError as exc:
            self._conv_sys(str(exc), "warn")
            return
        if self.convers:
            if self.convers.channel == channel:
                self.convers.members.add(self.cfg.local_call)
                self._convers_member_add(channel, self.cfg.local_call,
                                         self._port_source(self._ctx_endpoint()))
                self.mode = "convers"
                self._send_convers(convmod.names_line(
                    channel, self._convers_names(channel)))
                self._conv_sys(f"Convers {channel} is already active.", "info")
            else:
                self._conv_sys(f"Convers {self.convers.channel} is active - "
                            f"leave it first with /leave.", "warn")
            return
        # Ein Kanal darf auf mehreren Ports laufen; ein anderer Kanal
        # parallel nicht (Hinweis wie bisher).
        active = self._convers_channels_in_use()
        if active and channel not in active:
            self._conv_sys(f"Convers {active[0]} is active - "
                           f"leave it first with /leave.", "warn")
            return
        if self.pending_invite:
            self._conv_sys("A convers request is already running.", "warn")
            return
        if self.cfg.getbool("convers", "require_consent", True):
            self._start_invite(channel, origin="hf")
            return
        self._begin_convers(channel, peer="")

    def _notify_room(self, channel: str, text: str) -> None:
        if self.telnet and channel:
            self.telnet.broadcast(f"[{channel}] {text}", channel)

    def _start_invite(self, channel: str, origin: str = "hf",
                      origin_channel: str = "", nick: str = "") -> None:
        self._invite_seq += 1
        invite_id = f"{int(time.time())}-{self._invite_seq}"
        peer = (self.link.peer_call if self.link else "") or ""
        self.pending_invite = PendingInvite(
            id=invite_id, channel=channel, nick=peer or nick,
            direction="out", origin=origin, origin_channel=origin_channel,
            expires=time.time() + self.cfg.getint("convers", "invite_timeout", 60),
        )
        if self.link and self.link.connected:
            self._send_convers(convmod.invite_line(
                invite_id, channel, self.cfg.local_call))
        if self.log:
            self.log.info("Convers invitation to %s (%s), origin %s",
                          peer or "peer", channel, origin)
        if origin == "telnet":
            self._notify_room(origin_channel,
                              f"*** Request to {peer or 'HF'} sent "
                              f"({channel}), waiting for consent.")
            self._conv_sys(f"Convers request from telnet to {peer or 'HF'} made.", "info")
        else:
            self._conv_sys(f"Convers invitation to {peer or 'peer'} sent "
                        f"({channel}). Consent required.", "info")

    def _begin_convers(self, channel: str, peer: str,
                       bridge_channel: str = "") -> None:
        port = self._ctx_endpoint()
        state = convmod.ConversState(channel=channel)
        state.join(self.cfg.local_call)
        if peer:
            state.peer_joined(peer)
        port.session.convers = state
        port.session.mode = "convers"
        source = self._port_source(port)
        self._convers_member_add(channel, state.nick, source)
        if peer:
            self._convers_member_add(channel, peer, source)
        self.mode = "convers"
        self._send_convers(convmod.join_line(channel, state.nick))
        self._conv_sys(f"Convers {channel} joined as {state.nick}.", "ok")
        for help_line in convmod.help_lines():
            self._convers_win().add(help_line, "info")
        if bridge_channel:
            self.bridge_channel = bridge_channel
            self._notify_room(bridge_channel,
                              f"*** HF bridge to {channel} active.")
            # Lokale Teilnehmer der Bruecke sind Teil des Kanals.
            for nick in self.local_rooms.get(bridge_channel, set()):
                self._convers_member_add(channel, nick, "telnet")
        own = state.nick.upper()
        peer_up = (peer or "").upper()
        known = self._convers_member_nicks(channel)
        if peer:
            # Schon bekannte Teilnehmer (andere Ports, MeshCom, Bruecke)
            # diesem Link nennen, damit beide Seiten denselben Kanal sehen.
            for nick in known:
                if nick == own or nick == peer_up:
                    continue
                self._send_convers(convmod.join_line(channel, nick))
            # Die eigene Weiterleitung gilt als gesehen; die Gegenstelle
            # schickt ihr JOIN gleich noch einmal (Schleifenschutz).
            self._convers_seen(channel, "JOIN", peer, "")
            self._convers_forward(channel, convmod.join_line(channel, peer),
                                  origin=port)
        if bridge_channel:
            if not peer:
                for nick in sorted(self.local_rooms.get(bridge_channel, set())):
                    self._send_convers(convmod.join_line(channel, nick))
                    self._convers_forward(
                        channel, convmod.join_line(channel, nick), origin=port)
            self._send_convers(convmod.names_line(
                channel, self._convers_names(channel)))

    def cmd_yes(self) -> None:
        """``yes``: offene MeshCom-DM-Frage annehmen, sonst Convers-Einladung."""
        inv = self.pending_invite
        incoming = inv is not None and inv.direction == "in"
        if self.pending_dm is not None and not incoming:
            self._accept_dm()
            return
        if incoming:
            self.cmd_join()
            return
        self._conv_sys("No open request.", "warn")

    def cmd_join(self) -> None:
        inv = self.pending_invite
        if not inv or inv.direction != "in":
            self._conv_sys("No open convers invitation.", "warn")
            return
        self._send_convers(convmod.accept_line(
            inv.id, inv.channel, self.cfg.local_call))
        self.convers_confirm_id = inv.id
        self.pending_invite = None
        self._begin_convers(inv.channel, inv.nick)

    def cmd_no(self) -> None:
        inv = self.pending_invite
        incoming = inv is not None and inv.direction == "in"
        if self.pending_dm is not None and not incoming:
            self._decline_dm()
            return
        if not inv:
            self._conv_sys("No open convers invitation.", "warn")
            return
        reason = "declined" if inv.direction == "in" else "aborted"
        self._send_convers(convmod.decline_line(inv.id, reason))
        if inv.origin == "telnet":
            self._notify_room(inv.origin_channel,
                              f"*** HF has {reason}.")
        self.pending_invite = None
        if inv.direction == "in":
            self._conv_sys(f"Convers invitation {inv.channel} declined.", "info")
        else:
            self._conv_sys("Convers request aborted.", "info")

    def _expire_invite(self) -> None:
        inv = self.pending_invite
        if not inv or time.time() < inv.expires:
            return
        self._send_convers(convmod.decline_line(inv.id, "timeout"))
        if inv.origin == "telnet":
            self._notify_room(inv.origin_channel,
                              "*** No answer to the convers request.")
        if inv.direction == "in":
            self._conv_sys(f"Convers invitation {inv.channel} expired.", "warn")
        else:
            self._conv_sys("No answer to the convers invitation.", "warn")
        self.pending_invite = None

    def on_convers(self, peer: str, arg: str) -> None:
        verb, parts = convmod.parse(arg)
        if not parts:
            return

        # -- Einladung / Zustimmung -----------------------------------
        if verb == "INVITE":
            if len(parts) < 3:
                return
            invite_id, channel, nick = parts[0], parts[1], parts[2]
            try:
                channel = convmod.normalize_channel(channel)
            except ValueError:
                return
            nick = convmod.normalize_nick(nick, peer)
            active = self._convers_channels_in_use()
            busy_channel = ""
            if self.pending_invite:
                busy_channel = "other request open"
            elif self.convers and self.convers.channel != channel:
                busy_channel = f"Convers {self.convers.channel} active"
            elif active and channel not in active:
                busy_channel = f"Convers {active[0]} active"
            if busy_channel:
                self._send_convers(convmod.decline_line(invite_id, "busy"))
                self._conv_sys(f"Convers invitation from {nick} ({channel}) declined "
                            f"automatically: {busy_channel}.", "warn")
                return
            if not self.cfg.getbool("convers", "require_consent", True):
                self._send_convers(convmod.accept_line(
                    invite_id, channel, self.cfg.local_call))
                self._begin_convers(channel, nick)
                return
            self.pending_invite = PendingInvite(
                id=invite_id, channel=channel, nick=nick, direction="in",
                origin="hf",
                expires=time.time() + self.cfg.getint("convers", "invite_timeout", 60),
            )
            if self.log:
                self.log.info("Convers invitation from %s for %s", nick, channel)
            self._conv_sys(f"{nick} invites to convers {channel}.", "info")
            self._conv_sys("Accept with ':join', decline with ':no'.", "info")
            self.notify(f"Convers invitation from {nick}")
            return

        if verb == "ACCEPT":
            inv = self.pending_invite
            if not inv or inv.direction != "out":
                return
            if parts and parts[0] != inv.id:
                return
            nick = convmod.normalize_nick(parts[2] if len(parts) > 2 else inv.nick, peer)
            self.pending_invite = None
            bridge = inv.origin_channel if inv.origin == "telnet" else ""
            self._begin_convers(inv.channel, nick, bridge_channel=bridge)
            return

        if verb == "DECLINE":
            inv = self.pending_invite
            if not inv or inv.direction != "out":
                # Ablehnung traf nach unserer Annahme ein (z. B. Timeout
                # der Gegenseite): Convers wieder verlassen.
                if (self.convers and self.convers_confirm_id
                        and parts and parts[0] == self.convers_confirm_id):
                    self._send_convers(convmod.leave_line(
                        self.convers.channel, self.convers.nick))
                    self._conv_sys("Convers aborted: the peer did not "
                                "confirm the invitation.", "warn")
                    self._notify_room(self.bridge_channel,
                                      "*** Convers aborted (no confirmation).")
                    self.convers = None
                    self.convers_confirm_id = None
                    self.bridge_channel = None
                    self.mode = "chat" if self.link and self.link.connected else "command"
                return
            if parts and parts[0] != inv.id:
                return
            reason = " ".join(parts[1:]) or "declined"
            self.pending_invite = None
            if inv.origin == "telnet":
                self._notify_room(inv.origin_channel,
                                  f"*** HF declined the convers request ({reason}).")
            self._conv_sys(f"Convers request declined: {reason}", "warn")
            return

        if verb == "JOIN":
            if len(parts) < 2:
                return
            try:
                channel = convmod.normalize_channel(parts[0])
            except ValueError:
                return
            nick = convmod.normalize_nick(parts[1], peer)
            if self.convers is None:
                active = self._convers_channels_in_use()
                if active and channel not in active:
                    self._conv_sys(f"Convers {active[0]} is active - "
                                   f"cannot join {channel}.", "warn")
                    return
                if self.pending_invite and self.pending_invite.direction == "out":
                    inv = self.pending_invite
                    self.pending_invite = None
                    bridge = inv.origin_channel if inv.origin == "telnet" else ""
                    self._begin_convers(inv.channel, nick, bridge_channel=bridge)
                    return
                if self.cfg.getbool("convers", "require_consent", True):
                    # Alter Peer ohne INVITE: als Einladung behandeln.
                    self.pending_invite = PendingInvite(
                        id=f"legacy-{int(time.time())}", channel=channel,
                        nick=nick, direction="in", origin="hf",
                        expires=time.time() + self.cfg.getint(
                            "convers", "invite_timeout", 60),
                    )
                    self._conv_sys(f"{nick} wants to join convers {channel}.", "info")
                    self._conv_sys("Accept with ':join', decline with ':no'.", "info")
                    return
                self._begin_convers(channel, nick)
                return
            if channel == self.convers.channel:
                if self._convers_seen(channel, "JOIN", nick, "",
                                      source=self._port_source(
                                          self._ctx_endpoint())):
                    return
                self.convers.peer_joined(nick)
                self._convers_member_add(
                    channel, nick, self._port_source(self._ctx_endpoint()))
                self.mode = "convers"
                self._conv_sys(f"Convers {channel}: {nick} has joined.", "info")
                self._room_feed(channel, f"*** {nick} ist da", store=False)
                self._mesh_convers_out(f"[{channel}] *** {nick} joined")
                if self.bridge_channel:
                    self._notify_room(self.bridge_channel,
                                      f"*** {nick} has joined")
                self._convers_forward(
                    channel, convmod.join_line(channel, nick),
                    origin=self._ctx_endpoint())
            else:
                self._conv_sys(f"Convers: {nick} is in {channel}, du in "
                            f"{self.convers.channel}.", "warn")
            return

        # -- Nachrichten nur in einer bestehenden Session -------------
        if self.convers is None:
            return
        try:
            channel = convmod.normalize_channel(parts[0])
        except ValueError:
            return
        if channel != self.convers.channel:
            return
        room = self.bridge_channel
        origin = self._ctx_endpoint()
        port_source = self._port_source(origin)

        if verb == "MSG" and len(parts) >= 3:
            nick = convmod.normalize_nick(parts[1])
            text = " ".join(parts[2:])
            if self._convers_seen(channel, "MSG", nick, text,
                                  source=port_source):
                return
            self.convers_confirm_id = None
            self.convers.peer_joined(nick)
            self._convers_member_add(channel, nick, port_source)
            self._chat_add(self._convers_win(), f"[{channel}] {nick}> {text}", "rx")
            self._room_feed(channel, f"{nick}> {text}")
            if room:
                self._notify_room(room, f"[{channel}] {nick}> {text}")
            self._mesh_convers_out(f"[{channel}] {nick}> {text}")
            self._convers_forward(channel,
                                  convmod.msg_line(channel, nick, text),
                                  origin=origin)
            self.on_convers_message(peer, channel, nick, text)
        elif verb == "ACTION" and len(parts) >= 3:
            nick = convmod.normalize_nick(parts[1])
            text = " ".join(parts[2:])
            if self._convers_seen(channel, "ACTION", nick, text,
                                  source=port_source):
                return
            self.convers.peer_joined(nick)
            self._convers_member_add(channel, nick, port_source)
            self._convers_win().add(f"[{channel}] * {nick} {text}", "info")
            self._room_feed(channel, f"* {nick} {text}")
            if room:
                self._notify_room(room, f"[{channel}] * {nick} {text}")
            self._mesh_convers_out(f"[{channel}] * {nick} {text}")
            self._convers_forward(channel,
                                  convmod.action_line(channel, nick, text),
                                  origin=origin)
        elif verb == "PRIV" and len(parts) >= 4:
            sender, target = convmod.normalize_nick(parts[1]), parts[2]
            text = " ".join(parts[3:])
            if self._convers_seen(channel, "PRIV", sender, f"{target}|{text}",
                                  source=port_source):
                return
            self._convers_member_add(channel, sender, port_source)
            if self._room_private_in(sender, target, text) and target.upper() not in (
                    self.cfg.base_call, self.cfg.local_call, self.convers.nick.upper()):
                return
            if target.upper() in (self.cfg.base_call, self.cfg.local_call,
                                  self.convers.nick.upper()):
                self._convers_win().add(f"[{channel}] *private* {sender}> {text}", "mail")
                if room:
                    self._notify_room(room, f"[{channel}] *private* {sender}> {text}")
            elif self._mesh_convers_priv(target, f"[{channel}] *private* {sender}> {text}"):
                self._convers_win().add(f"[{channel}] *private* {sender} to {target}: {text}", "mail")
            elif self.telnet and self.telnet.send_to_nick(
                    target, f"[{channel}] *private* {sender}> {text}"):
                self._convers_win().add(f"[{channel}] *private* {sender} to {target}: {text}", "mail")
            else:
                # Nick ueber einen anderen Port erreichbar? Nur dorthin
                # weitergeben (kein Rundruf privater Zeilen).
                target_ports = [port for port in
                                self._convers_target_ports(channel, target)
                                if port is not origin]
                if target_ports and self._convers_forward(
                        channel,
                        convmod.priv_line(channel, sender, target, text),
                        origin=origin, targets=target_ports):
                    self._convers_win().add(
                        f"[{channel}] *private* {sender} to {target}: {text}",
                        "mail")
                else:
                    self._conv_sys(f"Convers: private message to {target} seen.", "info")
        elif verb == "TOPIC":
            topic = " ".join(parts[1:])
            if self._convers_seen(channel, "TOPIC", self.convers.nick, topic,
                                  source=port_source):
                return
            for port in self._convers_ports_in_channel(channel):
                port.session.convers.topic = topic
            self.convers.topic = topic
            self._convers_win().add(f"[{channel}] Topic: {self.convers.topic or '(leer)'}", "info")
            self._room_feed(channel, f"*** Thema: {topic or '(keins)'}")
            if room:
                self._notify_room(room, f"[{channel}] Topic: {self.convers.topic or '(leer)'}")
            self._mesh_convers_out(f"[{channel}] Topic: {self.convers.topic or '-'}")
            self._convers_forward(channel,
                                  convmod.topic_line(channel, topic),
                                  origin=origin)
        elif verb == "LEAVE" and len(parts) >= 2:
            nick = convmod.normalize_nick(parts[1])
            if self._convers_seen(channel, "LEAVE", nick, "",
                                  source=port_source):
                return
            state = self.convers
            own_nick = state.nick
            state.member_left(nick)
            self._convers_member_remove(channel, nick)
            self._conv_sys(f"Convers {channel}: {nick} has left.", "info")
            self._room_feed(channel, f"*** {nick} ist gegangen", store=False)
            self._mesh_convers_out(f"[{channel}] *** {nick} left")
            if room:
                self._notify_room(room, f"[{channel}] *** {nick} has left")
            self._convers_forward(channel,
                                  convmod.leave_line(channel, nick),
                                  origin=origin)
            hf_peer = ((self.link.peer_call if self.link else "") or peer or "").upper()
            if hf_peer and nick.upper() == hf_peer \
                    and nick.upper() != own_nick.upper():
                # Nur diese Port-Session verlaesst den Kanal; andere Ports
                # bleiben (Cross-Convers).  Erst wenn keine Port-Session
                # mehr im Kanal ist, endet er wie bisher.
                self._convers_drop_port(origin, channel)
                if room:
                    self._notify_room(room, f"*** HF bridge to {channel} ended.")
                origin.session.bridge_channel = None
                origin.session.convers = None
                connected = bool(self.link and self.link.connected)
                origin.session.mode = "chat" if connected else "command"
                if not self._convers_ports_in_channel(channel):
                    self._conv_sys(f"Convers {channel} ended - back in chat.",
                                   "info")
        elif verb == "WHO":
            self._send_convers(convmod.names_line(
                channel, self._convers_names(channel)))
        elif verb == "NAMES":
            members = parts[1] if len(parts) > 1 else ""
            shown = self._convers_received_names(channel, members)
            self._convers_win().add(
                f"[{channel}] members: {shown or '(nobody)'}", "info")
            if room:
                self._notify_room(room, f"[{channel}] members: {shown or '(nobody)'}")

    def on_convers_message(self, peer: str, channel: str, nick: str, text: str) -> None:
        """Hook fuer Unterklassen (z. B. die Fake-Station)."""

    def leave_convers(self) -> None:
        """Aktiven Convers verlassen; gnos laeuft weiter.

        Gemeinsame Stelle fuer ``/leave``, ``/quit`` und ``/exit`` (auch aus
        einem anderen Fenster, siehe :meth:`submit`).  Ohne Convers passiert
        nichts.  Bei Cross-Convers verlaesst nur diese Port-Session den
        Kanal; andere Ports bleiben, bis auch sie ihn verlassen.
        """
        state = self.convers
        if not state:
            return
        port = self._ctx_endpoint()
        channel = state.channel
        nick = state.nick
        self._send_convers(convmod.leave_line(channel, nick))
        self._convers_seen(channel, "LEAVE", nick, "")
        state.members.discard(nick)
        self._convers_drop_port(port, channel)
        if self.bridge_channel:
            self._notify_room(self.bridge_channel,
                              f"*** HF has left convers {channel} left.")
            self.bridge_channel = None
        port.session.convers = None
        connected = bool(self.link and self.link.connected)
        port.session.mode = "chat" if connected else "command"
        if self._convers_ports_in_channel(channel):
            self._conv_sys(f"Convers {channel} left on {port.name}; the other "
                           f"ports stay in the channel.", "info")
        else:
            self._conv_sys(f"Convers {channel} left.", "info")
            with self._convers_lock:
                self._convers_members.pop(channel, None)

    def convers_input(self, line: str) -> None:
        state = self.convers
        if not state:
            self.mode = self._rest_mode()
            return
        port = self._ctx_endpoint()
        text = line.strip()
        if not text:
            return
        if text.startswith("/"):
            cmd, _, rest = text[1:].partition(" ")
            cmd = cmd.lower()
            self._convers_win().ensure_sep()
            if cmd in ("leave", "quit", "exit"):
                self.leave_convers()
            elif cmd == "join":
                try:
                    channel = convmod.normalize_channel(rest)
                except ValueError as exc:
                    self._conv_sys(str(exc), "warn")
                    return
                if channel == state.channel:
                    self._conv_sys(f"You are already in {channel}.", "info")
                    return
                # Ein anderer Kanal parallel bleibt abgelehnt: solange ein
                # anderer Port im alten Kanal ist, darf dieser nicht
                # wechseln.
                others = [other for other in
                          self._convers_ports_in_channel(state.channel)
                          if other is not port]
                if others:
                    self._conv_sys(f"Convers {state.channel} is active - "
                                   f"leave it first with /leave.", "warn")
                    return
                self._send_convers(convmod.leave_line(state.channel, state.nick))
                self._convers_drop_port(port, state.channel)
                if self.bridge_channel:
                    self._notify_room(self.bridge_channel,
                                      f"*** HF changes to {channel}.")
                    self.bridge_channel = None
                new_state = convmod.ConversState(channel=channel)
                new_state.join(state.nick)
                port.session.convers = new_state
                self._convers_member_add(channel, state.nick,
                                         self._port_source(port))
                self._send_convers(convmod.join_line(channel, state.nick))
                self._conv_sys(f"Convers {channel} joined.", "ok")
            elif cmd == "topic":
                topic = rest.strip()
                if not topic:
                    self._conv_sys(f"Topic {state.channel}: {state.topic or '(leer)'}", "info")
                    return
                for target_port in self._convers_ports_in_channel(state.channel):
                    target_port.session.convers.topic = topic
                state.topic = topic
                self._room_feed(state.channel, f"*** Thema ({state.nick}): {topic or '(keins)'}")
                self._send_convers(convmod.topic_line(state.channel, topic))
                self._convers_seen(state.channel, "TOPIC", state.nick, topic)
                self._conv_sys(f"Topic {state.channel}: {topic or '(leer)'}", "info")
                self._mesh_convers_out(f"[{state.channel}] Topic: {topic or '-'}")
                self._convers_forward(
                    state.channel, convmod.topic_line(state.channel, topic),
                    origin=port)
                if self.telnet:
                    self.telnet.broadcast(
                        f"[{state.channel}] Topic: {topic or '(leer)'}",
                        state.channel)
            elif cmd in ("who", "names"):
                self._send_convers(convmod.who_line(state.channel))
                names = self._convers_member_display(state.channel)
                self._convers_win().add(
                    f"[{state.channel}] members: {names or '(nobody)'}", "info")
            elif cmd == "msg":
                target, _, msg = rest.partition(" ")
                if not target or not msg:
                    self._conv_sys("Usage: /msg <nick> <text>", "warn")
                    return
                self._room_private_in(state.nick, target, msg)
                self._send_convers(convmod.priv_line(
                    state.channel, state.nick, target, msg))
                self._convers_seen(state.channel, "PRIV", state.nick,
                                   f"{target}|{msg}")
                self._convers_win().add(f"[{state.channel}] *private to {target}* {msg}", "mail")
                self._mesh_convers_priv(target, f"[{state.channel}] *private* {state.nick}> {msg}")
                target_ports = [other for other in
                                self._convers_target_ports(state.channel, target)
                                if other is not port]
                if target_ports:
                    self._convers_forward(
                        state.channel,
                        convmod.priv_line(state.channel, state.nick, target, msg),
                        origin=port, targets=target_ports)
                if self.telnet:
                    self.telnet.send_to_nick(
                        target, f"[{state.channel}] *private* {state.nick}> {msg}")
            elif cmd == "me":
                if not rest:
                    self._conv_sys("Usage: /me <action>", "warn")
                    return
                if rest:
                    self._send_convers(convmod.action_line(
                        state.channel, state.nick, rest))
                    self._convers_seen(state.channel, "ACTION", state.nick, rest)
                    self._convers_win().add(f"[{state.channel}] * {state.nick} {rest}", "info")
                    self._room_feed(state.channel, f"* {state.nick} {rest}")
                    self._mesh_convers_out(f"[{state.channel}] * {state.nick} {rest}")
                    self._convers_forward(
                        state.channel,
                        convmod.action_line(state.channel, state.nick, rest),
                        origin=port)
                    if self.telnet:
                        self.telnet.broadcast(
                            f"[{state.channel}] * {state.nick} {rest}",
                            state.channel)
            elif cmd == "nick":
                old = state.nick
                new = convmod.normalize_nick(rest, state.nick)
                state.nick = new
                self._convers_member_remove(state.channel, old,
                                            self._port_source(port))
                self._convers_member_add(state.channel, new,
                                         self._port_source(port))
                self._conv_sys(f"Convers name: {new}", "info")
            elif cmd == "help":
                for help_line in convmod.help_lines():
                    self._convers_win().add(help_line, "info")
            else:
                self._conv_sys(f"Unknown convers command: /{cmd}", "warn")
            return
        self._send_convers(convmod.msg_line(state.channel, state.nick, text))
        self._convers_seen(state.channel, "MSG", state.nick, text)
        self._chat_add(self._convers_win(), f"[{state.channel}] {state.nick}> {text}", "tx")
        self._room_feed(state.channel, f"{state.nick}> {text}")
        self._mesh_convers_out(f"[{state.channel}] {state.nick}> {text}")
        self._convers_forward(state.channel,
                              convmod.msg_line(state.channel, state.nick, text),
                              origin=port)
        if self.telnet:
            self.telnet.broadcast(
                f"[{state.channel}] {state.nick}> {text}", state.channel)

    # ==================================================================
    # Telnet-Benutzer
    # ==================================================================
    def telnet_authenticate(self, nick: str, password: str) -> tuple[bool, str, str]:
        try:
            addr = ax25.parse_call(nick.strip())
        except ValueError as exc:
            return False, str(exc), ""
        normalized = str(addr)
        secret = (self.cfg.get("telnet", "password", "") or "").strip()
        if secret:
            # Optionales gemeinsames Passwort ([telnet] password): sinnvoll,
            # sobald Telnet nicht nur auf 127.0.0.1 lauscht.
            if password.strip() != secret:
                return False, "Wrong password.", ""
            return True, "", normalized
        if password.strip().upper() != normalized.upper():
            return False, "Password must equal the callsign.", ""
        return True, "", normalized

    def telnet_welcome(self) -> str:
        return (f"{self.cfg.get('telnet', 'motd', 'gnos-ng Convers-Gateway')} "
                f"| Station {self.cfg.local_call} | Link {self.link.state if self.link else '-'}")

    def _telnet_room(self) -> Optional[convmod.ConversState]:
        return self.convers

    def _room_members(self, channel: str) -> set[str]:
        return self.local_rooms.setdefault(channel, set())

    def _bridge_anchor(self, channel: str):
        """Port-Session, deren Bruecke den Telnet-Raum auf Funk bringt."""
        if not channel:
            return None
        for port in self._convers_endpoints():
            state = getattr(getattr(port, "session", None), "convers", None)
            if state is None:
                continue
            if getattr(port.session, "bridge_channel", None) != channel:
                continue
            link = getattr(port, "link", None)
            if link is not None and link.connected:
                return port
        return None

    def telnet_join(self, client, channel: str, announce: bool = True) -> tuple[bool, str]:
        try:
            channel = convmod.normalize_channel(channel)
        except ValueError as exc:
            return False, str(exc)
        if client.channel == channel:
            self._room_members(channel).add(client.nick)
            anchor = self._bridge_anchor(channel)
            if anchor is not None:
                hf_channel = anchor.session.convers.channel
                self._convers_member_add(hf_channel, client.nick, "telnet")
                anchor.session.convers.members.add(client.nick)
            return True, f"You are in {channel}."
        if client.channel:
            self.telnet_leave(client, quiet=True)
        self._room_members(channel).add(client.nick)
        client.channel = channel
        self._room_feed(channel, f"*** {client.nick} ist da", store=False)
        if announce:
            text = f"[{channel}] *** {client.nick} has joined"
            self._telnet_show(channel, text)
            if self.telnet:
                self.telnet.broadcast(text, channel, exclude=client)
        anchor = self._bridge_anchor(channel)
        if anchor is not None:
            hf_channel = anchor.session.convers.channel
            self._convers_member_add(hf_channel, client.nick, "telnet")
            for port in self._convers_ports_in_channel(hf_channel):
                port.session.convers.members.add(client.nick)
            with self.port_context(anchor):
                self._convers_forward(
                    hf_channel, convmod.join_line(hf_channel, client.nick))
                self._send_convers(convmod.names_line(
                    hf_channel, self._convers_names(hf_channel)))
        if self.log:
            bruecke = " (HF bridge)" if anchor is not None else ""
            self.log.info("Telnet %s enters room %s%s", client.nick, channel, bruecke)
        return True, f"You are in {channel}."

    def telnet_leave(self, client, quiet: bool = False) -> str:
        channel = client.channel
        if not channel:
            return "You are in no room."
        self._room_members(channel).discard(client.nick)
        anchor = self._bridge_anchor(channel)
        if anchor is not None:
            hf_channel = anchor.session.convers.channel
            self._convers_member_remove(hf_channel, client.nick, "telnet")
            for port in self._convers_ports_in_channel(hf_channel):
                port.session.convers.members.discard(client.nick)
            with self.port_context(anchor):
                self._convers_forward(
                    hf_channel,
                    convmod.leave_line(hf_channel, client.nick))
        if not quiet:
            if self.telnet:
                self.telnet.broadcast(
                    f"[{channel}] *** {client.nick} has left", channel)
            self._telnet_show(channel, f"[{channel}] *** {client.nick} has left")
        self._room_feed(channel, f"*** {client.nick} ist gegangen", store=False)
        client.channel = ""
        return f"{channel} left. Join again with /convers."

    def _telnet_ensure_room(self, client) -> bool:
        if not client.channel:
            return False
        self._room_members(client.channel).add(client.nick)
        return True

    def _room_telnet(self, channel: str, anchor, text: str) -> None:
        """Telnet-Zeile in den Raum: der Telnet-Kanal selbst oder der
        Funk-Kanal, auf den er gebrueckt ist (nur einmal)."""
        if channel != self.cfg.room_channel and anchor is not None:
            channel = anchor.session.convers.channel
        self._room_feed(channel, text)

    def telnet_message(self, client, text: str) -> str:
        if not self._telnet_ensure_room(client):
            return "You are in no room. /convers #gnos"
        channel = client.channel
        line = f"[{channel}] {client.nick}> {text}"
        anchor = self._bridge_anchor(channel)
        self._telnet_show(channel, line, chat=True)
        if self.telnet:
            self.telnet.broadcast(line, channel)
        self._room_telnet(channel, anchor, f"{client.nick}> {text}")
        if anchor is not None:
            hf_channel = anchor.session.convers.channel
            self._convers_member_add(hf_channel, client.nick, "telnet")
            self._convers_seen(hf_channel, "MSG", client.nick, text, source="telnet")
            with self.port_context(anchor):
                self._convers_forward(
                    hf_channel,
                    convmod.msg_line(hf_channel, client.nick, text))
                self._mesh_convers_out(f"[{hf_channel}] {client.nick}> {text}")
        return ""

    def telnet_action(self, client, text: str) -> str:
        if not text:
            return "Usage: /me <action>"
        if not self._telnet_ensure_room(client):
            return "You are in no room."
        channel = client.channel
        line = f"[{channel}] * {client.nick} {text}"
        self._telnet_show(channel, line)
        if self.telnet:
            self.telnet.broadcast(line, channel)
        anchor = self._bridge_anchor(channel)
        self._room_telnet(channel, anchor, f"* {client.nick} {text}")
        if anchor is not None:
            hf_channel = anchor.session.convers.channel
            self._convers_member_add(hf_channel, client.nick, "telnet")
            self._convers_seen(hf_channel, "ACTION", client.nick, text, source="telnet")
            with self.port_context(anchor):
                self._convers_forward(
                    hf_channel,
                    convmod.action_line(hf_channel, client.nick, text))
        return ""

    def telnet_topic(self, client, text: str) -> str:
        if not self._telnet_ensure_room(client):
            return "You are in no room."
        channel = client.channel
        topic = text.strip()
        if not topic:
            current = self.local_topics.get(channel, "")
            if not current and self._room_obj is not None and channel == self._room_obj.channel:
                current = self._room_obj.topic
            return f"[{channel}] Topic: {current or '(leer)'}"
        self.local_topics[channel] = topic
        line = f"[{channel}] Topic: {topic}"
        self._room_telnet(channel, self._bridge_anchor(channel),
                          f"*** Thema ({client.nick}): {topic}")
        self._telnet_show(channel, line)
        if self.telnet:
            self.telnet.broadcast(line, channel, exclude=client)
        anchor = self._bridge_anchor(channel)
        if anchor is not None:
            hf_channel = anchor.session.convers.channel
            self._convers_member_add(hf_channel, client.nick, "telnet")
            self._convers_seen(hf_channel, "TOPIC", "", topic, source="telnet")
            with self.port_context(anchor):
                for port in self._convers_ports_in_channel(hf_channel):
                    port.session.convers.topic = topic
                self._convers_forward(
                    hf_channel,
                    convmod.topic_line(hf_channel, topic))
        return line

    def telnet_private(self, client, target: str, text: str) -> str:
        if not target or not text:
            return "Usage: /msg <nick> <text>"
        if not self._telnet_ensure_room(client):
            return "You are in no room."
        channel = client.channel
        if self.telnet and self.telnet.send_to_nick(
                target, f"[{channel}] *private* {client.nick}> {text}"):
            return ""
        if (channel == self.cfg.room_channel
                and self._room_private_in(client.nick, target, text)):
            return ""
        return f"{target} is not logged in locally."

    def telnet_invite(self, client, channel: str = "") -> str:
        if not self.cfg.getbool("convers", "telnet_can_invite", True):
            return "Telnet may not request HF convers."
        if not self.link or not self.link.connected:
            return "No HF connection."
        if self.pending_invite:
            return "A convers request is already running."
        try:
            default_channel = (self.telnet.default_channel if self.telnet
                               else convmod.DEFAULT_CHANNEL)
            channel = convmod.normalize_channel(
                channel or client.channel or default_channel)
        except ValueError as exc:
            return str(exc)
        active = self._convers_channels_in_use()
        if active and channel not in active:
            return "HF is already in convers."
        self._start_invite(channel, origin="telnet",
                           origin_channel=client.channel or channel)
        return ("Request sent to the HF peer. "
                "The local room stays active; if declined, the HF chat "
                "is not changed.")

    def telnet_who(self, client) -> str:
        channel = client.channel or "-"
        members = set(self._room_members(channel)) if channel != "-" else set()
        if self.telnet:
            members.update(self.telnet.who(channel))
        members.update(self._room_nicks(channel))
        if channel == getattr(self, "_mesh_convers_channel", ""):
            members.update(convmod.normalize_nick(c).upper() for c in self.mesh_convers)
        text = f"room {channel}: {', '.join(sorted(members)) or '-'}"
        anchor = self._bridge_anchor(channel)
        if anchor is not None:
            hf_channel = anchor.session.convers.channel
            shown = self._convers_member_display(hf_channel)
            text += f" | HF {hf_channel}: {shown}"
        return text

    def telnet_status(self, client) -> str:
        link = self.link
        invite = ""
        if self.pending_invite:
            invite = f" | convers request {self.pending_invite.channel}"
        bridges = [p.session.bridge_channel for p in self._convers_endpoints()
                   if getattr(getattr(p, "session", None), "bridge_channel", None)]
        bridge = f" | bridge {bridges[0]}" if bridges else ""
        channel = self._convers_active_channel()
        hf = (f" | HF convers {channel}" if channel else " | HF chat")
        return (f"Station {self.cfg.local_call} | Link {link.state if link else '-'} "
                f"| Peer {link.peer_call if link else '-'} | "
                f"Mail {self.store.count_unread()} | Queue {self.store.count_pending()} "
                f"| room {client.channel or '-'}{bridge}{hf}{invite}")

    def telnet_bbs_list(self) -> list[str]:
        inbox = self.store.list_inbox()
        if not inbox:
            return ["BBS: no messages."]
        lines = ["BBS:"]
        for i, msg in enumerate(inbox, 1):
            flag = "N" if msg.is_unread else " "
            lines.append(f"{i:2d} {flag} {msg.from_call:<9} {msg.subject[:40]}")
        lines.append("Read with /read N")
        return lines

    def telnet_bbs_read(self, index: str) -> str:
        try:
            n = int(index)
            inbox = self.store.list_inbox()
            if not 1 <= n <= len(inbox):
                raise IndexError(n)       # 0/negativ lasen sonst von hinten
            msg = inbox[n - 1]
        except (ValueError, IndexError):
            return "Invalid message number."
        self.store.mark_read(msg.id)
        body = [f"From: {msg.from_call}", f"Subject: {msg.subject}", ""]
        body.extend(msg.body.splitlines())
        return "\r\n".join(body)

    # ==================================================================
    # Dateitransfer
    # ==================================================================
    def _send_file_ack(self, tid: str, ok: bool, message: str = "",
                       phase: Optional[str] = None) -> None:
        if self.link and self.link.connected:
            self.link.send_data((ack_line(tid, ok, message, phase) + "\n").encode())

    def on_file_start(self, arg: str) -> None:
        parsed = FileReceiver.parse_start(arg)
        if not parsed:
            self.system("File transfer: invalid FILE header.", "warn")
            return
        tid, size, _sha, name = parsed
        if not self.cfg.getbool("files", "auto_accept", True):
            self._send_file_ack(tid, False, "automatic acceptance disabled")
            self.system(f"File transfer refused: {name} ({size} bytes)", "warn")
            return
        if size > chat_files.MAX_CHAT_FILE_BYTES or not chat_files.is_potential_chat_file(name):
            self._send_file_ack(tid, False, chat_files.REJECT_TEXT, "START")
            self._file_notice(f"File transfer refused: {chat_files.REJECT_TEXT}", "warn")
            return
        repeated = self.file_receiver.progress(tid) is not None
        ok, message = self.file_receiver.start(arg)
        self._send_file_ack(tid, ok, message, "START")
        if ok and repeated:
            # Wiederholter Kopf desselben Transfers: nur erneut bestaetigen.
            if self.log:
                self.log.info("File transfer %s: FILE repeated, confirmed again", tid)
        elif ok:
            if self.log:
                self.log.info("File transfer %s: FILE %s (%d B) accepted (%s)",
                              tid, name, size, message)
            self._file_notice(f"File transfer starting: {name} ({size} bytes)",
                              "info")
        else:
            self._file_notice(f"File transfer refused: {message}", "warn")

    def on_file_binary(self, tid: str, seq: int, chunk: bytes) -> None:
        self._on_file_chunk(tid, lambda: self.file_receiver.data_raw(tid, seq, chunk))

    def on_file_data(self, arg: str) -> None:
        tid = arg.split()[0] if arg.split() else ""
        self._on_file_chunk(tid, lambda: self.file_receiver.data(arg))

    def _on_file_chunk(self, tid: str, store) -> None:
        if self.file_receiver.is_aborted(tid):
            return          # Restpakete eines abgebrochenen Transfers ignorieren
        ok, message = store()
        if not ok:
            self.file_receiver.abort(tid)
            self._send_file_ack(tid, False, message)
            self.clear_file_progress()
            self.system(f"File transfer faulty: {message}", "warn")
            return
        progress = self.file_receiver.progress(tid)
        if progress:
            name, received, size = progress
            pct = int(received * 100 / size) if size else 100
            self.set_file_progress(
                f"Receiving {name} {self._fmt_kb_pair(received, size)}"
                f" ({pct}%)")

    def on_file_end(self, tid: str) -> None:
        self.clear_file_progress()
        tid_clean = tid.strip()
        ok, message = self.file_receiver.finish(tid_clean)
        data = b""
        if ok:
            path = Path(message)
            try:
                data = path.read_bytes()
            except OSError as exc:
                ok, message = False, f"cannot read: {exc}"
            else:
                if not chat_files.is_allowed_chat_file(path.name, data):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    ok, message = False, chat_files.REJECT_TEXT
        self._send_file_ack(tid_clean, ok, message, "END")
        win = self._file_window()
        if ok:
            name = Path(message).name
            try:
                meta = self.web_window_meta(win) if chat_voice.duration(data, name) is not None else {}
                if meta.get("kind") == "radio" and not meta.get("plain") and not meta.get("convers"):
                    voice = chat_voice.store_voice(self, name, data)
                    if voice:
                        win.add_voice(win.full_call or win.target or "?", voice)
            except OSError:
                if self.log:
                    self.log.exception("Could not store voice message")
            if self.log:
                self.log.info("File transfer %s: FEND OK, file %s", tid_clean, message)
            win.set_event(f"\u2193 file received \u00b7 {name}", "ok", message)
            if "mailbox" in (self.peer_caps or ()):
                # Dialog mit der Mailbox: den Speicherort sichtbar nennen
                win.add(f"*** {name} received - saved to {message}", "ok")
            self._log_monitor("SYS", None, error=f"File received: {message}")
            self.notify(f"File received: {name}")
        else:
            if self.log:
                self.log.warning("File transfer %s: FEND ERROR: %s",
                                 tid_clean, message)
            win.set_event(f"File transfer failed \u00b7 {message}", "err", message)
            self._log_monitor("SYS", None, error=f"File transfer failed: {message}")

    def on_file_ack(self, arg: str) -> None:
        parsed = parse_ack_phase(arg)
        if not parsed:
            return
        tid, ok, message, phase = parsed
        with self.file_lock:
            acks = self.file_acks.get(tid)
        if acks is not None:
            try:
                acks.put_nowait((ok, message, phase))
            except Exception:
                pass
            return
        # Empfaengerseite: ein ERR beendet den laufenden Empfang sofort.
        if not ok and self.file_receiver.progress(tid):
            self.file_receiver.abort(tid)
            self.clear_file_progress()
            win = self._file_window()
            win.set_event(f"File transfer aborted \u00b7 {message}", "warn")
            self._log_monitor("SYS", None,
                              error=f"File transfer aborted: {message}")

    @staticmethod
    def _resolve_send_path(raw: str) -> Optional[Path]:
        """Datei relativ zum Arbeitsverzeichnis oder zum Home aufloesen."""
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return candidate
        if not candidate.is_absolute():
            alt = Path.home() / candidate
            if alt.is_file():
                return alt
        return None

    def cmd_queue(self) -> None:
        """Offene ausgehende Nachrichten anzeigen."""
        msgs = [m for m in self.store.list_outbox(limit=500)
                if m.state in ("queued", "deferred")]
        self.win.ensure_sep()
        if not msgs:
            self.win.add("=== Send queue: empty ===", "info")
            return
        self.win.add(f"=== Send queue: {len(msgs)} message(s) ===", "info")
        now = time.time()
        for m in msgs:
            if m.next_attempt and m.next_attempt > now:
                when = f"in {int(m.next_attempt - now)} s"
            else:
                when = "now"
            err = f" | {m.last_error}" if m.last_error else ""
            created_str = time.strftime("%d.%m.%y %H:%M", time.localtime(m.created))
            age_str = human_age(now - m.created)
            id_to = f"#{m.id} to {m.to_call}"
            subj = m.subject[:20] if len(m.subject) > 20 else m.subject
            date_age = f"{created_str} ({age_str})"
            self.win.add(f"{id_to:<17} | {subj:<20} | {date_age:<22} | "
                         f"{m.state:<8} | attempts {m.attempts:<2} | next {when}{err}", "info")

    # Zwischenablage der Oberflaeche (Textual setzt sie; curses: Terminal).
    clipboard_hook = None

    def cmd_copy(self, args: list[str]) -> None:
        """``copy [n]``: die letzten n Zeilen (Standard: alle) des aktuellen
        Fensters in die Zwischenablage (seit 0.22.3, Windows-Konsole kann
        aus der Oberflaeche heraus nicht markieren/kopieren)."""
        lines = [t for t, tag in self.win.snapshot_lines() if tag != "sep" or t]
        if args and args[0].isdigit():
            lines = lines[-int(args[0]):]
        text = "\n".join(lines).strip("\n")
        if self.clipboard_hook is None:
            self.system("copy: only in the Textual screen; in curses select with the "
                        "terminal's mouse.", "warn")
            return
        try:
            self.clipboard_hook(text)
        except Exception as exc:
            self.system(f"copy failed: {exc}", "warn")
            return
        self.system(f"copy: {len(lines)} line(s) copied to the clipboard.", "info")

    def _block_mail(self, msg: Message, announce: bool = True) -> bool:
        """Eine wartende Mail sperren (del / queue d).  False, wenn sie gerade
        uebertragen wird."""
        busy = msg.id in self._gm_busy() or (
            self._fwd_tx is not None and self._fwd_tx.get("mail") == msg.id)
        if busy:
            self.system(f"del: Mail #{msg.id} is being transferred to a gnos station "
                        f"right now - try again afterwards.", "warn")
            return False
        self.store.mark_undeliverable(msg.id, "blocked by the operator (del)")
        self._mesh_read_pos.pop(msg.id, None)
        self._kick_mail.discard(msg.id)
        text = (f"Mail #{msg.id} from {msg.from_call} to {msg.to_call} blocked (del): "
                f"will not be delivered.")
        self.log.info("%s subject: %s", text, msg.subject)
        if announce:
            self.system(text, "warn")
            if self.win is not self.mail_window():
                self.mail_status(text, "warn")
        return True

    def cmd_queue_delete(self, args: list[str]) -> None:
        """``queue d <nr> [...]`` blockt einzelne wartende Mails (wie ``del``);
        ``queue d all|*`` blockt alle, aber nur mit Rueckfrage: erst
        ``queue d all`` (zeigt die Anzahl), dann ``queue d all yes``."""
        words = [a.lower() for a in args]
        if not words:
            self.system("Usage: queue d <nr> [<nr> ...] | queue d all (asks first)", "warn")
            return
        if words[0] in ("*", "all"):
            msgs = [m for m in self.store.list_outbox(limit=500)
                    if m.state in ("queued", "deferred")]
            if not msgs:
                self.system("queue: send queue is empty.", "info")
                return
            if len(words) < 2 or words[1] not in ("yes", "ja", "y", "j"):
                self.system(f"queue: really block ALL {len(msgs)} waiting mail(s)? They "
                            f"will not be delivered. Confirm with: queue d all yes",
                            "warn")
                return
            done = sum(1 for m in msgs if self._block_mail(m, announce=False))
            text = f"queue: {done} of {len(msgs)} waiting mail(s) blocked (queue d all)."
            self.log.info(text)
            self.system(text, "warn")
            if self.win is not self.mail_window():
                self.mail_status(text, "warn")
            self._refresh_review(force=True)
            return
        self.cmd_del([w for w in words if w not in ("yes", "ja", "y", "j")])

    def cmd_del(self, args: list[str]) -> None:
        """``del <nr>``: wartende Mail sperren (Aufsicht des Betreibers).  Sie
        wird nicht zugestellt, der Absender bekommt keine Rueckmeldung; die
        Mail bleibt als "verworfen" in der Datenbank (Fenster Pruefung)."""
        if not args:
            self.system("Usage: del <nr> (block a waiting mail, numbers see queue "
                        "or the review window)", "warn")
            return
        for arg in args:
            nr = arg.lstrip("#")
            msg = self.store.get(int(nr)) if nr.isdigit() else None
            if msg is None or msg.direction != "out" or msg.state not in ("queued", "deferred"):
                self.system(f"del: #{nr} is not a waiting mail (see queue).", "warn")
                continue
            self._block_mail(msg)
        self._refresh_review(force=True)

    # -- Fenster "Pruefung" ([ui] mail_review) -------------------------------
    REVIEW_COUNT = 20
    REVIEW_BODY_LINES = 8

    def review_window(self) -> Optional[Window]:
        return next((w for w in self.windows if w.transport == "review"), None)

    def _refresh_review(self, force: bool = False) -> None:
        """Letzte REVIEW_COUNT Mails neu darstellen, wenn sich etwas geaendert
        hat (neue Mail, Zustand, Hinweis, gelesen)."""
        win = self.review_window()
        if win is None:
            return
        msgs = self.store.list_recent(self.REVIEW_COUNT)
        sig = tuple((m.id, m.state, m.mesh_notices, m.read_at, m.last_attempt)
                    for m in msgs)
        if not force and sig == self._review_sig:
            return
        self._review_sig = sig
        win.set_page(self._review_rows(msgs))

    @staticmethod
    def _review_time(ts: float) -> str:
        return time.strftime("%d.%m.%y %H:%M", time.localtime(ts)) if ts else "-"

    def _review_status(self, m: Message) -> str:
        if m.direction == "in":
            st = "inbox, read" if m.state == "read" else "inbox, unread"
        elif m.state in ("queued", "deferred"):
            st = "waiting"
            if m.mesh_notices:
                st += f", {m.mesh_notices} notice(s)"

            if m.attempts:
                st += f", {m.attempts} attempt(s)"
        elif m.state == "sent":
            st = f"delivered {self._review_time(m.last_attempt)}"
            rec = self.rmesh_receipt_state(m)
            if rec == "delivered":
                st = f"\u2713 delivered, receipt from recipient {self._review_time(m.last_attempt)}"
            elif rec == "handed":
                st = f"handed over {self._review_time(m.last_attempt)}, receipt pending"
            elif rec == "resend":
                st = f"handed over {self._review_time(m.last_attempt)}, sending again"
            elif rec == "unconfirmed":
                st = f"handed over {self._review_time(m.last_attempt)}, no receipt"
        elif m.state == "failed":
            st = "discarded" + (f": {m.last_error}" if m.last_error else "")
        else:
            st = m.state
        if m.via:
            st += f", via {m.via}"
        return st

    def _review_rows(self, msgs: list[Message]) -> list[tuple[str, str]]:
        """Kompakt: je Mail eine Kopfzeile (Nr, Zeit, Absender -> Empfaenger,
        Status, Betreff), darunter der Text; aelteste oben, neueste unten
        (sofort sichtbar, aeltere mit PgUp)."""
        n = len(msgs)
        rows: list[tuple[str, str]] = [
            (f"=== Review: last {n} Mail{'' if n == 1 else 's'}, newest at the bottom, "
             f"PgUp/PgDn scroll - as of {time.strftime('%d.%m.%y %H:%M:%S')} ===", "info"),
        ]
        if not msgs:
            rows.append(("(no mails yet)", "info"))
            return rows
        for m in reversed(msgs):
            tag = "warn" if m.state == "failed" else "mail"
            rows.append((f"#{m.id} {self._review_time(m.created)} {m.from_call} -> "
                         f"{m.to_call} [{self._review_status(m)}] {m.subject or '-'}", tag))
            body = [line.rstrip() for line in (m.body or "").splitlines() if line.strip()]
            for line in body[:self.REVIEW_BODY_LINES]:
                rows.append((f"   {line}", "sys"))
            if len(body) > self.REVIEW_BODY_LINES:
                rows.append((f"   ... (+{len(body) - self.REVIEW_BODY_LINES} lines, "
                             f"full text: queue/bbs)", "info"))
        return rows

    def mheard_window(self) -> Optional[Window]:
        return next((w for w in self.windows if w.transport == "mheard"), None)

    def _mheard_rows(self) -> list[tuple[str, str]]:
        entries = self.mheard.snapshot()
        now = time.time()
        stamp = time.strftime("%d.%m.%y %H:%M:%S", time.localtime(now))
        rows: list[tuple[str, str]] = [
            (f"=== MHeard: {len(entries)} station(s) | auto-refresh 60s | as of {stamp} ===", "info"),
        ]
        if not entries:
            rows.append(("(no stations heard yet)", "info"))
            return rows
        rows.append((f"{'Call':<12} {'Port':<8} {'Last':<8} "
                     f"{'Age':>7} {'Frames':>7}  {'Type':<6} {'gnos':<8}", "info"))
        for e in entries:
            ts = e.heard_at(e.port)
            age = max(0.0, now - ts)
            last = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "-"
            call_str = "".join(ch if 32 <= ord(ch) <= 126 else "?"
                               for ch in e.station)[:12]
            port_str = (e.port or "-")[:8]
            type_str = (e.last_type or "-")[:6]
            ver_str = f"v{e.version}" if e.version else ""
            rows.append((
                f"{call_str:<12} {port_str:<8} {last:<8} "
                f"{human_age(age):>7} {e.count:>7}  {type_str:<6} {ver_str:<8}",
                "info",
            ))
        return rows

    def _refresh_mheard(self) -> None:
        """MHeard-Anzeigefenster mit aktueller Stationsliste fuellen."""
        win = self.mheard_window()
        if win is None:
            return
        self._last_mheard_refresh = time.time()
        win.set_page(self._mheard_rows())

    def scroll_review(self, pages: int, height: int, total: int) -> None:
        """PgUp/PgDn in Review- oder MHeard-Fenster: ``pages`` > 0 nach oben."""
        win = self.win if self.win.transport in ("review", "mheard") else self.review_window()
        if win is None:
            return
        step = max(1, height - 2)
        with win._lock:
            win.scroll = max(0, min(max(0, total - height), win.scroll + pages * step))
            win.seq += 1

    def cmd_kick(self, args: list[str]) -> None:
        """``kick <nr> [...]`` bzw. ``kick alle``: wartende Mails sofort neu
        nach der normalen Wegwahl pruefen (HF, Abholhinweis per MeshCom,
        Mailforwarder, Weiterleitung) statt auf den naechsten Termin zu
        warten.  Ein gezielter Kick erzwingt auch einen Abholhinweis vor Ablauf von
        pickup_notice_interval (sofern die Station online ist); "kick all" nicht."""
        if not args:
            self.system("Usage: kick <nr> [<nr> ...] or kick all (numbers see queue)",
                        "warn")
            return
        # Handbefehl hebt alle Funksperren auf.
        self.store.radio_reset()
        pending = {m.id: m for m in self.store.list_outbox(limit=500)
                   if m.state in ("queued", "deferred")}
        kick_all = args[0].lower() in ("alle", "all", "*")
        if kick_all:
            ids = sorted(pending)
            if not ids:
                self.system("kick: send queue is empty.", "info")
                return
        else:
            ids = []
            for a in args:
                try:
                    ids.append(int(a.lstrip("#")))
                except ValueError:
                    self.system(f"kick: '{a}' is not a mail number.", "warn")
                    return
        busy = self._gm_busy()
        tx = self._fwd_tx["mail"] if self._fwd_tx else None
        kicked = []
        for mid in ids:
            msg = pending.get(mid) or self.store.get(mid)
            if msg is None or msg.direction != "out":
                self.system(f"kick: no outgoing mail #{mid}.", "warn")
                continue
            if msg.state not in ("queued", "deferred"):
                self.system(f"kick: Mail #{mid} is not waiting (state {msg.state}).", "warn")
                continue
            if mid in busy or mid == tx:
                self.system(f"kick: Mail #{mid} is being transferred via MeshCom right now.", "info")
                continue
            if not self.store.kick(mid):
                continue
            target = msg.to_call.upper()
            # "kick all" erzwingt keine MeshCom-Hinweise (0.47.21): Faelligkeit, Sperre und
            # Abstand der Hinweise bleiben; nur ein gezielter Kick darf einen Hinweis erzwingen.
            if not kick_all:
                self._kick_mail.add(mid)
                self._notice_hold.pop(target, None)
            kicked.append(msg)
        if not kicked:
            return
        self._kick_now = True
        for msg in kicked:
            self.system(f"kick #{msg.id} to {msg.to_call}: {self._route_hint(msg)} - "
                        f"checked right now (result in Mail Monitor or the monitor).", "info")

    def _route_hint(self, msg: Message) -> str:
        """Kurz, welchen Weg die Wegwahl fuer ``msg`` gerade nehmen wuerde."""
        target = msg.to_call.upper()
        max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
        multi = len(self._usable_ports()) > 1
        if self._forced_relay(msg):
            fwd = self._forwarder()
            hf_fwd = self._relay_hf_call(fwd, forwarder=True)
            ports = self._radio_candidates(hf_fwd, max_age)
            if ports:
                where = f" on {ports[0].name}" if multi else ""
                return f"via the mailforwarder {fwd} (HF{where})"
            route = self._forwarder_route()
            return (f"via the mailforwarder {fwd} "
                    f"({'MeshCom' if route == 'mesh' else 'HF' if route == 'hf' else 'not heard'})")
        # nach einem kick: gerufen wird, wer im MHeard-Zeitraum zu hoeren war
        ports = self._radio_order(target)
        if not self.cfg.getbool("smtp", "require_mheard", True) or ports:
            if ports and multi:
                return f"heard on {ports[0].name}, delivery via radio"
            return "heard on HF, delivery via HF"
        hit = self._mesh_last_heard(target)
        if hit is not None:
            how = ("pickup notice" if self.cfg.getbool("meshcom", "mail_pickup", True)
                   else "Mail")
            return f"in the mesh as {hit[0]} ({hit[2] or 'stream'}), {how} via MeshCom"
        relay = self._mail_relay_for(msg)
        if relay:
            return f"heard neither on HF nor MeshCom, forwarding via {relay}"
        return "heard neither on HF nor in the mesh, no route - keeps waiting"

    def cmd_send(self, argstr: str) -> None:
        if not self.link or not self.link.connected or self.mode != "chat":
            self.system("File transfer only in to active chat connection.", "warn")
            return
        _rport, _rslot = self._relay_slot_current()
        if _rslot is not None and getattr(_rslot, "purpose", "") == "relay":
            self.system("Files and voice messages only work in a direct 1:1 connection on the same medium (HAMNET or VHF); relay transfers text only.", "warn")
            return
        with self.file_lock:
            if self.file_sender is not None:
                self.system("A file transfer is already running.", "warn")
                return
        path = argstr.strip().strip('"').strip("'")
        if not path:
            self.system("Usage: send <file> (also /path/or/~/file)", "warn")
            return
        resolved = self._resolve_send_path(path)
        if resolved is None:
            self.system(f"File not found: {path} "
                        f"(searched in {Path.cwd()} and {Path.home()})", "warn")
            return
        try:
            data = resolved.read_bytes()
        except OSError as exc:
            self.system(f"File cannot be read: {exc}", "warn")
            return
        reason = chat_files.reject_reason(resolved.name, data)
        if reason is not None:
            self.system(f"File not sent: {reason}.", "warn")
            return
        ev = self._peer_hello_event()
        wait = self.cfg.getint("files", "hello_wait", 30)
        if wait > 0:
            wait = self._hf_connect_timeout(wait)
        if ev.is_set() or wait <= 0:
            self._start_send(resolved)
            return
        if getattr(self, "_send_waiting", False):
            self.system("File transfer is already waiting for the peer.", "warn")
            return
        # Faehigkeiten der Gegenstelle (Kompression, Binaerbloecke) kommen
        # mit ihrem HELLO; ueber HF kann das einige Sekunden dauern.
        self._send_waiting = True
        self.system(f"Waiting up to {wait} s for the peer's id ...", "info")
        port = self._ctx_port()
        slot = self._ctx_slot(port)
        expected_peer = (self.link.peer_call or "").upper() if self.link else ""

        def waiter() -> None:
            with self.port_context(port, slot):
                try:
                    ev.wait(wait)
                    cur_peer = (self.link.peer_call or "").upper() if self.link else ""
                    if (self.link and self.link.connected
                            and self.mode == "chat"
                            and (not expected_peer or cur_peer == expected_peer)):
                        self._start_send(resolved)
                finally:
                    self._send_waiting = False

        threading.Thread(target=waiter, name="file-send-wait", daemon=True).start()

    def _start_send(self, resolved: Path) -> None:
        with self.file_lock:
            if self.file_sender is not None:
                self.system("A file transfer is already running.", "warn")
                return
        sender = FileSender(
            resolved,
            max_size=min(self.cfg.getint("files", "max_size", 1048576),
                         chat_files.MAX_CHAT_FILE_BYTES),
            chunk_size=self.cfg.getint("files", "chunk_size", 200),
            compress=self._file_compress_enabled(),
        )
        # Protokollfrage, nicht Modemfrage: FBIN geht auf jedem Port, auf dem
        # die Gegenstelle es im HELLO meldet (caps "binary").
        sender.binary = (self._has_cap("binary")
                         and "fbin" in getattr(self, "peer_caps", set()))
        try:
            sender.prepare()
        except Exception as exc:
            self.system(f"File cannot be sent: {exc}", "warn")
            return
        acks: "queue.Queue" = queue.Queue()
        self.file_cancel.clear()
        with self.file_lock:
            self.file_sender = sender
            self.file_acks[sender.transfer_id] = acks
        if not self.link.send_data((sender.start_line() + "\n").encode()):
            self.system("Starting the file transfer failed.", "warn")
            with self.file_lock:
                if self.file_sender is sender:
                    self.file_sender = None
                self.file_acks.pop(sender.transfer_id, None)
            return
        if sender.compressed:
            pct = (round((sender.wire_size - sender.size) * 100 / sender.size)
                   if sender.size else 0)
            info = (f"{sender.size} bytes, compressed {sender.wire_size} Byte "
                    f"({pct:+d}%), {sender.total_chunks} blocks")
        else:
            info = f"{sender.size} bytes, {sender.total_chunks} blocks"
        info += ", binary" if sender.binary else ", Base64"
        self.system(f"Sending {sender.filename} from {sender.path} ({info}) ...", "info")
        port = self._ctx_port()
        slot = self._ctx_slot(port)
        t = threading.Thread(target=self._run_in_slot,
                             args=(port, slot, self._send_file_worker, sender, acks),
                             name="file-send", daemon=True)
        t.start()

    def _file_compress_enabled(self) -> bool:
        # Fest an (0.17.2): jede Datei geht zlib-komprimiert raus; aeltere
        # Gegenstellen ohne zlib werden bewusst nicht mehr beruecksichtigt.
        return True

    def _link_buffer(self) -> int:
        return int(getattr(self.link, "buffer_bytes", 0) or 0)

    def _wait_for_buffer(self, threshold: int, timeout: float, what: str) -> tuple[bool, str]:
        """Wartet, bis der Mercury-Puffer <= threshold ist.

        Solange der Puffer nachweislich sinkt, wird die Frist verlaengert; es
        gibt also keinen Abbruch, nur weil eine grosse Datei langsam fliesst.
        """
        deadline = time.time() + timeout
        last = None
        while True:
            if self.file_cancel.is_set():
                return False, "aborted"
            if not self.link or not self.link.connected:
                return False, "connection closed"
            buf = self._link_buffer()
            if buf <= threshold:
                return True, ""
            now = time.time()
            if last is None or buf < last:
                last = buf
                deadline = now + timeout
            if now > deadline:
                return False, f"{what}: buffer stalled ({buf} bytes)"
            time.sleep(0.1)

    def _wait_ack(self, acks: "queue.Queue",
                  timeout: float) -> Optional[tuple[bool, str, Optional[str]]]:
        """Wartet auf ein FACK; verlaengert, solange der Puffer sinkt.

        Liefert (ok, meldung, phase) oder None bei Time-out.
        """
        deadline = time.time() + timeout
        last = None
        while True:
            try:
                return self._ack_item(acks.get(timeout=0.5))
            except queue.Empty:
                pass
            if self.file_cancel.is_set():
                return False, "aborted", None
            if not self.link or not self.link.connected:
                return False, "connection closed", None
            buf = self._link_buffer()
            now = time.time()
            if last is None or buf < last:
                last = buf
                deadline = now + timeout
            if now > deadline:
                return None

    @staticmethod
    def _ack_item(item: tuple) -> tuple[bool, str, Optional[str]]:
        """Queue-Eintrag (ok, meldung[, phase]) vereinheitlichen."""
        if len(item) >= 3:
            return item[0], item[1], item[2]
        return item[0], item[1], None

    def _is_stale_start_ack(self, ok: bool, phase: Optional[str],
                            message: str, stale: list[int], tid: str) -> bool:
        """True, wenn ein OK nach der Annahme nur einen wiederholten Kopf
        bestaetigt und deshalb verworfen werden muss.

        Neue Gegenstellen markieren die Phase (START/END).  Alte senden keine
        Phase; dann werden so viele OKs verworfen, wie Koepfe zusaetzlich
        gesendet wurden (``stale[0]``).
        """
        if not ok:
            return False
        if phase == "START":
            discard = True
        elif phase is None and stale[0] > 0:
            # Alte Gegenstellen senden keine Phase.  Ein END-OK traegt einen
            # Dateipfad als Meldung, ein START-OK nur "name (n Byte)".
            if "/" in message or "\\" in message:
                discard = False
            else:
                stale[0] -= 1
                discard = True
        else:
            discard = False
        if discard and self.log:
            self.log.info("File transfer %s: duplicate acceptance dropped", tid)
        return discard

    def _send_file_worker(self, sender: FileSender, acks: "queue.Queue") -> None:
        error = ""
        sent = 0
        started = time.time()
        tid = sender.transfer_id
        start_timeout = self._hf_data_timeout(self.cfg.getint("files", "start_timeout", 120))
        end_timeout = self._hf_data_timeout(self.cfg.getint("files", "timeout", 900))
        threshold = self.cfg.getint("files", "buffer_threshold", 800)
        last_log_pct = -1
        # Anzahl der zusaetzlich gesendeten FILE-Koepfe, deren OK nach der
        # Annahme noch eintreffen kann (Rueckfall fuer Gegenstellen ohne Phase).
        stale = [0]
        try:
            # 1) Annahme.  Den ersten Kopf hat cmd_send bereits gesendet;
            #    hier wird hoechstens einmal wiederholt.
            accepted = False
            for attempt in (0, 1):
                if attempt == 1:
                    if self.log:
                        self.log.warning("File transfer %s: asking for acceptance again", tid)
                    if not self.link.send_data((sender.start_line() + "\n").encode()):
                        error = "sending the file header failed"
                        break
                    stale[0] += 1
                ok, message = self._wait_for_buffer(0, start_timeout, "Dateikopf")
                if not ok:
                    error = message
                    break
                ack = self._wait_ack(acks, start_timeout)
                while ack is not None and ack[0] and ack[2] == "END":
                    ack = self._wait_ack(acks, start_timeout)   # gehoert nicht hierher
                if ack is None:
                    if attempt == 1:
                        error = "timeout waiting for the file to be accepted"
                    continue
                accepted, message, _phase = ack
                if not accepted:
                    error = message or "peer refused the file"
                break
            if not error and not accepted:
                error = "acceptance of the file failed"
            if not error:
                if self.log:
                    self.log.info("File transfer %s: FILE %s (%d B) accepted after %.1f s",
                                  tid, sender.filename, sender.size,
                                  time.time() - started)
                for _seq, frame in sender.iter_frames():
                    if self.file_cancel.is_set():
                        error = "aborted"
                        break
                    # AX.25/KISS kennt keinen Mercury-Puffer: dort begrenzt
                    # die Zahl offener I-Frames.
                    while (self.link and self.link.connected
                           and not self.file_cancel.is_set() and self.running
                           and self.link.pending_frames() > 12):
                        time.sleep(0.05)
                    ok, message = self._wait_for_buffer(threshold, end_timeout, "file")
                    if not ok:
                        error = message
                        break
                    # Meldungen der Gegenseite waehrend der Uebertragung:
                    # ERR bricht ab, verspaetete Annahmen werden verworfen.
                    while not error:
                        try:
                            early_ok, early_msg, early_phase = self._ack_item(
                                acks.get_nowait())
                        except queue.Empty:
                            break
                        if not early_ok:
                            error = early_msg or "peer reports to error"
                        else:
                            self._is_stale_start_ack(True, early_phase, early_msg, stale, tid)
                    if error:
                        break
                    if not self.link.send_data(frame):
                        error = "sending failed"
                        break
                    sent = min(sender.wire_size, sent + sender.chunk_size)
                    pct = int(sent * 100 / sender.wire_size) if sender.wire_size else 100
                    self.set_file_progress(
                        f"Sending {sender.filename}"
                        f" {self._fmt_kb_pair(sent, sender.wire_size)}"
                        f" ({pct}%)")
                    if pct // 10 > last_log_pct:
                        last_log_pct = pct // 10
                        if self.log:
                            self.log.info("File transfer %s: %d%% (%d/%d B)",
                                          tid, pct, sent, sender.wire_size)
                if not error:
                    if not self.link or not self.link.connected:
                        error = "connection closed"
                    elif not self.link.send_data((sender.end_line() + "\n").encode()):
                        error = "sending the final message (FEND) failed"
                    else:
                        if self.log:
                            self.log.info("File transfer %s: FEND sent", tid)
                        ok, message = self._wait_for_buffer(0, end_timeout, "FEND")
                        if not ok:
                            error = message
                        else:
                            # 2) Abschluss: nur ein END-OK (oder bei alten
                            #    Gegenstellen ein nicht verworfenes OK) zaehlt.
                            while True:
                                ack = self._wait_ack(acks, end_timeout)
                                if ack is None:
                                    error = "timeout waiting for the final confirmation"
                                    break
                                done, message, phase = ack
                                if self._is_stale_start_ack(done, phase, message,
                                                            stale, tid):
                                    continue
                                if not done:
                                    error = message or "peer reports to error"
                                break
        except Exception as exc:
            error = str(exc)
        finally:
            self.clear_file_progress()
            with self.file_lock:
                if self.file_sender is sender:
                    self.file_sender = None
                self.file_acks.pop(sender.transfer_id, None)
        win = self._file_window()
        duration = time.time() - started
        if error:
            if self.link and self.link.connected:
                try:
                    self._send_file_ack(sender.transfer_id, False, error)
                except Exception:
                    pass
            if self.log:
                self.log.warning("File transfer %s (%d B) ERROR after %.1f s: %s",
                                 sender.transfer_id, sender.size, duration, error)
            win.set_event(f"File transfer failed \u00b7 {error}", "err", error)
            self._log_monitor("SYS", None,
                              error=f"File transfer {sender.filename} failed: {error}")
        else:
            try:
                meta = (self.web_window_meta(win)
                        if chat_voice.duration(sender.data, sender.filename) is not None else {})
                if meta.get("kind") == "radio" and not meta.get("plain") and not meta.get("convers"):
                    voice = chat_voice.store_voice(self, sender.filename, sender.data)
                    if voice:
                        win.add_voice("Me", voice, own=True)
            except OSError:
                if self.log:
                    self.log.exception("Could not store voice message")
            if self.log:
                self.log.info("File transfer %s (%d B) OK after %.1f s",
                              sender.transfer_id, sender.size, duration)
            win.set_event(f"\u2191 file sent \u00b7 {sender.filename}", "ok",
                          str(sender.path))
            self._log_monitor("SYS", None,
                              error=f"File sent: {sender.filename} ({sender.size} bytes)")
            self.notify(f"File sent: {sender.filename}")

    def _file_notice(self, text: str, tag: str = "info") -> None:
        """Dateimeldung im Fenster der Verbindung (nicht im aktiven Fenster).

        Mit mehreren Verbindungen je Port landete "File transfer starting"
        sonst im gerade aktiven Fenster einer anderen Station (live 26.11.).
        """
        if self._quiet_start and tag not in ("warn", "err"):
            self.system(text, tag)
            return
        win = self._file_window()
        if win is None or win.readonly:
            self.system(text, tag)
            return
        win.ensure_sep()
        win.add(f"*** {text}", tag)

    def _file_window(self) -> Window:
        """Chatfenster der aktuellen Gegenstelle (sonst aktives Fenster)."""
        peer = self.link.peer_call if self.link else None
        win = self.find_window(peer) if peer else None
        return win or self.win

    # ==================================================================
    # Kommandoeingabe
    # ==================================================================
    def prompt(self) -> str:
        if self.web_pw_active():
            return self.web_pw_prompt()
        if self.bbs_pw_active():
            return self.bbs_pw_prompt()
        if self._is_local_mailbox_window():
            return "Mailbox> "
        if self._box_window_active() and self.mode not in ("compose", "bbs"):
            return f"{self.win.display_title}> "
        if self.win.transport == "mheard":
            return "MHeard> "
        if self.win.readonly:
            return "Broadcast> "
        if self.win.transport in ("mail", "review") and self.mode == "command":
            return "Mail> "
        if self.mode == "compose" and self.compose:
            if self.compose.return_mode == "bbs":
                return {
                    "to": "Empfaenger> ",
                    "subject": "Betreff> ",
                    "body": "Text> ",
                }.get(self.compose.stage, "> ")
            return {
                "to": "To> ",
                "subject": "Subject> ",
                "body": "Text> ",
            }.get(self.compose.stage, "> ")
        if self.mode == "bbs":
            return "BBS> "
        if self.win.transport == "mesh":
            # Text im Mesh-Fenster geht immer an den Mesh-Partner.
            return f"{self.win.display_title}> "
        if self.win.transport == "mesh_stream":
            if self._pending_mesh_send is not None:
                return "Senden (1=ja, 2=abbruch)> "
            target = self._mesh_stream_target
            if not self._mesh_stream_enabled:
                return "Mesh Live (off)> "
            return "Mesh Live> " if target == "*" else f"Mesh Live ({target})> "
        if self.win.transport == "mesh_dm":
            return f"Mesh DM -> {self._mesh_dm_target}> " if self._mesh_dm_target else "Mesh DM> "
        if self.mode == "convers" and self.convers:
            return f"{self.convers.channel}> "
        return f"{self.win.display_title}> "

    def _quit_protected_by_chat(self) -> bool:
        """True, wenn ``/quit`` oder ``/exit`` einen offenen Chat schuetzen muss.

        Ein laufender Convers wird in :meth:`submit` zuerst von
        :meth:`leave_convers` verlassen; ohne Convers darf ``/quit`` keine
        bestehende HF-Verbindung und keinen offenen Mesh-Chat schliessen.
        Dafuer gibt es ``:quit``.
        """
        if self.convers:
            return True
        if self.link and self.link.connected:
            return True
        return self._mesh_chat_active()

    def submit(self, line: str) -> None:
        """Bedieneingabe im Kontext des Ports und Slots des aktiven Fensters."""
        with self._input_lock:
            self._submit_locked(line)

    def _submit_locked(self, line: str) -> None:
        port = self.window_port(self.win)
        slot = self._window_slot(self.win)
        prev = getattr(self._local, "in_submit", False)
        self._local.in_submit = True
        self._quiet_until = 0.0     # Antworten auf Eingaben immer zeigen
        try:
            with self.port_context(port, slot):
                self._submit(line)
        finally:
            self._local.in_submit = prev

    # Smileys, die wie ein Befehl mit Buchstaben aussehen (gross geschrieben;
    # ":d" bleibt Trennen).
    _LETTER_SMILEYS = frozenset((":D", ":DD", ":DDD", ":P", ":PP", ":O", ":OO",
                                 ":S", ":X"))

    def _typing_text(self) -> bool:
        """Geht die Eingabe gerade als Text an jemanden (Chat, Convers, Mesh,
        Mailbox/Raum, Mailtext)?"""
        if self.mode == "compose" or self._box_window_active() or self._mesh_chat_active():
            return True
        return bool(self.mode in ("chat", "convers") and self.link
                    and self.link.connected and self._link_in_active_window())

    def _is_smiley(self, text: str) -> bool:
        """``:-)`` ist Text, kein Befehl: ein Befehl beginnt nach ``:`` mit
        einem Buchstaben (oder ``?``)."""
        rest = text[1:].lstrip()
        if not rest:
            return False
        if not (rest[0].isalpha() or rest[0] == "?"):
            return True
        return text.split()[0] in self._LETTER_SMILEYS and self._typing_text()

    def _submit(self, line: str) -> None:
        if self.web_pw_active():
            self.web_pw_input(line)
            return
        if self.bbs_pw_active():
            self.bbs_pw_input(line)
            return
        # ":" erzwingt einen gnos-Systembefehl in jedem Modus.
        # "::" schickt stattdessen Text, der mit ":" beginnt; Smileys wie
        # ":-)" sind von selbst Text.
        text = line.lstrip()
        if text.startswith("::"):
            line = text[1:]
        elif text.startswith(":") and not self._is_smiley(text):
            self._global_command(text[1:].strip(), hard=True)
            return
        if self.mode == "compose":
            self.compose_input(line)
            return
        if self.mode == "bbs":
            self.bbs_input(line)
            return
        # Das Box-Fenster hat keine eigene Verbindung; ``mode`` zeigt dort die
        # eines parallelen Chats (live 28.11.: "c" rief "DL4QB" an).
        if self._is_local_mailbox_window():
            self.local_box_input(line)
            return
        if self._box_window_active():
            self.box_input(line)
            return
        if self._mailbox_peer_input(line):
            return
        # "/leave", "/quit", "/exit" verlassen einen laufenden Convers aus
        # jedem Fenster und jedem Modus (ausser compose/bbs, oben).  Ohne
        # Convers schuetzen /quit und /exit einen offenen Chat; gnos beendet
        # nur ":quit"/":exit" oder "quit"/"exit" im Kommandomodus.
        cmdline = line.lstrip()
        if cmdline.startswith("/"):
            word = cmdline[1:].strip().split(" ", 1)[0].lower()
            if word in ("leave", "quit", "exit") and self.convers:
                self.leave_convers()
                return
            if word in ("quit", "exit") and self._quit_protected_by_chat():
                self.system(f"/{word} does not end gnos while a chat is open - "
                            f"use :{word}", "warn")
                return
        if (self.mode == "convers" and self.win.transport != "mesh"
                and self._link_in_active_window()):
            # Im Mesh-Fenster geht Text auch waehrend eines Convers an den
            # Mesh-Partner (command_input leitet ihn dorthin).  In einem
            # anderen HF-Fenster gilt normaler Text wie im Kommandomodus.
            self.convers_input(line)
            return
        self.command_input(line)

    def _global_command(self, cmdline: str, hard: bool = False) -> None:
        if not cmdline:
            return
        parts = cmdline.split()
        cmd = parts[0].lower()
        argstr = " ".join(parts[1:])
        # Im offenen Mesh-Chat keinen Befehl ausfuehren (Fenster bleibt).
        if self._chat_blocks_command(cmd):
            return
        # ":d" im Mailbox-Fenster des Sysops schliesst die Box wie eine
        # Verbindung.
        if cmd in ("d", "disconnect", "disc") and not parts[1:] \
                and self._box_window_active():
            self.close_box()
            return
        # Aus Dialogmodi heraus sauber in den Kommandomodus wechseln.
        if cmd in ("d", "disconnect", "disc", "c", "connect"):
            # Auch eine aus der BBS begonnene Antwort: Mail verwerfen UND
            # BBS verlassen, sonst bliebe nach der Trennung "BBS>" stehen.
            for _ in range(3):
                if self.mode not in DIALOG_MODES:
                    break
                self.cancel_mode()
            # Den Convers nur verlassen, wenn dieses Fenster ihn fuehrt und
            # die Verbindung endet.  ":c" auf AX.25 oeffnet eine weitere
            # Verbindung in eigenem Fenster; der Convers bleibt.
            ends = (cmd in ("d", "disconnect", "disc") and not parts[1:]) \
                or (cmd in ("c", "connect") and self._has_cap("vara"))
            if (ends and self.mode == "convers" and self.convers
                    and self._link_in_active_window()):
                self.leave_convers()
        self.win.ensure_sep()
        self.dispatch_command(cmd, parts[1:], argstr, hard=hard)

    def command_input(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        self.win.history.append(text)
        if len(self.win.history) > self.cfg.getint("ui", "history_size", 200):
            self.win.history.pop(0)
        self.win.hist_pos = len(self.win.history)

        force = text.startswith("/")
        if force:
            text = text[1:].strip()
            if not text:
                return
            # "/" wirkt wie ":" - im offenen Chat nur die erlaubten Befehle.
            if self._chat_blocks_command(text.split()[0].lower()):
                return
        elif self.win.transport == "mheard":
            self.win.set_event("MHeard is display-only - use ':' for commands", "info")
            return
        elif self.win.transport == "mesh_stream":
            if self._pending_mesh_send is not None:
                target, pending_text = self._pending_mesh_send
                self._pending_mesh_send = None
                ans = text.strip().lower()
                if ans == "1":
                    self._mesh_stream_send_now(self.win, target, pending_text, is_dm=False)
                elif ans == "2":
                    self.win.add("*** Senden abgebrochen.", "info")
                    self.win.set_event("Senden abgebrochen.", "info")
                else:
                    self.win.add("*** Senden abgebrochen (zum Senden '1' eingeben).", "info")
                    self.win.set_event("Senden abgebrochen.", "info")
                return
            parts_ms = text.split()
            if parts_ms and parts_ms[0].lower() == "mesh":
                self.cmd_mesh(parts_ms[1:])
                return
            if re.match(r"^mesh\s*:", text, re.IGNORECASE):
                self.win.set_event(
                    "Not sent: use ':mesh dm <CALL>', ':mesh <group>' or ':mesh *' (colon in front)",
                    "warn",
                )
                return
            if not self.mesh_node_active():
                server = self._meshsync_target() or "server"
                self.win.set_event(
                    f"Mesh Live is read-only here (no MeshCom node) - messages come from {server} via sync.",
                    "warn",
                )
                return
            self._mesh_stream_send(self.win, line)
            return
        elif self.win.transport == "mesh_dm":
            parts_dm = text.split()
            if parts_dm and parts_dm[0].lower() == "dm":
                self.cmd_dm(parts_dm[1:])
                return
            if parts_dm and parts_dm[0].lower() == "r" and len(parts_dm) == 1:
                self.cmd_dm(["last"])
                return
            if text.startswith("@"):
                self._mesh_dm_at_input(self.win, text[1:])
                return
            self._mesh_dm_send(self.win, line)
            return
        elif self.win.readonly:
            # Im Broadcast-Fenster ist normaler Text automatisch ein Rundruf;
            # "bcclear" allein ist auch ohne ':' der Befehl (nie ein Rundruf).
            if line.strip().lower() == "bcclear":
                self.cmd_bcclear()
                return
            self.cmd_broadcast(line)
            return
        elif self.win.transport == "mesh":
            # Im offenen Kanal ist jeder Text Chat - auch "bbs", "m ...",
            # "queue", "kick" und "help".  Im freien Fenster oeffnet
            # "<call> <text>" den Kanal; dort bleiben Mail-Befehle Befehle.
            # Nur im MeshCom-Client (simple_ui); die Vollansicht behaelt das
            # alte Verhalten: Mail-Befehle sind dort auch im Kanal Befehle.
            # "help"/"?" bleiben in der Vollansicht im offenen Kanal Chat,
            # im freien Fenster dagegen Befehle.
            if (self.simple_ui and self.win.status == "connected"
                    and self.win.full_call):
                self.mesh_input(self.win, text)
                return
            free = not (self.win.status == "connected"
                        and self.win.full_call)
            if not (self._MAIL_CMD_RE.match(text)
                    or (free and text.lower() in ("help", "?"))):
                self.mesh_input(self.win, text)
                return
            force = True
        elif self.win.transport in ("mail", "review"):
            # Mail-/Pruef-Fenster: Eingaben sind Befehle (z. B. bbs, mailq,
            # del <nr>), kein Chat.
            force = True
        elif self.mode in ("chat", "convers") and self.link and self.link.connected:
            # Normaler Text ist nur im Fenster der Verbindung Chat bzw.
            # Convers.  In einem anderen HF-Fenster gilt er wie im
            # Kommandomodus: bekannte Befehle ja, sonst nur ein Hinweis
            # (nichts senden, nicht ins aktive Fenster schreiben).
            if self._link_in_active_window():
                if self.mode == "convers":
                    self.convers_input(text)
                else:
                    self.send_chat(text)
                return
        parts = text.split()
        cmd = parts[0].lower()
        args = parts[1:]
        argstr = " ".join(args)

        if force or cmd in (
            "help", "?", "c", "connect", "d", "disconnect", "disc",
            "m", "mail", "bbs", "mheard", "monitor", "win", "window",
            "status", "config", "set", "fake", "beacon", "broadcast", "ping", "queue",
            "mailq", "kick", "del", "delete", "copy", "join", "yes", "no", "accept",
            "decline", "clear", "quit",
            "exit", "chat", "say", "send", "upload", "convers", "who", "unread", "meshlist",
            "fetch", "ports", "port", "modem", "mesh", "meshsync", "dm", "mhclear", "bcclear", "mb", "mbtime", "mbzeit",
            "bbsfwd", "bbsuser",
            "check", "notify", "digipeat", "mi", "web",
        ):
            self.win.ensure_sep()
            self.dispatch_command(cmd, args, argstr)
        elif self.link and self.link.connected:
            if self._link_in_active_window():
                self.send_chat(text)
            else:
                self._connection_elsewhere_hint()
        else:
            self.system(f"Unknown command '{cmd}'. 'help' shows the list.", "warn")

    # Mail-Befehle, die auch in Mesh-Fenstern Befehle sind (nicht Chat).
    # Nach "m"/"mail" nur ein echtes Rufzeichen (Buchstabe UND Ziffer), damit
    # Chattext wie "Mail kommt" oder "m ok" Chat bleibt.
    _MAIL_CMD_RE = re.compile(
        r"^(?:(?:m|mail)(?:\s+(?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*\d)"
        r"[A-Za-z0-9]{3,6}(?:-\d{1,2})?)?|bbs|mailq"
        r"|queue(?:\s+(?:d|del|delete)(?:\s+(?:#?\d+|\*|all|yes|ja|y|j))+)?"
        r"|kick(?:\s+(?:#?\d+|alle|all))+"
        r"|del(?:ete)?(?:\s+#?\d+)+|copy(?:\s+\d+)?|check|yes|no"
        r"|fetch(?:\s+(?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*\d)"
        r"[A-Za-z0-9]{3,7}(?:-\d{1,2})?)?)\s*$", re.IGNORECASE)
    # Im MeshCom-Client ([ui] profile = meshcom) nicht verfuegbar.
    _ADVANCED_ONLY = frozenset((
        "c", "connect", "beacon", "broadcast", "ping", "join",
        "accept", "no", "decline", "chat", "say", "send", "upload", "convers", "who",
        "mheard", "fake", "ports", "port", "modem", "digipeat"))

    # Befehle, die einen offenen Mesh-Chat nicht zerstoeren duerfen.
    _CHAT_ALLOWED = frozenset((
        "d", "disconnect", "disc", "win", "window", "copy", "clear",
        "quit", "exit", "monitor", "notify", "yes", "no", "decline",
        "mesh", "dm", "mhclear", "bcclear"))

    def _mesh_chat_active(self, win: Optional[Window] = None) -> bool:
        """True, wenn ``win`` (Standard: aktives Fenster) ein offener
        Mesh-Kanal ist (Kanal offen, Rufzeichen bekannt)."""
        win = self.win if win is None else win
        return bool(win.transport == "mesh" and win.status == "connected"
                    and win.full_call)

    def _chat_blocks_command(self, cmd: str) -> bool:
        """True, wenn ein Befehl im offenen Mesh-Chat verweigert wird.

        Nur im MeshCom-Client (``simple_ui``).  Ein offener Kanal im aktiven
        Fenster wuerde durch einen normalen Befehl (z. B. ``bbs``) geleert
        und verlassen; solche Befehle gibt es dort nur nach ``:d``.
        """
        if not self.simple_ui:
            return False
        if not self._mesh_chat_active():
            return False
        win = self.win
        if cmd.lower() in self._CHAT_ALLOWED:
            return False
        win.set_event("Chat active in this window - use another window "
                      "(win N / F-keys) or close the channel with :d first",
                      "warn")
        return True

    def _clear_before_command_allowed(self) -> bool:
        """Darf die Arbeitsflaeche vor einem Befehl geleert werden?

        Gilt fuer alle Profile, abschaltbar mit ``[ui] clear_on_command``.
        In der Vollansicht bleibt der Verlauf eines offenen HF-Chats
        (connected/calling/incoming) stehen; ein offener Mesh-Chat wird
        ebenfalls nicht geleert (nur ``d`` schliesst ihn).
        """
        if not self.cfg.getbool("ui", "clear_on_command", True):
            return False
        if getattr(self.win, "transport", "") in ("mesh_dm", "mesh_stream"):
            return False
        if self._mesh_chat_active():
            return False
        if self.simple_ui:
            return True
        return not (self._is_radio_window(self.win)
                    and self.win.status in ("connected", "calling", "incoming"))

    def _clean_workspace(self) -> None:
        """Vor einem Befehl die Arbeitsflaeche leeren, wenn erlaubt."""
        if self._clear_before_command_allowed():
            self.win.clear_view()

    def dispatch_command(self, cmd: str, args: list[str], argstr: str,
                         hard: bool = False) -> None:
        blocked = cmd in self._ADVANCED_ONLY
        # "no"/"decline" beantwortet im MeshCom-Client eine offene DM-Frage;
        # Convers-Einladungen bleiben dort gesperrt (yes ist nie gesperrt).
        if cmd in ("no", "decline") and self.pending_dm is not None:
            blocked = False
        if self.simple_ui and blocked:
            self.system(f"'{cmd}' does not exist in the MeshCom client (HF/convers). "
                        f"'help' shows the commands; full screen: "
                        f"set ui.profile advanced and restart.", "warn")
            return
        # Vor einem Befehl die Arbeitsflaeche leeren (alle Profile, wenn
        # [ui] clear_on_command = yes): ein offener Mesh-Chat veraendert nur
        # "d" (ueber _mesh_close); "win [N]", "monitor", "copy" und "quit"
        # haengen nur an.  "clear" leert bewusst selbst.  In BBS-Liste und
        # Mailtext bleibt der Inhalt stehen; nur das Oeffnen der BBS und
        # ":d" duerfen weiter loeschen.  Den offenen HF-Chat der Vollansicht
        # schuetzt _clear_before_command_allowed.
        keep_dialog = ((self.mode in ("bbs", "compose") or self._box_window_active())
                       and cmd not in ("bbs", "unread", "d",
                                       "disconnect", "disc"))
        if (not keep_dialog
                and cmd not in ("copy", "clear", "quit", "exit")
                and not (cmd in ("win", "window") and args)):
            self._clean_workspace()
        if cmd in ("help", "?"):
            self.cmd_help()
        elif cmd in ("c", "connect"):
            self.cmd_connect(args)
        elif cmd in ("d", "disconnect", "disc"):
            self.cmd_disconnect(hard=hard, args=args)
        elif cmd in ("m", "mail"):
            self.cmd_mail(argstr)
        elif cmd == "mi":
            self.cmd_mi(argstr)
        elif cmd == "web":
            self.cmd_web(args)
        elif cmd == "bbs":
            self.open_bbs()
        elif cmd == "mheard":
            self.cmd_mheard()
        elif cmd == "mhclear":
            self.cmd_mhclear()
        elif cmd == "bcclear":
            self.cmd_bcclear()
        elif cmd == "mb":
            self.cmd_mb(args)
        elif cmd in ("mbtime", "mbzeit"):
            self.cmd_mbtime(args)
        elif cmd == "bbsfwd":
            self.cmd_bbsfwd(args)
        elif cmd == "bbsuser":
            self.cmd_bbsuser(args)
        elif cmd == "monitor":
            self.cmd_monitor(args)
        elif cmd == "notify":
            self.cmd_notify(args)
        elif cmd == "digipeat":
            self.cmd_digipeat(args)
        elif cmd in ("win", "window"):
            self.cmd_window(args)
        elif cmd == "status":
            self.cmd_status()
        elif cmd == "ports":
            self.cmd_ports()
        elif cmd == "port":
            self.cmd_port(args)
        elif cmd == "modem":
            self.cmd_modem(args)
        elif cmd == "mesh":
            self.cmd_mesh(args)
        elif cmd == "meshsync":
            self.cmd_meshsync(args)
        elif cmd == "dm":
            self.cmd_dm(args)
        elif cmd == "meshlist":
            self.cmd_meshlist(args)
        elif cmd == "config":
            self.system(self.cfg.describe())
            self.system("Change with: set <parameter> <value> (e.g. set callsign DL1ABC)")
        elif cmd == "set":
            self.cmd_set(args)
        elif cmd == "fake":
            self.cmd_fake(args)
        elif cmd == "beacon":
            self.cmd_beacon(argstr)
        elif cmd == "broadcast":
            self.cmd_broadcast(argstr)
        elif cmd == "ping":
            self.cmd_ping(argstr)
        elif cmd in ("queue", "mailq"):
            if args and args[0].lower() in ("d", "del", "delete"):
                self.cmd_queue_delete(args[1:])
            else:
                self.cmd_queue()
        elif cmd == "kick":
            self.cmd_kick(args)
        elif cmd in ("del", "delete"):
            self.cmd_del(args)
        elif cmd == "copy":
            self.cmd_copy(args)
        elif cmd == "check":
            self.cmd_check()
        elif cmd == "fetch":
            self.cmd_fetch(args)
        elif cmd == "yes":
            self.cmd_yes()
        elif cmd in ("join", "accept"):
            self.cmd_join()
        elif cmd in ("no", "decline"):
            self.cmd_no()
        elif cmd == "clear":
            self.win.lines.clear()
            self.win.entries.clear()
            self.win.event = None
            self.win.seq += 1
        elif cmd in ("quit", "exit"):
            self.running = False
        elif cmd in ("send", "upload"):
            self.cmd_send(argstr)
        elif cmd in ("chat", "say"):
            self.send_chat(argstr)
        elif cmd == "convers":
            self.cmd_convers(args)
        elif cmd == "who":
            self.cmd_mheard()
        elif cmd == "unread":
            self.open_bbs()
        else:
            self.system(f"Unknown: {cmd}", "warn")

    def cmd_help(self) -> None:
        if self.simple_ui:
            lines = [
                "MeshCom client with mail - windows 1 and 2: mesh chats, 3: mail"
                + (", 4: review (last 20 mails)" if self.review_window() else ""),
                "Mesh chat  : in a free window '<call> <text>' opens the channel,",
                "             'hf:<call> [text]' tags the line, e.g. 'hf:dl4yel-2 hi';",
                "             in an open chat every text is chat; :d closes it",
                "Commands   : only with ':' in a window without an open chat (e.g. 3)",
                "Mail       : m [call] write | bbs mailbox | check (ask BBS for mail now)",
                "Internet   : :mi <address> (mail to the internet) | :mi status|help",
                "             fetch <call> (pick up mail waiting at a gnos station)",
                "BBS        : l list | r N read | a N answer | d N|* delete | q",
                "Requests   : yes | no (accept/decline a MeshCom chat request)",
                "Queue      : queue | kick <nr>|all (check now) | queue d <nr>|all block",
                "MeshCom    : meshlist [call] (when <call> was last active)",
                "             :mesh * | <group> | on | off (Mesh Live)",
                "             :meshsync [now] (Mesh Live sync status / sync now)",
                "             :dm <call|nr|last> | @<call> <text> (Mesh DM)",
                f"Display    : win N | F1..F{len(self.visible_windows())} or "
                f"Alt+1..{len(self.visible_windows())} | monitor on|off",
                "Tones      : notify on|off|test (chat request, new mail)",
                "CAT/modem  : modem [<port>] auto|mercury|direwolf (auto: by frequency)",
                "Other      : status | config | set <name> <value> | copy [n] (clipboard)",
                "Web        : web | web on|off | web passwd (browser interface)",
                "Force a command: prefix ':' (or '/') outside an open chat, e.g. :queue",
                "Quit       : quit/exit or Ctrl-C twice",
            ]
            for line in lines:
                self.win.add(line, "info")
            return
        lines = [
            "System cmd : prefix ':', e.g. :d, :ping DL4QB-2, :queue",
            "Convers    : :convers [#channel] | :join accept | :no decline",
            "Requests   : yes | no (accept/decline a MeshCom chat request)",
            "Connection : c/connect [1k2] <call> [via <digi>[,<digi>]] | d/disconnect",
            "Mailbox    : :c bbs opens the own mailbox as sysop ([bbs] enabled)",
            "             :mb now|status | :mbtime HH:MM|00:00=every 2h|off (mailbox rubric sync)",
            "             :bbsfwd [status|now [partner]] | :bbsuser list|add|passwd|del",
            "Room       : :c convers opens the own convers room ([convers] room_enabled)",
            "Chat       : send text without a command | chat <text>",
            "Mail       : m [call] write a message | bbs mailbox | check (ask BBS now)",
            "Internet   : mi <address> (mail to the internet) | mi status|queue|help",
            "             fetch <call> (pick up mail waiting at a gnos station)",
            "Queue      : queue (show open mails), kick <nr>|all (check now),",
            "             queue d <nr> or del <nr> (block, not delivered), queue d all (asks)",
            "BBS        : l list | r N read | a N answer | d N|* delete | q",
            "Copy       : copy [n] (last n lines of this window to the clipboard)",
            "File       : send/upload <file> (only in a chat connection)",
            "Network    : mheard | status | beacon [text] | ping <call>",
            "Ports      : ports | status | port <name> on|off",
            "CAT/modem  : modem [<port>] auto|mercury|direwolf (auto: by frequency)",
            "Mesh chat  : free window '<call> <text>' or 'hf:<call> [text]' opens/tags",
            "MeshCom    : meshlist [call] (server lists: state or when <call> was active)",
            "             :mesh * | <group> | on | off (Mesh Live)",
            "             :meshsync [now] (Mesh Live sync status / sync now)",
            "             :dm <call|nr|last> | @<call> <text> (Mesh DM)",
            "Broadcast  : choose window 3, enter text",
            "             digipeat on|off (relay 1:1 connections via this station)",
            "             bcclear (delete all broadcasts here; the mailbox keeps them)",
            "Display    : monitor on|off|clear | fake on|off | win N",
            "Tones      : notify on|off|test (chat connected, new mail)",
            "Details    : status shows the last event incl. file path",
            "Windows    : F1..F9 or Alt+1..9 or Alt+Left/Right",
            "Divider    : page up/down (PgUp/PgDn)",
            "Config     : config | set <name> <value> | set fake_traffic on|off",
            "Web        : web | web on|off | web passwd (browser interface)",
            "Convers    : convers [#channel] | in the room /help, /join, /topic, /who",
            "Quit       : quit/exit or Ctrl-C twice",
        ]
        for line in lines:
            self.win.add(line, "info")

    # -- Verbindung -----------------------------------------------------
    def _acquire_link(self, purpose: str) -> bool:
        with self._link_lock:
            if self.link_busy:
                return False
            self.link_busy = True
            self.link_purpose = purpose
            return True

    def _release_link(self, purpose: str = "") -> None:
        with self._link_lock:
            if purpose and self.link_purpose != purpose:
                return
            self.link_busy = False
            self.link_purpose = "chat"

    # Mail vor Abgleich (0.47.19): wartet eine Mail auf den Funkweg, beendet ein laufender
    # eigener Abgleich (BBS, Bilder, Rundruf, Mesh-Live) seine Verbindung, und neue
    # Abgleiche starten erst, wenn keine Mail mehr ansteht.
    SYNC_PURPOSES = ("bbsync", "imgsync")
    SYNC_YIELD_GAP = 300.0      # s: hoechstens so oft wird ein Abgleich abgebrochen
    SYNC_YIELD_WAIT = 20.0      # s Wartezeit, bis der Platz frei ist

    def _mail_priority_pending(self) -> bool:
        """True, wenn eine Mail gerade auf den Funkweg wartet (Abgleiche pausieren)."""
        d = getattr(self, "dispatcher", None)
        if d is None:
            return False
        with d.lock:
            return bool(d.scheduled or d.pending or d._workers)

    def _mail_before_sync(self) -> bool:
        """True = auf dem Port laeuft kein Abgleich (mehr).  Ein laufender eigener
        Abgleich wird fuer die Mail beendet (hoechstens alle SYNC_YIELD_GAP s)."""
        port = self._ctx_port()
        if not self._port_has_purpose(port, *self.SYNC_PURPOSES):
            return True
        now = time.time()
        if now - self.__dict__.get("_sync_yield_at", 0.0) >= self.SYNC_YIELD_GAP:
            for slot in list(getattr(port, "slots", None) or []):
                if getattr(slot, "purpose", "") not in self.SYNC_PURPOSES:
                    continue
                link = slot.link
                if link is None or not _port_link_active(link):
                    continue
                self._sync_yield_at = now
                self.log.info("mail waiting - ending %s on %s with %s", slot.purpose,
                              getattr(port, "name", "?"),
                              getattr(link, "peer_call", "") or "?")
                try:
                    link.disconnect()
                except Exception:
                    self.log.exception("sync yield failed")
        end = time.time() + self.SYNC_YIELD_WAIT
        while time.time() < end and self.running:
            if not self._port_has_purpose(port, *self.SYNC_PURPOSES):
                return True
            time.sleep(0.5)
        return not self._port_has_purpose(port, *self.SYNC_PURPOSES)

    @staticmethod
    def _port_has_purpose(port, *purposes: str) -> bool:
        """True, wenn auf ``port`` ein Slot mit einem der Zwecke aktiv ist."""
        if port is None:
            return False
        wanted = set(purposes)
        for s in getattr(port, "slots", None) or ():
            if getattr(s, "purpose", "") in wanted and (
                getattr(s, "busy", False)
                or (s.link is not None and getattr(s.link, "connected", False))
            ):
                return True
        return False

    # -- Portwahl (auftrag.md 3.5) --------------------------------------
    def route_port(self, call: str, explicit: Optional[str] = None) -> RadioPort:
        """Port fuer eine Verbindung zu ``call``.

        Reihenfolge: ausdruecklicher Port (nur wenn konfiguriert und aktiv),
        statische Route ``[routes]``, MHeard (zuletzt gehoerter Port),
        ``[ports] default``.  Vor dem Start (kein Port laeuft) gelten die
        konfigurierten Ports, damit eine ungestartete App wie vor Phase 3
        arbeitet.
        """
        call = (call or "").strip().upper()
        usable = self._usable_ports()
        if explicit:
            port = self.ports.get(str(explicit).strip().lower())
            if port is not None and port in usable:
                return port
        port = self.ports.get(self.cfg.route_for(call))
        if port is not None and port in usable:
            return port
        entry = self.mheard.get(call)
        if entry is not None:
            best_name = entry.port
            best_ts = entry.heard_at(best_name) if best_name else 0.0
            for name in (entry.ports or {}):
                ts = entry.heard_at(name)
                if ts > best_ts:
                    best_name, best_ts = name, ts
            port = self.ports.get(best_name) if best_name else None
            if port is not None and port in usable:
                return port
        return self._default_port()

    # -- DCD / Kanal belegt (auftrag.md 3.8) ----------------------------
    @staticmethod
    def _dcd_wait_seconds(port: RadioPort) -> float:
        try:
            return max(0.0, float(getattr(port.cfg, "dcd_max_wait", 0)))
        except (TypeError, ValueError):
            return 0.0

    def _announce_dcd_wait(self, port: RadioPort) -> None:
        self.system(f"waiting for free channel on {port.name} ...", "info")

    @staticmethod
    def _link_connected(port: RadioPort) -> bool:
        for slot in port.slots:
            link = slot.link
            if link is not None and getattr(link, "connected", False):
                return True
        return False

    def _wait_dcd_or_report(self, port: RadioPort) -> bool:
        """Vor einem eigenen Anruf auf den freien Kanal warten.

        ``dcd_max_wait = 0`` wartet nicht.  Laeuft die Zeit ab, wird der
        Anruf trotzdem versucht und genau einmal gemeldet.  Waehrend einer
        bestehenden Verbindung gilt keine Sperre (das Modem steuert die
        laufende Sitzung selbst).
        """
        timeout = self._dcd_wait_seconds(port)
        if (port.dcd != "busy" or timeout <= 0
                or self._link_connected(port)):
            return True
        if port.wait_free_channel(timeout):
            return True
        self.system(f"{port.name}: channel still busy after {timeout:g} s - "
                    f"calling anyway", "warn")
        return False

    def _direct_hamnet_port(self, target: str, explicit: Optional[str] = None):
        """HAMNET-Port, auf dem der Basisruf direkt erreichbar ist (sonst None).

        Auf HAMNET sehen sich alle angemeldeten Stationen direkt; ein
        Digipeater-Weg aus dem Mesh-Routing ist dort nie noetig und scheitert.
        """
        try:
            from .hamnet import reachable_bases
        except Exception:
            return None
        base = (target or "").strip().upper().split("-")[0]
        if not base:
            return None
        usable = list(self._usable_ports())
        exp = None
        if explicit:
            exp = self.ports.get(str(explicit).strip().lower())
            if exp is None or exp not in usable:
                return None
        for port in ([exp] if exp is not None else usable):
            if port is None:
                continue
            modem = (getattr(getattr(port, "cfg", None), "modem", "") or "").lower()
            if modem not in ("hamnet", "hamnet-server"):
                continue
            try:
                if base in reachable_bases(port):
                    return port
            except Exception:
                continue
        return None

    def _chat_route_attempts(self, target: str,
                             explicit: Optional[str] = None) -> list:
        """Digipeater-Wege fuer den 1:1-Chat aus dem Mesh-Routing planen."""
        if not self._rmesh_chat_on():
            return []
        routes = self.rmesh_chat_routes((target or "").strip().upper())
        if not routes:
            return []
        usable = list(self._usable_ports())
        exp = self.ports.get(explicit.lower()) if explicit else None
        out, seen = [], set()
        for item in routes:
            medium = (item.get("medium") or "").upper()
            pname = self.rmesh_chat_port(item.get("first_hop", ""), medium)
            port = self.ports.get(pname) if pname else None
            if port is not None and port not in usable:
                port = None
            if port is None:
                if (exp is not None and exp in usable
                        and self._rmesh_kind(exp) == medium):
                    port = exp
                else:
                    continue
            if exp is not None and port is not exp:
                continue
            if self._rmesh_kind(port) != medium:
                continue
            if getattr(port, "link_mode", "") != "ax25" or self._has_cap("vara", port):
                continue
            key = (tuple(item["digis"]), port.name)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "digis": list(item["digis"]),
                "port": port.name,
                "medium": medium,
                "source": item.get("source", ""),
                "hops": item.get("hops", 0),
                "first_hop": item.get("first_hop", ""),
            })
        return out

    def cmd_connect(self, args: list[str]) -> None:
        if len(args) == 1 and args[0].lower() == "bbs":
            self.open_box()
            return
        if len(args) == 1 and args[0].lower() == "convers":
            self.open_room()
            return
        explicit: Optional[str] = None
        target_args: list[str] = []
        # Digipeater: "c DL3MC DL4QB-2", "c DL3MC via DL4QB-2[,DB0XX]"
        # Relay: "c relay DL2ABC" (FlexNet-nahe Knotenkette, Text-Chat).
        want_relay = False
        flat: list[str] = []
        for part in args:
            for a in part.replace(",", " ").split():
                if a.lower() == "relay":
                    want_relay = True
                else:
                    flat.append(a)
        args = flat
        for arg in args:
            if ":" in arg:
                prefix, rest = arg.split(":", 1)
                name = prefix.strip().lower()
                if name in self.ports:
                    explicit = name
                    if rest:
                        target_args.append(rest)
                    continue
            target_args.append(arg)
        if not target_args:
            if self.win.target:
                target = self.win.target
            else:
                self.system("Usage: c <call> [via <digi>]  (optionally with interface, e.g. c 1k2 DL4QB)",
                            "warn")
                return
        else:
            filtered = [a for a in target_args
                        if a.lower() not in ("1k2", "9k6", "mercury", "kiss",
                                             "ax25", "k", "via", "v")]
            target = filtered[0] if filtered else target_args[-1]
            digis = filtered[1:]
        from . import meshcom as meshmod
        try:
            ax25.parse_call(target)
        except ValueError as exc:
            self.system(f"Invalid callsign: {exc}", "warn")
            return
        if not meshmod.valid_call(target):
            self.system(f"Invalid callsign: {target}", "warn")
            return
        if target.strip().upper() == self.cfg.local_call.upper():
            self.system("The own station cannot be called.", "warn")
            return
        if not target_args:
            digis = []
        for digi in digis:
            try:
                ax25.parse_call(digi)
                ok = meshmod.valid_call(digi)
            except ValueError:
                ok = False
            if not ok:
                self.system(f"Invalid digipeater: {digi}", "warn")
                return
        if len(digis) > MAX_DIGIS:
            self.system(f"At most {MAX_DIGIS} digipeaters (AX.25 2.2).", "warn")
            return
        digis = [d.upper() for d in digis]
        attempts = []
        direct_hamnet = self._direct_hamnet_port(target, explicit)
        if direct_hamnet is not None:
            # Im HAMNET sind alle angemeldeten Stationen direkt erreichbar:
            # immer direkt rufen, nicht ueber Digipeater/Mesh-Routen.
            explicit = direct_hamnet.name
            digis = []
        elif not digis:
            if want_relay or self._relay_on():
                if not self._relay_target_direct(target):
                    rroutes = []
                    try:
                        rroutes = self.rmesh_relay_routes(target) or []
                    except Exception:
                        rroutes = []
                    if rroutes:
                        if self._start_relay_connect(target, explicit, rroutes,
                                                     forced=want_relay):
                            return
                        if want_relay:
                            return
                    else:
                        self._start_relay_route_search(target, explicit,
                                                       forced=want_relay)
                        return
            attempts = self._chat_route_attempts(target, explicit)
        if attempts:
            first = attempts[0]
            digis = list(first["digis"])
            explicit = first["port"]
        # Gerufen wird ueber den ersten Digipeater: der muss gehoert werden
        port = self.route_port(digis[0] if digis else target, explicit)
        if digis and (self._has_cap("vara", port) or port.link_mode == "none"):
            self.system("Digipeaters are only possible on AX.25 (VHF/UHF, HAMNET).", "warn")
            return
        timeout = self._dcd_wait_seconds(port)
        if (port.dcd == "busy" and timeout > 0
                and not self._link_connected(port)):
            # Nie im UI-Thread warten: der Anruf laeuft im Arbeits-Thread.
            self._announce_dcd_wait(port)
            threading.Thread(target=self._keep_origin_window(self._connect_when_free),
                             args=(target, explicit, port, digis, attempts),
                             name="connect-dcd", daemon=True).start()
            return
        if attempts:
            self._connect_target(target, explicit, digis or None,
                                 attempts=attempts)
        elif digis:
            self._connect_target(target, explicit, digis)
        else:
            self._connect_target(target, explicit)

    def _connect_when_free(self, target: str, explicit: Optional[str],
                           port: RadioPort, digis: Optional[list] = None,
                           attempts: Optional[list] = None) -> None:
        with self.port_context(port):
            self._wait_dcd_or_report(port)
            if attempts:
                self._connect_target(target, explicit, digis or None,
                                     attempts=attempts)
            elif digis:
                self._connect_target(target, explicit, digis)
            else:
                self._connect_target(target, explicit)

    def _connect_target(self, target: str,
                        explicit: Optional[str] = None,
                        digis: Optional[list] = None,
                        attempts: Optional[list] = None,
                        attempt_index: int = 0,
                        tried: Optional[set] = None) -> None:
        """Eigentlichen Verbindungsaufbau im Port- und Slot-Kontext starten."""
        digis = list(digis or [])
        if attempts and 0 <= attempt_index < len(attempts):
            attempt = attempts[attempt_index]
            digis = list(attempt.get("digis") or [])
            explicit = attempt.get("port") or explicit
        port = self.route_port(digis[0] if digis else target, explicit)
        if port.link_mode == "none":
            with self.port_context(port):
                self.system("MeshCom only (no radio/Mercury): HF connections are "
                            "not possible ([mercury] transport = none).", "warn")
            return
        if self._has_cap("vara", port):
            # Mercury/VARA: genau eine Verbindung (Slot 0).
            with self.port_context(port):
                self._connect_slot(target, port, attempts=attempts,
                                   attempt_index=attempt_index, tried=tried)
            return
        # AX.25: mehrere Links je Port (max_links >= 1).
        existing = port.find_slot_for_call(target)
        if existing is not None:
            win = self.find_window(target, port)
            self.system(f"Already connected to {target} on {port.name}.", "info")
            if win:
                self.set_active(win.index - 1)
            return
        try:
            slot = port.acquire_slot(reserve=30.0)
        except TypeError:
            slot = port.acquire_slot()
        if slot is None:
            self.system(f"{port.name}: all {port.max_links} links busy "
                        f"(d <call> to free one)", "warn")
            return
        try:
            with self.port_context(port, slot.index):
                self._connect_slot(target, port, digis, attempts=attempts,
                                   attempt_index=attempt_index, tried=tried)
        finally:
            release = getattr(port, "release_slot", None)
            if callable(release):
                release(slot)

    def _connect_slot(self, target: str, port: RadioPort,
                      digis: Optional[list] = None,
                      attempts: Optional[list] = None,
                      attempt_index: int = 0,
                      tried: Optional[set] = None) -> None:
        """Verbindungsaufbau im Kontext des bereits gewaehlten Slots."""
        if not self._acquire_link("chat"):
            label = (f"Port {port.name}" if self._multiple_running()
                     else "Mercury")
            self.system(f"{label} is busy 1:1. Disconnect with 'd' first.",
                        "warn")
            return
        if not self.kiss or not self.kiss.is_connected():
            self._release_link()
            self.system("No Mercury/KISS connection. Is the modem running?",
                        "warn")
            return
        win = self.ensure_window(target, port, exact=True, prefer=self.win)
        self.set_active(win.index - 1)
        win.set_target(target)
        attempt = None
        if attempts and 0 <= attempt_index < len(attempts):
            attempt = attempts[attempt_index]
        via = f" via {port.name}" if self._multiple_running() else ""
        if digis:
            via = f" via {','.join(digis)}" + (f" ({port.name})" if via else "")
        extra = ""
        if attempt is not None:
            extra = " [mesh route]"
            if attempt.get("note"):
                extra += f" ({attempt['note']})"
        win.add(f"*** Connecting to {target}{via}{extra} ...", "info")
        self.connected_event.clear()
        self.disconnected_event.clear()
        if not self.link or not (self.link.connect(target, via=digis) if digis
                                 else self.link.connect(target)):
            self._release_link()
            win.release_call()
            self.system("The connection could not be started.", "warn")
            return
        slot_idx = self._ctx_slot(port)
        slot_obj = port.slots[slot_idx] if 0 <= slot_idx < len(port.slots) else None
        token = 0
        if slot_obj is not None:
            token = getattr(slot_obj, "_connect_seq", 0) + 1
            slot_obj._connect_seq = token
        threading.Thread(target=self._chat_connect_watchdog,
                         args=(target, port, slot_idx, token, attempts,
                               attempt_index, tried),
                         name="chat-connect-watchdog", daemon=True).start()

    def _multiple_running(self) -> bool:
        return len([p for p in self.ports.values()
                    if getattr(p, "running", False)]) > 1

    def _link_down(self) -> bool:
        """Link des Kontexts ist (wieder) getrennt - weder im Aufbau noch verbunden."""
        link = self.link
        if link is None:
            return True
        state = getattr(link, "state", None)
        if state is None:
            return not getattr(link, "connected", False)
        return str(state) == LinkState.DISCONNECTED

    # Kurzwelle (Betreiber 10.12.2026): Verbindungsaufbau mindestens 90 s;
    # steht die Verbindung, sehr lange auf Daten warten.  Ein totes Funkfeld
    # beendet Mercury selbst, dann endet auch das Warten.
    HF_CONNECT_TIMEOUT = 90.0
    HF_DATA_TIMEOUT = 2400.0

    def _hf_connect_timeout(self, timeout: float) -> float:
        return max(timeout, self.HF_CONNECT_TIMEOUT) if self._has_cap("vara") else timeout

    def _hf_data_timeout(self, timeout: float) -> float:
        return max(timeout, self.HF_DATA_TIMEOUT) if self._has_cap("vara") else timeout

    def _wait_call(self, timeout: float) -> bool:
        """Wie :meth:`_wait_connected`, endet aber, sobald der Anruf vorbei ist.

        Ein mit ``:d`` abgebrochener oder nach T1/N2 aufgegebener Anruf soll
        Ping und Funkprobe nicht bis zum Ablauf von ``connect_timeout``
        festhalten.
        """
        deadline = time.time() + self._hf_connect_timeout(timeout)
        while time.time() < deadline:
            if self.connected_event.wait(0.5):
                return True
            if not self.running or self.call_aborted or self._link_down():
                return self.connected_event.is_set()
        return False

    def _wait_connected(self, timeout: float) -> bool:
        """Wartet auf CONNECTED, bricht aber beim Beenden ab."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.connected_event.wait(0.5):
                return True
            if not self.running:
                return False
        return False

    def _chat_connect_watchdog(self, target: str,
                               port: Optional[RadioPort] = None,
                               slot: int = 0,
                               token: int = 0,
                               attempts: Optional[list] = None,
                               attempt_index: int = 0,
                               tried: Optional[set] = None) -> None:
        if port is None:
            port = self._ctx_port()
        with self.port_context(port, slot):
            timeout = self._hf_connect_timeout(
                self.cfg.getint("smtp", "connect_timeout", 45))
            slot_obj = port.slots[slot] if 0 <= slot < len(port.slots) else None
            auto = bool(attempts)

            def stale() -> bool:
                return bool(token and slot_obj is not None
                            and getattr(slot_obj, "_connect_seq", 0) != token)

            if auto:
                # Auch einen fruehen T1-Abbau bemerken, um die naechste Route
                # zu versuchen statt bis connect_timeout zu warten.
                deadline = time.time() + timeout
                while time.time() < deadline:
                    if self.connected_event.wait(0.5):
                        return
                    if not self.running or stale():
                        return
                    link = self.link
                    down = (link is not None and str(getattr(link, "state", ""))
                            == LinkState.DISCONNECTED)
                    if down:
                        break
                    if not (self.link_busy and self.link_purpose == "chat"):
                        return
                if self.connected_event.is_set() or not self.running or stale():
                    return
            else:
                if self.connected_event.wait(timeout):
                    return
                if stale():
                    return
                if not (self.link_busy and self.link_purpose == "chat"):
                    return
                if self.link and self.link.connected:
                    return
                peer = (getattr(self.link, "peer_call", "") or "").upper()
                if peer and peer != target.strip().upper():
                    return
                self.system(f"Connection timeout to {target} (no answer).", "warn")
                self._hard_disconnect("no answer")
                if self._has_cap("vara"):
                    # Auch ohne DISCONNECTED-Callback des Modems freigeben.
                    self._release_hf_windows(target, "no answer", port)
                return

            if self.link and self.link.connected:
                return
            peer = (getattr(self.link, "peer_call", "") or "").upper()
            if peer and peer != target.strip().upper():
                return
            attempt = attempts[attempt_index] if 0 <= attempt_index < len(attempts) else {}
            cur_digis = list(attempt.get("digis") or [])
            tried = set(tried or ())
            if cur_digis:
                tried.add(tuple(cur_digis))
            remaining, seen = [], set()
            for item in list(attempts)[attempt_index + 1:]:
                dig = tuple(item.get("digis") or ())
                if not dig or dig in tried or dig in seen:
                    continue
                seen.add(dig)
                remaining.append(dict(item))
            if remaining:
                remaining[0]["note"] = (
                    f"no answer via {', '.join(cur_digis) or 'direct'}, "
                    f"trying next route")
                nxt = remaining[0]
                self.system(
                    f"Connection timeout to {target} (no answer via "
                    f"{', '.join(cur_digis) or '-'}); trying via "
                    f"{', '.join(nxt.get('digis') or [])}.", "warn")
                self._hard_disconnect("no answer")
                threading.Thread(
                    target=self._connect_target,
                    args=(target, nxt.get("port"), list(nxt.get("digis") or [])),
                    kwargs={"attempts": remaining, "attempt_index": 0,
                            "tried": tried},
                    name="chat-connect-next", daemon=True).start()
                return
            self.system(f"Connection timeout to {target} (no answer).", "warn")
            if cur_digis:
                self.system(f"Mesh routes tried: {', '.join(cur_digis)} "
                            f"(no answer).", "warn")
            self._hard_disconnect("no answer")
            if self._has_cap("vara"):
                self._release_hf_windows(target, "no answer", port)

    def _cancel_connect_attempts(self) -> None:
        """Laufenden Chat-Verbindungsaufbau samt Routen-Retries abbrechen."""
        try:
            port = self._ctx_port()
            idx = self._ctx_slot(port)
            slot = port.slots[idx] if 0 <= idx < len(port.slots) else None
            if slot is not None:
                slot._connect_seq = getattr(slot, "_connect_seq", 0) + 1
        except Exception:
            pass

    def cmd_disconnect(self, hard: bool = False, args: Optional[list] = None) -> None:
        win = self.win
        if win.transport == "mesh":
            if win.status == "connected" and win.full_call:
                self._mesh_close(win, "disconnected with :d", manual=True)
            else:
                self.system("No open MeshCom channel in this window.", "info")
            return
        if args:
            self._disconnect_call(args[0].strip().upper(), hard)
            return
        # Ohne Argument: nur diese Verbindung trennen, wenn das aktive Fenster
        # das Fenster einer laufenden Verbindung ist - auch waehrend des
        # Aufbaus (Review 27.11.: ``d`` brach einen unbeantworteten Anruf
        # nicht mehr ab).
        if self._is_radio_window(win) and win.full_call:
            rs = self._relay_slot_for_window(win)
            if rs is not None:
                port, slot = rs
                try:
                    self._relay().disconnect_slot(port.name, slot.index)
                except Exception:
                    self.log.exception("relay disconnect")
                return
            port = self.window_port(win)
            finder = getattr(port, "find_slot_for_call", None)
            slot = finder(win.full_call) if callable(finder) else None
            if slot is not None:
                with self.port_context(port, slot.index):
                    self._disconnect_current(hard)
                return
        if self._link_in_active_window() and self.link_busy and self.link:
            self._disconnect_current(hard)
            return
        active = [a for a in self._active_links_all()
                  if getattr(a[1].session, "box", None) is None]
        if len(active) > 1:
            names = ", ".join(f"{p.name}:{l.peer_call or '?'}"
                              for p, _s, l in active)
            self.system(f"Several connections active - use 'd <call>' "
                        f"({names})", "warn")
            return
        if len(active) == 1:
            p, slot, link = active[0]
            peer = (getattr(link, "peer_call", "") or "").upper()
            owner = self.find_window(peer, p) if peer else None
            if (not self.simple_ui and self._is_radio_window(win)
                    and owner is not None and owner is not win):
                # live 29.11.: ":d" im Fenster einer beendeten Verbindung
                # trennte den Convers in einem anderen Fenster.
                self.system(f"No connection in this window - '{peer}' is in window "
                            f"{self.window_number(owner)} (d {peer} ends it).", "info")
                return
            with self.port_context(p, slot.index):
                self._disconnect_current(hard)
            return
        self.system("No connection.", "info")

    @staticmethod
    def _slot_active(slot) -> bool:
        """Verbunden, im Auf-/Abbau oder belegt (``link_busy``)."""
        link = getattr(slot, "link", None)
        if link is None:
            return False
        return (_port_link_active(link) or bool(getattr(slot, "busy", False))
                or bool(getattr(link, "connected", False)))

    def _active_links_all(self) -> list:
        """Alle aktiven Links (auch im Aufbau) ueber alle Ports und Slots."""
        out = []
        for port in self._usable_ports():
            for slot in port.slots:
                if self._slot_active(slot):
                    out.append((port, slot, slot.link))
        return out

    def _disconnect_call(self, call: str, hard: bool) -> None:
        """Verbindung zu ``call`` auf jedem Port trennen.

        Ein voller Treffer (Rufzeichen mit SSID) hat Vorrang und trennt nur
        genau diese Verbindung.  Das Grundrufzeichen allein trennt nur, wenn
        es eindeutig ist; bei mehreren Verbindungen derselben Station wird
        nachgefragt (live 27.11.: ``d DL4QB-8`` trennte auch DL4QB-5).
        """
        def norm(c: str) -> str:
            c = (c or "").upper()
            return c[:-2] if c.endswith("-0") else c

        want = norm(call)
        base = want.split("-")[0]
        exact, same_base = [], []
        for port in self._usable_ports():
            for slot in port.slots:
                link = slot.link
                if not self._slot_active(slot):
                    continue
                if getattr(slot, "purpose", "") == "relay":
                    peer = norm(self._slot_peer(port, slot))
                else:
                    peer = norm(getattr(link, "peer_call", "") or "")
                if peer == want:
                    exact.append((port, slot, peer))
                elif base and peer.split("-")[0] == base:
                    same_base.append((port, slot, peer))
        if exact:
            found = exact
        elif "-" not in want and len(same_base) == 1:
            found = same_base
        elif "-" not in want and len(same_base) > 1:
            names = ", ".join(f"{p.name}:{peer}" for p, _s, peer in same_base)
            self.system(f"Several connections to {call} - use 'd <call-ssid>' "
                        f"({names})", "warn")
            return
        else:
            found = []
        if not found:
            self.system(f"No connection to {call}.", "info")
            return
        for port, slot, _peer in found:
            with self.port_context(port, slot.index):
                self._disconnect_current(hard)

    def _disconnect_current(self, hard: bool) -> None:
        """Die Verbindung des aktuellen Slots trennen (hart bei Transfer)."""
        link = self.link
        # Eine eingehende Verbindung setzt ``link_busy`` nicht immer; massgeblich
        # ist, ob der Link des Slots aktiv ist (live 27.11.: ``d`` im
        # Mail-Fenster meldete bei der letzten Verbindung "No connection.";
        # Review: auch ein Anruf im Aufbau zaehlt).
        if not link or not (self.link_busy
                            or getattr(link, "connected", False)
                            or _port_link_active(link)):
            self.system("No connection.", "info")
            return
        rport = self._ctx_port()
        rslot = self._slot_for(rport)
        if rslot is not None and getattr(rslot, "purpose", "") == "relay":
            self._cancel_connect_attempts()
            try:
                self._relay().disconnect_slot(rport.name, rslot.index)
            except Exception:
                self.log.exception("relay disconnect")
            return
        transfer = (self.file_sender is not None
                    or bool(self.file_receiver.ids()))
        if self.link_purpose in ("ping", "smtp"):
            # Wartende Ping- und Mailanrufe sollen sofort aufhoeren (live
            # 28.11.: nach ``:d`` lief der Ping noch 45 s weiter).
            self.call_aborted = True
        self._cancel_connect_attempts()
        if hard or transfer:
            self._hard_disconnect("manual")
        else:
            self.link.disconnect()

    def _hard_disconnect(self, reason: str) -> None:
        """Harter Abbau: Transfer verwerfen und sofort DISCONNECT senden."""
        if reason != "no answer":
            self._cancel_connect_attempts()
        self._cancel_file_transfer(reason)
        if self.smtp_client is not None:
            self.smtp_client.abort(reason or "disconnected")
        if self.mercury_mail_result is None and self.link_purpose == "smtp":
            self.mercury_mail_result = (False, reason or "disconnected")
            self.mercury_mail_event.set()
        if not self.link:
            return
        if hasattr(self.link, "hard_disconnect"):
            self.link.hard_disconnect(reason)
        else:
            self.link.force_disconnect(reason)
        self.link_busy = False
        self.connected_event.clear()
        self.disconnected_event.set()

    def _cancel_file_transfer(self, reason: str, notify_peer: bool = True) -> None:
        self.file_cancel.set()
        with self.file_lock:
            sender = self.file_sender
            queues = list(self.file_acks.values())
        if notify_peer and self.link and self.link.connected:
            if sender is not None:
                self._send_file_ack(sender.transfer_id, False, reason)
            for tid in self.file_receiver.ids():
                self._send_file_ack(tid, False, reason)
        try:
            aborted = self.file_receiver.abort_all()
        except Exception:
            aborted = []
            if self.log:
                self.log.exception("error while aborting incoming files")
        names = list(aborted)
        if sender is not None:
            names.append(sender.filename)
        for name in names:
            if self.log:
                self.log.info("File transfer %s aborted (%s)", name, reason)
            self._log_monitor("SYS", None,
                              error=f"file transfer aborted ({reason}): {name}")
        for acks in queues:
            try:
                acks.put_nowait((False, reason))
            except Exception:
                pass
        with self.file_lock:
            self.file_sender = None
            self.file_acks.clear()
        self.clear_file_progress()

    # -- Mail / BBS -----------------------------------------------------
    def cmd_mail(self, argstr: str) -> None:
        if self._dialog_blocks_new():
            return
        # Nur wenn die aktive Verbindung auch im aktiven Fenster liegt, ist
        # der Empfaenger klar: dann die Gegenstelle vorbelegen. In jedem
        # anderen Fenster (oder ohne Verbindung) immer nach dem Rufzeichen
        # fragen, damit ein beliebiges Call moeglich bleibt.
        if "@" in argstr:
            self.system(INTERNET_HINT_EN, "warn")
            return
        if argstr.strip():
            target = argstr.split()[-1].upper()
        elif self._link_in_active_window():
            target = (self.link.peer_call or self.win.target or "").upper()
        else:
            target = ""
        in_bbs = (self.mode == "bbs" or self._dialog_origin() == "bbs")
        if target:
            err = self._mail_call_error(target)
            if err:
                if in_bbs:
                    self.win.add(f"Ungueltiges Rufzeichen: {err}", "warn")
                else:
                    self.system(f"Invalid callsign: {err}", "warn")
                return
        self.compose = ComposeState(stage="subject" if target else "to",
                                    to_call=target,
                                    return_mode=self._dialog_origin())
        self.mode = "compose"
        if in_bbs:
            self.win.clear_view()
            self.win.add("=== Neue Mail (Abbruch mit Strg-C) ===", "info")
            if target:
                self.win.add(f"Empfaenger: {target}", "tx")
                self.win.add("Bitte Betreff eingeben:", "info")
            else:
                self.win.add("Bitte Empfaenger-Rufzeichen eingeben:", "info")
        else:
            self.system("Write a mail. Cancel with Ctrl-C.")
            self._mesh_compose_hint()
            if target:
                self.system(f"To: {target}")
                self.system("Enter the subject, then the text (end with '.').")
            else:
                self.system("Enter the recipient (call).")

    @staticmethod
    def _mail_call_error(call: str) -> str:
        """Empfaenger einer Mail pruefen: AX.25-Rufzeichen oder MeshCom-
        Rufzeichen mit SSID bis 99 (seit 0.22.3, z. B. OE6POD-21).  Liefert
        "" oder den Fehlertext.  Gueltig ist nur, was auch die zentrale
        Senderpruefung (``valid_call``) akzeptiert - kein Punkt, kein
        Leerzeichen."""
        from . import meshcom as meshmod
        from .mailbox_box.fbbfwd import parse_bbs_address
        if parse_bbs_address(call) is not None:
            return ""
        if not meshmod.valid_call(call):
            return "invalid recipient"
        try:
            ax25.parse_call(call)
            return ""
        except ValueError as exc:
            base = call.strip().upper().split("-")[0]
            if (meshmod.valid_call(call) and re.search(r"\d", base)
                    and re.search(r"[A-Z]", base) and base.isalnum()):
                return ""
            return str(exc)

    @staticmethod
    def _valid_recipient(call: str) -> bool:
        """Empfaenger einer Mail: Rufzeichen nach der MeshCom-Regel
        ``^[A-Z0-9]{1,7}(-[0-9]{1,2})?$`` - ohne Leerzeichen und Punkt.
        Das Grundrufzeichen ohne SSID ist gueltig."""
        from . import meshcom as meshmod
        from .mailbox_box.fbbfwd import parse_bbs_address
        return meshmod.valid_call(call or "") or (parse_bbs_address(call or "") is not None)

    def _reject_invalid_recipient(self, msg: Message) -> bool:
        """Ungueltigen Empfaenger endgueltig aufgeben (einmal melden).

        Liefert True, wenn ``msg.to_call`` ungueltig ist; der Aufrufer darf
        die Mail dann auf keinem Weg mehr senden."""
        if self._valid_recipient(msg.to_call):
            return False
        current = self.store.get(msg.id)
        if current is None or current.state not in ("queued", "deferred"):
            # Schon aufgegeben (z. B. zweiter Durchlauf): nicht erneut melden.
            return True
        reason = f'invalid recipient "{msg.to_call}"'
        self.store.mark_undeliverable(msg.id, reason)
        text = f"Mail #{msg.id}: {reason} - marked undeliverable."
        self.mail_status(text, "warn")
        self.log.warning("%s", text)
        self._log_monitor("SYS", None, error=text)
        return True

    def _drop_invalid_recipients(self, pending) -> list[Message]:
        """Ungueltige Empfaenger aus einer Warteliste entfernen und melden."""
        return [m for m in pending if not self._reject_invalid_recipient(m)]

    def _rest_mode(self, origin: str = "") -> str:
        """Modus nach Mail-/BBS-Eingabe.

        ``origin`` ist der Modus vor Beginn der Eingabe.  Er wird nur
        uebernommen, solange er noch passt: eine laufende SMTP-Sitzung
        bekommt ihre Zeilen zurueck (sonst landete der Rest des
        SMTP-Dialogs im Chat), BBS bleibt BBS.  Ohne Verbindung geht es in
        den Kommandomodus, bei stehender Chatverbindung in Chat/Convers
        (sonst ging normaler Text als Befehl durch)."""
        if origin == "bbs":
            return "bbs"
        if not (self.link and self.link.connected):
            return "command"
        if self.smtp_server is not None:
            return "smtp-server"
        if self.smtp_client is not None:
            return "smtp-client"
        if origin in ("smtp-server", "smtp-client"):
            return origin
        if self.link_purpose == "smtp":
            return "smtp-client"
        if self.link_purpose == "ping":
            return "command"
        return "convers" if self.convers else "chat"

    def _dialog_origin(self) -> str:
        """Modus, in den eine jetzt beginnende Mail-/BBS-Eingabe zurueckkehrt."""
        if self.mode == "compose":
            return self.compose.return_mode if self.compose else ""
        return self.mode

    def compose_input(self, line: str) -> None:
        c = self.compose
        if not c:
            self.mode = self._rest_mode()
            return
        in_bbs = (c.return_mode == "bbs")
        if c.stage == "to":
            if not line.strip():
                if in_bbs:
                    self.win.add("Empfaenger darf nicht leer sein.", "warn")
                else:
                    self.system("The recipient must not be empty.", "warn")
                return
            if "@" in line:
                if in_bbs:
                    self.win.add(INTERNET_HINT_DE, "warn")
                else:
                    self.system(INTERNET_HINT_EN, "warn")
                return
            err = self._mail_call_error(line.strip())
            if err:
                if in_bbs:
                    self.win.add(f"Ungueltiges Rufzeichen: {err}", "warn")
                else:
                    self.system(f"Invalid callsign: {err}", "warn")
                return
            c.to_call = line.strip().upper()
            if c.prefilled and c.subject:
                c.stage = "body"
                if in_bbs:
                    self.win.add(f"Empfaenger: {c.to_call}", "tx")
                    self.win.add(f"Betreff   : {c.subject}", "warn")
                    for pref in c.body:
                        self.win.add(f"  {pref}", "mail")
                    self.win.add("Text ergaenzen (Ende mit '.' auf einer eigenen Zeile):", "info")
                else:
                    self.system(f"To: {c.to_call}")
                    self.system(f"Subject: {c.subject}")
                    for pref in c.body:
                        self.system(f"  {pref}")
                    self.system("Enter the text, end with '.'.")
                return
            c.stage = "subject"
            if in_bbs:
                self.win.add(f"Empfaenger: {c.to_call}", "tx")
                self.win.add("Bitte Betreff eingeben:", "info")
            else:
                self.system(f"To: {c.to_call}")
                self.system("Enter the subject, then the text (end with '.').")
            return
        if c.stage == "subject":
            c.subject = line.strip() or ("(kein Betreff)" if in_bbs else "(no subject)")
            c.stage = "body"
            if in_bbs:
                self.win.add(f"Betreff   : {c.subject}", "warn")
                self.win.add("Text eingeben (Ende mit '.' auf einer eigenen Zeile):", "info")
            else:
                self.system(f"Subject: {c.subject}")
                self.system("Enter the text, end with '.'.")
            return
        if c.stage == "body":
            if line.strip() == ".":
                self.finish_mail()
            else:
                c.body.append(line)
                self.win.add(f"  {line}", "mail")

    def cancel_mode(self) -> None:
        with self._input_lock:
            self._cancel_mode_locked()

    def _cancel_mode_locked(self) -> None:
        if self.web_pw_active() and self.web_pw_cancel():
            return
        if self.bbs_pw_active() and self.bbs_pw_cancel():
            return
        win = self._dialog_window if self._ui_mode in DIALOG_MODES and self._dialog_window is not None else self.win
        port = self.window_port(win)
        slot = self._window_slot(win)
        prev = getattr(self._local, "in_submit", False)
        self._local.in_submit = True
        try:
            with self.port_context(port, slot):
                if self.mode == "compose":
                    back = self.compose.return_mode if self.compose else ""
                    self.compose = None
                    self.mode = self._rest_mode(back)
                    if back == "bbs":
                        self.win.clear_view()
                        self.open_bbs()
                        self.win.set_event("Mail verworfen.", "warn")
                    else:
                        self.system("Mail discarded.", "warn")
                elif self.mode == "bbs":
                    self.mode = self._rest_mode(self.bbs_return_mode)
                    self.system("BBS left.")
                elif self._box_window_active():
                    self.close_box()
        finally:
            self._local.in_submit = prev

    def finish_mail(self) -> None:
        c = self.compose
        if not c:
            self.mode = self._rest_mode()
            return
        if c.internet:
            self._mailgw_finish_compose(c)
            return
        body = "\n".join(c.body)
        via = ""
        if c.reply_to:
            orig = self.store.get(c.reply_to)
            # Antwort an einen Absender, der ueber eine Weiterleitungsstation
            # kam: Rueckweg merken (wird genutzt, wenn er nicht direkt
            # erreichbar ist).
            if orig and orig.via and orig.from_call.split("-")[0] == \
                    c.to_call.upper().split("-")[0]:
                via = orig.via
        msg = self.store.queue_outgoing(
            self.cfg.base_call, c.to_call, c.subject, body, via=via
        )
        local_mail = self._is_local_mail_target(c.to_call)
        local_delivered = self._deliver_local_mail(msg) if local_mail else False
        in_bbs = (c.return_mode == "bbs")
        if in_bbs:
            self.win.clear_view()
            self.mode = "bbs"
            self.compose = None
            self.open_bbs()
            if local_mail:
                self.win.set_event(
                    f"Mail #{msg.id} an {c.to_call} "
                    + ("im eigenen Postfach gespeichert." if local_delivered
                       else "fuer lokale Zustellung vorgemerkt."), "ok")
            else:
                self.win.set_event(
                    f"Mail #{msg.id} an {c.to_call} gespeichert ({self.store.count_pending()} in Warteschlange)",
                    "ok"
                )
        else:
            if via:
                self.system(f"Reply to {c.to_call}: return path via {via}, if "
                            f"{c.to_call} is not reachable directly.", "info")
            if local_mail:
                self.system(f"Mail #{msg.id} to {c.to_call} "
                            + ("delivered to own inbox." if local_delivered
                               else "saved for local delivery."))
            else:
                self.system(f"Mail #{msg.id} to {c.to_call} saved "
                            f"({self.store.count_pending()} in the queue).")
            self.mode = self._rest_mode(c.return_mode)
            self.compose = None
        if c.reply_to:
            self.store.mark_read(c.reply_to)
        if local_mail:
            return
        # Die Wegwahl gehoert ausschliesslich in _check_pending_mail (bzw.
        # den Dispatcher).  Hier nur die voraussichtliche Wahl ueber alle
        # Ports melden und anstossen; nie direkt eine MeshCom-DM senden.
        fwd = self._forced_relay(msg)
        multi = len(self._usable_ports()) > 1
        if fwd:
            hf_fwd = self._relay_hf_call(fwd, forwarder=True)
            ports = self._radio_candidates(hf_fwd)
            step = self._radio_step(hf_fwd, True)
            if step == mailroute.TRY and ports:
                where = f" on {ports[0].name}" if multi else ""
                if not in_bbs:
                    self.system(f"Mail goes via the mailforwarder {fwd} (heard{where}) - "
                                f"handover started.")
                elif self.log:
                    self.log.info("Mail goes via the mailforwarder %s (heard%s) - handover started.", fwd, where)
                self.dispatcher.schedule("@" + hf_fwd)
            elif step != mailroute.NO:
                if not in_bbs:
                    self.system(f"Mail goes via the mailforwarder {fwd}; calling it on "
                                f"radio.")
                elif self.log:
                    self.log.info("Mail goes via the mailforwarder %s; calling it on radio.", fwd)
                self._check_pending_mail()
            elif self._forwarder_route() == "mesh":
                if not in_bbs:
                    self.system(f"Mail goes via the mailforwarder {fwd}; handover via "
                                f"MeshCom started.")
                elif self.log:
                    self.log.info("Mail goes via the mailforwarder %s; handover via MeshCom started.", fwd)
                self._check_pending_mail()
            else:
                if not in_bbs:
                    self.system(f"Mail goes via the mailforwarder {fwd}; handover as soon as "
                                f"{fwd} is heard on a radio port or in the MeshCom stream.")
                elif self.log:
                    self.log.info("Mail goes via the mailforwarder %s; handover as soon as heard...", fwd)
        else:
            if not self.hub_mode() and not self._usable_ports():
                # Ohne Mailforwarder und ohne Funk/HAMNET bleibt die Post einer
                # normalen Station lokal liegen (kein eigener MeshCom-Versand).
                if not in_bbs:
                    self.system("No mailforwarder configured ([smtp] mailforwarder) - "
                                "mail stays in the queue.", "warn")
                elif self.log:
                    self.log.info("No mailforwarder configured - mail stays in the queue.")
                if not in_bbs:
                    self._mesh_too_long_hint(msg)
                return
            is_fwd = self._is_forwarder_mail(msg)
            target_hf = self._relay_hf_call(c.to_call, forwarder=is_fwd)
            always = (not self.cfg.getbool("smtp", "require_mheard", True)) or is_fwd
            ports = self._radio_candidates(
                target_hf, self.cfg.getint("smtp", "mheard_max_age", 960))
            step = self._radio_step(target_hf, always)
            if ports and step == mailroute.TRY:
                cands = self.mheard.candidates(
                    target_hf, self.cfg.getint("smtp", "mheard_max_age", 960))
                heard = cands[0] if cands else target_hf
                if not in_bbs:
                    if multi:
                        self.system(f"{heard} is heard on {ports[0].name} - "
                                    f"SMTP delivery started.")
                    else:
                        self.system(f"{heard} is heard - SMTP delivery started.")
                elif self.log:
                    self.log.info("%s is heard - SMTP delivery started.", heard)
                self.dispatcher.schedule(c.to_call)
            elif step != mailroute.NO:
                if not in_bbs:
                    self.system(f"{c.to_call} was heard earlier - calling on radio, MeshCom "
                                f"only if that fails.")
                elif self.log:
                    self.log.info("%s was heard earlier - calling on radio...", c.to_call)
                self._check_pending_mail()
            elif self.hub_mode() and self._mesh_heard(c.to_call):
                if not in_bbs:
                    self.system(f"{c.to_call} is in the MeshCom stream - pickup started.")
                elif self.log:
                    self.log.info("%s is in the MeshCom stream - pickup started.", c.to_call)
                self._check_pending_mail()
            else:
                if not in_bbs:
                    mesh_hint = (" or is heard in the MeshCom stream."
                                 if self.hub_mode() and self.meshcom else ".")
                    self.system(f"Delivery as soon as {c.to_call} appears in MHeard{mesh_hint}")
                elif self.log:
                    self.log.info("Delivery as soon as %s appears in MHeard...", c.to_call)
            if not ports and not in_bbs:
                self._mesh_too_long_hint(msg)

    def _mesh_pickup_limit(self) -> int:
        """Hoechstens so viele MeshCom-Zeilen je Mail bei ``m?`` (0 = alle)."""
        return max(0, self.cfg.getint("meshcom", "pickup_max_lines", 6))

    def _mesh_short_hint_text(self, limit: int, budget: int) -> str:
        """Kurzer englischer Hinweis bei gekuerzten MeshCom-Mails (``budget``
        Bytes fuer den reinen Text ohne Praefix); liefert die lange Fassung,
        sonst die kuerzere, notfalls weiter gekuerzt (leer, wenn nichts
        passt)."""
        long = (f"[shortened: MeshCom max is {limit} lines. For the full mail "
                f"use GNOS-NG (radio/HAMNET)]")
        short = f"[shortened: MeshCom max is {limit} lines - use GNOS-NG]"
        text = long if len(long.encode("utf-8")) <= budget else short
        while text and len(text.encode("utf-8")) > budget:
            text = text[:-1]
        return text

    def _mesh_short_hint_lines(self, limit: int) -> list[str]:
        """Hinweiszeile (inkl. Praefix) fuer gekuerzte MeshCom-Mails, ueber
        ``_mesh_lines`` gebaut; bei Ueberlaenge die kuerzere Fassung, sonst
        leer."""
        long = (f"[shortened: MeshCom max is {limit} lines. For the full mail "
                f"use GNOS-NG (radio/HAMNET)]")
        short = f"[shortened: MeshCom max is {limit} lines - use GNOS-NG]"
        for text in (long, short):
            try:
                lines = self._mesh_lines(text)
            except ValueError:
                continue
            if len(lines) == 1:
                return lines
        return []

    def _mesh_too_long_hint_lines(self, shown: int, total: int,
                                  limit: int) -> list[str]:
        """Hinweis beim ``m?``-Pfad: 'mail too long for MeshCom (...)' plus
        Maximum/Hinweis auf GNOS-NG; bei Ueberlaenge die kuerzere Fassung."""
        long = (f"mail too long for MeshCom ({shown} of {total} lines) - max is "
                f"{limit} lines, use GNOS-NG for the full mail")
        short = (f"mail too long for MeshCom ({shown} of {total} lines) - max is "
                 f"{limit} lines, use GNOS-NG")
        for text in (long, short):
            try:
                lines = self._mesh_lines(text)
            except ValueError:
                continue
            if len(lines) == 1:
                return lines
        return []

    def _mesh_compose_hint(self) -> None:
        """Beim Beginn einer Mail (``m``): was MeshCom uebertragen kann."""
        limit = self._mesh_pickup_limit()
        if self.meshcom and limit:
            self.system(f"Note: via MeshCom at most {limit} lines of "
                        f"{self._mesh_max_bytes()} bytes are transferred (sender and "
                        f"subject included).", "info")

    def _mesh_too_long_hint(self, msg: Message) -> None:
        """Beim Schreiben: geht die Mail ueber MeshCom, kommt nur der Anfang an."""
        limit = self._mesh_pickup_limit()
        if not self.meshcom or not limit:
            return
        total = len(self._mesh_mail_lines(msg))
        if total > limit:
            self.system(f"Note: via MeshCom {msg.to_call} gets only the first {limit} "
                        f"of {total} lines, then 'mail too long for MeshCom'. Only "
                        f"radio delivers the whole mail.", "warn")

    def open_bbs(self) -> None:
        if self._dialog_blocks_new():
            return
        if self.mode != "bbs":
            self.bbs_return_mode = self._dialog_origin()
        self.mode = "bbs"
        self.bbs_list = self.store.list_inbox()
        self.win.add("=== BBS / Mailbox ===", "info")
        self.bbs_print_list()
        self.win.add("l list | r N read | a N answer | w N forward | m [CALL] mail | mi ADDRESS internet | d N|* delete | q quit", "info")

    def bbs_print_list(self) -> None:
        if not self.bbs_list:
            self.win.add("No messages.", "info")
            return
        for i, msg in enumerate(self.bbs_list, 1):
            flag = "N" if msg.is_unread else " "
            when = time.strftime("%d.%m.%y %H:%M", time.localtime(msg.created))
            tag = "ok" if msg.is_unread else "info"
            self.win.add(
                f"{i:2d} {flag} {msg.from_call:<8} {when}  {msg.subject[:40]}",
                tag,
            )

    def bbs_input(self, line: str) -> None:
        parts = line.strip().split()
        if not parts:
            return
        cmd = parts[0].lower()
        if cmd == "q":
            # Waehrend der BBS kann der Partner einen Mesh-Kanal im aktiven
            # Fenster oeffnen; dann darf "q" den eingegangenen Chat nicht
            # loeschen.  Ausserdem gilt [ui] clear_on_command; in der
            # Vollansicht bleibt ein offener HF-Chat stehen.
            self._clean_workspace()
            self.mode = self._rest_mode(self.bbs_return_mode)
            self.system("BBS left.")
            return
        self.win.ensure_sep()
        if cmd in ("l", "list"):
            self.bbs_list = self.store.list_inbox()
            self.bbs_print_list()
            return
        if cmd in ("r", "read") and len(parts) > 1:
            self.bbs_read(parts[1])
            return
        if cmd in ("a", "answer", "reply") and len(parts) > 1:
            self.bbs_reply(parts[1])
            return
        if cmd in ("w", "fwd", "forward") and len(parts) > 1:
            self.bbs_forward(parts[1])
            return
        if cmd in ("m", "mail", "send", "sp"):
            target = " ".join(parts[1:])
            self.cmd_mail(target)
            return
        if cmd == "mi":
            self.cmd_mi(" ".join(parts[1:]))
            return
        if cmd == "d" and len(parts) > 1:
            self.bbs_delete(parts[1:])
            return
        if cmd in ("h", "help", "?"):
            self.win.add("l list | r N read | a N answer | w N forward | m [CALL] mail | mi ADDRESS internet | d N|* delete | q quit", "info")
            return
        self.win.add("Unknown. l, r N, a N, w N, m [CALL], mi ADDRESS, d N|*, q", "warn")

    def _bbs_get(self, index: str) -> Optional[Message]:
        try:
            n = int(index)
            return self.bbs_list[n - 1]
        except (ValueError, IndexError):
            self.system("Invalid message number.", "warn")
            return None

    def bbs_read(self, index: str) -> None:
        msg = self._bbs_get(index)
        if not msg:
            return
        self.win.add(f"--- Mail #{msg.id} ---", "info")
        self.win.add(f"From   : {msg.from_call}", "tx")
        if msg.via:
            self.win.add(f"Via    : {msg.via} (replies go that way if "
                         f"{msg.from_call} is not reachable directly)", "info")
        self.win.add(f"To     : {msg.to_call}", "tx")
        self.win.add(f"Date   : {time.strftime('%d.%m.%Y %H:%M', time.localtime(msg.created))}", "info")
        self.win.add(f"Subject: {msg.subject}", "warn")
        for line in msg.body.splitlines() or [""]:
            self.win.add(f"  {line}", "info")
        self.store.mark_read(msg.id)

    def _is_hamnet_bbs_mail(self, msg: Message) -> bool:
        """Erkennt, ob eine eingegangene Mail ueber eine HAMNET-Mailbox (S&F) kam."""
        if (getattr(msg, "origin", "") or "").strip().lower() == "hamnet_bbs":
            return True
        body = getattr(msg, "body", "") or ""
        for raw_line in body.splitlines()[:12]:
            line = raw_line.strip()
            if not line:
                break
            low = line.lower()
            if low.startswith(("from:", "reply-to:", "to:")) and "@" in line:
                return True
            if line.startswith("R:") and "@" in line:
                return True
        return False

    def reply_target(self, msg: Message) -> str:
        """Empfaenger einer Antwort: bei HAMNET-BBS-Mail CALL@BBS, sonst Absender."""
        target = (msg.from_call or "").strip().upper()
        if "@" in target:
            return target
        if self._is_hamnet_bbs_mail(msg) and getattr(self.cfg, "bbs_enabled", False):
            bbs_call = ""
            if hasattr(self, "_bbs_telnet_call"):
                bbs_call = (self._bbs_telnet_call() or "").strip().upper()
            if not bbs_call:
                bbs_call = (getattr(self.cfg, "bbs_call", "") or "").strip().upper()
            if bbs_call:
                return f"{target.split('-', 1)[0]}@{bbs_call}"
        if "-" not in target:
            entry = self.mheard.get(target)
            if entry and entry.station:
                target = entry.station
        return target

    def bbs_reply(self, index: str) -> None:
        msg = self._bbs_get(index)
        if not msg:
            return
        target = self.reply_target(msg)
        self.compose = ComposeState(
            stage="body",
            to_call=target,
            subject=f"Re: {msg.subject}",
            reply_to=msg.id,
            return_mode=self._dialog_origin(),
        )
        self.mode = "compose"
        self.win.clear_view()
        self.win.add("=== Neue Mail (Abbruch mit Strg-C) ===", "info")
        self.win.add(f"Antwort an: {target}", "tx")
        self.win.add(f"Betreff   : {self.compose.subject}", "warn")
        self.win.add("Text eingeben (Ende mit '.' auf einer eigenen Zeile):", "info")

    def bbs_forward(self, index: str) -> None:
        """``w N``: Mail an ein anderes Rufzeichen weiterleiten."""
        msg = self._bbs_get(index)
        if not msg:
            return
        from .mail_attachment import unpack
        body, attachment = unpack(msg.body or "")
        subject = (msg.subject or "").strip()
        if not re.match(r"^(?:fwd|wg)\s*:", subject, re.I):
            subject = f"Fwd: {subject}" if subject else "Fwd:"
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(msg.created))
        lines = [
            "", "", "----- Weitergeleitete Nachricht -----",
            f"Von: {msg.from_call}", f"An: {msg.to_call}",
            f"Datum: {when}", f"Betreff: {msg.subject or '(kein Betreff)'}", "",
        ] + body.splitlines()
        if attachment is not None:
            lines.append(f"[Anhang nicht uebernommen: {attachment['name']} "
                         f"({attachment['size']} B)]")
        self.compose = ComposeState(
            stage="to", subject=subject[:200], body=lines,
            prefilled=True, return_mode=self._dialog_origin(),
        )
        self.mode = "compose"
        self.win.clear_view()
        self.win.add("=== Neue Mail (Abbruch mit Strg-C) ===", "info")
        self.win.add("Weiterleiten an (Rufzeichen):", "info")

    def bbs_delete(self, indexes) -> None:
        """``d N [N ...]`` oder ``d *`` / ``d all`` (alle Mails der Liste)."""
        if isinstance(indexes, str):
            indexes = [indexes]
        if len(indexes) == 1 and indexes[0].lower() in ("*", "all"):
            msgs = list(self.bbs_list)
            if not msgs:
                self.win.add("No messages.", "info")
                return
        else:
            msgs = []
            for index in indexes:
                msg = self._bbs_get(index)
                if not msg:
                    return          # nichts loeschen, wenn eine Nummer falsch ist
                if msg not in msgs:
                    msgs.append(msg)
        for msg in msgs:
            self.store.delete(msg.id)
        if len(msgs) == 1:
            self.win.add(f"Mail #{msgs[0].id} deleted.", "info")
        else:
            self.win.add(f"{len(msgs)} mails deleted.", "info")
        self.bbs_list = self.store.list_inbox()

    # -- Netz/Anzeige ---------------------------------------------------
    def cmd_mheard(self) -> None:
        entries = self.mheard.snapshot()
        if not entries:
            self.system("MHeard: no stations heard.", "info")
            return
        # Titel in einer eigenen Zeile; Kopf und Zeilen beginnen in derselben
        # Spalte (frueher stand "MHeard" in der sonst leeren ersten Spalte,
        # der Kopf war dadurch gegen die Daten versetzt).
        self.win.add(f"MHeard ({len(entries)} stations)", "info")
        self.win.add(f"{'Call':<10} {'Port':<5} {'Last':<8} "
                     f"{'Age':>6} {'Frames':>6}  {'Type':<5} {'gnos':<8}", "info")
        for e in entries:
            # Derselbe Zeitstempel wie in der Wegwahl: ``last_heard`` fuer den
            # zuletzt gehoerten Port, ``ports`` fuer die anderen.
            age = time.time() - e.heard_at(e.port)
            last = now_hms() if age < 1 else ""
            ver_str = f"v{e.version}" if e.version else ""
            self.win.add(
                f"{e.station:<10} {(e.port or '-'):<5} {last:<8} "
                f"{human_age(age):>6} {e.count:>6}  {e.last_type:<5} {ver_str}",
                "info",
            )

    def cmd_bcclear(self) -> None:
        """Alle Broadcasts lokal loeschen (Fenster und broadcasts.json)."""
        with self._bc_lock:
            n = len(self.broadcasts)
            self.broadcasts.clear()
        self._rebuild_broadcasts()
        self._save_broadcasts()
        msg = f"Broadcasts cleared ({n} removed)."
        self.windows[2].set_event(msg, "info")
        if self.win is not self.windows[2]:
            self.system(msg, "info")

    def cmd_mhclear(self) -> None:
        """MHeard-Tabelle leeren und auf Platte speichern."""
        n = self.mheard.clear()
        try:
            self.mheard.save(self.mheard_path)
        except Exception:
            pass
        self._refresh_mheard()
        msg = f"MHeard cleared ({n} station(s) removed)."
        if self.win.transport == "mheard":
            self.win.set_event(msg, "info")
        else:
            self.system(msg, "info")

    def cmd_monitor(self, args: list[str]) -> None:
        if not args:
            self.monitor_enabled = not self.monitor_enabled
        elif args[0].lower() in ("on", "1", "yes"):
            self.monitor_enabled = True
        elif args[0].lower() in ("off", "0", "no"):
            self.monitor_enabled = False
        elif args[0].lower() == "clear":
            self.monitor.clear()
            return
        self.system(f"Monitor {'on' if self.monitor_enabled else 'off'}.")

    def cmd_fake(self, args: list[str]) -> None:
        was = self.fake_enabled
        if args and args[0].lower() in ("on", "1", "yes"):
            self.fake_enabled = True
        elif args and args[0].lower() in ("off", "0", "no"):
            self.fake_enabled = False
        else:
            self.fake_enabled = not self.fake_enabled
        self.system(f"Fake traffic {'on' if self.fake_enabled else 'off'}.")
        if self.fake_enabled and not was:
            # Sofort sichtbar werden, nicht erst nach dem naechsten Intervall.
            for _ in range(2):
                self._emit_fake_frame()
            if not self.monitor_enabled:
                self.system("Monitor is off - 'monitor on' to show it.", "info")

    def cmd_window(self, args: list[str]) -> None:
        if not args:
            for w in self.visible_windows():
                mark = "*" if w is self.win else " "
                self.win.add(f"{mark}{self.window_number(w)}: {w.display_title}", "info")
            return
        try:
            n = int(args[0])
        except ValueError:
            return
        self.select_window(n)

    def cmd_status(self) -> None:
        link = self.link
        self.win.add(
            f"Status: {self.cfg.local_call} | Link: "
            f"{link.state if link else 'n/a'} | "
            f"Peer: {link.peer_call if link else '-'} | "
            f"TX/RX: {link.tx_frames if link else 0}/{link.rx_frames if link else 0} | "
            f"mail unread: {self.store.count_unread()} | "
            f"queue: {self.store.count_pending()} | "
            f"mode: {self.mode}",
            "info",
        )
        if self.mailgw is not None:
            reason = self.mailgw.disabled_reason
            self.win.add(f"Internet mail gateway: {'active' if not reason else 'OFF - ' + reason}"
                         f" | queue {len(self.mailgw.queue.pending())} (mi status)",
                         "info" if not reason else "warn")
        for name, port in self.ports.items():
            flags = "busy" if any(s.busy for s in port.slots) else "free"
            if not getattr(port, "running", False):
                flags += ", stopped"
            active = port.active_links()
            if active:
                peers = ", ".join((l.peer_call or "?") for l in active)
                link_info = f"links {len(active)}/{port.max_links}: {peers}"
            else:
                link_info = f"links 0/{port.max_links}"
            self.win.add(
                f"Port {name}: modem {port.modem_text()} | {link_info} | "
                f"{flags} | DCD: {port.dcd_status()}",
                "info",
            )
        if self.pending_invite:
            self.win.add(f"Convers invitation: {self.pending_invite.channel} "
                         f"(:join | :no)", "info")
        elif self.pending_dm:
            self.win.add(f"MeshCom DM from {self.pending_dm.get('call')} "
                         f"({self.pending_dm.get('count', 1)}): yes | no", "info")
        elif self.convers:
            self.win.add(f"Convers: {self.convers.channel} "
                         f"({', '.join(sorted(self.convers.members))})"
                         + (f" | bridge {self.bridge_channel}"
                            if self.bridge_channel else ""), "info")
        self.win.add(f"Web: {self.web_status_text()}", "info")
        self.win.add(f"MHeard: {len(self.mheard)} stations | "
                     f"monitor: {'on' if self.monitor_enabled else 'off'} | "
                     f"fake: {'on' if self.fake_enabled else 'off'}", "info")
        if self.mesh_presence is not None:
            for line in self.mesh_presence.summary():
                self.win.add(f"MeshCom server list: {line}", "info")
        telemetry = self.transport_telemetry()
        if telemetry:
            self.win.add(f"Transport: {telemetry}", "info")
        event = self.win.event
        if event:
            detail = f" | {event['detail']}" if event.get("detail") else ""
            self.win.add(f"Last event: {event['text']}{detail}", "info")
        if self.convers:
            self.win.add(f"Convers: {self.convers.channel} as {self.convers.nick} "
                         f"({', '.join(sorted(self.convers.members)) or '-'})", "info")

    def cmd_ports(self) -> None:
        """Eine Zeile je Funk-Port (RadioPort.status_text())."""
        for port in self.ports.values():
            self.win.add(port.status_text(), "info")

    def _persist_port_active(self, name: str, enabled: bool) -> None:
        """Schaltzustand eines Ports in ``[ports] active`` dauerhaft ablegen.

        Damit bleibt ein per ``port <name> off`` gestoppter Port auch nach
        einem Neustart aus, bis er manuell wieder eingeschaltet wird.
        """
        try:
            active_raw = (self.cfg.get("ports", "active", "") or "").strip()
            if active_raw:
                names = [n.strip().lower() for n in active_raw.split(",")
                         if n.strip()]
            else:
                # Altmodus (ohne [ports] active): die geladenen Ports sind aktiv.
                names = [p.name for p in self.ports.values()]
            if enabled:
                if name not in names:
                    names.append(name)
            else:
                names = [n for n in names if n != name]
            self.cfg.set("ports", "active", ", ".join(names))
            default = (self.cfg.get("ports", "default", "") or "").strip().lower()
            if not enabled and default == name and names:
                self.cfg.set("ports", "default", names[0])
            self.cfg.save()
        except Exception as exc:
            if getattr(self, "log", None):
                self.log.warning("port active state not saved: %s", exc)
            self.system(f"Port {name}: state could not be saved.", "warn")

    def cmd_port(self, args: list[str]) -> None:
        """``port <name> on|off``: Port im Betrieb starten/stoppen.

        Der Zustand wird in ``[ports] active`` gespeichert und bleibt damit
        ueber einen Neustart erhalten, bis man den Port wieder einschaltet.
        """
        if len(args) < 2:
            self.system("Usage: port <name> on|off", "warn")
            return
        name = args[0].strip().lower()
        action = args[1].strip().lower()
        port = self.ports.get(name)
        configured = name in self.cfg.configured_port_names()
        if port is None and not (configured and action in ("on", "start")):
            known = list(dict.fromkeys(
                list(self.ports) + self.cfg.configured_port_names()))
            self.system(f"Unknown port '{name}'. Known: "
                        f"{', '.join(known)}", "warn")
            return
        running = [p for p in self.ports.values()
                   if getattr(p, "running", False)]
        if action in ("off", "stop"):
            if not getattr(port, "running", False):
                self.system(f"Port {name} is already stopped.", "info")
                return
            if len(running) <= 1:
                self.system(f"Port {name} is the only active port and cannot "
                            f"be stopped.", "warn")
                return
            pending = 0
            transfer = False
            any_busy = False
            for slot in port.slots:
                link = slot.link
                if link is not None and hasattr(link, "pending_frames"):
                    try:
                        pending += int(link.pending_frames())
                    except Exception:
                        pass
                session = slot.session
                if session is not None:
                    transfer = transfer or bool(
                        session.file_sender is not None
                        or (session.file_receiver is not None
                            and session.file_receiver.ids()))
                any_busy = any_busy or bool(slot.busy)
            if any_busy or pending > 0 or transfer:
                reason = ("a connection/send is running" if any_busy or pending
                          else "a file transfer is running")
                self.system(f"Port {name} not stopped: {reason}.", "warn")
                return
            with self.port_context(port):
                port.stop()
            self._refresh_port_prefixes()
            self._persist_port_active(name, False)
            self.system(f"Port {name} stopped (stays off after restart).", "info")
            return
        if action in ("on", "start"):
            if port is not None and getattr(port, "running", False):
                self.system(f"Port {name} is already running.", "info")
                return
            added = False
            if port is None:
                try:
                    pcfg = self.cfg.port_config(name)
                    port = build_port(self, pcfg)
                except Exception as exc:
                    self.system(f"Port {name} not started: {exc}", "warn")
                    return
            own_endpoints = set(self._modem_endpoints(port.cfg))
            for other in running:
                if other is port:
                    continue
                clash = own_endpoints & set(self._modem_endpoints(other.cfg))
                if clash:
                    endpoint = sorted(clash)[0]
                    self.system(
                        f"Port {name} not started: modem endpoint "
                        f"{endpoint[0]}:{endpoint[1]} is used by port "
                        f"{other.name}.", "warn")
                    return
            if port.name not in self.ports:
                if getattr(port, "session", None) is None:
                    port.session = Session()
                self._prepare_session(port)
                port.disconnected_event.set()
                self.ports[port.name] = port
                added = True
            try:
                with self.port_context(port):
                    if port.cfg.modem == "mercury":
                        self._autostart_mercury()
                    port.start()
            except Exception as exc:
                if added:
                    self.ports.pop(port.name, None)
                self.system(f"Port {name} not started: {exc}", "warn")
                return
            self._refresh_port_prefixes()
            self._persist_port_active(name, True)
            self.system(f"Port {name} started.", "info")
            return
        self.system("Usage: port <name> on|off", "warn")

    def cmd_modem(self, args: list[str]) -> None:
        """``modem [<port>] auto|mercury|direwolf`` (CAT-Automatik, Phase 4)."""
        auto_ports = [p for p in self.ports.values()
                      if p.cfg.modem == "auto"]
        if not args:
            # Ohne Argument den Zustand zeigen (Automatik oder fest).
            for port in auto_ports or [self._ctx_port()]:
                self.system(port.cat_state_text(), "info")
            return
        mode = args[-1].strip().lower()
        if len(args) == 1:
            if len(auto_ports) != 1:
                self.system("Usage: modem <port> auto|mercury|direwolf "
                            "(or give the mode when exactly one auto port "
                            "exists).", "warn")
                return
            port = auto_ports[0]
        else:
            name = args[0].strip().lower()
            port = self.ports.get(name)
            if port is None:
                self.system(f"Unknown port '{name}'. Known: "
                            f"{', '.join(self.ports)}", "warn")
                return
            if len(args) > 2:
                self.system("Usage: modem [<port>] auto|mercury|direwolf",
                            "warn")
                return
        if mode not in ("auto", "mercury", "direwolf"):
            self.system("Usage: modem [<port>] auto|mercury|direwolf", "warn")
            return
        if port.cfg.modem != "auto":
            self.system(f"Port {port.name} has a fixed modem ({port.modem}); "
                        f"CAT automation needs 'modem = auto' in the "
                        f"configuration.", "warn")
            return
        forced = port.forced_modem()
        if forced and mode != forced:
            label = "ax25" if forced == "direwolf" else forced
            self.system(f"Port {port.name}: locked to {forced} by the start "
                        f"parameter --modem {label}; restart gnos without "
                        f"it to switch.", "warn")
            return
        port.set_cat_mode(mode)
        self.system(port.cat_state_text(), "info")

    def cmd_meshlist(self, args: list[str]) -> None:
        pres = self.mesh_presence
        if pres is None:
            self.system("MeshCom server lists not active on this station.", "warn")
            return
        for line in pres.summary():
            self.win.add(f"Server list: {line}", "info")
        if args:
            call = args[0].upper()
            hit = pres.last_seen(call, 10 ** 9)
            limit = self.cfg.getint("meshcom", "presence_max_age", 3600)
            if hit is None:
                self.win.add(f"{call}: in no server list", "info")
            else:
                age = int(time.time() - hit[1])
                state = "active" if age <= limit else "not active"
                self.win.add(f"{hit[0]}: last seen {age // 60} min ago ({hit[2]}) – "
                             f"{state} (limit {limit // 60} min)", "info")

    def cmd_set(self, args: list[str]) -> None:
        from .config import CALLSIGN_KEYS, is_valid_callsign

        # Fruehere Schalter zur Mail-SSID: erklaeren statt "unbekannt".
        gone = next((n for n in ("smtp_ssid", "radio_single_call")
                     if args and args[0].lower() in (n, f"station.{n}")), None)
        if gone:
            self.system(f"{gone} is no longer a setting: mail always uses "
                        f"<callsign>-{SMTP_SSID}.", "warn")
            return
        if len(args) < 2:
            self.system("Usage: set <parameter> <value>", "warn")
            return
        name, value = args[0], " ".join(args[1:])
        section = key = ""
        # Komfort: "set fake traffic yes" -> fake_traffic=yes,
        # "set mercury host ..." -> mercury_host=...
        if len(args) >= 3:
            combined = f"{args[0]}_{args[1]}"
            try:
                section, key = self.cfg.resolve_key(combined)
                name, value = combined, " ".join(args[2:])
            except KeyError:
                pass
        if not key:
            try:
                section, key = self.cfg.resolve_key(name)
            except KeyError:
                self.system(f"Unknown parameter: {name}", "warn")
                self.system(
                    "Known: callsign, ssid, hostname, mercury_host, "
                    "mercury_port, smtp_gateway, mailforwarder, fake_traffic, monitor, "
                    "monitor_height; or section.key (e.g. ui.fake_traffic).",
                    "info",
                )
                self.system("Quick switches: 'fake on|off', 'monitor on|off'.", "info")
                return
        radio_calls = (("station", "callsign"), ("bbs", "callsign"),
                       ("convers", "room_callsign"))
        if (((section, key) in radio_calls and self.cfg.uses_mail_ssid(value))
                or (section == "station" and key == "ssid"
                    and value.strip().isdigit() and int(value) == SMTP_SSID)):
            self.system(f"SSID {SMTP_SSID} is reserved for mail - choose another "
                        f"one for {section}.{key}.", "warn")
            return
        if (section, key) in CALLSIGN_KEYS:
            allow_mesh = CALLSIGN_KEYS[(section, key)]
            cleaned = value.strip().upper()
            if not cleaned and (section, key) == ("station", "callsign"):
                self.system("Invalid callsign: station.callsign must not be empty.", "warn")
                return
            if (cleaned and (section, key) in (("bbs", "callsign"),
                                               ("convers", "room_callsign"))
                    and self.cfg.getbool("ax25", "chat_base_alias", True)):
                try:
                    if ax25.parse_call(cleaned) == ax25.parse_call(self.cfg.base_call):
                        self.system(
                            f"The station base callsign (SSID 0) is reserved for "
                            f"1:1 chat - choose another address for {section}.{key}.",
                            "warn")
                        return
                except ValueError:
                    pass
            if cleaned and not is_valid_callsign(cleaned, allow_mesh_ssid=allow_mesh):
                self.system(
                    f"Invalid callsign for {section}.{key}: {value} "
                    f"(must contain letters and a digit, e.g. DL1ABC-1)",
                    "warn",
                )
                return
            value = cleaned
        if key == "ssid" and section == "station":
            try:
                num = int(value.strip())
                if not 0 <= num <= 15:
                    raise ValueError
            except ValueError:
                self.system(f"Invalid SSID for {section}.{key}: {value} (0..15)", "warn")
                return
            value = str(num)
        if key in ("fake_traffic", "monitor"):
            if value.strip().lower() not in ("yes", "no", "on", "off", "1", "0", "true", "false"):
                self.system(f"Invalid value for {key}: {value} (yes/no)", "warn")
                return
        if section == "web" and key == "session_minutes":
            from .web.auth import MAX_SESSION_MINUTES, MIN_SESSION_MINUTES, normalize_session_minutes
            try:
                num = int(value.strip())
            except ValueError:
                self.system(
                    f"Invalid value for web.session_minutes: {value} "
                    f"({MIN_SESSION_MINUTES}..{MAX_SESSION_MINUTES})",
                    "warn",
                )
                return
            mins = normalize_session_minutes(num, log=self.log)
            value = str(mins)
        limits = {("images", "retention_days"): (1, 365),
                  ("bbs", "sevenplus_max_kb"): (30, 10240)}
        if (section, key) in limits:
            lo, hi = limits[(section, key)]
            try:
                number = int(value)
                if not lo <= number <= hi:
                    raise ValueError
            except ValueError:
                self.system(f"Invalid value for {section}.{key}: {value} ({lo}..{hi})", "warn")
                return
        if section == "web" and key == "theme" and value not in ("auto", "light", "dark"):
            self.system("Invalid web theme (auto/light/dark).", "warn")
            return
        try:
            with self.cfg.transaction():
                self.cfg.set(section, key, value)
                self.cfg.save()
        except OSError as exc:
            self.system(f"Could not save the configuration: {exc}", "warn")
            return
        self.system(f"{section}.{key} = {value} saved.")
        if section == "web" and key == "session_minutes" and self.web is not None:
            self.web.sessions.set_minutes(int(value), log=self.log)
        if key in ("callsign", "ssid", "host", "port"):
            self.system("The change takes effect after a restart.", "warn")
        if key == "monitor_height":
            self.monitor_height = self.cfg.getint("ui", "monitor_height", 10)
        if key == "monitor":
            self.monitor_enabled = self.cfg.getbool("ui", "monitor", True)
        if key == "fake_traffic":
            was = self.fake_enabled
            self.fake_enabled = self.cfg.getbool("ui", "fake_traffic", True)
            if self.fake_enabled and not was:
                for _ in range(2):
                    self._emit_fake_frame()
                if not self.monitor_enabled:
                    self.system("Monitor is off - 'monitor on' to show it.", "info")

    def _beacon_text(self, text: str = "") -> str:
        # Portwert ([port:<name>] beacon_text) vor den alten [beacon]-Werten;
        # im Altbetrieb ist der Portwert bereits [beacon] text.
        port_text = (self._ctx_port().cfg.beacon_text or "").strip()
        return (text.strip()
                or port_text
                or self.cfg.get("beacon", "text")
                or self.cfg.get("ax25", "beacon_text")
                or f"{self.cfg.local_call} gnos-ng v{_gnos_version()} QRV Mail")

    # -- Ping -----------------------------------------------------------
    def cmd_ping(self, argstr: str) -> None:
        # Wie bei ``mail``: Die Gegenstelle ist nur dann als Ziel klar,
        # wenn die laufende Verbindung auch im aktiven Fenster liegt.  In
        # jedem anderen Fenster nach dem Rufzeichen fragen.
        target = argstr.strip().upper()
        if not target and self._link_in_active_window():
            target = (self.link.peer_call or "").upper()
        if not target:
            self.system("Ping: give the target callsign, e.g. 'ping DL4QB-2'.", "warn")
            return
        try:
            ax25.parse_call(target)
        except ValueError as exc:
            self.system(f"Ping: {exc}", "warn")
            return
        if self.ping_running:
            self.system("Ping is already running.", "warn")
            return
        port, slot = self._ping_slot(target)
        if port is None:
            return
        with self.port_context(port, slot):
            self.ping_running = True
            # Der Worker nimmt nur das Ziel; Port und Slot setzt der Wrapper
            # im neuen Thread (Tests ersetzen ``_ping_worker`` mit einem
            # Lambda, das genau ein Argument erwartet).
            self._ping_thread = threading.Thread(
                target=self._keep_origin_window(self._ping_in_port),
                args=(target, port, slot),
                name="ping", daemon=True)
            self._ping_thread.start()

    def _ping_slot(self, target: str) -> tuple:
        """Port und Slot fuer einen Ping an ``target``.

        Eine offene Verbindung zu ``target`` wird wiederverwendet: zuerst die
        im aktiven Fenster, dann ein exakter Treffer (volles Rufzeichen),
        dann das Grundrufzeichen.  Sonst der Routing-Port; auf einem
        AX.25-Port mit mehreren Links ein freier Slot.  ``(None, 0)``, wenn
        alle Links belegt sind (Meldung ist dann schon ausgegeben).
        """
        want = target.upper()
        base = want.split("-")[0]
        if self._link_in_active_window():
            peer = (getattr(self.link, "peer_call", "") or "").upper()
            if peer == want or peer.split("-")[0] == base:
                port = self._ctx_port()
                return port, self._window_slot()
        best = None
        for candidate in self._usable_ports():
            for slot in getattr(candidate, "slots", None) or []:
                link = slot.link
                if not (link and getattr(link, "connected", False)):
                    continue
                if getattr(slot.session, "box", None) is not None:
                    continue
                peer = (getattr(link, "peer_call", "") or "").upper()
                if peer == want:
                    return candidate, slot.index
                if best is None and peer.split("-")[0] == base:
                    best = (candidate, slot.index)
        if best is not None:
            return best
        port = self.route_port(target)
        if self._has_cap("vara", port) or len(getattr(port, "slots", [])) == 0:
            return port, 0
        primary = port.slots[0]
        if not getattr(primary, "busy", False) and not _port_link_active(primary.link):
            return port, 0
        if getattr(port, "max_links", 1) <= 1:
            # Ein Link je Port: wie bisher, der Worker meldet "channel busy".
            return port, 0
        slot = port.acquire_slot()
        if slot is None:
            self.system(f"Ping {target}: {port.name}: all {port.max_links} "
                        f"links busy (d <call> to free one).", "warn")
            return None, 0
        return port, slot.index

    def _ping_in_port(self, target: str, port: RadioPort, slot: int = 0) -> None:
        with self.port_context(port, slot):
            self._ping_worker(target)

    def _ping_worker(self, target: str, port: Optional[RadioPort] = None) -> None:
        # ``port`` bleibt als Schluesselwort fuer direkte Aufrufe erhalten.
        if port is not None:
            with self.port_context(port):
                return self._ping_worker(target)
        try:
            reused = False
            if self.link and self.link.connected:
                peer = (self.link.peer_call or "").upper()
                if peer.split("-")[0] == target.split("-")[0]:
                    reused = True
            if not reused:
                deadline = time.time() + 60
                while self.link_busy and time.time() < deadline and self.running:
                    time.sleep(0.5)
                if self.link_busy or not self.link:
                    self.system(f"Ping {target}: channel busy.", "warn")
                    return
                # DCD: vor dem eigenen Anruf auf freien Kanal warten.
                self._wait_dcd_or_report(self._ctx_port())
                self.link_busy = True
                self.link_purpose = "ping"
                self.call_aborted = False
                self.connected_event.clear()
                if not self.link.connect(target):
                    self.link_busy = False
                    self.link_purpose = "chat"
                    self.system(f"Ping {target}: connection failed.", "warn")
                    return
                if not self._wait_call(self.cfg.getint("smtp", "connect_timeout", 45)):
                    if self.call_aborted:
                        self.system(f"Ping {target}: aborted.", "info")
                    elif self._link_down():
                        self.system(f"Ping {target}: no answer.", "warn")
                    else:
                        self.system(f"Ping {target}: connection timeout.", "warn")
                    self.call_aborted = False
                    if self.link:
                        self.link.disconnect()
                    self.link_busy = False
                    self.link_purpose = "chat"
                    return
            self.ping_nonce = f"{int(time.time() * 1000)}"
            self.ping_ms = None
            self.ping_event.clear()
            start = time.monotonic()
            if not self.link.send_data(f"GNOS/1 PING {self.ping_nonce}\n".encode()):
                self.system(f"Ping {target}: sending failed.", "warn")
            elif not self._wait_pong(120):
                if self.call_aborted or not (self.link and self.link.connected):
                    self.system(f"Ping {target}: aborted (connection ended).", "info")
                else:
                    self.system(f"Ping {target}: timeout (no PONG).", "warn")
            else:
                self.ping_ms = (time.monotonic() - start) * 1000.0
                self.system(f"Ping {target}: {self.ping_ms:.0f} ms", "ok")
                # Kurz warten, damit die Gegenstelle die Quittung noch senden kann.
                time.sleep(2)
            if not reused:
                self.link.disconnect()
                self._wait_link_down()
                self.link_busy = False
                self.link_purpose = "chat"
        finally:
            self.call_aborted = False
            self.ping_running = False

    def _wait_pong(self, timeout: float) -> bool:
        """Auf das PONG warten; endet frueher, wenn die Verbindung weg ist."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.ping_event.wait(0.5):
                return True
            if not (self.link and self.link.connected) or self.call_aborted:
                return self.ping_event.is_set()
        return False

    def on_ping_request(self, peer: str, arg: str) -> None:
        if self.link and self.link.connected:
            self.link.send_data(f"GNOS/1 PONG {arg.strip()}\n".encode())

    def on_pong(self, peer: str, arg: str) -> None:
        if arg.strip() == self.ping_nonce:
            self.ping_event.set()

    def on_broadcast_packet(self, port: int, cmd: int, payload: bytes, *,
                            radio_port=None) -> None:
        """Broadcast-KISS: Beacons/Broadcasts aufnehmen."""
        try:
            frame = Frame.from_bytes(payload)
        except Exception:
            return
        if frame.type != "UI":
            self._log_monitor("RX", frame)
            return
        try:
            self.mheard.heard(frame.src, "UI")
        except ValueError:
            return
        self._handle_ui_text(frame)

    def cmd_beacon(self, text: str, silent: bool = False,
                   _dcd_checked: bool = False) -> None:
        port = self._ctx_port()
        timeout = self._dcd_wait_seconds(port)
        if (_dcd_checked or port.dcd != "busy" or timeout <= 0
                or self._link_connected(port)):
            self._send_beacon_now(text, silent)
            return
        # Nicht im UI-/Timer-Thread warten: Bake im Arbeits-Thread nachholen.
        self._announce_dcd_wait(port)
        threading.Thread(target=self._beacon_when_free,
                         args=(text, silent, port, timeout),
                         name=f"beacon-dcd-{port.name}", daemon=True).start()

    def _beacon_when_free(self, text: str, silent: bool, port: RadioPort,
                          timeout: float) -> None:
        with self.port_context(port):
            if not port.wait_free_channel(timeout):
                self.system(f"Beacon on {port.name} skipped: channel still "
                            f"busy after {timeout:g} s", "warn")
                return
            self.cmd_beacon(text, silent=silent, _dcd_checked=True)

    def _send_beacon_now(self, text: str, silent: bool = False) -> None:
        msg = self._beacon_text(text)
        ver = _gnos_version()
        if ver not in msg:
            msg = f"{msg} (gnos-ng v{ver})"
        info = f"GNOS/1 BEACON {self.cfg.local_call} {msg}".encode()
        if self._has_cap("broadcast"):
            # Mercury: Bake ueber den eigenen Broadcast-KISS-Kanal.
            if self.link and self.link.connected:
                self.system("Beacon: not receivable during a connection "
                            "- disconnect first ('d').", "warn")
                return
            if not self.beacon_kiss:
                if not silent:
                    self.system("Beacon: no broadcast channel available.", "warn")
                return
            if not self.beacon_kiss.is_connected():
                if not silent:
                    self.system("Beacon: broadcast channel not connected yet.", "warn")
                return
            try:
                frame = ax25.ui(ax25.parse_call(self.cfg.local_call),
                                ax25.parse_call("BEACON"), info)
            except ValueError as exc:
                self.system(f"Beacon: {exc}", "warn")
                return
            # Mercury-Broadcastkanal: unveraenderte gnos-ng-Stationen
            # (0.22.x) erwarten die alte unverschobene Adressform.
            if self.beacon_kiss.send_ax25(frame.to_bytes(legacy=True)):
                if not silent:
                    self.system(f"Beacon sent: {msg}")
                self._log_monitor("TX", None,
                                  error=f"BEACON {self.cfg.local_call}: {msg}")
            return
        if self._has_cap("ui"):
            # AX.25/Direwolf: UI-Frame direkt ueber den Link, kein eigener
            # Broadcast-Kanal.
            if self.link and self.link.send_ui("BEACON", info):
                # Der gesendete UI-Frame steht schon im Monitor (TX-Rueckruf
                # des Links); keine zweite Zusammenfassungszeile (CSL 27.11.:
                # jede Bake erschien doppelt, gesendet wurde sie einmal).
                if not silent:
                    self.system(f"Beacon sent: {msg}")
            elif not silent:
                self.system("Beacon: no AX.25 link available.", "warn")
            return
        if not silent:
            self.system("Beacon: no radio port with broadcast capability.",
                        "warn")

    # -- Broadcast ------------------------------------------------------
    def _rebuild_broadcasts(self) -> None:
        win = self.windows[2]
        new_lines: list[tuple[str, str]] = []
        with self._bc_lock:
            entries = list(self.broadcasts)
        for entry in reversed(entries):
            if entry.get("seen"):
                tag = "tx" if entry["dir"] == "TX" else "rx"
            else:
                tag = "new"
            ts = entry.get("ts") or 0.0
            ts_str = time.strftime("%H:%M", time.localtime(ts)) if ts else "--:--"
            mark = " \u2713" if entry.get("rep") else ""    # vom Digipeater wiederholt
            if entry.get("sync"):
                mark += f" {SYNC_MARK}"                     # per Abgleich nachgeholt
            if entry.get("uv"):
                mark += " (?)"                              # ohne gnos-Pruefziffer
            prio_prefix = "[PRIO] " if entry.get("prio") else ""
            new_lines.append((f"{ts_str} {entry['call']}: {prio_prefix}{entry['text']}{mark}", tag))
            new_lines.append(("─" * 48, "sep"))
        win.replace_lines(new_lines)
        win.unread = sum(1 for e in entries if not e.get("seen"))
        win.scroll = 0

    def _load_broadcasts(self) -> None:
        if not self._broadcasts_path.is_file():
            return
        try:
            data = json.loads(self._broadcasts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, list):
            return
        skipped = 0
        for item in data[-BROADCAST_KEEP:]:
            if not isinstance(item, dict):
                continue
            call = str(item.get("call", "")).strip()
            text = str(item.get("text", ""))
            if not call:
                continue
            if prio_expired({"ts": item.get("ts", 0.0),
                             "prio": bool(item.get("prio", False))}):
                skipped += 1
                continue
            self.broadcasts.append({
                "ts": float(item.get("ts", 0.0) or 0.0),
                "call": call,
                "text": text,
                "dir": str(item.get("dir", "RX") or "RX"),
                "seen": bool(item.get("seen", True)),
                "rep": bool(item.get("rep", False)),
                "prio": bool(item.get("prio", False)),
            })
            if item.get("sync"):
                self.broadcasts[-1]["sync"] = True
            if item.get("uv"):
                self.broadcasts[-1]["uv"] = True
            if item.get("wire"):
                self.broadcasts[-1]["wire"] = str(item["wire"])[:400]
        if self.broadcasts or skipped:
            self._rebuild_broadcasts()
        if skipped:
            self._save_broadcasts()

    def _save_broadcasts(self) -> None:
        try:
            self._broadcasts_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._broadcasts_path.with_suffix(".json.tmp")
            with self._bc_lock:
                entries = list(self.broadcasts)
            tmp.write_text(
                json.dumps(entries, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            os.replace(tmp, self._broadcasts_path)
        except OSError:
            pass

    def _add_broadcast(self, call: str, text: str, direction: str = "RX",
                       *, prio: bool = False, unverified: bool = False,
                       wire: str = "") -> None:
        self._stats_daily("bc_tx" if direction == "TX" else "bc_rx")
        seen = direction == "TX" or self.active == 2
        self._prune_broadcasts()
        with self._bc_lock:
            self.broadcasts.append({
                "ts": time.time(),
                "call": call,
                "text": text,
                "dir": direction,
                "seen": seen,
                "prio": bool(prio),
            })
            if unverified:
                self.broadcasts[-1]["uv"] = True    # ohne gnos-Pruefziffer
            if wire:
                self.broadcasts[-1]["wire"] = wire  # gesendeter Text (Haekchen)
        self._rebuild_broadcasts()
        self._save_broadcasts()

    def _broadcast_when_free(self, msg: str, port: RadioPort,
                             timeout: float, prio: bool = False,
                             auto: bool = False) -> None:
        with self.port_context(port):
            if not port.wait_free_channel(timeout):
                self.system(f"Broadcast on {port.name} skipped: channel still "
                            f"busy after {timeout:g} s", "warn")
                return
            self.cmd_broadcast(msg, _dcd_checked=True, prio=prio, auto=auto)

    def cmd_broadcast(self, text: str, _dcd_checked: bool = False,
                      prio: bool = False, auto: bool = False) -> None:
        msg = text.strip()
        if msg[:7].lower() == "[prio] ":
            prio = True
            msg = msg[7:].lstrip()
        win = self.windows[2]
        if not msg:
            win.set_event("Broadcast empty \u00b7 enter text", "warn")
            return
        port = self._ctx_port()
        timeout = self._dcd_wait_seconds(port)
        if (not _dcd_checked and port.dcd == "busy" and timeout > 0
                and not self._link_connected(port)):
            self._announce_dcd_wait(port)
            threading.Thread(target=self._broadcast_when_free,
                             args=(msg, port, timeout, prio, auto),
                             name=f"broadcast-dcd-{port.name}",
                             daemon=True).start()
            return
        wire_msg = bccheck.sign(self.cfg.local_call, f"[PRIO] {msg}" if prio else msg)
        info = f"GNOS/1 BROADCAST {self.cfg.local_call} {wire_msg}".encode()
        frame = ax25.ui(ax25.parse_call(self.cfg.local_call),
                        ax25.parse_call("BEACON"), info)
        if self._has_cap("broadcast"):
            if not self.beacon_kiss or not self.beacon_kiss.is_connected():
                win.set_event("Broadcast not possible \u00b7 no broadcast channel",
                              "warn")
                self.system("Broadcast: no broadcast channel available.", "warn")
                return
            sent = self.beacon_kiss.send_ax25(frame.to_bytes(legacy=True))
        else:
            if not self.kiss or not self.kiss.is_connected():
                win.set_event("Broadcast not possible \u00b7 no KISS channel",
                              "warn")
                self.system("Broadcast: no KISS channel available.", "warn")
                return
            # AX.25/KISS-Datenpfad: standardkonform verschoben.
            sent = self.kiss.send_ax25(frame.to_bytes())
        if not sent:
            win.set_event("Broadcast not sent \u00b7 channel error", "err")
            self.system("Broadcast could not be sent.", "warn")
            return
        self._add_broadcast(self.cfg.local_call, msg, "TX", prio=prio, wire=wire_msg)
        # zentrale HAMNET-Station: eigenen Broadcast auch auf die andere Seite
        self._bridge_broadcast(frame, self._ctx_port())
        if not auto:        # Zeitansage/Spruch nicht auf Kurzwelle
            self._own_broadcast_to_hf(msg, prio, self._ctx_port())
        win.set_event(f"\u2191 broadcast sent \u00b7 {msg[:40]}", "ok")
        self._log_monitor("TX", None,
                          error=f"BROADCAST {self.cfg.local_call}: {msg}")
        self.system(f"Broadcast sent: {msg}")

    # ==================================================================
    # SMTP
    # ==================================================================
    # -- SMTP ueber Mercury-Link (gemultiplext) -------------------------
    def _send_mercury_smtp(self, kind: str, line: str) -> bool:
        if not self.link or not self.link.connected:
            if self.log:
                self.log.warning("SMTP Mercury: %s dropped without connection: %s",
                                 kind, line[:80])
            return False
        payload = f"GNOS/1 SMTP {kind} {b64e(line.encode('utf-8', 'replace'))}\n"
        if not self.link.send_data(payload.encode()):
            if self.log:
                self.log.warning("SMTP Mercury: sending failed: %s", line[:80])
            return False
        return True

    def on_mercury_smtp(self, peer: str, arg: str) -> None:
        verb, _, rest = arg.strip().partition(" ")
        verb = verb.upper()
        if verb == "START":
            self._start_mercury_smtp_server(peer)
            return
        try:
            line = b64d(rest).decode("utf-8", "replace") if rest else ""
        except Exception:
            return
        if verb == "C":
            if self.smtp_server:
                self.smtp_server.feed((line + "\r\n").encode())
            else:
                self.mail_status("SMTP data received without START.", "warn")
        elif verb == "R" and self.smtp_client:
            self.smtp_client.feed((line + "\r\n").encode())

    def _start_mercury_smtp_server(self, peer: str) -> None:
        if self.smtp_server and not getattr(self.smtp_server, "finished", False):
            return
        self.mode = "smtp-server"
        self.smtp_server = SmtpServer(
            store=self.store,
            local_call=self.cfg.smtp_call,
            on_notice=self.on_mail_received,
            relay_check=self._same_base_relay_target,
            on_relay=lambda *a, **k: self._queue_smtp_relay(*a, peer=peer, **k),
            accept_bases=self._own_bases(),
            peer_call=peer if getattr(self, "mailgw", None) is not None else None,
            resume_peer=peer,
            remote_call=peer,
            blocked_fn=lambda c: blocklist.is_blocked(self.cfg, c),
            block_notice=blocklist.BLOCK_NOTICE,
            max_mail_size=self.cfg.getint("smtp", "max_mail_size", 65536),
        )
        self.smtp_server.on_send = lambda line: self._send_mercury_smtp("R", line)
        self.smtp_server.mesh_hooks = self
        self.smtp_server.start()
        self.mail_status(f"SMTP service for {peer} started.", "info")

    # -- Ein-Schuss-Mail ueber Mercury ---------------------------------
    @staticmethod
    def _build_mail_envelope(msg: Message, path: str = "", extra_head: str = "") -> str:
        subject = msg.subject.replace("\r", " ").replace("\n", " ")
        date = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(msg.created))
        body = msg.body.replace("\r\n", "\n")
        if not body.endswith("\n"):
            body += "\n"
        # Path: gnos-Stationen, die die Mail hatten (letzte = Absender dieses
        # Umschlags).  Aeltere Versionen ignorieren den Kopf.
        extra = (f"Path: {path}\n" if path else "") + extra_head
        return (f"From: {msg.from_call}\nTo: {msg.to_call}\n"
                f"Subject: {subject}\nMsgid: {msg.msgid}\nDate: {date}\n{extra}\n{body}")

    @staticmethod
    def _envelope_path(text: str) -> list[str]:
        head = text.partition("\n\n")[0]
        for line in head.splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip().lower() == "path":
                return [c.strip().upper() for c in value.split(",") if c.strip()]
        return []

    def _tx_path(self, msg: Message) -> str:
        """Pfad fuer den Versand: bisherige Stationen plus diese Station."""
        own = self.cfg.local_call.upper()
        hops = [c for c in (msg.path or "").upper().split(",") if c.strip()]
        if not hops or hops[-1] != own:
            hops.append(own)
        return ",".join(hops)

    @staticmethod
    def _parse_mail_envelope(text: str):
        head, _, body = text.partition("\n\n")
        headers: dict[str, str] = {}
        for line in head.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                headers[key.strip().lower()] = value.strip()
        sender = headers.get("from", "").upper()
        if not sender:
            return None
        return (sender, headers.get("to", "").upper(),
                headers.get("subject", ""), headers.get("msgid", ""), body)

    def _mercury_send_mail(self, msg: Message) -> SmtpResult:
        result = self._mercury_send_mail_inner(msg)
        if result.ok:
            self.rmesh_note_handed(msg)       # Mesh-Routing: "uebergeben"
        return result

    def _mercury_send_mail_inner(self, msg: Message) -> SmtpResult:
        if self._reject_invalid_recipient(msg):
            return SmtpResult(False, f'invalid recipient "{msg.to_call}"')
        text = self._build_mail_envelope(msg, self._tx_path(msg),
                                         self.rmesh_envelope_extra(msg))
        raw = text.encode("utf-8", "replace")
        limit = self.cfg.getint("smtp", "max_mail_size", 65536)
        if len(raw) > limit:
            # Frueh und sichtbar scheitern, statt in den Sendetimeout zu laufen.
            return SmtpResult(False, f"mail too large ({len(raw)} > {limit} bytes)")
        self.mercury_mail_result = None
        self.mercury_mail_id = msg.msgid or ""
        self.mercury_mail_event.clear()
        if not self.link or not self.link.connected:
            return SmtpResult(False, "no connection")
        # Auch eine reine Mercury-Mailverbindung handelt die Faehigkeiten aus.
        if self.running and not self._peer_hello_event().is_set():
            self.send_hello()
            deadline = time.monotonic() + self._hf_connect_timeout(30)
            while not self._peer_hello_event().wait(0.25) and time.monotonic() < deadline:
                if not self.running or not self.link.connected:
                    return SmtpResult(False, "connection lost during mail negotiation")
        if "mailresume1" in self.peer_caps:
            replies = self._ctx_session().mail_resume_replies
            while not replies.empty():
                try:
                    replies.get_nowait()
                except queue.Empty:
                    break
            try:
                digest, resumed, size = send_blocks(raw, self._send_mail_resume,
                                                    self._expect_mail_resume)
                self.log.info("mail resume: message=%s peer=%s resumed=%s wire_bytes=%s",
                              msg.msgid, self.link.peer_call, resumed, size)
                self._send_mail_resume("END " + digest)
            except (ValueError, RuntimeError) as exc:
                return SmtpResult(False, str(exc))
        elif len(raw) <= MAIL_CHUNK:
            payload = f"GNOS/1 MAIL {b64e(raw)}\n".encode()
            if not self.link.send_data(payload):
                return SmtpResult(False, "sending failed")
        else:
            # Mercury-Rahmen: maximal MAX_DATA_FRAME (4096) Byte.  Grosse
            # Mails werden in Bloecke zerlegt und beim Empfaenger wieder
            # zusammengesetzt (MAILB ... / MAILEND).
            mid = (msg.msgid or uuid.uuid4().hex).replace(" ", "")
            chunks = [raw[i:i + MAIL_CHUNK] for i in range(0, len(raw), MAIL_CHUNK)]
            for seq, chunk in enumerate(chunks):
                frame = (f"GNOS/1 MAILB {mid} {seq} {len(chunks)} "
                         f"{b64e(chunk)}\n").encode()
                if len(frame) > MAX_MAIL_FRAME:
                    return SmtpResult(False, "mail block too large for the transport")
                if not self.link.send_data(frame):
                    return SmtpResult(False, f"sending failed (block {seq + 1})")
            if not self.link.send_data(f"GNOS/1 MAILEND {mid} {len(chunks)}\n".encode()):
                return SmtpResult(False, "sending the final message failed")
        timeout = self._hf_data_timeout(self.cfg.getint("smtp", "send_timeout", 90))
        progress = SendProgress(self.link, timeout)
        while True:
            remain = progress.remaining()
            if remain <= 0:
                return SmtpResult(False, "timeout waiting for MAILOK")
            if self.mercury_mail_event.wait(min(0.5, remain)):
                break
            if not self.running:
                return SmtpResult(False, "stopped")
            if not (self.link and self.link.connected):
                return SmtpResult(False, "connection lost")
        ok, detail = self.mercury_mail_result or (False, "no answer")
        return SmtpResult(bool(ok), detail)

    def _send_mail_resume(self, command: str) -> None:
        if not self.link or not self.link.connected or not self.link.send_data(
                f"GNOS/1 MAILX {command}\n".encode()):
            raise RuntimeError("connection lost during mail transfer")

    def _expect_mail_resume(self, code: str) -> str:
        progress = SendProgress(self.link, self._hf_data_timeout(
            self.cfg.getint("smtp", "send_timeout", 90)))
        replies = self._ctx_session().mail_resume_replies
        while True:
            if not self.running or not self.link or not self.link.connected:
                raise RuntimeError("connection lost during mail transfer")
            remain = progress.remaining()
            if remain <= 0:
                raise RuntimeError(f"mail transfer stalled waiting for {code}")
            try:
                line = replies.get(timeout=min(0.5, remain))
            except queue.Empty:
                continue
            if line.startswith(code + " "):
                return line
            if line.startswith(("4", "5")):
                raise RuntimeError(line)

    def on_mail_resume_reply(self, peer: str, arg: str) -> None:
        try:
            line = b64d(arg).decode("ascii")
        except (ValueError, UnicodeError):
            return
        # Keine unbegrenzte Queue durch unaufgeforderte Antworten.
        replies = self._ctx_session().mail_resume_replies
        if replies.qsize() < 8:
            replies.put(line)

    def on_mail_resume(self, peer: str, arg: str) -> None:
        scope = "gnos:" + peer.upper()
        cache = self.store.transfers
        parts = arg.split()
        limit = self.cfg.getint("smtp", "max_mail_size", 65536)
        try:
            if len(parts) == 4 and parts[0] == "BEGIN":
                _, digest, total, codec = parts
                offset = cache.begin(scope, digest, int(total), codec, limit)
                self.log.info("mail resume: GNOS peer=%s hash=%s offset=%s total=%s",
                              peer, digest, offset, total)
                reply = f"354 RESUME {digest} {offset}"
            elif len(parts) == 4 and parts[0] == "BLOCK":
                offset = cache.append(scope, parts[1], int(parts[2]), parts[3])
                reply = f"250 BLOCK {parts[1]} {offset}"
            elif len(parts) == 2 and parts[0] == "END":
                data = cache.finish(scope, parts[1], limit)
                if self._accept_mercury_mail(peer, data.decode("utf-8", "replace")):
                    cache.completed(scope, parts[1])
                return
            else:
                raise ValueError("invalid mail resume command")
        except (ValueError, zlib.error) as exc:
            self.log.warning("mail resume: GNOS peer=%s failed: %s", peer, exc)
            reply = f"451 {exc}"
            if parts and parts[0] == "END":
                self._send_mercury_mail_reply("MAILERR", str(exc))
        except Exception:
            self.log.exception("mail resume: GNOS storage failed peer=%s", peer)
            reply = "451 mail transfer storage failed"
            if parts and parts[0] == "END":
                self._send_mercury_mail_reply("MAILERR", "mail transfer storage failed")
        self._send_mercury_mail_reply("MAILRES", reply)

    def _send_mercury_mail_reply(self, kind: str, text: str) -> None:
        if self.link and self.link.connected:
            self.link.send_data(
                f"GNOS/1 {kind} {b64e(text.encode('utf-8', 'replace'))}\n".encode())

    def on_mercury_mail(self, peer: str, arg: str) -> None:
        try:
            text = b64d(arg.strip()).decode("utf-8", "replace")
        except Exception:
            self._send_mercury_mail_reply("MAILERR", "invalid encoding")
            return
        self._accept_mercury_mail(peer, text)

    def on_mercury_mail_part(self, peer: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) != 4:
            self._send_mercury_mail_reply("MAILERR", "invalid mail block")
            return
        mid, seq_s, total_s, chunk_b64 = parts
        try:
            seq = int(seq_s)
            total = int(total_s)
            chunk = b64d(chunk_b64)
        except Exception:
            self._send_mercury_mail_reply("MAILERR", "invalid mail block")
            return
        if total <= 0 or total > 1024 or not (0 <= seq < total):
            self._send_mercury_mail_reply("MAILERR", "invalid block number")
            return
        limit = self.cfg.getint("smtp", "max_mail_size", 65536)
        if mid not in self._mail_parts and len(self._mail_parts) >= self.MAX_MAIL_PARTS:
            # Nicht beliebig viele halbe Mails im Speicher halten.
            self._send_mercury_mail_reply("MAILERR", "too many incomplete mails")
            return
        entry = self._mail_parts.setdefault(mid, {"total": total, "chunks": {}, "size": 0})
        if entry["total"] != total:
            self._mail_parts.pop(mid, None)
            self._send_mercury_mail_reply("MAILERR", "inconsistent block count")
            return
        old = entry["chunks"].get(seq)
        entry["size"] = entry.get("size", 0) - (len(old) if old else 0) + len(chunk)
        if entry["size"] > limit:
            # Frueh abbrechen, nicht erst nach allen (bis 1024) Bloecken.
            self._mail_parts.pop(mid, None)
            self._send_mercury_mail_reply("MAILERR", "mail too large")
            return
        entry["chunks"][seq] = chunk
        if len(entry["chunks"]) != total:
            return
        data = b"".join(entry["chunks"][i] for i in range(total))
        self._mail_parts.pop(mid, None)
        if len(data) > limit:
            self._send_mercury_mail_reply("MAILERR", "mail too large")
            return
        self._accept_mercury_mail(peer, data.decode("utf-8", "replace"))

    def on_mercury_mail_end(self, peer: str, arg: str) -> None:
        mid = arg.split()[0] if arg.split() else ""
        entry = self._mail_parts.pop(mid, None)
        if entry is not None:
            self._send_mercury_mail_reply("MAILERR", "mail incomplete")

    def _accept_mercury_mail(self, peer: str, text: str) -> None:
        parsed = self._parse_mail_envelope(text)
        if not parsed:
            self._send_mercury_mail_reply("MAILERR", "invalid envelope")
            return
        from_call, to_call, subject, msgid, body = parsed
        if to_call and not self._valid_recipient(to_call):
            # GNOS/1 MAIL (auch ueber einen offenen Link): ungueltige
            # Empfaenger nie annehmen und nie weiterleiten. Ein leeres To:
            # bleibt wie in 0.22.26 lokal angenommen.
            self._send_mercury_mail_reply("MAILERR", "invalid recipient")
            text_out = (f'Mail from {from_call} to {to_call} rejected: '
                        f'invalid recipient - not stored.')
            self.mail_status(text_out, "warn")
            self.log.warning("%s", text_out)
            self._log_monitor("SYS", None, error=text_out)
            return
        path = self._envelope_path(text)
        peer_u = (peer or "").upper()
        if not path and peer_u:
            path = [peer_u]           # aeltere Gegenstelle ohne Path-Kopf
        # Gateway-Betreff: Absender muss zur einliefernden Gegenstelle passen,
        # sonst koennte jede Station Internet-Mail im Namen anderer Rufzeichen
        # ausloesen (B2).
        if (peer_u and getattr(self, "mailgw", None) is not None
                and gateway_subject(subject) and not gateway_sender_ok(from_call, peer_u)):
            self._send_mercury_mail_reply("MAILERR", "sender does not match station")
            self.log.warning("mailgw: [GATEWAY] mail from %s delivered by %s refused "
                             "(sender mismatch)", from_call, peer_u)
            text_out = (f'Mail from {from_call} to {to_call} rejected: '
                        f'sender does not match station - not stored.')
            self.mail_status(text_out, "warn")
            self._log_monitor("SYS", None, error=text_out)
            return
        # Rueckweg: kam die Mail von einer anderen Station als dem Absender,
        # laufen Antworten ueber diese Station (via).
        last = path[-1] if path else ""
        via = last if last and last.split("-")[0] != from_call.split("-")[0] else ""
        own = self._own_bases()
        target_base = to_call.upper().split("-")[0] if to_call else ""
        from .mailbox_box.fbbfwd import parse_bbs_address
        # Gleiches Grundrufzeichen = diese Station (SSID-Ausweichregel);
        # nur fremde Rufzeichen oder BBS-S&F-Adressen (CALL@DB0SEP) werden weitergeleitet.
        foreign = bool(target_base) and target_base not in own
        if parse_bbs_address(to_call) is not None or foreign or self._same_base_relay_target(to_call):
            return self._accept_relay_mail(from_call, to_call, subject, body, msgid, path, peer_u,
                                           text=text)
        if self.rmesh_consume_receipt(from_call, subject, msgid):
            self._send_mercury_mail_reply("MAILOK", msgid or "receipt")
            return True
        existing = self.store.find_by_msgid(msgid) if msgid else None
        if existing is None and self.rmesh_duplicate(msgid):
            # Mesh-Routing: schon einmal angenommen (Postfach inzwischen geleert)
            self._send_mercury_mail_reply("MAILOK", msgid)
            return True
        if existing:
            msg = existing
        else:
            try:
                msg = self.store.store_incoming(from_call, to_call, subject, body,
                                                msgid or None, via=via,
                                                path=",".join(path))
            except Exception:
                # Paralleler Duplikatversuch: vorhandene Nachricht uebernehmen.
                msg = self.store.find_by_msgid(msgid) if msgid else None
                if msg is None:
                    self._send_mercury_mail_reply("MAILERR", "storing failed")
                    return
            else:
                via_txt = f" (via {via})" if via else ""
                self.new_mail_status(f"NEW MAIL: mail from {from_call}{via_txt} for "
                            f"{self.cfg.local_call}: {subject}", "ok")
                self.notify(f"New mail from {from_call}")
                self.sound("mail")
                self.rmesh_note_incoming(text, msg)
        self._send_mercury_mail_reply("MAILOK", msgid or str(msg.id))
        return True

    MAX_MAIL_HOPS = 5
    MAX_MAIL_PARTS = 4      # gleichzeitig unvollstaendige Blockmails je Verbindung

    def _queue_smtp_relay(self, from_call: str, to_call: str, subject: str,
                          body: str, msgid: Optional[str], *,
                          peer: str = "", path: str = "") -> bool:
        """Per SMTP angenommene Mail zur Weiterleitung einreihen (F10)."""
        if not self._valid_recipient(to_call):
            return False
        hops = [c for c in (path or "").upper().split(",") if c.strip()]
        if self.cfg.local_call.upper() in hops or len(hops) >= self.rmesh_mail_hops():
            # Schleifenschutz wie bei GNOS/1 MAIL
            return False
        existing = self.store.find_by_msgid(msgid) if msgid else None
        if existing is None:
            if peer and (not hops or hops[-1] != peer.upper()):
                hops.append(peer.upper())
            path = ",".join(hops)
            try:
                existing = self.store.queue_outgoing(
                    from_call, to_call, subject, body, path=path,
                    msgid=msgid or None)
            except Exception:
                existing = self.store.find_by_msgid(msgid) if msgid else None
                if existing is None:
                    return False
            self.mail_status(f"Mail #{existing.id} from {from_call} to {to_call} "
                             f"accepted for forwarding (from {peer or '-'}).", "info")
            if self.log:
                self.log.info("Relay (SMTP): mail %s from %s to %s accepted",
                              msgid, from_call, to_call)
        threading.Thread(target=self._check_pending_mail, name="relay-kick",
                         daemon=True).start()
        return True

    def _accept_relay_mail(self, from_call: str, to_call: str, subject: str,
                           body: str, msgid: str, path: list[str], peer: str,
                           text: str = "") -> None:
        """Mail fuer eine andere Station annehmen und selbst zustellen
        (Mailserver-Funktion, z. B. Antwort an einen MeshCom-Teilnehmer)."""
        if not self._valid_recipient(to_call):
            self._send_mercury_mail_reply("MAILERR", "invalid recipient")
            text = (f'Mail from {from_call} to {to_call} rejected: '
                    f'invalid recipient - not queued.')
            self.mail_status(text, "warn")
            self.log.warning("%s", text)
            self._log_monitor("SYS", None, error=text)
            return
        if not self.cfg.getbool("smtp", "relay", True):
            self._send_mercury_mail_reply("MAILERR", "not for this station")
            return
        if self.cfg.local_call.upper() in path:
            self._send_mercury_mail_reply("MAILERR", "loop (mail was here already)")
            return
        if len(path) >= self.rmesh_mail_hops():
            self._send_mercury_mail_reply("MAILERR", "too many forwardings")
            return
        existing = self.store.find_by_msgid(msgid) if msgid else None
        if existing is None and self.rmesh_duplicate(msgid):
            self._send_mercury_mail_reply("MAILOK", msgid)
            return True
        if existing is None:
            try:
                existing = self.store.queue_outgoing(
                    from_call, to_call, subject, body, path=",".join(path),
                    msgid=msgid or None)
            except Exception:
                existing = self.store.find_by_msgid(msgid) if msgid else None
                if existing is None:
                    self._send_mercury_mail_reply("MAILERR", "storing failed")
                    return
            else:
                self.rmesh_note_incoming(text, existing)
                self.mail_status(f"Mail #{existing.id} from {from_call} to {to_call} "
                            f"accepted for forwarding (from {peer or '-'}).", "info")
                if self.log:
                    self.log.info("Relay: mail %s from %s to %s accepted (path %s)",
                                  msgid, from_call, to_call, ",".join(path))
                threading.Thread(target=self._check_pending_mail, name="relay-kick",
                                 daemon=True).start()
        self._send_mercury_mail_reply("MAILOK", msgid or str(existing.id))
        return True

    def on_mercury_mailok(self, peer: str, arg: str) -> None:
        try:
            reply_id = b64d(arg.strip()).decode("utf-8", "replace")
        except Exception:
            reply_id = ""
        expected = getattr(self, "mercury_mail_id", "")
        if expected and reply_id and reply_id != expected:
            # 0.11.x antwortet mit der lokalen Nachrichten-ID; diese
            # kompatibilitaetshalber akzeptieren.
            if not reply_id.strip().lstrip("-").isdigit():
                self._log_monitor("SYS", None,
                                  error=f"MAILOK for a foreign ID ignored: {reply_id}")
                return
            if self.log:
                self.log.info("MAILOK without message ID (legacy) accepted: %s", reply_id)
        self.mercury_mail_result = (True, "delivered")
        self.mercury_mail_event.set()

    def on_mercury_mailerr(self, peer: str, arg: str) -> None:
        try:
            reason = b64d(arg.strip()).decode("utf-8", "replace")
        except Exception:
            reason = "delivery error"
        self.mercury_mail_result = (False, reason)
        self.mercury_mail_event.set()

    def _start_smtp_server(self, peer: str) -> None:
        self.mode = "smtp-server"
        self.mail_status(f"Incoming SMTP connection from {peer}.", "info")
        self.smtp_server = SmtpServer(
            compress=True,
            store=self.store,
            local_call=self.cfg.smtp_call,
            on_notice=self.on_mail_received,
            relay_check=self._same_base_relay_target,
            on_relay=lambda *a, **k: self._queue_smtp_relay(*a, peer=peer, **k),
            accept_bases=self._own_bases(),
            peer_call=peer if getattr(self, "mailgw", None) is not None else None,
            resume_peer=peer,
            remote_call=peer,
            blocked_fn=lambda c: blocklist.is_blocked(self.cfg, c),
            block_notice=blocklist.BLOCK_NOTICE,
            max_mail_size=self.cfg.getint("smtp", "max_mail_size", 65536),
        )
        self.smtp_server.on_send = self._smtp_reply
        self.smtp_server.mesh_hooks = self
        self.smtp_server.start()

    def _smtp_reply(self, line: str) -> None:
        if self.link and self.link.connected:
            self.link.send_data((line + "\r\n").encode("utf-8", "replace"))

    def on_mail_received(self, text: str) -> None:
        self.new_mail_status(f"NEW MAIL: {text}", "ok")
        self.notify(f"New mail: {text}")
        self.sound("mail")
        self.mode = "smtp-server"  # bleibt bis zur Trennung

    def _mail_targets(self, requested: str, msg_id: int) -> list[str]:
        """Zielstationen in Reihenfolge: exakte SSID (wenn gehoert), dann
        jede andere gehoerte SSID desselben Rufzeichens (neueste zuerst).
        Die eigene Station wird nie angewaehlt; gleiches Basisrufzeichen mit
        anderer SSID bleibt erlaubt.  Mailbox (-10) und Convers-Raum (-11)
        nehmen keine Mail an und werden nur angerufen, wenn genau sie
        verlangt sind.  Gehoert das Ziel zum Mailserver, kommt dessen
        HF-Rufzeichen zuerst."""
        requested = requested.upper()
        own = self.cfg.local_call.upper()
        cands = [c for c in self.mheard.candidates(
            requested, self.cfg.getint("smtp", "mheard_max_age", 960))
            if c != own and (c == requested or not self._is_service_call(c))]
        base = requested.split("-")[0]
        fwd = (self._forwarder_hf() or "").upper()
        if fwd != own and fwd.split("-")[0] == base and requested in (fwd, base):
            return [fwd] + [c for c in cands if c != fwd]
        if not cands:
            return [requested]
        if cands[0] != requested and "-" in requested:
            self.mail_status(f"Mail #{msg_id}: {requested} not heard - "
                        f"sending to {cands[0]}.", "info")
        return cands

    @staticmethod
    def _is_service_call(call: str) -> bool:
        """Rufzeichen einer Mailbox (-10) oder eines Convers-Raums (-11)."""
        return (call or "").upper().rpartition("-")[2] in ("10", "11") and "-" in call

    def _mail_target(self, requested: str, entry, msg_id: int) -> str:
        """Zielstation bestimmen: exakte SSID, sonst gleiches Call mit
        beliebiger, aktuell gehoerter SSID."""
        if not entry:
            return requested
        heard = (entry.station or "").upper()
        if heard == requested:
            return requested
        if requested.split("-")[0] == heard.split("-")[0]:
            if "-" in requested:
                self.mail_status(f"Mail #{msg_id}: {requested} not heard - "
                            f"sending to {heard}.", "info")
            return heard or requested
        return requested

    def _mail_dispatch_port(self, call: str) -> Optional[RadioPort]:
        """Zielport fuer eine anstehende Mail-Zustellung (fuer Port-Limits)."""
        if call.startswith("@"):
            relay = call[1:].upper()
            candidates = self._radio_candidates(relay)
            return candidates[0] if candidates else self.route_port(relay)
        lookup = call
        if not self._stop.is_set():
            try:
                pending = self._drop_invalid_recipients(self.store.pending_for(call))
                if pending and all(self._is_forwarder_mail(m) for m in pending):
                    lookup = self._forwarder_hf() or call
            except Exception:
                pass
        candidates = self._radio_order(lookup)
        return candidates[0] if candidates else self.route_port(lookup)

    def _mail_port_limit(self, port: Optional[RadioPort]) -> int:
        """Hoechstzahl gleichzeitiger ausgehender SMTP-Zustellungen je Port.

        Mercury/Einzel-Link: 1.  HAMNET: ``max_links - 1`` (1 Slot bleibt
        fuer eingehende Verbindungen frei).  Multi-Link-RF (Direwolf):
        ebenfalls mindestens 1 Slot fuer Eingehendes frei und hoechstens 2
        parallele ausgehende SMTPs, damit UKW-Rufe nicht im eigenen Stau
        untergehen.
        """
        if port is None:
            return 1
        max_links = max(1, int(getattr(port, "max_links", 1) or 1))
        if self._has_cap("vara", port) or max_links <= 1:
            return 1
        if getattr(port, "effective_modem", "") == "hamnet":
            return max(1, max_links - 1)
        return max(1, min(2, max_links - 1))

    def deliver_mail(self, call: str) -> None:
        """Wird vom MailDispatcher aufgerufen; erster Funk-Kandidat zuerst."""
        call = call.upper().split("-")[0] if call.startswith("@") else call
        candidates = self._radio_order(call)
        port = candidates[0] if candidates else self.route_port(call)
        with self._reserved_slot(port) as index, self.port_context(port, index):
            self._deliver_mail(call, candidates)

    @contextmanager
    def _reserved_slot(self, port):
        """Slot fuer eine Zustell-/Weiterleitungsverbindung, vorgemerkt fuer
        die Dauer des Blocks (Jitter, DCD-Wartezeit, Anruf)."""
        slot = self._pick_delivery_slot(port, reserve=self.DELIVERY_RESERVE)
        try:
            yield slot.index if slot is not None else 0
        finally:
            release = getattr(port, "release_slot", None)
            if slot is not None and callable(release):
                release(slot)

    DELIVERY_RESERVE = 300.0

    def _delivery_slot(self, port) -> int:
        slot = self._pick_delivery_slot(port)
        return slot.index if slot is not None else 0

    def _pick_delivery_slot(self, port, reserve: float = 0.0):
        """Slot fuer eine neue Zustell-/Weiterleitungsverbindung.

        Mercury und Ports mit einer Verbindung: Slot 0 (wie bisher, dort wird
        gewartet).  AX.25 mit mehreren Links: ist Slot 0 belegt, ein freier
        Slot (Review 27.11.: sonst wartete die Mail hinter einem fremden Chat
        auf Slot 0, obwohl Slots frei waren).
        """
        slots = getattr(port, "slots", None) or []
        if (not slots or self._has_cap("vara", port)
                or getattr(port, "max_links", 1) <= 1):
            return None
        mutex = getattr(port, "_slot_mutex", None)
        if callable(mutex):
            with mutex():
                if not self._slot_active(slots[0]) and not RadioPort._slot_reserved(
                        slots[0], time.time()):
                    if reserve > 0:
                        slots[0].reserved_until = time.time() + reserve
                    return slots[0]
        elif not self._slot_active(slots[0]) and not RadioPort._slot_reserved(
                slots[0], time.time()):
            return slots[0]
        acquire = getattr(port, "acquire_slot", None)
        if not callable(acquire):
            return None
        try:
            return acquire(reserve=reserve)
        except TypeError:
            return acquire()

    def _is_smtp_connect(self, info: dict) -> bool:
        """Eingehende Verbindung an die SMTP-SSID (AX.25 dst_ssid oder Mercury dst)."""
        smtp_ssid = SMTP_SSID
        if info.get("dst_ssid") == smtp_ssid:
            return True
        dst = (info.get("dst") or "").strip().upper()
        if dst:
            try:
                addr = ax25.parse_call(dst)
                if addr.ssid == smtp_ssid and addr.call in self._own_bases():
                    return True
            except ValueError:
                pass
        return False

    @staticmethod
    def _is_permanent_mail_rejection(detail: str) -> bool:
        """Dauerhafte Ablehnung einer einzelnen Mail durch die Gegenstelle (H8).

        Die Funkverbindung selbst stand dabei erfolgreich; der Kanal darf
        deshalb nicht als Funkausfall gesperrt werden.
        """
        low = (detail or "").strip().lower()
        return (
            bool(re.match(r"^55\d\b", low))
            or low.startswith("invalid recipient")
            or "no such user" in low
            or "loop (mail was here already)" in low
            or "too many forwardings" in low
        )

    def _deliver_mail(self, call: str, candidates=None) -> None:
        """Zustellung auf dem Port des aktuellen Kontexts.

        ``candidates`` ist die zentrale Funk-Wegwahl (alle Ports).  Ist der
        Kontext-Port nicht der erste Kandidat, wird dorthin gewechselt; ist
        der Port belegt, wird gewartet (kein Fehler).  Ein Fehler bucht nur
        diesen Port, danach entscheidet ``_check_pending_mail`` ueber den
        naechsten Kandidaten oder MeshCom."""
        if blocklist.is_blocked(self.cfg, call):
            return
        call = call.upper().split("-")[0]
        # Als MeshCom-DM laufende Mails sind 'deferred' bis Fristende und
        # tauchen hier nicht auf.  Ungueltige Empfaenger werden vor jeder
        # Wegwahl endgueltig aufgegeben.
        pending = [m for m in self._drop_invalid_recipients(self.store.pending_for(call))
                   if not blocklist.is_blocked(self.cfg, m.from_call)]
        forced = [m for m in pending
                  if self._forced_relay(m) and not self._forwarder_failed(m)]
        if forced:
            # Mailforwarder: diese Mails gehen zuerst nur ueber den Mailserver.
            pending = [m for m in pending if m not in forced]
            hf_fwd = self._relay_hf_call(self._forced_relay(forced[0]),
                                         forwarder=True)
            if self._radio_step(hf_fwd, True) == mailroute.TRY:
                self.dispatcher.schedule("@" + hf_fwd)
        if not pending:
            return
        # Der Mailforwarder kann auf HF ein anderes Rufzeichen haben als im
        # Mesh (z. B. DB0SEP-2 -> DL4QB-2); Mails bleiben unter dem
        # angesprochenen Rufzeichen in der Warteschlange.  Das HF-Rufzeichen
        # gilt nur fuer Mails, die tatsaechlich an den Mailforwarder gehen;
        # eine andere SSID desselben Grundrufzeichens (z. B. DB0SEP-5) wird
        # unter ihrem eigenen Rufzeichen angewaehlt.
        if all(self._is_forwarder_mail(m) for m in pending):
            hf_call = self._forwarder_hf() or call
        else:
            hf_call = call
        if (candidates is None
                or hf_call.upper().split("-")[0] != call.upper().split("-")[0]):
            # Der Forwarder kann unter einem anderen HF-Rufzeichen laufen:
            # dann gilt die Kandidatenliste dieses Rufzeichens.
            candidates = self._radio_order(hf_call)
        target_port = candidates[0] if candidates else self.route_port(hf_call)
        if target_port is not self._ctx_port():
            with self._reserved_slot(target_port) as index, \
                    self.port_context(target_port, index):
                self._deliver_mail(call, candidates)
            return
        if self._mail_over_open_link(hf_call, pending):
            return
        require = self.cfg.getbool("smtp", "require_mheard", True)
        always = (not require) or all(self._is_forwarder_mail(m) for m in pending)
        forwarder_failed = all(self._forwarder_failed(m) for m in pending)
        if self._radio_step(hf_call, always,
                            ignore_multihop=forwarder_failed) != mailroute.TRY:
            return              # gesperrt oder Pause: die Wegwahl entscheidet

        deadline = time.time() + self.cfg.getint("smtp", "connect_timeout", 45)
        while self.link_busy and time.time() < deadline and self.running:
            time.sleep(0.5)
        if self.link_busy or not self._mail_before_sync():
            self.mail_status(f"SMTP to {call}: channel busy, later again.", "warn")
            self.schedule_retry(call)
            return
        # Dem Transport einen Moment geben, die alte AX.25-/ARQ-Sitzung
        # wirklich abzubauen, bevor die naechste aufgebaut wird.
        time.sleep(0.2)
        if self._has_cap("arq"):
            # Kollisionsvermeidung: Haben beide Stationen Post fuereinander,
            # rufen sie nach einem Verbindungsende sonst exakt gleichzeitig an
            # und hoeren sich nicht (Connect-Timeout, live 21.11.).  Zufaellige
            # Wartezeit; ruft die Gegenstelle in der Zeit an, geht die Mail
            # ueber deren Verbindung.
            jitter = random.uniform(0, max(0, self.cfg.getint("smtp", "connect_jitter", 30)))
            end = time.time() + jitter
            while time.time() < end and self.running:
                if self.link and self.link.connected:
                    break
                time.sleep(0.5)
            pending = self._drop_invalid_recipients(self.store.pending_for(call))
            if self._mail_over_open_link(hf_call, pending):
                return
            if self.link_busy or (self.link and self.link.connected) or not self._mail_before_sync():
                self.mail_status(f"SMTP to {hf_call}: channel busy, later again.", "info")
                self.schedule_retry(call)
                return
            # Waehrend der Wartezeit kann die Mail anders zugestellt oder
            # zurueckgestellt worden sein (MeshCom-DM, Weiterleitung): neu lesen.
            pending = self._drop_invalid_recipients(self.store.pending_for(call))
            if not pending:
                return

        entry = self.mheard.get(hf_call)
        station = entry.station if entry else hf_call
        # Laufende eigene Mailverbindung (Mercury: mehrere Mails an dieselbe
        # Station in einer Sitzung statt je Mail neu anzurufen).
        open_target = ""
        owned = False
        try:
            for msg in pending:
                if not self.running:
                    return
                requested = self._relay_hf_call(
                    (msg.to_call or call).upper(),
                    forwarder=self._is_forwarder_mail(msg))
                if self._has_cap("vara"):
                    targets = self._mail_targets(requested, msg.id)
                else:
                    # SMTP-Adresse der Gegenstelle: ihr HF-Grundrufzeichen
                    # (beim Mailforwarder dessen HF-Rufzeichen, nicht das
                    # Mesh-Rufzeichen der Warteschlange) mit dem SMTP-SSID.
                    hf_base = (hf_call or call).upper().split("-")[0]
                    targets = [f"{hf_base}-{SMTP_SSID}"]
                    own = {self.cfg.smtp_call.upper(), self.cfg.local_call.upper()}
                    if targets[0].upper() in own:
                        # Gleiches Grundrufzeichen: die SMTP-Adresse der
                        # Gegenstelle ist die eigene (live 26.11.: DF4QB-6 rief
                        # fuer DF4QB-9 sich selbst als DF4QB-7 an).  Nie die
                        # eigene Adresse anrufen; die Mail bleibt fuer andere
                        # Wege (offene Verbindung, MeshCom) zurueckgestellt.
                        detail = (f"same SMTP address {targets[0]} as this station "
                                  f"(same base callsign) - not via radio SMTP")
                        self.store.mark_failed(msg.id, detail, self._retry_delay())
                        self.mail_status(f"SMTP to {msg.to_call or call}: {detail}.",
                                         "warn")
                        # sonst bliebe es beim Funkweg und MeshCom kaeme nie
                        self._radio_give_up(hf_call)
                        continue
                target = targets[0]
                current_port = self._ctx_port()
                reuse = bool(open_target and self.link and self.link.connected
                             and open_target in targets)
                if open_target and not reuse:
                    self._close_mail_link(open_target)
                    open_target = ""
                    owned = False
                    self._release_link("smtp")
                if reuse:
                    target = open_target
                    self.mercury_smtp_pending = msg
                    self.mail_status(f"Mercury mail: next mail #{msg.id} to {target} "
                                     f"over the open connection.", "info")
                    result = self._mercury_send_mail(msg)
                else:
                    # DCD: vor jedem eigenen SMTP-Anruf auf freien Kanal warten.
                    self._wait_dcd_or_report(self._ctx_port())
                    if not self._acquire_link("smtp"):
                        # Zwischen Pruefung und Anruf hat jemand den Platz belegt
                        # (Chat, eingehende Verbindung): spaeter erneut.
                        self.mail_status(f"SMTP to {target}: channel busy, later again.",
                                         "info")
                        self.schedule_retry(call)
                        return
                    owned = True
                    self.call_aborted = False
                    self.connected_event.clear()
                    self.disconnected_event.clear()
                    self.smtp_call = call
                    if self._has_cap("vara"):
                        self.mercury_smtp_pending = msg
                        self.smtp_client = None
                    else:
                        self.smtp_client = SmtpClient(
                            link=self.link,
                            message=msg,
                            local_call=self.cfg.base_call,
                            hostname=self.cfg.get("station", "hostname"),
                            timeout=self.cfg.getint("smtp", "send_timeout", 90),
                            path=self._tx_path(msg),
                            max_mail_size=self.cfg.getint("smtp", "max_mail_size", 65536),
                            extra_head=self.rmesh_envelope_extra(msg).strip(),
                        )
                        if self.kiss and hasattr(self.kiss, "set_peer_hint"):
                            self.kiss.set_peer_hint(station)
                    connected = False
                    started = False
                    busy_link = False
                    # Nie laenger als fallback_timeout anrufen (3 Versuche).
                    ctimeout = min(self.cfg.getint("smtp", "connect_timeout", 45),
                                   self.cfg.getint("smtp", "fallback_timeout", 90))
                    for idx, target in enumerate(targets):
                        if not self.running:
                            break
                        if idx:
                            self.mail_status(f"Mail #{msg.id}: {targets[idx - 1]} not "
                                             f"reachable - trying {target}.", "info")
                            if self.link and started:
                                self.link.disconnect()
                            self._wait_link_down()
                            self.connected_event.clear()
                            self.disconnected_event.clear()
                        self.mail_status(f"SMTP: connecting {target} for mail #{msg.id} ...",
                                         "info")
                        if not self.link:
                            break
                        if not self._mail_connect(target):
                            # Der Link war nicht frei (Abbau laeuft noch,
                            # eingehende Verbindung): das ist kein Funkfehler.
                            busy_link = str(getattr(self.link, "last_error", "")
                                            ).startswith("busy")
                            break
                        started = True
                        if self._wait_call(ctimeout):
                            connected = True
                            break
                        self.mail_status(
                            f"SMTP to {target}: call aborted." if self.call_aborted
                            else f"SMTP to {target}: connection timeout.", "warn")
                    if not connected:
                        if self.link and started:
                            # Nur den eigenen Anruf abbrechen, nie eine fremde
                            # (eingehende) Verbindung auf diesem Platz.
                            self.link.disconnect()
                        owned = False
                        self._release_link("smtp")
                        self.smtp_client = None
                        self.mercury_smtp_pending = None
                        if busy_link:
                            self.mail_status(f"SMTP to {target}: link not free yet, "
                                             f"later again.", "info")
                            self.store.mark_failed(msg.id, "link busy", 30)
                            self.schedule_retry(call)
                            return
                        hf_key = self._relay_hf_call(
                            msg.to_call, forwarder=self._is_forwarder_mail(msg))
                        self.call_aborted = False
                        self.store.note_attempt(msg.id, "Connect-Timeout")
                        self._radio_attempt_failed(hf_key, current_port)
                        return

                    # Ab hier besteht die eigene Mailverbindung: bei jedem
                    # Ausstieg (auch Exception) baut finally sie wieder ab.
                    open_target = target
                    if not self._has_cap("vara") and self.smtp_client is None:
                        self.mail_status(f"SMTP to {target}: client not ready.", "warn")
                        self.store.mark_failed(msg.id, "SMTP client not ready",
                                               self._retry_delay())
                        self._close_mail_link(target)
                        open_target = ""
                        owned = False
                        self._release_link("smtp")
                        self.mercury_smtp_pending = None
                        self.schedule_retry(call)
                        return
                    if self._has_cap("vara"):
                        self.mail_status(f"Mercury mail: sending mail #{msg.id} to {target}.", "info")
                        result = self._mercury_send_mail(msg)
                    else:
                        self.mail_status(f"SMTP: {target} connected, sending mail #{msg.id}.", "info")
                        client = self.smtp_client
                        result = client.run()  # blockiert diesen Dispatcher-Thread
                        if getattr(client, "compressed", None) and self.log:
                            self.log.info("SMTP: mail #%s sent compressed (%d -> %d bytes)",
                                          msg.id, *client.compressed)
                if result.ok:
                    self._radio_ok(target)
                    self.rmesh_note_handed(msg, target)
                    if self.store.mark_sent(msg.id):
                        via = "" if target == requested else f" (requested {requested})"
                        self.mail_status(f"SMTP: Mail #{msg.id} to {target} delivered{via}.", "ok")
                        self.notify(f"Mail to {target} delivered")
                elif self._is_permanent_mail_rejection(result.detail):
                    # Gegenstelle hat geantwortet und diese Mail dauerhaft
                    # abgelehnt (55x / MAILERR): kein Funkfehler (Befund H8).
                    self._radio_ok(target)
                    if self.store.mark_undeliverable(msg.id, result.detail):
                        self.mail_status(
                            f"SMTP: Mail #{msg.id} to {target} rejected permanently "
                            f"({result.detail}) - marked undeliverable.", "warn")
                        self._bounce(msg, f"{target} rejected the mail: {result.detail}")
                else:
                    # Auch ein temporaerer SMTP-Fehler/Abbruch ist ein erfolgloser Funkversuch.
                    self.store.note_attempt(msg.id, result.detail)
                    self.mail_status(f"SMTP: Mail #{msg.id} failed: {result.detail}", "warn")
                    self._radio_attempt_failed(
                        self._relay_hf_call(
                            msg.to_call, forwarder=self._is_forwarder_mail(msg)),
                        current_port)
                self.smtp_client = None
                self.mercury_smtp_pending = None
                if (result.ok and self._has_cap("vara") and self.link
                        and self.link.connected):
                    # Mercury: Verbindung fuer die naechste Mail an dieselbe
                    # Station offen halten (eine Sitzung statt je Mail).
                    open_target = target
                    continue
                self._close_mail_link(target)
                open_target = ""
                owned = False
                self._release_link("smtp")
                if not result.ok:
                    break
        finally:
            if open_target:
                self._close_mail_link(open_target)
            if owned or open_target:
                # Auch nach einem Fehler (Exception) den Platz freigeben, sonst
                # bliebe der Port bis zum Neustart "busy".
                self.smtp_client = None
                self.mercury_smtp_pending = None
                self._release_link("smtp")

    MAIL_LINK_DOWN_TIMEOUT = 60.0

    def _wait_link_down(self, timeout: Optional[float] = None) -> bool:
        """Warten, bis der Link des Kontexts wirklich getrennt ist.

        ``disconnected_event`` allein reicht nicht: bei Mercury dauert der
        Abbau auf Kurzwelle oft laenger als 10 s; der naechste Anruf
        scheiterte dann mit "busy" und galt als Funkfehler (Review 28.11.).
        """
        timeout = self.MAIL_LINK_DOWN_TIMEOUT if timeout is None else timeout
        deadline = time.time() + max(0.0, timeout)
        while time.time() < deadline and self.running:
            link = self.link
            state = getattr(link, "state", "disconnected") if link else "disconnected"
            if state == LinkState.DISCONNECTED or str(state) == "disconnected":
                return True
            self.disconnected_event.wait(0.5)
        return False

    def _close_mail_link(self, target: str) -> None:
        """Eigene Mailverbindung abbauen und das Ende abwarten.

        Eine Verbindung zu einer anderen Station auf diesem Platz bleibt
        unberuehrt (und wird auch nicht abgewartet)."""
        link = self.link
        if link is None:
            return
        state = getattr(link, "state", "")
        peer = (getattr(link, "peer_call", "") or "").upper()
        ours = not target or not peer or peer == target.upper()
        if getattr(link, "connected", False) or state in (
                LinkState.CONNECTING, "connecting", LinkState.DISCONNECTING,
                "disconnecting"):
            if not ours:
                return
            if state not in (LinkState.DISCONNECTING, "disconnecting"):
                link.disconnect()
            self._wait_link_down()

    def deliver_via(self, relay: str) -> None:
        """Mails ueber eine Weiterleitungsstation (Mailserver) zustellen."""
        relay = relay.upper()
        candidates = self._radio_candidates(relay)
        port = candidates[0] if candidates else self.route_port(relay)
        with self._reserved_slot(port) as index, self.port_context(port, index):
            self._deliver_via(relay, candidates)

    def _deliver_via(self, relay: str, candidates=None) -> None:
        relay = relay.upper()
        if candidates is None:
            candidates = self._radio_candidates(relay)
        if candidates and candidates[0] is not self._ctx_port():
            # Relay nur auf einem anderen Port gehoert (Befund 8).
            with self._reserved_slot(candidates[0]) as index, \
                    self.port_context(candidates[0], index):
                self._deliver_via(relay, candidates)
            return
        fwd = self._forwarder()
        fwd_hf = self._forwarder_hf()
        if relay in (fwd, fwd_hf):
            # Der Mailforwarder laeuft nur ueber den aktuell gewaehlten Weg:
            # HF ausschliesslich unter seinem HF-Rufzeichen, sonst per Mesh
            # (_check_pending_mail).
            if self._forwarder_route() != "hf" or (fwd_hf and relay != fwd_hf):
                return
        msgs = self._drop_invalid_recipients(self._relay_candidates(relay))
        link = self.link
        if not (link and link.connected):
            # Mailserver: auch ungehoert rufen; andere Weiterleitung nur,
            # wenn sie gerade zu hoeren ist.
            is_fwd = relay in (fwd, fwd_hf)
            if (self._radio_step(relay, is_fwd) != mailroute.TRY
                    or not (is_fwd or self._radio_candidates(relay))):
                return
        if not msgs or not self._has_cap("arq"):
            # Nur Ports mit ARQ koennen eine Weiterleitungsstation anrufen
            # (Mercury ueber GNOS/1 MAIL, AX.25 ueber den Link).
            return
        link = self.link
        if link and link.connected and self.link_purpose not in ("smtp", "bbsync", "imgsync", "box", "ping"):
            peer = (getattr(link, "peer_call", "") or "").upper()
            if peer == relay:
                self._send_mails_on_link(peer, msgs, "@" + relay)
                return
        other = self._slot_with(relay)
        if other is not None:
            port = self._ctx_port()
            with self.port_context(port, other.index):
                if (self.link and self.link.connected
                        and self.link_purpose not in ("smtp", "bbsync", "imgsync", "box", "ping")):
                    self._send_mails_on_link(relay, msgs, "@" + relay)
                else:
                    self.schedule_retry("@" + relay)
            return
        deadline = time.time() + self.cfg.getint("smtp", "connect_timeout", 45)
        while self.link_busy and time.time() < deadline and self.running:
            time.sleep(0.5)
        if self.link_busy or (self.link and self.link.connected) or not self._mail_before_sync():
            self.schedule_retry("@" + relay)
            return
        jitter = random.uniform(0, max(0, self.cfg.getint("smtp", "connect_jitter", 30)))
        end = time.time() + jitter
        while time.time() < end and self.running:
            if self.link and self.link.connected:
                break
            time.sleep(0.5)
        if self.link and self.link.connected:
            peer = (getattr(self.link, "peer_call", "") or "").upper()
            if peer == relay and self.link_purpose not in ("smtp", "bbsync", "imgsync", "box", "ping"):
                self._send_mails_on_link(
                    peer, self._drop_invalid_recipients(self._relay_candidates(relay)),
                    "@" + relay)
            else:
                self.schedule_retry("@" + relay)
            return
        msgs = self._drop_invalid_recipients(self._relay_candidates(relay))
        if not msgs:
            return
        # DCD: vor dem eigenen Weiterleitungsanruf auf freien Kanal warten.
        self._wait_dcd_or_report(self._ctx_port())
        if not self._acquire_link("smtp"):
            # Inzwischen belegt (Chat, eingehende Verbindung): spaeter.
            self.schedule_retry("@" + relay)
            return
        connected = False
        failed = False
        try:
            self.call_aborted = False
            self.connected_event.clear()
            self.disconnected_event.clear()
            self.smtp_call = relay
            self.mercury_smtp_pending = msgs[0]
            self.smtp_client = None
            ids = ", ".join(f"#{m.id}" for m in msgs)
            self.mail_status(f"SMTP: connecting {relay} (forwarding) for mail {ids} ...", "info")
            started = bool(self.link and self._mail_connect(relay))
            busy_link = (not started and self.link is not None
                         and str(getattr(self.link, "last_error", "")).startswith("busy"))
            connected = started and self._wait_call(min(
                self.cfg.getint("smtp", "connect_timeout", 45),
                self.cfg.getint("smtp", "fallback_timeout", 90)))
            if busy_link:
                # Link noch im Abbau/fremd belegt: kein Funkfehler.
                self.mail_status(f"SMTP to {relay}: link not free yet, later again.", "info")
            elif not connected:
                self.mail_status(f"SMTP to {relay}: connection timeout.", "warn")
                for m in msgs:
                    self.store.note_attempt(m.id, f"Forwarding {relay}: connect timeout")
                self.call_aborted = False
                failed = True
            else:
                for m in msgs:
                    if not (self.link and self.link.connected and self.running):
                        failed = True
                        break
                    self.mercury_smtp_pending = m
                    label = "Mercury mail" if self._has_cap("vara") else "AX.25 mail"
                    self.mail_status(f"{label}: sending mail #{m.id} to {m.to_call} "
                                f"via {relay}.", "info")
                    result = self._mercury_send_mail(m)
                    if result.ok:
                        self._radio_ok(relay)
                        if self.store.mark_sent(m.id):
                            self.mail_status(f"SMTP: Mail #{m.id} to {m.to_call} via {relay} "
                                             f"handed over.", "ok")
                    elif self._is_permanent_mail_rejection(result.detail):
                        self._radio_ok(relay)
                        if self.store.mark_undeliverable(
                                m.id, f"Forwarding {relay}: {result.detail}"):
                            self.mail_status(
                                f"SMTP: Mail #{m.id} via {relay} rejected permanently "
                                f"({result.detail}) - marked undeliverable.", "warn")
                            self._bounce(m, f"{relay} rejected the mail: {result.detail}")
                    elif "not for this station" in (result.detail or "").lower():
                        self._radio_ok(relay)
                        self.store.mark_failed(
                            m.id, f"Forwarding {relay}: {result.detail}",
                            self._retry_delay())
                        self.mail_status(
                            f"SMTP: Mail #{m.id} via {relay} refused ({result.detail}).",
                            "warn")
                    else:
                        self.store.note_attempt(m.id, f"Forwarding {relay}: {result.detail}")
                        failed = True
                        self.mail_status(f"SMTP: Mail #{m.id} via {relay} failed: "
                                    f"{result.detail}", "warn")
                        break
            if started:
                # Nur die eigene Verbindung abbauen (nie eine fremde auf
                # diesem Platz) und ihr Ende wirklich abwarten.
                self._close_mail_link(relay)
        finally:
            # Auch nach einer Exception den Platz freigeben.
            self.mercury_smtp_pending = None
            self._release_link("smtp")
        if failed:
            self._radio_attempt_failed(relay, self._ctx_port())
        elif not connected:
            self.schedule_retry("@" + relay)

    def _mail_link_protocol_busy(self) -> bool:
        return (self.mode in ("smtp-client", "smtp-server")
                or self.smtp_server is not None or self.smtp_client is not None)

    def _send_mails_on_link(self, peer: str, msgs, retry_key: str) -> None:
        if self._mail_link_protocol_busy():
            self.schedule_retry(retry_key)
            return
        msgs = self._drop_invalid_recipients(list(msgs))
        if self.file_sender is not None or getattr(self, "_mail_on_link", False):
            self.schedule_retry(retry_key)
            return
        self._mail_on_link = True
        try:
            for m in msgs:
                if not (self.link and self.link.connected and self.running):
                    break
                via = "" if m.to_call.split("-")[0] == peer.split("-")[0] else f" via {peer}"
                self.mail_status(f"Mail #{m.id} to {m.to_call}{via} via the existing "
                            f"connection ...", "info")
                result = self._mercury_send_mail(m)
                if result.ok:
                    if self.store.mark_sent(m.id):
                        self.mail_status(f"SMTP: Mail #{m.id} to {m.to_call}{via} delivered.", "ok")
                        self.notify(f"Mail to {m.to_call} delivered")
                else:
                    self.store.mark_failed(m.id, result.detail, self._retry_delay())
                    self.mail_status(f"SMTP: Mail #{m.id} failed: {result.detail}", "warn")
                    self.schedule_retry(retry_key)
                    break
        finally:
            self._mail_on_link = False
            self.mercury_smtp_pending = None

    def _mail_over_open_link(self, call: str, pending) -> bool:
        """Mail ueber die bestehende ARQ-Verbindung zur Zielstation.

        Steht bereits eine Verbindung (Chat) mit derselben Station, geht die
        Mail sofort darueber (GNOS/1 MAIL, der Empfaenger nimmt sie in jedem
        Modus an) statt erst nach Verbindungsende eine neue aufzubauen.
        Das gilt fuer Mercury/VARA und fuer AX.25: ``ChatProtocol`` wertet
        ``GNOS/1 MAIL`` in jedem Modus aus, nicht nur bei Mercury.  Mit
        mehreren Links je Port (Phase 6) wird der Link zum Empfaenger
        gewaehlt, nicht der aktuelle Slot.
        """
        pending = self._drop_invalid_recipients(list(pending or []))
        if not self._has_cap("arq") or not pending:
            return False
        port = self._ctx_port()
        open_slots = []
        for s in port.slots:
            link = s.link
            if link is None or not getattr(link, "connected", False):
                continue
            if (getattr(s, "purpose", "chat") in ("smtp", "bbsync", "imgsync", "box", "ping")
                    or s.session.mode in ("smtp-client", "smtp-server")
                    or s.session.smtp_server is not None or s.session.smtp_client is not None):
                continue
            if not self._slot_peer_is_gnos(port, s):
                continue
            # Mailbox- und Convers-Verbindungen nehmen keine Mail an: weder
            # die eigenen (hier laeuft die BBS bzw. der Raum) noch die zu
            # einer fremden (sonst "timeout waiting for MAILOK").
            session = getattr(s, "session", None)
            if session is not None and (
                    session.box is not None
                    or {"mailbox", "room"} & set(session.peer_caps or ())):
                continue
            peer = (getattr(link, "peer_call", "") or "").upper()
            # Auch vor dem HELLO der Gegenstelle: -10/-11 nehmen keine Mail an.
            if peer and not self._is_service_call(peer):
                open_slots.append((s, peer))
        if not open_slots:
            return False

        def pick(to_call: str):
            # Zuerst die Verbindung zum exakten Empfaenger (live 26.11.:
            # Mail an DL4QB-8 ging sonst ueber die Verbindung zu DL4QB-5,
            # weil beide dasselbe Grundrufzeichen haben); sonst wie bisher
            # eine Verbindung zum Grundrufzeichen.
            want = (to_call or call or "").upper()
            for s, peer in open_slots:
                if peer == want:
                    return s, peer
            base = want.split("-")[0]
            for s, peer in open_slots:
                if peer.split("-")[0] == base:
                    return s, peer
            return None

        groups: dict = {}
        for msg in pending:
            chosen = pick(getattr(msg, "to_call", "") or call)
            if chosen is None:
                continue
            slot, peer = chosen
            groups.setdefault(slot.index, (slot, peer, []))[2].append(msg)
        if not groups:
            return False
        handled = False
        for slot, peer, msgs in groups.values():
            with self.port_context(port, slot.index):
                if self._mail_over_slot(peer, msgs, slot):
                    handled = True
        return handled

    def _mail_over_slot(self, call: str, pending, slot) -> bool:
        link = slot.link
        if (not link or not link.connected or self._mail_link_protocol_busy()
                or self.link_purpose in ("smtp", "bbsync", "imgsync", "box", "ping")):
            return False
        peer = (getattr(link, "peer_call", "") or "").upper()
        if not peer or peer.split("-")[0] != call.upper().split("-")[0]:
            return False
        if self.file_sender is not None or getattr(self, "_mail_on_link", False):
            # Laufender Dateitransfer/Mailversand: spaeter erneut versuchen.
            self.schedule_retry(call)
            return True
        self._mail_on_link = True
        try:
            for msg in pending:
                if not (link.connected and self.running):
                    break
                self.mail_status(f"Mail #{msg.id} to {peer} via the existing "
                            f"connection ...", "info")
                result = self._mercury_send_mail(msg)
                if result.ok:
                    if self.store.mark_sent(msg.id):
                        self.mail_status(f"SMTP: Mail #{msg.id} to {peer} delivered.", "ok")
                        self.notify(f"Mail to {peer} delivered")
                else:
                    self.store.mark_failed(msg.id, result.detail, self._retry_delay())
                    self.mail_status(f"SMTP: Mail #{msg.id} failed: {result.detail}",
                                "warn")
                    self.schedule_retry(call)
                    break
        finally:
            self._mail_on_link = False
            self.mercury_smtp_pending = None
        return True

    def _slot_with(self, call: str, port=None):
        """Platz des Ports, der schon eine Verbindung (auch im Aufbau) zu
        genau diesem Rufzeichen hat; sonst ``None``."""
        port = port or self._ctx_port()
        finder = getattr(port, "find_slot_for_call", None)
        if not callable(finder) or self._has_cap("vara", port):
            return None
        return finder(call)

    def _mail_slot_with_base(self, call: str, port=None):
        """Anderer Platz des Ports mit aktiver Mailverbindung zum selben
        Grundrufzeichen (V4: Chat und Convers sperren nicht)."""
        port = port or self._ctx_port()
        if self._has_cap("vara", port):
            return None
        base = (call or "").strip().upper().split("-")[0]
        if not base:
            return None
        cur_index = self._ctx_slot(port)
        for slot in list(getattr(port, "slots", None) or []):
            if slot.index == cur_index:
                continue
            link = slot.link
            if link is None or not _port_link_active(link):
                continue
            peer = (getattr(link, "peer_call", "") or "").upper()
            if not peer or peer.split("-")[0] != base:
                continue
            sess = slot.session
            if (sess.mode in ("smtp-server", "smtp-client")
                    or getattr(slot, "purpose", "") == "smtp"
                    or sess.smtp_server is not None
                    or sess.smtp_client is not None):
                return slot
        return None

    def _mail_connect(self, target: str) -> bool:
        """Anruf fuer die Mail: AX.25 hoechstens ``RF_ATTEMPTS`` SABM.

        Nie eine Station anrufen, zu der ein anderer Platz schon verbunden
        ist: gleiche Adressen -> die Gegenstelle setzt die laufende Verbindung
        zurueck, und ihr UA landet beim alten Platz (live 27.11., DL4YEL).
        Ebenso nicht rufen, solange zum selben Grundrufzeichen schon eine
        Mailverbindung laeuft (Befund V4, live 29.11. DL1YPJ)."""
        if (self._slot_with(target) is not None
                or self._mail_slot_with_base(target) is not None):
            self.log.info("not calling %s: already connected on this port", target)
            if self.link is not None:
                # Als "busy" kennzeichnen, nicht als Funk-Timeout sperren (M5).
                self.link.last_error = "busy (peer already connected)"
            return False
        if self._has_cap("vara"):
            return self.link.connect(target)
        try:
            return self.link.connect(target, tries=self.RF_ATTEMPTS)
        except TypeError:
            return self.link.connect(target)

    def _retry_delay(self) -> float:
        """Wiederholabstand mit Zufallsanteil (bis +50 %), damit zwei
        Stationen mit Post fuereinander nicht im Gleichtakt anrufen."""
        base = max(30, self.cfg.getint("smtp", "retry_interval", 120))
        return base + random.uniform(0, base / 2)

    def _retry_soon(self, delay: float = 2.0) -> None:
        """Kurz warten und die Wegwahl neu rechnen (naechster Port/MeshCom)."""
        def check() -> None:
            if not self._stop.is_set():        # beendet: Datenbank ist zu
                self._check_pending_mail()

        timer = threading.Timer(delay, check)
        timer.daemon = True
        timer.start()

    def schedule_retry(self, call: str) -> None:
        delay = self._retry_delay()
        if self.smtp_timer:
            return
        port = self._ctx_port()
        slot = self._ctx_slot(port)
        self.smtp_timer = threading.Timer(delay, self._retry_timer,
                                          args=(call, port, slot))
        self.smtp_timer.daemon = True
        self.smtp_timer.start()

    def _retry_timer(self, call: str, port: Optional[RadioPort] = None,
                     slot: int = 0) -> None:
        if port is not None:
            # Derselbe Slot wie beim Planen: sonst bliebe dessen smtp_timer
            # gesetzt und jede weitere Wiederholung von dort ginge verloren.
            with self.port_context(port, slot):
                self.smtp_timer = None
                if self.running:
                    self.dispatcher.schedule(call)
            return
        self.smtp_timer = None
        if self.running:
            self.dispatcher.schedule(call)

    # ==================================================================
    # MHeard-Ausloeser
    # ==================================================================
    def on_station_heard(self, entry: MheardEntry) -> None:
        fwd = self._forwarder()
        fwd_hf = self._forwarder_hf()
        if (fwd and entry.station.upper() in (fwd, fwd_hf)
                and self._relay_candidates(fwd)):
            self.log.info("MHeard: mailforwarder %s heard - mail waiting", fwd)
            route = self._forwarder_route()
            if route == "hf":
                self.dispatcher.schedule("@" + (fwd_hf or fwd))
            elif route == "mesh":
                self.dispatcher.schedule("@" + fwd)
        if self.store.pending_for(entry.call):
            self.log.info("MHeard: %s heard - mail waiting", entry.station)
            self.dispatcher.schedule(entry.call)
        self._maybe_broadcast_mheard(entry)

    BACKUP_EVERY = 86400.0

    def _backup_databases(self, now: Optional[float] = None) -> None:
        """Datenbanken, Konfiguration und Zustaende sichern: beim Start und alle 24 h."""
        now = time.time() if now is None else now
        keep = self.cfg.getint("paths", "backup_keep", 0)
        if keep <= 0:
            return
        if now - self._last_backup < self.BACKUP_EVERY:
            return
        self._last_backup = now
        cfg_dir = self.cfg.path.resolve().parent
        data_dir = Path(self.cfg.mailbox_path).parent
        mheard_raw = (self.cfg.get("paths", "mheard", "") or "").strip()
        # Web-Zertifikat/Schluessel: die tatsaechlich benutzten (konfiguriertes
        # Paar) oder die selbsterzeugten neben der gnos.ini.
        web_cert = (self.cfg.get("web", "cert_file", "") or "").strip()
        web_key = (self.cfg.get("web", "key_file", "") or "").strip()
        if web_cert and web_key:
            web_files = (Path(web_cert).expanduser(), Path(web_key).expanduser())
        else:
            web_files = (cfg_dir / "web-cert.pem", cfg_dir / "web-key.pem", cfg_dir / "web-ca.pem")
        config_files = (
            self.cfg.path,
            cfg_dir / "radios.json",
            cfg_dir / "bbs_sync.ini",
            cfg_dir / "bbs_users.ini",
            cfg_dir / "bbs_fwd.ini",
            cfg_dir / "mailgw.ini",
            cfg_dir / "mailgw_users.ini",
            cfg_dir / "meshpromo.txt",
            cfg_dir / "bcadmin.key",
            cfg_dir / "mercury.ini",
            *web_files,
            *backup.direwolf_config_paths(self.cfg.ports(), cfg_dir),
        )
        state_files = (
            data_dir / "broadcasts.json",
            Path(mheard_raw).expanduser() if mheard_raw else None,
            data_dir / "mesh_dm_history.json",
            data_dir / "mesh_notice_state.json",
            cfg_dir / "meshpromo.json",
            data_dir / "meshcom_seen.json",
            data_dir / "mesh_groups.json",
            data_dir / "bc_block.json",
            data_dir / "bc_revoke.json",
            data_dir / "bc_deleted.json",
            data_dir / "mesh_live.json",
            data_dir / "mail_monitor.jsonl",
            Path(self.cfg.bbs_data_dir) / "bbs_fwd.jsonl",
            Path(self.cfg.bbs_data_dir) / "bbsync_check.json",
            self.cfg.room_history_path,
            data_dir / "hourly_broadcast.json",
            data_dir / "web_stats.json",
            self.bbs_server_rubrics_path(),
            Path(self.cfg.log_path).expanduser().parent / "ukw_fairness.jsonl",
        )
        receive_raw = (self.cfg.get("files", "receive_dir", "") or "").strip()
        receive_dir = (Path(receive_raw).expanduser() if receive_raw
                       else data_dir / "received")
        try:
            backup.backup(self.cfg.backup_dir, self.cfg.mailbox_path,
                          self.cfg.bbs_data_dir,
                          keep=keep,
                          log=self.log,
                          extra=(data_dir / "mailgw.db", data_dir / "images" / "images.db",
                                 data_dir / "aprs.db"),
                          config_files=config_files,
                          state_files=state_files,
                          images_dir=data_dir / "images",
                          extra_dirs=((Path(self.cfg.bbs_data_dir) / "7plus", "bbs-7plus"),
                                      (receive_dir, "received")))
        except Exception:
            self.log.exception("backup of the mail databases")

    # ==================================================================
    # Hintergrund: Timer und Fake-Traffic
    # ==================================================================
    def _run_timer(self) -> None:
        last_check = 0.0
        last_beacon: dict[str, float] = {}
        while not self._stop.wait(1.0):
            now = time.time()
            try:
                self._check_mail_stall(now)
            except Exception:
                self.log.exception("mail stall check")
            try:
                self._check_chat_idle(now)
            except Exception:
                self.log.exception("chat idle check")
            try:
                self._tick_boxes(now)
            except Exception:
                self.log.exception("mailbox tick")
            try:
                self._tick_bbs_sync(now)
                self._tick_bbs_fwd(now)
            except Exception:
                self.log.exception("bbs sync tick")
            try:
                self._tick_bbs_expire(now)
            except Exception:
                self.log.exception("mailbox expiry")
            try:
                self._tick_bcsync(now)
            except Exception:
                self.log.exception("broadcast sync tick")
            try:
                self._prune_broadcasts(now)
            except Exception:
                self.log.exception("broadcast expiry")
            try:
                self._tick_meshsync(now)
            except Exception:
                self.log.exception("mesh sync tick")
            try:
                self._tick_imgsync(now)
            except Exception:
                self.log.exception("image sync tick")
            try:
                self._tick_rmesh(now)
            except Exception:
                self.log.exception("mesh routing tick")
            try:
                _relay = getattr(self, "_relay_manager", None)
                if _relay is not None:
                    _relay.tick(now)
            except Exception:
                self.log.exception("relay tick")
            try:
                self._tick_meshpromo(now)
            except Exception:
                self.log.exception("meshcom hint tick")
            try:
                self._tick_aprs(now)
            except Exception:
                self.log.exception("aprs tick")
            try:
                self._tick_hourly_broadcast(now)
            except Exception:
                self.log.exception("hourly broadcast tick")
            try:
                self._tick_mailgw_forward(now)
            except Exception:
                self.log.exception("mailgw forward")
            try:
                self._tick_stats(now)
            except Exception:
                self.log.exception("traffic statistics")
            running = [p for p in self.ports.values()
                       if getattr(p, "running", False)]
            for port in running:
                for slot in list(getattr(port, "slots", None) or [])[1:]:
                    # Convers-Einladungen auf weiteren Verbindungen laufen
                    # ebenfalls ab (Review 27.11.).
                    with self.port_context(port, slot.index):
                        try:
                            self._expire_invite()
                        except Exception:
                            self.log.exception("invite expiry")
                with self.port_context(port):
                    try:
                        self._expire_invite()
                    except Exception:
                        self.log.exception("invite expiry")
                    try:
                        self._check_hf_link()
                    except Exception:
                        self.log.exception("HF link check")
                    try:
                        self._tick_ukw_fairness(port, now)
                    except Exception:
                        self.log.exception("UKW fairness tick")
                    ensure = getattr(port, "ensure_modem", None)
                    if callable(ensure):
                        try:
                            ensure()
                        except Exception:
                            self.log.exception("modem watchdog")
            try:
                self._expire_dm_ask()
            except Exception:
                self.log.exception("dm ask expiry")
            try:
                self._expire_mesh_chats(now)
            except Exception:
                self.log.exception("mesh chat expiry")
            try:
                self._refresh_review()
            except Exception:
                self.log.exception("review window")
            try:
                self._check_mesh_convers()
            except Exception:
                self.log.exception("mesh convers check")
            if now - last_check >= 30 or self._kick_now:
                last_check = now
                self._kick_now = False
                kicked = set(self._kick_mail)
                try:
                    self._check_pending_mail()
                except Exception:
                    self.log.exception("pending mail check")
                finally:
                    self._kick_mail.difference_update(kicked)
            try:
                self._backup_databases(now)
            except Exception:
                self.log.exception("database backup")
            if now - self._last_mheard_save >= 60 and len(self.mheard):
                self._last_mheard_save = now
                try:
                    self.mheard.save(self.mheard_path)
                except Exception:
                    pass
            if now - self._last_mheard_refresh >= 60:
                try:
                    self._refresh_mheard()
                except Exception:
                    self.log.exception("mheard window")
            # Bake je Port: [port:<name>] beacon_* vor [beacon] (im
            # Altbetrieb enthaelt der Portwert bereits die [beacon]-Werte).
            for port in running:
                port_cfg = port.cfg
                interval = port_cfg.beacon_interval
                if not port_cfg.beacon_enabled or not port.caps:
                    interval = 0
                last = last_beacon.get(port.name)
                if interval <= 0:
                    last_beacon[port.name] = now
                    continue
                # Erste Funkbake sofort nach dem Start, sobald der Kanal des
                # Ports steht (nur Funk; MeshCom ist davon unberuehrt).
                if last is None and not self._beacon_channel_ready(port):
                    continue
                if last is None or now - last >= interval:
                    last_beacon[port.name] = now
                    with self.port_context(port):
                        # Broadcasts werden nur im Leerlauf empfangen;
                        # waehrend einer ARQ-Sitzung waere der Beacon nutzlos.
                        if not (self.link and self.link.connected):
                            try:
                                self.cmd_beacon("", silent=True)
                            except Exception:
                                self.log.exception("beacon")
            # Funkgeraete-Profile: Frist des Probebetriebs pruefen.  Ist sie
            # abgelaufen, setzt tick() zurueck und ein Neustart wird angestossen
            # (nie waehrend einer Aussendung; sonst spaeter erneut versuchen).
            try:
                from . import radios
                if radios.tick(self.cfg, now):
                    self._radio_restart_pending = True
            except Exception:
                self.log.exception("radio profile tick")
            if getattr(self, "_radio_restart_pending", False):
                self._maybe_restart_for_radio()
            # Funkgeraete-Hintergrundpruefung: 60 s nach Start, dann alle
            # 10 Minuten.  Nie waehrend einer Aussendung/Verbindung und nie,
            # solange ein Scan/Test der Weboberflaeche laeuft (gleiches Lock).
            if now >= getattr(self, "_radio_check_next", now + self._RADIO_CHECK_FIRST):
                if self._radio_check_should_run():
                    self._start_radio_check()
                    self._radio_check_next = now + self._RADIO_CHECK_INTERVAL
                else:
                    # verschoben (Aussendung/Verbindung): bald erneut versuchen
                    self._radio_check_next = now + self._RADIO_CHECK_RETRY

    def _radio_check_should_run(self) -> bool:
        """Ob die Hintergrundpruefung jetzt laufen darf (sonst verschieben)."""
        def deferred(reason):
            if getattr(self, "_radio_check_deferred", None) != reason:
                self.log.info("radio check: deferred reason=%s", reason)
                self._radio_check_deferred = reason
            return False

        if self.simple_ui:
            return deferred("simple_ui")
        from . import radios
        data = radios._load(self.cfg)
        if not data:
            return deferred("no_profiles")
        active = radios._find_profile(data, data.get("active"))
        if active is None:
            return deferred("no_active_profile")
        if not (active.get("ident") or {}).get("model"):
            return deferred("no_profile_identity")
        own_ports = radios.own_modem_ptt_ports(
            self.cfg, getattr(self, "ports", {}).values())
        if radios.cat_port_used_by_ports(active, own_ports):
            return deferred("cat_port_used_by_own_modem")
        if time.time() - float(getattr(self, "_last_tx_ts", 0.0) or 0.0) \
                < self._RADIO_CHECK_TX_QUIET:
            return deferred("recent_transmission")
        if self._active_links_all():
            return deferred("active_connections")
        if getattr(self, "_radio_check_deferred", None):
            self.log.info("radio check: deferred check ready again profile=%r", active.get("id"))
            self._radio_check_deferred = None
        return True

    def _start_radio_check(self) -> None:
        t = threading.Thread(target=self._radio_background_check,
                             name="gnos-radio-check", daemon=True)
        t.start()

    def _radio_background_check(self) -> None:
        """Prueft das aktive Geraet in einem eigenen Thread (gemeinsames Lock)."""
        from . import radios
        from .web import radios as webradios
        if not webradios._LOCK.acquire(blocking=False):
            self.log.info("radio check: skipped because profile operation is in progress")
            return
        try:
            own_ports = radios.own_modem_ptt_ports(
                self.cfg, getattr(self, "ports", {}).values())
            check = radios.background_check(self.cfg, busy_ports=own_ports)
            check["ts"] = time.time()
            self._radio_check = check
        except Exception:
            self.log.exception("radio background check")
        finally:
            webradios._LOCK.release()

    def _maybe_restart_for_radio(self) -> None:
        """Neustart nach einem Rueckfall des Funkgeraete-Profils anstossen."""
        from .web import stationsetup as websetup
        # force=True: eine laufende Verbindung wird getrennt, eine laufende
        # Aussendung wird trotzdem abgewartet (nie mitten in der Sendung).
        code, _res = websetup.request_restart(self, force=True)
        if code == 200:
            self._radio_restart_pending = False

    def _beacon_channel_ready(self, port) -> bool:
        transport = (getattr(port, "beacon_kiss", None)
                     if self._has_cap("broadcast", port)
                     else getattr(port, "transport", None))
        try:
            return bool(transport and transport.is_connected())
        except Exception:
            return False

    # ==================================================================
    # MeshCom (EXTUDP)
    # ==================================================================
    def _start_meshcom(self) -> None:
        self._meshcom_bind_error = ""
        if not self.cfg.getbool("meshcom", "enabled", False):
            return
        from . import meshcom as meshmod

        def ips(key: str) -> tuple[str, ...]:
            return tuple(x.strip() for x in self.cfg.get("meshcom", key, "").split(",")
                         if x.strip())

        node_ip = self.cfg.get("meshcom", "node_ip", "").strip()
        node_call = self.cfg.get("meshcom", "node_call", "").strip().upper()
        if not node_ip or not node_call:
            self.system("MeshCom: node_ip and node_call missing, interface off.",
                        "warn")
            return
        gw = meshmod.MeshComGateway(
            node_ip=node_ip,
            node_call=node_call,
            own_call=lambda: self.cfg.mesh_call,
            port=self.cfg.getint("meshcom", "port", meshmod.DEFAULT_PORT),
            tx_port=meshmod.DEFAULT_PORT,
            bind=self.cfg.get("meshcom", "bind", "0.0.0.0"),
            accept_ips=ips("accept_ips") or (node_ip,),
            monitor_ips=ips("monitor_ips"),
            prefix=self.cfg.get("meshcom", "prefix", "hf:"),
            tx_delay=float(self.cfg.getint("meshcom", "tx_delay", 10)),
            ack_timeout=float(self.cfg.getint("meshcom", "ack_timeout", 120)),
            retries=self.cfg.getint("meshcom", "retries", 0),
            on_message=self.on_mesh_message,
            on_status=self.on_mesh_status,
            on_trace=lambda text: self._log_monitor("MESH", None, error=text),
            on_raw=self._on_mesh_raw,
            logger=self.log,
        )
        gw.is_open = self._mesh_channel_open
        gw.pickup_ok = self._mesh_pickup_ok
        # DM ohne Kennung: Haltezeit je Absender und Rueckfrage (0.22.18).
        gw.hold_window = self._mesh_hold_window
        gw.on_held = self.on_held
        # Im Mesh mit eigenem Rufzeichen (mesh_call): hf:<HF-Rufzeichen> gilt
        # weiter; alte BBS-Befehle auch an das Grundrufzeichen des Knotens.
        if self.cfg.mesh_call != self.cfg.local_call:
            gw.alt_calls = (self.cfg.local_call,)
        if self._legacy_words():
            gw.dst_alias = (node_call.split("-")[0],)
        gw.on_node_call = self._on_mesh_node_call
        if self.cfg.bbs_enabled:
            gw.box_call = self.cfg.bbs_call
        # Bereits empfangene DMs ueber Neustarts merken (Knoten wiederholt).
        gw.dedup = meshmod.Dedup(path=str(self.cfg.mailbox_path.parent / "meshcom_seen.json"))
        loaded = gw.dedup.load()
        if loaded:
            self.log.info("MeshCom: %d known messages loaded", loaded)
        # Spaete Quittungen mindestens so lange annehmen wie Mails warten.
        gw.late_window = max(gw.late_window,
                             float(self.cfg.getint("meshcom", "mail_ack_wait", 900)))
        stream_file = self.cfg.get("meshcom", "stream_file", "").strip()
        try:
            stream_path = (Path(stream_file).expanduser() if stream_file
                           else self.cfg.mailbox_path.parent / "meshcom_stream.log")
        except Exception:
            stream_path = None
        self.mesh_stream = meshmod.MeshStream(
            stream_path, node_call=node_call,
            keep=float(self.cfg.getint("meshcom", "stream_keep", 1800)),
            logger=self.log)
        try:
            gw.start()
        except OSError as exc:
            self._meshcom_bind_error = str(exc)
            self.system(f"MeshCom: UDP port {gw.port} not usable ({exc}). "
                        "Interface off.", "warn")
            return
        self.meshcom = gw
        self.system(f"MeshCom active: node {node_call} ({node_ip}), UDP {gw.port}, "
                    f"{len(self._mesh_windows())} mesh chats", "info")
        self._start_mesh_presence()

    def reload_meshcom(self) -> None:
        """MeshCom-Interface nach Konfigurationsaenderung im laufenden Betrieb neu laden."""
        gw = getattr(self, "meshcom", None)
        if gw is not None:
            try:
                gw.stop()
            except Exception as exc:
                self.log.warning("MeshCom stop failed: %s", exc)
            self.meshcom = None
        pres = getattr(self, "mesh_presence", None)
        if pres is not None:
            try:
                pres.stop()
            except Exception as exc:
                self.log.warning("MeshCom presence stop failed: %s", exc)
            self.mesh_presence = None
        self.mesh_stream = None
        if self.cfg.getbool("meshcom", "enabled", False) and not self.simple_ui:
            if not any(w.transport == "mesh" for w in self.windows):
                idx = max((w.index for w in self.windows), default=0) + 1
                self.windows.append(Window(idx, "Mesh 1", transport="mesh", mesh_slot=1))
            if not any(w.transport == "mesh_dm" for w in self.windows):
                idx = max((w.index for w in self.windows), default=0) + 1
                self.windows.append(Window(idx, "Mesh DM", transport="mesh_dm"))
        self._start_meshcom()
        stream_win = self._mesh_stream_window()
        if stream_win is not None:
            stream_win.seq += 1

    def _start_mesh_presence(self) -> None:
        """MeshCom-Serverlisten periodisch abfragen (Online-Status entfernter
        Stationen fuer die Mail-Zustellung per Mesh).

        Nur die Mailserver-Zentrale (``hub_mode``) holt die Listen; normale
        Stationen starten weder Thread noch HTTP-Versuch."""
        if getattr(self, "mesh_presence", None) is not None:
            return
        if not self.hub_mode():
            return
        if not (self.cfg.getbool("meshcom", "presence", True)
                and self.cfg.getbool("meshcom", "mail_via_mesh", True)):
            return
        from . import meshpresence
        urls = meshpresence.parse_urls(self.cfg.get("meshcom", "presence_urls",
                                                    meshpresence.DEFAULT_URLS))
        if not urls:
            return
        self.mesh_presence = meshpresence.PresenceList(
            urls,
            interval=float(self.cfg.getint("meshcom", "presence_interval", 1800)),
            timeout=float(self.cfg.getint("meshcom", "presence_timeout", 20)),
            user_agent=f"gnos-ng/{_gnos_version()}",
            on_status=self._on_presence_status,
            logger=self.log)
        self.mesh_presence.start()
        self.system(f"MeshCom server lists: {len(urls)} list(s), fetched every "
                    f"{self.mesh_presence.interval / 60:.0f} min", "info")

    def _on_presence_status(self, url: str, ok: bool, detail: str) -> None:
        failed = self.__dict__.setdefault("_presence_failed", set())
        if ok:
            recovered = url in failed
            failed.discard(url)
            # Ohne --msg-all nur melden, wenn sie vorher ausgefallen war.
            if self.simple_ui or (self._quiet_mode and not recovered):
                self.log.info("MeshCom server list reachable: %s (%s)", url, detail)
            else:
                self.system(f"MeshCom server list reachable: {url} ({detail})", "info")
            return
        failed.add(url)
        self.system(f"WARNING: MeshCom server list not reachable: {url} ({detail}). "
                    f"Mail via MeshCom to remote stations only partly "
                    f"possible; check the address: [meshcom] presence_urls.", "warn")
        self._log_monitor("MESH", None, error=f"Server list not reachable: {url} ({detail})")

    def _mesh_stream_window(self) -> Optional[Window]:
        return next((w for w in self.windows if w.transport == "mesh_stream"), None)

    @staticmethod
    def _mesh_dm_match(partner: str, target: str) -> bool:
        if not partner or not target:
            return False
        if "-" in target:
            return partner == target
        return partner == target or partner.split("-")[0] == target

    def _mesh_own_dsts(self) -> set[str]:
        from . import meshcom as meshmod
        calls = set()
        for raw in (
            self.cfg.local_call,
            self.cfg.mesh_call,
            getattr(self.meshcom, "node_call", "") if self.meshcom else "",
            self.cfg.get("meshcom", "node_call", ""),
        ):
            c = meshmod.norm_call(raw or "")
            if c:
                calls.add(c)
                calls.add(c.split("-")[0])
        return calls

    def _mesh_dm_window(self) -> Optional[Window]:
        return next((w for w in self.windows if w.transport == "mesh_dm"), None)

    def _mesh_dm_history_path(self) -> Path:
        return self.cfg.mailbox_path.parent / "mesh_dm_history.json"

    def _note_mesh_dm_partner(self, call: str) -> None:
        call = (call or "").strip().upper()
        if not call:
            return
        if call in self._mesh_dm_partners:
            self._mesh_dm_partners.remove(call)
        self._mesh_dm_partners.insert(0, call)
        del self._mesh_dm_partners[self.MESH_DM_KEEP:]

    def _sync_mesh_dm_partners(self) -> None:
        """Partnerliste aus den DM-Eintraegen bilden (neueste zuerst, max. 10).

        Nur echte DM-Kontakte (kein altes Ziel ohne Eintrag, kein
        Mail-/Systemverkehr); die Reihenfolge bleibt beim reinen Umschalten
        des Ziels unveraendert, damit die Schaltflaechen nicht springen."""
        partners: list[str] = []
        for rec in reversed(list(self._mesh_dm_entries)):
            partner = str(rec[2] or "").strip().upper()
            if partner and partner not in partners:
                partners.append(partner)
        self._mesh_dm_partners = partners[:self.MESH_DM_KEEP]

    def _load_mesh_dm_history(self) -> None:
        win = self._mesh_dm_window()
        if win is None:
            return
        try:
            raw = self._mesh_dm_history_path().read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        from . import meshcom as meshmod
        target = str(data.get("target") or "").strip().upper()
        self._mesh_dm_target = target
        win.full_call = target
        entries = list(data.get("entries") or [])[-self.MESH_DM_KEEP:]
        dropped = False
        for item in entries:
            if not (isinstance(item, list) and len(item) in (5, 6)):
                continue
            try:
                ts = float(item[0])
                src = str(item[1])
                partner = str(item[2]).upper()
                text = meshmod.strip_aprs_prefix(str(item[3])).strip()
                own = bool(item[4])
                acked = bool(item[5]) if len(item) > 5 else False
            except (TypeError, ValueError):
                continue
            if not own and self._is_mesh_mail_traffic(src, text):
                # Mail-/Systemverkehr (auch ueber APRS-FI, z. B. "m?") ist
                # keine Direct Message und belegt keinen DM-Platz.
                dropped = True
                continue
            self._mesh_dm_entries.append([ts, src, partner, text, own, acked])
            if not own and src:
                self._mesh_dm_last_rx = src
        # Ein gespeichertes Ziel ohne jeden echten DM-Kontakt stammt aus
        # gefiltertem Mail-/Systemverkehr oder einem alten Geisterzustand;
        # es wird verworfen, damit kein fremdes Rufzeichen als Ziel stehen
        # bleibt. Ein Ziel in den echten Eintraegen bleibt erhalten.
        cleared = False
        if target and not any(
            self._mesh_dm_match(str(rec[2] or "").strip().upper(), target)
            or self._mesh_dm_match(target, str(rec[2] or "").strip().upper())
            for rec in self._mesh_dm_entries
        ):
            self._mesh_dm_target = ""
            win.full_call = ""
            cleared = True
        self._sync_mesh_dm_partners()
        self._rebuild_mesh_dm()
        if dropped or cleared:
            self._save_mesh_dm_history()

    def _save_mesh_dm_history(self) -> None:
        if self._mesh_dm_window() is None:
            return
        path = self._mesh_dm_history_path()
        tmp = path.with_suffix(".tmp")
        payload = {
            "target": self._mesh_dm_target,
            "entries": [
                [ts, src, partner, text, own, acked]
                for ts, src, partner, text, own, acked in list(self._mesh_dm_entries)
            ],
        }
        try:
            # mehrere Threads (Eingabe, Empfang, Quittung) speichern
            with self._mesh_dm_lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
        except OSError:
            pass

    def _rebuild_mesh_dm(self) -> None:
        win = self._mesh_dm_window()
        if win is None:
            return
        target = self._mesh_dm_target
        win.full_call = target
        rows: list[tuple[str, str]] = []
        for rec in list(self._mesh_dm_entries):
            ts, src, partner, text, own = rec[:5]
            partner_s = str(partner or "").strip().upper()
            # DM-Fenster zeigt nur die Unterhaltung mit dem gewaehlten Ziel
            # (nicht die Verlaeufe anderer Partner).
            if target and not (
                self._mesh_dm_match(partner_s, target)
                or self._mesh_dm_match(target, partner_s)
            ):
                continue
            acked = bool(rec[5]) if len(rec) > 5 else False
            ts_str = time.strftime("%H:%M", time.localtime(ts))
            if own:
                mark = " \u2713" if acked else ""
                rows.append((f"{ts_str} Me -> {partner}> {text}{mark}", "tx"))
            else:
                rows.append((f"{ts_str} {src}> {text}", "rx"))
        win.set_page(rows)
        with win._lock:
            win.scroll = 0

    def cmd_dm(self, args: list[str]) -> None:
        """Antwortziel fuer das Mesh-DM-Fenster (Fenster 6) waehlen."""
        from . import meshcom as meshmod
        win = self._mesh_dm_window()
        if not args:
            if not self._mesh_dm_partners:
                msg = "No DM partners yet - use ':dm <call>' or '@<call> <text>'"
            else:
                listing = "  ".join(
                    f"{i + 1}:{c}" for i, c in enumerate(self._mesh_dm_partners[:8])
                )
                msg = f"DM partners: {listing} (:dm <call|nr|last>)"
            if win is not None and self.win is win:
                win.set_event(msg, "info")
            else:
                self.system(msg, "info")
            return
        arg = args[0].strip()
        low = arg.lower()
        if low in ("last", "r"):
            call = self._mesh_dm_last_rx or (self._mesh_dm_partners[0] if self._mesh_dm_partners else "")
            if not call:
                err = "No recent DM sender to reply to."
                if win is not None and self.win is win:
                    win.set_event(err, "warn")
                else:
                    self.system(err, "warn")
                return
        elif arg.isdigit():
            idx = int(arg)
            if not (1 <= idx <= len(self._mesh_dm_partners)):
                err = f"Invalid DM partner number '{arg}' (1..{len(self._mesh_dm_partners)})"
                if win is not None and self.win is win:
                    win.set_event(err, "warn")
                else:
                    self.system(err, "warn")
                return
            call = self._mesh_dm_partners[idx - 1]
        else:
            call = meshmod.norm_call(arg)
            if not meshmod.valid_call(call):
                err = f"Invalid callsign '{arg}' - usage: :dm <call|nr|last>"
                if win is not None and self.win is win:
                    win.set_event(err, "warn")
                else:
                    self.system(err, "warn")
                return
        # Nur das Ziel umschalten; die Partnerliste (Schaltflaechen) bleibt
        # in ihrer Reihenfolge, erst ein echter DM-Kontakt aendert sie.
        # Der sichtbare Verlauf wird immer auf das neue Ziel umgestellt.
        self._mesh_dm_target = call
        self._save_mesh_dm_history()
        if win is not None:
            self._rebuild_mesh_dm()
            win.full_call = call
            win.set_event(f"Mesh DM target: {call}", "info")
            if self.win is not win:
                self.system(f"Window {self.window_number(win)}: Mesh DM target set to {call}", "info")
        else:
            self.system(f"Mesh DM target set to {call}", "info")

    def _mesh_dm_at_input(self, win: Window, rest: str) -> None:
        from . import meshcom as meshmod
        head, _, body = rest.strip().partition(" ")
        call = meshmod.norm_call(head)
        if not meshmod.valid_call(call):
            win.set_event("Invalid callsign after '@' - use '@<call> <text>'", "warn")
            return
        changed = self._mesh_dm_target != call
        self._mesh_dm_target = call
        win.full_call = call
        self._save_mesh_dm_history()
        if changed:
            self._rebuild_mesh_dm()
        body = body.strip()
        if body:
            self._mesh_dm_send(win, body)
        else:
            win.set_event(f"Mesh DM target: {call}", "info")

    def _mesh_dm_send(self, win: Window, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if not self._mesh_dm_target:
            win.set_event("No DM target set - use ':dm <call>' or '@<call> <text>'", "warn")
            return
        if not self.meshcom:
            win.set_event("MeshCom is not active.", "warn")
            return
        from . import meshcom as meshmod
        target = self._mesh_dm_target
        try:
            lines = meshmod.build_lines(
                text,
                own_call=self.cfg.mesh_call,
                reply_prefix=False,
                test_prefix=self.cfg.get("meshcom", "test_prefix", ""),
                max_bytes=self._mesh_max_bytes(),
            )
        except ValueError as exc:
            win.set_event(f"MeshCom: {exc}", "warn")
            return
        if len(lines) > self.SHOUT_MAX_LINES:
            win.set_event(f"MeshCom: too long ({len(lines)} lines, at most "
                          f"{self.SHOUT_MAX_LINES}) - nothing sent.", "warn")
            return
        now = time.time()
        evicted = len(self._mesh_dm_entries) >= self.MESH_DM_KEEP
        record = [now, "Me", target, text, True, False]
        self._mesh_dm_entries.append(record)
        self._note_mesh_dm_partner(target)
        self._save_mesh_dm_history()
        if evicted:
            self._rebuild_mesh_dm()
            with win._lock:
                entry = win.entries[-1] if win.entries else None
        else:
            ts_str = time.strftime("%H:%M", time.localtime(now))
            line_text = f"{ts_str} Me -> {target}> {text}"
            win.add(line_text, "tx")
            with win._lock:
                entry = win.entries[-1] if win.entries else None
        win.event = None
        tag = {"mesh_dm": True, "win": win, "record": record,
               "entry": entry, "items": None}
        items = self.meshcom.send_lines(target, lines, tag=tag, track=True)
        tag["items"] = items

    def _mark_mesh_dm_acked(self, win: Window, record: list, entry) -> None:
        if len(record) > 5 and record[5]:
            return
        if len(record) > 5:
            record[5] = True
        rebuilt = False
        with win._lock:
            if entry is not None and entry in win.entries and not entry.text.endswith(" \u2713"):
                old_text = entry.text
                entry.text = f"{old_text} \u2713"
                for i in range(len(win.lines) - 1, -1, -1):
                    if win.lines[i][0] == old_text:
                        win.lines[i] = (entry.text, win.lines[i][1])
                        break
                win.seq += 1
            elif entry not in win.entries and record in self._mesh_dm_entries:
                rebuilt = True
        if rebuilt:
            self._rebuild_mesh_dm()
        self._save_mesh_dm_history()

    def _rebuild_mesh_stream(self) -> None:
        win = self._mesh_stream_window()
        if win is None:
            return
        target = self._mesh_stream_target
        if not self._mesh_stream_enabled:
            win.title = "Mesh Live (off)"
        else:
            win.title = "Mesh Live" if target == "*" else f"Mesh Live ({target})"
        win.full_call = target
        rows: list[tuple[str, str]] = []
        if self._mesh_stream_enabled:
            with self._mesh_live_lock:
                if self._mesh_live_entries:
                    items = [
                        (e["ts"], e["src"], e["dst"], e["text"],
                         bool(e.get("own", False)), e.get("origin") == "sync")
                        for e in self._mesh_live_entries
                    ]
                else:
                    items = [
                        (ts, src, dst, text, own, False)
                        for ts, src, dst, text, own in list(self._mesh_stream_entries)
                    ]
            for ts, src, dst, text, own, is_sync in items:
                if dst != target:
                    continue
                if not own and self._is_stream_ignored(text):
                    continue
                ts_str = time.strftime("%H:%M", time.localtime(ts))
                mark = f" {SYNC_MARK}" if is_sync else ""
                rows.append((f"{ts_str} {src}> {text}{mark}", "tx" if own else "rx"))
        win.set_page(rows)
        with win._lock:
            win.scroll = 0

    def cmd_mesh(self, args: list[str]) -> None:
        """Ziel/Gruppe oder on/off fuer das Mesh-Live-Fenster (Fenster 5) waehlen."""
        from . import meshcom as meshmod
        win = self._mesh_stream_window()
        if not args:
            cur = "off" if not self._mesh_stream_enabled else self._mesh_stream_target
            msg = f"Mesh Live: {cur} (:mesh * | <group> | on | off)"
            if win is not None and self.win is win:
                win.set_event(msg, "info")
            else:
                self.system(msg, "info")
            return
        sub = args[0].lower()
        if sub in ("off", "aus"):
            self._mesh_stream_enabled = False
            label = "off"
        elif sub in ("on", "an"):
            self._mesh_stream_enabled = True
            label = f"on ({self._mesh_stream_target})"
        else:
            target = args[0].strip().upper()
            if target != "*" and not re.match(r"^[A-Z0-9-]{1,9}$", target):
                err = (f"Invalid Mesh target '{args[0]}' - use '*', a group, "
                       f"'on' or 'off' (max {meshmod.MAX_DST_LEN} chars)")
                if win is not None and self.win is win:
                    win.set_event(err, "warn")
                else:
                    self.system(err, "warn")
                return
            self._mesh_stream_enabled = True
            self._mesh_stream_target = target
            label = target
        if win is not None:
            self._pending_mesh_send = None
            self._rebuild_mesh_stream()
            win.set_event(f"Mesh Live: {label}", "info")
            if self.win is not win:
                self.system(f"Window {self.window_number(win)}: Mesh Live set to {label}", "info")
        else:
            self.system(f"Mesh Live set to {label}", "info")

    def _mesh_live_prefix(self) -> str:
        """Gueltiger Absender-Vorsatz aus [meshcom] live_prefix oder leer."""
        from .config import is_valid_callsign

        raw = (self.cfg.get("meshcom", "live_prefix", "") or "").strip()
        if not raw:
            return ""
        if is_valid_callsign(raw, allow_mesh_ssid=True):
            return raw
        if getattr(self, "_live_prefix_warned", None) != raw:
            self._live_prefix_warned = raw
            if self.log:
                self.log.warning(
                    "Invalid [meshcom] live_prefix '%s' (ignored; must be a callsign).",
                    raw,
                )
        return ""

    def _mesh_stream_send(self, win: Window, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if re.match(r"^:?\s*mesh(?:\s*:|\s|$)", text, re.IGNORECASE):
            win.set_event(
                "Not sent: use ':mesh <group>', ':mesh *', ':mesh on/off'",
                "warn",
            )
            return
        if not self.mesh_node_active():
            server = self._meshsync_target() or "server"
            win.set_event(
                f"Mesh Live is read-only here (no MeshCom node) - messages come from {server} via sync.",
                "warn",
            )
            return
        if not self._mesh_stream_enabled:
            win.set_event("Mesh Live stream is off - use ':mesh on'", "warn")
            return
        if not self.mesh_node_active():
            server = self._meshsync_target() or "server"
            win.set_event(
                f"Mesh Live is read-only here (no MeshCom node) - messages come from {server} via sync.",
                "warn",
            )
            return
        if not self.meshcom:
            win.set_event("MeshCom is not active.", "warn")
            return
        from . import meshcom as meshmod
        target = self._mesh_stream_target or "*"
        prefix = self._mesh_live_prefix()
        try:
            lines = meshmod.build_lines(
                text,
                own_call=prefix or self.cfg.mesh_call,
                reply_prefix=bool(prefix),
                test_prefix=self.cfg.get("meshcom", "test_prefix", ""),
                max_bytes=self._mesh_max_bytes(),
            )
        except ValueError as exc:
            win.set_event(f"MeshCom: {exc}", "warn")
            return
        if len(lines) > self.SHOUT_MAX_LINES:
            win.set_event(f"MeshCom: too long ({len(lines)} lines, at most "
                          f"{self.SHOUT_MAX_LINES}) - nothing sent.", "warn")
            return
        self._pending_mesh_send = (target, text)
        who = "alle (*)" if target == "*" else f"Gruppe {target}"
        win.add(f"*** Du bist im MeshCom Live Fenster. Soll die Nachricht wirklich an {who} gesendet werden?", "warn")
        win.add(f"    Text: {text}", "info")
        win.add("    1 = ja (senden), 2 = Abbruch.", "info")
        win.set_event(f"Wirklich an {who} senden? (1=ja, 2=abbruch)", "warn")

    def _mesh_stream_send_now(self, win: Window, target: str, text: str,
                              *, is_dm: bool = False, lines: Optional[list[str]] = None) -> None:
        if not self.mesh_node_active():
            server = self._meshsync_target() or "server"
            win.set_event(
                f"Mesh Live is read-only here (no MeshCom node) - messages come from {server} via sync.",
                "warn",
            )
            return
        if not self.meshcom:
            win.set_event("MeshCom is not active.", "warn")
            return
        from . import meshcom as meshmod
        if lines is None:
            prefix = self._mesh_live_prefix()
            try:
                lines = meshmod.build_lines(
                    text,
                    own_call=prefix or self.cfg.mesh_call,
                    reply_prefix=bool(prefix),
                    test_prefix=self.cfg.get("meshcom", "test_prefix", ""),
                    max_bytes=self._mesh_max_bytes(),
                )
            except ValueError as exc:
                win.set_event(f"MeshCom: {exc}", "warn")
                return
        self.meshcom.send_lines(target, lines, track=False)
        now = time.time()
        self._append_mesh_stream(now, "Me", target, text, True, origin="local")
        self._stats_daily("mesh_live")
        ts_str = time.strftime("%H:%M", time.localtime(now))
        win.add(f"{ts_str} Me> {text}", "tx")
        win.event = None

    def _mesh_internet_mail(self, call: str, text: str) -> None:
        if blocklist.is_blocked(self.cfg, call):
            self._mesh_reply(call, blocklist.BLOCK_NOTICE)
            return
        if not self._mesh_submit_take(call):
            self._mesh_submit_refuse(call)
            return
        return super()._mesh_internet_mail(call, text)

    def _mesh_internet_mail_bare(self, call: str, text: str) -> None:
        """Internet-Mail ohne ``mi:``-Praefix (``adresse:betreff:text``) an
        das Gateway geben.  Netz-/APRS-FI-Wiederholungen derselben Zeile
        werden nur einmal bearbeitet (sonst Mehrfachversand und Antwortspam)."""
        if blocklist.is_blocked(self.cfg, call):
            self._mesh_reply(call, blocklist.BLOCK_NOTICE)
            return
        from . import meshcom as meshmod
        body = (text or "").strip()
        if not meshmod.is_bare_internet_command(body):
            return
        key = (call.upper(), " ".join(body.split()))
        now = time.time()
        window = self.cfg.getint("meshcom", "mail_dup_window", 7200)
        for old_key, seen in list(self._mesh_bare_mail_seen.items()):
            if now - seen > max(window, 3600):
                del self._mesh_bare_mail_seen[old_key]
        if window > 0 and now - self._mesh_bare_mail_seen.get(key, 0.0) < window:
            if self.log:
                self.log.info("MeshCom: duplicate internet mail without mi: "
                              "from %s dropped", call)
            return
        if window > 0:
            self._mesh_bare_mail_seen[key] = now
        if self.log:
            self.log.info("MeshCom: internet mail without mi: from %s", call)
        self._mesh_internet_mail(call, "mi:" + body)

    def _is_mesh_mail_traffic(self, src: str, text: str) -> bool:
        """True fuer Mail-Forwarding, Abholung (m?/m?g/gm:) und hf:-Tags."""
        from . import meshcom as meshmod
        body = (text or "").strip()
        if not body:
            return False
        low = body.lower()
        prefix = ((self.cfg.get("meshcom", "prefix", "hf:") or "").strip() or "hf:").lower()
        if low.startswith(prefix):
            return True
        if low.startswith(("gm:", "gm-error:", "gm-error ")) or meshmod.is_gnos_pickup_command(body):
            return True
        if (meshmod.is_mail_command(body) or meshmod.is_internet_command(body)
                or meshmod.is_bare_internet_command(body)
                or meshmod.is_pickup_command(body) or meshmod.page_command(body)):
            return True
        if self._mesh_pickup_ok(src, body):
            return True
        head, sep, rest = body.partition(":")
        if sep and meshmod.valid_call(head.strip()):
            rlow = rest.strip().lower()
            if rlow.startswith(("gm:", "gm-error", "msg saved", "no mail", "error:", "internet mail")):
                return True
            if meshmod.page_command(rest):
                return True
        return False

    def _on_mesh_raw(self, data: bytes, ip: str) -> None:
        if self.mesh_stream is not None:
            self.mesh_stream.add(data, ip)
        from . import meshcom as meshmod
        smsg = meshmod.parse_stream_datagram(data)
        if smsg is None:
            return
        is_dm = smsg.dst in self._mesh_own_dsts()
        if is_dm:
            if self._is_mesh_mail_traffic(smsg.src, smsg.text):
                return
            if self._mesh_channel_open(smsg.src):
                return
            if self._mesh_dm_dedup is None:
                self._mesh_dm_dedup = meshmod.Dedup(ttl=3600.0, text_ttl=60.0)
            dedup_msg = meshmod.MeshMessage(
                src=f"DM:{smsg.src}",
                text=smsg.text,
                msg_id=smsg.msg_id,
                msgnum=smsg.msgnum,
                path=smsg.path,
            )
            now = time.time()
            if self._mesh_dm_dedup.is_dup(dedup_msg, now=now):
                return
            evicted = len(self._mesh_dm_entries) >= self.MESH_DM_KEEP
            self._mesh_dm_entries.append([now, smsg.src, smsg.src, smsg.text, False, False])
            self._mesh_dm_last_rx = smsg.src
            first_target = not self._mesh_dm_target
            if first_target:
                self._mesh_dm_target = smsg.src
            self._note_mesh_dm_partner(smsg.src)
            self._save_mesh_dm_history()
            self.log.info("Mesh DM from %s -> %s: %s", smsg.src, smsg.dst, smsg.text)
            dm_win = self._mesh_dm_window()
            if dm_win is not None:
                matches = (
                    self._mesh_dm_match(smsg.src, self._mesh_dm_target)
                    or self._mesh_dm_match(self._mesh_dm_target, smsg.src)
                )
                if evicted:
                    self._rebuild_mesh_dm()
                elif matches:
                    dm_win.full_call = self._mesh_dm_target
                    ts_str = time.strftime("%H:%M", time.localtime(now))
                    dm_win.add(f"{ts_str} {smsg.src}> {smsg.text}", "rx")
                if first_target:
                    dm_win.set_event(f"DM target: {smsg.src}", "info")
                elif not matches:
                    dm_win.set_event(
                        f"New DM from {smsg.src} (reply: :dm {smsg.src} or @{smsg.src} <text>)",
                        "info",
                    )
                if dm_win is not self.win:
                    dm_win.unread += 1
            return

        if self._mesh_stream_dedup is None:
            self._mesh_stream_dedup = meshmod.Dedup(ttl=3600.0, text_ttl=60.0)
        dedup_msg = meshmod.MeshMessage(
            src=f"{smsg.dst}:{smsg.src}",
            text=smsg.text,
            msg_id=smsg.msg_id,
            msgnum=smsg.msgnum,
            path=smsg.path,
        )
        now = time.time()
        if self._mesh_stream_dedup.is_dup(dedup_msg, now=now):
            return
        if self._mesh_live_has(
            smsg.src, smsg.dst, smsg.msgnum or smsg.msg_id or None, now=now
        ):
            self.log.debug(
                "mesh live: duplicate %s>%s ignored (already stored)",
                smsg.src, smsg.dst,
            )
            return
        if self._is_stream_ignored(smsg.text):
            return
        self._append_mesh_stream(
            now, smsg.src, smsg.dst, smsg.text, False,
            msgnum=smsg.msgnum or smsg.msg_id or None, origin="local",
        )
        self._stats_daily("mesh_live")
        win = self._mesh_stream_window()
        if win is not None and self._mesh_stream_enabled and smsg.dst == self._mesh_stream_target:
            ts_str = time.strftime("%H:%M", time.localtime(now))
            win.add(f"{ts_str} {smsg.src}> {smsg.text}", "rx")
            if win is not self.win:
                win.unread += 1

    def _is_stream_ignored(self, text: str) -> bool:
        """True, wenn ``text`` zu einem Muster in [meshcom] stream_ignore passt."""
        raw = self.cfg.get("meshcom", "stream_ignore", "") or ""
        patterns = [p.strip().lower() for p in raw.split(",") if p.strip()]
        if not patterns:
            return False
        for line in (text or "").splitlines():
            clean = line.strip().lower()
            if not clean:
                continue
            for pat in patterns:
                if fnmatch.fnmatchcase(clean, pat):
                    return True
        return False

    def _mesh_channel_open(self, call: str) -> bool:
        call = call.upper()
        return any(w.full_call == call and w.status == "connected"
                   for w in self._mesh_windows())

    def _mesh_windows(self) -> list[Window]:
        return [w for w in self.windows if w.transport == "mesh"]

    def _mesh_max_bytes(self) -> int:
        from . import meshcom as meshmod
        return max(40, min(meshmod.MAX_MSG_BYTES,
                           self.cfg.getint("meshcom", "max_bytes",
                                           meshmod.DEFAULT_LINE_BYTES)))

    def _mesh_lines(self, text: str) -> list[str]:
        from . import meshcom as meshmod
        return meshmod.build_lines(
            text,
            own_call=self.cfg.mesh_call,
            reply_prefix=self.cfg.getbool("meshcom", "reply_prefix", True),
            test_prefix=self.cfg.get("meshcom", "test_prefix", ""),
            max_bytes=self._mesh_max_bytes(),
        )

    def _dm_ask_enabled(self) -> bool:
        return self.cfg.getbool("meshcom", "dm_ask", True)

    def _dm_hold_seconds(self) -> float:
        return float(max(1, self.cfg.getint("meshcom", "dm_ask_hold", 600)))

    def _dm_block_seconds(self) -> float:
        return float(max(0, self.cfg.getint("meshcom", "dm_ask_block", 1800)))

    def _dm_prune_blocked(self, now: float) -> None:
        for call, until in list(self._dm_blocked.items()):
            if until <= now:
                del self._dm_blocked[call]

    def _mesh_hold_window(self, call: str) -> float:
        """Haltezeit fuer DMs ohne Kennung je Absender (Gateway-Callback).

        Mit ``dm_ask = no`` und fuer geblockte Absender bleibt es beim alten
        kurzen Fenster (``early_window``)."""
        early = float(getattr(self.meshcom, "early_window", 180.0))
        if not self._dm_ask_enabled():
            return early
        now = time.time()
        self._dm_prune_blocked(now)
        if call.upper() in self._dm_blocked:
            return early
        return self._dm_hold_seconds()

    def on_held(self, src: str, text: str) -> None:
        """Gateway hat eine DM ohne Kennung zurueckgehalten: nachfragen."""
        from . import meshcom as meshmod
        call = (src or "").upper()
        now = time.time()
        self._dm_prune_blocked(now)
        if not self._dm_ask_enabled():
            return
        if not call or not (text or "").strip():
            return
        if call in self._dm_blocked:
            self.log.info("MeshCom DM from %s held (sender blocked, no question)", call)
            return
        if self._mesh_channel_open(call):
            return
        if self._mesh_stream_window() is not None:
            return
        node = self.cfg.get("meshcom", "node_call", "").strip()
        own = {meshmod.norm_call(c) for c in
               (self.cfg.local_call, self.cfg.mesh_call, node) if c}
        if meshmod.norm_call(call) in own:
            self.log.info("MeshCom DM from %s held (own station, no question)", call)
            return
        line = (text or "").strip().splitlines()[0].strip()
        dm = self.pending_dm
        if dm is not None and dm.get("call") == call:
            dm["count"] = int(dm.get("count", 1)) + 1
            dm["last"] = now
            self.log.info("MeshCom DM from %s held again (%d)", call, dm["count"])
            return
        if dm is not None:
            # Nur eine Frage gleichzeitig; weitere Absender nur zaehlen.
            entry = self._dm_waiting.get(call)
            if entry is None:
                entry = self._dm_waiting[call] = {
                    "call": call, "text": line, "count": 1, "time": now}
            else:
                entry["count"] = int(entry.get("count", 1)) + 1
                entry["last"] = now
            self.log.info("MeshCom DM from %s held; question for %s is open (%d)",
                          call, dm.get("call"), entry["count"])
            self._log_monitor("MESH", None,
                              error=f"MeshCom DM from {call} held, "
                                    f"question for {dm.get('call')} open")
            return
        self._ask_dm(call, line, 1, now)

    def _ask_dm(self, call: str, text: str, count: int, since: float) -> None:
        now = time.time()
        self.pending_dm = {
            "call": call, "text": text, "count": count,
            "time": since, "expires": since + self._dm_hold_seconds(),
        }
        shown = text if len(text) <= 60 else text[:57] + "..."
        # Frage sichtbar im mittleren (aktiven) Fenster und im Mail-Fenster
        # (seit 0.22.19).  Im MeshCom-Client mit offenem Chat im aktiven
        # Fenster brauchen "yes"/"no" den Doppelpunkt (":yes" / ":no").
        colon = ":" if self.simple_ui and self._mesh_chat_active() else ""
        self.new_mail_status(
            f'MeshCom chat request from {call}: "{shown}"', "warn")
        self.new_mail_status(
            f"accept with '{colon}yes', decline with '{colon}no'", "warn")
        self.notify(f"MeshCom DM from {call}")
        self.sound("chat")
        self.log.info("MeshCom DM from %s: asking for acceptance (%d held)",
                      call, count)

    def _next_dm_question(self) -> None:
        """Nach Erledigung der ersten Frage den naechsten Absender fragen."""
        if self.pending_dm is not None or not self._dm_ask_enabled():
            return
        now = time.time()
        self._dm_prune_blocked(now)
        hold = self._dm_hold_seconds()
        while self._dm_waiting:
            call = next(iter(self._dm_waiting))
            entry = self._dm_waiting.pop(call)
            if call in self._dm_blocked or self._mesh_channel_open(call):
                continue
            if now - float(entry.get("time", now)) > hold:
                continue
            self._ask_dm(call, entry.get("text", ""), int(entry.get("count", 1)),
                         float(entry.get("time", now)))
            return

    def _expire_dm_ask(self) -> None:
        now = time.time()
        self._dm_prune_blocked(now)
        dm = self.pending_dm
        if dm is None:
            return
        expires = float(dm.get("expires", dm.get("time", now) + self._dm_hold_seconds()))
        if now < expires:
            return
        call = dm.get("call", "")
        self.pending_dm = None
        self.log.info("MeshCom DM from %s: no answer, question expired", call)
        self.new_mail_status(f"MeshCom DM from {call} not answered - the "
                             f"question expired.", "info")
        self._next_dm_question()

    def _dm_channel_opened(self, call: str) -> Optional[int]:
        """Kanal zu ``call`` ist offen: offene Frage erledigen, DMs nachreichen.

        Wird aus :meth:`_mesh_open` aufgerufen, egal ob der Kanal durch eine
        DM, eine Kennung (``hf:<call>``) oder eine Eingabe im freien Fenster
        geoeffnet wurde.  Liefert die Zahl der nachgereichten DMs oder
        ``None``, wenn fuer ``call`` keine Frage offen war."""
        call = (call or "").upper()
        dm = self.pending_dm
        asked = dm is not None and dm.get("call", "").upper() == call
        waited = call in self._dm_waiting
        if not asked and not waited:
            return None
        if asked:
            self.pending_dm = None
        self._dm_waiting.pop(call, None)
        count = 0
        release = getattr(self.meshcom, "release_held", None)
        if release is not None:
            try:
                count = int(release(call))
            except Exception:
                self.log.exception("MeshCom: releasing held DMs for %s", call)
        if asked:
            self.log.info("MeshCom DM from %s: channel open, question closed "
                          "(%d held message(s) released)", call, count)
        else:
            self.log.info("MeshCom DM from %s: channel open, waiting question "
                          "removed (%d held message(s) released)", call, count)
        self._next_dm_question()
        return count

    def _accept_dm(self) -> None:
        dm = self.pending_dm
        if dm is None:
            return
        call = dm.get("call", "")
        if self._mesh_channel_open(call):
            # Defensiv: Kanal ist bereits offen - kein zweites Fenster.
            count = self._dm_channel_opened(call)
            self.log.info("MeshCom DM chat with %s already open "
                          "(%d held message(s) released)", call, count or 0)
            self.notify(f"MeshCom chat from {call} accepted")
            return
        win = next((w for w in self._mesh_windows() if w.status != "connected"), None)
        if win is None:
            self.system(f"MeshCom DM from {call}: no free mesh window - close a "
                        f"chat and answer 'yes' again.", "warn")
            return
        count = self._mesh_open(win, call,
                                f"*** MeshCom channel from {call} accepted; "
                                f"earlier DMs below")
        self.log.info("MeshCom DM chat with %s accepted (%d held message(s))",
                      call, count or 0)
        self.notify(f"MeshCom chat from {call} accepted")

    def _decline_dm(self) -> None:
        dm = self.pending_dm
        if dm is None:
            return
        call = dm.get("call", "")
        self.pending_dm = None
        self._dm_waiting.pop(call, None)
        drop = getattr(self.meshcom, "drop_held", None)
        if drop is not None:
            try:
                drop(call)
            except Exception:
                self.log.exception("MeshCom: dropping held DMs for %s", call)
        block = self._dm_block_seconds()
        if block > 0:
            self._dm_blocked[call] = time.time() + block
        self.new_mail_status(f"MeshCom DM from {call} declined (stays with the "
                             f"node).", "info")
        self.log.info("MeshCom DM chat with %s declined, blocked for %d s",
                      call, int(block))
        self._next_dm_question()

    def on_mesh_message(self, msg) -> None:
        self._stats_count("mesh_rx")
        call = msg.src.upper()
        now = time.time()
        from . import meshcom as meshmod
        if blocklist.is_blocked(self.cfg, call) and self._is_mesh_mail_traffic(call, msg.text):
            self._mesh_reply(call, blocklist.BLOCK_NOTICE)
            self.log.info("MeshCom: mail traffic from blocked %s refused", call)
            self._log_monitor("MESH", None, error=f"Mail traffic from blocked {call} refused")
            return
        if self._mesh_control(call, msg):
            return
        if self._mesh_legacy(call, msg.text):
            return
        if meshmod.is_internet_command(msg.text):
            self._mesh_internet_mail(call, msg.text)
            return
        if meshmod.is_bare_internet_command(msg.text):
            self._mesh_internet_mail_bare(call, msg.text)
            return
        if meshmod.is_mail_command(msg.text):
            # Mail-Auftrag m:<call>:<betreff>:<text>: kein Kanal noetig (seit
            # 0.19.5); steht ein Kanal offen, dort anzeigen.
            open_win = next((w for w in self._mesh_windows()
                             if w.full_call == call and w.status == "connected"), None)
            if open_win is not None:
                open_win.last_activity = now
                open_win.add_chat(call, msg.text, own=False)
            self._mesh_mail(open_win, call, msg.text)
            return
        if meshmod.is_pickup_command(msg.text):
            # Abholung: kein Kanal noetig; steht ein Kanal offen, dort anzeigen.
            open_win = next((w for w in self._mesh_windows()
                             if w.full_call == call and w.status == "connected"), None)
            if open_win is not None:
                open_win.last_activity = now
                open_win.add_chat(call, msg.text, own=False)
            self._mesh_pickup(call)
            return
        wins = self._mesh_windows()
        win = next((w for w in wins if w.full_call == call and w.status == "connected"),
                   None)
        opened_now = win is None
        if win is None:
            win = next((w for w in wins if w.status != "connected"), None)
            if win is None:
                self._mesh_busy(call, now)
                return
            self._mesh_open(win, call,
                            f"*** MeshCom channel from {call} opened (route {msg.path}); "
                            f"further DMs without tag arrive here")
            self.notify(f"MeshCom chat from {call}")
            self.sound("chat")
            self._mesh_send_open_text(call)
        win.last_activity = now
        close_by_partner = (not opened_now and bool(msg.text)
                            and self._mesh_is_close_text(msg.text, call))
        if msg.text:
            win.add_chat(call, msg.text, own=False)
            if win is not self.win:
                win.unread += 1
            if close_by_partner:
                if win is not self.win:
                    self.notify(f"MeshCom-Message from {call}")
                self._mesh_close(win, "closed by partner",
                                 notify_partner=False, by_partner=True)
                return
            from . import meshcom as meshmod
            if meshmod.is_internet_command(msg.text):
                self._mesh_internet_mail(call, msg.text)
            elif meshmod.is_mail_command(msg.text):
                self._mesh_mail(win, call, msg.text)
            elif meshmod.is_convers_command(msg.text):
                self._mesh_convers_command(win, call, msg.text)
            elif call in self.mesh_convers:
                self._mesh_convers_say(call, msg.text)
        if win is not self.win:
            self.notify(f"MeshCom-Message from {call}")

    _PARTNER_CLOSE_PREFIX_RE = re.compile(
        r"^([A-Za-z0-9]{3,7}(?:-\d{1,2})?)\s*:\s*")

    def _mesh_is_close_text(self, text: str, call: str = "") -> bool:
        """Nachricht ist der ``close_text`` des Partners.

        Treffer ist der rohe Text (getrimmt) oder der um ein fuehrendes
        ``<call>:`` gekuerzte Text. Ein entferntes Praefix zaehlt nur, wenn
        es dem Rufzeichen des Partners (``call``) oder dessen Grundrufzeichen
        ohne SSID entspricht (``df4qb:`` fuer ``DF4QB-1``).
        """
        expected = self.cfg.get("meshcom", "close_text", "").strip()
        if not expected:
            return False
        probe = (text or "").strip()
        if probe.casefold() == expected.casefold():
            return True
        match = self._PARTNER_CLOSE_PREFIX_RE.match(probe)
        if not match:
            return False
        if probe[match.end():].strip().casefold() != expected.casefold():
            return False
        prefix = match.group(1)
        # Praefix darf dem Partner-Rufzeichen ohne SSID entsprechen (oder
        # umgekehrt): "df4qb:" passt zu DF4QB-1.
        return (prefix.split("-")[0].casefold()
                == (call or "").split("-")[0].casefold())

    def _mesh_open(self, win: Window, call: str, info: str) -> Optional[int]:
        """Mesh-Fenster fuer ``call`` belegen (Kanal offen).

        Erledigt dabei eine offene DM-Frage fuer ``call`` und liefert die
        Zahl der nachgereichten DMs (oder ``None``, wenn keine Frage offen
        war)."""
        # Im laufenden BBS-Dialog / Mailschreiben (aktives Fenster) nichts
        # loeschen - nur die Info-Zeile anhaengen.
        keep_view = win is self.win and self.mode in ("bbs", "compose")
        if self.simple_ui and not keep_view:
            # MeshCom-Client: jede Kanaloeffnung beginnt in Zeile 1.
            win.clear_view()
        with win._lock:
            if win.full_call != call:
                if not keep_view:
                    win.entries.clear()
                    win.lines.clear()
                    win.event = None
                win.seq += 1
            win.full_call = call
            win.target = call
            win.title = f"M:{call}"
        win.set_status("connected", call)
        win.unread = 0
        win.last_activity = time.time()
        win.ensure_sep()
        win.add(info, "info")
        return self._dm_channel_opened(call)

    def _mesh_send_open_text(self, call: str) -> None:
        open_text = self.cfg.get("meshcom", "open_text", "").strip()
        if open_text and self.meshcom:
            try:
                self.meshcom.send_lines(call, self._mesh_lines(open_text), track=False)
            except ValueError:
                pass

    # -- einmalige MeshCom-Nachricht (":meshcom") -----------------------------
    # Strenger als das Kanalmuster: "70cm" oder "UKW2" sind Text, kein Ziel.
    SHOUT_MAX_LINES = 3

    _MESH_CALL_RE = re.compile(r"^(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{3,7}(-\d{1,2})?$")

    def _mesh_tagged_input(self, win: Window, text: str) -> bool:
        """``hf:<call> [text]`` in einem Mesh-Fenster behandeln.

        Die Kennung geht roh an den Anfang der Zeile, damit die Gegenseite
        den Kanal oeffnet.  Rueckgabe ``True``, wenn die Eingabe eine
        Kennung war (auch bei Hinweis/Fehler)."""
        from . import meshcom as meshmod
        prefix = (self.cfg.get("meshcom", "prefix", "hf:") or "").strip() or "hf:"
        match = re.match(r"^" + re.escape(prefix) + r"\s*(\S+)(?:\s+(.*))?$",
                         text.strip(), re.IGNORECASE | re.DOTALL)
        if not match:
            return False
        if not self.meshcom:
            self.system("MeshCom is not active.", "warn")
            return True
        call = meshmod.norm_call(match.group(1))
        rest = (match.group(2) or "").strip()
        if not self._MESH_CALL_RE.match(call):
            win.set_event(f"MeshCom: invalid callsign in '{text.strip()}' - "
                          f"use hf:<call> [text]", "warn")
            return True
        node = meshmod.norm_call(self.cfg.get("meshcom", "node_call", "")
                                 or getattr(self.meshcom, "node_call", "") or "")
        if call in (node, meshmod.norm_call(self.cfg.local_call),
                    meshmod.norm_call(self.cfg.mesh_call)):
            win.set_event(f"MeshCom: cannot send to {call}", "warn")
            return True
        other = next((w for w in self._mesh_windows()
                      if w is not win and w.status == "connected"
                      and w.full_call == call), None)
        if other is not None:
            win.set_event(f"Channel to {call} is already open in window "
                          f"{self.window_number(other)}", "warn")
            return True
        if win.status == "connected" and win.full_call:
            if win.full_call != call:
                win.set_event(f"Channel to {win.full_call} is open in this window - "
                              f"use a free window or close it with :d", "warn")
                return True
        else:
            self._mesh_open(win, call,
                            f"*** MeshCom channel to {call} opened (tagged); "
                            f"the partner's channel opens with this tag")
            self._mesh_open_hint(win, call)
        self._mesh_tagged_send(win, call, rest)
        return True

    def _mesh_tagged_lines(self, call: str, text: str) -> list[str]:
        """Zeilen fuer ``hf:<call> [text]``: erste Zeile roh, Rest mit Praefix."""
        from . import meshcom as meshmod
        prefix = ((self.cfg.get("meshcom", "prefix", "hf:") or "").strip()
                  or "hf:").lower()
        tag = f"{prefix}{call.lower()}"
        body = meshmod.sanitize(text)
        if not body:
            return [tag]
        room = max(1, self._mesh_max_bytes() - len(tag.encode("utf-8")) - 1)
        parts = meshmod.split_text(body, room)
        lines = [f"{tag} {parts[0]}"]
        rest = " ".join(parts[1:]).strip()
        if rest:
            lines.extend(self._mesh_lines(rest))
        return lines

    def _mesh_tagged_send(self, win: Window, call: str, text: str) -> None:
        """Kennung (und Text) roh senden, Quittungsstatus wie ``mesh_send``."""
        try:
            lines = self._mesh_tagged_lines(call, text)
        except ValueError as exc:
            self.system(f"MeshCom: {exc}", "warn")
            return
        if not text:
            # Nur die Kennung: kein Chat-Eintrag, nur Hinweis im Fenster.
            self.meshcom.send_lines(call, lines, track=False)
            win.last_activity = time.time()
            win.set_event(f"MeshCom: channel tag {lines[0]} sent to {call}", "info")
            return
        ahead = self.meshcom.pending
        win.last_activity = time.time()
        entry = win.add_chat("Me", text, own=True)
        win.set_entry_status(entry, "waiting")
        tag = {"win": win, "entry": entry, "items": []}
        tag["items"] = self.meshcom.send_lines(call, lines, tag=tag)
        delay = self.cfg.getint("meshcom", "tx_delay", 10)
        if len(lines) > 1 or ahead:
            win.set_event(f"{len(lines)} line(s) in the mesh queue, "
                          f"approx. {(ahead + len(lines)) * delay} s", "info")

    def mesh_input(self, win: Window, text: str) -> None:
        """Eingabe im Mesh-Fenster.

        Offener Kanal: Text geht an den Partner.  Freies Fenster:
        ``<call> <text>`` oeffnet den Kanal zu ``call`` und sendet ``text``
        als DM; ``<call>`` allein oeffnet ihn mit der ``open_text``-Meldung.
        ``hf:<call> [text]`` (Praefix aus ``[meshcom] prefix``) sendet die
        Kennung roh am Zeilenanfang, damit die Gegenseite den Kanal oeffnet.
        """
        if self._mesh_tagged_input(win, text):
            return
        if win.status == "connected" and win.full_call:
            self.mesh_send(win, text)
            return
        if not self.meshcom:
            self.system("MeshCom is not active.", "warn")
            return
        from . import meshcom as meshmod
        head, _, rest = text.partition(" ")
        call = meshmod.norm_call(head)
        if not self._MESH_CALL_RE.match(call):
            win.set_event("Free mesh chat: callsign first, e.g. "
                          "\"dl4yel-2 hello\" or \"hf:dl4yel-2 hello\"", "warn")
            return
        node = meshmod.norm_call(self.cfg.get("meshcom", "node_call", "")
                                 or getattr(self.meshcom, "node_call", "") or "")
        if call in (node, meshmod.norm_call(self.cfg.local_call),
                    meshmod.norm_call(self.cfg.mesh_call)):
            win.set_event(f"MeshCom: cannot send to {call}", "warn")
            return
        other = next((w for w in self._mesh_windows()
                      if w.status == "connected" and w.full_call == call), None)
        if other is not None:
            win.set_event(f"Channel to {call} is already open in window {self.window_number(other)}",
                          "warn")
            return
        self._mesh_open(win, call,
                        f"*** MeshCom channel to {call} opened from here; "
                        f"DMs from {call} without tag arrive here")
        self._mesh_open_hint(win, call)
        rest = rest.strip()
        if rest:
            self.mesh_send(win, rest)
        else:
            self._mesh_send_open_text(call)

    def _mesh_open_hint(self, win: Window, call: str) -> None:
        """Beim Oeffnen: Hinweis, wenn ``call`` laenger als ``open_warn_age``
        nicht gehoert wurde (Strom des eigenen Knotens, Serverlisten).  Nur
        ein Hinweis, gesendet wird trotzdem."""
        limit = self.cfg.getint("meshcom", "open_warn_age", 3600)
        if limit <= 0:
            return
        now = time.time()
        hits = []
        if self.mesh_stream is not None:
            hit = self.mesh_stream.last_heard(call, 10 ** 9, now=now)
            if hit is not None:
                hits.append(hit)
        pres = self.mesh_presence
        lists_loaded = False
        if pres is not None:
            try:
                with pres._lock:
                    lists_loaded = any(pres._seen.values())
            except Exception:
                lists_loaded = False
            hit = pres.last_seen(call, 10 ** 9, now=now)
            if hit is not None:
                hits.append(hit)
        if not hits:
            if lists_loaded:
                win.add(f"*** Note: {call} was not heard and is in no MeshCom server "
                        f"list - the node may be off. Sending anyway.", "warn")
            return
        best = max(hits, key=lambda h: h[1])
        age = now - best[1]
        if age > limit:
            if age >= 2 * 86400:
                txt = f"{int(age // 86400)} days"
            elif age >= 7200:
                txt = f"{int(age // 3600)} h"
            else:
                txt = f"{int(age // 60)} min"
            win.add(f"*** Note: {best[0]} was last heard {txt} ago - the node may "
                    f"be off. Sending anyway.", "warn")

    def _on_mesh_node_call(self, old: str, new: str) -> None:
        """node_call passte nicht zum Knoten unter node_ip: der Gateway
        arbeitet ab jetzt mit dem echten Rufzeichen; hier sichtbar melden und
        fuer diese Sitzung uebernehmen; gespeichert wird erst mit ``set``."""
        self.cfg.set("meshcom", "node_call", new)
        if self.mesh_stream is not None and hasattr(self.mesh_stream, "node_call"):
            from . import meshcom as meshmod
            self.mesh_stream.node_call = meshmod.norm_call(new)
        self.log.warning("MeshCom: node_call %s does not match the node %s - taken over",
                         old, new)
        self.system(f"MeshCom: the node at {self.cfg.get('meshcom', 'node_ip', '')} is "
                    f"{new}, gnos.ini has node_call = {old}. gnos now works with "
                    f"{new}; save permanently with: set meshcom.node_call {new}",
                    "warn")

    def hub_mode(self) -> bool:
        """[meshcom] hub_mode: diese Station ist die Mailserver-Zentrale und
        nimmt m:/mi:-Auftraege fuer andere Stationen an; Standard aus (normale
        Benutzer-Stationen bieten den Dienst nicht an).  Die Zentrale wiederholt
        ausserdem gehoerte Rundrufe auf VHF/UHF einmal (``[ax25] digipeat``).
        Der Schluessel steht bewusst nicht in DEFAULTS und taucht nur auf der
        Zentrale in der gnos.ini auf."""
        return self.cfg.getbool("meshcom", "hub_mode", False)

    # -- Begruessungsmail fuer neue Stationen (nur Master) -----------------
    def _welcome_setup(self) -> None:
        """Legt den dauerhaften Bekannt-Vorrat an; nur mit hub_mode."""
        self._welcome = None
        if not self.hub_mode():
            return
        try:
            from .welcome import WelcomeTracker, collect_history_calls
            path = self.cfg.mailbox_path.with_name("welcome_seen.json")
            tracker = WelcomeTracker(path, log=self.log)
            if not tracker.load():
                hist = collect_history_calls(self.cfg)
                hist |= set(self._own_bases())
                n = tracker.initialize(hist)
                if self.log:
                    self.log.info("welcome: initialized with %d known base calls from history", n)
            self._welcome = tracker
        except Exception as exc:
            self._welcome = None
            if self.log:
                self.log.error("welcome: disabled: cannot initialize history: %s", exc)

    def _welcome_on_connect(self, peer: str, port=None, source: str = "") -> None:
        """Erste Verbindung einer Station: Begruessungsmail einreihen.

        Grundrufzeichen ohne SSID ist der Schluessel; bereits bekannte
        Stationen (auch aus Altprotokollen) erhalten nie eine Mail.  Nur
        HAMNET/UKW und nur auf der Zentrale (hub_mode).  Die feste Msgid
        verhindert Doppelversand auch nach Absturz zwischen Mail und
        welcome_seen.json.
        """
        if not peer or getattr(self, "_welcome", None) is None or not self.hub_mode():
            return
        import sqlite3
        tracker = self._welcome
        claimed = None
        try:
            from .welcome import (WELCOME_BODY, WELCOME_SUBJECT, base_call,
                                  port_allowed, port_label, welcome_msgid)
            if not port_allowed(port):
                return
            base = base_call(peer)
            if not base or base in self._own_bases():
                return
            if blocklist.is_blocked(self.cfg, base):
                return
            if not tracker.claim(base):
                return
            claimed = base
            msgid = welcome_msgid(self.cfg.local_call, base)
            existing = self.store.find_by_msgid(msgid)
            if existing is not None:
                tracker.commit(base)
                return
            try:
                msg = self.store.queue_outgoing(
                    self.cfg.local_call, base, WELCOME_SUBJECT, WELCOME_BODY,
                    msgid=msgid, origin="welcome")
            except sqlite3.IntegrityError:
                tracker.commit(base)
                return
            except Exception:
                tracker.abort(base)
                claimed = None
                raise
            try:
                tracker.commit(base)
            except Exception as exc:
                if self.log:
                    self.log.error("welcome: seen save failed for %s: %s", base, exc)
            claimed = None
            if self.log:
                self.log.info("welcome: mail #%s to %s queued (%s, %s)",
                              msg.id, base, source or "connect", port_label(port))
            try:
                self.mail_status(f"Welcome mail #{msg.id} to {base} queued.", "info")
                self._log_monitor("SYS", None,
                                  error=f"Welcome mail #{msg.id} to {base} queued")
            except Exception:
                pass
            if self.running:
                threading.Thread(target=self._check_pending_mail,
                                 name="welcome-kick", daemon=True).start()
        except Exception:
            if claimed is not None and tracker is not None:
                try:
                    tracker.abort(claimed)
                except Exception:
                    pass
            if self.log:
                self.log.exception("welcome: mail for %s failed", peer)

    def _mesh_reply(self, call: str, text: str) -> None:
        if not self.meshcom:
            return
        try:
            self.meshcom.send_lines(call, self._mesh_lines(text), track=False)
        except ValueError:
            pass

    def _mesh_submit_take(self, call: str, now: Optional[float] = None) -> bool:
        """MeshCom-Mail-Einlieferung zaehlen: max. mail_submit_max je
        Grundrufzeichen in mail_submit_window s (HAMNET/UKW bleiben frei)."""
        limit = self.cfg.getint("meshcom", "mail_submit_max", 3)
        window = self.cfg.getint("meshcom", "mail_submit_window", 900)
        if limit <= 0 or window <= 0:
            return True
        now = time.time() if now is None else now
        base = (call or "").upper().split("-", 1)[0]
        if not base:
            return True
        for key in [k for k, v in self._mesh_submit.items()
                    if now - v[1] >= window]:
            self._mesh_submit.pop(key, None)
        state = self._mesh_submit.get(base)
        if state is None or now - state[1] >= window:
            self._mesh_submit[base] = [1, now]
            return True
        if state[0] >= limit:
            return False
        state[0] += 1
        return True

    def _mesh_submit_refuse(self, call: str) -> None:
        limit = self.cfg.getint("meshcom", "mail_submit_max", 3)
        window = self.cfg.getint("meshcom", "mail_submit_window", 900)
        minutes = max(1, window // 60)
        self._mesh_reply(call, f"too many mails - max {limit} per {minutes} min, try again later")
        text = f"MeshCom: mail submission from {call} refused (max {limit} per {minutes} min)"
        self.log.info("%s", text)
        self._log_monitor("MESH", None, error=text)
        self.mail_status(text, "warn")

    def _mesh_mail(self, win: Optional[Window], call: str, text: str) -> None:
        """Einzeiligen Mail-Auftrag ``m:call:betreff:text`` aus dem Mesh ablegen.

        Wie ``m`` in der BBS: an die eigene Station -> Eingang, an ein
        anderes Rufzeichen -> Warteschlange fuer die HF-Zustellung.
        """
        if blocklist.is_blocked(self.cfg, call):
            self._mesh_reply(call, blocklist.BLOCK_NOTICE)
            return
        from . import meshcom as meshmod
        recipient = text.split(":", 2)[1] if ":" in text else ""
        if "@" in recipient:            # m:name@domain... gehoert zu mi:
            self._mesh_reply(call, f"for internet mail use {meshmod.INTERNET_FORMAT}")
            return
        try:
            to_call, subject, body = meshmod.parse_mail_command(text)
        except ValueError as exc:
            self._mesh_reply(call, f"error: {exc}, msg not saved. "
                                   f"format: {meshmod.MAIL_FORMAT}")
            self.mail_status(f"MeshCom: mail order from {call} rejected: {exc}", "warn")
            if win is not None:
                win.add(f"*** Mail order from {call} rejected: {exc}", "warn")
            return
        own = self._own_calls()
        # Ohne hub_mode nimmt eine normale Benutzer-Station keine Mails fuer
        # fremde Stationen an (das bleibt der Zentrale vorbehalten); Mails an
        # die eigene Station bleiben erlaubt.
        if to_call not in own and not self.hub_mode():
            self._mesh_reply(call, "mail service not available here")
            self.mail_status(f"MeshCom: mail order from {call} to {to_call} ({subject}) "
                             f"refused - mail service not available here.", "info")
            if win is not None:
                win.add(f"*** Mail order from {call} to {to_call} refused "
                        f"(mail service not available here)", "warn")
            return
        # Spaete Kopie desselben Auftrags (Mesh-Umweg, live 22.11. 20:37: nach
        # 17 min ueber DB0OHL-12/DL6YJB-1): nicht noch einmal ablegen, aber
        # bestaetigen, damit der Absender nicht wiederholt.
        window = self.cfg.getint("meshcom", "mail_dup_window", 7200)
        stored_to = self.cfg.local_call if to_call in own else to_call
        dup = (self.store.find_recent_duplicate(call, stored_to, subject, body,
                                                window=float(window))
               if window > 0 else None)
        if dup is not None:
            self._mesh_reply(call, "msg saved")
            self.mail_status(f"MeshCom: mail order from {call} to {to_call} ({subject}) "
                             f"is already stored as #{dup.id} - copy dropped.", "info")
            return
        if not self._mesh_submit_take(call):
            self._mesh_submit_refuse(call)
            if win is not None:
                win.add(f"*** Mail order from {call} rejected: too many mails", "warn")
            return
        # Eigene Station: genau unser Rufzeichen (HF oder Mesh), deren
        # Grundrufzeichen oder das Knotenrufzeichen; andere SSIDs (z. B.
        # DL4QB-3) sind andere Stationen -> HF.
        if to_call in own:
            msg = self.store.store_incoming(call, self.cfg.local_call, subject, body,
                                            origin="meshcom")
            if win is not None:
                win.add(f"*** Mail #{msg.id} from {call} stored in the inbox: "
                        f"{subject}", "ok")
            self.new_mail_status(f"NEW MAIL: mail from {call} (MeshCom) for "
                        f"{self.cfg.local_call}: {subject}", "ok")
            self.notify(f"New mail from {call}")
            self.sound("mail")
            self._mesh_reply(call, "msg saved")
            return
        msg = self.store.queue_outgoing(call, to_call, subject, body, origin="meshcom")
        if win is not None:
            win.add(f"*** Mail #{msg.id} from {call} to {to_call} in the HF queue: "
                    f"{subject}", "ok")
        self.mail_status(f"Mail #{msg.id} from {call} (MeshCom) to {to_call} saved "
                    f"({self.store.count_pending()} in the queue).")
        self._mesh_reply(call, f"msg saved, delivery to {to_call} queued")
        self._check_pending_mail()

    # -- Convers fuer MeshCom-Teilnehmer ---------------------------------
    def _mesh_window_for(self, call: str) -> Optional[Window]:
        return next((w for w in self._mesh_windows()
                     if w.full_call == call and w.status == "connected"), None)

    def _mesh_send_text(self, call: str, text: str) -> None:
        """Hinweis-/Convers-Zeile an einen Mesh-Teilnehmer (ohne Quittung)."""
        if not self.meshcom:
            return
        try:
            self.meshcom.send_lines(call, self._mesh_lines(text), track=False)
        except ValueError:
            return
        win = self._mesh_window_for(call)
        if win is not None:
            win.last_activity = time.time()
            win.add(f"-> {text}", "info")

    def _mesh_convers_out(self, text: str, exclude: str = "") -> None:
        """Convers-Zeile an alle MeshCom-Teilnehmer (ausser ``exclude``)."""
        for call in sorted(list(self.mesh_convers)):
            if call != exclude:
                self._mesh_send_text(call, text)

    def _mesh_convers_priv(self, target: str, text: str) -> bool:
        call = target.upper()
        if call not in self.mesh_convers:
            return False
        self._mesh_send_text(call, text)
        return True

    def _mesh_convers_command(self, win: Window, call: str, text: str) -> None:
        from . import meshcom as meshmod
        verb = meshmod.parse_convers_command(text)
        if not self.cfg.getbool("meshcom", "convers", True):
            self._mesh_send_text(call, "convers via mesh is disabled")
            return
        if verb == "join":
            self._mesh_convers_join(win, call)
        elif verb == "leave":
            if call in self.mesh_convers:
                self._mesh_convers_leave(call)
            else:
                self._mesh_send_text(call, "you are not in convers")
        elif verb == "who":
            channel = self._mesh_convers_target()
            if channel:
                names = self._convers_member_display(channel)
                self._mesh_send_text(call, f"[{channel}] members: {names}")
            else:
                self._mesh_send_text(call, "no convers active")
        else:
            self._mesh_send_text(call, f"unknown command. {meshmod.CONVERS_HELP}")

    def _mesh_convers_target(self) -> str:
        """Kanal fuer MeshCom-Teilnehmer: der laufende Funk-Convers, sonst
        der Kanal des Convers-Raums (der immer besteht)."""
        channel = self._convers_active_channel()
        if channel:
            return channel
        return self.cfg.room_channel if self.cfg.room_enabled else ""

    def _mesh_convers_port(self):
        """Erste verbundene Port-Session des Kanals (fuer MeshCom); ohne
        Funk-Convers ``(None, Raumkanal)``."""
        channel = self._mesh_convers_target()
        if not channel:
            return None, ""
        for port in self._convers_ports_in_channel(channel):
            if getattr(port, "link", None) is not None and port.link.connected:
                return port, channel
        return None, channel

    def _mesh_convers_join(self, win: Window, call: str) -> None:
        from . import meshcom as meshmod
        port, channel = self._mesh_convers_port()
        room = bool(channel) and self.cfg.room_enabled and channel == self.cfg.room_channel
        if port is None and not room:
            self._mesh_send_text(call, "no convers active, try later")
            return
        ports = self._convers_ports_in_channel(channel)
        if call in self.mesh_convers:
            self._mesh_send_text(call, f"already in {channel}. {meshmod.CONVERS_HELP}")
            return
        self.mesh_convers.add(call)
        self._room_feed(channel, f"*** {call} (MeshCom) ist da", store=False)
        self._mesh_convers_channel = channel
        self._convers_member_add(channel, call, "mesh")
        self._convers_seen(channel, "JOIN", call, "", source=f"mesh:{call}")
        for member_port in ports:
            member_port.session.convers.members.add(call)
        if port is not None:
            line = convmod.join_line(channel, call)
            names = convmod.names_line(channel, self._convers_names(channel))
            with self.port_context(port):
                # Alle Port-Sessions des Kanals erhalten das JOIN; im Kontext
                # von ``port`` bleibt ``_send_convers`` (Test-Doppel) wirksam.
                self._convers_forward(channel, line)
                self._send_convers(names)
                self._convers_win().add(
                    f"[{channel}] *** {call} (MeshCom) has joined", "info")
                if self.bridge_channel:
                    self._notify_room(self.bridge_channel,
                                      f"*** {call} (MeshCom) has joined")
        self._mesh_convers_out(f"[{channel}] *** {call} joined", exclude=call)
        if self.telnet and port is None:
            self.telnet.broadcast(f"[{channel}] *** {call} (MeshCom) has joined", channel)
        shown = self._convers_member_display(channel)
        self._mesh_send_text(call, f"joined {channel}, members: {shown}. "
                                   f"{meshmod.CONVERS_HELP}")
        win.add(f"*** {call} is in convers {channel}", "ok")

    def _mesh_convers_leave(self, call: str, notify: bool = True) -> None:
        self.mesh_convers.discard(call)
        channel = self._mesh_convers_target() or self._mesh_convers_channel
        if not channel:
            return
        self._room_feed(channel, f"*** {call} (MeshCom) ist gegangen", store=False)
        self._convers_member_remove(channel, call, "mesh")
        self._convers_seen(channel, "LEAVE", call, "", source=f"mesh:{call}")
        for member_port in self._convers_ports_in_channel(channel):
            member_port.session.convers.members.discard(call)
        port, _channel = self._mesh_convers_port()
        line = convmod.leave_line(channel, call)
        if port is not None:
            with self.port_context(port):
                self._convers_forward(channel, line)
                self._convers_win().add(
                    f"[{channel}] *** {call} (MeshCom) has left", "info")
                if self.bridge_channel:
                    self._notify_room(self.bridge_channel,
                                      f"*** {call} (MeshCom) has left")
        else:
            self._convers_forward(channel, line)
        self._mesh_convers_out(f"[{channel}] *** {call} left")
        if notify:
            self._mesh_send_text(call, f"left {channel}")

    def _mesh_convers_say(self, call: str, text: str) -> None:
        port, channel = self._mesh_convers_port()
        if not channel:
            return
        self._convers_member_add(channel, call, "mesh")
        self._convers_seen(channel, "MSG", call, text, source=f"mesh:{call}")
        self._room_feed(channel, f"{call}> {text}")
        line = convmod.msg_line(channel, call, text)
        if port is not None:
            with self.port_context(port):
                self._convers_forward(channel, line)
                self._chat_add(self._convers_win(),
                               f"[{channel}] {call}> {text}", "rx")
        else:
            self._convers_forward(channel, line)
        if self.telnet:
            self.telnet.broadcast(f"[{channel}] {call}> {text}", channel)
        self._mesh_convers_out(f"[{channel}] {call}> {text}", exclude=call)

    def _check_mesh_convers(self) -> None:
        """Convers beendet oder gewechselt -> Mesh-Teilnehmer informieren."""
        if not self.mesh_convers:
            return
        channel = self._mesh_convers_target()
        if channel and channel == self._mesh_convers_channel:
            return
        old = self._mesh_convers_channel
        calls = sorted(list(self.mesh_convers))
        self.mesh_convers.clear()
        for call in calls:
            self._convers_member_remove(old, call, "mesh")
            self._mesh_send_text(call, f"convers {old} ended")
        if old and not self._convers_ports_in_channel(old):
            with self._convers_lock:
                self._convers_members.pop(old, None)

    def _mesh_busy(self, call: str, now: float) -> None:
        busy = getattr(self, "_mesh_busy_sent", None)
        if busy is None:
            busy = self._mesh_busy_sent = {}
        timeout = self.cfg.getint("meshcom", "timeout", 300)
        if now - busy.get(call, 0.0) < timeout:
            return
        busy[call] = now
        text = self.cfg.get("meshcom", "busy_text", "all chats busy, please try later")
        if self.meshcom:
            try:
                self.meshcom.send_lines(call, self._mesh_lines(text), track=False)
            except ValueError:
                pass
        self._log_monitor("MESH", None, error=f"MeshCom: {call} rejected (all chats busy)")

    def mesh_send(self, win: Window, text: str) -> None:
        if not self.meshcom:
            self.system("MeshCom is not active.", "warn")
            return
        if win.status != "connected" or not win.full_call:
            self.system("No active MeshCom chat in this window.", "warn")
            return
        try:
            lines = self._mesh_lines(text)
        except ValueError as exc:
            self.system(f"MeshCom: {exc}", "warn")
            return
        if not lines:
            return
        ahead = self.meshcom.pending
        win.last_activity = time.time()
        entry = win.add_chat("Me", text, own=True)
        win.set_entry_status(entry, "waiting")
        tag = {"win": win, "entry": entry, "items": []}
        tag["items"] = self.meshcom.send_lines(win.full_call, lines, tag=tag)
        delay = self.cfg.getint("meshcom", "tx_delay", 10)
        if len(lines) > 1 or ahead:
            win.set_event(f"{len(lines)} line(s) in the mesh queue, "
                          f"approx. {(ahead + len(lines)) * delay} s", "info")

    _MESH_STATUS = {
        "queued": "waiting", "sent": "sent", "resent": "repeated",
        "retry": "no ack, repeating", "acked": "delivered \u2713",
        "failed": "no ack yet \u2717",
        "error": "send error \u2717",
    }

    def on_mesh_status(self, item, state: str) -> None:
        """Zustellstatus einer Mesh-Zeile auf die Chatnachricht abbilden."""
        tag = item.tag
        if not isinstance(tag, dict):
            return
        if "saved" in tag:
            if state == "failed" and tag["tries"] < self.SAVED_REPEATS:
                timer = threading.Timer(self.SAVED_DELAY, self._repeat_saved,
                                        args=(item, tag))
                timer.daemon = True
                timer.start()
            return
        if "mail" in tag:
            self._on_mesh_mail_status(item, state, tag)
            return
        if "notice" in tag:
            self._on_notice_status(item, state, tag)
            return
        if "mesh_dm" in tag:
            items = tag["items"] or [item]
            if state == "acked" and all(i.state == "acked" for i in items):
                self._mark_mesh_dm_acked(tag["win"], tag["record"], tag.get("entry"))
            return
        win, entry, items = tag["win"], tag["entry"], tag["items"] or [item]
        states = [i.state for i in items]
        n = len(items)
        if all(s == "acked" for s in states):
            label = self._MESH_STATUS["acked"]
        elif any(s == "error" for s in states):
            label = self._MESH_STATUS["error"]
        elif any(s == "failed" for s in states):
            label = self._MESH_STATUS["failed"]
        elif state in ("retry", "resent"):
            label = self._MESH_STATUS[state]
        elif state == "acked" and n > 1:
            done = sum(1 for s in states if s == "acked")
            label = f"{done}/{n} delivered"
        else:
            label = self._MESH_STATUS.get(state, entry.status)
        win.set_entry_status(entry, label)
        if state == "error":
            win.set_event(f"MeshCom: line to {item.dst} could not be sent to the "
                          "node (network?)", "warn")
        elif state == "failed":
            again = (" (not even after repeating)"
                     if self.cfg.getint("meshcom", "retries", 0) > 0 else "")
            win.set_event(f"MeshCom: {item.dst} has not acked yet{again}; "
                          "a late ack is added for up to 15 min", "warn")
        elif state == "retry":
            win.set_event(f"MeshCom: no ack from {item.dst} after "
                          f"{self.cfg.getint('meshcom', 'ack_timeout', 120)} s, "
                          "repeating once", "info")
        elif state == "acked" and label.startswith("delivered"):
            late = " (late ack)" if item.attempts and \
                time.time() - item.sent_at > self.cfg.getint("meshcom", "ack_timeout", 120) else ""
            win.set_event(f"MeshCom: message to {item.dst} delivered{late}", "ok")

    def _expire_mesh_chats(self, now: float) -> None:
        if self.simple_ui:
            # MeshCom-Client: offen bis :d (seit 0.22.6)
            timeout = self.cfg.getint("meshcom", "client_timeout", 0)
        else:
            timeout = self.cfg.getint("meshcom", "timeout", 300)
        if timeout <= 0:
            return
        for win in self._mesh_windows():
            if win.status == "connected" and now - win.last_activity >= timeout:
                self._mesh_close(win, f"no message for {timeout} s")

    def _mesh_close(self, win: Window, reason: str, manual: bool = False,
                    notify_partner: bool = True,
                    by_partner: bool = False) -> None:
        """Mesh-Kanal schliessen (Zeitablauf, :d oder Partner)."""
        if by_partner:
            # Die Close-Nachricht wurde noch als Chatzeile empfangen; der
            # Kanal gilt trotzdem als gelesen.
            win.unread = 0
        if manual and self.simple_ui:
            # :d im MeshCom-Client: nur die Hinweiszeile stehen lassen.
            win.clear_view()
        if win.full_call in self.mesh_convers:
            self._mesh_convers_leave(win.full_call, notify=False)
        win.set_status("disconnected", win.full_call)
        with win._lock:
            # Tab wieder neutral; Verlauf und Kopfzeile bleiben bis
            # zur Neubelegung sichtbar.
            win.title = f"Mesh {win.mesh_slot or win.index}"
            win.seq += 1
        close_text = self.cfg.get("meshcom", "close_text", "").strip()
        if close_text and self.meshcom and notify_partner:
            try:
                self.meshcom.send_lines(win.full_call, self._mesh_lines(close_text),
                                        track=False)
            except ValueError:
                pass
        win.ensure_sep()
        if manual or self.simple_ui or by_partner:
            win.add(f"*** MeshCom channel to {win.full_call} closed ({reason}); "
                    f"'<call> <text>' opens a new one", "info")
        else:
            win.add(f"*** MeshCom channel from {win.full_call} closed "
                    f"({reason}); open again with "
                    f"{self.cfg.get('meshcom', 'prefix', 'hf:')}"
                    f"{self.cfg.mesh_call.lower()}", "info")

    def _expire_relayed_mail(self) -> None:
        """Weitergeleitete Mail, die nach ``relay_max_age`` Stunden nicht
        zustellbar war, aufgeben (sonst liegt z. B. ein Tippfehler-Ziel ewig
        in der Warteschlange)."""
        hours = self.cfg.getint("smtp", "relay_max_age", 72)
        if hours <= 0:
            return
        limit = time.time() - hours * 3600
        own = self._own_bases()
        for target in self.store.pending_targets(now=time.time() + 10 ** 9):
            for msg in self.store.pending_for(target, now=time.time() + 10 ** 9):
                # MeshCom-Abholung hat eine eigene Frist (pickup_hold) und
                # verwirft ohne Rueckmeldung an den Absender.
                if msg.mesh_first or self._mesh_pickup_mail(msg):
                    continue
                # Rueckmeldungen ("Undeliverable:") an fremde Stationen haben
                # keinen Pfad und warteten sonst fuer immer.
                bounce = (msg.subject.startswith(self._BOUNCE_PREFIXES)
                          and msg.from_call.upper() == self.cfg.local_call.upper())
                if bounce and msg.created < limit:
                    if self.store.mark_undeliverable(
                            msg.id, f"notice not deliverable after {hours} h"):
                        self.mail_status(f"Notice #{msg.id} to {msg.to_call} after {hours} h "
                                         f"given up.", "info")
                    continue
                if (msg.path and msg.created < limit
                        and msg.from_call.upper().split("-")[0] not in own):
                    if self.store.mark_undeliverable(
                            msg.id, f"not deliverable after {hours} h (forwarding)"):
                        self.mail_status(f"Forwarded mail #{msg.id} from {msg.from_call} to "
                                    f"{msg.to_call} after {hours} h given up.", "warn")
                        self._bounce(msg, f"{msg.to_call} was not reachable for {hours} h.")

    def _mesh_pickup_mail(self, msg: Message) -> bool:
        """Wartende Mail, die auf der Zentrale per MeshCom-Abholhinweis
        zugestellt wird (nicht lokal, kein Postfach/Forwarder, kein BBS-Pfad)."""
        from .mailbox_box.fbbfwd import parse_bbs_address
        if not self._mesh_mail_direct():
            return False
        to = (msg.to_call or "").strip().upper()
        if not to or self._is_local_mail_target(to):
            return False
        if parse_bbs_address(to) is not None:
            return False
        if self._is_forwarder_mail(msg) or self._forced_relay(msg):
            return False
        return True

    def _expire_mesh_pickup(self) -> None:
        """Per MeshCom angekuendigte oder nicht erreichbare MeshCom-Mail, die
        ``pickup_hold`` Stunden nicht abgeholt bzw. nicht zugestellt wurde:
        verwerfen, ohne Rueckmeldung an den Absender."""
        hours = self.cfg.getint("meshcom", "pickup_hold", 168)
        if hours <= 0:
            return
        limit = time.time() - hours * 3600
        for target in self.store.pending_targets(now=time.time() + 10 ** 9):
            for msg in self.store.pending_for(target, now=time.time() + 10 ** 9):
                announced = bool(msg.mesh_first) and msg.mesh_first < limit
                unreached = (not msg.mesh_first and msg.created < limit
                             and self._mesh_pickup_mail(msg))
                if not (announced or unreached):
                    continue
                reason = (f"not picked up in the mesh after {hours} h" if announced
                          else f"mesh target not reachable for {hours} h")
                if not self.store.mark_undeliverable(msg.id, reason):
                    continue
                self.mail_status(f"Mail #{msg.id} to {msg.to_call} not delivered in the "
                            f"mesh after {hours} h ({msg.mesh_notices} notice(s)) - "
                            f"discarded.", "warn")

    # Rueckmeldung zu einer verworfenen Mail (englisch seit 0.21.0); der
    # deutsche Betreff aelterer Versionen zaehlt beim Schleifenschutz mit.
    BOUNCE_SUBJECT = "Undeliverable: "
    _BOUNCE_PREFIXES = ("Undeliverable: ", "Nicht zustellbar: ")

    def _bounce(self, msg: Message, reason: str) -> None:
        """Absender ueber eine verworfene Mail benachrichtigen.  Eigene Mails
        landen als Eingang in der eigenen BBS, fremde gehen als Mail zurueck
        (auf demselben Weg wie jede Mail).  Keine Rueckmeldung auf eine
        Rueckmeldung (Schleifenschutz)."""
        if msg.subject.startswith(self._BOUNCE_PREFIXES):
            return
        subject = f"{self.BOUNCE_SUBJECT}{msg.subject}"[:80]
        body = (f"Your mail to {msg.to_call} of "
                f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(msg.created))} "
                f"was discarded.\n{reason}\n\nSubject: {msg.subject}\n{msg.body}")
        own = self._own_bases()
        sender = msg.from_call.upper()
        try:
            if sender.split("-")[0] in own:
                self.store.store_incoming(self.cfg.local_call, sender, subject, body)
                self.mail_status(f"Bounce for mail #{msg.id} stored in the BBS.", "info")
            else:
                self.store.queue_outgoing(self.cfg.local_call, sender, subject, body)
                self.mail_status(f"Bounce for mail #{msg.id} to {sender} in the "
                            f"queue.", "info")
        except Exception:
            self.log.exception("bounce to the sender")

    def _reject_invalid_pending_mail(self) -> None:
        """Alle wartenden Mails mit ungueltigem Empfaenger aufgeben.

        Auch Mails aus aelteren Versionen, die schon in der Warteschlange
        liegen; der Zustand ``failed`` verhindert jeden weiteren Versuch."""
        now = time.time() + 10 ** 9
        seen: set[int] = set()
        for target in self.store.pending_targets(now=now):
            for msg in self.store.pending_for(target, now=now):
                if msg.id in seen:
                    continue
                seen.add(msg.id)
                self._reject_invalid_recipient(msg)

    def _check_pending_mail(self) -> None:
        """Wegwahl fuer alle faelligen Mails (nie zweimal gleichzeitig).

        Timer, Relay-Kick und ``_retry_soon`` rufen aus verschiedenen Threads;
        parallel konnten zwei MeshCom-Uebergaben an den Mailforwarder starten
        (Review 28.11.).  Laeuft schon eine Pruefung, wird sie danach genau
        einmal wiederholt."""
        lock = self.__dict__.setdefault("_pending_check_lock", threading.Lock())
        if not lock.acquire(blocking=False):
            self._pending_check_again = True
            return
        try:
            while True:
                self._pending_check_again = False
                self._check_pending_mail_once()
                if not self._pending_check_again:
                    break
        finally:
            lock.release()

    def _check_pending_mail_once(self) -> None:
        # Vor jeder Wegwahl: ungueltige Empfaenger nie senden.
        self._reject_invalid_pending_mail()
        self._expire_relayed_mail()
        self._expire_mesh_pickup()
        self._fwd_tx_check()
        self._fwd_rx_expire()
        self._gm_out_expire()
        self._gm_poll()
        require = self.cfg.getbool("smtp", "require_mheard", True)
        from .mailbox_box.fbbfwd import parse_bbs_address
        for target in self.store.pending_targets():
            if blocklist.is_blocked(self.cfg, target):
                continue
            pending = [m for m in self.store.pending_for(target)
                       if m.to_call.upper() == target.upper()
                       and not blocklist.is_blocked(self.cfg, m.from_call)]
            if not pending:
                continue
            if self._is_local_mail_target(target):
                for msg in pending:
                    self._deliver_local_mail(msg)
                continue
            bbs_addr = parse_bbs_address(target)
            if bbs_addr is not None and pending:
                if self._handover_mail_to_bbs_sf(pending, bbs_addr[0], bbs_addr[1]):
                    continue
                if not self._forced_relay(pending[0]):
                    continue
            forced_all = bool(pending) and all(self._forced_relay(m) for m in pending)
            forwarder_failed = False
            if forced_all:
                # Mailforwarder zuerst: alles an den Mailserver, keine eigene
                # Zustellung solange er erreichbar ist.  Erst wenn seine
                # Funkrunde gescheitert/gesperrt ist, faellt die Wegwahl unten
                # auf die Alternative (Mesh-Route bzw. direkt) durch.  Kein
                # MeshCom fuer Postfach-Mail.
                hf = self._forwarder_hf() or self._forced_relay(pending[0])
                forwarder_failed = self._forwarder_failed(pending[0])
                if not forwarder_failed:
                    step = self._radio_step(hf, True)
                    if step == mailroute.WAIT or self._fwd_tx is not None:
                        continue
                    if step == mailroute.TRY:
                        self.dispatcher.schedule("@" + hf)
                        continue
                # Forwarder fehlgeschlagen -> Alternative (direkte Zustellung
                # bzw. Mesh-Weg) im normalen Ablauf unten.
            is_fwd = bool(pending) and self._is_forwarder_mail(pending[0])
            target_hf = self._relay_hf_call(target, forwarder=is_fwd)
            step = self._radio_step(target_hf, (not require) or is_fwd,
                                    ignore_multihop=forwarder_failed)
            if step == mailroute.TRY:
                self.dispatcher.schedule(target)
                continue
            if step == mailroute.WAIT:
                continue
            # Mesh-Routing vor MeshCom: ist der erste Hop der Route frisch zu hoeren,
            # geht die Mail dorthin; sonst wie bisher MeshCom, dann Forwarder.
            if self._mesh_route_first(pending):
                continue
            # Funk nicht (mehr) moeglich: im MeshCom-Netz als DM.
            if self._mesh_mail_direct() and (self._mesh_deliver_mail(target)
                                             or self._mesh_heard(target)):
                continue
            # Weder Funk noch MeshCom: ueber die Weiterleitungsstation (via aus
            # der beantworteten Mail bzw. [smtp] gateway).
            self._schedule_relay(target)

    # -- Wegwahl: Funk (alle Ports) > MeshCom > Weiterleitungsstation -------
    def _radio_signal(self, call: str, port: RadioPort,
                      max_age: Optional[float] = None,
                      entry=None) -> Optional[float]:
        """Zeitpunkt, zu dem ``call`` auf ``port`` per Funk erreichbar ist.

        Erreichbar heisst: innerhalb ``max_age`` auf diesem Port gehoert
        oder dort gerade eine nutzbare ARQ-Verbindung (auch AX.25, nicht nur
        Mercury/VARA) zu dieser Station.  Liefert ``None``, wenn beides nicht
        zutrifft.  Eine Verbindung zaehlt mit dem aktuellen Zeitpunkt; sie
        bleibt auch dann erreichbar, wenn das letzte Hoeren laenger her ist
        (Befund 6)."""
        if not self._has_cap("arq", port):
            return None
        # HAMNET: die bestehende TCP-Verbindung zaehlt als erreichbar
        # (Server: angemeldete Clients; Client: der Server).  Ohne Verbindung
        # ist der Port nicht erreichbar, auch wenn MHeard noch etwas kennt;
        # andere Stationen hinter dem Server kennt nur MHeard.
        if getattr(port, "effective_modem", "") == "hamnet":
            from .hamnet import reachable_bases
            transport = getattr(port, "transport", None)
            try:
                up = bool(transport and transport.is_connected())
            except Exception:
                up = False
            if not up:
                return None
            if call.upper().split("-")[0] in reachable_bases(port):
                return time.time()
            # Server-Port: hinter dem Server gibt es keine weiteren Stationen,
            # daher kein MHeard-Rueckfall fuer nicht angemeldete Clients.
            if getattr(getattr(port, "cfg", None), "modem", "") == "hamnet-server":
                return None
        entry = entry if entry is not None else self.mheard.get(call)
        if entry is not None and getattr(entry, "via", ""):
            # 0.47.75: nur ueber Digipeater gehoert -> keine direkte
            # Erreichbarkeit.  Den Weg ueber den Digipeater waehlt das
            # Mesh-Routing (Route via <Digi>), nicht ein Direktanruf.
            entry = None
        seen = entry.heard_at(port.name) if entry is not None else 0.0
        if seen and (max_age is None or (time.time() - seen) <= max_age):
            return seen
        # Bestehende ARQ-Verbindung (auch AX.25, mehrere Links je Port).
        if port.link_mode not in ("mercury", "ax25"):
            return None
        base = call.upper().split("-")[0]
        for slot in port.slots:
            link = slot.link
            if not link or not getattr(link, "connected", False):
                continue
            if slot.purpose == "smtp":
                continue
            if not self._slot_peer_is_gnos(port, slot):
                continue
            peer = (getattr(link, "peer_call", "") or "").upper()
            if peer and peer.split("-")[0] == base:
                return time.time()
        return None

    def _slot_peer_is_gnos(self, port, slot) -> bool:
        """Spricht die Gegenstelle dieser Verbindung GNOS/1 (Mail, HELLO)?

        Mercury/VARA: immer (GNOS/1 ist dort das Protokoll).  AX.25: nur,
        wenn die Gegenstelle ein HELLO mit Faehigkeiten geschickt hat - ein
        normales Packet-Terminal bekaeme sonst Base64-Mailzeilen auf den
        Schirm (Review 27.11.).
        """
        if self._has_cap("vara", port):
            return True
        session = getattr(slot, "session", None)
        return bool(getattr(session, "peer_caps", None))

    def _radio_candidates(self, call: str,
                          max_age: Optional[float] = None) -> list[RadioPort]:
        """Alle Funk-Ports, auf denen ``call`` gerade erreichbar ist.

        Eine Wahrheit fuer Wegwahl, Zustellung, Relay und Hinweise: alle
        nutzbaren Ports mit ``arq``, auf denen die Station innerhalb
        ``mheard_max_age`` gehoert wurde oder zu der eine ARQ-Verbindung
        besteht - ohne Ports, auf denen ``(call, port)`` gerade gescheitert
        ist.  Reihenfolge: ausdruecklicher Port bzw. ``[routes]``-Port
        zuerst, wenn das Ziel dort erreichbar ist; danach nach juengstem
        Hoeren.  ``[routes]`` ist damit Vorzug, keine Sperre."""
        call = (call or "").strip().upper()
        if not call:
            return []
        if max_age is None:
            max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
        entry = self.mheard.get(call)
        found: list[tuple[RadioPort, float]] = []
        for port in self._usable_ports():
            seen = self._radio_signal(call, port, max_age, entry)
            if seen is not None:
                found.append((port, seen))
        if not found:
            return []
        preferred = self._explicit_port()
        if preferred is None:
            route = self.ports.get(self.cfg.route_for(call))
            preferred = route
        from .hamnet import reachable_bases
        base = call.split("-")[0]
        # HAMNET nur dann vor Funk, wenn die Station direkt ueber
        # reachable_bases erreichbar ist (TCP-Verbindung); sonst normale
        # Sortierung nach juengstem Hoeren. Ausdruecklicher Port/[routes] bleibt vorn.
        found.sort(key=lambda item: (
            getattr(item[0], "effective_modem", "") == "hamnet"
            and base in reachable_bases(item[0]),
            item[1],
        ), reverse=True)
        if preferred is not None:
            for index, (port, _seen) in enumerate(found):
                if port is preferred:
                    found.insert(0, found.pop(index))
                    break
        return [port for port, _seen in found]

    def _hf_reachable(self, call: str, max_age: Optional[float] = None,
                      port: Optional[RadioPort] = None) -> bool:
        """Auf Funk erreichbar: in MHeard (innerhalb max_age) oder es besteht
        gerade eine Verbindung zu dieser Station.

        Ohne Port zaehlt jeder nutzbare Funk-Port ueber
        :meth:`_radio_candidates` (auch AX.25-Verbindungen); mit Port wie
        bisher nur dieser Port.  Eine ruhige, aber stehende Verbindung zaehlt
        sonst nach 5 min nicht mehr als "gehoert" (live 22.11.: Mail aus dem
        Mesh an die verbundene Station blieb liegen)."""
        if port is None:
            return bool(self._radio_candidates(call, max_age))
        # Mit Port wie bisher: Kontext-Port, bestehende Mercury-Verbindung
        # (kein SMTP-Link) oder MHeard auf genau diesem Port.
        link = port.link
        if (link and link.connected and self._has_cap("vara", port)
                and port.purpose != "smtp"):
            peer = (getattr(link, "peer_call", "") or "").upper()
            if peer and peer.split("-")[0] == call.upper().split("-")[0]:
                return True
        entry = self.mheard.get(call)
        if entry is None:
            return False
        seen = entry.heard_at(port.name)
        if seen:
            return max_age is None or (time.time() - seen) <= max_age
        if entry.port:
            return False
        return self.mheard.has(call, max_age)

    # -- Funk oder nicht? (gnos_ng.mailroute) ------------------------------
    RF_ATTEMPTS = 3          # SABM je Anruf

    @staticmethod
    def _rf_key(call: str) -> str:
        return (call or "").strip().upper().split("-")[0]

    def _radio_keep(self) -> Optional[float]:
        """So lange zaehlt ein Hoeren fuer einen Funkversuch (MHeard)."""
        days = self.cfg.getint("ax25", "mheard_keep_days", 7)
        return days * 86400.0 if days > 0 else None

    def _radio_order(self, call: str) -> list[RadioPort]:
        """Ports fuer den naechsten Versuch: zuletzt gehoert zuerst, beim
        zweiten Versuch moeglichst ein anderer Port als beim ersten."""
        found = self._radio_candidates(call, self._radio_keep() or 10 ** 9)
        state = self.store.radio_get(self._rf_key(call))
        if state.tries and len(found) > 1 and found[0].name == state.port:
            found = found[1:] + found[:1]
        return found

    def _radio_heard_at(self, call: str) -> float:
        """Zuletzt auf Funk gehoert (offene Verbindung = jetzt); 0 = nie."""
        keep = self._radio_keep() or 10 ** 9
        entry = self.mheard.get(call)
        seen = [self._radio_signal(call, p, keep, entry)
                for p in self._usable_ports()]
        return max([t for t in seen if t is not None], default=0.0)

    def _radio_link_to(self, call: str) -> bool:
        return any(self._radio_signal(call, p, -1.0) is not None
                   for p in self._usable_ports())

    RADIO_DOWN_GRACE = 900.0

    def _radio_station(self) -> str:
        """``up``, ``down`` (Modem fehlt, noch warten) oder ``none``
        (reiner MeshCom-Betrieb bzw. Modem laenger als 15 min weg)."""
        if self.simple_ui:
            return "none"                  # MeshCom-Client: ohne Wartezeit
        arq = [p for p in self._usable_ports() if self._has_cap("arq", p)]

        def ready(port) -> bool:
            check = getattr(getattr(port, "transport", None), "is_connected", None)
            return not callable(check) or bool(check())

        if arq and (not self.running or any(ready(p) for p in arq)):
            self._radio_down_since = 0.0
            self._radio_down_told = False
            return "up"
        configured = any(getattr(getattr(p, "cfg", None), "modem", "none") != "none"
                         for p in self.ports.values())
        if not configured or not self.running:
            return "none"
        now = time.time()
        if not getattr(self, "_radio_down_since", 0.0):
            self._radio_down_since = now
            self.log.info("mail: no radio modem available - mail waits")
        if now - self._radio_down_since < self.RADIO_DOWN_GRACE:
            return "down"
        if not getattr(self, "_radio_down_told", False):
            self._radio_down_told = True
            self.mail_status("No radio modem for 15 min - MeshCom is used until "
                             "it is back.", "warn")
        return "none"

    def _radio_step(self, call: str, always: bool = False,
                    ignore_multihop: bool = False) -> str:
        """Jetzt auf Funk (``try``), noch warten (``wait``) oder nicht
        (``no``: MeshCom bzw. Weiterleitung).

        ``ignore_multihop``: fuer den direkten Zielanruf nach gescheitertem
        Mailforwarder, auch wenn eine 2-Hop-Route zum Ziel besteht (nur bei
        frisch gehoertem/verbundenem Ziel)."""
        station = self._radio_station()
        if station != "up":
            return mailroute.WAIT if station == "down" else mailroute.NO
        call = (call or "").strip().upper()
        if not call:
            return mailroute.NO
        if self._radio_link_to(call):
            return mailroute.TRY
        if self.rmesh_multihop_only(call):
            if not ignore_multihop:
                return mailroute.NO     # nur ueber das Mesh erreichbar: nicht direkt rufen
            # Nach gescheitertem Forwarder direkter Zielanruf nur bei frisch
            # gehoertem/verbundenem Ziel; ein alter MHeard-Eintrag soll die
            # Mesh-Route ueber den Nachbarn nicht verdraengen.
            max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
            heard_at = self._radio_heard_at(call)
            if not heard_at or time.time() - heard_at > max_age:
                return mailroute.NO
        return mailroute.step(self.store.radio_get(self._rf_key(call)), time.time(),
                              self._radio_heard_at(call), always)

    def _radio_lock_base(self) -> float:
        return float(self.cfg.getint("smtp", "rf_backoff", 1800))

    def _radio_attempt_failed(self, call: str, port=None) -> None:
        """Ein Funkversuch (Anruf oder Uebergabe) ist gescheitert."""
        key = self._rf_key(call)
        if not key:
            return
        old = self.store.radio_get(key)
        now = time.time()
        state = mailroute.after_failure(old, now, getattr(port, "name", ""),
                                        self._radio_lock_base(),
                                        heard_at=self._radio_heard_at(call))
        if state is old:
            return
        # Erster Fehlschlag einer Runde: gibt es eine Mesh-Alternative mit
        # anderem, gehoertem erstem Hop, wird die Runde sofort beendet statt
        # 60 s auf den zweiten Anruf zu warten.
        if state.tries == 1:
            alt = self._rmesh_alternative_hop(call)
            if alt:
                state = mailroute.abandon(old, now, getattr(port, "name", ""),
                                          self._radio_lock_base())
                self.store.radio_put(key, state)
                self.rmesh_link_failed(call)
                self.log.info("mesh routing: first round to %s cut short, "
                              "alternative via %s exists", call, alt)
                self._radio_report_lock(key, state, now)
                self._retry_soon()
                return
        self.store.radio_put(key, state)
        if not state.tries:
            self.rmesh_link_failed(call)
        if state.tries:
            pause = state.not_before - now
            self.mail_status(f"{key}: radio attempt {state.tries} failed - next "
                             f"attempt in {int(pause)} s.", "info")
            self._retry_soon(pause + 1)
        else:
            self._radio_report_lock(key, state, now)
            self._retry_soon()

    def _radio_give_up(self, call: str) -> None:
        """Funk fuer diese Station jetzt nicht moeglich (ganze Runde)."""
        key = self._rf_key(call)
        now = time.time()
        state = mailroute.abandon(self.store.radio_get(key), now, "",
                                  self._radio_lock_base())
        self.store.radio_put(key, state)
        self.rmesh_link_failed(call)
        self._radio_report_lock(key, state, now)

    def _radio_report_lock(self, key: str, state, now: float) -> None:
        minutes = int(round((state.not_before - now) / 60))
        self.mail_status(f"{key}: not reachable on radio - MeshCom may be used; "
                         f"next radio call when heard again, at the earliest in "
                         f"{minutes} min ('kick' calls at once).", "warn")

    def _radio_ok(self, call: str) -> None:
        """Erfolg bzw. Lebenszeichen der Station: Zustand loeschen."""
        key = self._rf_key(call)
        if key:
            self.store.radio_reset(key)

    def _mail_stall_seconds(self) -> int:
        return max(30, self.cfg.getint("smtp", "rf_stall", 90))

    def _check_mail_stall(self, now: Optional[float] = None) -> None:
        """Mailverbindung ohne Datenfluss (nur Kontrollframes) trennen."""
        now = time.time() if now is None else now
        for port in list(self.ports.values()):
            if not getattr(port, "running", False):
                continue
            for slot in list(getattr(port, "slots", None) or []):
                link = slot.link
                if link is None or not getattr(link, "connected", False):
                    continue
                note = getattr(link, "note_buffer_progress", None)
                if callable(note):
                    note()
                with self.port_context(port, slot.index):
                    if not (self.link_purpose == "smtp"
                            or self.mode in ("smtp-client", "smtp-server")
                            or self.smtp_server is not None):
                        continue
                    limit = int(self._hf_data_timeout(self._mail_stall_seconds()))
                    last = getattr(link, "last_data", None)
                    if last is None or now - last < limit:
                        continue
                    peer = link.peer_call or "?"
                    self.mail_status(f"Mail link to {peer}: no data for {limit} s "
                                     f"- disconnecting.", "warn")
                    self._hard_disconnect("no data")

    def _chat_timeout_seconds(self) -> int:
        return max(0, self.cfg.getint("station", "chat_timeout", 3600))

    def _check_chat_idle(self, now: Optional[float] = None) -> None:
        """Funk-Chatverbindung ohne Nutzdaten nach ``[station] chat_timeout``
        Sekunden (Standard 60 min, 0 = nie) geordnet trennen.

        Zaehlt nur Nutzdaten in beide Richtungen (keine Keepalive-Abfragen);
        Mail-, Datei- und Ping-Verbindungen sind ausgenommen."""
        limit = self._chat_timeout_seconds()
        if limit <= 0:
            return
        now = time.time() if now is None else now
        for port in list(self.ports.values()):
            if not getattr(port, "running", False):
                continue
            for slot in list(getattr(port, "slots", None) or []):
                link = slot.link
                if link is None or not getattr(link, "connected", False):
                    continue
                with self.port_context(port, slot.index):
                    limit = int(self._hf_data_timeout(self._chat_timeout_seconds()))
                    if (self.link_purpose != "chat"
                            or self.mode in ("smtp-client", "smtp-server")
                            or self.smtp_server is not None
                            or self.file_sender is not None
                            or getattr(self, "_mail_on_link", False)):
                        continue
                    receiver = self.file_receiver
                    try:
                        if receiver is not None and receiver.ids():
                            continue
                    except Exception:
                        pass
                    last = getattr(link, "last_data", None)
                    if last is None or now - last < limit:
                        continue
                    peer = link.peer_call or "?"
                    minutes = max(1, round(limit / 60))
                    text = (f"Chat with {peer}: no data for {minutes} min - "
                            f"disconnecting.")
                    win = self.find_window(peer, port) if peer != "?" else None
                    if win is not None:
                        win.add(f"*** {text}", "warn")
                    self.system(text, "warn")
                    if self.log:
                        self.log.info("%s", text)
                    if self.peer_caps:
                        # Gegenstelle (gnos) erfaehrt den Grund.
                        try:
                            link.send_data(f"GNOS/1 NOTICE idle {minutes} min - "
                                           f"disconnecting\n".encode())
                        except Exception:
                            pass
                    # Nicht erneut ausloesen, solange der Abbau laeuft.
                    try:
                        link.last_data = now
                    except Exception:
                        pass
                    link.disconnect()

    def _mesh_last_heard(self, call: str) -> Optional[tuple[str, float, str]]:
        """Im MeshCom-Netz erreichbar?  Erst der UDP-Strom des eigenen Knotens
        (``mail_heard_window``), dann die Serverlisten (``presence_max_age``):
        entfernte Stationen erreicht der Knoten ueber sein Internet-Gateway.
        Liefert ``(call, zeit, weg)``; ``weg`` beginnt bei den Serverlisten
        mit "Serverliste "."""
        if not self.meshcom or self.mesh_stream is None:
            return None
        if not self.cfg.getbool("meshcom", "mail_via_mesh", True):
            return None
        hit = self._mesh_lookup(call)
        # Im Mesh ist die SSID egal: ist genau diese SSID nicht online, darf
        # die Mail an eine beliebige SSID desselben Rufzeichens gehen (z. B.
        # an DL4YEL-1 adressiert, MeshCom-Knoten DL4YEL-3).
        if (hit is None and "-" in call
                and self.cfg.getbool("meshcom", "mail_any_ssid", True)):
            hit = self._mesh_lookup(call.split("-")[0])
        return hit

    def _mesh_lookup(self, call: str) -> Optional[tuple[str, float, str]]:
        """Strom (``mail_heard_window``), dann Serverlisten (``presence_max_age``)."""
        window = self.cfg.getint("meshcom", "mail_heard_window", 600)
        hit = self.mesh_stream.last_heard(call, window)
        if hit is not None or self.mesh_presence is None:
            return hit
        seen = self.mesh_presence.last_seen(
            call, self.cfg.getint("meshcom", "presence_max_age", 3600))
        if seen is None:
            return None
        return (seen[0], seen[1], f"server list {seen[2]}")

    def _mesh_heard(self, call: str) -> bool:
        return self._mesh_last_heard(call) is not None

    def _own_calls(self) -> set[str]:
        """Rufzeichen, unter denen Mail fuer diese Station ankommt: HF
        (callsign) und Mesh (mesh_call) samt Grundrufzeichen sowie das
        Knotenrufzeichen (Mail an den eigenen Knoten gehoert in die BBS)."""
        from . import meshcom as meshmod
        calls = {meshmod.norm_call(self.cfg.local_call), meshmod.norm_call(self.cfg.mesh_call)}
        calls |= self._own_bases()
        node = (self.cfg.get("meshcom", "node_call", "") or "").strip()
        if node and self.cfg.getbool("meshcom", "enabled", False):
            calls.add(meshmod.norm_call(node))
        return {c for c in calls if c}

    def _own_bases(self) -> set[str]:
        """Grundrufzeichen dieser Station (HF und Mesh)."""
        return {self.cfg.base_call.upper(), self.cfg.mesh_call.upper().split("-")[0]}

    def _is_local_mail_target(self, to_call: str) -> bool:
        """Basisrufzeichen und eigene SSIDs gehoeren ins lokale Postfach."""
        from .mailbox_box.fbbfwd import parse_bbs_address
        to = (to_call or "").strip().upper()
        return (bool(to) and parse_bbs_address(to) is None
                and to.split("-", 1)[0] in self._own_bases()
                and not self._same_base_relay_target(to))

    def _deliver_local_mail(self, msg: Message) -> bool:
        """Lokal zustellen; auch nach Abbruch zwischen Eingang und Ausgang idempotent."""
        lock = self.__dict__.setdefault("_local_mail_lock", threading.Lock())
        with lock:
            incoming_id = "local." + msg.msgid
            existing = self.store.find_by_msgid(incoming_id)
            created = existing is None
            try:
                if created:
                    self.store.store_incoming(msg.from_call, msg.to_call,
                                              msg.subject, msg.body,
                                              msgid=incoming_id, origin="local")
                current = self.store.get(msg.id)
                if current is not None and current.state != "sent":
                    self.store.mark_sent(msg.id)
            except Exception:
                self.log.exception("mail: local delivery of #%s failed", msg.id)
                return False
        if created:
            self.new_mail_status(f"NEW MAIL: local mail from {msg.from_call} "
                                 f"to {msg.to_call}: {msg.subject}", "ok")
            self.notify(f"New mail from {msg.from_call}")
            self.sound("mail")
        return True

    def _same_base_relay_target(self, to_call: str) -> bool:
        """Mail an eine ANDERE Station mit dem eigenen Grundrufzeichen?

        Grundsaetzlich gilt Mail an das eigene Grundrufzeichen als eigene
        Post (auch DB0SEP -> DB0SEP-2).  Ausnahme (Live-Befund F10, 27.11.):
        Die Adresse hat eine SSID, ist keine der eigenen Adressen (Station,
        SMTP, Mesh, Knoten), ``[smtp] relay`` ist an und genau diese Station
        ist gerade per Funk erreichbar (offene Verbindung oder in MHeard
        innerhalb ``mheard_max_age``).  Dann wird die Mail weitergeleitet,
        statt im eigenen Postfach zu landen.
        """
        from . import meshcom as meshmod
        to = meshmod.norm_call(to_call or "")
        if not to or "-" not in to:
            return False
        if to.split("-")[0] not in self._own_bases():
            return False
        own_exact = {meshmod.norm_call(self.cfg.local_call),
                     meshmod.norm_call(self.cfg.smtp_call),
                     meshmod.norm_call(self.cfg.mesh_call)}
        node = (self.cfg.get("meshcom", "node_call", "") or "").strip()
        if node:
            own_exact.add(meshmod.norm_call(node))
        if to in own_exact:
            return False
        if not self.cfg.getbool("smtp", "relay", True):
            return False
        for port in self._usable_ports():
            for slot in getattr(port, "slots", None) or []:
                link = slot.link
                if (link is not None and getattr(link, "connected", False)
                        and (getattr(link, "peer_call", "") or "").upper() == to):
                    return True
        max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
        return to in [c.upper() for c in self.mheard.candidates(to, max_age)
                      if c.upper() == to]

    def _forwarder(self) -> str:
        """Konfigurierter Mailforwarder ([smtp] mailforwarder), leer wenn aus,
        ungueltig (Befund V2) oder wenn diese Station selbst der Mailforwarder ist."""
        from . import meshcom as meshmod

        fwd = (self.cfg.get("smtp", "mailforwarder", "") or "").strip().upper()
        if not fwd or not meshmod.valid_call(fwd):
            return ""
        if fwd in (self.cfg.local_call.upper(), self.cfg.mesh_call.upper()):
            return ""
        return fwd

    def _forwarder_node(self) -> str:
        """MeshCom-Knoten des Mailforwarders ([smtp] mailforwarder_node), nur wenn gueltig."""
        from . import meshcom as meshmod

        node = (self.cfg.get("smtp", "mailforwarder_node", "") or "").strip().upper()
        if not node or not meshmod.valid_call(node):
            return ""
        return node

    def _forwarder_hf(self) -> str:
        """HF-Rufzeichen des Mailforwarders ([smtp] mailforwarder_hf).

        Leer ohne Mailforwarder.  Ist der Schluessel leer, gilt das
        Rufzeichen aus ``mailforwarder``; ist der Wert ungueltig oder eine
        eigene Station, gibt es kein eigenes HF-Rufzeichen."""
        from .config import is_valid_callsign

        fwd = self._forwarder()
        if not fwd:
            return ""
        hf = (self.cfg.get("smtp", "mailforwarder_hf", "") or "").strip().upper()
        if not hf:
            return fwd if is_valid_callsign(fwd, allow_mesh_ssid=False) else ""
        if not is_valid_callsign(hf, allow_mesh_ssid=False):
            return ""
        if hf in (self.cfg.local_call.upper(), self.cfg.mesh_call.upper()):
            return ""
        return hf

    def _is_forwarder_mail(self, msg: Message) -> bool:
        """Mail ist an den Mailforwarder selbst adressiert.

        Dazu zaehlen sein Rufzeichen, sein Grundrufzeichen ohne SSID, sein
        Mesh-Knoten (``mailforwarder_node``) und sein HF-Rufzeichen.  Andere
        SSIDs desselben Grundrufzeichens sind andere Stationen und gehoeren
        nicht dazu."""
        fwd = self._forwarder()
        if not fwd:
            return False
        fwd_hf = self._forwarder_hf()
        hf_base = fwd_hf.split("-")[0] if fwd_hf else ""
        to = (msg.to_call or "").upper()
        node = self._forwarder_node()
        return (to in (fwd, fwd.split("-")[0])
                or bool(node and to == node)
                or bool(fwd_hf and to in (fwd_hf, hf_base)))

    def _relay_hf_call(self, relay: str, forwarder: bool = False) -> str:
        """Rufzeichen, unter dem ``relay`` auf HF erreicht wird.

        Der Mailforwarder kann im Mesh ein anderes Rufzeichen haben als auf
        HF (z. B. Mesh ``DB0SEP-2`` ueber Knoten ``DB0SEP-12``, HF
        ``DL4QB-2``).  Ein blosses Grundrufzeichen ohne SSID wird nur dann
        umgesetzt, wenn die Mail nachweislich an den Mailforwarder geht
        (``forwarder=True``); andere Stationen desselben Grundrufzeichens
        bleiben unter ihrem eigenen Rufzeichen erreichbar."""
        relay = (relay or "").strip().upper()
        fwd = self._forwarder()
        hf = self._forwarder_hf()
        node = self._forwarder_node()
        if not (fwd and hf):
            return relay
        if relay == fwd or (node and relay == node):
            return hf
        if forwarder and "-" not in relay and relay == fwd.split("-")[0]:
            return hf
        return relay

    def _forced_relay(self, msg: Message) -> str:
        """Mailforwarder, ueber den diese Mail zwingend laeuft ("" = normal).

        Mails an den Mailforwarder selbst (genau sein Rufzeichen, sein
        Grundrufzeichen oder sein Knoten ``mailforwarder_node``): ohne HF oder
        wenn er nur im Mesh erreichbar ist per gm: ueber ihn (dort landen sie
        in der BBS; seit 0.21.0, vorher hingen sie bei Mesh-only-Stationen
        fest), mit HF wie bisher direkt.  Ausgenommen sind andere SSIDs
        desselben Grundrufzeichens (andere Stationen) und Mails, die schon
        beim Mailforwarder waren (Schleifenschutz ueber den Pfad)."""
        fwd = self._forwarder()
        if not fwd:
            return ""
        fwd_hf = self._forwarder_hf()
        hf_base = fwd_hf.split("-")[0] if fwd_hf else ""
        to = msg.to_call.upper()
        to_server = self._is_forwarder_mail(msg)
        if to_server:
            # Mit ARQ wie bisher direkt zum Mailforwarder (Funk zuerst,
            # auch wenn er noch nicht gehoert wurde), ausser er ist nur im
            # Mesh zu erreichen; ohne HF (nur MeshCom) immer per gm:.
            # Mehrport: irgendein nutzbarer Port mit ARQ genuegt.
            if (any(self._has_cap("arq", p) for p in self._usable_ports())
                    and self._forwarder_route() != "mesh"):
                return ""
        elif (to.split("-")[0] == fwd.split("-")[0]
              or (hf_base and to.split("-")[0] == hf_base)):
            return ""
        visited = {c.strip() for c in (msg.path or "").upper().split(",") if c.strip()}
        if fwd in visited or (fwd_hf and fwd_hf in visited):
            return ""
        return fwd

    def _forwarder_failed(self, msg: Message) -> bool:
        """Ist der zwingende Mailforwarder gerade nicht erreichbar/gesperrt?

        Eine gesperrte Funkrunde zaehlt auch dann, wenn der Port die Station
        ueber eine offene HAMNET-Verbindung fuer erreichbar haelt (z. B.
        Forwarder mit demselben Grundrufzeichen wie der HAMNET-Server).
        Nur dann darf die Wegwahl auf eine Alternative (Mesh-Route/direkt)
        ausweichen; vorher gilt immer zuerst der Mailforwarder."""
        forced = self._forced_relay(msg)
        if not forced:
            return False
        hf = self._forwarder_hf() or forced
        state = self.store.radio_get(self._rf_key(hf))
        if mailroute.locked(state, time.time()):
            return True
        return self._radio_step(hf, True) == mailroute.NO

    def _mail_relay_for(self, msg: Message) -> str:
        """Weiterleitungsstation fuer eine nicht direkt erreichbare Mail."""
        from . import meshcom as meshmod

        forced = self._forced_relay(msg)
        if forced and not self._forwarder_failed(msg):
            return forced
        hop = self.rmesh_next_hop(msg)       # Mesh-Routing (nur wenn aktiv)
        if hop:
            return hop
        relay = (msg.via or self.cfg.get("smtp", "gateway", "") or "").strip().upper()
        if not relay or not meshmod.valid_call(relay):
            return ""
        if relay in (self.cfg.local_call.upper(), self.cfg.mesh_call.upper()):
            return ""
        if relay.split("-")[0] == msg.to_call.upper().split("-")[0]:
            return ""
        visited = {c.strip() for c in (msg.path or "").upper().split(",") if c.strip()}
        if relay in visited:
            return ""
        return relay

    def _relay_usable(self, msg: Message) -> bool:
        """Weiterleitung moeglich: Relay bekannt und auf einem Funk-Port
        gehoert/verbunden (alle Ports, nicht nur der Kontext-Port)."""
        relay = self._mail_relay_for(msg)
        if not relay:
            return False
        hf_relay = self._relay_hf_call(relay)
        return bool(self._radio_candidates(
            hf_relay, self.cfg.getint("smtp", "mheard_max_age", 960)))

    def _relay_candidates(self, relay: str) -> list[Message]:
        """Faellige Mails, die ueber ``relay`` laufen sollen."""
        require = self.cfg.getbool("smtp", "require_mheard", True)
        relay = relay.upper()
        fwd_hf = self._forwarder_hf()
        out: list[Message] = []
        seen: set[int] = set()
        for target in self.store.pending_targets():
            pending = [m for m in self.store.pending_for(target)
                       if m.id not in seen and m.to_call.upper() == target.upper()]
            # Ueber den Mailforwarder laufen Mails unabhaengig davon, ob das
            # Ziel hier direkt erreichbar waere.
            for msg in pending:
                forced = self._forced_relay(msg)
                if forced and (forced == relay
                               or (fwd_hf and relay == fwd_hf)):
                    seen.add(msg.id)
                    out.append(msg)
            is_fwd = bool(pending) and self._is_forwarder_mail(pending[0])
            target_hf = self._relay_hf_call(target, forwarder=is_fwd)
            direct = self._radio_step(target_hf, (not require) or is_fwd) != mailroute.NO
            if direct or (self._mesh_mail_direct() and self._mesh_heard(target)):
                continue
            for msg in pending:
                if msg.id in seen:
                    continue
                if self._mail_relay_for(msg) == relay:
                    seen.add(msg.id)
                    out.append(msg)
        return out

    def _mesh_route_first(self, pending: list) -> bool:
        """Mesh-Route mit hoerbarem erstem Hop nutzen (vor MeshCom).

        True = Anruf beim ersten Hop geplant; False = alter Weg (MeshCom,
        Forwarder).  Grund je Mail im Log (nur bei Aenderung)."""
        max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
        for msg in pending:
            try:
                if not self.rmesh_prefers_mesh(msg):
                    continue
                hop = self.rmesh_next_hop(msg)
                if not hop:
                    continue
                hf_hop = self._relay_hf_call(hop)
                if not self._radio_candidates(hf_hop, max_age):
                    self._rmesh_decision_log(
                        msg, "first hop %s not heard within %d s - MeshCom/forwarder"
                        % (hf_hop, max_age))
                    continue
                self._rmesh_decision_log(
                    msg, "first hop %s heard - call scheduled, MeshCom skipped" % hf_hop)
                self.dispatcher.schedule("@" + hf_hop)
                return True
            except Exception:
                self.log.exception("mesh routing: route-first failed")
        return False

    def _schedule_relay(self, target: str) -> None:
        max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
        for msg in self.store.pending_for(target):
            if msg.to_call.upper() != target.upper():
                continue
            self.rmesh_mail_search(msg)
            relay = self._mail_relay_for(msg)
            if not relay:
                continue
            hf_relay = self._relay_hf_call(relay)
            if self._radio_candidates(hf_relay, max_age):
                self.dispatcher.schedule("@" + hf_relay)

    # -- Mail ueber MeshCom (Rueckfall, wenn auf HF nicht gehoert) --------
    def _mesh_mail_direct(self) -> bool:
        """Darf diese Station Mails/Abholhinweise selbst an Empfaenger ins MeshCom senden?

        Nur die Mailserver-Zentrale (``[meshcom] hub_mode = yes`` und kein
        ``mailforwarder``).  Normale Stationen muessen mindestens einen
        Mailforwarder eintragen; ohne bleibt ihre Post in der Warteschlange,
        statt still selbst als Mailserver im Mesh aufzutreten."""
        return not self._forwarder() and self.hub_mode()

    def _mesh_deliver_mail(self, target: str) -> bool:
        """Faellige Mails an ``target`` als MeshCom-DM senden.

        Nur wenn MeshCom aktiv ist, ``mail_via_mesh`` an ist und das
        Rufzeichen innerhalb ``mail_heard_window`` im Strom des Knotens
        gehoert wurde oder laut MeshCom-Serverliste innerhalb
        ``presence_max_age`` aktiv war.  Mit SSID zaehlt genau dieses
        Rufzeichen.
        """
        if blocklist.is_blocked(self.cfg, target):
            return False
        if not self._mesh_mail_direct():
            return False
        if any(self._forced_relay(m) for m in self.store.pending_for(target)
               if m.to_call.upper() == target.upper()
               and not blocklist.is_blocked(self.cfg, m.from_call)):
            return False
        hit = self._mesh_last_heard(target)
        if hit is None:
            # Nach einem Abholhinweis nicht mehr online: merken.  Der naechste
            # Hinweis wartet, bis die Station wieder gehoert wird.
            gone = [m.id for m in self.store.pending_for(target)
                    if m.to_call.upper() == target.upper() and m.mesh_notices and not m.mesh_gone]
            if gone:
                self.store.note_mesh_gone(gone)
            return False
        call, heard_at, path = hit
        want = target.upper()
        with self._mesh_mail_lock:
            if self.cfg.getbool("meshcom", "mail_pickup", True):
                return self._mesh_notify(target, want, call, heard_at, path)
            return self._mesh_send_mails(target, want, call, heard_at, path)

    # Abholhinweise bremsen (live 04.12.: nach Neustart sofort Hinweis an
    # eine Station, die gerade las; viele wartende Mails = Sturm im Mesh)
    NOTICE_START_DELAY = 600      # s nach Programmstart kein Hinweis
    NOTICE_READ_QUIET = 900       # s nach m?/w derselben Station kein Hinweis
    NOTICE_GAP = 60               # s Mindestabstand zwischen zwei Hinweisen

    def _notice_state_path(self) -> Path:
        return self.cfg.mailbox_path.parent / "mesh_notice_state.json"

    def _notice_state_load(self) -> None:
        try:
            data = json.loads(self._notice_state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now = time.time()
        for key, dst, keep in (("hold", self._notice_hold, 0),
                               ("read", self._notice_read, self.NOTICE_READ_QUIET)):
            items = data.get(key) if isinstance(data, dict) else None
            if not isinstance(items, dict):
                continue
            for call, ts in items.items():
                if isinstance(ts, (int, float)) and ts + keep > now:
                    dst[str(call).upper()[:12]] = float(ts)

    def _notice_state_save(self) -> None:
        now = time.time()
        data = {"hold": {c: t for c, t in self._notice_hold.items() if t > now},
                "read": {c: t for c, t in self._notice_read.items()
                         if t + self.NOTICE_READ_QUIET > now}}
        try:
            path = self._notice_state_path()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            self.log.warning("MeshCom: notice state not saved: %s", exc)

    def _notice_note_read(self, base: str) -> None:
        self._notice_read[base.upper()] = time.time()
        self._notice_state_save()

    def _notice_braked(self, want: str, now: float) -> bool:
        """Hinweis jetzt zurueckhalten (Start, Station liest, Abstand)?"""
        if now - self.started_at < self.NOTICE_START_DELAY:
            return True
        base = want.split("-")[0].upper()
        if now - self._notice_read.get(base, 0.0) < self.NOTICE_READ_QUIET:
            return True
        return now - self._notice_last_tx < self.NOTICE_GAP

    def _mesh_notify(self, target: str, want: str, call: str, heard_at: float,
                     path: str) -> bool:
        """Abholhinweis (BBS-Prinzip) statt der Mail selbst.

        Die MeshCom-Quittung bestaetigt nur den Knoten, nicht die App.  Daher
        erst ein kurzer Hinweis; die Mail geht erst raus, wenn der Empfaenger
        mit ``m?`` antwortet (``_mesh_pickup``).  Liefert True, solange die
        Station im Mesh online ist (dann keine Weiterleitung)."""
        from . import meshcom as meshmod
        now = time.time()
        if blocklist.is_blocked(self.cfg, want) or blocklist.is_blocked(self.cfg, call):
            return True
        mails = [m for m in self.store.pending_for(target) if m.to_call.upper() == want
                 and not blocklist.is_blocked(self.cfg, m.from_call)]
        if not mails:
            return True
        interval = self.cfg.getint("meshcom", "pickup_notice_interval", 43200)
        new = any(m.mesh_notices == 0 for m in mails)
        count = max(m.mesh_notices for m in mails)
        last = max(m.mesh_last for m in mails)
        forced = any(m.id in self._kick_mail for m in mails)
        # Abstaende 12, 24, 48, dann 72 h (pickup_notice_interval mal 1/2/4/6).
        wait = interval * (1, 2, 4, 6)[min(max(count, 1), 4) - 1]
        due = new or forced or (now - last >= wait)
        if not due or (not forced and now < self._notice_hold.get(want, 0.0)):
            return True
        if not forced and self._notice_braked(want, now):
            return True
        latest = max(mails, key=lambda m: m.created)
        budget = self.cfg.getint("meshcom", "max_bytes", meshmod.DEFAULT_LINE_BYTES)
        lines: list[str] = []
        while budget >= 40:
            text = meshmod.pickup_notice(len(mails), want, latest.from_call,
                                         latest.subject, max_bytes=budget,
                                         sender=self.cfg.mesh_call.split("-")[0])
            try:
                lines = self._mesh_lines(text)
            except ValueError:
                lines = []
            if len(lines) == 1:
                break
            budget -= 8
        if len(lines) != 1:
            return True
        # Zaehlt sofort (kein Doppel-Hinweis, solange er unterwegs ist), wird
        # aber zurueckgenommen, wenn ihn der Knoten des Empfaengers nicht
        # quittiert oder er beim Beenden noch nicht gesendet war (live 22.11.
        # 18:52: Hinweis beim Neustart verloren -> lange Funkstille).
        tag = {"notice": {m.id: m.mesh_last for m in mails}, "want": want, "call": call,
               "presence": path.startswith("server list")}
        if self.meshcom.send_lines(call, lines, tag=tag, track=True) == []:
            return False
        self.store.note_mesh_notice([m.id for m in mails], now)
        self._notice_last_tx = now
        nr = count + 1 if not new else 1
        ago = int(now - heard_at)
        where = (f"according to {path} active {ago // 60} min ago"
                 if path.startswith("server list") else f"in the mesh {ago} s ago")
        other = f" (as {call})" if call.upper() != want else ""
        ids = ", ".join(f"#{m.id}" for m in mails)
        self.mail_status(f"Mail {ids} to {want}: pickup notice {nr} via MeshCom{other}, "
                    f"{where}; delivery after '{meshmod.PICKUP_COMMAND}'.", "info")
        self._log_monitor("MESH", None, error=f"MeshCom: pickup notice to {call} ({ids})")
        return True

    # -- Uebergang von einer alten BBS ([meshcom] legacy_bbs) ---------------
    def _legacy_words(self) -> list[str]:
        raw = self.cfg.get("meshcom", "legacy_bbs", "") or ""
        return [w for w in re.split(r"[,\s]+", raw) if w]

    def _legacy_lines(self) -> list[str]:
        text = (self.cfg.get("meshcom", "legacy_text", "") or "").strip() or \
            "This BBS has changed, old commands no longer work."
        help_ = (self.cfg.get("meshcom", "legacy_help", "") or "").strip() or (
            "Help: m? = read mail (w = more, del = delete) | m:CALL:subject:text = send mail")
        lines: list[str] = []
        for part in (text, help_):
            try:
                lines.extend(self._mesh_lines(part))
            except ValueError:
                pass
        return lines

    def _mesh_legacy(self, call: str, text: str) -> bool:
        """Befehl der alten BBS (z. B. ``db0sep l``): sofort Hinweis auf die
        neue Syntax per DM (legacy_text + legacy_help).  Hoechstens ein
        Hinweis je Rufzeichen und Minute (Schutz vor Schleifen)."""
        from . import meshcom as meshmod
        words = self._legacy_words()
        if not words or not meshmod.legacy_command(text, words):
            return False
        if meshmod.norm_call(call) in self._own_calls():
            return True             # eigener Knoten/eigene Station: nie antworten
        shown = " ".join((text or "").split())[:40]
        now = time.time()
        if now - self._legacy_last.get(call, 0.0) < 60:
            self.log.info("MeshCom: old BBS command from %s (%s), hint sent less "
                          "than 60 s ago", call, shown)
            return True
        self._legacy_last[call] = now
        lines = self._legacy_lines()
        if lines and self.meshcom:
            self.meshcom.send_lines(call, lines, track=False)
        self.mail_status(f"MeshCom: old BBS command '{shown}' from {call} - hint to "
                         f"the new syntax sent.", "info")
        return True

    def _mesh_pickup_ok(self, call: str, body: str = "m?") -> bool:
        """DM ohne Kennung trotzdem an gnos?  Nur bekannte Steuertexte von
        Stationen, die dazu passen; alles andere bleibt beim Knotenbetreiber.

        - ``m:<call>:<betreff>:<text>`` (Mail-Auftrag) von jeder Station,
        - ``m?`` von jeder Station (Antwort: Post oder kurz ``no mail``),
        - ``w``/``del`` von einer Station, die gerade blaettert,
        - ``del all`` auch ohne Blaettern, wenn Post wartet,
        - Fortsetzungszeilen einer laufenden Einlieferung (``gm:``),
        - Antworten des Mailforwarders (``<forwarder>: w`` / ``msg saved``)."""
        from . import meshcom as meshmod
        call = call.upper()
        base = call.split("-")[0]
        try:
            if body and meshmod.legacy_command(body, self._legacy_words()):
                return True          # alter BBS-Befehl: Hinweis auf neue Syntax
            if (meshmod.is_mail_command(body) or meshmod.is_internet_command(body)
                    or meshmod.is_bare_internet_command(body)):
                return True          # Mail-Auftrag, kein Kanal noetig
            if meshmod.is_pickup_command(body):
                return True          # jeder darf fragen; ohne Post "no mail"
            cmd = meshmod.page_command(body)
            if cmd:
                return (base in self._mesh_paging
                        or (cmd == "delall" and bool(self._mesh_pickup_mails(base))))
            if call in self._fwd_rx:
                return True
            # Abholhinweis einer fremden gnos-Station: erkennen und anzeigen,
            # aber nicht automatisch abholen (seit 0.22.17).
            if self._fetch_notice(call, body) is not None:
                return True
            # m?g (Abholung durch gnos) nur mit Kennung hf:<call>; ohne
            # Kennung bleibt es beim Knotenbetreiber (App-Tippfehler).
            return self._fwd_inner(call, body) is not None
        except Exception:
            return False

    # -- Ausgabe im Mesh in Bloecken (Mailserver) --------------------------
    def _mesh_mail_lines(self, msg: Message) -> list[str]:
        from . import meshcom as meshmod
        try:
            return self._mesh_lines(meshmod.mail_text(msg.from_call, msg.subject, msg.body))
        except ValueError:
            return []

    def _mesh_pickup(self, call: str) -> None:
        """``m?`` von ``call``: wartende Mails an dieses Rufzeichen (beliebige
        SSID) in Bloecken zu ``pickup_lines`` Zeilen ausgeben; ein erneutes
        ``m?`` setzt an der Stelle fort, an der zuletzt aufgehoert wurde."""
        if blocklist.is_blocked(self.cfg, call):
            self._mesh_reply(call, blocklist.BLOCK_NOTICE)
            return
        base = call.split("-")[0].upper()
        now = time.time()
        self._mesh_nomail_prune(now)
        mails = self._mesh_pickup_mails(base)
        if not mails:
            self._mesh_pickup_nomail(call, base, now)
            return
        # Es liegt Post vor: Zaehler und Sperre fuer "no mail" sind fuer
        # dieses Rufzeichen wieder frei (seit 0.22.12).
        self._mesh_nomail.pop(base, None)
        self._mesh_nomail_logged.discard(base)
        resumed = any(self._mesh_read_pos.get(m.id) for m in mails)
        self.mail_status(f"MeshCom: {call} picks up {len(mails)} mail(s)"
                    f"{' (continued)' if resumed else ''}.", "ok")
        self._mesh_paging[base] = {"call": call, "t": now}
        self._notice_note_read(base)
        self._mesh_page_next(base)

    def _mesh_nomail_prune(self, now: float) -> None:
        """Zustand fuer "no mail" auffrischen: Eintraege, deren Sperre
        abgelaufen ist und deren letzte Anfrage laenger als
        ``pickup_nomail_lock`` zurueckliegt, samt Merker loeschen (Dict
        bleibt klein)."""
        lock = self.cfg.getint("meshcom", "pickup_nomail_lock", 900)
        for key, state in list(self._mesh_nomail.items()):
            _count, last_ts, lock_until = state
            if lock <= 0 or (lock_until <= now and now - last_ts >= lock):
                del self._mesh_nomail[key]
                self._mesh_nomail_logged.discard(key)

    def _mesh_pickup_nomail(self, call: str, base: str, now: float, reply=None, text="no mail") -> None:
        """``m?`` ohne Post: erst ``no mail``; die ``pickup_nomail_max``-te
        Anfrage (Standard 3) antwortet mit Sperrhinweis und sperrt die Station
        ab diesem Hinweis fuer ``pickup_nomail_lock`` s (Standard 900).
        Waehrend der Sperre wird nichts gesendet, nur einmal je Sperre
        gemeldet.  ``pickup_nomail_max = 0`` oder ``pickup_nomail_lock = 0``
        schaltet die Begrenzung ab (immer ``no mail``)."""
        lock = self.cfg.getint("meshcom", "pickup_nomail_lock", 900)
        limit = self.cfg.getint("meshcom", "pickup_nomail_max", 3)
        if reply is None:
            reply = lambda value: self._mesh_reply(call, value)
        if lock <= 0 or limit <= 0:     # Begrenzung aus: immer antworten
            self._mesh_nomail.pop(base, None)
            self._mesh_nomail_logged.discard(base)
            reply(text)
            self.mail_status(f"MeshCom: {call} asks for mail - none.", "info")
            return
        state = self._mesh_nomail.get(base)
        if state is not None:
            count, last_ts, lock_until = state
            if now < lock_until:
                # Sperre laeuft: nicht senden, nur einmal je Sperre melden.
                if base not in self._mesh_nomail_logged:
                    self._mesh_nomail_logged.add(base)
                    left = max(1, int((lock_until - now + 59) // 60))
                    self.mail_status(f"MeshCom: {call} asks for mail again - none, "
                                     f"not answered (locked for {left} min).", "info")
                return
            # Sperre abgelaufen oder letzte Anfrage zu lange her: neu zaehlen.
            if (lock_until > 0 and lock_until <= now) or now - last_ts >= lock:
                count = 0
                lock_until = 0
                self._mesh_nomail_logged.discard(base)
        else:
            count = 0
            last_ts = now
            lock_until = 0
        count += 1
        last_ts = now
        if count >= limit:
            minutes = max(1, (lock + 59) // 60)
            reply(f"{text} - {minutes} min gesperrt, bitte an {blocklist.CONTACT} wenden")
            lock_until = now + lock
        else:
            reply(text)
        self._mesh_nomail[base] = [count, last_ts, lock_until]
        self._mesh_nomail_logged.discard(base)
        self.mail_status(f"MeshCom: {call} asks for mail - none.", "info")

    def _mesh_pickup_mails(self, base: str) -> list[Message]:
        """Wartende Mails fuer m? (ohne die, die gerade per m?g an eine
        gnos-Station gehen)."""
        busy = self._gm_busy()
        return [m for m in self.store.pending_for(base, now=time.time() + 10 ** 9)
                if m.id not in busy and not blocklist.is_blocked(self.cfg, m.from_call)]

    def _mesh_page_next(self, base: str) -> None:
        """Naechsten Block senden; vollstaendig gesendete Mails gelten als
        zugestellt (der Empfaenger hat sie aktiv angefordert)."""
        from . import meshcom as meshmod
        sess = self._mesh_paging.get(base)
        if not sess or not self.meshcom:
            return
        call = sess["call"]
        # Abholung mit m? (App): pickup_lines Zeilen je Schritt (Standard 2,
        # seit 0.20.0); page_lines gilt nur fuer gm: zwischen gnos-Stationen.
        size = max(1, self.cfg.getint("meshcom", "pickup_lines", 2))
        # Lange Mails nur bis ``pickup_max_lines`` (Standard 6), danach
        # "mail too long for MeshCom" (Vorgabe Betreiber 28.11.2026).
        limit = self._mesh_pickup_limit()
        mails = self._mesh_pickup_mails(base)
        block: list[str] = []
        finished: list[Message] = []
        cut: dict[int, tuple[int, int]] = {}
        remaining = 0
        for msg in mails:
            full = self._mesh_mail_lines(msg)
            lines = full[:limit] if limit and len(full) > limit else full
            pos = self._mesh_read_pos.get(msg.id, 0)
            take = lines[pos:pos + max(0, size - len(block))]
            block.extend(take)
            pos += len(take)
            self._mesh_read_pos[msg.id] = pos
            if pos >= len(lines):
                finished.append(msg)
                if len(lines) < len(full):
                    cut[msg.id] = (len(lines), len(full))
                    block.extend(self._mesh_too_long_hint_lines(
                        len(lines), len(full), limit))
            else:
                remaining += len(lines) - pos
        if remaining:
            try:
                block.extend(self._mesh_lines(
                    f"{remaining} more lines. {meshmod.PAGE_PROMPT}"))
            except ValueError:
                pass
        if block:
            self.meshcom.send_lines(call, block, track=False)
        for msg in finished:
            self.store.mark_sent(msg.id)
            self._mesh_read_pos.pop(msg.id, None)
            if msg.id in cut:
                shown, total = cut[msg.id]
                self.mail_status(f"Mail #{msg.id} to {msg.to_call} via MeshCom to {call}: "
                                 f"only the first {shown} of {total} lines sent "
                                 f"(too long for MeshCom).", "warn")
                continue
            self.mail_status(f"Mail #{msg.id} to {msg.to_call} via MeshCom to {call} "
                        f"sent \u2713", "ok")
        sess["t"] = time.time()
        if not remaining:
            self._mesh_paging.pop(base, None)

    def _mesh_page_delete(self, base: str) -> None:
        """``del`` (frueher ``stop``): die angefangene Mail loeschen und die
        Ausgabe beenden.  Sie gilt als erledigt und wird nie wieder gesendet."""
        sess = self._mesh_paging.pop(base, None)
        if not sess:
            return
        deleted = 0
        for msg in self._mesh_pickup_mails(base):
            if self._mesh_read_pos.pop(msg.id, 0):
                self.store.mark_sent(msg.id)
                deleted += 1
                self.mail_status(f"Mail #{msg.id} to {msg.to_call}: deleted by "
                                 f"{sess['call']} (del).", "info")
        left = len(self._mesh_pickup_mails(base))
        # Block endete genau am Mail-Ende: nichts Angefangenes zu loeschen
        text = "Mail deleted." if deleted else "That mail is already done."
        text += (f" {left} more waiting: m? = read, del all = delete all mail"
                 if left else " No mail left.")
        self._mesh_reply(sess["call"], text)

    def _mesh_delete_all(self, call: str, base: str) -> None:
        """``del all``: alle wartenden Mails an dieses Rufzeichen loeschen."""
        self._mesh_paging.pop(base, None)
        mails = self._mesh_pickup_mails(base)
        for msg in mails:
            self._mesh_read_pos.pop(msg.id, None)
            self.store.mark_sent(msg.id)
            self.mail_status(f"Mail #{msg.id} to {msg.to_call}: deleted by "
                             f"{call} (del all).", "info")
        self._notice_note_read(base)
        self._mesh_reply(call, f"{len(mails)} mail(s) deleted. No mail left.")

    # -- Steuertexte im Mesh ------------------------------------------------
    def _mesh_control(self, call: str, msg) -> bool:
        """Steuertexte im Mesh, vor jedem Kanal/Fenster.  True = erledigt.

        Mailserver: w/del beim Blaettern, Einlieferung gm:, Abholung durch
        gnos (m?g) mit w/msg saved.  Entfernte Station: alles, was der
        Mailforwarder ueber seinen Knoten schickt (w, msg saved, gm:-Mails,
        Abholhinweise, sonstige Meldungen)."""
        from . import meshcom as meshmod
        text = (msg.text or "").strip()
        base = call.split("-")[0]
        # -- entfernte Station: Nachrichten des Mailforwarders
        inner = self._fwd_inner(call, text)
        if inner is not None:
            self._fwd_from_server(call, msg, inner)
            return True
        # Abholhinweis einer fremden gnos-Station: nur anzeigen, nie
        # automatisch abholen oder beantworten (seit 0.22.17).
        notice = (self._fetch_notice(call, text)
                  if not getattr(msg, "opened", False) else None)
        if notice is not None:
            self._fetch_note(call, notice[0], notice[1])
            return True
        # -- Mailserver: Abholung durch gnos (m?g) und deren Antworten
        if meshmod.is_gnos_pickup_command(text) and getattr(msg, "opened", False):
            self._gm_pickup(call)
            return True
        if text.lower().startswith("gm-error"):
            # Fehlermeldung der Gegenseite: nur anzeigen, nie beantworten
            # (sonst Endlosschleife, Review 0.19.10).
            self.mail_status(f"MeshCom: peer {call} reports: {text}", "warn")
            return True
        if call in self._gm_out:
            low = text.lower()
            if low == "w":
                self._gm_out_block(call)
                return True
            m = self._FWD_SAVED_RE.match(text)
            if m:
                self._gm_out_saved(call, m.group(1).lower())
                return True
        cmd = meshmod.page_command(text)
        if cmd == "delall" and (base in self._mesh_paging or self._mesh_pickup_mails(base)):
            self._mesh_delete_all(call, base)
            return True
        if cmd and base in self._mesh_paging:
            if cmd == "w":
                self._notice_note_read(base)
                self._mesh_page_next(base)
            else:
                self._mesh_page_delete(base)
            return True
        if text.lower().startswith("gm:") or self._fwd_rx_owns(call, msg):
            self._fwd_rx_line(call, msg, text)
            return True
        return False

    def _fwd_rx_owns(self, call: str, msg) -> bool:
        """Gehoert die Zeile zur laufenden Einlieferung von ``call``?  Zeilen
        einer Uebertragung folgen dem Kopf in der Mesh-Nummer (live 22.11.
        20:13: ein Mail-Auftrag aus der App, Nr. +22, wurde als fehlende
        Textzeile einer abgebrochenen Einlieferung verschluckt)."""
        sess = self._fwd_rx.get(call)
        if sess is None:
            return False
        num, first = str(msg.msgnum or ""), str(sess.get("first") or "")
        if num.isdigit() and first.isdigit():
            return 0 < (int(num) - int(first)) % 1000 <= sess["n"] + 5
        return True

    # -- Abholpartner: fetch <call> (seit 0.22.17) --------------------------
    def _fetch_active(self, call: str) -> Optional[dict]:
        """Aktiver Abholpartner zu einem Mesh-Knoten, sonst None."""
        peer = self._fetch_peers.get(call.upper())
        return peer if peer and peer.get("active") else None

    def _fetch_notice(self, call: str, text: str) -> Optional[tuple[str, str]]:
        """Abholhinweis einer fremden gnos-Station erkennen.

        Form: ``<praefix>: <SENDER> mail for <CALL>: ... read: m?`` (oder
        ``<n> mails for ...``).  Liefert ``(praefix, rest)`` oder None.
        Der eingetragene Mailforwarder-Knoten bleibt unveraendert (dort
        holt gnos den Hinweis mit Praefix wie bisher automatisch ab)."""
        from . import meshcom as meshmod
        node = self._forwarder_node()
        if node and call.upper() == node:
            return None
        text = (text or "").strip()
        prefix, sep, rest = text.partition(":")
        prefix = prefix.strip().upper()
        rest = rest.strip()
        if not sep or not meshmod.valid_call(prefix):
            return None
        m = self._NOTICE_RE.search(rest)
        if not (m and self._NOTICE_TAIL_RE.search(rest)):
            return None
        if m.group(1).upper().split("-")[0] not in self._own_bases():
            return None
        return prefix, rest

    def _fetch_note(self, node: str, prefix: str, rest: str) -> None:
        """Hinweis merken und (hoechstens einmal je 60 s) im Mail-Fenster
        anzeigen.  Kein automatisches Abholen, keine Antwort."""
        now = time.time()
        node = node.upper()
        prefix = prefix.upper()
        peer = self._fetch_peers.get(node)
        if peer is None:
            peer = {"prefix": prefix, "t": now, "active": False, "notice": 0.0}
            self._fetch_peers[node] = peer
        old = (peer.get("prefix") or "").upper()
        if old and old != prefix and self._fetch_prefix.get(old) == node:
            del self._fetch_prefix[old]
        peer["prefix"] = prefix
        peer["t"] = now
        peer["notice"] = now
        self._fetch_prefix[prefix] = node
        if now - float(peer.get("shown", 0.0)) < 60:
            return
        peer["shown"] = now
        self.new_mail_status(f"Mail waiting at {prefix} (via MeshCom): {rest} - "
                             f"fetch it with 'fetch {prefix}'.", "ok")
        self.notify(f"Mail waiting at {prefix}")

    def _fetch_prune(self, now: float) -> None:
        """Abholpartner ohne Hinweis und ohne Aktivitaet nach 24 h verfallen
        lassen (die Zuordnung Praefix -> Knoten mit)."""
        for node, peer in list(self._fetch_peers.items()):
            if peer.get("active"):
                continue
            last = max(float(peer.get("t", 0.0)), float(peer.get("notice", 0.0)))
            if now - last <= 86400:
                continue
            del self._fetch_peers[node]
            prefix = (peer.get("prefix") or "").upper()
            if prefix and self._fetch_prefix.get(prefix) == node:
                del self._fetch_prefix[prefix]
            self._fetch_at.pop(node, None)
            self._fetch_restarts.pop(node, None)

    def _fetch_label(self, call: str) -> str:
        """Rufzeichen fuer Meldungen: Abholpartner-Praefix statt Forwarder."""
        peer = self._fetch_peers.get(call.upper())
        if peer:
            return (peer.get("prefix") or call).upper()
        return self._forwarder()

    def _fwd_inner(self, call: str, text: str) -> Optional[str]:
        """Text einer Nachricht des Mailforwarders (ueber ``mailforwarder_node``,
        mit ``<mailforwarder>:`` davor) ohne dieses Praefix, sonst None.

        Fuer einen aktiven Abholpartner (``fetch <call>``) gilt dasselbe mit
        dessen Praefix-Call, damit ``gm:``/``w``/``msg saved``/``no mail``
        ueber den bestehenden Weg laufen (seit 0.22.17)."""
        fwd = self._forwarder()
        node = self._forwarder_node()
        text = (text or "").strip()
        if fwd and node and call.upper() == node:
            head = fwd.lower() + ":"
            if text.lower().startswith(head):
                return text[len(head):].strip()
        peer = self._fetch_active(call)
        if peer:
            head = (peer.get("prefix") or "").lower() + ":"
            if head != ":" and text.lower().startswith(head):
                peer["t"] = time.time()
                return text[len(head):].strip()
        return None

    # Antwort auf m?g und Abholhinweis: englisch seit 0.21.0, die deutschen
    # Texte aelterer Mailserver werden weiter erkannt.
    _NO_MAIL_RE = re.compile(r"^(?:keine Mail fuer|no mail for)\s+([A-Z0-9]{1,6})\b",
                             re.IGNORECASE)
    _NOTICE_RE = re.compile(r"Mails?\s+(?:fuer|for)\s+([A-Z0-9]{1,6}(?:-\d{1,2})?)",
                            re.IGNORECASE)
    _NOTICE_TAIL_RE = re.compile(r"(?:abholen|read):\s*m\?", re.IGNORECASE)

    def _fwd_from_server(self, call: str, msg, inner: str) -> None:
        """Entfernte Station: Nachricht des Mailforwarders auswerten."""
        low = inner.lower()
        peer = self._fetch_active(call)
        if low == "w":
            self._fwd_tx_reply(("w", ""))
            return
        m = self._FWD_SAVED_RE.match(inner)
        if m:
            self._fwd_tx_reply(("saved", m.group(1).lower()))
            return
        if low.startswith("gm-error"):
            self.mail_status(f"Mail server {self._fetch_label(call)}: {inner}", "warn")
            return
        if low.startswith("gm:") or self._fwd_rx_owns(call, msg):
            self._fwd_rx_line(call, msg, inner)
            return
        m = self._NO_MAIL_RE.match(inner)
        if m and m.group(1).upper() in self._own_bases():
            if peer is not None:
                # Abholpartner: Antwort auf fetch; Partner wieder inaktiv.
                peer["active"] = False
                self._fetch_restarts.pop(call.upper(), None)
                self.mail_status(f"{self._fetch_label(call)}: no mail for "
                                 f"{m.group(1).upper()}", "info")
                return
            # Antwort auf m?g: ein spaeterer Abholhinweis darf sofort wieder
            # abholen (sonst greift die 5-min-Sperre von _gm_request_pickup).
            self._gm_pickup_at = 0.0
            if time.time() < self._gm_quiet_until:
                self.log.info("MeshCom: mail server %s: no mail", self._forwarder())
            else:
                self.mail_status(f"Mail server {self._forwarder()}: {inner}", "info")
            return
        m = self._NOTICE_RE.search(inner)
        if m and self._NOTICE_TAIL_RE.search(inner):
            target = m.group(1).upper()
            if target.split("-")[0] in self._own_bases():
                if peer is not None:
                    # Beim Abholpartner bleibt es beim Anzeigen; automatisch
                    # abholen darf nur der eingetragene Mailforwarder.
                    self._fetch_note(call, peer.get("prefix") or call.upper(), inner)
                    return
                self.mail_status(f"Mail server {self._forwarder()}: mail for {target} - fetching it "
                            f"via MeshCom.", "info")
                self._gm_request_pickup(call)
                return
        # Unbekannte Zeile: kann eine vorausgeeilte Textzeile einer gm:-
        # Uebertragung sein (Mesh ueberholt).  Kurz aufheben; ohne passenden
        # Kopf nach 60 s als Meldung anzeigen (_fwd_rx_expire).
        box = self._fwd_early.setdefault(call, [])
        box.append((str(msg.msgnum or ""), inner, time.time()))
        del box[:-20]

    def _radio_pickup(self, target: str, label: str, mesh_fallback=None) -> bool:
        """Abholung zuerst per Funk: eigene Bake auf dem Kandidaten-Port.

        Die Gegenstelle hoert uns dadurch und stellt per Funk zu (bestehender
        Weg ``on_station_heard``).  ``mesh_fallback`` laeuft erst nach
        ``[smtp] fallback_timeout``, wenn bis dahin keine Mail ankam."""
        ports = self._radio_candidates(target)
        if not ports:
            return False
        port = ports[0]
        with self.port_context(port):
            self.cmd_beacon("")
        where = f" on {port.name}" if len(self._usable_ports()) > 1 else ""
        self.mail_status(f"Asking {label} for mail{where} (beacon) ...", "info")
        if mesh_fallback is not None and self.meshcom:
            delay = self.cfg.getint("smtp", "fallback_timeout", 90)
            if delay > 0:
                timer = threading.Timer(delay, self._pickup_fallback,
                                        args=(mesh_fallback, time.time()))
                timer.daemon = True
                timer.start()
        return True

    def _pickup_fallback(self, mesh_call, started: float) -> None:
        """Nach ``fallback_timeout`` ohne Funk-Zustellung doch ``m?g``."""
        if not self.running or not self.meshcom:
            return
        try:
            if any(msg.created >= started for msg in self.store.list_inbox()):
                return
        except Exception:
            pass
        if self._fwd_rx:
            return
        try:
            mesh_call()
        except Exception:
            if self.log:
                self.log.exception("mesh pickup fallback")

    def _mesh_check_now(self) -> None:
        """Bisheriger ``check``-Weg: Mailserver per ``m?g`` fragen."""
        fwd = self._forwarder()
        node = self._forwarder_node()
        if not self.meshcom or not fwd or not node:
            self.mail_status("check: no BBS via MeshCom configured "
                             "(smtp.mailforwarder / mailforwarder_node).", "warn")
            return
        if self._fwd_tx is not None or node in self._fwd_rx:
            self.mail_status("check: a mail transfer with the BBS is running, "
                             "please wait.", "warn")
            return
        now = time.time()
        wait = int(60 - (now - getattr(self, "_gm_manual_at", 0.0)))
        if wait > 0:
            self.mail_status(f"check: just asked, try again in {wait} s.", "warn")
            return
        self._gm_manual_at = now
        self._gm_pickup_at = 0.0
        self._gm_poll_at = now
        self._gm_quiet_until = 0.0          # Antwort "no mail" anzeigen
        self.log.info("MeshCom: asking mail server %s for mail (m?g, manual)", fwd)
        self._gm_request_pickup(node)
        self.mail_status(f"Asking {fwd} for mail ...", "info")

    def cmd_check(self) -> None:
        """``check``: zuerst per Funk (Bake), sonst per ``m?g`` nach Post
        fragen (sonst beim Start und alle ``pickup_poll_interval`` s)."""
        fwd = self._forwarder()
        node = self._forwarder_node()
        hf_fwd = self._forwarder_hf()
        port = self._mail_query_port(hf_fwd) if (fwd and hf_fwd) else None
        if port is not None:
            def mesh() -> None:
                if self.meshcom and node:
                    self._mesh_check_now()
                else:
                    self.mail_status(f"check: no answer from {hf_fwd} on radio and no "
                                     f"MeshCom configured.", "warn")

            if self._start_radio_query(hf_fwd, port, mesh, True):
                self.mail_status(f"check: asking {hf_fwd} on radio ({port.name}) ...", "info")
            else:
                self.mail_status("check: a query is already running.", "info")
            return
        if fwd and hf_fwd:
            # Funk zuerst: ist der Mailserver auf einem Port erreichbar, weckt
            # die Bake ihn; m?g nur als Rueckfall nach fallback_timeout.
            if self._radio_pickup(hf_fwd, fwd,
                                  lambda: self._mesh_check_now()):
                return
        if not self.meshcom or not fwd or not node:
            self.mail_status("check: no BBS via radio or MeshCom configured "
                             "(smtp.mailforwarder / mailforwarder_node).", "warn")
            return
        self._mesh_check_now()

    def cmd_fetch(self, args: list[str]) -> None:
        """``fetch <call>`` im Port-Kontext der Wegwahl."""
        call = args[0].strip().upper() if args else ""
        with self.port_context(self.route_port(call)):
            self._cmd_fetch(args)

    def _cmd_fetch(self, args: list[str], mesh_only: bool = False) -> None:
        """``fetch <call>``: Mail bei einer beliebigen gnos-Station abholen
        (nur auf Befehl, seit 0.22.17).  Zuerst per Funk (Bake), ``m?g`` per
        MeshCom nur ohne Funkweg oder als Rueckfall."""
        from . import meshcom as meshmod
        fwd = self._forwarder()
        fwdnode = self._forwarder_node()
        if not args:
            known = [n for n, p in self._fetch_peers.items() if p.get("notice")]
            if len(known) != 1:
                self.mail_status("fetch: give the callsign, e.g. 'fetch DF4QB-1'.", "warn")
                return
            # Der Hinweis nennt den Praefix-Call (z. B. db0sep-2), der Knoten
            # ist nur der Absender (z. B. DB0SEP-12).  Abgeholt wird ueber den
            # Praefix, gesendet an den Knoten.
            call = (self._fetch_peers[known[0]].get("prefix") or known[0]).upper()
        else:
            call = args[0].strip().upper()
        if not meshmod.valid_call(call):
            self.mail_status(f"fetch: invalid callsign {call or '-'}.", "warn")
            return
        if meshmod.norm_call(call) in self._own_calls():
            self.mail_status(f"fetch: {call} is this station.", "warn")
            return
        if fwd and (call == fwd or (fwdnode and call == fwdnode)):
            # Eingetragener Mailforwarder: Funk zuerst, dann Mesh (check).
            if mesh_only:
                self._mesh_check_now()
            else:
                self.cmd_check()
            return
        if not mesh_only:
            fallback = lambda: self._cmd_fetch(list(args), mesh_only=True)
            if self._radio_pickup(call, call, fallback):
                return
        if not self.meshcom:
            self.mail_status("fetch: no MeshCom, mail pickup is not possible.", "warn")
            return
        node = self._fetch_prefix.get(call, call).upper()
        if node in self._fwd_rx:
            self.mail_status(f"fetch: a mail transfer with {call} is running, "
                             f"please wait.", "warn")
            return
        now = time.time()
        wait = int(60 - (now - self._fetch_at.get(node, 0.0)))
        if wait > 0:
            self.mail_status(f"fetch: just asked {call}, try again in {wait} s.", "warn")
            return
        self._fetch_at[node] = now
        peer = self._fetch_peers.get(node)
        if peer is None:
            peer = {"prefix": call, "t": now, "active": False, "notice": 0.0}
            self._fetch_peers[node] = peer
        old = (peer.get("prefix") or "").upper()
        if old and old != call and self._fetch_prefix.get(old) == node:
            del self._fetch_prefix[old]
        peer["prefix"] = call
        peer["t"] = now
        peer["active"] = True
        self._fetch_prefix[call] = node
        self._fetch_restarts.pop(node, None)
        self.log.info("MeshCom: fetching mail at %s (node %s, m?g, manual)",
                      call, node)
        self._fwd_ctrl(node, meshmod.GNOS_PICKUP_COMMAND)
        self.mail_status(f"Asking {call} for mail ...", "info")

    MC_POLL_EVERY = 86400.0               # automatisches m?g ueber MeshCom hoechstens taeglich

    def _gm_request_pickup(self, node: str) -> None:
        now = time.time()
        if node in self._fwd_rx or now - self._gm_pickup_at < 300:
            return
        self._gm_pickup_at = now
        from . import meshcom as meshmod
        self._fwd_ctrl(node, meshmod.GNOS_PICKUP_COMMAND)

    # "msg saved" geht bei fehlender Knotenquittung noch bis zu 2x raus.
    SAVED_REPEATS = 2
    SAVED_DELAY = 60.0

    def _repeat_saved(self, item, tag: dict) -> None:
        if not self.running or getattr(item, "state", "") == "acked":
            return                       # beendet oder spaet noch quittiert
        call, text = tag["saved"]
        self.log.info("MeshCom: no ack for '%s' from %s - repeating", text, call)
        self._fwd_ctrl(call, text, tag["tries"] + 1)

    def _fwd_ctrl(self, call: str, text: str, tries: int = 0) -> None:
        """Steuertext an die Gegenseite einer gm:-Uebertragung.  Entfernte
        Station -> Mailserver/Abholpartner: mit Kennung ``hf:<call>`` an
        dessen Knoten (sonst nimmt gnos dort die DM nicht an).  Mailserver ->
        Station: normale Antwort mit ``<eigenes call>:`` davor."""
        from . import meshcom as meshmod
        if blocklist.is_blocked(self.cfg, call) or not self.meshcom:
            return
        fwd = self._forwarder()
        node = self._forwarder_node()
        peer = self._fetch_active(call)
        tag = ""
        if fwd and node and call.upper() == node:
            tag = fwd
        elif peer is not None:
            tag = (peer.get("prefix") or "").upper()
        # Die Quittung der Einlieferung verfolgen (live 27.11.: sie kam erst
        # nach Minuten oder gar nicht, die Mail blieb beim Absender liegen).
        saved = ({"saved": (call, text), "tries": tries}
                 if text.startswith("msg saved") else None)
        extra = {"tag": saved} if saved else {"track": False}
        if tag:
            try:
                lines = meshmod.build_lines(f"hf:{tag.lower()} {text}",
                                            own_call=self.cfg.local_call, reply_prefix=False,
                                            test_prefix="", max_bytes=meshmod.MAX_MSG_BYTES)
            except ValueError:
                return
            self.meshcom.send_lines(call, lines, **extra)
        else:
            # Fest "<call>: " ohne test_prefix, unabhaengig von reply_prefix:
            # die Station erkennt den Mailserver genau daran (_fwd_inner).
            try:
                lines = meshmod.build_lines(text, own_call=self.cfg.mesh_call,
                                            reply_prefix=True, test_prefix="",
                                            max_bytes=meshmod.MAX_MSG_BYTES)
            except ValueError:
                return
            self.meshcom.send_lines(call, lines, **extra)

    # -- Mailserver: Abholung durch eine gnos-Station (m?g) --------------------
    def _gm_pickup(self, call: str) -> None:
        if blocklist.is_blocked(self.cfg, call):
            self._mesh_reply(call, blocklist.BLOCK_NOTICE)
            return
        base = call.split("-")[0].upper()
        now = time.time()
        interval = self.cfg.getint("meshcom", "resend_min_interval", 900)
        out = self._gm_out.get(call)
        if out is not None:
            # Erneutes m?g waehrend der Uebertragung: die Station hat nach
            # Stille neu gefragt (Zeilen oder "w" verloren) -> von vorn.
            msg = self.store.get(out["mail"])
            if (msg is not None and msg.state in ("queued", "deferred")
                    and not blocklist.is_blocked(self.cfg, msg.from_call)):
                self._mesh_nomail.pop(base, None)
                self._mesh_nomail_logged.discard(base)
                if self._gm_recent_start(base, msg.id, now, interval):
                    self._gm_ignore_resend(call, base, msg.id, now)
                    return
                self._gm_out_start(call, msg)
                return
            del self._gm_out[call]
        busy = set(self._mesh_read_pos) if base in self._mesh_paging else set()
        mails = [m for m in self.store.pending_for(base, now=time.time() + 10 ** 9)
                 if m.id not in busy and m.id not in self._gm_busy()
                 and not blocklist.is_blocked(self.cfg, m.from_call)]
        mails = self._drop_invalid_recipients(mails)
        if not mails:
            self._mesh_pickup_nomail(call, base, now,
                                     reply=lambda t: self._fwd_ctrl(call, t),
                                     text=f"no mail for {base}")
            return
        self._mesh_nomail.pop(base, None)
        self._mesh_nomail_logged.discard(base)
        if self._gm_recent_start(base, mails[0].id, now, interval):
            self._gm_ignore_resend(call, base, mails[0].id, now)
            return
        self.mail_status(f"MeshCom: gnos station {call} picks up {len(mails)} mail(s).", "ok")
        self._gm_out_start(call, mails[0])

    def _gm_recent_start(self, base: str, mail_id: int, now: float,
                         interval: int) -> bool:
        """Dieselbe Mail an dasselbe Basisrufzeichen wurde vor weniger als
        ``interval`` s schon einmal uebertragen."""
        start = self._gm_last_start.get((base, mail_id))
        return bool(start and now - start < interval)

    def _gm_ignore_resend(self, call: str, base: str, mail_id: int,
                          now: float) -> None:
        """Erneutes m?g fuer dieselbe Mail innerhalb der Frist: still
        ignorieren, einmalig je Mail/Station melden."""
        key = (base, mail_id)
        if key in self._gm_ignored_note:
            return
        self._gm_ignored_note.add(key)
        start = self._gm_last_start.get(key, now)
        self.log.info("m?g from %s ignored: mail #%d was sent %d s ago",
                      call, mail_id, int(now - start))
        self.mail_status(f"m?g from {call} ignored: mail #{mail_id} was sent "
                         f"{int(now - start)} s ago", "info")

    def _gm_out_start(self, call: str, msg: Message) -> None:
        if blocklist.is_blocked(self.cfg, call) or blocklist.is_blocked(self.cfg, msg.from_call):
            return
        if self._reject_invalid_recipient(msg):
            return
        limit = self._mesh_pickup_limit()
        mid, lines = self._gm_build(msg, tag="", reply_prefix=True,
                                    max_lines=limit)
        if not lines:
            return
        if limit and any("[shortened:" in c for c in lines[1:]):
            _mid, full = self._gm_build(msg, tag="", reply_prefix=True)
            self.mail_status(f"Mail #{msg.id} to {msg.to_call} via MeshCom to {call}: "
                             f"only the first {limit - 1} of {len(full) - 1} lines "
                             f"sent (too long for MeshCom).", "warn")
        self._gm_last_start[(call.split("-")[0].upper(), msg.id)] = time.time()
        self._gm_ignored_note.discard((call.split("-")[0].upper(), msg.id))
        self._gm_out[call] = {"mail": msg.id, "id": mid, "lines": lines, "pos": 0,
                              "t": time.time(),
                              "cut": bool(limit and any("[shortened:" in c for c in lines[1:]))}
        # Waehrend der Abholung nicht faellig: kein paralleler HF-Versuch und
        # kein neuer Abholhinweis (wie _fwd_tx_start).
        timeout = self.cfg.getint("meshcom", "forward_timeout", 900)
        self.store.mark_failed(msg.id, f"pickup via MeshCom by {call} running",
                               retry_after=timeout + 60)
        self._gm_out_block(call)

    def _gm_busy(self) -> set:
        """Mails, die gerade per m?g an eine gnos-Station gehen."""
        return {o["mail"] for o in self._gm_out.values()}

    def _gm_out_block(self, call: str) -> None:
        out = self._gm_out.get(call)
        if not out or not self.meshcom:
            return
        size = max(1, self.cfg.getint("meshcom", "page_lines", 3))
        block = out["lines"][out["pos"]:out["pos"] + size]
        if block:
            self.meshcom.send_lines(call, block, track=False)
            out["pos"] += len(block)
        out["t"] = time.time()
        # Gekuerzte Mail (MeshCom-Maximum): nach der letzten Zeile gilt sie als
        # zugestellt, ohne "msg saved" abzuwarten - sonst fragt die Station bei
        # schlechter Verbindung immer wieder neu (Betreiber 19.12.2026).
        if out.get("cut") and out["pos"] >= len(out["lines"]):
            if self.store.mark_sent(out["mail"]):
                self.mail_status(f"Mail #{out['mail']} to {call}: sent via MeshCom, shortened "
                                 f"to the MeshCom maximum; counts as delivered.", "ok")
            self._gm_out.pop(call, None)

    def _gm_out_saved(self, call: str, mid: str) -> None:
        out = self._gm_out.get(call)
        if not out or out["id"] != mid:
            return
        if self.store.mark_sent(out["mail"]):
            self.mail_status(f"Mail #{out['mail']} from gnos station {call} picked up (msg saved) "
                             f"\u2713", "ok")
        del self._gm_out[call]
        base = call.split("-")[0].upper()
        busy = self._gm_busy()
        more = [m for m in self.store.pending_for(base, now=time.time() + 10 ** 9)
                if m.id not in busy]
        if more:
            self._gm_out_start(call, more[0])

    def _gm_out_expire(self) -> None:
        limit = time.time() - self.cfg.getint("meshcom", "forward_timeout", 900)
        for call in [c for c, o in list(self._gm_out.items()) if o["t"] < limit]:
            out = self._gm_out.pop(call, None)
            if out is None:
                continue
            self.mail_status(f"Mail #{out['mail']}: pickup by {call} aborted without "
                        f"confirmation; the mail keeps waiting.", "warn")
        # Merker fuer resend_min_interval nicht unbegrenzt wachsen lassen.
        keep = time.time() - 3600
        for key in [k for k, t in list(self._gm_last_start.items()) if t < keep]:
            self._gm_last_start.pop(key, None)
            self._gm_ignored_note.discard(key)

    def _gm_build(self, msg: Message, tag: str, reply_prefix: bool,
                  max_lines: int = 0):
        """Kopf + Textzeilen einer gm:-Uebertragung.  ``tag``: z. B.
        ``hf:dl4qb-2 `` vor dem Kopf (Einlieferung an den Mailserver).
        ``max_lines``: hoechstens so viele Textzeilen (0 = unbegrenzt); bei
        Kuerzung folgt als letzte Zeile ein Hinweis statt weiterer
        Textzeilen.  Die Zahl im Kopf ist die tatsaechliche Zahl der
        uebertragenen Textzeilen (inklusive Hinweis)."""
        if self._reject_invalid_recipient(msg):
            return "", []
        import hashlib
        from . import meshcom as meshmod
        budget = max(40, min(meshmod.MAX_MSG_BYTES,
                             self.cfg.getint("meshcom", "max_bytes", meshmod.DEFAULT_LINE_BYTES)))
        body = " / ".join(line.strip() for line in msg.body.splitlines()) or "-"
        try:
            # ein Byte Reserve fuer den Maskierungspunkt
            chunks = meshmod.build_lines(body, own_call=self.cfg.mesh_call,
                                         reply_prefix=reply_prefix, test_prefix="",
                                         max_bytes=budget - 1)
        except ValueError:
            chunks = []
        pre = (self.cfg.mesh_call.lower() + ": ") if reply_prefix else ""
        chunks = [(pre + "." + c[len(pre):]) if self._gm_needs_escape(c[len(pre):]) else c
                  for c in chunks]
        if max_lines > 0 and len(chunks) > max_lines:
            chunks = chunks[:max_lines - 1]
            hint = self._mesh_short_hint_text(max_lines,
                                              budget - len(pre.encode("utf-8")))
            if hint:
                chunks.append(pre + hint)
        mid = hashlib.sha1(msg.msgid.encode()).hexdigest()[:6]
        head = (f"{tag}{pre}gm:{mid}:{self.cfg.mesh_call.upper()}:"
                f"{msg.from_call.upper()}:{msg.to_call.upper()}:{len(chunks)}:")
        subject = meshmod.sanitize(msg.subject) or "-"
        while len((head + subject).encode("utf-8")) > budget and len(subject) > 1:
            subject = subject[:-1]
        return mid, [head + subject] + chunks

    _CALLISH_RE = re.compile(r"^(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])"
                             r"[A-Za-z0-9]{3,7}(?:-\d{1,2})?(?:\s|$)")

    def _gm_needs_escape(self, chunk: str) -> bool:
        """Textzeile, die die Gegenseite als Steuertext lesen koennte (oder
        mit "." beginnt): beim Senden ein "." davor, beim Empfang entfernt
        (_gm_unescape).  Live-Review 0.19.10: Mailtext "w" legte die
        Abholung lahm.  Seit 0.21.0 auch Zeilen, die mit einem
        rufzeichenartigen Wort beginnen (z. B. "db0sep l"): ein Mailserver mit
        ``legacy_bbs`` wuerde eine vorausgeeilte Zeile sonst als alten
        BBS-Befehl beantworten."""
        from . import meshcom as meshmod
        text = chunk.strip()
        low = text.lower()
        return bool(text.startswith(".")
                    or self._CALLISH_RE.match(text)
                    or meshmod.legacy_command(text, ["dbosep", *self._legacy_words()])
                    or low.startswith(("gm:", "gm-error", "hf:", "m:"))
                    or meshmod.page_command(text)
                    or meshmod.is_pickup_command(text)
                    or meshmod.is_gnos_pickup_command(text)
                    or self._FWD_SAVED_RE.match(text)
                    or self._NO_MAIL_RE.match(text))

    @staticmethod
    def _gm_unescape(text: str) -> str:
        return text[1:] if text.startswith(".") else text

    # -- Einlieferung per Mesh beim Mailserver (gm:) ------------------------
    # Kopf:  gm:<id>:<gnos-call>:<von>:<an>:<zeilen>:<betreff>
    # danach <zeilen> Textzeilen; nach je page_lines empfangenen Zeilen
    # antwortet der Mailserver "w", nach der letzten "msg saved <id>".
    _FWD_SAVED_RE = re.compile(r"^msg saved ([0-9a-f]{6,8})\b", re.IGNORECASE)

    # Vor dem Kopf angekommene Zeilen so lange aufheben (live bis 51 s
    # Vorsprung gesehen; Review 0.19.10: 60 s waren zu knapp).
    _EARLY_HOLD = 180

    def _fwd_rx_line(self, call: str, msg, text: Optional[str] = None) -> None:
        from . import meshcom as meshmod
        text = ((msg.text if text is None else text) or "").strip()
        now = time.time()
        page = max(1, self.cfg.getint("meshcom", "page_lines", 3))
        if text.lower().startswith("gm:"):
            parts = text[3:].split(":", 5)
            try:
                mid, gnos, frm, to, n, subject = parts
                n = int(n)
                if not (re.fullmatch(r"[0-9a-fA-F]{6,8}", mid) and n >= 0):
                    raise ValueError
                # Absender beliebig (auch MeshCom-SSID > 15 oder SMTP),
                # Empfaenger ein Rufzeichen (wie in der Mesh-Welt).
                if not frm.strip() or len(frm.strip()) > 40 or " " in frm.strip():
                    raise ValueError
                if not meshmod.valid_call(to.strip()):
                    raise ValueError
            except (ValueError, TypeError):
                # Nur lokal melden (Mail-Fenster, Monitor, Log); keine
                # gm-error-Antwort per MeshCom mehr (Review auftrag2).
                raw_mid = parts[0].strip().lower() if parts else ""
                if not re.fullmatch(r"[0-9a-fA-F]{6,8}", raw_mid):
                    raw_mid = ""
                self.log.warning("MeshCom: invalid gm: header from %s (id %s) dropped",
                                 call, raw_mid or "-")
                self._log_monitor(
                    "SYS", None,
                    error=f"MeshCom: invalid gm: header from {call} "
                          f"(id {raw_mid or '-'}) dropped")
                self.mail_status(f"MeshCom: invalid header in gm: from {call} dropped.",
                                 "warn")
                return
            limit = self._mesh_pickup_limit()
            if limit and n > limit:
                self.log.warning("MeshCom: gm transfer %s from %s dropped - %d lines "
                                 "(max %d)", mid.lower(), call, n, limit)
                self._log_monitor(
                    "SYS", None,
                    error=f"MeshCom: gm transfer {mid.lower()} from {call} dropped "
                          f"({n} lines, max {limit})")
                self._fwd_ctrl(call, f"gm-error mail too long (max {limit} lines)")
                return
            # Abholpartner (fetch): keine Weiterleitung fremder Post.  Nur
            # Mails an eigene Rufzeichen annehmen; der eingetragene
            # Mailforwarder-Knoten bleibt unveraendert.
            fwd_node = self._forwarder_node()
            peer = self._fetch_active(call)
            if (peer is not None and call.upper() != fwd_node
                    and to.strip().upper().split("-")[0] not in self._own_bases()):
                # Keine Sitzung anlegen und keine Reste der abgelehnten
                # Uebertragung aufheben (sonst koennten sie in eine spaetere
                # Einlieferung geraten).
                self._fwd_rx.pop(call, None)
                self._fwd_early.pop(call, None)
                label = (peer.get("prefix") or call).upper()
                self.log.warning("MeshCom: gm transfer %s from %s to %s refused "
                                 "(not for this station)", mid.lower(), call,
                                 to.strip().upper())
                self._log_monitor(
                    "SYS", None,
                    error=f"MeshCom: gm transfer {mid.lower()} from {call} "
                          f"refused (not for this station, pickup at {label})")
                self.mail_status(
                    f"Pickup at {label}: mail for "
                    f"{to.strip().upper()} refused (not for this station).", "warn")
                return
            self._fwd_rx[call] = {
                "id": mid.lower(), "gnos": gnos.strip().upper(), "from": frm.strip().upper(),
                "to": to.strip().upper(), "n": n, "subject": subject.strip(),
                "first": msg.msgnum, "body": {}, "count": 1, "seq": 0, "t": now}
            self.mail_status(f"MeshCom: submission from {gnos.strip().upper()} (via {call}) to "
                        f"{to.strip().upper()}, {n} line(s) ...", "info")
            sess = self._fwd_rx[call]
            # Vorausgeeilte Zeilen (vor dem Kopf angekommen) uebernehmen.
            for num, early_text, t in self._fwd_early.pop(call, []):
                if now - t > self._EARLY_HOLD:
                    continue
                if num.isdigit() and str(msg.msgnum).isdigit():
                    key = (int(num) - int(msg.msgnum)) % 1000
                    if not 0 < key <= n + 5:
                        continue
                else:
                    sess["seq"] += 1
                    key = 1000 + sess["seq"]
                sess["body"][key] = self._gm_unescape(early_text)
                sess["count"] += 1
        else:
            sess = self._fwd_rx.get(call)
            if sess is None:
                # Zeile vor dem Kopf (Mesh ueberholt): kurz aufheben.
                box = self._fwd_early.setdefault(call, [])
                box.append((str(msg.msgnum or ""), text, now))
                del box[:-20]
                return
            sess["seq"] += 1
            num, first = msg.msgnum, sess["first"]
            key = ((int(num) - int(first)) % 1000 if num.isdigit() and first.isdigit()
                   else 1000 + sess["seq"])
            sess["body"][key] = self._gm_unescape(text)
            sess["count"] += 1
            sess["t"] = now
        # Kopf + verschiedene Textzeilen: eine doppelt angekommene Zeile
        # darf die Mail nicht zu frueh abschliessen.
        sess["count"] = len(sess["body"]) + 1
        if sess["count"] >= sess["n"] + 1:
            self._fwd_rx_finish(call, sess)
        elif sess["count"] % page == 0:
            self._fwd_ctrl(call, "w")

    def _fwd_rx_finish(self, call: str, sess: dict) -> None:
        self._fwd_rx.pop(call, None)
        self._gm_restarts = 0
        self._fetch_restarts.pop(call.upper(), None)
        body = " ".join(sess["body"][k] for k in sorted(sess["body"]))
        body = body.replace(" / ", "\n").replace("``", '"')
        msgid = f"gm{sess['id']}@{sess['gnos'].lower() or call.lower()}"
        existing = self.store.find_by_msgid(msgid)
        local = sess["to"].split("-")[0] in self._own_bases()
        # Gateway-Betreff ueber MeshCom: Absender muss zum einliefernden
        # gnos-Absender passen (B2).
        peer_gm = (sess.get("gnos") or "").strip().upper()
        if (peer_gm and getattr(self, "mailgw", None) is not None
                and gateway_subject(sess["subject"]) and not gateway_sender_ok(sess["from"], peer_gm)):
            self.log.warning("mailgw: [GATEWAY] mail from %s delivered by %s refused "
                             "(sender mismatch)", sess["from"], peer_gm)
            self._log_monitor("SYS", None, error=(
                f"MeshCom: gm transfer {sess['id']} from {sess['from']} (via {peer_gm}) "
                f"refused (sender mismatch)"))
            self.mail_status(f"MeshCom: mail from {sess['from']} (via {peer_gm}) refused: "
                             f"sender does not match station.", "warn")
            return
        if existing is None:
            if (not local or self.hub_mode()) and not self._mesh_submit_take(call):
                limit = self.cfg.getint("meshcom", "mail_submit_max", 3)
                window = self.cfg.getint("meshcom", "mail_submit_window", 900)
                minutes = max(1, window // 60)
                self.log.info("MeshCom: gm submission from %s refused - max %d per %d min",
                              call, limit, minutes)
                self._log_monitor("SYS", None, error=(
                    f"MeshCom: gm submission from {call} refused "
                    f"(max {limit} per {minutes} min)"))
                self._fwd_ctrl(call, f"gm-error too many mails - max {limit} per {minutes} min")
                return
            try:
                if local:
                    # Post fuer diese Station (abgeholt beim Mailserver): BBS.
                    existing = self.store.store_incoming(
                        sess["from"], sess["to"], sess["subject"], body,
                        msgid=msgid, via=sess["gnos"], origin="meshcom")
                else:
                    existing = self.store.queue_outgoing(
                        sess["from"], sess["to"], sess["subject"], body,
                        path=sess["gnos"], msgid=msgid, origin="meshcom")
            except Exception:
                existing = self.store.find_by_msgid(msgid)
            if existing is None:
                text = (f"MeshCom: gm transfer {sess['id']} from {sess['from']} "
                        f"(via {call}) storing failed.")
                self.log.warning("%s", text)
                self._log_monitor("SYS", None, error=text)
                self.mail_status(text, "warn")
                return
            if local:
                self.new_mail_status(f"NEW MAIL #{existing.id} from {sess['from']} (via "
                            f"{sess['gnos']}, MeshCom): {sess['subject']}", "ok")
                self.notify(f"New mail from {sess['from']}")
                self.sound("mail")
            else:
                self.mail_status(f"Mail #{existing.id} from {sess['from']} (gnos {sess['gnos']}, per "
                            f"MeshCom) to {sess['to']} accepted.", "ok")
        self._fwd_ctrl(call, f"msg saved {sess['id']}")

    def _fwd_rx_expire(self) -> None:
        from . import meshcom as meshmod
        now = time.time()
        for call in list(self._fwd_early):
            keep = []
            for num, text, t in self._fwd_early[call]:
                if now - t <= self._EARLY_HOLD:
                    keep.append((num, text, t))
                elif self._fwd_inner(call, f"{self._forwarder().lower()}: x") is not None:
                    self.mail_status(f"Mail server {self._forwarder()}: {text}", "info")
            if keep:
                self._fwd_early[call] = keep
            else:
                del self._fwd_early[call]
        # Entfernte Station: Abholung (m?g) still seit pickup_restart s ->
        # Zeilen oder "w" verloren; neu fragen, der Mailserver beginnt von
        # vorn (hoechstens 3 Mal hintereinander).
        restart = self.cfg.getint("meshcom", "pickup_restart", 300)
        for call in [c for c, sess in list(self._fwd_rx.items())
                     if restart > 0 and now - sess["t"] > restart
                     and self._fwd_inner(c, f"{self._forwarder().lower()}: x") is not None]:
            sess = self._fwd_rx.pop(call, None)
            if sess is None:
                continue
            self._gm_restarts += 1
            if self._gm_restarts > 3:
                self._gm_restarts = 0
                self.mail_status(f"Pickup at the mail server {self._forwarder()} stuck "
                                 f"({sess['count'] - 1}/{sess['n']} lines); next "
                                 f"attempt with the next notice.", "warn")
                continue
            self.mail_status(f"Pickup at the mail server {self._forwarder()} silent for "
                             f"{restart // 60} min ({sess['count'] - 1}/{sess['n']} lines) "
                             f"- asking again.", "info")
            self._gm_pickup_at = 0.0
            self._gm_request_pickup(call)
        # Abholpartner (fetch): stille Abholung nach pickup_restart s neu
        # fragen (hoechstens 3 Mal), danach ohne Zeile seit forward_timeout
        # wieder inaktiv setzen.  Meldung nur bei unvollstaendiger Uebertragung.
        restarted: set[str] = set()
        for call, peer in list(self._fetch_peers.items()):
            sess = self._fwd_rx.get(call)
            if not (peer.get("active") and restart > 0 and sess is not None
                    and now - sess["t"] > restart):
                continue
            self._fwd_rx.pop(call, None)
            count = self._fetch_restarts.get(call, 0) + 1
            label = peer.get("prefix") or call
            if count > 3:
                self._fetch_restarts[call] = 0
                self.mail_status(f"Pickup at {label} stuck "
                                 f"({sess['count'] - 1}/{sess['n']} lines); next "
                                 f"attempt with the next fetch.", "warn")
                continue
            self._fetch_restarts[call] = count
            restarted.add(call)
            self._fetch_at[call] = 0.0
            self._fwd_ctrl(call, meshmod.GNOS_PICKUP_COMMAND)
            self.mail_status(f"Pickup at {label} silent for {restart // 60} min "
                             f"({sess['count'] - 1}/{sess['n']} lines) - asking again.",
                             "info")
        timeout = self.cfg.getint("meshcom", "forward_timeout", 900)
        for call, peer in list(self._fetch_peers.items()):
            if not peer.get("active") or call in restarted:
                continue
            if peer.get("t", now) >= now - timeout:
                continue
            peer["active"] = False
            self._fetch_restarts.pop(call, None)
            sess = self._fwd_rx.pop(call, None)
            if sess is not None:
                self.mail_status(f"Pickup at {peer.get('prefix') or call} incomplete "
                                 f"({sess['count'] - 1}/{sess['n']} lines) - stopped.",
                                 "warn")
        self._fetch_prune(now)
        limit = time.time() - max(600, self.cfg.getint("meshcom", "forward_timeout", 900) * 2)
        for call in [c for c, sess in list(self._fwd_rx.items()) if sess["t"] < limit]:
            sess = self._fwd_rx.pop(call, None)
            if sess is None:
                continue
            self.mail_status(f"MeshCom: submission from {sess['gnos']} incomplete "
                        f"({sess['count'] - 1}/{sess['n']} lines) - dropped.", "warn")

    # -- Weg zum Mailforwarder und Einlieferung per Mesh (entfernte Station) --
    def _forwarder_route(self) -> str:
        """"hf", "mesh" oder "": Weg zum Mailforwarder.

        HF hat Vorrang: ist das HF-Rufzeichen (``mailforwarder_hf``) auf einem
        Port in MHeard (<= mheard_max_age) oder besteht eine Verbindung
        dorthin und ist es nicht gerade gescheitert, geht die Mail ueber HF.
        Sonst Mesh, wenn ``mailforwarder_node`` im Strom oder in der
        Serverliste bekannt ist (nur mit eigenem MeshCom/EXTUDP)."""
        fwd = self._forwarder()
        if not fwd:
            return ""
        hf = self._forwarder_hf()
        if hf and self._radio_step(hf, True) != mailroute.NO:
            return "hf"
        node = self._forwarder_node()
        if node and self.meshcom and self.mesh_stream is not None:
            if self._mesh_lookup(node) is not None:
                return "mesh"
        return ""

    def _on_notice_status(self, item, state: str, tag: dict) -> None:
        """Zustellstatus eines Abholhinweises (Mailserver)."""
        want, call = tag["want"], tag["call"]
        if state == "acked":
            self._notice_fails.pop(want, None)
            self.mail_status(f"MeshCom: pickup notice to {call} acked by the node.", "ok")
            return
        if state not in ("failed", "error") or tag.get("undone"):
            return
        if self._mesh_last_heard(want) is None:
            # Station inzwischen offline: Hinweis zuruecknehmen und nicht
            # wiederholen.  Er kommt wieder, sobald sie online gehoert wird
            # (der Hinweis gilt dann als neu).
            self._notice_fails.pop(want, None)
            self._undo_notice(tag)
            self.mail_status(f"MeshCom: pickup notice to {call} failed and the station "
                             f"is offline; withdrawn until it is heard again.", "warn")
            return
        if tag.get("presence") and state == "failed":
            # Nur laut Serverliste aktiv (nicht direkt gehoert): eine fehlende
            # Quittung ist dort normal - keine Wiederholung (seit 0.22.2,
            # live 23.11.: DJ5CM-12 bekam alle 7 min denselben Hinweis).
            self._notice_fails.pop(want, None)
            self.mail_status(f"MeshCom: pickup notice to {call} not acked (station only "
                             f"in the server list); counts as given.", "info")
            return
        fails = self._notice_fails.get(want, 0) + 1
        self._notice_fails[want] = fails
        if fails > self.cfg.getint("meshcom", "pickup_notice_retries", 1):
            self._notice_fails.pop(want, None)
            self.mail_status(f"MeshCom: pickup notice to {call} again not acked; "
                        f"counts as given anyway.", "warn")
            return
        self._undo_notice(tag)
        delay = max(60, self.cfg.getint("meshcom", "pickup_notice_retry_delay", 1800))
        self._notice_hold[want] = time.time() + delay
        self._notice_state_save()
        self.mail_status(f"MeshCom: pickup notice to {call} not acked; new notice "
                    f"in {delay // 60} min.", "warn")

    def _undo_notice(self, tag: dict) -> None:
        tag["undone"] = True
        for mail_id, last in tag["notice"].items():
            self.store.undo_mesh_notice([mail_id], last)

    def _undo_unsent_notices(self) -> None:
        """Beim Beenden: noch nicht gesendete Abholhinweise zuruecknehmen,
        damit sie nach dem Neustart sofort neu rausgehen."""
        unsent = getattr(self.meshcom, "unsent", None)
        if unsent is None:
            return
        try:
            items = unsent()
        except Exception:
            return
        for item in items:
            tag = item.tag
            if isinstance(tag, dict) and "notice" in tag and not tag.get("undone"):
                self._undo_notice(tag)
                self.log.info("MeshCom: pickup notice to %s no longer sent, "
                              "withdrawn", tag["call"])

    # -- Postabfrage auf Funk (Vorgabe Betreiber 29.11.2026) --------------
    # Vor jeder aktiven Abfrage ueber MeshCom wird einmal auf UKW gefragt,
    # auch wenn der Mailserver nicht (frisch) in MHeard steht.  Antwortet er,
    # stellt er per Funk zu.  Erst ohne Antwort und wenn er laenger als
    # ``[smtp] mesh_poll_after`` nicht auf Funk zu hoeren war: MeshCom.
    def _is_own_ui(self, frame) -> bool:
        for call in (self.cfg.local_call, self.cfg.smtp_call):
            try:
                if frame.dst == ax25.parse_call(call):
                    return True
            except ValueError:
                continue
        return False

    def _mailq_waiting(self) -> dict:
        state = getattr(self, "_mailq_waiters", None)
        if state is None:
            state = self._mailq_waiters = {}
        return state

    def _send_mail_ui(self, port, target: str, text: str) -> bool:
        try:
            frame = ax25.ui(ax25.parse_call(self.cfg.local_call),
                            ax25.parse_call(target), info=text.encode("ascii", "replace"))
        except ValueError:
            return False
        with self.port_context(port):
            port._send_raw(frame)
        self._log_monitor("TX", frame)
        return True

    def _on_mail_query_frame(self, frame, port) -> None:
        """``MAILQ`` oder ``MAILQA`` an diese Station."""
        words = frame.text().split()
        if len(words) < 2:
            return
        peer = str(frame.src)
        base = peer.split("-")[0].upper()
        if words[1] == "MAILQA":
            waiter = self._mailq_waiting().get(base)
            if waiter is not None:
                try:
                    waiter[1] = int(words[2])
                except (IndexError, ValueError):
                    waiter[1] = 0
                waiter[0].set()
            return
        if words[1] != "MAILQ" or port is None or not hasattr(port, "_send_raw"):
            return
        replied = getattr(self, "_mailq_replied", None)
        if replied is None:
            replied = self._mailq_replied = {}
        now = time.time()
        if now - replied.get(base, 0.0) < 20:
            return                                  # Wiederholung/Flut
        replied[base] = now
        mails = [m for m in self.store.pending_for(base, now=now + 10 ** 9)
                 if m.to_call.upper().split("-")[0] == base]
        self.log.info("mail query by radio from %s on %s: %d waiting", peer,
                      port.name, len(mails))
        self.mail_status(f"{peer} asks for mail by radio - {len(mails)} waiting.", "info")
        self._send_mail_ui(port, peer, f"{MAILQA} {len(mails)}")
        if not mails:
            return
        # wie "kick": sofort faellig, Funksperren aufheben, per Funk zustellen
        for msg in mails:
            self.store.kick(msg.id)
        self._radio_ok(base)
        if self.running:
            self._retry_soon(2.0)

    def _mail_query_port(self, hf: str):
        """UKW-Port (AX.25) fuer die Abfrage: der, auf dem ``hf`` zuletzt
        gehoert wurde, sonst der erste."""
        ports = [p for p in self._usable_ports()
                 if getattr(p, "link_mode", "") == "ax25"
                 and getattr(p, "running", False)
                 and getattr(p, "transport", None) is not None]
        if not hf or not ports:
            return None
        entry = self.mheard.get(hf)
        if entry is None:
            return ports[0]
        return max(ports, key=lambda p: entry.heard_at(p.name))

    def _radio_mail_query(self, hf: str, port) -> Optional[int]:
        """Einmal auf Funk fragen; Anzahl wartender Mails oder ``None``."""
        base = hf.split("-")[0].upper()
        waiter = [threading.Event(), 0]
        self._mailq_waiting()[base] = waiter
        try:
            with self.port_context(port):
                self._wait_dcd_or_report(port)
            self.log.info("asking %s for mail by radio (%s)", hf, port.name)
            if not self._send_mail_ui(port, hf, f"{MAILQ} {self.cfg.local_call}"):
                return None
            deadline = time.time() + (max(MAILQ_WAIT, self.HF_CONNECT_TIMEOUT)
                                      if self._has_cap("vara", port) else MAILQ_WAIT)
            while time.time() < deadline:
                if waiter[0].wait(0.5):
                    return waiter[1]
                if self._stop.is_set():
                    break
            return None
        finally:
            self._mailq_waiting().pop(base, None)

    def _ask_mail_server(self, hf: str, port, mesh_call, manual: bool) -> None:
        try:
            count = self._radio_mail_query(hf, port)
            if count is not None:
                text = (f"{hf} answers on radio: " +
                        (f"{count} mail(s) - coming by radio." if count else "no mail."))
                if manual or count:
                    self.mail_status(text, "ok")
                self.log.info("%s", text)
                return
            window = max(self.cfg.getint("smtp", "mesh_poll_after", 1800),
                         self.cfg.getint("smtp", "mheard_max_age", 960))
            if self._radio_candidates(hf, window):
                text = (f"No answer from {hf} on radio, but heard there within "
                        f"{window // 60} min - MeshCom not used.")
                if manual:
                    self.mail_status(text, "info")
                self.log.info("%s", text)
                return
            self.log.info("no answer from %s on radio - trying MeshCom", hf)
            mesh_call()
        except Exception:
            if self.log:
                self.log.exception("radio mail query")
        finally:
            self._mailq_running = False

    def _start_radio_query(self, hf: str, port, mesh_call, manual: bool) -> bool:
        lock = self.__dict__.setdefault("_mailq_lock", threading.Lock())
        with lock:                       # Timer- und Bedien-Thread
            if getattr(self, "_mailq_running", False):
                return False
            self._mailq_running = True
        threading.Thread(target=self._ask_mail_server,
                         args=(hf, port, mesh_call, manual),
                         name="mail-query", daemon=True).start()
        return True

    def _gm_poll(self) -> None:
        """Entfernte Station: beim Start und dann alle
        ``pickup_poll_interval`` s nach Post fragen, falls ein Abholhinweis
        verloren ging - zuerst auf UKW, sonst per ``m?g`` ueber MeshCom."""
        every = self.cfg.getint("meshcom", "pickup_poll_interval", 7200)
        if every <= 0 or not self._forwarder() or self._fwd_tx is not None or self._fwd_rx:
            return
        now = time.time()
        if now < self._gm_first_poll or now - self._gm_poll_at < every:
            return
        hf = self._forwarder_hf()
        port = self._mail_query_port(hf) if hf else None
        if port is not None:
            if self._start_radio_query(hf, port, self._gm_poll_mesh, False):
                self._gm_poll_at = now
            return
        self._gm_poll_mesh()

    def _gm_poll_mesh(self) -> None:
        """Die automatische Abfrage ueber MeshCom (``m?g``)."""
        node = self._forwarder_node()
        if not self.meshcom or not node:
            return
        # Nach unbeantworteter Funkfrage zeigt die Wegbestimmung noch "hf":
        # dann zaehlt, ob der Knoten im MeshCom-Netz bekannt ist.
        if not (self._forwarder_route() == "mesh"
                or (self.mesh_stream is not None
                    and self._mesh_lookup(node) is not None)):
            return
        now = time.time()
        self._gm_poll_at = now
        # Mit Funk ist MeshCom nur Ersatz: selten fragen (auch ueber
        # Neustarts hinweg).  Der MeshCom-Client fragt wie bisher.
        # Client: nur noch als Sicherheitsnetz alle 24 h (Hinweise sendet der Server).
        every = max(self.MC_POLL_EVERY, self.cfg.getint("meshcom", "pickup_mesh_interval", 21600))
        if now - self.store.stamp("mesh_poll") < every:
            return
        self.store.set_stamp("mesh_poll", now)
        self._gm_quiet_until = now + 900
        self.log.info("MeshCom: asking mail server %s for mail (m?g)", self._forwarder())
        self._gm_request_pickup(node)

    def _fwd_tx_start(self, msg: Message) -> None:
        """Mail per MeshCom an den Mailforwarder einliefern (Kopf + Text in
        Bloecken; naechster Block nach "w", fertig nach "msg saved")."""
        if self._reject_invalid_recipient(msg):
            return
        fwd = self._forwarder()
        node = self._forwarder_node()
        if (not fwd or not node or blocklist.is_blocked(self.cfg, msg.from_call)
                or blocklist.is_blocked(self.cfg, fwd) or blocklist.is_blocked(self.cfg, node)):
            return
        limit = self._mesh_pickup_limit()
        mid, lines = self._gm_build(msg, tag=f"hf:{fwd.lower()} ", reply_prefix=False,
                                    max_lines=limit)
        if not lines:
            return
        if limit and any("[shortened:" in c for c in lines[1:]):
            _mid, full = self._gm_build(msg, tag=f"hf:{fwd.lower()} ", reply_prefix=False,
                                        max_lines=0)
            self.mail_status(f"Mail #{msg.id} to {msg.to_call}: handover via MeshCom to {fwd} "
                             f"shortened to {limit - 1} of {len(full) - 1} text lines.", "warn")
        timeout = self.cfg.getint("meshcom", "forward_timeout", 900)
        self._fwd_tx = {"mail": msg.id, "id": mid, "node": node, "fwd": fwd,
                        "lines": lines, "pos": 0, "t": time.time()}
        self._fwd_done[mid] = msg.id
        # Waehrend der Uebergabe nicht faellig (kein paralleler HF-Versuch).
        self.store.mark_failed(msg.id, f"handover via MeshCom to {fwd} running",
                               retry_after=timeout + 60)
        self.mail_status(f"Mail #{msg.id} to {msg.to_call}: handover to the mailforwarder {fwd} "
                    f"via MeshCom over {node} ({len(lines) - 1} line(s)); last "
                    f"heard there.", "info")
        self._fwd_tx_send_block()

    def _fwd_tx_send_block(self) -> None:
        tx = self._fwd_tx
        if not tx or not self.meshcom:
            return
        size = max(1, self.cfg.getint("meshcom", "page_lines", 3))
        block = tx["lines"][tx["pos"]:tx["pos"] + size]
        if not block:
            return
        self.meshcom.send_lines(tx["node"], block, track=False)
        tx["pos"] += len(block)
        tx["t"] = time.time()
        self._log_monitor("MESH", None, error=f"MeshCom: Mail #{tx['mail']} to {tx['fwd']}, "
                                              f"lines up to {tx['pos']}/{len(tx['lines'])}")

    def _fwd_tx_reply(self, reply) -> None:
        kind, mid = reply
        tx = self._fwd_tx
        if kind == "w":
            if tx and tx["pos"] < len(tx["lines"]):
                self._fwd_tx_send_block()
            return
        mail_id = tx["mail"] if tx and tx["id"] == mid else self._fwd_done.get(mid)
        if mail_id is None:
            return
        delivered = self.store.mark_sent(mail_id)
        self._fwd_done.pop(mid, None)
        if tx and tx["id"] == mid:
            self._fwd_tx = None
        if delivered:
            self.mail_status(f"Mail #{mail_id} confirmed by the mailforwarder {self._forwarder()} via MeshCom "
                             f"(msg saved) ✓", "ok")
            self.notify("mail handed over to the mailforwarder")

    def _fwd_tx_check(self) -> None:
        tx = self._fwd_tx
        if not tx:
            return
        if time.time() - tx["t"] <= self.cfg.getint("meshcom", "forward_timeout", 900):
            return
        self._fwd_tx = None
        self.store.mark_failed(tx["mail"], f"mailforwarder {tx['fwd']}: no confirmation "
                                           f"via MeshCom", self._retry_delay())
        self.mail_status(f"Mail #{tx['mail']}: no confirmation from the mailforwarder {tx['fwd']} via "
                    f"MeshCom; new attempt (route chosen again) in approx. "
                    f"{self.cfg.getint('smtp', 'retry_interval', 300) // 60} min.", "warn")

    # Kennung in ``last_error``: Mail lief als MeshCom-DM, Quittung offen.
    MESH_MAIL_WAIT = "MeshCom DM sent, waiting for ack"
    # Vermerk aelterer Versionen (vor 0.22.0) in der Datenbank
    _MESH_MAIL_WAIT_OLD = "MeshCom-DM gesendet, warte auf Quittung"

    def _mesh_send_mails(self, target: str, want: str, call: str, heard_at: float,
                         path: str, pickup: bool = False) -> bool:
        """Mails an ``call`` als DM senden.

        Laufzeiten im Mesh sind lang: nach dem Senden wartet die Mail
        ``mail_ack_wait`` s (Standard 15 min) als ``deferred`` auf die
        Quittung (der Zustand steht in der Datenbank und uebersteht einen
        Neustart).  Ohne Quittung wird erst wieder gesendet, wenn das
        Rufzeichen *nach* Ablauf dieser Frist erneut im Strom auftaucht;
        bereits quittierte Zeilen einer mehrzeiligen Mail entfallen dann.
        """
        from . import meshcom as meshmod
        if any(blocklist.is_blocked(self.cfg, c) for c in (target, want, call)):
            return False
        wait = self.cfg.getint("meshcom", "mail_ack_wait", 900)
        delay = self.cfg.getint("meshcom", "tx_delay", 10)
        sent_any = False
        due = self.store.pending_for(target, now=time.time() + 10 ** 9 if pickup else None)
        for msg in due:
            if msg.to_call.upper() != want or blocklist.is_blocked(self.cfg, msg.from_call):
                continue
            retry = msg.last_error.startswith((self.MESH_MAIL_WAIT, self._MESH_MAIL_WAIT_OLD))
            if retry and heard_at <= msg.next_attempt and not pickup:
                if msg.id not in self._mesh_mail_noted:
                    self._mesh_mail_noted.add(msg.id)
                    self.mail_status(f"Mail #{msg.id}: no MeshCom ack from {call} "
                                f"after {wait // 60} min; new attempt only when "
                                f"{call} is heard in the mesh again or becomes "
                                f"active in the server list again.", "warn")
                continue
            try:
                lines = self._mesh_lines(meshmod.mail_text(msg.from_call, msg.subject,
                                                           msg.body))
            except ValueError as exc:
                self.mail_status(f"MeshCom: Mail #{msg.id} cannot be sent ({exc})", "warn")
                continue
            max_lines = self.cfg.getint("meshcom", "mail_max_lines", 6)
            short = len(lines) > max_lines > 0
            if short:
                lines = lines[:max_lines - 1]
                lines.extend(self._mesh_short_hint_lines(max_lines))
            acked = self._mesh_mail_acked.get(msg.id, set())
            lines = [line for line in lines if line not in acked]
            if not lines:
                self.store.mark_sent(msg.id)
                continue
            self._mesh_mail_noted.discard(msg.id)
            # Sofort als wartend buchen: weder Mesh noch HF senden die Mail
            # erneut, bevor die Quittungsfrist abgelaufen ist.
            self.store.mark_failed(msg.id, f"{self.MESH_MAIL_WAIT} from {call}",
                                   retry_after=wait + (self.meshcom.pending + len(lines))
                                   * delay)
            tag = {"mail": msg.id, "call": call, "items": []}
            tag["items"] = self.meshcom.send_lines(call, lines, tag=tag)
            ago = int(time.time() - heard_at)
            where = ("fetched by the recipient" if pickup else
                     f"according to {path} active {ago // 60} min ago"
                     if path.startswith("server list") else f"in the mesh {ago} s ago (route {path})")
            other = (f" (addressed to {msg.to_call}, online in the mesh as {call})"
                     if call.upper() != msg.to_call.upper() else "")
            self.mail_status(f"Mail #{msg.id} to {call} via MeshCom DM{other} "
                        f"({len(lines)} line(s){', shortened' if short else ''}"
                        f"{', repeat' if retry else ''}); not heard on HF, "
                        f"{where}; ack wait {wait // 60} min",
                        "info")
            self._log_monitor("MESH", None,
                              error=f"MeshCom: Mail #{msg.id} to {call} as DM "
                                    f"({len(lines)} lines)")
            sent_any = True
        return sent_any

    def _on_mesh_mail_status(self, item, state: str, tag: dict) -> None:
        mail_id, call = tag["mail"], tag["call"]
        items = tag["items"] or [item]
        if state == "error":
            if not tag.get("error"):
                tag["error"] = True
                self.store.mark_failed(mail_id, "MeshCom send error (node not reachable)",
                                       self._retry_delay())
                self.mail_status(f"Mail #{mail_id}: MeshCom DM to {call} not sent "
                            f"(send error), new attempt later.", "warn")
            return
        if state == "acked":
            self._mesh_mail_acked.setdefault(mail_id, set()).add(item.text)
            if all(i.state == "acked" for i in items):
                delivered = self.store.mark_sent(mail_id)
                self._mesh_mail_acked.pop(mail_id, None)
                self._mesh_mail_noted.discard(mail_id)
                if delivered:
                    self.mail_status(f"Mail #{mail_id} to {call} delivered via MeshCom "
                                     f"(acked) \u2713", "ok")
        elif state == "failed":
            self.mail_status(f"Mail #{mail_id}: {call} has not acked yet; "
                        f"a late ack is accepted for up to "
                        f"{self.cfg.getint('meshcom', 'mail_ack_wait', 900) // 60} min "
                        f"", "info")

    def _fake_calls(self) -> list[str]:
        calls = [c.strip().upper() for c in
                 self.cfg.get("ui", "fake_calls").split(",") if c.strip()]
        return calls or ["DL4QB", "DG6DBN"]

    def _fake_ip_packet(self, rng: random.Random) -> bytes:
        own = self.cfg.get("ip", "address", "44.130.17.151")
        remote = f"44.130.17.{rng.randint(1, 254)}"
        choice = rng.random()
        ident = rng.randint(1, 65535)
        if choice < 0.55:
            dport = rng.choice([23, 25, 21, 80, 87, 79])
            flags = rng.choice([0x02, 0x12, 0x10, 0x18, 0x11, 0x04])
            payload = b""
            if flags & 0x08:
                payload = rng.choice([
                    b"GET / HTTP/1.0\r\n\r\n",
                    b"HELP\r\n",
                    b"gnos-ng fake tcp payload\r\n",
                ])
            return ipmod.build_tcp(remote, own, rng.randint(1024, 65000), dport,
                                   flags=flags, payload=payload, ident=ident)
        if choice < 0.82:
            dport = rng.choice([53, 123, 87, 1234])
            payload = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
            return ipmod.build_udp(remote, own, rng.randint(1024, 65000),
                                   dport, payload=payload, ident=ident)
        return ipmod.build_icmp(remote, own, icmp_type=8, ident=ident,
                                seq=rng.randint(1, 1000))

    def _emit_fake_frame(self) -> None:
        rng = random.Random()
        src = ax25.parse_call(rng.choice(self._fake_calls()))
        dst = ax25.parse_call(self.cfg.base_call)
        try:
            packet = self._fake_ip_packet(rng)
            if rng.random() < 0.5:
                f = ax25.ui(src, dst, info=packet, pid=ax25.PID_IP)
            else:
                f = ax25.iframe(src, dst, rng.randrange(8), rng.randrange(8),
                                packet, pid=ax25.PID_IP)
        except Exception:
            return
        self._log_monitor("RX", f, fake=True)

    def _run_fake_traffic(self) -> None:
        while not self._stop.wait(max(2, self.cfg.getint("ui", "fake_interval", 7))):
            if self.fake_enabled and self.monitor_enabled:
                self._emit_fake_frame()
