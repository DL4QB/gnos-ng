"""``mailgw.ini`` und ``mailgw_users.ini`` lesen, pruefen und pflegen.

Fehlende Schluessel bekommen Standardwerte.  Ungueltige Werte landen in
``GatewayConfig.errors``: das Gateway bleibt dann aus, gnos laeuft weiter.
Passwoerter erscheinen nie in Meldungen.
"""

from __future__ import annotations

import configparser
import os
import tempfile
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .address import call_token, is_valid_address, reply_address

MAILGW_INI = "mailgw.ini"
USERS_INI = "mailgw_users.ini"
PASSWORD_PLACEHOLDER = "APP-PASSWORT-HIER"

SECURITY = ("starttls", "ssl", "none")
ACCESS = ("open", "list")
INBOUND_MODES = ("reply_only", "whitelist", "open")

DEFAULTS = {
    "gateway": {
        "enabled": "false",
        "access": "list",
        "open_domains": "",
        "gateway_call": "",
        "max_message_size": "8000",
        "daily_limit_per_call": "20",
        "inbound_unsolicited_daily": "2",
        "inbound_unsolicited_domain_daily": "2",
        "inbound_dmarc": "true",
        "meshcom_open_daily_limit": "3",
        "max_retries": "5",
        "retry_backoff_s": "60, 300, 900, 3600",
        "gateway_fail_limit": "10",
    },
    "address": {
        "reply_pattern": "gnosgw+{call}@example.org",
        "strip_ssid": "true",
        "from_name": "{CALL} via gnos",
    },
    "footer": {
        "text": "--\\nGesendet ueber Amateurfunk (gnos-Gateway {GATEWAY}).\\n"
                "Inhalte sind nicht vertraulich. Antworten bitte nur als reinen "
                "Text, ohne Anhaenge.",
    },
    "smtp": {
        "host": "smtp.gmail.com",
        "port": "587",
        "security": "starttls",
        "user": "",
        "password": "",
        "timeout_s": "30",
    },
    "imap": {
        "enabled": "false",
        "host": "imap.gmail.com",
        "port": "993",
        "security": "ssl",
        "user": "",
        "password": "",
        "poll_interval_s": "300",
        "use_idle": "false",
        "processed_folder": "gnos-processed",
        "undeliverable_folder": "gnos-unzustellbar",
        "inbound_mode": "reply_only",
        "max_inbound_size": "4000",
        "strip_quotes": "true",
    },
}

_TRUE = ("1", "yes", "true", "on")
_FALSE = ("0", "no", "false", "off")


@dataclass
class ServerConfig:
    host: str = ""
    port: int = 0
    security: str = "starttls"
    user: str = ""
    password: str = ""
    timeout_s: float = 30.0


@dataclass
class GatewayConfig:
    path: Optional[Path] = None
    exists: bool = False
    enabled: bool = False
    access: str = "list"
    open_domains: list = field(default_factory=list)
    gateway_call: str = ""
    max_message_size: int = 8000
    daily_limit_per_call: int = 20
    inbound_unsolicited_daily: int = 2
    inbound_unsolicited_domain_daily: int = 2
    inbound_dmarc: bool = True
    meshcom_open_daily_limit: int = 3
    max_retries: int = 5
    retry_backoff_s: list = field(default_factory=lambda: [60, 300, 900, 3600])
    gateway_fail_limit: int = 10
    reply_pattern: str = "gnosgw+{call}@example.org"
    strip_ssid: bool = True
    from_name: str = "{CALL} via gnos"
    footer: str = ""
    smtp: ServerConfig = field(default_factory=ServerConfig)
    imap: ServerConfig = field(default_factory=ServerConfig)
    imap_enabled: bool = False
    poll_interval_s: int = 300
    use_idle: bool = False
    processed_folder: str = "gnos-processed"
    undeliverable_folder: str = "gnos-unzustellbar"
    inbound_mode: str = "reply_only"
    max_inbound_size: int = 4000
    strip_quotes: bool = True
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def usable(self) -> bool:
        """Eingeschaltet und fehlerfrei."""
        return self.exists and self.enabled and not self.errors

    def backoff(self, attempt: int) -> int:
        """Wartezeit nach dem ``attempt``-ten Fehlversuch (1, 2, ...)."""
        steps = self.retry_backoff_s or [60]
        return steps[min(max(attempt, 1), len(steps)) - 1]

    def reply_to(self, call: str) -> str:
        return reply_address(self.reply_pattern, call, self.strip_ssid)

    def sender_name(self, call: str) -> str:
        return self.from_name.replace("{CALL}", call.upper()).replace(
            "{call}", call.lower())

    def footer_text(self) -> str:
        return self.footer.replace("{GATEWAY}", self.gateway_call)


class _Reader:
    """Liest Werte mit Standard; merkt sich Fehler (ohne Passwoerter)."""

    def __init__(self, cp: configparser.ConfigParser, errors: list) -> None:
        self.cp = cp
        self.errors = errors

    def raw(self, sec: str, key: str) -> str:
        if self.cp.has_option(sec, key):
            return self.cp.get(sec, key).strip()
        return DEFAULTS[sec][key]

    def bool(self, sec: str, key: str) -> bool:
        val = self.raw(sec, key).lower()
        if val in _TRUE:
            return True
        if val not in _FALSE:
            self.errors.append(f"[{sec}] {key}: expected true or false, got {val!r}")
        return False

    def int(self, sec: str, key: str, low: int, high: int = 10 ** 9) -> int:
        val = self.raw(sec, key)
        try:
            num = int(val)
        except ValueError:
            self.errors.append(f"[{sec}] {key}: expected a number, got {val!r}")
            return int(DEFAULTS[sec][key])
        if not low <= num <= high:
            self.errors.append(f"[{sec}] {key}: {num} is out of range {low}..{high}")
            return int(DEFAULTS[sec][key])
        return num

    def choice(self, sec: str, key: str, allowed: tuple) -> str:
        val = self.raw(sec, key).lower()
        if val not in allowed:
            self.errors.append(f"[{sec}] {key}: {val!r} is not one of {', '.join(allowed)}")
            return DEFAULTS[sec][key]
        return val

    def server(self, sec: str) -> ServerConfig:
        return ServerConfig(
            host=self.raw(sec, "host"),
            port=self.int(sec, "port", 1, 65535),
            security=self.choice(sec, "security", SECURITY),
            user=self.raw(sec, "user"),
            password=self.raw(sec, "password"),
            timeout_s=float(self.int(sec, "timeout_s", 1, 600))
            if sec == "smtp" else 30.0,
        )


def _parser() -> configparser.ConfigParser:
    # Kommentare auch hinter Werten (" ; ..."), keine %-Ersetzung
    return configparser.ConfigParser(interpolation=None,
                                     inline_comment_prefixes=(";", "#"))


def check_permissions(path: Path) -> str:
    """Rechte auf 600 setzen, wenn Gruppe/Andere lesen duerfen (nur POSIX).

    Liefert eine Warnung oder "".
    """
    if os.name != "posix" or not path.is_file():
        return ""
    mode = stat.S_IMODE(path.stat().st_mode)
    if not mode & 0o077:
        return ""
    try:
        path.chmod(0o600)
        return f"{path.name} was readable by others ({mode:o}); permissions set to 600"
    except OSError:
        return (f"{path.name} is readable by others ({mode:o}) and could not be "
                f"changed: run chmod 600 {path}")


def load_config(path: Path, station_call: str) -> GatewayConfig:
    """``mailgw.ini`` lesen.  Ohne Datei: Gateway aus, keine Fehler."""
    path = Path(path)
    cfg = GatewayConfig(path=path, gateway_call=station_call.upper())
    if not path.is_file():
        return cfg
    cfg.exists = True
    cp = _parser()
    try:
        cp.read(path, encoding="utf-8-sig")
    except (configparser.Error, OSError, UnicodeDecodeError) as exc:
        cfg.errors.append(f"{path.name} cannot be read: {type(exc).__name__}")
        return cfg
    warn = check_permissions(path)
    if warn:
        cfg.warnings.append(warn)
    r = _Reader(cp, cfg.errors)
    cfg.enabled = r.bool("gateway", "enabled")
    cfg.access = r.choice("gateway", "access", ACCESS)
    domains = []
    for part in r.raw("gateway", "open_domains").replace(";", ",").split(","):
        dom = part.strip().lower().lstrip("@")
        if not dom:
            continue
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", dom):
            cfg.errors.append(f"[gateway] open_domains: {dom!r} is not a domain")
            continue
        domains.append(dom)
    cfg.open_domains = domains
    cfg.gateway_call = (r.raw("gateway", "gateway_call") or station_call).upper()
    cfg.max_message_size = r.int("gateway", "max_message_size", 100, 10 ** 7)
    cfg.daily_limit_per_call = r.int("gateway", "daily_limit_per_call", 0)
    cfg.inbound_unsolicited_daily = r.int("gateway", "inbound_unsolicited_daily", 0)
    cfg.inbound_unsolicited_domain_daily = r.int(
        "gateway", "inbound_unsolicited_domain_daily", 0)
    cfg.inbound_dmarc = r.bool("gateway", "inbound_dmarc")
    cfg.meshcom_open_daily_limit = r.int("gateway", "meshcom_open_daily_limit", 0)
    cfg.max_retries = r.int("gateway", "max_retries", 0, 100)
    cfg.gateway_fail_limit = r.int("gateway", "gateway_fail_limit", 1, 10000)
    raw_backoff = r.raw("gateway", "retry_backoff_s")
    try:
        steps = [int(p) for p in raw_backoff.replace(";", ",").split(",") if p.strip()]
        if not steps or min(steps) < 1:
            raise ValueError
        cfg.retry_backoff_s = steps
    except ValueError:
        cfg.errors.append(f"[gateway] retry_backoff_s: expected seconds like "
                          f"'60, 300, 900', got {raw_backoff!r}")

    cfg.reply_pattern = r.raw("address", "reply_pattern")
    cfg.strip_ssid = r.bool("address", "strip_ssid")
    if cfg.reply_pattern.count("{call}") != 1 or not is_valid_address(
            cfg.reply_pattern.replace("{call}", call_token("DL1ABC", True))):
        cfg.errors.append("[address] reply_pattern: needs exactly one {call} and "
                          f"must give a valid address, got {cfg.reply_pattern!r}")
    cfg.from_name = r.raw("address", "from_name")
    if any(c in cfg.from_name for c in "\r\n\"<>"):
        cfg.errors.append("[address] from_name: no quotes, angle brackets or line breaks")
    cfg.footer = r.raw("footer", "text").replace("\\n", "\n")

    cfg.smtp = r.server("smtp")
    if cfg.enabled:
        if not cfg.smtp.host:
            cfg.errors.append("[smtp] host is empty")
        if not cfg.smtp.user or not is_valid_address(cfg.smtp.user):
            cfg.errors.append("[smtp] user must be the mail address of the gateway account")
        if not cfg.smtp.password or cfg.smtp.password == PASSWORD_PLACEHOLDER:
            cfg.errors.append("[smtp] password is not set")

    cfg.imap = r.server("imap")
    # leer = dieselbe Anmeldung wie beim Versand
    cfg.imap.user = cfg.imap.user or cfg.smtp.user
    cfg.imap.password = cfg.imap.password or cfg.smtp.password
    cfg.imap_enabled = r.bool("imap", "enabled")
    cfg.poll_interval_s = r.int("imap", "poll_interval_s", 30, 86400)
    cfg.use_idle = r.bool("imap", "use_idle")
    cfg.processed_folder = r.raw("imap", "processed_folder")
    cfg.undeliverable_folder = r.raw("imap", "undeliverable_folder")
    cfg.inbound_mode = r.choice("imap", "inbound_mode", INBOUND_MODES)
    cfg.max_inbound_size = r.int("imap", "max_inbound_size", 100, 10 ** 7)
    cfg.strip_quotes = r.bool("imap", "strip_quotes")
    if cfg.imap_enabled and cfg.enabled:
        if not cfg.imap.host:
            cfg.errors.append("[imap] host is empty")
        if not cfg.imap.user:
            cfg.errors.append("[imap] user is empty")
        if not cfg.imap.password or cfg.imap.password == PASSWORD_PLACEHOLDER:
            cfg.errors.append("[imap] password is not set")
        for key in ("processed_folder", "undeliverable_folder"):
            if any(c in getattr(cfg, key) for c in "\r\n\"*%"):
                cfg.errors.append(f"[imap] {key}: no quotes, wildcards or line breaks")
        if cfg.use_idle:
            cfg.warnings.append("[imap] use_idle is not supported (Python imaplib); "
                                f"polling every {cfg.poll_interval_s} s instead")
    for sec in cp.sections():
        if sec not in DEFAULTS:
            cfg.warnings.append(f"unknown section [{sec}] ignored")
            continue
        for key in cp.options(sec):
            if key not in DEFAULTS[sec]:
                cfg.warnings.append(f"[{sec}] unknown key {key} ignored")
    return cfg


# -- mailgw_users.ini ------------------------------------------------------------

USERS_HEADER = """\
; gnos Internet-Mail-Gateway: berechtigte Rufzeichen (ohne SSID)
; Je Rufzeichen ein Abschnitt:
;   send            = true/false  darf Internet-Mail senden (bei access = list)
;   daily_limit     = Mails pro Tag (leer = daily_limit_per_call aus mailgw.ini)
;   allowed_senders = freigeschaltete Absender fuer Antworten, mit Komma getrennt
; gnos schreibt diese Datei selbst (mi allow/deny); Kommentare nur hier im Kopf.
"""


@dataclass
class UserEntry:
    send: bool = False
    daily_limit: Optional[int] = None
    allowed_senders: list = field(default_factory=list)


class Users:
    """Rufzeichenliste; Schluessel ist das Grundrufzeichen in Grossbuchstaben."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.entries: dict[str, UserEntry] = {}
        self.header = USERS_HEADER
        self.errors: list[str] = []
        self.load()

    @staticmethod
    def key(call: str) -> str:
        return call.strip().upper().split("-", 1)[0]

    def _stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def refresh(self) -> None:
        """Von Hand geaenderte Datei ohne 'mi reload' uebernehmen."""
        if self._stamp() != getattr(self, "_loaded", None):
            self.load()

    def load(self) -> None:
        self.entries = {}
        self.errors = []
        self._loaded = self._stamp()
        if not self.path.is_file():
            return
        try:
            text = self.path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            self.errors.append(f"{self.path.name} cannot be read: {exc.strerror}")
            return
        head = []
        for line in text.splitlines():
            if line.strip().startswith("["):
                break
            head.append(line)
        if any(line.strip() for line in head):
            self.header = "\n".join(head).rstrip("\n") + "\n"
        cp = _parser()
        try:
            cp.read_string(text)
        except configparser.Error as exc:
            self.errors.append(f"{self.path.name}: {type(exc).__name__}")
            return
        errors: list = []
        for sec in cp.sections():
            entry = UserEntry()
            val = cp.get(sec, "send", fallback="true").strip().lower()
            if val not in _TRUE + _FALSE:
                errors.append(f"[{sec}] send: expected true or false, got {val!r}")
            entry.send = val in _TRUE
            lim = cp.get(sec, "daily_limit", fallback="").strip()
            if lim:
                if lim.isdigit():
                    entry.daily_limit = int(lim)
                else:
                    errors.append(f"[{sec}] daily_limit: expected a number, got {lim!r}")
            senders = cp.get(sec, "allowed_senders", fallback="")
            entry.allowed_senders = [s.strip().lower() for s in senders.split(",")
                                     if s.strip()]
            self.entries[self.key(sec)] = entry
        self.errors.extend(f"{self.path.name} {e}" for e in errors)

    def get(self, call: str) -> Optional[UserEntry]:
        return self.entries.get(self.key(call))

    def may_send(self, call: str) -> bool:
        entry = self.get(call)
        return bool(entry and entry.send)

    def allow(self, call: str, address: str) -> bool:
        """Absender freischalten; False, wenn schon freigeschaltet."""
        self.load()          # Aenderungen von Hand nicht ueberschreiben
        entry = self.entries.setdefault(self.key(call), UserEntry())
        address = address.strip().lower()
        if address in entry.allowed_senders:
            return False
        entry.allowed_senders.append(address)
        self.save()
        return True

    def grant(self, call: str) -> bool:
        """Rufzeichen darf senden (send = true); False, wenn es das schon durfte."""
        self.load()          # Aenderungen von Hand nicht ueberschreiben
        entry = self.entries.setdefault(self.key(call), UserEntry())
        if entry.send:
            return False
        entry.send = True
        self.save()
        return True

    def deny(self, call: str, address: str) -> bool:
        self.load()          # Aenderungen von Hand nicht ueberschreiben
        entry = self.get(call)
        address = address.strip().lower()
        if not entry or address not in entry.allowed_senders:
            return False
        entry.allowed_senders.remove(address)
        self.save()
        return True

    def save(self) -> None:
        lines = [self.header.rstrip("\n"), ""]
        for call in sorted(self.entries):
            e = self.entries[call]
            lines.append(f"[{call}]")
            lines.append(f"send = {'true' if e.send else 'false'}")
            if e.daily_limit is not None:
                lines.append(f"daily_limit = {e.daily_limit}")
            lines.append(f"allowed_senders = {', '.join(e.allowed_senders)}")
            lines.append("")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write("\n".join(lines))
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self._loaded = self._stamp()
