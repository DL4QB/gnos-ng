"""Funkanbindung einer Mailbox-Sitzung: Zeilen, GNOS/1-Protokoll, Dateien.

Fremde Terminals bekommen reine Textzeilen mit CR und nie Binaerdaten.  Ein
gnos-Client meldet sich nach dem Anruf von selbst mit ``GNOS/1 HELLO``; erst
dann sendet die Box GNOS/1-Zeilen (unsichtbarer Handshake).  Jede Textzeile an
gnos geht als ``GNOS/1 CHAT``, damit Nachrichteninhalte nie als Protokoll
gelesen werden.

``link`` bietet ``send(bytes) -> bool``, ``connected()``, ``pending()``
(noch nicht bestaetigte Rahmen bzw. Bytes) und ``disconnect()``.
"""

from __future__ import annotations

import math
import queue
import re
import shutil
import threading
import time
import uuid
import zlib
from pathlib import Path
from typing import Callable, Optional

from ..files import FileReceiver, FileSender, ack_line, parse_ack_phase
from . import texts
from .session import BoxLimits, BoxSession
from .store import BoxStore

BOX_CAPS = "caps=zlib,fbin,mailbox,bbsync,bcsync,meshsync,imgsync,imgcheck,imgdelta,bbscheck,bbsdelta"
HELLO_WAIT = 15.0         # s auf das HELLO eines gnos-Clients vor der Begruessung (T1 ~11 s bei 2400 Bd)
HELLO_WAIT_HF = 60.0      # s auf das HELLO eines gnos-Clients ueber Kurzwelle (Mercury)
HF_SYNC_IDLE = 2400.0     # s Funkstille im Rubrik-Abgleich ueber Kurzwelle
CLOSE_WAIT = 180.0        # s auf das Ende der Ausgabe vor dem DISC
SYNC_MAX_RUN = 40 * 60    # s hoechstens fuer einen laufenden Abgleich (40 min)
MAX_LINE = 1024
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: str) -> str:
    """Steuerzeichen entfernen (keine Terminal-Folgen an Gegenstellen)."""
    return _CONTROL.sub("", text)


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


NO_INTERNET = "Internet-Mail ist an dieser Station nicht eingerichtet."


class InternetIO:
    """``mi`` in der Mailbox: Weitergabe an das Internet-Mail-Gateway der App
    (``MailGatewayMixin``); ohne App bzw. Gateway nur ein Hinweis."""

    _internet_app = None

    def internet_check(self, call: str, to: str, sysop: bool) -> str:
        app = self._internet_app
        return app.mailgw_box_check(call, to, sysop) if app else NO_INTERNET

    def internet_mail(self, call: str, to: str, title: str, body: str,
                      sysop: bool) -> tuple[bool, str]:
        app = self._internet_app
        if not app:
            return False, NO_INTERNET
        res = app.mailgw_box_mail(call, to, title, body, sysop)
        return res.ok, res.message(True)

    def internet_command(self, call: str, arg: str, sysop: bool) -> list:
        app = self._internet_app
        return app.mailgw_box_command(call, arg, sysop) if app else [NO_INTERNET]


class BoxConnection(InternetIO):
    """Eine Funkverbindung zur Mailbox (zugleich das ``io`` der Sitzung)."""

    def __init__(self, store: BoxStore, call: str, limits: BoxLimits, link,
                 check_call: Callable, private_check: Callable,
                 private_mail: Callable, log: Callable[[str], None],
                 rate: float = 60.0, chunk_size: int = 200,
                 file_timeout: float = 900.0, hello_wait: float = HELLO_WAIT,
                 now: Optional[float] = None,
                 sync_attach: int = 30 * 1024, internet=None,
                 broadcasts: Optional[Callable[[float], list]] = None,
                 mesh_live: Optional[Callable] = None,
                 fwd_factory: Optional[Callable] = None,
                 imgsync: Optional[Callable] = None,
                 mheard_export: Optional[Callable[[float], list]] = None) -> None:
        self._internet_app = internet
        self._broadcasts = broadcasts       # Broadcast-Abgleich (bcsync)
        self._bcsync = False
        self._mheard_export = mheard_export  # MHeard-Abgleich (mhsync)
        self._mhsync = False
        self._mesh_live = mesh_live         # Mesh-Live-Abgleich (meshsync)
        self._meshsync = False
        self._imgsync = imgsync             # Bild-Pinnwand (imgsync)
        self._imgsync_enabled = False
        self._img_bin = None
        self._fwd_factory = fwd_factory     # Store & Forward (FBB/RLI)
        self._fwd_session = None
        self.link = link
        self.sync_attach = max(0, sync_attach)
        self.limits = limits
        self._check_call = check_call
        self._private_check = private_check
        self._private_mail = private_mail
        self._log = log
        self.rate = max(1.0, rate)
        self.chunk_size = chunk_size
        self.file_timeout = file_timeout
        self.hello_wait = hello_wait
        self.started = time.time() if now is None else now
        self.call = call.upper()
        self.gnos = False
        self.peer_caps: set[str] = set()
        self.greeted = False
        self.closing = 0.0
        self.dead = False
        self.lock = threading.RLock()
        self._buf = b""
        self._skip_lf = False
        self._bin: Optional[list] = None         # [tid, seq, rest, daten]
        self._sync_bin: Optional[list] = None    # [key, offset, rest, daten]
        self._sync_server = None
        self._upload: Optional[FileReceiver] = None
        self._upload_tid = ""
        self._upload_dir: Optional[Path] = None
        self._acks: dict[str, "queue.Queue"] = {}
        self.store = store
        self.session = BoxSession(store, call, limits, self)

    # -- io der Sitzung ----------------------------------------------------
    def send(self, lines) -> None:
        if self.dead:
            return
        if self.gnos:
            data = "".join(f"GNOS/1 CHAT {clean(l)}\n" for l in lines)
        else:
            data = "".join(f"{clean(l)}\r" for l in lines)
        self.link.send(data.encode("utf-8", "replace"))

    def disconnect(self) -> None:
        if not self.closing:
            self.closing = time.time()

    def log(self, text: str) -> None:
        self._log(text)

    def can_download(self) -> bool:
        return self.gnos

    def can_upload(self) -> bool:
        return self.gnos and "box" in self.peer_caps

    def check_call(self, call: str) -> str:
        return self._check_call(call)

    def private_check(self, sender: str, title: str, body: str) -> str:
        return self._private_check(sender, title, body)

    def private_mail(self, sender: str, to: str, title: str, body: str) -> str:
        return self._private_mail(sender, to, title, body)

    def describe_transfer(self, path: Path) -> str:
        data = Path(path).read_bytes()
        packed = len(zlib.compress(data, 9))
        seconds = packed / self.rate
        duration = (f"ca. {max(1, round(seconds))} s" if seconds < 90
                    else f"ca. {round(seconds / 60)} Min.")
        return (f"{texts.size(len(data))} ({texts.size(packed)} komprimiert), "
                f"{duration}.")

    def request_upload(self, max_bytes: int) -> None:
        self._close_upload()
        self.link.send(f"GNOS/1 UPLOADREQ {max_bytes}\n".encode())

    def start_download(self, path: Path, name: str) -> bool:
        sender = FileSender(Path(path), max_size=max(self.limits.max_attach, 1 << 24),
                            chunk_size=self.chunk_size, compress=True)
        try:
            sender.prepare()
        except Exception as exc:
            self.log(f"mailbox: download of {name} not possible: {exc}")
            return False
        sender.filename = name
        sender.binary = "fbin" in self.peer_caps
        acks: "queue.Queue" = queue.Queue()
        self._acks[sender.transfer_id] = acks
        threading.Thread(target=self._download_worker, args=(sender, acks),
                         name="mailbox-download", daemon=True).start()
        return True

    # -- Download --------------------------------------------------------------
    def _alive(self) -> bool:
        return not self.dead and not self.closing and self.link.connected()

    def _wait_ack(self, acks, want_end: bool) -> str:
        """Auf die Bestaetigung warten; "" = ok, sonst Fehlertext."""
        deadline = time.time() + self.file_timeout
        while time.time() < deadline:
            if not self._alive():
                return "Verbindung beendet"
            try:
                ok, message, phase = acks.get(timeout=0.2)
            except queue.Empty:
                if self.link.pending():
                    self.session.touch()
                continue
            if not ok:
                return message or "Gegenstelle lehnt ab"
            if want_end and phase == "START":
                continue
            return ""
        return "keine Bestaetigung"

    def _download_worker(self, sender: FileSender, acks) -> None:
        error = ""
        try:
            self.link.send((sender.start_line() + "\n").encode())
            error = self._wait_ack(acks, False)
            if not error:
                for _seq, frame in sender.iter_frames():
                    while self._alive() and self.link.pending() > 12:
                        time.sleep(0.05)
                    if not self._alive() or not self.link.send(frame):
                        error = "Verbindung beendet"
                        break
                    self.session.touch()
                    if not acks.empty():
                        ok, message, _phase = acks.get()
                        if not ok:
                            error = message or "Gegenstelle bricht ab"
                            break
            if not error:
                self.link.send((sender.end_line() + "\n").encode())
                error = self._wait_ack(acks, True)
        except Exception as exc:                         # nie den Thread verlieren
            error = str(exc)
        self._acks.pop(sender.transfer_id, None)
        self.log(f"mailbox: download {sender.filename} ({sender.size} B) by {self.call}: "
                 f"{error or 'ok'}")
        with self.lock:
            if not self.dead:
                self.session.download_done(not error, error)

    # -- Upload ------------------------------------------------------------------
    def _close_upload(self) -> None:
        if self._upload is not None:
            try:
                self._upload.abort_all()
            except Exception:
                pass
        self._upload, self._upload_tid = None, ""
        if self._upload_dir is not None:
            shutil.rmtree(self._upload_dir, ignore_errors=True)
            self._upload_dir = None

    def _ack(self, tid: str, ok: bool, message: str = "", phase=None) -> None:
        self.link.send((ack_line(tid, ok, message, phase) + "\n").encode())

    def _upload_error(self, tid: str, reason: str) -> None:
        self._ack(tid, False, reason)
        self._close_upload()
        self.session.upload_failed(reason)

    def _file_start(self, arg: str) -> None:
        parsed = FileReceiver.parse_start(arg)
        if not parsed:
            return
        tid, size, _sha, name = parsed
        if self.session.state != "upload":
            self._ack(tid, False, "no upload requested")
            return
        if size > self.limits.max_attach:
            self._upload_error(tid, f"Datei zu gross ({texts.size(size)}, max. "
                                    f"{texts.size(self.limits.max_attach)})")
            return
        if self._upload_tid == tid:                       # Kopf wiederholt
            self._ack(tid, True, name, "START")
            return
        self._close_upload()
        self._upload_dir = self.store.incoming / uuid.uuid4().hex
        # etwas Luft: der zlib-Strom kann minimal groesser sein als die Datei
        self._upload = FileReceiver(self._upload_dir,
                                    max_size=self.limits.max_attach + 4096)
        ok, message = self._upload.start(arg)
        if not ok:
            self._upload_error(tid, message)
            return
        self._upload_tid = tid
        self.session.touch()
        self._ack(tid, True, message, "START")

    def _upload_cancelled(self, tid: str) -> bool:
        """Benutzer hat den Upload verworfen: Rest ablehnen (Review 28.11.:
        sonst bestaetigte die Box den Empfang und speicherte nichts)."""
        if self.session.state == "upload":
            return False
        self._ack(tid, False, "abgebrochen")
        self._close_upload()
        return True

    def _chunk(self, tid: str, store: Callable) -> None:
        if self._upload is None or tid != self._upload_tid:
            return
        if self._upload_cancelled(tid):
            return
        ok, message = store(self._upload)
        if not ok:
            self._upload_error(tid, message)
        else:
            self.session.touch()

    def _file_end(self, tid: str) -> None:
        if self._upload is None or tid != self._upload_tid:
            return
        if self._upload_cancelled(tid):
            return
        ok, message = self._upload.finish(tid)
        if not ok:
            self._upload_error(tid, message)
            return
        self._ack(tid, True, "gespeichert", "END")
        path = Path(message)
        self.log(f"mailbox: upload {path.name} ({path.stat().st_size} B) by "
                 f"{self.call}: ok")
        self.session.upload_done(path, path.name)
        self._close_upload()

    # -- Eingang ------------------------------------------------------------------
    def feed(self, data: bytes) -> None:
        with self.lock:
            if self.dead or self.closing:
                return
            self._buf += data
            self._process()

    def _process(self) -> None:
        while self._buf and not self.dead and not self.closing:
            if self._sync_bin is not None:
                key, off, need, got = self._sync_bin
                take, self._buf = self._buf[:need], self._buf[need:]
                got += take
                need -= len(take)
                if need > 0:
                    self._sync_bin = [key, off, need, got]
                    return
                self._sync_bin = None
                if self._sync_server is not None:
                    self._sync_server.handle_bin(key, off, got)
                continue
            if self._img_bin is not None:
                key, off, need, got = self._img_bin
                take, self._buf = self._buf[:need], self._buf[need:]
                got += take
                need -= len(take)
                if need > 0:
                    self._img_bin = [key, off, need, got]
                    return
                self._img_bin = None
                if self._imgsync is not None:
                    self._imgsync(self, f"BIN {key} {off}", raw=got)
                continue
            if self._bin is not None:
                tid, seq, need, got = self._bin
                take, self._buf = self._buf[:need], self._buf[need:]
                got += take
                need -= len(take)
                if need > 0:
                    self._bin = [tid, seq, need, got]
                    return
                self._bin = None
                self._chunk(tid, lambda r, s=seq, d=got: r.data_raw(tid, s, d))
                continue
            if self._skip_lf:
                self._skip_lf = False
                if self._buf[:1] == b"\n":
                    self._buf = self._buf[1:]
                    continue
            ends = [i for i in (self._buf.find(b"\r"), self._buf.find(b"\n"),
                                self._buf.find(b"\x1a")) if i >= 0]
            if not ends:
                if len(self._buf) > MAX_LINE * 8:
                    self._buf = b""
                return
            end = min(ends)
            mark = self._buf[end:end + 1]
            line, self._buf = self._buf[:end], self._buf[end + 1:]
            if mark == b"\r":
                self._skip_lf = True
            elif mark == b"\x1a":
                line += b"\x1a"
                if self._buf[:1] == b"\r":
                    self._buf, self._skip_lf = self._buf[1:], True
                elif self._buf[:1] == b"\n":
                    self._buf = self._buf[1:]
            self._line(line)

    def _line(self, raw: bytes) -> None:
        if raw.startswith(b"GNOS/1 "):
            self._protocol(raw[7:])
            return
        text = decode(raw)[:MAX_LINE]
        if self._fwd_session is not None:
            self._fwd_session.feed_line(text)
            if self._fwd_session.finished:
                self.closing = time.time()
            return
        if not self.greeted and self._fwd_factory is not None:
            from .fbbfwd import parse_sid
            if parse_sid(text) is not None:
                sess = self._fwd_factory(self.call, self.link)
                if sess is not None:
                    self.greeted = True
                    self._fwd_session = sess
                    self._fwd_session.feed_line(text)
                    if self._fwd_session.finished:
                        self.closing = time.time()
                    return
        self._greet()
        self.session.line(text)

    def _protocol(self, raw: bytes) -> None:
        cmd, _, rest = raw.partition(b" ")
        cmd = cmd.upper()
        arg = decode(rest)
        if cmd == b"HELLO":
            if self.gnos:
                return
            for word in arg.split():
                if word.lower().startswith("caps="):
                    self.peer_caps = {c for c in word[5:].lower().split(",") if c}
            self.gnos = True
            self._log(f"mailbox: HELLO from {self.call} "
                      f"(caps={','.join(sorted(self.peer_caps)) or '-'})")
            caps = BOX_CAPS if self._mheard_export is None else f"{BOX_CAPS},mhsync"
            self.link.send(f"GNOS/1 HELLO {self.limits.callsign} mailbox "
                           f"{caps}\n".encode())
            if "bbsync" in self.peer_caps and getattr(self, "band", "") == "hf":
                # Kein Rubrik-Abgleich ueber Kurzwelle (nur Handverbindung)
                self.greeted = True
                self._log(f"bbsync: {self.call} refused - not over HF")
                self.closing = time.time()
                return
            if "bbsync" in self.peer_caps and self._sync_server is None:
                from .sync import SyncServerSession
                self.greeted = True
                limit = min(self.limits.max_attach or self.sync_attach,
                            self.sync_attach)
                self._sync_server = SyncServerSession(
                    self.store, self.call, self.link,
                    max_attach_bytes=limit,
                    fbin=("fbin" in self.peer_caps),
                    bbsdelta=("bbsdelta" in self.peer_caps),
                    log=self._log,
                    own_call=self.limits.callsign,
                )
                return
            if ("bcsync" in self.peer_caps or "meshsync" in self.peer_caps
                    or "imgsync" in self.peer_caps or "mhsync" in self.peer_caps):
                # Nur Broadcast-/Mesh-Live-/Bilder-/MHeard-Abgleich: keine Begruessung, keine Sitzung
                self.greeted = True
                self._bcsync = "bcsync" in self.peer_caps
                self._meshsync = "meshsync" in self.peer_caps
                self._imgsync_enabled = "imgsync" in self.peer_caps
                self._mhsync = "mhsync" in self.peer_caps
                return
            self._greet()
        elif cmd == b"BCSYNC":
            if self._bcsync:
                self._bcsync_line(arg)
        elif cmd == b"MHSYNC":
            if self._mhsync:
                self._mhsync_line(arg)
        elif cmd == b"MESHSYNC":
            if self._meshsync:
                self._meshsync_line(arg)
        elif cmd == b"IMGSYNC":
            if self._imgsync_enabled and getattr(self, "band", "") == "hf":
                if not self.closing:
                    self.link.send(b"GNOS/1 IMGSYNC ERR no_media_on_hf\n")
                    self._log(f"imgsync: {self.call} refused - no media over HF")
                    self.closing = time.time()
                return
            if self._imgsync_enabled and self._imgsync is not None:
                if arg.upper().startswith("BIN "):
                    parts = arg[4:].split()
                    try:
                        key, off, n = parts[0], int(parts[1]), int(parts[2])
                    except (IndexError, ValueError):
                        return
                    if 0 < n <= 65536:
                        self._img_bin = [key, off, n, b""]
                else:
                    self._enable_sync_retry()
                    self._imgsync(self, arg)
        elif cmd == b"BBSYNC":
            if self._sync_server is None:
                return
            self._enable_sync_retry()
            if arg.upper().startswith("BIN "):
                parts = arg[4:].split()
                try:
                    key, off, n = parts[0], int(parts[1]), int(parts[2])
                except (IndexError, ValueError):
                    return
                if 0 < n <= 65536:
                    self._sync_bin = [key, off, n, b""]
            else:
                self._sync_server.handle_line(arg)
        elif cmd == b"CHAT":
            self._greet()
            self.session.line(arg[:MAX_LINE])
        elif cmd == b"FILE":
            self._file_start(arg)
        elif cmd == b"FDATA":
            tid = arg.split()[0] if arg.split() else ""
            self._chunk(tid, lambda r: r.data(arg))
        elif cmd == b"FBIN":
            parts = arg.split()
            try:
                tid, seq, n = parts[0], int(parts[1]), int(parts[2])
            except (IndexError, ValueError):
                return
            if 0 < n <= 65536:
                self._bin = [tid, seq, n, b""]
        elif cmd == b"FEND":
            self._file_end(arg.strip())
        elif cmd == b"FACK":
            parsed = parse_ack_phase(arg)
            if not parsed:
                return
            tid, ok, message, phase = parsed
            if tid in self._acks:
                self._acks[tid].put((ok, message, phase))
            elif not ok and tid == self._upload_tid and tid:
                self._close_upload()
                self.session.upload_failed(message or "abgebrochen")
        elif cmd == b"PING":
            self.link.send(f"GNOS/1 PONG {arg.strip()}\n".encode())

    def _bcsync_line(self, arg: str) -> None:
        """``BCSYNC GET <seit>``: Broadcasts als zlib-JSON in Teilen."""
        from ..bcsync import encode_parts
        words = arg.split()
        verb = words[0].upper() if words else ""
        if verb == "OK":
            self._log(f"bcsync: {self.call} done ({' '.join(words[1:2]) or '?'} new)")
            self.closing = time.time()
            return
        if verb != "GET":
            return
        self._enable_sync_retry()
        try:
            since = float(words[1])
        except (IndexError, ValueError):
            since = time.time() - 86400
        since = max(since, time.time() - 7 * 86400)
        if self._broadcasts is None:
            self.link.send(b"GNOS/1 BCSYNC ERR not available\n")
            return
        items = self._broadcasts(since)
        if getattr(self, "band", "") == "hf":
            from ..bcsync import HF_ITEMS
            items = items[-HF_ITEMS:]
        parts = encode_parts(items)
        n = len(parts)
        for i, part in enumerate(parts, 1):
            self.link.send(f"GNOS/1 BCSYNC PART {i} {n} {part}\n".encode("ascii"))
        self.link.send(f"GNOS/1 BCSYNC END {n} {len(items)}\n".encode("ascii"))
        self._log(f"bcsync: {len(items)} broadcast(s) to {self.call}")

    def _mhsync_line(self, arg: str) -> None:
        """``MHSYNC GET <seit>``: MHeard-Eintraege als zlib-JSON in Teilen."""
        from ..bcsync import encode_parts
        words = arg.split()
        verb = words[0].upper() if words else ""
        if verb == "OK":
            self._log(f"mhsync: {self.call} done ({' '.join(words[1:2]) or '?'} new)")
            return
        if verb != "GET":
            return
        self._enable_sync_retry()
        try:
            since = float(words[1])
        except (IndexError, ValueError):
            since = time.time() - 7 * 86400
        since = max(since, time.time() - 7 * 86400)
        if self._mheard_export is None:
            self.link.send(b"GNOS/1 MHSYNC ERR not available\n")
            return
        items = self._mheard_export(since)
        parts = encode_parts(items)
        n = len(parts)
        for i, part in enumerate(parts, 1):
            self.link.send(f"GNOS/1 MHSYNC PART {i} {n} {part}\n".encode("ascii"))
        self.link.send(f"GNOS/1 MHSYNC END {n} {len(items)}\n".encode("ascii"))
        self._log(f"mhsync: {len(items)} mheard entry(ies) to {self.call}")

    def _meshsync_line(self, arg: str) -> None:
        """``MESHSYNC GET since=<epoch> [groups=...] [latest=<epoch>]``: Mesh-Live-Eintraege."""
        from ..meshsync import encode_parts
        words = arg.split()
        verb = words[0].upper() if words else ""
        if verb == "OK":
            self._log(f"meshsync: {self.call} done ({' '.join(words[1:2]) or '?'} new)")
            self.closing = time.time()
            return
        if verb != "GET":
            return
        self._enable_sync_retry()
        since = time.time() - 86400.0
        groups = None
        latest = None
        for token in words[1:]:
            if token.lower().startswith("since="):
                try:
                    since = float(token[6:])
                except ValueError:
                    pass
            elif token.lower().startswith("groups="):
                raw_groups = token[7:]
                groups = [g.strip().upper() for g in raw_groups.split(",") if g.strip()]
            elif token.lower().startswith("latest="):
                try:
                    val = float(token[7:])
                    if math.isfinite(val):
                        latest = val
                except ValueError:
                    pass
            elif "=" not in token:
                try:
                    since = float(token)
                except ValueError:
                    pass
        since = max(since, time.time() - 86400.0)
        if self._mesh_live is None:
            self.link.send(b"GNOS/1 MESHSYNC ERR not available\n")
            return
        if getattr(self, "band", "") == "hf":
            # Kurzwelle: nur die letzten Zeilen von Mesh Live (*) und Gruppe 262
            from ..meshsync import hf_lines
            everything = self._mesh_live(since, None)
            group = self._mesh_live(since, ["262"])
            items = (None if everything is None or group is None
                     else hf_lines(everything + group))
        else:
            items = self._mesh_live(since, groups)
        if items is None:
            self.link.send(b"GNOS/1 MESHSYNC ERR not available\n")
            return
        if latest is not None and not any(float(it.get("ts") or 0.0) > latest for it in items):
            self.link.send(f"GNOS/1 MESHSYNC NOOP {len(items)}\n".encode("ascii"))
            self._log(f"meshsync: nothing new for {self.call}")
            return
        parts = encode_parts(items)
        n = len(parts)
        for i, part in enumerate(parts, 1):
            self.link.send(f"GNOS/1 MESHSYNC PART {i} {n} {part}\n".encode("ascii"))
        self.link.send(f"GNOS/1 MESHSYNC END {n} {len(items)}\n".encode("ascii"))
        self._log(f"meshsync: {len(items)} mesh live entry(ies) to {self.call}")

    # -- Zeit und Ende -----------------------------------------------------------
    def _enable_sync_retry(self) -> None:
        from ..link import SYNC_LINK_RETRY
        fn = getattr(self.link, "set_sync_retry", None)
        if callable(fn):
            fn(SYNC_LINK_RETRY)

    def _greet(self) -> None:
        if not self.greeted:
            self.greeted = True
            self.session.start()

    def tick(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self.lock:
            if self.dead:
                return
            if self.closing:
                close_wait = HF_SYNC_IDLE if getattr(self, "band", "") == "hf" else CLOSE_WAIT
                if not self.link.pending() or now - self.closing > close_wait:
                    self.link.disconnect()
                return
            if self._sync_server is not None or self._fwd_session is not None:
                return
            if self._bcsync or self._meshsync or self._mhsync or self._imgsync_enabled:
                if now - self.started > SYNC_MAX_RUN:
                    self.closing = now          # Abgleich haengt: aufraeumen
                return
            if not self.greeted:
                if now - self.started >= self.hello_wait:
                    self._greet()
                return
            self.session.tick(now)

    def closed(self) -> None:
        """Verbindung beendet (egal von welcher Seite)."""
        with self.lock:
            if self.dead:
                return
            self.dead = True
            if self._sync_server is not None:
                self._sync_server.close()
                self._sync_server = None
            self.session.connection_lost()
            self._close_upload()


__all__ = ["BoxConnection", "BOX_CAPS", "BlockedConnection"]


class BlockedConnection:
    """Gesperrtes Rufzeichen: Hinweis senden und trennen (kein Sitzungsplatz)."""

    session = None

    def __init__(self, link) -> None:
        from .. import blocklist
        self.link = link
        self.closing = time.time()
        text = (f"{blocklist.BLOCK_NOTICE}.\r\n")
        link.send(text.encode("utf-8", "replace"))

    def feed(self, data: bytes) -> None:
        pass

    def tick(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        if not self.link.pending() or now - self.closing > 60:
            self.link.disconnect()

    def closed(self) -> None:
        pass


class BusyConnection:
    """6. Anrufer: Meldung senden und trennen (kein Sitzungsplatz)."""

    session = None

    def __init__(self, link, used: int, limit: int, name: str = "Mailbox") -> None:
        self.link = link
        self.closing = time.time()
        link.send((f"{name} belegt ({used}/{limit}), bitte spaeter erneut "
                   f"versuchen.\r\n").encode())

    def feed(self, data: bytes) -> None:
        pass

    def tick(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        if not self.link.pending() or now - self.closing > 60:
            self.link.disconnect()

    def closed(self) -> None:
        pass
