"""Mail aufbauen und per SMTP versenden (nur Standardbibliothek).

Zertifikate werden immer geprueft.  Ergebnis ``ok``, ``temp`` (spaeter
wiederholen: 4xx, Netz, Anmeldung, Absender abgelehnt) oder ``perm``
(Empfaenger oder Inhalt dauerhaft abgelehnt).  Das Passwort erscheint nie
im Ergebnistext.
"""

from __future__ import annotations

import logging
import mimetypes
import smtplib
import socket
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Optional

from .address import clean_header
from .config import GatewayConfig


@dataclass
class SendResult:
    kind: str                 # ok | temp | perm
    detail: str = ""
    message_id: str = ""
    gateway_error: bool = False   # Fehler des Gateways (zaehlt zur Abschaltung)


def build_message(cfg: GatewayConfig, call: str, recipient: str, subject: str,
                  body: str, gid: str) -> EmailMessage:
    from ..mail_attachment import unpack
    body, attachment = unpack(body)
    call = clean_header(call, 20).upper()
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.sender_name(call), cfg.smtp.user))
    msg["To"] = recipient
    msg["Reply-To"] = cfg.reply_to(call)
    msg["Subject"] = f"[{call}] {clean_header(subject)}"
    msg["Date"] = formatdate(localtime=True)
    domain = cfg.smtp.user.rpartition("@")[2] or None
    msg["Message-ID"] = make_msgid(idstring=gid.lower(), domain=domain)
    msg["X-gnos-Callsign"] = call
    msg["X-gnos-ID"] = clean_header(gid, 20)
    footer = cfg.footer_text().strip("\n")
    text = body.rstrip("\n") + ("\n\n" + footer if footer else "") + "\n"
    msg.set_content(text, charset="utf-8")
    if attachment is not None:
        ctype, _encoding = mimetypes.guess_type(attachment["name"])
        maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
        msg.add_attachment(attachment["data"], maintype=maintype,
                           subtype=subtype or "octet-stream", filename=attachment["name"])
    return msg


def _hide(text: str, cfg: GatewayConfig) -> str:
    text = " ".join(str(text).split())[:300]
    pw = cfg.smtp.password
    return text.replace(pw, "***") if pw else text


def _code_text(code: int, resp) -> str:
    if isinstance(resp, bytes):
        resp = resp.decode("utf-8", "replace")
    return f"{code} {resp}".strip()


def send_message(cfg: GatewayConfig, msg: EmailMessage, recipient: str,
                 ssl_context: Optional[ssl.SSLContext] = None) -> SendResult:
    """Eine Mail an genau einen Empfaenger senden."""
    smtp_cfg = cfg.smtp
    ctx = ssl_context or ssl.create_default_context()
    try:
        if smtp_cfg.security == "ssl":
            client = smtplib.SMTP_SSL(smtp_cfg.host, smtp_cfg.port,
                                      timeout=smtp_cfg.timeout_s, context=ctx)
        else:
            client = smtplib.SMTP(smtp_cfg.host, smtp_cfg.port,
                                  timeout=smtp_cfg.timeout_s)
        try:
            client.ehlo()
            if smtp_cfg.security == "starttls":
                client.starttls(context=ctx)
                client.ehlo()
            if smtp_cfg.user and smtp_cfg.password:
                client.login(smtp_cfg.user, smtp_cfg.password)
            client.send_message(msg, from_addr=smtp_cfg.user, to_addrs=[recipient])
        finally:
            # Fehler beim QUIT duerfen eine bestaetigte Zustellung nicht umkehren.
            try:
                client.quit()
            except (OSError, smtplib.SMTPException):
                logging.getLogger(__name__).warning("SMTP QUIT failed")
                try:
                    client.close()
                except OSError:
                    pass
        return SendResult("ok", "", str(msg["Message-ID"] or ""))
    except smtplib.SMTPRecipientsRefused as exc:
        code, resp = next(iter(exc.recipients.values()), (0, b""))
        kind = "perm" if code >= 500 else "temp"
        return SendResult(kind, _hide("recipient refused: " + _code_text(code, resp), cfg))
    except smtplib.SMTPAuthenticationError as exc:
        return SendResult("temp", _hide("login failed: " + _code_text(
            exc.smtp_code, exc.smtp_error), cfg), gateway_error=True)
    except smtplib.SMTPSenderRefused as exc:
        return SendResult("temp", _hide("sender refused: " + _code_text(
            exc.smtp_code, exc.smtp_error), cfg), gateway_error=True)
    except smtplib.SMTPDataError as exc:
        kind = "perm" if exc.smtp_code >= 500 else "temp"
        return SendResult(kind, _hide("message refused: " + _code_text(
            exc.smtp_code, exc.smtp_error), cfg), gateway_error=kind == "temp")
    except smtplib.SMTPResponseException as exc:
        return SendResult("temp", _hide("server error: " + _code_text(
            exc.smtp_code, exc.smtp_error), cfg), gateway_error=True)
    except ssl.SSLError as exc:
        return SendResult("temp", _hide(f"TLS error: {exc.reason or exc}", cfg),
                          gateway_error=True)
    except socket.timeout:
        return SendResult("temp", "timeout", gateway_error=True)
    except (OSError, smtplib.SMTPException) as exc:
        return SendResult("temp", _hide(f"{type(exc).__name__}: {exc}", cfg),
                          gateway_error=True)
