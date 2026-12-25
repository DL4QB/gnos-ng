"""Kern des Internet-Mail-Gateways, unabhaengig von der Oberflaeche.

``submit`` prueft und legt in die Warteschlange; ein eigener Thread
versendet.  Funk und Mailbox werden nie blockiert: SMTP laeuft nur im
Worker (bzw. ``mi test`` in einem eigenen Thread des Aufrufers).
Rueckmeldung an den Absender ueber ``notify(call, subject, body)``.
"""

from __future__ import annotations

import hashlib

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .address import clean_header, has_header_break, in_domains, is_valid_address
from .config import GatewayConfig, Users, load_config
from .imap import fetch_new
from .inbound import process_message
from .queue import GatewayQueue, QueueItem
from .sender import SendResult, build_message, send_message

TAG = "[GATEWAY]"
WORKER_TICK = 5.0       # s zwischen zwei Blicken in die Warteschlange

# Meldungen an Absender: englisch (Bediener) und deutsch (Funknutzer)
TEXTS = {
    "queued": ("Queued for the internet, ID {gid}.",
               "In Warteschlange, ID {gid}."),
    "forwarded": ("Saved as mail #{gid} to the gateway {via}; the result comes back "
                  "as mail.",
                  "Als Mail #{gid} an das Gateway {via} gespeichert; das Ergebnis "
                  "kommt per Mail."),
    "off": ("The internet mail gateway is switched off.",
            "Das Internet-Mail-Gateway ist abgeschaltet."),
    "config": ("The internet mail gateway is not ready (see mi status).",
               "Das Internet-Mail-Gateway ist nicht bereit."),
    "address": ("Invalid mail address: {to} (expected name@domain.tld).",
                "Ungueltige Mailadresse: {to} (erwartet name@domain.tld)."),
    "denied": ("{call} may not send internet mail (not in mailgw_users.ini).",
               "{call} darf keine Internet-Mail senden (nicht freigeschaltet)."),
    "limit": ("Daily limit reached: {limit} internet mails per day.",
              "Tageslimit erreicht: {limit} Internet-Mails pro Tag."),
    "limit_open": ("Daily limit for open domains via MeshCom reached: {limit} mails per day.",
                   "Tageslimit fuer offene Domains ueber MeshCom erreicht: {limit} Mails pro Tag."),
    "size": ("Mail too large: {size} bytes, at most {limit}.",
             "Mail zu gross: {size} Byte, hoechstens {limit}."),
}


def text(key: str, german: bool = False, **kw) -> str:
    return TEXTS[key][1 if german else 0].format(**kw)


@dataclass
class SubmitResult:
    ok: bool
    key: str
    gid: str = ""
    params: Optional[dict] = None

    def message(self, german: bool = False) -> str:
        return text(self.key, german, gid=self.gid, **(self.params or {}))


class MailGateway:
    def __init__(self, ini_path: Path, users_path: Path, db_path: Path,
                 station_call: str, log=None,
                 notify: Optional[Callable[[str, str, str], None]] = None,
                 sender: Optional[Callable] = None,
                 alert: Optional[Callable[[str], None]] = None,
                 fetcher: Optional[Callable] = None,
                 monitor: Optional[Callable[[str], None]] = None,
                 deliver_inbound: Optional[Callable[[str, str, str, str], None]] = None,
                 status: Optional[Callable[[str, str], None]] = None) -> None:
        self.ini_path = Path(ini_path)
        self.users_path = Path(users_path)
        self.station_call = station_call.upper()
        self.log = log
        self.notify = notify
        self.alert = alert          # Selbstabschaltung an die Oberflaeche melden
        self._fetch = fetcher or fetch_new
        self.monitor = monitor      # kurze Statuszeile im Monitor (Senden/Empfang)
        self._status = status       # Mail-Monitor (text, tag): Abweisungen sichtbar
        # Eingehende Internet-Mail zustellen (call, subject, body, message_id).
        # Der message_id ist der Idempotenzschluessel; ohne Angabe faellt die
        # Zustellung auf ``notify`` zurueck (M15).
        self._deliver_inbound = deliver_inbound
        self._last_poll_error = ""
        # Antworthinweis in zugestellten Mails: (call, absender) -> Zeilen
        self.reply_hint: Optional[Callable[[str, str], list]] = None
        self._next_poll = 0.0       # naechster IMAP-Abruf
        self.last_poll = 0.0
        self.last_poll_result = ""
        self._send = sender or send_message
        self.queue = GatewayQueue(db_path)
        self.cfg: GatewayConfig = GatewayConfig()
        self.users = Users(self.users_path)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._close_started = False
        self._close_lock = threading.Lock()
        self._closed = threading.Event()
        self._busy = threading.Lock()       # nie zwei Versandlaeufe zugleich
        self.reload()

    # -- Konfiguration ----------------------------------------------------------
    def reload(self) -> list[str]:
        """INI-Dateien neu lesen; liefert Fehler und Warnungen fuer die Anzeige."""
        self.cfg = load_config(self.ini_path, self.station_call)
        self.users = Users(self.users_path)
        notes = [f"error: {e}" for e in self.cfg.errors + self.users.errors]
        notes += [f"warning: {w}" for w in self.cfg.warnings]
        for note in notes:
            self._log("warning", "mailgw: %s", note)
        self._wake.set()
        return notes

    def _log(self, level: str, fmt: str, *args) -> None:
        if self.log is not None:
            getattr(self.log, level)(fmt, *args)

    def _status_msg(self, text: str, tag: str = "warn") -> None:
        """Meldung in den Mail-Monitor (abgewiesene Eingaenge sichtbar machen)."""
        if self._status is None:
            return
        try:
            self._status(text, tag)
        except Exception:
            pass

    @property
    def disabled_reason(self) -> str:
        """Leer = bereit; sonst warum nicht (Text fuer mi status)."""
        if not self.cfg.exists:
            return "no mailgw.ini"
        if self.cfg.errors or self.users.errors:
            return "configuration error"
        if not self.cfg.enabled:
            return "enabled = false in mailgw.ini"
        if self.queue.state("manual_off") == "1":
            return "switched off (mi disable)"
        auto = self.queue.state("auto_off")
        if auto:
            return f"switched itself off after {auto}"
        return ""

    @property
    def active(self) -> bool:
        return not self.disabled_reason

    def enable(self) -> str:
        """Sysop: einschalten und Selbstabschaltung zuruecksetzen."""
        self.queue.set_state("manual_off", "")
        self.queue.set_state("auto_off", "")
        self.queue.set_state("fail_count", "0")
        self._log("info", "mailgw: enabled by the sysop")
        self._wake.set()
        return self.disabled_reason

    def disable(self) -> None:
        self.queue.set_state("manual_off", "1")
        self._log("info", "mailgw: disabled by the sysop")

    # -- Einreichen ---------------------------------------------------------------
    def precheck(self, call: str, recipient: str, sysop: bool = False,
                 now: Optional[float] = None, origin: str = "") -> Optional[SubmitResult]:
        """Alles ausser der Groesse pruefen; None = darf schreiben."""
        if self._stop.is_set():
            return SubmitResult(False, "off")
        now = time.time() if now is None else now
        self.users.refresh()
        call = clean_header(call, 20).upper()
        recipient = (recipient or "").strip()
        reason = self.disabled_reason
        if reason:
            return SubmitResult(False, "config" if reason in (
                "no mailgw.ini", "configuration error") else "off")
        if has_header_break(recipient) or not is_valid_address(recipient):
            return SubmitResult(False, "address", params={"to": clean_header(recipient, 60)})
        if (self.cfg.access == "list" and not sysop and not self.users.may_send(call)
                and not in_domains(recipient, self.cfg.open_domains)):
            return SubmitResult(False, "denied", params={"call": call})
        # MeshCom an offene Domains: eigenes Tageslimit fuer nicht
        # freigeschaltete Rufzeichen (HAMNET/UKW/Mailbox bleiben unveraendert)
        mesh_limit = self.cfg.meshcom_open_daily_limit
        if (origin == "meshcom" and not sysop and mesh_limit
                and not self.users.may_send(call)
                and in_domains(recipient, self.cfg.open_domains)
                and self.queue.count_today_open_meshcom(
                    call, self.cfg.open_domains, now) >= mesh_limit):
            return SubmitResult(False, "limit_open", params={"limit": mesh_limit})
        limit = self._daily_limit(call)
        if limit and not sysop and self.queue.count_today(call, now) >= limit:
            return SubmitResult(False, "limit", params={"limit": limit})
        return None

    def _daily_limit(self, call: str) -> int:
        """Tagesquote des Rufzeichens (0 = keine).  Begrenzt angenommene
        Einlieferungen, nicht erfolgreiche Sendungen (Befund N08)."""
        entry = self.users.get(call)
        return (entry.daily_limit if entry and entry.daily_limit is not None
                else self.cfg.daily_limit_per_call)

    def submit(self, call: str, recipient: str, subject: str, body: str,
               origin: str = "", sysop: bool = False,
               now: Optional[float] = None) -> SubmitResult:
        now = time.time() if now is None else now
        call = clean_header(call, 20).upper()
        recipient = (recipient or "").strip()
        refused = self.precheck(call, recipient, sysop, now, origin)
        if refused is not None:
            return refused
        subject = clean_header(subject) or "-"
        body = body.replace("\r\n", "\n").replace("\r", "\n")
        size = len(subject.encode("utf-8")) + len(body.encode("utf-8"))
        if size > self.cfg.max_message_size:
            return SubmitResult(False, "size", params={
                "size": size, "limit": self.cfg.max_message_size})
        # Quotenpruefung und Einlieferung atomar in der Warteschlange (M14).
        limit = self._daily_limit(call)
        item = self.queue.add(call, recipient, subject, body, origin, now,
                              limit=(limit if limit and not sysop else None))
        if item is None:
            return SubmitResult(False, "limit", params={"limit": limit})
        self._log("info", "mailgw: %s queued: %s -> %s (%d bytes, %s)",
                  item.gid, call, recipient, item.size, origin or "local")
        self._wake.set()
        return SubmitResult(True, "queued", item.gid)

    # -- Versand ------------------------------------------------------------------
    def process_once(self, now: Optional[float] = None) -> int:
        """Faellige Mails senden; liefert die Zahl der Versuche."""
        if not self._busy.acquire(blocking=False):
            return 0
        try:
            if self._stop.is_set():
                return 0
            tries = 0
            for item in self.queue.due(time.time() if now is None else now):
                if self._stop.is_set() or not self.active:
                    break
                tries += 1
                if not self._deliver(item, time.time() if now is None else now):
                    break               # Gateway-Problem: Rest spaeter
            return tries
        finally:
            self._busy.release()

    def _deliver(self, item: QueueItem, now: float) -> bool:
        cfg = self.cfg
        msg = build_message(cfg, item.call, item.recipient, item.subject,
                            item.body, item.gid)
        try:
            res: SendResult = self._send(cfg, msg, item.recipient)
        except Exception as exc:          # nie den Worker verlieren
            res = SendResult("temp", f"{type(exc).__name__}", gateway_error=True)
        if res.kind == "ok":
            self.queue.mark_sent(item.gid, res.message_id or str(msg["Message-ID"]), now)
            self.queue.set_state("fail_count", "0")
            self._log("info", "mailgw: %s sent: %s -> %s (%d bytes)",
                      item.gid, item.call, item.recipient, item.size)
            self._mon(f"Mail SMTP: outgoing from {item.call} to {item.recipient} "
                      f"sent ({item.gid})")
            self._tell(item, True, "")
            return True
        if res.kind == "perm":
            self.queue.mark_failed(item.gid, res.detail, now)
            self.queue.set_state("fail_count", "0")
            self._log("warning", "mailgw: %s failed: %s -> %s (%d bytes): %s",
                      item.gid, item.call, item.recipient, item.size, res.detail)
            self._mon(f"Mail SMTP: outgoing from {item.call} to {item.recipient} "
                      f"failed ({item.gid}): {res.detail}")
            self._tell(item, False, res.detail)
            return True
        attempts = item.attempts + 1
        if attempts > cfg.max_retries:
            self.queue.mark_failed(item.gid, res.detail, now)
            self._log("warning", "mailgw: %s failed after %d attempts: %s -> %s: %s",
                      item.gid, attempts, item.call, item.recipient, res.detail)
            self._mon(f"Mail SMTP: outgoing from {item.call} to {item.recipient} "
                      f"failed after {attempts} attempts ({item.gid})")
            self._tell(item, False, f"{res.detail} ({attempts} attempts)")
        else:
            wait = cfg.backoff(attempts)
            self.queue.mark_retry(item.gid, res.detail, now + wait)
            self._log("info", "mailgw: %s attempt %d failed, retry in %d s: %s",
                      item.gid, attempts, wait, res.detail)
            self._mon(f"Mail SMTP: outgoing from {item.call} to {item.recipient} "
                      f"deferred, retry in {wait} s ({item.gid})")
        fails = int(self.queue.state("fail_count", "0") or 0) + 1
        self.queue.set_state("fail_count", str(fails))
        if fails >= cfg.gateway_fail_limit:
            reason = f"{fails} failures in a row ({res.detail})"
            self.queue.set_state("auto_off", reason)
            self._log("error", "mailgw: gateway switched itself off: %s", reason)
            if self.alert is not None:
                try:
                    self.alert(reason)
                except Exception:
                    pass
        return False

    def _mon(self, text: str) -> None:
        if self.monitor is not None:
            try:
                self.monitor(text)
            except Exception:
                pass

    def _tell(self, item: QueueItem, ok: bool, detail: str) -> None:
        # Keine Zustellbestaetigung mehr bei Erfolg; nur Fehler melden.
        if ok or self.notify is None:
            return
        subject = f"{TAG} Mail an {item.recipient} fehlgeschlagen (ID {item.gid})"
        body = (f"Ihre Internet-Mail an {item.recipient} konnte nicht zugestellt "
                f"werden.\nGrund: {detail}\nBetreff: {item.subject}\nID: {item.gid}")
        try:
            self.notify(item.call, subject, body)
        except Exception:
            if self.log is not None:
                self.log.exception("mailgw: status mail to %s", item.call)

    def test(self, recipient: str) -> SendResult:
        """Sysop: Testmail sofort senden (blockiert, im eigenen Thread rufen)."""
        if not is_valid_address(recipient):
            return SendResult("perm", f"invalid address: {clean_header(recipient, 60)}")
        if not self.cfg.exists or self.cfg.errors:
            return SendResult("perm", "mailgw.ini missing or invalid (see mi status)")
        msg = build_message(self.cfg, self.cfg.gateway_call, recipient,
                            "Testmail", "Testmail des gnos Internet-Mail-Gateways.",
                            "TEST")
        res = self._send(self.cfg, msg, recipient)
        self._log("info", "mailgw: test mail to %s: %s %s", recipient, res.kind,
                  res.detail)
        return res

    # -- Eingang (Phase 2) -------------------------------------------------------
    @property
    def inbound_active(self) -> bool:
        cfg = self.cfg
        return (cfg.exists and cfg.enabled and cfg.imap_enabled and not cfg.errors
                and not self.users.errors and self.queue.state("manual_off") != "1")

    def fetch_now(self) -> None:
        """Sysop: Postfach sofort abrufen (im Worker)."""
        self._next_poll = 0.0
        self._wake.set()

    def poll_inbound(self, now: Optional[float] = None) -> int:
        """Postfach abrufen, wenn faellig; liefert die Zahl verarbeiteter Mails."""
        if not self._busy.acquire(blocking=False):
            return 0
        try:
            if self._stop.is_set():
                return 0
            return self._poll_inbound_locked(now)
        finally:
            self._busy.release()

    def _poll_inbound_locked(self, now=None) -> int:
        now = time.time() if now is None else now
        if not self.inbound_active or now < self._next_poll:
            return 0
        self._next_poll = now + self.cfg.poll_interval_s
        count, error = self._fetch(self.cfg, self.handle_inbound)
        self.last_poll = now
        self.last_poll_result = f"error: {error}" if error else f"{count} new"
        if error and error != self._last_poll_error:
            # Abruffehler nur beim Wechsel in den Monitor, nicht bei jedem Abruf
            self._mon(f"Mail IMAP: poll failed: {error}")
        elif not error and self._last_poll_error:
            self._mon("Mail IMAP: poll works again")
        self._last_poll_error = error
        if error:
            self._log("warning", "mailgw: IMAP poll failed: %s", error)
        elif count:
            self._log("info", "mailgw: IMAP poll: %d mail(s) processed", count)
        return count

    def handle_inbound(self, raw: bytes) -> str:
        """Eine Mail aus dem Postfach: zustellen oder ablegen; liefert den Ordner."""
        cfg = self.cfg
        self.users.refresh()
        res = process_message(raw, cfg, self.users, self.queue.by_message_id,
                              self.queue.has_written)
        now = time.time()
        # abgewiesene Mails duerfen nach Freischaltung erneut zugestellt werden
        if res.action == "deliver" and self.queue.inbound_seen(res.message_id,
                                                               ("delivered",)):
            self._log("info", "mailgw: inbound %s from %s already delivered",
                      res.message_id, res.sender)
            return cfg.processed_folder
        if res.action != "deliver":
            self._log("warning", "mailgw: inbound from %s (%d bytes) %s: %s",
                      res.sender or "?", res.size, res.action, res.reason)
            self.queue.note_inbound(res.message_id, res.call, res.sender, res.action, now,
                                    res.reason)
            target = f" for {res.call}" if res.call else ""
            line = (f"Mail IMAP: {res.action} message{target} from "
                    f"{res.sender or '?'}: {res.reason}")
            self._mon(line)
            self._status_msg(line, "warn")
            return cfg.undeliverable_folder
        # Unaufgeforderte Mail (erlaubt, aber weder bekannter Briefpartner noch
        # Freigabe noch Antwort mit DMARC-Pass): Tageslimit je Zielrufzeichen
        # und je Absenderdomain.
        if not res.trusted:
            limit = cfg.inbound_unsolicited_daily
            dom_limit = cfg.inbound_unsolicited_domain_daily
            if limit or dom_limit:
                n_base, n_dom = self.queue.count_unsolicited(
                    res.call, res.sender_domain, now)
                why = ""
                if limit and n_base >= limit:
                    why = (f"unsolicited daily limit reached for {res.call} "
                           f"({n_base}/{limit})")
                elif dom_limit and res.sender_domain and n_dom >= dom_limit:
                    why = (f"unsolicited daily limit reached for domain "
                           f"{res.sender_domain} ({n_dom}/{dom_limit})")
                if why:
                    self._log("warning", "mailgw: inbound from %s to %s %s: %s",
                              res.sender or "?", res.call, res.action, why)
                    line = (f"Mail IMAP: rejected message for {res.call} from "
                            f"{res.sender or '?'}: {why}")
                    self._mon(line)
                    self._status_msg(line, "warn")
                    self.queue.note_inbound(res.message_id, res.call, res.sender,
                                            "rejected", now, why)
                    return cfg.undeliverable_folder
        subject = f"{TAG} {res.sender}: {res.subject}"[:160]
        hint = (self.reply_hint(res.call, res.sender) if self.reply_hint
                else [f"Antwort mit: mi {res.sender} <Titel>"])
        body = (f"Internet-Mail von {res.sender}\nBetreff: {res.subject}\n\n{res.body}\n\n"
                "--\n" + "\n".join(hint))
        # Zustellung mit Idempotenzschluessel: die stabile Message-ID geht in
        # den Zieldatensatz, damit ein erneuter Abruf nach Neustart oder
        # Ausnahme zwischen Ablage und Bestaetigung keine Kopie erzeugt (M15).
        if self._deliver_inbound is not None:
            stable_id = hashlib.sha256(b"gnos-mailgw-inbound\x00" + raw).hexdigest()[:32]
            self._deliver_inbound(res.call, subject, body, stable_id)
        elif self.notify is not None:
            self.notify(res.call, subject, body)
        if not res.trusted:
            self.queue.note_unsolicited(res.call, res.sender, res.sender_domain, now)
        # Erst nach dauerhaft bestaetigter Uebergabe als bearbeitet vormerken;
        # die IMAP-Ablage (Seen/COPY) erfolgt danach im Abrufer.
        self.queue.note_inbound(res.message_id, res.call, res.sender, "delivered", now)
        self._log("info", "mailgw: inbound from %s to %s delivered (%d bytes)",
                  res.sender, res.call, res.size)
        self._mon(f"Mail IMAP: received message for {res.call} from {res.sender}")
        return cfg.processed_folder

    # -- Worker -------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="mailgw", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> bool:
        self._stop.set()
        self._wake.set()
        with self._close_lock:
            if not self._close_started:
                self._close_started = True
                threading.Thread(target=self._close_when_idle, name="mailgw-close",
                                 daemon=True).start()
        if self._thread is threading.current_thread():
            return False
        return self._closed.wait(timeout)

    def _close_when_idle(self) -> None:
        # Laufende Zustellung darf ihr Ergebnis noch speichern. Auch direkte
        # process_once-Aufrufe sind durch _busy geschuetzt.
        if self._thread is not None:
            self._thread.join()
        with self._busy:
            self.queue.close()
            self._closed.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if self.active:
                    self.process_once()
                self.poll_inbound()
            except Exception:
                if self.log is not None:
                    self.log.exception("mailgw worker")
            self._wake.wait(WORKER_TICK)
            self._wake.clear()

    def status_lines(self, german: bool = False) -> list[str]:
        reason = self.disabled_reason
        cfg = self.cfg
        fails = f"{self.queue.state('fail_count', '0') or '0'}/{cfg.gateway_fail_limit}"
        waiting = len(self.queue.pending())
        if german:
            lines = [f"Internet-Mail-Gateway: {'aktiv' if not reason else 'AUS'}",
                     f"Warteschlange: {waiting}, Fehler am Stueck: {fails}"]
            if cfg.exists:
                lines.append(f"Rueckadresse fuer Antworten: Muster {cfg.reply_pattern}")
            return lines
        lines = [f"Internet mail gateway: {'active' if not reason else 'OFF - ' + reason}",
                 f"Queue: {waiting} waiting, failures in a row: {fails}"]
        if cfg.exists:
            lines.append(f"SMTP {cfg.smtp.host}:{cfg.smtp.port} ({cfg.smtp.security}), "
                         f"access {cfg.access}, reply address {cfg.reply_to(cfg.gateway_call)}")
            if cfg.open_domains:
                lines.append("Open for everyone: addresses at "
                             + ", ".join(cfg.open_domains) + " (both directions)")
            if cfg.inbound_unsolicited_daily:
                line = (f"Unsolicited inbound mails: max "
                        f"{cfg.inbound_unsolicited_daily}/day per callsign")
                if cfg.inbound_unsolicited_domain_daily:
                    line += f", {cfg.inbound_unsolicited_domain_daily}/day per sender domain"
                line += "; DMARC " + ("enforced" if cfg.inbound_dmarc else "off")
                lines.append(line)
            elif cfg.inbound_dmarc:
                lines.append("Unsolicited inbound mails: unlimited; DMARC enforced")
            if cfg.meshcom_open_daily_limit:
                lines.append(f"MeshCom to open domains: max "
                             f"{cfg.meshcom_open_daily_limit}/day for calls not in "
                             f"mailgw_users.ini")
            if not cfg.imap_enabled:
                lines.append("IMAP (replies): off")
            else:
                last = (time.strftime("%H:%M", time.localtime(self.last_poll))
                        + f" {self.last_poll_result}") if self.last_poll else "not yet"
                lines.append(f"IMAP {cfg.imap.host}:{cfg.imap.port} ({cfg.imap.security}), "
                             f"every {cfg.poll_interval_s} s, mode {cfg.inbound_mode}, "
                             f"last poll {last}"
                             + ("" if self.inbound_active else " - OFF"))
        lines += [f"error: {e}" for e in cfg.errors + self.users.errors]
        lines += [f"warning: {w}" for w in cfg.warnings]
        for item in self.queue.recent_errors(3):
            when = time.strftime("%d.%m. %H:%M", time.localtime(item.finished or item.next_try))
            lines.append(f"last error {when} {item.gid}: {item.last_error}")
        return lines
