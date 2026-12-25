"""Anbindung des Internet-Mail-Gateways an gnos (Befehl ``mi``).

Drei Eingaenge mit demselben Kern: Befehlszeile (``:mi``, Bediener =
Sysop), Mailbox ueber Funk (``mi`` in der BBS-Sitzung) und MeshCom
(``mi:<adresse>:<betreff>:<text>``).  Rueckmeldungen gehen als normale
gnos-Mail vom Gateway-Rufzeichen an den Absender (Betreff ``[GATEWAY] ...``).
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .address import FORWARD_RE, is_valid_address
from .config import MAILGW_INI, USERS_INI
from .gateway import MailGateway, SubmitResult

DB_NAME = "mailgw.db"

HELP_EN = [
    "Internet mail: mi <name@domain.tld> (then subject and text, end with '.')",
    "  mi status | mi queue | mi list | mi allow|deny <address> (replies from)",
    "  sysop: mi test <address> | mi fetch | mi enable | mi disable | mi reload",
    "  sysop: mi requests | mi grant <call> | mi reject <call> (MeshCom mi:antrag)",
    "  'm' stays radio mail; replies from the internet arrive as normal mail",
]
HELP_DE = [
    "Internet-Mail: mi <Adresse> <Titel>, dann Text, Ende mit /save.",
    " mi status | mi queue (eigene) | mi list | mi allow|deny <Adresse>",
    " Sysop: mi test <Adresse> | mi fetch | mi enable | mi disable | mi reload",
    " Sysop: mi requests | mi grant <Call> | mi reject <Call> (Antraege)",
    " Antworten aus dem Internet kommen als normale Mail an.",
]
NOT_CONFIGURED_EN = ("Internet mail is not set up at this station (no mailgw.ini "
                     "next to gnos.ini, see examples/mailgw.ini.example).")
NOT_CONFIGURED_DE = "Internet-Mail ist an dieser Station nicht eingerichtet."
SYSOP_ONLY = ("only the sysop may do that.", "nur fuer den Sysop.")
KNOWN_SUBCOMMANDS = ("reload", "status", "queue", "q", "list", "allow", "deny",
                     "test", "enable", "disable", "fetch", "requests", "grant",
                     "reject")
REQUEST_HINT = "request access: DM mi:antrag"
# Betreff einer gnos-Mail an das Gateway: "[GATEWAY] <adresse>: <Betreff>",
# auch als Antwort ("Re: [GATEWAY] ...").
_CALL_TAG = re.compile(r"\[[A-Z0-9]{1,7}(?:-\d{1,2})?\]\s*", re.I)
_RE_PREFIX = re.compile(r"^\s*(?:(?:re|aw)\s*:\s*)+", re.I)
FORWARD_SCAN_EVERY = 5.0
FORWARD_MAX_AGE = 7 * 86400


def forward_subject(addr: str, subject: str) -> str:
    return f"[GATEWAY] {addr}: {subject}"


def parse_forward_subject(subject: str) -> Optional[tuple[str, str]]:
    """(adresse, Betreff fuers Internet) oder None."""
    m = FORWARD_RE.match(subject or "")
    if not m:
        return None
    lead, addr, rest = m.groups()
    rest = _CALL_TAG.sub("", rest).strip()
    reply = bool(lead.strip()) or bool(_RE_PREFIX.match(rest))
    rest = _RE_PREFIX.sub("", rest).strip() or "-"
    return addr, (f"Re: {rest}" if reply else rest)


INTERNET_HINT_EN = "For internet mail use 'mi <address>'."
INTERNET_HINT_DE = "Fuer Internet-Mail bitte mi verwenden: mi <Adresse> <Titel>."


class MailGatewayMixin:
    mailgw: Optional[MailGateway] = None

    def _init_mailgw(self) -> None:
        self.mailgw = None
        notes = self._mailgw_open()
        for note in notes:
            self.log.warning("mailgw: %s", note)

    # -- Pfade, Laden -------------------------------------------------------------
    def mailgw_ini_path(self) -> Path:
        return self.cfg.path.resolve().parent / MAILGW_INI

    def mailgw_users_path(self) -> Path:
        return self.cfg.path.resolve().parent / USERS_INI

    def _mailgw_open(self) -> list[str]:
        """Gateway anlegen, wenn es eine mailgw.ini gibt; sonst neu laden."""
        if self.mailgw is not None:
            return self.mailgw.reload()
        if not self.mailgw_ini_path().is_file():
            return []
        try:
            self.mailgw = MailGateway(
                self.mailgw_ini_path(), self.mailgw_users_path(),
                Path(self.cfg.mailbox_path).parent / DB_NAME, self.cfg.local_call,
                log=self.log, notify=self._mailgw_status_mail,
                alert=self._mailgw_alert, monitor=self._mailgw_monitor,
                deliver_inbound=self._mailgw_deliver_inbound,
                status=self.mail_status)
        except Exception as exc:
            self.log.exception("mailgw: cannot start")
            return [f"error: cannot start ({type(exc).__name__})"]
        self.mailgw.reply_hint = self._mailgw_reply_hint
        if getattr(self, "running", False):
            self.mailgw.start()
        return [f"error: {e}" for e in self.mailgw.cfg.errors] + \
               [f"warning: {w}" for w in self.mailgw.cfg.warnings]

    def _mailgw_start(self) -> None:
        gw = self.mailgw
        if gw is None:
            return
        gw.start()
        reason = gw.disabled_reason
        if gw.cfg.enabled and reason:
            self.system(f"Internet mail gateway is off: {reason} (mi status).", "warn")
        else:
            self.log.info("mailgw: %s", "active" if not reason else "off: " + reason)

    def _mailgw_stop(self) -> bool:
        return self.mailgw is None or self.mailgw.stop()

    # -- Rueckmeldungen -----------------------------------------------------------
    def _mailgw_reply_hint(self, call: str, sender: str) -> list[str]:
        """Antwortwege, die beim Empfaenger wirklich gehen (Gateway-Station)."""
        if call.split("-")[0] in self._own_bases():
            return [f"Antwort mit: :mi {sender}"]
        lines = [f"Antwort: im Postfach mit a <Nr> oder mi {sender}"]
        if self.cfg.bbs_enabled:
            lines.append(f" oder Mailbox {self.cfg.bbs_call}: mi {sender} <Titel>")
        if getattr(self, "meshcom", None) is not None:
            # DMs erreichen gnos ueber den Knoten (node_call), nicht mesh_call
            dm_to = (self.cfg.get("meshcom", "node_call", "") or "").strip().upper()
            lines.append(f" oder MeshCom-DM an {dm_to or self.cfg.mesh_call}: "
                         f"mi:{sender}:Betreff:Text")
        return lines

    # -- Weiterleitung ueber das Internet-Gateway einer anderen Station -------------
    def _mailgw_forward_call(self) -> str:
        """Gateway-Station fuer Internet-Mail, wenn es hier keins gibt."""
        if self.mailgw is not None:
            return ""
        call = (self.cfg.get("smtp", "internet_gateway", "") or "").strip().upper()
        if not call or call.split("-")[0] in self._own_bases():
            return ""
        return call

    def _mailgw_forward(self, from_call: str, addr: str, subject: str,
                        body: str) -> int:
        """Internet-Mail als gnos-Mail an das Gateway; liefert die Mail-Nr."""
        gw = self._mailgw_forward_call()
        msg = self.store.queue_outgoing(from_call, gw, forward_subject(addr, subject), body)
        self.log.info("mailgw: internet mail #%d from %s to %s forwarded to gateway %s",
                      msg.id, from_call, addr, gw)
        if getattr(self, "running", False):
            self._retry_soon(1.0)
        return msg.id

    def _tick_mailgw_forward(self, now: Optional[float] = None) -> int:
        """Gateway: gnos-Mails mit '[GATEWAY] <adresse>:' ins Internet schicken."""
        gw = self.mailgw
        now = time.time() if now is None else now
        if gw is None or not gw.active or now < getattr(self, "_mailgw_fwd_next", 0.0):
            return 0
        self._mailgw_fwd_next = now + FORWARD_SCAN_EVERY
        bases = self._own_bases()
        count = 0
        for msg in self.store.gateway_requests(now - FORWARD_MAX_AGE):
            sender = msg.from_call.upper()
            if sender.split("-")[0] in bases or msg.to_call.split("-")[0] not in bases:
                continue
            key = "gnos:" + (msg.msgid or str(msg.id))
            if gw.queue.inbound_seen(key):
                continue
            parsed = parse_forward_subject(msg.subject)
            if parsed is None:
                continue
            addr, subject = parsed
            res = gw.submit(sender, addr, subject, msg.body, origin="mail")
            gw.queue.note_inbound(key, sender, addr, "queued" if res.ok else "refused", now)
            self.store.mark_read(msg.id)
            count += 1
            if res.ok:
                self.mail_status(f"Mail #{msg.id}: internet mail {res.gid} from {sender} "
                                 f"to {addr} queued.", "ok")
            else:
                self.mail_status(f"Mail #{msg.id}: internet mail from {sender} refused: "
                                 f"{res.message()}", "warn")
                self._mailgw_status_mail(
                    sender, f"[GATEWAY] Mail an {addr} fehlgeschlagen",
                    f"Deine Mail an {addr} wurde nicht gesendet:\n{res.message(True)}")
        return count

    def _mailgw_elsewhere(self) -> str:
        """Station ohne Gateway: wohin mit mi?"""
        box = self._bbs_sync_target() if hasattr(self, "_bbs_sync_target") else ""
        fwd = (self.cfg.get("smtp", "mailforwarder", "") or "").strip().upper()
        ways = []
        if box:
            ways.append(f"connect {box}, then 'mi <address> <title>'")
        else:
            ways.append("connect the mailbox of a gateway station, then "
                        "'mi <address> <title>'")
        if fwd and getattr(self, "meshcom", None) is not None:
            ways.append(f"MeshCom DM to {fwd}: mi:address:subject:text")
        return "No internet gateway at this station. Use: " + " or ".join(ways) + "."

    def _mailgw_deliver_inbound(self, call: str, subject: str, body: str,
                                message_id: str) -> None:
        """Eingehende Internet-Mail in der Maildatenbank ablegen.

        ``message_id`` ist der Idempotenzschluessel (M15): eine schon einmal
        zugestellte Mail (z. B. Neustart nach der Ablage, aber vor der
        IMAP-Bestaetigung) wird nicht erneut abgelegt, sondern als Duplikat
        erkannt.
        """
        gw_call = self.mailgw.cfg.gateway_call if self.mailgw else self.cfg.local_call
        if message_id:
            existing = self.store.find_by_msgid(message_id)
            if existing is not None:
                return                      # schon zugestellt
        if call.split("-")[0] in self._own_bases():
            try:
                msg = self.store.store_incoming(gw_call, self.cfg.local_call,
                                                subject, body, msgid=message_id or None)
            except Exception:
                if message_id:
                    existing = self.store.find_by_msgid(message_id)
                    if existing is not None:
                        return
                raise
            self.new_mail_status(f"NEW MAIL #{msg.id}: {subject}", "ok")
            self.notify(subject)
            self.sound("mail")
            return
        try:
            msg = self.store.queue_outgoing(gw_call, call, subject, body,
                                            msgid=message_id or None)
        except Exception:
            if message_id:
                existing = self.store.find_by_msgid(message_id)
                if existing is not None:
                    return
            raise
        self.mail_status(f"Mail #{msg.id} to {call}: {subject}", "ok")
        if getattr(self, "running", False):
            self._retry_soon(1.0)

    def _mailgw_status_mail(self, call: str, subject: str, body: str) -> None:
        """Statusmail vom Gateway-Rufzeichen an den Absender (normaler Mailweg)."""
        gw_call = self.mailgw.cfg.gateway_call if self.mailgw else self.cfg.local_call
        if call.split("-")[0] in self._own_bases():
            msg = self.store.store_incoming(gw_call, self.cfg.local_call, subject, body)
            self.new_mail_status(f"NEW MAIL #{msg.id}: {subject}", "ok")
            self.notify(subject)
            self.sound("mail")
            return
        msg = self.store.queue_outgoing(gw_call, call, subject, body)
        self.mail_status(f"Mail #{msg.id} to {call}: {subject}", "ok")
        if getattr(self, "running", False):
            self._retry_soon(1.0)

    def _mailgw_monitor(self, text: str) -> None:
        """Kurze Statuszeile unten im Monitor (aus dem Gateway-Thread)."""
        self._log_monitor("SYS", None, error=text)

    def _mailgw_alert(self, reason: str) -> None:
        self.mail_status(f"Internet mail gateway switched itself off: {reason}. "
                         f"After fixing it: mi enable", "err")
        self.notify("Internet mail gateway off")

    # -- gemeinsame Unterbefehle ----------------------------------------------------
    def mailgw_command(self, call: str, argstr: str, sysop: bool, german: bool,
                       report: Optional[Callable[[str], None]] = None) -> list[str]:
        """``mi`` ohne Adresse: Hilfe und Unterbefehle; liefert Antwortzeilen."""
        gw = self.mailgw
        if gw is not None:
            gw.users.refresh()
        words = argstr.split()
        sub = words[0].lower() if words else ""
        arg = words[1] if len(words) > 1 else ""
        if sub in ("", "help", "h", "?"):
            return list(HELP_DE if german else HELP_EN)
        if sub not in KNOWN_SUBCOMMANDS:
            # Tippfehler (z. B. "relaod") nie als "nicht eingerichtet" melden
            return ([f"Unbekannt: mi {sub}"] if german else
                    [f"Unknown: mi {sub}"]) + list(HELP_DE if german else HELP_EN)
        if sub == "reload":
            if not sysop:
                return [SYSOP_ONLY[german]]
            notes = self._mailgw_open()
            if self.mailgw is None:
                return [NOT_CONFIGURED_DE if german else NOT_CONFIGURED_EN]
            return ["mailgw.ini reloaded."] + notes + self.mailgw.status_lines()[:1]
        if gw is None:
            if german:
                return [NOT_CONFIGURED_DE]
            return [NOT_CONFIGURED_EN, self._mailgw_elsewhere()]
        if sub == "status":
            # Funknutzer: kurz und deutsch; der Sysop sieht die Einzelheiten
            return gw.status_lines(german and not sysop)
        if sub in ("queue", "q"):
            items = gw.queue.pending("" if sysop else call)
            if not items:
                return ["Keine Internet-Mail in der Warteschlange." if german
                        else "No internet mail waiting."]
            return [f"{i.gid} {i.call} -> {i.recipient}, {i.size} B, "
                    f"{'Versuche' if german else 'attempts'} {i.attempts}"
                    + (f", {i.last_error}" if i.last_error else "") for i in items]
        if sub in ("list", "allow", "deny"):
            rest = " ".join(words[1:])
            return self._mailgw_senders(gw, call, sub, rest, german, sysop)
        if sub in ("requests", "grant", "reject"):
            if not sysop:
                return [SYSOP_ONLY[german]]
            return self._mailgw_requests(gw, sub, arg)
        if sub in ("test", "enable", "disable", "fetch"):
            if not sysop:
                return [SYSOP_ONLY[german]]
            if sub == "fetch":
                if not gw.inbound_active:
                    return ["Replies are off: [imap] enabled = false or gateway off "
                            "(mi status)."]
                gw.fetch_now()
                return ["Fetching the mailbox now; result in mi status and the log."]
            if sub == "disable":
                gw.disable()
                return ["Internet mail gateway switched off (mi enable switches it on)."]
            if sub == "enable":
                reason = gw.enable()
                return ["Internet mail gateway enabled." if not reason
                        else f"Internet mail gateway stays off: {reason}"]
            if not is_valid_address(arg):
                return ["Usage: mi test <name@domain.tld>"]
            self._mailgw_test(arg, report)
            return [f"Sending a test mail to {arg} ..."]
        return list(HELP_DE if german else HELP_EN)

    # -- Antraege auf Freischaltung (MeshCom mi:antrag) ---------------------------
    def _mailgw_request(self, call: str, origin: str = "meshcom") -> str:
        """Antrag eines Nutzers; liefert die Antwort an ihn."""
        gw = self.mailgw
        gw.users.refresh()
        base = call.upper().split("-")[0]
        if gw.cfg.access == "open" or gw.users.may_send(call):
            return (f"{base} may already send internet mail: "
                    f"mi:address:subject:text")
        if not gw.queue.add_request(call, origin):
            return f"request for {base} is already saved - the sysop decides."
        self.log.info("mailgw: access request from %s (%s)", call, origin)
        self._log_monitor("SYS", None, error=(
            f"Mail GW: access request from {call} ({origin}) - "
            f"mi grant {base} / mi reject {base}"))
        self.mail_status(f"Internet mail: {call} asks for access "
                         f"(mi grant {base} or mi reject {base}).", "warn")
        self._mailgw_status_mail(
            self.cfg.local_call, f"[GATEWAY] Freischaltung beantragt: {base}",
            f"{call} moechte Internet-Mail senden (Antrag ueber {origin}).\n\n"
            f"Freischalten: mi grant {base}\nAblehnen:     mi reject {base}\n"
            f"Alle Antraege: mi requests\n")
        return (f"request saved - the sysop will unlock {base} for internet mail, "
                f"you get a message.")

    def _mailgw_requests(self, gw: MailGateway, sub: str, arg: str) -> list[str]:
        if sub == "requests":
            items = gw.queue.requests()
            if not items:
                return ["No open access requests."]
            return [f"{call} ({origin}) since "
                    f"{time.strftime('%d.%m. %H:%M', time.localtime(at))}"
                    f" - mi grant {base} / mi reject {base}"
                    for base, call, origin, at in items]
        call = arg.strip().upper()
        if not call or not any(ch.isdigit() for ch in call) or not call.replace("-", "").isalnum():
            return [f"Usage: mi {sub} <call>"]
        base = call.split("-")[0]
        req = gw.queue.drop_request(base)
        who = req[0] if req else base
        via_mesh = bool(req and req[1] == "meshcom")
        if sub == "grant":
            done = gw.users.grant(base)
            self.log.info("mailgw: %s granted internet mail", base)
            if via_mesh:
                self._mesh_reply(who, f"{base} is unlocked for internet mail: "
                                      f"mi:address:subject:text")
            return [f"{base} may send internet mail now." if done
                    else f"{base} could already send internet mail."]
        if req is None:
            return [f"No open request from {base}."]
        self.log.info("mailgw: access request of %s rejected", base)
        if via_mesh:
            self._mesh_reply(who, f"request for internet mail of {base} was declined.")
        return [f"Request of {base} rejected."]

    _CALL_ARG_RE = re.compile(r"^[A-Za-z0-9]{3,8}(?:-\d{1,2})?$")

    def _mailgw_senders(self, gw: MailGateway, call: str, sub: str, arg: str,
                        german: bool, sysop: bool = False) -> list[str]:
        parts = arg.split()
        usage_list = ("Aufruf: mi list [<Rufzeichen>]" if german
                      else "Usage: mi list [<call>]")
        if sub == "list":
            target = call
            if len(parts) > 1:
                return [usage_list]
            if parts:
                target = parts[0].upper()
                if not self._CALL_ARG_RE.match(target):
                    return [usage_list]
                if not sysop and target.split("-")[0] != call.split("-")[0]:
                    return [SYSOP_ONLY[german]]
            entry = gw.users.get(target)
            senders = entry.allowed_senders if entry else []
            may = gw.cfg.access == "open" or gw.users.may_send(target)
            return [(f"{target}: darf senden: {'ja' if may else 'nein'}" if german
                     else f"{target}: may send: {'yes' if may else 'no'}"),
                    ("Freigeschaltete Absender: " if german else "Allowed senders: ")
                    + (", ".join(senders) or "-")]
        usage = (f"Aufruf: mi {sub} [<Rufzeichen>] <Adresse>" if german
                 else f"Usage: mi {sub} [<call>] <address>")
        target = call
        address = ""
        if len(parts) == 1:
            address = parts[0]
        elif len(parts) == 2 and sysop:
            target = parts[0].upper()
            address = parts[1]
            if not self._CALL_ARG_RE.match(target):
                return [usage]
        else:
            return [usage]
        if not is_valid_address(address):
            return [usage]
        if sub == "allow":
            done = gw.users.allow(target, address)
            if len(parts) == 2:
                de = (f"{address} freigeschaltet fuer {target}." if done
                      else f"{address} war fuer {target} schon freigeschaltet.")
                en = (f"{address} allowed for {target}." if done
                      else f"{address} was already allowed for {target}.")
                return [de if german else en]
            return [(f"{address} freigeschaltet." if done
                     else f"{address} war schon freigeschaltet.")
                    if german else (f"{address} allowed." if done
                                    else f"{address} was already allowed.")]
        done = gw.users.deny(target, address)
        if len(parts) == 2:
            de = (f"{address} gesperrt fuer {target}." if done
                  else f"{address} war fuer {target} nicht freigeschaltet.")
            en = (f"{address} removed for {target}." if done
                  else f"{address} was not allowed for {target}.")
            return [de if german else en]
        return [(f"{address} gesperrt." if done else f"{address} war nicht freigeschaltet.")
                if german else (f"{address} removed." if done
                                else f"{address} was not allowed.")]

    def _mailgw_test(self, address: str, report: Optional[Callable[[str], None]]) -> None:
        gw = self.mailgw

        def run() -> None:
            res = gw.test(address)
            text = (f"Test mail to {address} sent." if res.kind == "ok"
                    else f"Test mail to {address} failed: {res.detail}")
            if report is not None:
                report(text)
            else:
                self.mail_status(text, "ok" if res.kind == "ok" else "err")

        threading.Thread(target=run, name="mailgw-test", daemon=True).start()

    # -- Befehlszeile (:mi) -----------------------------------------------------------
    def cmd_mi(self, argstr: str) -> None:
        first = argstr.split()[0] if argstr.split() else ""
        if "@" not in first:
            def report(text: str) -> None:
                self.mail_status(text, "err" if "failed" in text else "ok")
            for line in self.mailgw_command(self.cfg.local_call, argstr, True, False,
                                            report):
                self.system(line, "info")
            return
        if self._dialog_blocks_new():
            return
        if self.mailgw is None and self._mailgw_forward_call():
            if not is_valid_address(first):
                self.system(f"Invalid address: {first}", "warn")
                return
        elif self.mailgw is None:
            if self.mode == "bbs":
                self.win.set_event(self._mailgw_elsewhere(), "warn")
            else:
                self.system(self._mailgw_elsewhere(), "warn")
            return
        refused = (self.mailgw.precheck(self.cfg.local_call, first, sysop=True)
                   if self.mailgw is not None else None)
        if refused is not None:
            self.system(refused.message(), "warn")
            return
        from ..app import ComposeState
        self.compose = ComposeState(stage="subject", to_call=first, internet=True,
                                    return_mode=self._dialog_origin())
        self.mode = "compose"
        via = self._mailgw_forward_call()
        if self.compose.return_mode == "bbs":
            # aus dem eigenen Postfach (bbs) heraus wie bei m
            self.win.clear_view()
            self.win.add("=== Neue Internet-Mail (Abbruch mit Strg-C) ===", "info")
            self.win.add(f"Empfaenger: {first}" + (f" (ueber {via})" if via else ""), "tx")
            self.win.add("Bitte Betreff eingeben:", "info")
            return
        self.system(f"Internet mail to {first}" + (f" via gateway {via}" if via else "")
                    + ". Cancel with Ctrl-C.")
        self.system("Enter the subject, then the text (end with '.').")

    def _mailgw_finish_compose(self, c) -> None:
        body = "\n".join(c.body)
        via = self._mailgw_forward_call()
        if via:
            num = self._mailgw_forward(self.cfg.base_call, c.to_call, c.subject, body)
            self.compose = None
            if c.return_mode == "bbs":
                self.win.clear_view()
                self.mode = "bbs"
                self.open_bbs()
                self.win.set_event(f"Internet-Mail an {c.to_call} als Mail #{num} an "
                                   f"{via} gespeichert", "ok")
            else:
                self.mode = self._rest_mode(c.return_mode)
                self.system(f"Internet mail to {c.to_call} saved as mail #{num} to "
                            f"gateway {via}; the result comes back as mail.", "ok")
            return
        res = self.mailgw.submit(self.cfg.local_call, c.to_call, c.subject, body,
                                 origin="local", sysop=True) if self.mailgw else None
        if c.return_mode == "bbs":
            # zurueck ins eigene Postfach, Ergebnis als Ereigniszeile
            self.win.clear_view()
            self.mode = "bbs"
            self.compose = None
            self.open_bbs()
            if res is None:
                self.win.set_event(NOT_CONFIGURED_DE, "warn")
            elif res.ok:
                self.win.set_event(f"Internet-Mail an {c.to_call}: {res.message(True)}", "ok")
            else:
                self.win.set_event(f"Internet-Mail nicht gesendet: {res.message(True)}",
                                   "warn")
            return
        self.mode = self._rest_mode(c.return_mode)
        self.compose = None
        if res is None:
            self.system(NOT_CONFIGURED_EN, "warn")
        elif res.ok:
            self.system(f"Internet mail to {c.to_call}: {res.message()}", "ok")
        else:
            self.system(f"Internet mail not sent: {res.message()}", "warn")

    # -- Mailbox (BBS-Sitzung) ----------------------------------------------------------
    def mailgw_box_check(self, call: str, to: str, sysop: bool) -> str:
        if self.mailgw is None:
            if self._mailgw_forward_call():
                return "" if is_valid_address(to) else f"Ungueltige Adresse: {to}"
            return NOT_CONFIGURED_DE
        refused = self.mailgw.precheck(call, to, sysop=sysop)
        return refused.message(True) if refused else ""

    def mailgw_box_mail(self, call: str, to: str, title: str, body: str,
                        sysop: bool) -> SubmitResult:
        if self.mailgw is None:
            if self._mailgw_forward_call():
                num = self._mailgw_forward(call, to, title, body)
                return SubmitResult(True, "forwarded", gid=str(num),
                                    params={"via": self._mailgw_forward_call()})
            return SubmitResult(False, "config")
        res = self.mailgw.submit(call, to, title, body, origin="bbs", sysop=sysop)
        if res.ok:
            self.mail_status(f"Mailbox: internet mail {res.gid} from {call} to {to} "
                             f"queued.", "ok")
        return res

    def mailgw_box_command(self, call: str, argstr: str, sysop: bool) -> list[str]:
        return self.mailgw_command(call, argstr, sysop, True)

    # -- MeshCom (mi:<adresse>:<betreff>:<text>) -------------------------------------------
    def _mesh_internet_mail(self, call: str, text: str) -> None:
        from .. import meshcom as meshmod
        # Ohne hub_mode bietet eine normale Benutzer-Station den Internet-
        # Mail-Dienst ueber MeshCom nicht an (das bleibt der Zentrale
        # vorbehalten); auch dann nicht, wenn hier ein mailgw eingerichtet ist.
        if not self.hub_mode():
            self._mesh_reply(call, "mail service not available here")
            return
        if meshmod.is_internet_request(text):
            if self.mailgw is None:
                fwd = self._mailgw_forward_call()
                dm_to = self._forwarder_node() or fwd
                self._mesh_reply(call, f"internet mail is not available here"
                                       + (f" - send mi:antrag to {dm_to}" if dm_to else ""))
                return
            self._mesh_reply(call, self._mailgw_request(call, "meshcom"))
            return
        try:
            to, subject, body = meshmod.parse_internet_command(text)
        except ValueError as exc:
            self._mesh_reply(call, f"error: {exc}, not sent. format: "
                                   f"{meshmod.INTERNET_FORMAT}")
            return
        if self.mailgw is None:
            if self._mailgw_forward_call() and is_valid_address(to):
                num = self._mailgw_forward(call, to, subject, body)
                self._mesh_reply(call, f"internet mail saved as mail #{num} to gateway "
                                       f"{self._mailgw_forward_call()}")
                return
            self._mesh_reply(call, "internet mail is not available here")
            return
        res = self.mailgw.submit(call, to, subject, body, origin="meshcom")
        if res.ok:
            self._mesh_reply(call, f"internet mail queued, ID {res.gid}")
            self.mail_status(f"MeshCom: internet mail {res.gid} from {call} to {to} "
                             f"queued.", "ok")
        else:
            hint = f" - {REQUEST_HINT}" if res.key in ("denied", "limit_open") else ""
            self._mesh_reply(call, f"internet mail not sent: {res.message()}{hint}")
            self.mail_status(f"MeshCom: internet mail from {call} refused: "
                             f"{res.message()}", "warn")
