"""Anschluss der Mailbox an ``GnosApp``.

Funk: Connect an das Mailbox-Rufzeichen -> eigene Sitzung je Verbindung
(``session.box``), ohne Chatfenster.  Sysop: ``:c bbs``.  Anruferseite:
Textzeilen mit ``/`` an eine Mailbox und die Upload-Aufforderung.
Es gibt bewusst keinen Weg zu MeshCom, Convers oder Telnet.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .. import ax25
from ..files import safe_filename
from ..mailgw.address import gateway_sender_ok, gateway_subject
from .conn import (BlockedConnection, BoxConnection, BusyConnection,
                   HELLO_WAIT, HELLO_WAIT_HF, InternetIO)
from .session import BoxLimits, BoxSession, PRIVATE_LINES
from .store import BoxStore, base_call
from .sync import (
    SyncClientSession,
    SyncScheduler,
    ensure_sync_ini,
    load_server_rubrics,
    load_sync_rubrics,
    is_random_sync,
    parse_hhmm,
)

HF_RATE = 50.0              # Byte/s fuer die Zeitschaetzung ueber Mercury


class _LinkIO:
    """Verbindung, wie ``conn`` sie braucht (an Port und Slot gebunden)."""

    def __init__(self, app, port, slot: int, link) -> None:
        self.app, self.port, self.slot, self.link = app, port, slot, link

    def send(self, data: bytes) -> bool:
        with self.app.port_context(self.port, self.slot):
            return bool(self.link.send_data(data))

    def connected(self) -> bool:
        return bool(self.link.connected)

    def pending(self) -> int:
        """Noch offene Sendung in Rahmen (Mercury zaehlt Bytes: je 200 =
        ein Rahmen, sonst wartete der Download nach jedem Block auf einen
        fast leeren Puffer; Befund K13)."""
        pending = getattr(self.link, "pending_frames", None)
        frames = int(pending() or 0) if callable(pending) else 0
        if hasattr(self.link, "buffer_bytes"):
            buf_frames = (int(getattr(self.link, "buffer_bytes", 0) or 0) + 199) // 200
            return max(frames, buf_frames)
        return frames

    def disconnect(self) -> None:
        with self.app.port_context(self.port, self.slot):
            if self.link.connected:
                self.link.disconnect()

    def set_sync_retry(self, retry: Optional[int] = None) -> None:
        fn = getattr(self.link, "set_sync_retry", None)
        if callable(fn):
            fn(retry) if retry is not None else fn()


class _SysopIO(InternetIO):
    """Sysop an der Tastatur: gleiche Darstellung, Dateien lokal kopiert."""

    def __init__(self, app, win) -> None:
        self.app, self.win = app, win
        self._internet_app = app
        self.session = None
        self.done = False

    def send(self, lines) -> None:
        # dieselbe Darstellung wie bei einem Funk-Connect, inklusive Prompt
        from .conn import clean
        call = self.app.cfg.bbs_call
        for line in lines:
            self.win.add_chat(call, clean(line), own=False)

    def disconnect(self) -> None:
        self.done = True

    def log(self, text: str) -> None:
        self.app.log.info("%s", text)

    def can_download(self) -> bool:
        return True

    def can_upload(self) -> bool:
        return True

    def check_call(self, call: str) -> str:
        return self.app._mail_call_error(call)

    def private_check(self, sender: str, title: str, body: str) -> str:
        return self.app._box_private_check(sender, title, body)

    def private_mail(self, sender: str, to: str, title: str, body: str) -> str:
        return self.app._box_private_mail(sender, to, title, body)

    def describe_transfer(self, path: Path) -> str:
        from . import texts
        return f"{texts.size(Path(path).stat().st_size)} (lokale Kopie)."

    def request_upload(self, max_bytes: int) -> None:
        pass

    def start_download(self, path: Path, name: str) -> bool:
        folder = Path(self.app.cfg.get("files", "receive_dir")).expanduser()
        name = safe_filename(name)       # Name kann von einer Gegenstelle stammen
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / name
            n = 1
            while target.exists():
                target = folder / f"{n}_{name}"
                n += 1
            shutil.copyfile(path, target)
        except OSError as exc:
            self.session.download_done(False, str(exc))
            return True
        self.win.add(f"Gespeichert unter {target}", "ok")
        self.session.download_done(True)
        return True

    def upload(self, raw: str) -> None:
        """Eingabe im Upload-Zustand: lokaler Pfad."""
        from . import texts
        source = self.app._resolve_send_path(raw.strip().strip('"').strip("'"))
        if source is None:
            self.win.add(f"Datei nicht gefunden: {raw.strip()} (/abort bricht ab)", "warn")
            return
        limit = self.session.limits.max_attach
        if source.stat().st_size > limit:
            self.win.add(f"*** FEHLER: Datei zu gross (max. {texts.size(limit)}) - nicht hochgeladen! (/abort bricht ab) ***",
                         "err")
            return
        temp = self.session.store.incoming / source.name
        try:
            shutil.copyfile(source, temp)
        except OSError as exc:
            self.win.add(f"*** FEHLER: {exc} (/abort bricht ab) ***", "err")
            return
        self.session.upload_done(temp, source.name)


class _LocalBoxIO(_SysopIO):
    """Virtuelles Fenster ``Mailbox``: lokaler Dateidialog, Grenze ``max_attach_kb``."""

    def __init__(self, app, win) -> None:
        super().__init__(app, win)
        self._picking = False

    def request_upload(self, max_bytes: int) -> None:
        picker = getattr(self.app, "_file_picker", None)
        if picker is None and not self.app._has_gui_file_dialog():
            return
        self._picking = True

        def worker() -> None:
            try:
                chosen = (picker() if callable(picker)
                          else _pick_local_file(max_bytes // 1024))
            except Exception:
                chosen = None
            finally:
                self._picking = False
            sess = self.session
            if sess is None or sess.state != "upload":
                return
            if not chosen:
                sess.upload_failed("Dateiauswahl abgebrochen")
                self.app.refresh_mailbox_status()
                return
            path = Path(chosen).expanduser()
            try:
                size = path.stat().st_size if path.is_file() else -1
            except OSError:
                size = -1
            if size < 0:
                self.win.add(f"*** FEHLER: Datei nicht gefunden: {chosen} ***", "err")
                sess.upload_failed(f"Datei nicht gefunden: {chosen}")
                return
            if size > max_bytes:
                msg = f"Datei zu gross ({size} B, max. {max_bytes // 1024} KB)"
                self.win.add(f"*** FEHLER: {msg} - nicht hochgeladen! ***", "err")
                sess.upload_failed(msg)
                return
            temp = sess.store.incoming / path.name
            try:
                shutil.copyfile(path, temp)
            except OSError as exc:
                self.win.add(f"*** FEHLER: {exc} - nicht hochgeladen! ***", "err")
                sess.upload_failed(str(exc))
                return
            sess.upload_done(temp, path.name)
            self.app._on_local_box_changed()

        threading.Thread(target=worker, name="mailbox-filepicker", daemon=True).start()


def _pick_local_file(max_kb: int = 30) -> str:
    """Oeffnet den nativen Datei-Auswahldialog (Windows/Linux), '' bei Abbruch."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [
                ("lStructSize", wintypes.DWORD),
                ("hwndOwner", wintypes.HWND),
                ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", wintypes.LPCWSTR),
                ("lpstrCustomFilter", wintypes.LPWSTR),
                ("nMaxCustFilter", wintypes.DWORD),
                ("nFilterIndex", wintypes.DWORD),
                ("lpstrFile", wintypes.LPWSTR),
                ("nMaxFile", wintypes.DWORD),
                ("lpstrFileTitle", wintypes.LPWSTR),
                ("nMaxFileTitle", wintypes.DWORD),
                ("lpstrInitialDir", wintypes.LPCWSTR),
                ("lpstrTitle", wintypes.LPCWSTR),
                ("Flags", wintypes.DWORD),
                ("nFileOffset", wintypes.WORD),
                ("nFileExtension", wintypes.WORD),
                ("lpstrDefExt", wintypes.LPCWSTR),
                ("lCustData", wintypes.LPARAM),
                ("lpfnHook", ctypes.c_void_p),
                ("lpTemplateName", wintypes.LPCWSTR),
                ("pvReserved", ctypes.c_void_p),
                ("dwReserved", wintypes.DWORD),
                ("FlagsEx", wintypes.DWORD),
            ]

        buf = ctypes.create_unicode_buffer(4096)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.lpstrFilter = "Alle Dateien (*.*)\0*.*\0\0"
        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
        ofn.nMaxFile = len(buf)
        ofn.lpstrTitle = f"gnos-ng Mailbox Upload (max. {max_kb} KB)"
        ofn.Flags = 0x00001808  # PATHMUSTEXIST | FILEMUSTEXIST | NOCHANGEDIR
        if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return buf.value
        return ""

    for cmd in (
        ["zenity", "--file-selection", f"--title=gnos-ng Mailbox Upload (max. {max_kb} KB)"],
        ["kdialog", "--getopenfilename", str(Path.home())],
    ):
        if shutil.which(cmd[0]):
            try:
                res = subprocess.run(
                    cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120
                )
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip()
                return ""
            except Exception:
                return ""
    return ""


class MailboxMixin:
    """Methoden der Mailbox; ``GnosApp`` erbt davon."""

    def _init_mailbox(self) -> None:
        self._box_store = None
        self._box_lock = threading.RLock()
        self._sysop_box = None          # (BoxSession, _SysopIO)
        self._local_box = None          # (BoxSession, _LocalBoxIO)
        self._sync_scheduler = None
        self._sync_client = None
        self._sync_where = None         # (Port, Slot) des laufenden Abgleichs
        self._sync_hello_event = threading.Event()
        self._sync_thread = None
        self._sync_lock = threading.RLock()
        self._bbs_telnet = None
        self._bbs_users = None
        self._fwd_scheduler = None
        self._fwd_lock = threading.RLock()
        self._fwd_running = set()
        self._fwd_log = None
        self._bbs_pw = None
        self._sevenplus_mgr = None

    def _has_gui_file_dialog(self) -> bool:
        if sys.platform == "win32":
            return True
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False
        return bool(shutil.which("zenity") or shutil.which("kdialog"))

    def box_store(self) -> BoxStore:
        with self._box_lock:
            if self._box_store is None:
                # Sync-Clients bekommen ihre Texte vom Server: statt eigener
                # Beispieltexte nur die abonnierten Rubriken leer anlegen.
                client = bool(self._bbs_sync_target())
                fresh = not (Path(self.cfg.bbs_data_dir) / "bbs.db").exists()
                store = BoxStore(self.cfg.bbs_data_dir, seed=not client)
                if client and fresh:
                    ensure_sync_ini(self.bbs_sync_ini_path())
                    for name in self.bbs_sync_rubrics():
                        try:
                            store.ensure_bulletin(name, self.cfg.base_call)
                        except ValueError:
                            self.log.warning("bbs_sync.ini: invalid rubric %s", name)
                store.keep_days = self._bbs_keep_days()
                store.on_message = getattr(self, "_stats_bbs_message", None)
                self._box_store = store
            return self._box_store

    def sevenplus_manager(self):
        with self._box_lock:
            mgr = getattr(self, "_sevenplus_mgr", None)
            if mgr is None:
                from .sevenplus import SevenPlusManager
                store = self.box_store()
                mgr = SevenPlusManager(store, store.dir / "7plus")
                self._sevenplus_mgr = mgr
            return mgr

    def _is_box_call(self, call: str) -> bool:
        if not self.cfg.bbs_enabled:
            return False
        try:
            return ax25.parse_call(call) == ax25.parse_call(self.cfg.bbs_call)
        except ValueError:
            return False

    def _box_limits(self, band: str) -> BoxLimits:
        cfg = self.cfg
        return BoxLimits(
            callsign=cfg.bbs_call,
            max_text=max(1, cfg.getint("bbs", f"max_text_kb_{band}",
                                       16 if band == "vhf" else 4)) * 1024,
            max_attach=max(0, cfg.getint("bbs", f"max_attach_kb_{band}",
                                         256 if band == "vhf" else 32)) * 1024,
            timeout=max(0.0, cfg.getfloat("bbs", "timeout_min", 10.0)) * 60,
            user_create=cfg.getbool("bbs", "user_create_bulletin", True),
            max_bulletins=cfg.getint("bbs", "max_bulletins", 50),
        )

    # -- Funk ----------------------------------------------------------------
    def _is_box_connect(self, info: dict, port) -> bool:
        """Ging dieser eingehende Anruf an das Mailbox-Rufzeichen?"""
        if not self.cfg.bbs_enabled:
            return False
        if self._has_cap("vara", port):
            return self._is_box_call(info.get("dst", "") or "-")
        local = getattr(self.link, "local", None)
        return local is not None and self._is_box_call(str(local))

    def _box_slots(self) -> list:
        """(Port, Slot, Sitzung) aller Mailbox-Verbindungen."""
        out = []
        for port in list(self.ports.values()):
            for slot in list(getattr(port, "slots", None) or []):
                box = getattr(slot.session, "box", None)
                if box is not None:
                    out.append((port, slot.index, box))
        return out

    def _box_connected(self, peer: str, port) -> None:
        port = port or self._ctx_port()
        if isinstance(port, str):
            port = self.ports.get(port) or self._default_port()
        slot = getattr(self._local, "slot", 0)
        io = _LinkIO(self, port, slot, self.link)
        hf = self._has_cap("vara", port)
        band = "hf" if hf else "vhf"
        self.link_purpose = "box"
        from .. import blocklist
        if blocklist.is_blocked(self.cfg, peer):
            self.log.info("mailbox: connect from %s rejected - blocked [%s]",
                          peer, port.name)
            self._log_monitor("SYS", None,
                              error=f"Mailbox: {peer} blocked")
            self.mail_status(f"Mailbox: {peer} rejected (blocked).", "warn")
            self.box = BlockedConnection(io)
            return
        used = sum(1 for _p, _s, b in self._box_slots() if isinstance(b, BoxConnection))
        limit = max(1, self.cfg.getint("bbs", "max_sessions", 5))
        if used >= limit:
            self.log.info("mailbox: connect from %s rejected - busy (%d/%d) [%s]",
                          peer, used, limit, port.name)
            self.box = BusyConnection(io, used, limit)
            return
        baud = getattr(getattr(port, "cfg", None), "baud", 0) or 1200
        try:
            store = self.box_store()
        except Exception:
            self.log.exception("mailbox: data store not usable")
            self.link.disconnect()
            return
        limits = self._box_limits(band)
        if hf and limits.timeout > 0:
            limits.timeout = max(limits.timeout, self.HF_DATA_TIMEOUT)
        box = BoxConnection(
            store, peer, limits, io,
            check_call=self._mail_call_error,
            private_check=self._box_private_check,
            private_mail=self._box_private_mail,
            log=lambda text: self.log.info("%s", text),
            rate=HF_RATE if hf else max(30.0, baud / 20),
            chunk_size=self.cfg.getint("files", "chunk_size", 200),
            file_timeout=self.cfg.getint("files", "timeout", 900),
            hello_wait=HELLO_WAIT_HF if hf else HELLO_WAIT,
            sync_attach=self._bbs_sync_max_attach(),
            internet=self,
            broadcasts=getattr(self, "bcsync_export", None),
            mheard_export=getattr(self, "mhsync_export", None),
            mesh_live=getattr(self, "meshsync_export", None),
            fwd_factory=self._make_ax25_fwd_factory(),
            imgsync=getattr(self, "handle_imgsync_server", None),
        )
        box.band = band
        box.port_name = port.name
        box.port = port
        self.box = box
        if hasattr(self, "_stats_daily"):
            self._stats_daily("conn_box")
        self.log.info("mailbox: connect %s [%s, %s]", peer, port.name, band)
        self._log_monitor("SYS", None, error=f"Mailbox: {peer} connected")
        self.mail_status(f"Mailbox: {peer} connected on {port.name} "
                         f"({used + 1}/{limit}).", "info")

    def _box_disconnected(self, peer: str, reason: str) -> None:
        box, self.box = self.box, None
        if isinstance(box, BoxConnection):
            box.closed()
            duration = int(time.time() - box.started)
            self.log.info("mailbox: disconnect %s [%s, %s] after %d s (%s)", box.call,
                          getattr(box, "port_name", "?"), getattr(box, "band", "?"),
                          duration, reason or "disconnected")
            self._log_monitor("SYS", None, error=f"Mailbox: {box.call} disconnected")
        self.link_purpose = "chat"
        self.link_busy = False
        self.connected_event.clear()
        self.disconnected_event.set()
        self._end_transport_session()

    def _tick_boxes(self, now: float) -> None:
        for port, slot, box in self._box_slots():
            with self.port_context(port, slot):
                box.tick(now)

    # -- private Nachrichten ---------------------------------------------------
    def _box_private_check(self, sender: str, title: str, body: str) -> str:
        """Passt die Nachricht ganz in die MeshCom-Abholung?"""
        limit = self._mesh_pickup_limit()
        if not limit:
            return ""
        from .. import meshcom as meshmod
        try:
            lines = self._mesh_lines(meshmod.mail_text(sender, title, body))
        except ValueError:
            return "Nachricht nicht darstellbar"
        if len(lines) > limit:
            return "zu lang fuer MeshCom"
        return ""

    def _box_private_mail(self, sender: str, to: str, title: str, body: str) -> str:
        """Uebergabe an die normale Mail-Queue; Absender = verbundenes Call."""
        lines = body.split("\n")
        if len(lines) > PRIVATE_LINES:
            return "Limit ueberschritten"
        try:
            if base_call(to) in self._own_bases():
                msg = self.store.store_incoming(sender, to, title, body)
                self.new_mail_status(f"NEW MAIL #{msg.id}: mail from {sender} (mailbox): "
                                     f"{title}", "ok")
                self.notify(f"New mail from {sender}")
                self.sound("mail")
            else:
                msg = self.store.queue_outgoing(sender, to, title, body)
                self.mail_status(f"Mail #{msg.id} from {sender} to {to} handed over by "
                                 f"the mailbox.", "ok")
                if self.running:
                    self._retry_soon(1.0)
        except Exception:
            self.log.exception("mailbox: private mail")
            return "Ablage nicht moeglich"
        self.log.info("mailbox: private mail #%d from %s to %s queued", msg.id, sender, to)
        return ""

    # -- Sysop -------------------------------------------------------------------
    def _is_box_window(self, win) -> bool:
        """Fenster des Sysop-Zugangs: gehoert keiner Funkverbindung."""
        box = getattr(self, "_sysop_box", None)
        return box is not None and win is box[1].win

    def _shutdown_mailbox(self) -> None:
        """Beim Beenden: offene Entwuerfe aller Sitzungen sichern."""
        if self._sysop_box is not None:
            self._sysop_box[0].connection_lost()
            self._sysop_box = None
        if self._local_box is not None:
            self._local_box[0].connection_lost()
            self._local_box = None
        client, thread = self._sync_client, self._sync_thread
        if client is not None:
            client.dead = True              # laufender Abgleich endet sofort
        if thread is not None and thread is not threading.current_thread():
            thread.join(10.0)
        for _port, _slot, box in self._box_slots():
            try:
                box.closed()
            except Exception:
                self.log.exception("mailbox: shutdown")
        # Windows: offene SQLite-Verbindung muss vor Wiederherstellung/Neustart
        # geschlossen sein, sonst laesst sich bbs.db nicht umbenennen.
        store = self._box_store
        self._box_store = None
        if store is not None:
            try:
                store.close()
            except Exception:
                self.log.exception("mailbox: close")

    def _box_window_active(self) -> bool:
        """Ist das Mailbox-Fenster des Sysops das aktive Fenster?"""
        box = self._sysop_box
        return box is not None and self.win is box[1].win

    def _new_box_window(self, call: str = ""):
        """Freies Funkfenster fuer die Box bzw. den Convers-Raum (wie bei
        einer neuen Verbindung)."""
        from ..app import Window
        call = call or self.cfg.bbs_call
        port = self._default_port()
        win = next((w for w in self.windows
                    if self._is_radio_window(w) and not w.target), None)
        if win is None:
            win = Window(len(self.windows) + 1, f"G-Chat {len(self.windows) + 1}",
                         transport=port.name)
            self.windows.append(win)
        win.set_target(call)
        self._apply_window_prefix(win)
        win.set_status("connected", call)
        return win

    def open_box(self) -> None:
        if not self.cfg.bbs_enabled:
            self.system("Mailbox is off - set [bbs] enabled = yes and restart.", "warn")
            return
        if self._sysop_box is not None:
            self.set_active(self._sysop_box[1].win.index - 1)
            return
        try:
            store = self.box_store()
        except Exception as exc:
            self.system(f"Mailbox data not usable: {exc}", "warn")
            return
        win = self._new_box_window()
        self.set_active(win.index - 1)
        io = _SysopIO(self, win)
        session = BoxSession(store, self.cfg.base_call, self._box_limits("vhf"), io,
                             sysop=True)
        session.limits.timeout = 0          # kein Timeout an der Tastatur
        io.session = session
        self._sysop_box = (session, io)
        self.log.info("mailbox: sysop %s opened (local)", self.cfg.base_call)
        session.start()

    def box_input(self, line: str) -> None:
        if self._sysop_box is None:
            return
        session, io = self._sysop_box
        io.win.ensure_sep()              # eigene Eingabe nicht wiederholen
        if session.state == "upload" and line.strip().lower() not in ("/abort", "/quit"):
            io.upload(line)
        else:
            session.line(line)
        if io.done:
            self.close_box()

    def close_box(self) -> None:
        if self._sysop_box is None:
            return
        session, io = self._sysop_box
        session.connection_lost()
        self._sysop_box = None
        self.log.info("mailbox: sysop left")
        win = io.win
        win.set_status("disconnected", self.cfg.bbs_call)
        win.ensure_sep()
        win.add(f"*** connection ended: {self.cfg.bbs_call} (sysop)", "sys")
        unread = win.unread
        win.release_call()
        win.unread = unread

    # -- Anruferseite ----------------------------------------------------------------
    def on_upload_request(self, peer: str, arg: str) -> None:
        """Die Mailbox, mit der wir verbunden sind, wartet auf eine Datei."""
        if "mailbox" not in (self.peer_caps or ()):
            return                      # nur eine Mailbox darf danach fragen
        try:
            limit = int(arg.split()[0])
        except (IndexError, ValueError):
            return
        self.upload_req = max(1, limit)
        win = self.ensure_window(peer)
        win.add(f"*** Mailbox waits for a file: type the local path (max. "
                f"{limit // 1024} KB) or /abort", "warn")

    def _mailbox_peer_input(self, line: str) -> bool:
        """Eingabe im Chatfenster einer Mailbox; True = erledigt."""
        if (self.mode != "chat" or "mailbox" not in (self.peer_caps or ())
                or not self._link_in_active_window()):
            return False
        text = line.strip()
        if not text:
            return False
        word = text.split()[0].lower()
        if self.upload_req and word not in ("/abort", "***abort", "/quit"):
            path = self._resolve_send_path(text.strip('"').strip("'"))
            if path is None:
                self.system(f"File not found: {text} (/abort ends the upload)", "warn")
            elif path.stat().st_size > self.upload_req:
                self.system(f"File too large for the mailbox (max. "
                            f"{self.upload_req // 1024} KB) - /abort ends the upload",
                            "warn")
            else:
                self.upload_req = 0
                self._start_send(path)
            return True
        if text.startswith("/"):
            # "/save", "/abort" ... sind Befehle der Mailbox, nicht von gnos
            self.upload_req = 0
            self.send_chat(text)
            return True
        return False

    # -- Virtuelles Fenster "Mailbox" & Sync ---------------------------------
    def bbs_sync_ini_path(self) -> Path:
        return self.cfg.path.resolve().parent / "bbs_sync.ini"

    def bbs_sync_rubrics(self) -> list[str]:
        return load_sync_rubrics(self.bbs_sync_ini_path())

    def bbs_server_rubrics_path(self) -> Path:
        return self.cfg.path.resolve().parent / "bbs_server_rubrics.json"

    def bbs_server_rubrics(self) -> dict:
        return load_server_rubrics(self.bbs_server_rubrics_path())

    def _bbs_sync_max_attach(self) -> int:
        kb = max(1, self.cfg.getint("bbs_sync", "max_attach_kb", 30))
        return kb * 1024

    def _bbs_sync_max_age_days(self) -> int:
        return max(0, self.cfg.getint("bbs_sync", "max_age_days", 14))

    def _bbs_keep_days(self) -> int:
        """Aufbewahrung der Mailbox-Nachrichten in Tagen (0 = unbegrenzt)."""
        return max(0, self.cfg.getint("bbs", "keep_days", 90))

    BBS_EXPIRE_EVERY = 6 * 3600.0     # s zwischen zwei Aufraeumlaeufen

    def _tick_bbs_expire(self, now: float) -> None:
        """Alte Mailbox-Nachrichten loeschen: beim Start, dann alle 6 h."""
        if now < getattr(self, "_bbs_expire_next", 0.0):
            return
        # Nur eine Mailbox, die hier laeuft oder schon offen ist: das Oeffnen
        # selbst raeumt Upload-Reste weg und soll nicht nebenbei passieren.
        store = self._box_store
        if store is None:
            if not (self.cfg.bbs_enabled
                    and (Path(self.cfg.bbs_data_dir) / "bbs.db").exists()):
                return
            store = self.box_store()
        self._bbs_expire_next = now + self.BBS_EXPIRE_EVERY
        keep = self._bbs_keep_days()
        store.keep_days = keep
        # Server: Loeschung geht per Sync an die Clients; ein Client raeumt
        # nur bei sich auf (sonst loeschte er eigene Texte auf dem Server).
        client = bool(self._bbs_sync_target())
        count = store.expire_old(keep, now=now, tombstones=not client,
                                 deleted_by=self.cfg.base_call)
        bids_pruned = store.prune_fwd_bids(keep)
        if count or bids_pruned:
            self.log.info("mailbox: %d message(s) and %d fwd bid(s) expired",
                          count, bids_pruned)

    def _bbs_sync_target(self) -> str:
        return self.cfg.get("bbs_sync", "target", "").strip().upper()

    def _bbs_sync_time(self) -> str:
        return self.cfg.get("bbs_sync", "time", "").strip()

    def sync_scheduler(self) -> SyncScheduler:
        with self._sync_lock:
            if self._sync_scheduler is None:
                if self._bbs_sync_target():
                    ensure_sync_ini(self.bbs_sync_ini_path())
                self._sync_scheduler = SyncScheduler(self.box_store())
                self._sync_scheduler.on_startup(
                    self._bbs_sync_target(), self._bbs_sync_time()
                )
            return self._sync_scheduler

    def _init_bbs_sync_startup(self) -> None:
        try:
            if self._bbs_sync_target():
                ensure_sync_ini(self.bbs_sync_ini_path())
            self.sync_scheduler()
            self.refresh_mailbox_status()
        except Exception:
            self.log.exception("bbs sync startup")

    def mailbox_window(self):
        return next((w for w in self.windows if w.transport == "mailbox"), None)

    def _is_local_mailbox_window(self, win=None) -> bool:
        target = win or getattr(self, "win", None)
        return target is not None and getattr(target, "transport", "") == "mailbox"

    def ensure_local_box(self) -> None:
        win = self.mailbox_window()
        if win is None:
            return
        if self._local_box is not None and not self._local_box[0].closed:
            return
        try:
            store = self.box_store()
        except Exception as exc:
            win.add(f"Mailbox data not usable: {exc}", "warn")
            return
        limits = BoxLimits(
            callsign=self.cfg.bbs_call,
            max_text=max(1, self.cfg.getint("bbs", "max_text_kb_vhf", 16)) * 1024,
            max_attach=self._bbs_sync_max_attach(),
            timeout=0,
            user_create=not bool(self._bbs_sync_target()),
            max_bulletins=self.cfg.getint("bbs", "max_bulletins", 50),
        )
        io = _LocalBoxIO(self, win)
        # Sysop lokal nur, wenn kein Sync-Client (auf CSL darf Sysop alles loeschen)
        is_sysop = not bool(self._bbs_sync_target())
        session = BoxSession(store, self.cfg.base_call, limits, io, sysop=is_sysop)
        io.session = session
        self._local_box = (session, io)
        session.start()
        self.refresh_mailbox_status()

    def local_box_input(self, line: str) -> None:
        fresh_session = self._local_box is None or self._local_box[0].closed
        self.ensure_local_box()
        if self._local_box is None:
            return
        session, io = self._local_box
        # Neuer Befehl im Kommandomodus raeumt das Fenster oben frei; laufende
        # Dialoge (Text, Upload, Bestaetigung, Entwurf) bleiben sichtbar und
        # zeigen eingegebene Zeilen im Fenster.
        if session.state == "command" and not fresh_session:
            io.win.clear_view()
        else:
            io.win.ensure_sep()
            if session.state != "command":
                io.win.add(line, "info")
        rev_before = session.store.local_revision
        if session.state == "upload" and line.strip().lower() not in ("/abort", "/quit"):
            io.upload(line)
        else:
            session.line(line)
        self._on_local_box_changed(dirty=(session.store.local_revision != rev_before))
        if io.done or session.closed:
            self._local_box = None
            io.win.add("Mailbox session ended (enter any command to reopen).", "sys")

    def _on_local_box_changed(self, dirty: bool = True) -> None:
        if dirty and self._bbs_sync_target():
            self.sync_scheduler().mark_local_dirty()
        try:
            self.sevenplus_manager().scan_and_assemble()
        except Exception as exc:
            self.log.debug("7plus scan failed: %s", exc)
        self.refresh_mailbox_status()

    def mailbox_status_text(self) -> str:
        target = self._bbs_sync_target()
        if not target:
            return "Local Mailbox"
        try:
            sched = self.sync_scheduler()
            return sched.status.summary_line(self._bbs_sync_time(), target)
        except Exception:
            return f"Sync target: {target}"

    def refresh_mailbox_status(self) -> None:
        win = self.mailbox_window()
        if win is None:
            return
        target = self._bbs_sync_target()
        if not target:
            win.event = None
            win.seq += 1
            return
        sched = self.sync_scheduler()
        st = sched.status
        level = "ok" if st.state == "ok" else ("warn" if st.state == "incomplete" else "info")
        win.set_event(st.summary_line(self._bbs_sync_time(), target), level)

    def cmd_mb(self, args: list[str]) -> None:
        sub = args[0].lower() if args else "status"
        if sub in ("sofort", "now"):
            self.trigger_bbs_sync()
        elif sub == "status":
            target = self._bbs_sync_target() or "-"
            rubrics = ", ".join(self.bbs_sync_rubrics()) or "-"
            sched_t = self._bbs_sync_time() or "off"
            self.system(self.mailbox_status_text(), "info")
            self.system(f"Target: {target} | Time: {sched_t} | Rubrics ({self.bbs_sync_ini_path().name}): {rubrics}", "info")
        else:
            self.system("Usage: :mb now | :mb sofort | :mb status", "warn")

    def cmd_mbtime(self, args: list[str]) -> None:
        if not args:
            cur = self._bbs_sync_time() or "off"
            self.system(f"Mailbox sync time: {cur} (set with :mbtime HH:MM, 00:00 = every 2 h, or :mbtime off)", "info")
            return
        val = args[0].strip().lower()
        if val in ("off", "aus", "none", "-"):
            self.cfg.set("bbs_sync", "time", "")
            self.cfg.save()
            self.sync_scheduler().on_schedule_changed(self._bbs_sync_target(), "")
            self.refresh_mailbox_status()
            self.system("Mailbox scheduled sync disabled (saved).", "ok")
            return
        parsed = parse_hhmm(val)
        if parsed is None:
            self.system("Invalid time. Use HH:MM (e.g. :mbtime 23:00, 00:00 = every 2 h) or :mbtime off.", "warn")
            return
        norm = f"{parsed[0]:02d}:{parsed[1]:02d}"
        self.cfg.set("bbs_sync", "time", norm)
        self.cfg.save()
        self.sync_scheduler().on_schedule_changed(self._bbs_sync_target(), norm)
        self.refresh_mailbox_status()
        if is_random_sync(norm):
            self.system("Mailbox sync set to 00:00 = every 2 hours at a random minute "
                        "(saved to gnos.ini).", "ok")
            return
        self.system(f"Mailbox sync time set to {norm} (saved to gnos.ini).", "ok")

    def trigger_bbs_sync(self) -> None:
        target = self._bbs_sync_target()
        if not target:
            self.system("Mailbox sync target is not configured ([bbs_sync] target).", "warn")
            return
        if self.simple_ui:
            self.system("Mailbox sync is only available over radio (not MeshCom).", "warn")
            return
        self.sync_scheduler().trigger_now()
        self.refresh_mailbox_status()
        self.system(f"Mailbox sync with {target} triggered.", "info")
        self._start_bbs_sync_thread(manual=True)

    def _tick_bbs_sync(self, now: float) -> None:
        target = self._bbs_sync_target()
        if not target or self.simple_ui:
            return
        sched = self.sync_scheduler()
        if sched.should_run(target, self._bbs_sync_time(), now):
            self._start_bbs_sync_thread(manual=False)

    def _start_bbs_sync_thread(self, manual: bool = False) -> None:
        with self._sync_lock:
            if self._sync_thread is not None and self._sync_thread.is_alive():
                return
            self.sync_scheduler().mark_started()
            self.refresh_mailbox_status()
            self._sync_thread = threading.Thread(
                target=self._run_bbs_sync_worker, args=(manual,), name="bbs-sync", daemon=True
            )
            self._sync_thread.start()

    def _run_bbs_sync_worker(self, manual: bool = False) -> None:
        target = self._bbs_sync_target()
        sched = self.sync_scheduler()
        win = self.mailbox_window()
        ok = False
        detail = "failed"
        try:
            from .. import blocklist
            if target and blocklist.is_blocked(self.cfg, target):
                self.log.info("bbsync: %s blocked - skipped", target)
                sched.mark_failed("blocked", self._bbs_sync_time())
                self.refresh_mailbox_status()
                return
            rubrics = self.bbs_sync_rubrics()
            if not rubrics and not manual and self.bbs_server_rubrics_path().is_file():
                sched.mark_success("no rubrics", self._bbs_sync_time())
                self.refresh_mailbox_status()
                return
            max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
            from ..imagesync import is_mercury_port
            heard = self._radio_candidates(target, max_age=max_age)
            candidates = [p for p in heard if not is_mercury_port(p)]
            if heard and not candidates:
                detail = "no sync over HF - connect manually"
                self.log.info("bbsync: %s only via HF - no sync (connect manually)", target)
                if win is not None:
                    win.add(f"No mailbox sync over HF - connect manually: c {target}", "warn")
                sched.mark_failed(detail, self._bbs_sync_time())
                self.refresh_mailbox_status()
                return
            if not candidates:
                detail = "not in MHeard"
                self.log.info("bbsync: %s not heard in MHeard - skipping call", target)
                if win is not None:
                    win.add(f"Sync skipped: {target} not heard in MHeard.", "warn")
                sched.mark_failed(detail, self._bbs_sync_time())
                self.refresh_mailbox_status()
                return
            port = candidates[0]
            # Eigener freier Platz wie bei der Mailzustellung; ein belegter Funk
            # ist kein Fehlversuch, dann gleich nochmal in ein paar Minuten.
            with self._reserved_slot(port) as index, self.port_context(port, index):
                busy = ""
                if port.link_mode == "none":
                    ok, detail = False, "no radio link"
                elif self._slot_with(target) is not None:
                    busy = f"already connected to {target}"
                elif self._port_has_purpose(port, "smtp") or self._mail_priority_pending():
                    busy = "SMTP active" if self._port_has_purpose(port, "smtp") else "mail waiting"
                elif not self._acquire_link("bbsync"):
                    busy = "link busy"
                else:
                    try:
                        ok, detail = self._sync_over_port(port, target, rubrics)
                    finally:
                        self._release_link("bbsync")
                if busy:
                    self.log.info("bbsync: %s - later again", busy)
                    sched.postpone(busy)
                    self.refresh_mailbox_status()
                    return
        except Exception as exc:
            self.log.exception("bbsync worker")
            ok, detail = False, str(exc)
        if ok:
            sched.mark_success(detail, self._bbs_sync_time())
            if win is not None:
                win.add(f"Sync with {target} complete ({detail}).", "ok")
        else:
            sched.mark_failed(detail, self._bbs_sync_time())
            if win is not None:
                win.add(f"Sync with {target} incomplete: {detail}.", "warn")
        self.refresh_mailbox_status()

    def _sync_over_port(self, port, target: str, rubrics: list[str]) -> tuple[bool, str]:
        """Anruf, Abgleich und vollstaendiger Abbau auf dem Platz des Kontexts."""
        self._sync_where = (port, self._ctx_slot(port))
        try:
            return self._sync_call(port, target, rubrics)
        finally:
            self._sync_client = None
            self._sync_where = None
            link = self.link
            was_up = bool(link and link.connected)
            # Erst freigeben, wenn die Verbindung wirklich weg ist: sonst gilt
            # ihr Ende als das eines Chats und der naechste Anruf findet den
            # Platz noch im Abbau.
            if link is not None and not self._link_down():
                link.disconnect()
                self._wait_link_down()
                if was_up:
                    self.disconnected_event.wait(2.0)

    def _sync_call(self, port, target: str, rubrics: list[str]) -> tuple[bool, str]:
        self._wait_dcd_or_report(port)
        self.call_aborted = False
        self.connected_event.clear()
        self.disconnected_event.clear()
        self._sync_hello_event.clear()
        self.peer_caps = set()
        if not self.link or not self.link.connect(target):
            return False, "connect failed"
        ctimeout = min(self.cfg.getint("smtp", "connect_timeout", 45), 60)
        if not self._wait_call(ctimeout) or not (self.link and self.link.connected):
            return False, "call aborted" if self.call_aborted else "connect timeout"

        # GNOS/1 HELLO mit bbsync-Faehigkeit senden
        hello = (
            f"GNOS/1 HELLO {self.cfg.local_call} "
            f"{self.cfg.get('station', 'hostname')} caps=zlib,fbin,box,bbsync,bbscheck,bbsdelta\n"
        )
        self.link.send_data(hello.encode("utf-8", "replace"))
        deadline = time.time() + 25.0
        while time.time() < deadline:
            if self._sync_hello_event.wait(0.2):
                break
            if self.disconnected_event.is_set() or not (self.link and self.link.connected):
                break
        if not self._sync_hello_event.is_set():
            return False, "no HELLO reply"
        if "bbsync" not in (self.peer_caps or set()):
            return False, "remote BBS does not support sync"

        io = _LinkIO(self, port, self._ctx_slot(port), self.link)
        client = SyncClientSession(
            self.box_store(), target, rubrics, io,
            max_attach_bytes=self._bbs_sync_max_attach(),
            max_age_days=self._bbs_sync_max_age_days(),
            fbin=("fbin" in self.peer_caps),
            bbscheck=("bbscheck" in (self.peer_caps or set())),
            bbsdelta=("bbsdelta" in (self.peer_caps or set())),
            log=lambda s: self.log.info("%s", s),
            server_rubrics_path=self.bbs_server_rubrics_path(),
        )
        self._sync_client = client
        try:
            return client.run()
        finally:
            self._sync_client = None
            client.close()

    def _sync_here(self):
        """Laufender Abgleich, wenn die Zeile von dessen Verbindung kommt."""
        where = self._sync_where
        if where is None:
            return None
        port = self._ctx_port()
        if port is not where[0] or self._ctx_slot(port) != where[1]:
            return None
        return self._sync_client

    def on_bbsync(self, peer: str, arg: str) -> None:
        client = self._sync_here()
        if client is not None:
            client.handle_line(arg)

    def on_bbsync_binary(self, key: str, offset: int, payload: bytes) -> None:
        client = self._sync_here()
        if client is not None:
            client.handle_bin(key, offset, payload)

    # -- Store and Forward (FBB/RLI) und Telnet 4719 ------------------------
    def bbs_users_ini_path(self) -> Path:
        return self.cfg.path.resolve().parent / "bbs_users.ini"

    def bbs_fwd_ini_path(self) -> Path:
        return self.cfg.path.resolve().parent / "bbs_fwd.ini"

    def bbs_users(self):
        from .users import BbsUsers
        if self._bbs_users is None:
            self._bbs_users = BbsUsers(self.bbs_users_ini_path())
        return self._bbs_users

    def _bbs_telnet_call(self, cfg=None, partner=None) -> str:
        """Rufzeichen fuer BBS-Telnet / HAMNET-S&F (nie fuer UKW-AX.25)."""
        if partner is not None and getattr(partner, "mycall", ""):
            return partner.mycall.strip().upper()
        val = self.cfg.get("bbs", "telnet_callsign", "").strip().upper()
        if val:
            return val
        if cfg is not None and getattr(cfg, "call", ""):
            return cfg.call.strip().upper()
        return self.cfg.bbs_call

    def _fwd_haddress(self, cfg=None) -> str:
        val = self.cfg.get("bbs", "haddress", "").strip()
        if val:
            return val
        if cfg is not None and cfg.haddress:
            return cfg.haddress
        return self.cfg.base_call

    def fwd_log(self):
        from .fwdlog import FwdLog
        if self._fwd_log is None:
            self._fwd_log = FwdLog(Path(self.cfg.bbs_data_dir) / "bbs_fwd.jsonl")
        return self._fwd_log

    def reload_fwd_scheduler(self) -> None:
        from .fbbfwd import FwdScheduler, load_fwd_config
        cfg = load_fwd_config(self.bbs_fwd_ini_path())
        with self._fwd_lock:
            sched = FwdScheduler()
            for p in cfg.partners:
                if p.enabled:
                    sched.set_schedule(p.call, p.schedule)
            self._fwd_scheduler = sched

    def fwd_next_run(self, partner: str) -> float:
        with self._fwd_lock:
            if self._fwd_scheduler is None:
                return 0.0
            return float(self._fwd_scheduler._next.get(partner, 0.0) or 0.0)

    def _on_fwd_stored(self, msg, rubric: str) -> None:
        text = f"{msg.creator} -> {rubric} #{msg.no}: {msg.title}"
        self._log_monitor("SYS", None, error=f"BBS fwd: {msg.creator} -> {rubric} #{msg.no}")
        try:
            self.fwd_log().append("-", "ok", text)
        except Exception:
            pass
        with self._input_lock:
            self._on_local_box_changed()

    def _find_fwd_partner(self, call: str, create_fallback: bool = False):
        from .fbbfwd import FwdPartner, load_fwd_config
        cfg = load_fwd_config(self.bbs_fwd_ini_path())
        norm = (call or "").strip().upper()
        base = base_call(norm)
        for p in cfg.partners:
            if p.call.upper() == norm or base_call(p.call) == base:
                return p, cfg
        if create_fallback:
            return FwdPartner(call=norm), cfg
        return None, cfg

    def _deliver_sf_private_mail(self, sender: str, recipient: str, title: str, body: str,
                                 partner_call: str = "") -> str:
        """Persoenliche HAMNET-S&F-Nachricht ins GNOS-Postfach zustellen."""
        peer = (partner_call or "").strip().upper()
        # Gateway-Betreff ueber S&F: nur annehmen, wenn der Absender dasselbe
        # Grundrufzeichen wie der Forward-Partner hat (B2).  Ohne Partner
        # (aeltere Aufrufer/Tests) keine Pruefung.
        if (peer and getattr(self, "mailgw", None) is not None
                and gateway_subject(title) and not gateway_sender_ok(sender, peer)):
            self.log.warning("mailgw: [GATEWAY] mail from %s delivered by %s refused "
                             "(sender mismatch)", sender, peer)
            self.mail_status(f"BBS fwd: private mail from {sender} (via {peer}) refused: "
                             f"sender does not match station.", "warn")
            return "sender does not match station"
        try:
            to = base_call(recipient).upper()
            from .users import valid_call as _valid_call
            if not _valid_call(to):
                self.log.warning("BBS fwd: private mail from %s to invalid recipient %s refused",
                                 sender, to)
                return "invalid recipient"
            if to in self._own_bases():
                msg = self.store.store_incoming(sender, to, title, body, origin="hamnet_bbs")
                self.new_mail_status(
                    f"NEW MAIL #{msg.id}: mail from {sender} (HAMNET BBS): {title}", "ok"
                )
                self.notify(f"New mail from {sender}")
                self.sound("mail")
            else:
                msg = self.store.queue_outgoing(sender, to, title, body)
                self.mail_status(
                    f"Mail #{msg.id} from {sender} to {to} handed over by HAMNET BBS.", "ok"
                )
                if self.running:
                    self._retry_soon(1.0)
            self.log.info("BBS fwd: private mail #%d from %s to %s -> GNOS Postfach", msg.id, sender, to)
            return ""
        except Exception:
            self.log.exception("BBS fwd: private mail deliver failed")
            return "delivery failed"

    def _can_route_private_bbs(self, dest_bbs: str, exclude_partner: str = "") -> bool:
        from .fbbfwd import load_fwd_config
        cfg = load_fwd_config(self.bbs_fwd_ini_path())
        ex = (exclude_partner or "").strip().upper()
        return any(p.enabled and p.call.upper() != ex for p in cfg.partners)

    def _handover_mail_to_bbs_sf(self, msgs, recipient: str, bbs_dest: str) -> bool:
        """Leitet eine GNOS-Mail an ``CALL@DB0SEP``/``CALL@BBS`` in den HAMNET-S&F."""
        from .fbbfwd import _is_own_bbs, load_fwd_config
        if not self.cfg.bbs_enabled:
            return False
        fwd_cfg = load_fwd_config(self.bbs_fwd_ini_path())
        enabled_partners = [p for p in fwd_cfg.partners if p.enabled]
        if not enabled_partners:
            return False
        own_call = self._bbs_telnet_call(fwd_cfg)
        haddr = self._fwd_haddress(fwd_cfg)
        store = self.box_store()
        dest = (bbs_dest or "").strip().lstrip("@").upper()
        if not dest or _is_own_bbs(dest, own_call, haddr):
            known = store.get_mybbs(recipient) if hasattr(store, "get_mybbs") else None
            if known and not _is_own_bbs(known, own_call, haddr):
                dest = known
            else:
                dest = enabled_partners[0].call.split("-")[0].upper()
        for m in msgs:
            pid = store.queue_private_fwd(
                m.from_call, recipient, dest, m.subject, m.body
            )
            self.store.mark_sent(m.id)
            self.mail_status(
                f"Mail #{m.id} from {m.from_call} to {recipient}@{dest} queued for HAMNET S&F (#{pid}).",
                "ok",
            )
            self.log.info(
                "BBS fwd: mail #%d from %s to %s@%s queued for S&F (priv #%d)",
                m.id, m.from_call, recipient, dest, pid,
            )
        self.kick_bbs_fwd()
        return True

    def kick_bbs_fwd(self) -> None:
        """Startet aktivierte HAMNET-S&F-Partner nach neu eingereihter Mail."""
        if not self.cfg.bbs_enabled or self._fwd_scheduler is None:
            return
        from .fbbfwd import load_fwd_config
        cfg = load_fwd_config(self.bbs_fwd_ini_path())
        for p in cfg.partners:
            if p.enabled:
                self._start_fwd_partner(p, cfg)

    def _make_ax25_fwd_factory(self):
        from .. import __version__
        from .fbbfwd import FbbForwardSession

        def _factory(peer_call: str, link):
            partner, cfg = self._find_fwd_partner(peer_call, create_fallback=False)
            if partner is None or not partner.enabled:
                return None
            return FbbForwardSession(
                store=self.box_store(),
                partner=partner,
                own_call=self.cfg.bbs_call,
                haddress=self._fwd_haddress(cfg),
                role="in",
                send_line=lambda s: link.send((s + "\r\n").encode("latin-1", "replace")),
                send_raw=link.send,
                on_store=self._on_fwd_stored,
                private_deliver=lambda s, r, t, b: self._deliver_sf_private_mail(s, r, t, b, partner.call),
                can_route_private=self._can_route_private_bbs,
                log=lambda s: self.log.info("%s", s),
                version=__version__,
            )

        return _factory

    def _fwd_logger(self, partner_call: str):
        def _log(text: str) -> None:
            self.log.info("%s", text)
            try:
                low = text.lower()
                kind = "error" if ("error" in low or "failed" in low or "***" in low or "dropped" in low or "fs e" in low) else (
                    "ok" if "ok" in low else "info"
                )
                self.fwd_log().append(partner_call, kind, text)
            except Exception:
                pass
        return _log

    def _handle_telnet_fwd(self, call: str, ch, first_line: str) -> None:
        from .. import __version__
        from .fbbfwd import FbbForwardSession

        partner, cfg = self._find_fwd_partner(call, create_fallback=False)
        if partner is None or not partner.enabled:
            ch.send_line("*** forward not configured")
            self.log.info(
                "BBS telnet: forward login by %s without partner in bbs_fwd.ini - refused",
                call,
            )
            ch.close()
            return
        sess = FbbForwardSession(
            store=self.box_store(),
            partner=partner,
            own_call=self._bbs_telnet_call(cfg, partner),
            haddress=self._fwd_haddress(cfg),
            role="in",
            transport=ch,
            on_store=self._on_fwd_stored,
            private_deliver=lambda s, r, t, b: self._deliver_sf_private_mail(s, r, t, b, partner.call),
            can_route_private=self._can_route_private_bbs,
            log=self._fwd_logger(partner.call),
            version=__version__,
            send_greeting=False,
        )
        sess.feed_line(first_line)
        stop_ev = getattr(self, "_stop", None)
        while not sess.finished and not ch.closed and not (stop_ev.is_set() if hasattr(stop_ev, "is_set") else bool(stop_ev)):
            line = ch.read_line(300.0, preserve_ctrl_z=True)
            if line is None:
                break
            sess.feed_line(line)

    def _init_bbs_fwd_startup(self) -> None:
        from .fbbfwd import FwdScheduler, load_fwd_config
        from .telnet_bbs import BbsTelnetServer
        from .. import __version__

        try:
            cfg = load_fwd_config(self.bbs_fwd_ini_path())
            with self._fwd_lock:
                sched = FwdScheduler()
                for p in cfg.partners:
                    if p.enabled:
                        sched.set_schedule(p.call, p.schedule)
                self._fwd_scheduler = sched
            tport = self.cfg.getint("bbs", "telnet_port", 0)
            if self.cfg.bbs_enabled and tport > 0:
                host = self.cfg.get("bbs", "telnet_host", "0.0.0.0").strip() or "0.0.0.0"
                srv = BbsTelnetServer(
                    host=host,
                    port=tport,
                    mycall=self._bbs_telnet_call(cfg),
                    store=self.box_store(),
                    users=self.bbs_users(),
                    limits=self._box_limits("vhf"),
                    log=lambda s: self.log.info("%s", s),
                    monitor=lambda s: self._log_monitor("SYS", None, error=s),
                    forward_handler=self._handle_telnet_fwd,
                    private_check=self._box_private_check,
                    private_mail=self._box_private_mail,
                    internet=self,
                    on_store_changed=self._on_local_box_changed,
                    version=__version__,
                )
                if srv.start():
                    self._bbs_telnet = srv
        except Exception:
            self.log.exception("bbs fwd startup")

    def _stop_bbs_telnet(self) -> None:
        srv, self._bbs_telnet = self._bbs_telnet, None
        if srv is not None:
            srv.stop()

    def _start_fwd_partner(self, partner, cfg) -> bool:
        from .. import __version__
        from .fbbfwd import run_telnet_forward

        key = partner.call.upper()
        with self._fwd_lock:
            if key in self._fwd_running:
                return False
            self._fwd_running.add(key)

        def _worker():
            try:
                if (partner.path or "").strip().lower().startswith("telnet:"):
                    ok, msg = run_telnet_forward(
                        store=self.box_store(),
                        partner=partner,
                        own_call=self._bbs_telnet_call(cfg, partner),
                        haddress=self._fwd_haddress(cfg),
                        version=__version__,
                        on_store=self._on_fwd_stored,
                        private_deliver=lambda s, r, t, b: self._deliver_sf_private_mail(s, r, t, b, partner.call),
                        log=self._fwd_logger(partner.call),
                    )
                    self.log.info("BBS fwd %s: %s (%s)", partner.call, "ok" if ok else "failed", msg)
                    try:
                        self.fwd_log().append(partner.call, "ok" if ok else "error", f"BBS fwd {partner.call}: {'ok' if ok else 'failed'} ({msg})")
                    except Exception:
                        pass
                    if not ok:
                        self._log_monitor("SYS", None, error=f"BBS fwd {partner.call}: {msg}")
                else:
                    self.log.info("BBS fwd %s: unsupported path %r", partner.call, partner.path)
            except Exception as exc:
                self.log.exception("BBS fwd %s error: %s", partner.call, exc)
            finally:
                with self._fwd_lock:
                    self._fwd_running.discard(key)
                    if self._fwd_scheduler is not None:
                        self._fwd_scheduler.mark_done(partner.call)

        threading.Thread(target=_worker, name=f"bbs-fwd-{key}", daemon=True).start()
        return True

    def _tick_bbs_fwd(self, now: float) -> None:
        if not self.cfg.bbs_enabled or self._fwd_scheduler is None:
            return
        with self._fwd_lock:
            due = self._fwd_scheduler.due(now)
        if not due:
            return
        from .fbbfwd import load_fwd_config
        cfg = load_fwd_config(self.bbs_fwd_ini_path())
        by_call = {p.call.upper(): p for p in cfg.partners if p.enabled}
        for call in due:
            p = by_call.get(call.upper())
            if p is not None:
                self._start_fwd_partner(p, cfg)

    def cmd_bbsfwd(self, args: list[str]) -> None:
        from .fbbfwd import load_fwd_config
        sub = args[0].lower() if args else "status"
        cfg = load_fwd_config(self.bbs_fwd_ini_path())
        if sub in ("", "status"):
            srv = self._bbs_telnet
            tstate = f"listening on {srv.host}:{srv.bound_port} ({srv.active_count()} client(s))" if srv else "off"
            self.system(f"BBS telnet: {tstate}", "info")
            if not cfg.partners:
                self.system("BBS forward: no partners configured (bbs_fwd.ini).", "info")
                return
            for p in cfg.partners:
                st = "enabled" if p.enabled else "disabled"
                self.system(f"  {p.call}: {p.path} ({st}, schedule={p.schedule or '6h'})", "info")
            return
        if sub in ("now", "sofort"):
            target = args[1].strip().upper() if len(args) > 1 else ""
            started = 0
            for p in cfg.partners:
                if not p.enabled:
                    continue
                if target and p.call.upper() != target:
                    continue
                if self._start_fwd_partner(p, cfg):
                    started += 1
            if started:
                self.system(f"BBS forward started for {started} partner(s).", "ok")
            else:
                self.system("BBS forward: no matching enabled partner.", "warn")
            return
        self.system("Usage: bbsfwd [status|now [partner]]", "warn")

    def cmd_bbsuser(self, args: list[str]) -> None:
        sub = args[0].lower() if args else "list"
        users = self.bbs_users()
        if sub == "list":
            items = users.list_users()
            if not items:
                self.system("BBS users: none (bbs_users.ini).", "info")
                return
            for u in items:
                self.system(f"  {u.call:<12} {u.role}", "info")
            return
        if sub == "del" and len(args) >= 2:
            ok, msg = users.delete_user(args[1])
            self.system(f"BBS user: {msg}", "ok" if ok else "warn")
            return
        if sub in ("add", "passwd") and len(args) >= 2:
            if getattr(self._local, "web_win", None) is not None:
                self.system("bbsuser add/passwd only at the console (hidden input).", "warn")
                return
            role = args[2].lower() if (sub == "add" and len(args) >= 3) else "user"
            self._bbs_pw = {
                "op": sub,
                "call": args[1].strip().upper(),
                "role": role,
                "stage": 1,
                "first": "",
                "win": self.win,
            }
            self.system(f"Set password for {self._bbs_pw['call']} (at least 8 chars, hidden; Ctrl-C cancels).", "info")
            return
        self.system("Usage: bbsuser list | add <CALL> [user|forward] | passwd <CALL> | del <CALL>", "warn")

    def bbs_pw_active(self) -> bool:
        pw = self._bbs_pw
        return pw is not None and pw.get("win") is self.win

    def bbs_pw_prompt(self) -> str:
        return "BBS password> " if (self._bbs_pw or {}).get("stage") == 1 else "Repeat password> "

    def bbs_pw_cancel(self) -> bool:
        if self._bbs_pw is None:
            return False
        self._bbs_pw = None
        self.system("BBS password entry cancelled.", "warn")
        return True

    def bbs_pw_input(self, line: str) -> None:
        pw = self._bbs_pw
        if pw is None:
            return
        if pw["stage"] == 1:
            from ..web.auth import password_problem
            prob = password_problem(line)
            if prob:
                self.system(f"Password invalid: {prob}.", "warn")
                return
            pw["first"] = line
            pw["stage"] = 2
            return
        self._bbs_pw = None
        if line != pw["first"]:
            self.system("Passwords do not match - unchanged.", "warn")
            return
        users = self.bbs_users()
        if pw["op"] == "add":
            ok, msg = users.add_user(pw["call"], line, role=pw["role"])
        else:
            ok, msg = users.set_password(pw["call"], line)
        self.system(f"BBS user: {msg}", "ok" if ok else "warn")
