"""Postfach des Gateways per IMAP abrufen (nur Standardbibliothek).

Ein Abruf: anmelden, INBOX waehlen, ungelesene Mails holen, jede bewerten
lassen, danach als gelesen markieren und in den Zielordner verschieben.
Zertifikate werden immer geprueft.  Fehler kommen als Text zurueck, nie
mit Passwort.
"""

from __future__ import annotations

import imaplib
import socket
import ssl
from typing import Callable, Optional

from .config import GatewayConfig


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


class ImapError(Exception):
    pass


_MAX_RAW_MESSAGE = 10 * 1024 * 1024


def _ok(typ, data, what: str):
    if typ != "OK":
        detail = b" ".join(d for d in data if isinstance(d, bytes)).decode("utf-8", "replace")
        raise ImapError(f"{what}: {detail[:200]}")
    return data


def connect(cfg: GatewayConfig, ssl_context: Optional[ssl.SSLContext] = None):
    imap_cfg = cfg.imap
    ctx = ssl_context or ssl.create_default_context()
    timeout = 30
    if imap_cfg.security == "ssl":
        client = imaplib.IMAP4_SSL(imap_cfg.host, imap_cfg.port, ssl_context=ctx,
                                   timeout=timeout)
    else:
        client = imaplib.IMAP4(imap_cfg.host, imap_cfg.port, timeout=timeout)
    try:
        if imap_cfg.security == "starttls":
            _ok(*client.starttls(ssl_context=ctx), "STARTTLS")
        _ok(*client.login(imap_cfg.user, imap_cfg.password), "login")
    except BaseException:
        # gescheiterte Anmeldung: Verbindung nicht offen lassen
        try:
            client.shutdown()
        except Exception:
            pass
        raise
    return client


def fetch_new(cfg: GatewayConfig, handle: Callable[[bytes], str],
              ssl_context: Optional[ssl.SSLContext] = None,
              limit: int = 50) -> tuple[int, str]:
    """Ungelesene Mails verarbeiten.  ``handle(raw)`` liefert den Zielordner
    ("" = nur als gelesen markieren).  Ergebnis (Anzahl, Fehlertext)."""
    count = 0
    try:
        client = connect(cfg, ssl_context)
    except (OSError, imaplib.IMAP4.error, ImapError, ssl.SSLError) as exc:
        return 0, _hide(cfg, exc)
    try:
        _ok(*client.select("INBOX"), "select INBOX")
        typ, data = client.uid("SEARCH", None, "UNSEEN", "UNDELETED")
        uids = (_ok(typ, data, "search")[0] or b"").split()[:limit]
        capabilities = {cap.upper() for cap in client.capabilities}
        made: set[str] = set()
        for uid in uids:
            typ, data = client.uid("FETCH", uid, f"(BODY.PEEK[]<0.{_MAX_RAW_MESSAGE + 1}>)")
            _ok(typ, data, "fetch")
            raw = next((d[1] for d in data if isinstance(d, tuple)), None)
            if raw is None:
                continue
            folder = cfg.undeliverable_folder if len(raw) > _MAX_RAW_MESSAGE else handle(raw)
            if folder:
                if folder not in made:
                    client.create(_quote(folder))        # vorhanden: egal
                    made.add(folder)
                if "MOVE" in capabilities:
                    _ok(*client.uid("MOVE", uid, _quote(folder)), "move")
                    count += 1
                    continue
                _ok(*client.uid("COPY", uid, _quote(folder)), "copy")
            flags = "(\\Seen \\Deleted)" if folder and "UIDPLUS" in capabilities else "(\\Seen)"
            _ok(*client.uid("STORE", uid, "+FLAGS.SILENT", flags), "store flags")
            if folder and "UIDPLUS" in capabilities:
                _ok(*client.uid("EXPUNGE", uid), "expunge UID")
            count += 1
        return count, ""
    except (OSError, imaplib.IMAP4.error, ImapError, ssl.SSLError) as exc:
        return count, _hide(cfg, exc)
    finally:
        try:
            client.logout()
        except Exception:
            pass


def _hide(cfg: GatewayConfig, exc: Exception) -> str:
    if isinstance(exc, socket.timeout):
        text = "timeout"
    elif isinstance(exc, ssl.SSLError):
        text = f"TLS error: {exc.reason or exc}"
    else:
        text = f"{type(exc).__name__}: {exc}"
    text = " ".join(text.split())[:300]
    pw = cfg.imap.password
    return text.replace(pw, "***") if pw else text


