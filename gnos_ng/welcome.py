"""Begruessungsmail fuer neue Stationen an der Mailserver-Zentrale.

Nur mit ``[meshcom] hub_mode = yes`` aktiv (Master, z. B. DL4QB-2); auf
normalen Client-Stationen bleibt der Mechanismus aus.  Gespeichert wird
allein das Grundrufzeichen (ohne SSID) in ``welcome_seen.json`` neben
``mailbox.db``.

Wichtig: Es zaehlen ausschliesslich echte Verbindungen ueber die HAMNET-
oder UKW-Schnittstelle (AX.25/HAMNET).  MeshCom-Stationen, ueber das
MeshCom-Mailgateway eingelieferte Mails, reine MHeard-Eintraege oder
sonstige Texttreffer werden NICHT uebernommen.  Beim ersten Start (oder bei
veraltetem Dateiformat) wird die Liste allein aus den tatsaechlichen
Verbindungsereignissen in ``gnos.log`` samt Rotationen sowie dem Mail-Monitor
(nur "connected on ...") gefuellt.
Fehler beim Lesen vorhandener Quellen brechen die Initialisierung ab.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Iterable

WELCOME_SUBJECT = "Willkommen bei GNOS-NG / DB0SEP"
WELCOME_BODY = "\n".join([
    "Willkommen im GNOS-NG-Netz! Deine Station ist neu verbunden.",
    "Infos und Anlaufadresse: https://www.qrz.com/db/DB0SEP",
    "Video-Tutorial: https://www.youtube.com/channel/UCyLGbhcqtbWBfpgxeE38jQg",
    "Fragen zur Mailbox oder Bedienung? Einfach hier im Netz melden.",
    "Viel Spass und 73!",
])
WELCOME_FILE = "welcome_seen.json"
FILE_VERSION = 2

_TOKEN_RE = re.compile(r"^[A-Z0-9]+(?:-[0-9]{1,2})?$", re.IGNORECASE)
_AX25_CONNECTED_RE = re.compile(
    r"AX\.25 (?:connected|disconnected): ([^\s,;()]+).*\[port ([^,\]]+)",
    re.IGNORECASE)
_MAILBOX_CONNECT_RE = re.compile(
    r"mailbox: connect ([^\s,;()]+) \[([^,\]]+)", re.IGNORECASE)
_MAILBOX_CONNECTED_ON_RE = re.compile(
    r"Mailbox: ([^\s,;()]+) connected on ([^\s,.]+)", re.IGNORECASE)
_HAMNET_LOGIN_RE = re.compile(
    r"HAMNET: ([^\s,;()]+) logged in from ", re.IGNORECASE)


class HistoryError(Exception):
    """Vorhandene Altquelle konnte nicht sicher gelesen werden."""


def base_call(call: object) -> str:
    """Grundrufzeichen ohne SSID (und ohne Mailadress-Domaene), sonst ""."""
    text = str(call or "").strip().upper()
    if not text:
        return ""
    if "@" in text:
        local, domain = text.split("@", 1)
        if not local or not domain or any(ch.isspace() for ch in domain):
            return ""
        text = local
    if "-" in text:
        base, ssid = text.rsplit("-", 1)
        if not ssid.isdigit() or not 1 <= len(ssid) <= 2:
            return ""
        text = base
    if not _TOKEN_RE.fullmatch(text) or "-" in text:
        return ""
    try:
        from .config import is_valid_callsign
        if is_valid_callsign(text, allow_mesh_ssid=False):
            return text
    except Exception:
        return ""
    return ""


def welcome_msgid(master_call: object, base: object) -> str:
    """Feste Message-ID je Grundrufzeichen (verhindert Doppelversand)."""
    master = base_call(master_call) or str(master_call or "").strip().upper() or "master"
    station = base_call(base) or str(base or "").strip().upper()
    return f"welcome.{station.lower()}@{master.lower()}"


def port_allowed(port) -> bool:
    """True fuer HAMNET- und UKW-AX.25-Ports, nie fuer Kurzwelle."""
    if port is None:
        return False
    eff = (getattr(port, "effective_modem", "") or "").lower()
    mode = (getattr(port, "link_mode", "") or "").lower()
    if eff == "hamnet":
        return True
    if eff == "mercury" or mode == "mercury":
        return False
    return mode == "ax25"


def port_label(port) -> str:
    if port is None:
        return "?"
    eff = (getattr(port, "effective_modem", "") or "").lower()
    if eff == "hamnet":
        return "HAMNET"
    if eff == "mercury" or (getattr(port, "link_mode", "") or "").lower() == "mercury":
        return "KW"
    return "UKW"


def _add_call(out: set[str], token: object) -> None:
    base = base_call(token)
    if base:
        out.add(base)


def _read_text(path: Path) -> str | None:
    """Liest eine vorhandene Datei; None nur, wenn sie nicht existiert."""
    if not path.exists():
        return None
    if not path.is_file():
        raise HistoryError(f"not a regular file: {path}")
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise HistoryError(f"cannot read {path}: {exc}") from exc


def _load_json(path: Path):
    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError as exc:
        raise HistoryError(f"invalid JSON in {path}: {exc}") from exc


def _allowed_port_names(cfg) -> set[str]:
    """Namen der HAMNET-/UKW-Ports (ohne KW/MeshCom).

    Aktuelle Portnamen kommen aus der Konfiguration; bekannte historische
    UKW-Namen (z. B. ``trx``) werden ergaenzt, sofern sie nicht aktuell als
    KW-/MeshCom-Port konfiguriert sind.
    """
    names: set[str] = set()
    modems_ok = {"hamnet", "hamnet-server", "direwolf", "ax25", "kiss",
                 "kiss-tcp"}
    configured_modems: dict[str, str] = {}
    try:
        configured = list(cfg.configured_port_names())
    except Exception:
        configured = []
    for name in configured:
        try:
            pcfg = cfg.port_config(name)
            modem = (getattr(pcfg, "modem", "") or "").strip().lower()
        except Exception:
            modem = ""
        key = str(name).strip().lower()
        configured_modems[key] = modem
        if key and modem in modems_ok:
            names.add(key)
    if not configured_modems:
        try:
            for pcfg in cfg.ports():
                modem = (getattr(pcfg, "modem", "") or "").strip().lower()
                name = (getattr(pcfg, "name", "") or "").strip().lower()
                if not name:
                    continue
                configured_modems[name] = modem
                if modem in modems_ok:
                    names.add(name)
        except Exception:
            pass
    for alias in ("hamnet", "vhf", "ukw", "trx"):
        if alias in configured_modems and configured_modems[alias] not in modems_ok:
            continue
        names.add(alias)
    return names


def _scan_log_text(text: str, out: set[str], allowed_ports: set[str]) -> None:
    for line in text.splitlines():
        m = _AX25_CONNECTED_RE.search(line)
        if m and m.group(2).strip().lower() in allowed_ports:
            _add_call(out, m.group(1))
            continue
        m = _MAILBOX_CONNECT_RE.search(line)
        if m and m.group(2).strip().lower() in allowed_ports:
            tail = line[m.end():]
            band_m = re.match(r"\s*,\s*([^\],\s]+)", tail)
            if not (band_m and band_m.group(1).strip().lower() == "hf"):
                _add_call(out, m.group(1))
            continue
        m = _MAILBOX_CONNECTED_ON_RE.search(line)
        if m and m.group(2).strip().lower() in allowed_ports:
            _add_call(out, m.group(1))
            continue
        m = _HAMNET_LOGIN_RE.search(line)
        if m:
            _add_call(out, m.group(1))


def _scan_logs(log_path: Path, out: set[str], allowed_ports: set[str]) -> None:
    text = _read_text(log_path)
    if text is not None:
        _scan_log_text(text, out, allowed_ports)
    if not log_path.parent.is_dir():
        if log_path.exists():
            raise HistoryError(f"log directory missing: {log_path.parent}")
        return
    rx = re.compile(r"^" + re.escape(log_path.name) + r"\.(\d+)$")
    rotations = []
    try:
        entries = list(log_path.parent.iterdir())
    except OSError as exc:
        raise HistoryError(f"cannot list log directory: {exc}") from exc
    for entry in entries:
        m = rx.match(entry.name)
        if m:
            rotations.append((int(m.group(1)), entry))
    for _num, entry in sorted(rotations, reverse=True):
        text = _read_text(entry)
        if text is not None:
            _scan_log_text(text, out, allowed_ports)


def _scan_mail_monitor(path: Path, out: set[str], allowed_ports: set[str]) -> None:
    text = _read_text(path)
    if text is None:
        return
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except ValueError as exc:
            raise HistoryError(f"invalid JSON line in {path}: {exc}") from exc
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            _scan_log_text(data["text"], out, allowed_ports)


def collect_history_calls(cfg) -> set[str]:
    """Sammelt Grundrufzeichen aus echten HAMNET-/UKW-Verbindungen."""
    out: set[str] = set()
    try:
        mailbox = Path(cfg.mailbox_path).expanduser()
    except Exception as exc:
        raise HistoryError(f"mailbox path: {exc}") from exc
    inst = mailbox.parent
    allowed_ports = _allowed_port_names(cfg)
    try:
        log_path = Path(cfg.get("paths", "log")).expanduser()
    except Exception:
        log_path = inst / "logs" / "gnos.log"
    _scan_logs(log_path, out, allowed_ports)
    _scan_mail_monitor(inst / "mail_monitor.jsonl", out, allowed_ports)
    return {c for c in out if c}


class WelcomeTracker:
    """Persistente Menge bereits bekannter Grundrufzeichen."""

    def __init__(self, path: Path | str, log=None) -> None:
        self.path = Path(path).expanduser()
        self.log = log
        self._lock = threading.RLock()
        self._calls: dict[str, float] = {}
        self._pending: set[str] = set()
        self._loaded = False

    def load(self) -> bool:
        with self._lock:
            if not self.path.is_file():
                self._loaded = False
                return False
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._loaded = False
                return False
            if not isinstance(data, dict) or data.get("version") != FILE_VERSION:
                self._calls = {}
                self._loaded = False
                return False
            items = data.get("calls")
            calls: dict[str, float] = {}
            if isinstance(items, dict):
                for key, val in items.items():
                    base = base_call(key)
                    if base:
                        try:
                            calls[base] = float(val or 0.0)
                        except (TypeError, ValueError):
                            calls[base] = 0.0
            elif isinstance(items, list):
                for key in items:
                    base = base_call(key)
                    if base:
                        calls.setdefault(base, 0.0)
            if not calls:
                self._calls = {}
                self._loaded = False
                return False
            self._calls = calls
            self._loaded = True
            return True

    def initialize(self, known: Iterable[str]) -> int:
        with self._lock:
            for key in known:
                base = base_call(key)
                if base:
                    self._calls.setdefault(base, time.time())
            self._save()
            self._loaded = True
            return len(self._calls)

    def _save(self) -> None:
        data = {"version": FILE_VERSION, "calls": dict(sorted(self._calls.items()))}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def calls(self) -> set[str]:
        with self._lock:
            return set(self._calls)

    def is_seen(self, call: object) -> bool:
        base = base_call(call)
        if not base:
            return True
        with self._lock:
            return base in self._calls or base in self._pending

    def claim(self, call: object) -> bool:
        """Reserviert ein noch unbekanntes Grundrufzeichen (noch ohne Datei)."""
        base = base_call(call)
        if not base:
            return False
        with self._lock:
            if base in self._calls or base in self._pending:
                return False
            self._pending.add(base)
            return True

    def commit(self, call: object) -> None:
        """Uebernimmt die Reservierung dauerhaft in die Datei."""
        base = base_call(call)
        if not base:
            return
        with self._lock:
            self._pending.discard(base)
            self._calls[base] = time.time()
            self._save()

    def abort(self, call: object) -> None:
        """Gibt eine Reservierung frei (Mail konnte nicht eingereiht werden)."""
        base = base_call(call)
        if not base:
            return
        with self._lock:
            self._pending.discard(base)
