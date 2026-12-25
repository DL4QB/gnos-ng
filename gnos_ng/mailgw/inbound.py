"""Eingehende Internet-Mail (Phase 2): Zuordnung, Pruefung, Bereinigung.

``process_message`` entscheidet ohne IMAP: zustellen an ein Rufzeichen,
unzustellbar (kein Rufzeichen) oder abgewiesen (Absender nicht erlaubt,
automatische Mail).  Nie wird automatisch geantwortet.
"""

from __future__ import annotations

import email
import email.policy
import re
from dataclasses import dataclass
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser
from typing import Optional

from .address import call_from_address, clean_header, in_domains
from .config import GatewayConfig, Users

# Kennzeichen automatischer Mails (keine Bounce-Schleifen)
_AUTO_SENDERS = re.compile(r"^(mailer-daemon|postmaster|no-?reply|bounce[s]?)@", re.I)
_SUBJECT_CALL = re.compile(r"\[([A-Z0-9]{1,7}(?:-\d{1,2})?)\]", re.I)
_MSGID = re.compile(r"<[^<>\s]+>")
_DMARC = re.compile(r"(?:^|[;\s])dmarc=([a-z]+)\b", re.I)
# Beginn einer zitierten Vorgaenger-Mail
_QUOTE_HEAD = re.compile(
    r"^\s*(?:Am .{3,120}schrieb.{0,120}:|On .{3,160}wrote:|"
    r"-{2,}\s*(?:Original Message|Urspr(?:ue|ü)ngliche Nachricht)\s*-{2,}|"
    r"_{10,}|From:\s.+|Von:\s.+)\s*$", re.I)


@dataclass
class InboundResult:
    action: str            # deliver | undeliverable | rejected
    reason: str = ""
    call: str = ""
    sender: str = ""
    subject: str = ""
    body: str = ""
    message_id: str = ""
    size: int = 0
    sender_domain: str = ""
    trusted: bool = False  # bekannte Adresse, Freigabe oder Antwort (DMARC ok)


class _HtmlText(HTMLParser):
    """Sehr einfacher HTML->Text-Umsetzer (nur Standardbibliothek)."""

    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "blockquote", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _HtmlText()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)
    lines = [" ".join(l.split()) for l in "".join(parser.parts).splitlines()]
    # Leerzeilen weglassen: Funktext soll kompakt sein
    return "\n".join(l for l in lines if l)


def strip_quotes(text: str) -> str:
    """Zitierte Vorgaenger-Mail abschneiden ("> ...", "Am ... schrieb ...")."""
    out: list[str] = []
    for line in text.split("\n"):
        if _QUOTE_HEAD.match(line):
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out)


def tidy(text: str, limit: int) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    lines = [l.rstrip() for l in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")
    raw = text.encode("utf-8")
    if len(raw) > limit:
        text = raw[: max(0, limit - 20)].decode("utf-8", "ignore").rstrip() + "\n[gekuerzt]"
    return text


def _body(msg) -> tuple[str, int]:
    """(Text, Zahl der entfernten Anhaenge)."""
    plain = html = None
    dropped = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disp = (part.get_content_disposition() or "").lower()
        if disp != "attachment" and ctype == "text/plain" and plain is None:
            plain = part
        elif disp != "attachment" and ctype == "text/html" and html is None:
            html = part
        else:
            dropped += 1
    # HTML neben Text (multipart/alternative) ist kein Anhang
    part = plain if plain is not None else html
    if part is None:
        return "", dropped
    try:
        text = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", "replace")
    if part is html:
        text = html_to_text(text)
    return text, dropped


def is_automatic(msg) -> str:
    """Grund, warum die Mail automatisch ist, oder ""."""
    auto = str(msg.get("Auto-Submitted", "")).strip().lower()
    if auto and auto != "no":
        return f"Auto-Submitted: {auto}"
    prec = str(msg.get("Precedence", "")).strip().lower()
    if prec in ("bulk", "list", "junk"):
        return f"Precedence: {prec}"
    if msg.get("List-Id") or msg.get("List-Unsubscribe"):
        return "mailing list"
    sender = parseaddr(str(msg.get("From", "")))[1]
    if not sender or _AUTO_SENDERS.match(sender):
        return f"automatic sender {sender or '(none)'}"
    if str(msg.get("Return-Path", "")).strip() == "<>":
        return "empty Return-Path (bounce)"
    return ""


def dmarc_result(msg) -> str:
    """DMARC-Ergebnis aus dem Gmail-Kopfzeilenblock: pass, fail oder "".

    Nur der erste ``Authentication-Results``-Header zaehlt (Gmail fuegt ihn
    beim Empfang oben ein); spaetere koennte der Absender selbst gesetzt
    haben.  Kein DMARC-Eintrag (z. B. Domain ohne DMARC) ergibt "".
    """
    headers = msg.get_all("Authentication-Results") or []
    if not headers:
        return ""
    first = str(headers[0])
    low = first.lower()
    if "mx.google.com" not in low and "google.com" not in low:
        return ""
    m = _DMARC.search(first)
    if not m:
        return ""
    value = m.group(1).lower()
    if value in ("pass", "bestguesspass"):
        return "pass"
    if value == "fail":
        return "fail"
    return ""


def find_call(msg, cfg: GatewayConfig) -> Optional[str]:
    """Rufzeichen aus Delivered-To/X-Original-To/To/Cc, sonst [CALL] im Betreff."""
    for header in ("Delivered-To", "X-Original-To", "To", "Cc"):
        for _name, addr in getaddresses([str(v) for v in msg.get_all(header, [])]):
            call = call_from_address(cfg.reply_pattern, addr)
            if call:
                return call
    for m in _SUBJECT_CALL.finditer(str(msg.get("Subject", ""))):
        token = m.group(1).upper()
        base = token.split("-")[0]
        if re.search(r"[A-Z]", base) and re.search(r"\d", base) and token != "GATEWAY":
            return token
    return None


def referenced_ids(msg) -> list[str]:
    ids: list[str] = []
    for header in ("In-Reply-To", "References"):
        ids += _MSGID.findall(str(msg.get(header, "")))
    return ids


def process_message(raw: bytes, cfg: GatewayConfig, users: Users,
                    sent_lookup, written=None) -> InboundResult:
    """Eine Mail bewerten.  ``sent_lookup(message_id)`` -> gesendete Mail
    (mit ``.call``) oder None."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    sender = parseaddr(str(msg.get("From", "")))[1].strip().lower()
    sender_domain = sender.rpartition("@")[2] if sender else ""
    message_id = str(msg.get("Message-ID", "")).strip()
    res = InboundResult("rejected", sender=sender, message_id=message_id, size=len(raw),
                        sender_domain=sender_domain)
    auto = is_automatic(msg)
    if auto:
        res.reason = auto
        return res
    call = find_call(msg, cfg)
    if not call:
        res.action, res.reason = "undeliverable", "no callsign in recipient or subject"
        return res
    res.call = call
    base = call.split("-")[0]
    replied = any((item := sent_lookup(mid)) is not None
                  and item.call.split("-")[0] == base for mid in referenced_ids(msg))
    entry = users.get(base)
    allowed = bool(entry and sender in entry.allowed_senders)
    # bekannter Briefpartner: das Rufzeichen hat schon ueber das Gateway an
    # diese Adresse geschrieben (gilt auch bei reply_only)
    known = bool(written is not None and written(base, sender))
    mode = cfg.inbound_mode
    # offene Domains (z. B. darc.de): Absender immer willkommen
    open_sender = in_domains(sender, cfg.open_domains)
    # allowed_senders gilt in jedem Modus (mi allow/deny wirkt auch bei reply_only)
    if not (mode == "open" or replied or known or open_sender or allowed):
        res.reason = (f"sender {sender} not allowed for {base} "
                      f"(inbound_mode = {mode})")
        return res
    # DMARC-Faelschung abweisen (nur wenn Gmail ausdruecklich fail meldet)
    dmarc = dmarc_result(msg)
    if cfg.inbound_dmarc and dmarc == "fail":
        res.reason = f"sender {sender} fails DMARC check"
        return res
    # Vertrauenswuerdig: bekannter Briefpartner, freigegebener Absender oder
    # Antwort auf eine eigene Mail mit bestandener DMARC-Pruefung.  Offene
    # Domains allein sind erlaubt, aber unaufgefordert (Tageslimit).
    res.trusted = bool(known or allowed or (replied and dmarc == "pass"))
    text, dropped = _body(msg)
    if cfg.strip_quotes:
        text = strip_quotes(text)
    text = tidy(text, cfg.max_inbound_size)
    if dropped:
        text += f"\n[{dropped} Anhaenge entfernt]" if dropped > 1 else "\n[1 Anhang entfernt]"
    subject = clean_header(str(msg.get("Subject", "")), 120) or "(kein Betreff)"
    res.action = "deliver"
    res.subject = subject
    res.body = text.strip("\n")
    return res
