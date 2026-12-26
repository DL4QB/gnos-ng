"""Sperrliste fuer Rufzeichen (nur administrativ, zentrale Station).

Gespeichert in der gnos.ini unter ``[block] calls = ...`` (bewusst nicht in
DEFAULTS, Setup, Beispielen oder Handbuechern).  Ein gesperrtes Grundruf-
zeichen gilt fuer alle SSIDs: die Station darf in gnos keine Mails mehr
einliefern, keine Abfragen (m?, m?g) stellen und ueber die anderen
Mail-Dienste (HAMNET, AX.25-Mailbox, SMTP, MeshCom) nicht mehr kommunizieren.
Die Absenderstation bekommt einen Hinweis mit Kontaktadresse.
"""

from __future__ import annotations

import re
from typing import Optional

SECTION = "block"
KEY = "calls"
CONTACT = "dl4qb@darc.de"

# Hinweis an die Station (Funknutzer deutsch, ohne Umlaute).
BLOCK_NOTICE = "Rufzeichen temporaer gesperrt - bitte an dl4qb@darc.de wenden"
PICKUP_LOCK_NOTICE = "no mail - 15 min gesperrt, bitte an dl4qb@darc.de wenden"

_SPLIT_RE = re.compile(r"[\s,;]+")


def base_call(call: object) -> str:
    """Grundrufzeichen (ohne SSID), gross; leer bei unbrauchbarer Eingabe."""
    text = str(call or "").strip().upper()
    if not text:
        return ""
    return text.split("-", 1)[0]


def normalize_call(call: object) -> str:
    """Gueltiges Grundrufzeichen fuer die Sperrliste, sonst leer."""
    base = base_call(call)
    if not base:
        return ""
    try:
        from .config import is_valid_callsign
        ok = is_valid_callsign(base, allow_mesh_ssid=False)
    except Exception:
        ok = bool(re.match(r"^(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{3,7}$", base))
    return base if ok else ""


def parse(value: object) -> list[str]:
    """Liste aus dem INI-Wert; SSIDs entfallen, Dubletten werden entfernt."""
    out: list[str] = []
    for item in _SPLIT_RE.split(str(value or "")):
        base = normalize_call(item)
        if base and base not in out:
            out.append(base)
    return out


def blocked(cfg) -> list[str]:
    return parse(cfg.get(SECTION, KEY, ""))


def is_blocked(cfg, call: object) -> bool:
    base = base_call(call)
    if not base:
        return False
    raw = cfg.get(SECTION, KEY, "")
    if not raw.strip():
        return False
    return base in parse(raw)


def add_call(cfg, call: object) -> tuple[bool, str]:
    base = normalize_call(call)
    if not base:
        return False, f"invalid callsign: {call!r}"
    calls = blocked(cfg)
    if base in calls:
        return False, f"{base} is already blocked"
    calls.append(base)
    cfg.set(SECTION, KEY, ", ".join(calls))
    cfg.save()
    return True, ""


def remove_call(cfg, call: object) -> tuple[bool, str]:
    base = normalize_call(call)
    if not base:
        return False, f"invalid callsign: {call!r}"
    calls = blocked(cfg)
    if base not in calls:
        return False, f"{base} is not blocked"
    calls.remove(base)
    if calls:
        cfg.set(SECTION, KEY, ", ".join(calls))
    else:
        cfg.remove_option(SECTION, KEY)
    cfg.save()
    return True, ""


def _same_base(value: object, base: str) -> bool:
    return base_call(value) == base


def drop_sessions(app, call: object) -> None:
    """Laufende Sitzungen und MeshCom-Zustaende eines gesperrten Rufzeichens
    beenden (alle SSIDs).  Fehler einzelner Dienste stoeren das Sperren nicht."""
    base = base_call(call)
    if not base:
        return
    # HAMNET-Server: angemeldete Clients des Grundrufzeichens trennen.
    for port in list(getattr(app, "ports", {}).values()):
        cfg = getattr(port, "cfg", None)
        transport = getattr(port, "transport", None)
        if getattr(cfg, "modem", "") == "hamnet-server" and transport is not None:
            drop = getattr(transport, "drop_call", None)
            if callable(drop):
                try:
                    drop(base, "blocked")
                except Exception:
                    pass
        # Laufende Mailbox-/BBS- und SMTP-Verbindungen zu dem Rufzeichen trennen.
        for slot in list(getattr(port, "slots", None) or []):
            box = getattr(getattr(slot, "session", None), "box", None)
            link = getattr(box, "link", None) or getattr(slot, "link", None)
            peer = ""
            if box is not None:
                peer = str(getattr(box, "call", "") or "")
            if not peer and link is not None:
                peer = str(getattr(link, "peer_call", "") or "")
            purpose = str(getattr(slot, "purpose", "") or "")
            if (link is not None and _same_base(peer, base)
                    and (box is not None or purpose in ("smtp", "box", "bbsync"))):
                disc = getattr(link, "disconnect", None)
                if callable(disc):
                    try:
                        disc()
                    except Exception:
                        pass
    # Laufende SMTP-Verbindung einer gesperrten Gegenstelle trennen.
    smtp = getattr(app, "smtp_server", None)
    if smtp is not None and _same_base(getattr(smtp, "remote_call", ""), base):
        link = getattr(app, "link", None)
        disc = getattr(link, "disconnect", None)
        if callable(disc):
            try:
                disc()
            except Exception:
                pass
    # MeshCom: laufende Uebertragungen und Abholzustand verwerfen.
    gm_out = getattr(app, "_gm_out", None)
    if isinstance(gm_out, dict):
        for key in list(gm_out):
            if _same_base(key, base):
                gm_out.pop(key, None)
    fwd_rx = getattr(app, "_fwd_rx", None)
    if isinstance(fwd_rx, dict):
        for key in list(fwd_rx):
            if _same_base(key, base):
                fwd_rx.pop(key, None)
    paging = getattr(app, "_mesh_paging", None)
    if isinstance(paging, dict):
        paging.pop(base, None)
    nomail = getattr(app, "_mesh_nomail", None)
    if isinstance(nomail, dict):
        nomail.pop(base, None)
    logged = getattr(app, "_mesh_nomail_logged", None)
    if isinstance(logged, set):
        logged.discard(base)
