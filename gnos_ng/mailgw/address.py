"""E-Mail-Adressen pruefen und die Rueckadresse aus ``reply_pattern``.

``{call}`` steht fuer das Rufzeichen in Kleinbuchstaben (mit ``strip_ssid``
ohne SSID).  Rueckweg Adresse -> Rufzeichen ueber dasselbe Muster; Gross-/
Kleinschreibung egal, bei Gmail auch Punkte im Benutzernamen.
"""

from __future__ import annotations

import re
from typing import Optional

MAX_ADDRESS = 254
_LOCAL = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
ADDRESS_RE = re.compile(rf"^{_LOCAL}@(?:{_LABEL}\.)+[A-Za-z]{{2,63}}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
GMAIL_DOMAINS = ("gmail.com", "googlemail.com")
# Rufzeichen wie meshcom.valid_call, klein: Grundrufzeichen und SSID
_CALL = r"[a-z0-9]{1,7}(?:-[0-9]{1,2})?"
# Betreff einer gnos-Mail an das Gateway: "[GATEWAY] <adresse>: <Betreff>",
# auch als Antwort ("Re: [GATEWAY] ...").  Gleiche Zeile wie in
# MailGatewayMixin.parse_forward_subject (zentral gepflegt).
FORWARD_RE = re.compile(r"^\s*((?:(?:re|aw|fwd?|wg)\s*:\s*)*)\[GATEWAY\]\s+"
                        r"([^\s:\[\]]+@[^\s:\[\]]+)\s*:\s*(.*)$", re.I)


def is_valid_address(text: str) -> bool:
    """Plausible Adresse ``local@domain.tld``; nie Leerzeichen oder CR/LF."""
    text = text or ""
    return len(text) <= MAX_ADDRESS and bool(ADDRESS_RE.match(text))


def in_domains(address: str, domains) -> bool:
    """Adresse gehoert zu einer der Domains (auch Subdomain, z. B. x.darc.de)."""
    host = (address or "").strip().lower().rpartition("@")[2]
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in domains)


def has_header_break(text: str) -> bool:
    """Enthaelt Zeilenumbrueche oder Steuerzeichen (Header-Injection)."""
    return bool(_CONTROL.search(text or ""))


def clean_header(text: str, limit: int = 200) -> str:
    """Eine Kopfzeile: Steuerzeichen raus, Leerraum zusammenfassen."""
    return " ".join(_CONTROL.sub(" ", text or "").split())[:limit]


def call_token(call: str, strip_ssid: bool = True) -> str:
    call = (call or "").strip().lower()
    return call.split("-", 1)[0] if strip_ssid else call


def reply_address(pattern: str, call: str, strip_ssid: bool = True) -> str:
    return pattern.replace("{call}", call_token(call, strip_ssid))


def _normalize(address: str) -> tuple[str, str]:
    local, _, domain = address.strip().lower().rpartition("@")
    if domain in GMAIL_DOMAINS:
        domain = "gmail.com"
        local = local.replace(".", "")
    return local, domain


def gateway_subject(subject: str) -> bool:
    """True, wenn der Betreff eine Gateway-Weiterleitung ist.

    Gleiches Muster wie ``parse_forward_subject`` (``[GATEWAY] adresse: ...``,
    auch als Antwort ``Re: [GATEWAY] ...``).  Nur bei solchen Mails uebernimmt
    das Internet-Mail-Gateway den Absender ungeprueft in den Internet-Versand.
    """
    return FORWARD_RE.match(subject or "") is not None


def gateway_sender_ok(sender: str, delivered_by: str) -> bool:
    """Absender und einliefernde Gegenstelle haben dasselbe Grundrufzeichen.

    ``delivered_by`` ist die Station, ueber deren Verbindung die Mail hereinkam
    (SMTP-Peer, GNOS/1-MAIL-Gegenstelle, MeshCom-Absender oder Forward-Partner).
    Leer (alte Aufrufer/Tests ohne Gegenstelle) heisst: keine Pruefung moeglich.
    """
    if not delivered_by:
        return False
    return bool(sender) and call_token(sender) == call_token(delivered_by)


def call_from_address(pattern: str, address: str) -> Optional[str]:
    """Rufzeichen (gross) aus einer Rueckadresse nach ``pattern`` oder None."""
    if "{call}" not in pattern or "@" not in (address or ""):
        return None
    p_local, p_domain = _normalize(pattern.replace("{call}", "\0"))
    a_local, a_domain = _normalize(address)
    if "\0" in p_domain:
        # Rufzeichen in der Domain (z. B. gw@{call}.example.org)
        p_full, a_full = f"{p_local}@{p_domain}", f"{a_local}@{a_domain}"
    else:
        if p_domain != a_domain:
            return None
        p_full, a_full = p_local, a_local
    before, _, after = p_full.partition("\0")
    m = re.fullmatch(re.escape(before) + f"({_CALL})" + re.escape(after), a_full)
    if not m:
        return None
    call = m.group(1).upper()
    if not (re.search(r"[A-Z]", call.split("-")[0]) and re.search(r"\d", call)):
        return None
    return call
