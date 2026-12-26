"""SMTP-Lite ueber eine AX.25-Verbindung.

Der Funkkanal ist kein TCP/IP; gnos-ng bildet die SMTP-Kommandos deshalb
direkt auf den AX.25-I-Frame-Strom ab.  Der Server laeuft auf dem SMTP-SSID
(z. B. DL2ABC-7), der Client verbindet sich fuer jede Nachricht dorthin.
Das Kommando- und Antwortvokabular ist echtes SMTP (HELO/EHLO, MAIL FROM,
RCPT TO, DATA, QUIT), damit der Ablauf nachvollziehbar und testbar bleibt.

Die Zustellung wird erst ausgeloest, wenn die Zielstation in der MHeard-
Tabelle auftaucht (siehe app.py / MailDispatcher).
"""

from __future__ import annotations

import queue
import threading
import time
import zlib
import logging
from dataclasses import dataclass
from typing import Callable, Optional

from . import meshcom as meshmod
from .mail import MailStore, Message
from .mailgw.address import gateway_sender_ok, gateway_subject
from .mail_transfer import SendProgress, send_blocks

_log = logging.getLogger(__name__)
RESUME_CAP = "XMAILRESUME1"


class SmtpError(Exception):
    pass


# Kompression: Der Server nennt ZCAP in der EHLO-Antwort; nur dann schickt der
# Client statt DATA "ZDATA <n>" und danach n Byte zlib (Koepfe, Leerzeile, Text).
# Aeltere Stationen kennen das Wort nicht bzw. nennen es nicht: alles wie bisher.
ZCAP = "XZLIB"
MAX_ZDATA = 256 * 1024          # komprimiert
MAX_ZPLAIN = 1024 * 1024        # entpackt
MAX_COMMAND_LINE = 16 * 1024    # einschliesslich XMAIL-Block


class LineBuffer:
    """Wandelt einen beliebig gestueckelten Bytestrom in Textzeilen."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, data: bytes) -> list[str]:
        # Bytes sammeln und erst vollstaendige Zeilen dekodieren -- sonst
        # zerlegt eine Blockgrenze mehrbytige UTF-8-Zeichen.
        self._buf += data
        lines: list[str] = []
        while True:
            idx = self._buf.find(b"\n")
            if idx < 0:
                break
            raw = self._buf[:idx].rstrip(b"\r")
            self._buf = self._buf[idx + 1 :]
            lines.append(raw.decode("utf-8", "replace"))
        return lines

    def reset(self) -> None:
        self._buf = b""


def _parse_mail_from(line: str) -> str:
    # "MAIL FROM:<DL1ABC>" oder "MAIL FROM: DL1ABC"
    value = line.split(":", 1)[1] if ":" in line else line
    value = value.strip().strip("<>")
    return value.split("@", 1)[0].upper()


def _header_call(value: str) -> str:
    """Rufzeichen aus einem From-Kopf ("DL1ABC <dl1abc@gnos>")."""
    token = value.strip().split(" ", 1)[0].strip("<>")
    token = token.split("@", 1)[0].upper()
    return token if meshmod.valid_call(token) else ""


def _parse_rcpt(line: str) -> str:
    value = line.split(":", 1)[1] if ":" in line else line
    value = value.strip().strip("<>")
    return value.upper()


@dataclass
class SmtpResult:
    ok: bool
    detail: str = ""


class SmtpServer:
    """Nimmt eine Nachricht pro AX.25-Verbindung entgegen."""

    def __init__(
        self,
        store: MailStore,
        local_call: str,
        on_notice: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[], None]] = None,
        relay_check: Optional[Callable[[str], bool]] = None,
        on_relay: Optional[Callable[..., bool]] = None,
        accept_bases: Optional[set[str]] = None,
        peer_call: Optional[str] = None,
        compress: bool = False,
        resume_peer: str = "",
        max_mail_size: int = 65536,
        remote_call: Optional[str] = None,
        blocked_fn: Optional[Callable[[str], bool]] = None,
        block_notice: str = "",
    ) -> None:
        # Nur auf einer 8-Bit-Verbindung (AX.25), nicht im Zeilentunnel.
        self.compress = compress
        self.resume_peer = resume_peer.upper()
        self.max_mail_size = max_mail_size
        self.resume_digest = ""
        self.last_reply = ""
        self.zleft = 0
        self.zdata = b""
        self.store = store
        self.local = local_call.upper()
        self.local_base = self.local.split("-")[0]
        self.local_bases = {b.strip().upper().split("-")[0]
                            for b in (accept_bases or ()) if b and b.strip()}
        self.local_bases.add(self.local_base)
        # Gegenstelle fuer die Gateway-Absenderpruefung (nur Station mit eigenem
        # Internet-Mail-Gateway uebergibt sie, sonst None = keine Pruefung).
        self.peer_call = (peer_call or "").strip().upper()
        # Einliefernde Gegenstelle (auch ohne Gateway) fuer die Sperrliste.
        self.remote_call = (remote_call or "").strip().upper()
        self.blocked_fn = blocked_fn
        self.block_notice = block_notice or "blocked"
        self.on_notice = on_notice or (lambda text: None)
        self.on_finish = on_finish or (lambda: None)
        # Weiterleitung an eine andere Station mit dem eigenen Grundrufzeichen
        # (F10): relay_check(rcpt) entscheidet, on_relay(from, to, subject,
        # body, msgid) reiht ein und liefert True bei Erfolg.
        self.relay_check = relay_check
        self.on_relay = on_relay
        self.lines = LineBuffer()
        self.state = "init"
        self.mail_from = ""
        self.rcpt_to = ""
        self.headers: list[str] = []
        self.body: list[str] = []
        self.in_data = False
        self.header_done = False
        self.data_bytes = 0
        self.data_rejected = False
        self.finished = False
        self.sent_greeting = False
        self.error = ""

    def _is_blocked(self, call) -> bool:
        if self.blocked_fn is None:
            return False
        base = str(call or "").strip().upper().split("-", 1)[0]
        if not base:
            return False
        try:
            return bool(self.blocked_fn(base))
        except Exception:
            return False

    # -- Ausgabe --------------------------------------------------------
    def _reply(self, text: str) -> None:
        self.last_reply = text
        if self.on_send:
            self.on_send(text)

    on_send: Optional[Callable[[str], None]] = None
    # Mesh-Routing (GnosApp): Duplikat-Register, Quittungen; None = aus
    mesh_hooks = None

    def start(self) -> None:
        if self.sent_greeting:
            return
        self.sent_greeting = True
        if self._is_blocked(self.remote_call):
            self._reply(f"554 {self.block_notice}")
            self.finished = True
            return
        self._reply(f"220 {self.local} gnos-ng SMTP ready")

    # -- Eingabe --------------------------------------------------------
    def feed(self, data: bytes) -> None:
        # Zeile fuer Zeile: nach ZDATA folgen rohe Bytes statt Zeilen.
        buf = self.lines
        offset = 0
        while offset < len(data) and not self.finished:
            if self.zleft:
                part = data[offset:offset + self.zleft]
                offset += len(part)
                self.zdata += part
                self.zleft -= len(part)
                if not self.zleft:
                    self._finish_compressed()
                continue
            idx = data.find(b"\n", offset)
            end = len(data) if idx < 0 else idx
            limit = self.max_mail_size + 2 if self.in_data else MAX_COMMAND_LINE
            if len(buf._buf) + end - offset > limit:
                buf.reset()
                self.headers.clear()
                self.body.clear()
                self._reply("552 line too large" if self.in_data else "500 line too long")
                self.finished = True
                self.on_finish()
                return
            buf._buf += data[offset:end]
            if idx < 0:
                return
            raw = buf._buf.rstrip(b"\r")
            buf.reset()
            offset = idx + 1
            self.handle_line(raw.decode("utf-8", "replace"))

    def _finish_compressed(self) -> None:
        packed, self.zdata = self.zdata, b""
        try:
            unpacker = zlib.decompressobj()
            limit = min(MAX_ZPLAIN, self.max_mail_size)
            plain = unpacker.decompress(packed, limit + 1)
            if not unpacker.eof or len(plain) > limit:
                raise ValueError("truncated or too large")
        except (zlib.error, ValueError) as exc:
            self.error = str(exc)
            self.state = "helo"
            self._reply("451 bad compressed data")
            return
        lines = plain.decode("utf-8", "replace").split("\n")
        cut = lines.index("") if "" in lines else len(lines)
        self.headers = lines[:cut]
        self.body = lines[cut + 1:]
        self._finish_message()

    def handle_line(self, line: str) -> None:
        if self.finished:
            return
        if self.in_data:
            if line == ".":
                if self.data_rejected:
                    self.in_data = False
                    self.state = "helo"
                    self._reply("552 message too large")
                else:
                    self._finish_message()
                return
            if self.data_rejected:
                return
            # Der Client zaehlt UTF-8-Daten nach Entfernen des Dot-Stuffings.
            if line.startswith(".."):
                line = line[1:]
            self.data_bytes += len(line.encode("utf-8")) + 1
            if self.data_bytes > self.max_mail_size:
                self.data_rejected = True
                self.headers.clear()
                self.body.clear()
            elif not self.header_done:
                if line == "":
                    self.header_done = True
                else:
                    self.headers.append(line)
            else:
                self.body.append(line)
            return

        upper = line.upper()
        if upper.startswith(("HELO", "EHLO")):
            self.state = "helo"
            cap = f" {ZCAP}" if self.compress else ""
            if self.resume_peer:
                cap += f" {RESUME_CAP}"
            self._reply(f"250 {self.local} gnos-ng{cap}")
        elif upper.startswith("MAIL FROM:"):
            if self.state not in ("helo", "mail"):
                self._reply("503 HELO first")
                return
            self.mail_from = _parse_mail_from(line)
            if self._is_blocked(self.mail_from):
                self._reply(f"550 {self.block_notice}")
                self.state = "helo"
                self.mail_from = ""
                return
            self.state = "mail"
            self._reply("250 sender ok")
        elif upper.startswith("RCPT TO:"):
            if self.state != "mail":
                self._reply("503 MAIL FROM first")
                return
            self.rcpt_to = _parse_rcpt(line)
            if not meshmod.valid_call(self.rcpt_to):
                # Kein gueltiges Rufzeichen (z. B. ".") - nie annehmen.
                self._reply("550 invalid recipient")
                self.state = "helo"
                return
            base = self.rcpt_to.split("-")[0]
            if base not in self.local_bases:
                self._reply("550 no such user here")
                self.state = "helo"
                return
            self.state = "rcpt"
            self._reply("250 recipient ok")
        elif upper.startswith("XMAIL ") and self.resume_peer:
            self._resume_command(line[6:])
        elif upper == "DATA":
            if self.state != "rcpt":
                self._reply("503 RCPT TO first")
                return
            self.state = "data"
            self.in_data = True
            self.header_done = False
            self.data_bytes = 0
            self.data_rejected = False
            self.headers = []
            self.body = []
            self._reply("354 end with <CRLF>.<CRLF>")
        elif upper.startswith("ZDATA ") and self.compress:
            if self.state != "rcpt":
                self._reply("503 RCPT TO first")
                return
            size = upper[6:].strip()
            if not size.isdigit() or not 0 < int(size) <= MAX_ZDATA:
                self._reply("501 bad size")
                return
            self.state = "data"
            self.zdata = b""
            self.zleft = int(size)
            self._reply(f"354 send {int(size)} bytes")
        elif upper == "RSET":
            self.state = "helo"
            self.mail_from = self.rcpt_to = ""
            self._reply("250 reset")
        elif upper == "NOOP":
            self._reply("250 ok")
        elif upper == "QUIT":
            self._reply("221 bye")
            self.finished = True
            self.on_finish()
        else:
            self._reply("500 command not recognized")

    def _resume_command(self, command: str) -> None:
        if self.state not in ("rcpt", "rdata"):
            self._reply("503 RCPT TO first")
            return
        scope = f"smtp:{self.resume_peer}:{self.mail_from}:{self.rcpt_to}"
        parts = command.split()
        cache = self.store.transfers
        try:
            if len(parts) == 4 and parts[0] == "BEGIN":
                _, digest, total, codec = parts
                offset = cache.begin(scope, digest, int(total), codec, self.max_mail_size)
                self.resume_digest = digest
                self.state = "rdata"
                _log.info("mail resume: SMTP peer=%s hash=%s offset=%s total=%s", self.resume_peer,
                          digest, offset, total)
                self._reply(f"354 RESUME {digest} {offset}")
            elif len(parts) == 4 and parts[0] == "BLOCK" and parts[1] == self.resume_digest:
                offset = cache.append(scope, parts[1], int(parts[2]), parts[3])
                self._reply(f"250 BLOCK {parts[1]} {offset}")
            elif len(parts) == 2 and parts[0] == "END" and parts[1] == self.resume_digest:
                plain = cache.finish(scope, parts[1], self.max_mail_size)
                lines = plain.decode("utf-8", "replace").split("\n")
                cut = lines.index("") if "" in lines else len(lines)
                self.headers, self.body = lines[:cut], lines[cut + 1:]
                self._finish_message()
                if self.last_reply.startswith("250"):
                    cache.completed(scope, parts[1])
            else:
                raise ValueError("invalid mail resume command")
        except (ValueError, zlib.error) as exc:
            _log.warning("mail resume: SMTP peer=%s failed: %s", self.resume_peer, exc)
            self._reply(f"451 {exc}")
        except Exception:
            _log.exception("mail resume: SMTP storage failed peer=%s", self.resume_peer)
            self._reply("451 mail transfer storage failed")

    def _finish_message(self) -> None:
        self.in_data = False
        subject = ""
        msgid = None
        header_from = ""
        path = ""
        ack = False
        for header in self.headers:
            key, _, value = header.partition(":")
            key = key.strip().lower()
            if key == "subject":
                subject = value.strip()
            elif key == "message-id":
                msgid = value.strip().strip("<>")
            elif key == "from":
                header_from = _header_call(value)
            elif key == "path":
                path = ",".join(c.strip().upper() for c in value.split(",")
                                if c.strip())
            elif key == "x-mesh-ack":
                ack = value.strip() == "1"
        # Urspruenglicher Absender: der From-Kopf (aeltere Clients schicken
        # in MAIL FROM das Rufzeichen der weiterleitenden Station).
        sender = header_from or self.mail_from or "UNKNOWN"
        body = "\n".join(self.body)
        if not self.rcpt_to:
            self._reply("550 no recipient")
            self.state = "helo"
            return
        if not meshmod.valid_call(self.rcpt_to):
            self._reply("550 invalid recipient")
            self.state = "helo"
            return
        if self._is_blocked(sender) or self._is_blocked(self.mail_from):
            self._reply(f"550 {self.block_notice}")
            self.state = "helo"
            self.body = []
            self.headers = []
            return
        if (self.peer_call and gateway_subject(subject)
                and not gateway_sender_ok(sender, self.peer_call)):
            # Gateway-Betreff, aber der Absender passt nicht zur einliefernden
            # Gegenstelle: dauerhaft ablehnen (Undeliverable beim Absender).
            self._reply("550 sender does not match station")
            self.state = "helo"
            self.body = []
            self.headers = []
            return
        hooks = self.mesh_hooks
        if hooks is not None:
            try:
                verdict = hooks.rmesh_smtp_pre(sender, self.rcpt_to, subject, msgid)
            except Exception:  # noqa: BLE001
                verdict = ""
            if verdict:
                # Quittung verbraucht oder Duplikat (schon einmal angenommen)
                self._reply("250 message accepted")
                self.state = "done"
                self.body = []
                self.headers = []
                return
        if (self.relay_check is not None and self.on_relay is not None
                and self.relay_check(self.rcpt_to)):
            try:
                try:
                    ok = bool(self.on_relay(sender, self.rcpt_to, subject, body,
                                            msgid, path=path))
                except TypeError:
                    # Haken ohne path-Parameter (aeltere Aufrufer)
                    ok = bool(self.on_relay(sender, self.rcpt_to, subject,
                                            body, msgid))
            except Exception as exc:  # noqa: BLE001
                self.error = str(exc)
                ok = False
            if ok and hooks is not None:
                hooks.rmesh_smtp_done(msgid, ack)
            self._reply("250 message accepted for forwarding" if ok
                        else "451 cannot queue message")
            self.state = "done"
            self.body = []
            self.headers = []
            return
        existing = self.store.find_by_msgid(msgid) if msgid else None
        if existing is not None:
            # Wiederholung derselben Mail (das 250 ging auf Funk verloren):
            # bestaetigen statt mit 451 eine Endlosschleife auszuloesen.
            self._reply("250 message accepted (already stored)")
            self.state = "done"
            self.body = []
            self.headers = []
            return
        try:
            msg = self.store.store_incoming(
                sender, self.rcpt_to, subject, body, msgid=msgid, path=path
            )
            if hooks is not None:
                hooks.rmesh_smtp_done(msgid, ack)
            self._reply("250 message accepted")
            self.on_notice(
                f"Mail from {msg.from_call} for {msg.to_call}: {subject or '(no subject)'}"
            )
        except Exception as exc:  # z. B. doppelte Message-ID
            self.error = str(exc)
            self._reply("451 cannot store message")
        self.state = "done"
        self.body = []
        self.headers = []

    # Header-Zeilen werden waehrend DATA gesammelt.
    def _collect_header(self, line: str) -> None:
        if line == "" and self.headers:
            return
        self.headers.append(line)


class SmtpClient:
    """Sendet genau eine Nachricht ueber eine bereits verbundene AX.25-Strecke."""

    def __init__(
        self,
        link,
        message: Message,
        local_call: str,
        hostname: str = "gnos",
        timeout: float = 90.0,
        path: str = "",
        max_mail_size: int = 65536,
        extra_head: str = "",
    ) -> None:
        self.extra_head = extra_head
        self.link = link
        self.msg = message
        self.local = local_call.upper()
        # Stationen, ueber die die Mail lief (inkl. dieser): Schleifenschutz
        self.path = path
        self.hostname = hostname
        self.timeout = timeout
        self.max_mail_size = max_mail_size
        self.lines = LineBuffer()
        self.q: queue.Queue[Optional[str]] = queue.Queue()
        self._aborted = ""
        self.result = SmtpResult(False)
        # (Byte unkomprimiert, Byte gesendet), wenn komprimiert uebertragen
        self.compressed: Optional[tuple[int, int]] = None
        self.sent: list[str] = []
        self._thread: Optional[threading.Thread] = None

    def abort(self, reason: str = "connection lost") -> None:
        """Laufendes Warten in ``_expect`` sofort beenden (V3/H6)."""
        if not self._aborted:
            self._aborted = reason or "connection lost"
        self.q.put(None)

    def feed(self, data: bytes) -> None:
        for line in self.lines.feed(data):
            self.q.put(line)

    def _send(self, line: str) -> None:
        self.sent.append(line)
        if self.link.send_data((line + "\r\n").encode("utf-8", "replace")) is False:
            raise SmtpError("sending failed")

    def _expect(self, code: str, timeout: Optional[float] = None, watch_tx: bool = False) -> str:
        duration = timeout or self.timeout
        deadline = time.monotonic() + duration
        progress = SendProgress(self.link, duration) if watch_tx else None
        while True:
            if self._aborted:
                raise SmtpError(self._aborted)
            remain = progress.remaining() if progress else deadline - time.monotonic()
            if remain <= 0:
                raise SmtpError(f"timeout waiting for {code}")
            try:
                line = self.q.get(timeout=min(remain, 0.5))
            except queue.Empty as exc:
                if self._aborted:
                    raise SmtpError(self._aborted) from exc
                if self.link is not None and not getattr(self.link, "connected", True):
                    raise SmtpError("connection lost") from exc
                continue
            if line is None:
                raise SmtpError(self._aborted or "connection lost")
            if not line:
                continue
            if line.startswith(code):
                return line
            if line[:1] in ("4", "5"):
                raise SmtpError(line[:160])
            # Andere Zeilen (mehrzeilige Antworten) ignorieren.

    def run(self) -> SmtpResult:
        if not meshmod.valid_call(self.msg.to_call):
            self.result = SmtpResult(False,
                                     f'invalid recipient "{self.msg.to_call}"')
            return self.result
        try:
            self._expect("220")
            self._send(f"EHLO {self.hostname}")
            capabilities = self._expect("250").split()[1:]
            peer_zlib = ZCAP in capabilities
            # Urspruenglicher Absender, nicht die weiterleitende Station.
            sender = (self.msg.from_call or self.local).upper()
            self._send(f"MAIL FROM:<{sender}>")
            self._expect("250")
            self._send(f"RCPT TO:<{self.msg.to_call}>")
            self._expect("250")
            lines = self._message_lines()
            plain = "\n".join(lines).encode("utf-8", "replace")
            if len(plain) > self.max_mail_size:
                raise SmtpError(f"mail too large ({len(plain)} > {self.max_mail_size} bytes)")
            packed = zlib.compress(plain, 9) if peer_zlib else b""
            if RESUME_CAP in capabilities:
                _log.info("SMTP: resumable mail message=%s peer=%s", self.msg.msgid, self.msg.to_call)
                digest, self.resumed_bytes, self.wire_bytes = send_blocks(
                    plain, lambda cmd: self._send("XMAIL " + cmd),
                    lambda code: self._expect(code, watch_tx=True))
                self._send("XMAIL END " + digest)
            # nur wenn es sich lohnt (sehr kurze Mails werden kaum kleiner)
            elif packed and len(packed) + 16 < len(plain) and len(packed) <= MAX_ZDATA \
                    and len(plain) <= MAX_ZPLAIN:
                self._send(f"ZDATA {len(packed)}")
                self._expect("354")
                if self.link.send_data(packed) is False:
                    raise SmtpError("sending failed")
                self.compressed = (len(plain), len(packed))
            else:
                _log.info("SMTP: legacy DATA message=%s peer=%s (no resume)", self.msg.msgid, self.msg.to_call)
                self._send("DATA")
                self._expect("354")
                for line in lines:
                    self._send("." + line if line.startswith(".") else line)
                self._send(".")
            self._expect("250", watch_tx=True)
            self._send("QUIT")
            try:
                self._expect("221", timeout=10)
            except SmtpError:
                pass
            self.result = SmtpResult(True, "delivered")
        except Exception as exc:
            self.result = SmtpResult(False, str(exc))
        return self.result

    def _message_lines(self) -> list[str]:
        """Koepfe, Leerzeile, Text - ohne SMTP-Punktverdopplung."""
        subject = self.msg.subject.replace("\r", " ").replace("\n", " ")
        date = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(self.msg.created))
        lines = [
            f"From: {self.msg.from_call} <{self.msg.from_call.lower()}@gnos>",
            f"To: {self.msg.to_call} <{self.msg.to_call.lower()}@gnos>",
            f"Subject: {subject}",
            f"Date: {date}",
            f"Message-ID: <{self.msg.msgid}>",
        ]
        if self.path:
            lines.append(f"Path: {self.path}")
        if self.extra_head:
            lines.append(self.extra_head)
        lines += ["X-Mailer: gnos-ng", ""]
        return lines + (self.msg.body.splitlines() or [""])

    def start_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self.run, name="smtp-client", daemon=True)
        self._thread.start()

    def wait(self, timeout: Optional[float] = None) -> SmtpResult:
        if self._thread:
            self._thread.join(timeout)
        return self.result
