"""Begruessungsmail fuer neue Stationen an der Mailserver-Zentrale.

Nur mit ``[meshcom] hub_mode = yes`` aktiv (Master, z. B. DL4QB-2); auf
normalen Client-Stationen bleibt der Mechanismus aus.  Gespeichert wird
allein das Grundrufzeichen (ohne SSID) in ``welcome_seen.json`` neben
``mailbox.db``.  Beim ersten Start wird die Liste aus den vorhandenen
Quellen (MHeard, Maildatenbank, Mesh-Datenbank, Protokolle, Rundrufe usw.)
gefuellt, damit bereits bekannte Stationen keine Begruessung erhalten.
Fehler beim Lesen vorhandener Quellen brechen die Initialisierung ab, damit
die Funktion nicht mit einer unvollstaendigen Historie scharf wird.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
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

# Rufzeichen-Tokens in Protokollzeilen (auch Ziffern-Praefixe wie 2E0ABC).
_TOKEN_RE = re.compile(r"^[A-Z0-9]+(?:-[0-9]{1,2})?$", re.IGNORECASE)
_LOG_PATTERNS = (
    re.compile(r"AX\.25 connected: ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"AX\.25 disconnected: ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"gnos_ng(?:\.[a-z_]+)?: (?:relay: )?calling ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"mailbox: connect ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"mailbox: HELLO from ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"Mailbox: ([^\s,;()]+) connected", re.IGNORECASE),
    re.compile(r"HAMNET: ([^\s,;()]+) logged in", re.IGNORECASE),
    re.compile(r"SMTP connection to ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"Incoming mail from ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"NEW MAIL: mail from ([^\s,;()]+)", re.IGNORECASE),
    re.compile(r"mailgw: .*? mail from ([^\s,;()]+) ", re.IGNORECASE),
    re.compile(r"([A-Z0-9-]+) asks for mail", re.IGNORECASE),
    re.compile(r"BBS fwd (?:rx|tx) \(([^)]+)\)", re.IGNORECASE),
    re.compile(r"MESH RX ([^\s:]+)", re.IGNORECASE),
)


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


def _collect_json_calls(obj, out: set[str], keys: set[str] | None = None) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            k = str(key).lower()
            if keys is not None and k not in keys:
                if isinstance(value, (dict, list)):
                    _collect_json_calls(value, out, keys)
                continue
            if isinstance(value, str):
                if k in ("path", "via"):
                    for part in re.split(r"[\s,]+", value):
                        _add_call(out, part)
                else:
                    _add_call(out, value)
            elif isinstance(value, (dict, list)):
                _collect_json_calls(value, out, keys)
    elif isinstance(obj, list):
        for item in obj:
            _collect_json_calls(item, out, keys)
    elif isinstance(obj, str):
        _add_call(out, obj)


def _scan_mheard(path: Path, out: set[str]) -> None:
    data = _load_json(path)
    if data is None:
        return
    if not isinstance(data, list):
        raise HistoryError(f"unexpected mheard format: {path}")
    for item in data:
        if isinstance(item, dict):
            call = str(item.get("call", "") or "")
            try:
                ssid = int(item.get("ssid", 0) or 0)
            except (TypeError, ValueError):
                ssid = 0
            _add_call(out, f"{call}-{ssid}" if ssid else call)
        elif isinstance(item, str):
            _add_call(out, item)


def _scan_sqlite(path: Path, queries: Iterable[str], out: set[str],
                 required_tables: Iterable[str] = ()) -> None:
    if not path.exists():
        return
    if not path.is_file():
        raise HistoryError(f"not a regular file: {path}")
    try:
        conn = sqlite3.connect(str(path), timeout=1.0)
    except sqlite3.Error as exc:
        raise HistoryError(f"cannot open {path}: {exc}") from exc
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in required_tables if t not in tables]
        if missing:
            raise HistoryError(f"unexpected schema in {path}: missing {', '.join(missing)}")
        for query in queries:
            try:
                rows = conn.execute(query).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    continue
                raise HistoryError(f"cannot read {path}: {exc}") from exc
            except sqlite3.Error as exc:
                raise HistoryError(f"cannot read {path}: {exc}") from exc
            for row in rows:
                for value in row:
                    _collect_db_value(value, out)
    finally:
        conn.close()


def _collect_db_value(value, out: set[str]) -> None:
    if value is None:
        return
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return
    if isinstance(value, (int, float)):
        return
    text = str(value).strip()
    if not text:
        return
    base = base_call(text)
    if base:
        out.add(base)
        return
    if text.startswith(("{", "[")):
        try:
            _collect_json_calls(json.loads(text), out)
        except ValueError:
            pass


def _extract_log_calls(text: str, out: set[str]) -> None:
    for pattern in _LOG_PATTERNS:
        for match in pattern.finditer(text):
            _add_call(out, match.group(1))


def _scan_log(path: Path, out: set[str]) -> None:
    text = _read_text(path)
    if text is None:
        return
    _extract_log_calls(text, out)


def _scan_logs(log_path: Path, out: set[str]) -> None:
    _scan_log(log_path, out)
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
        _scan_log(entry, out)


def _scan_convers_log(path: Path, out: set[str]) -> None:
    text = _read_text(path)
    if text is None:
        return
    rx = re.compile(r"^\S+\s+\S+\s+([A-Za-z0-9-]+)>", re.MULTILINE)
    for match in rx.finditer(text):
        _add_call(out, match.group(1))


def _scan_meshcom_stream(path: Path, out: set[str]) -> None:
    text = _read_text(path)
    if text is None:
        return
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        try:
            data = json.loads(parts[2])
        except ValueError as exc:
            raise HistoryError(f"invalid JSON line in {path}: {exc}") from exc
        if isinstance(data, dict):
            _collect_json_calls(data, out, {"src", "dst"})


def _scan_mail_monitor(path: Path, out: set[str]) -> None:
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
            _extract_log_calls(data["text"], out)


def _scan_json_file(path: Path, out: set[str], keys: set[str] | None = None) -> None:
    data = _load_json(path)
    if data is not None:
        _collect_json_calls(data, out, keys)


def _scan_mesh_dm_history(path: Path, out: set[str]) -> None:
    data = _load_json(path)
    if data is None:
        return
    if not isinstance(data, dict):
        raise HistoryError(f"unexpected mesh dm history format: {path}")
    _add_call(out, data.get("target", ""))
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise HistoryError(f"unexpected mesh dm entries format: {path}")
    for item in entries:
        if isinstance(item, list):
            for value in item[:4]:
                if isinstance(value, str):
                    _add_call(out, value)
        elif isinstance(item, dict):
            _collect_json_calls(item, out, {"src", "dst", "from", "to", "call"})


def _scan_ini_calls(path: Path, out: set[str]) -> None:
    text = _read_text(path)
    if text is None:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        for token in re.split(r"[\s=,]+", line):
            _add_call(out, token)


def collect_history_calls(cfg) -> set[str]:
    """Sammelt Grundrufzeichen aus allen vorhandenen Altquellen."""
    out: set[str] = set()
    try:
        mailbox = Path(cfg.mailbox_path).expanduser()
    except Exception as exc:
        raise HistoryError(f"mailbox path: {exc}") from exc
    inst = mailbox.parent
    try:
        mheard = Path(cfg.get("paths", "mheard")).expanduser()
    except Exception:
        mheard = inst / "mheard.json"
    _scan_mheard(mheard, out)

    _scan_sqlite(mailbox, [
        "SELECT from_call, to_call FROM messages",
        "SELECT call FROM radio_state",
    ], out, required_tables=("messages",))
    mesh_db = (inst / "mesh.db" if mailbox.stem == "mailbox"
               else inst / (mailbox.stem + "-mesh.db"))
    _scan_sqlite(mesh_db, [
        "SELECT call FROM neighbors",
        "SELECT dest, data FROM routes",
        "SELECT orig FROM ack_req",
    ], out, required_tables=("neighbors", "routes"))

    _scan_json_file(inst / "broadcasts.json", out, {"call", "from", "src"})
    _scan_json_file(inst / "mesh_live.json", out, {"src", "dst"})
    _scan_mesh_dm_history(inst / "mesh_dm_history.json", out)
    _scan_json_file(inst / "bc_block.json", out, {"call"})
    _scan_json_file(inst / "bc_deleted.json", out, {"call"})
    _scan_convers_log(inst / "convers_room.log", out)
    _scan_meshcom_stream(inst / "meshcom_stream.log", out)
    _scan_mail_monitor(inst / "mail_monitor.jsonl", out)
    for name in ("bbs_users.ini", "mailgw_users.ini", "bbs_fwd.ini"):
        _scan_ini_calls(inst / name, out)

    try:
        log_path = Path(cfg.get("paths", "log")).expanduser()
    except Exception:
        log_path = inst / "logs" / "gnos.log"
    _scan_logs(log_path, out)
    try:
        blocked = str(cfg.get("block", "calls", "") or "")
    except Exception:
        blocked = ""
    for token in re.split(r"[\s,]+", blocked):
        _add_call(out, token)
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
            items = data.get("calls") if isinstance(data, dict) else data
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
        data = {"version": 1, "calls": dict(sorted(self._calls.items()))}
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
