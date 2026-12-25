"""Persistente Warteschlange des Mail-Gateways (``mailgw.db``).

Uebersteht Neustarts; dazu Tageszaehler, Fehlerzaehler und die Message-IDs
gesendeter Mails (fuer Antworten in Phase 2).  Der Mailtext liegt nur hier,
nie im Log.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    gid         TEXT NOT NULL UNIQUE,
    call        TEXT NOT NULL,
    base        TEXT NOT NULL,
    recipient   TEXT NOT NULL,
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    origin      TEXT NOT NULL DEFAULT '',
    created     REAL NOT NULL,
    state       TEXT NOT NULL DEFAULT 'queued',
    attempts    INTEGER NOT NULL DEFAULT 0,
    next_try    REAL NOT NULL DEFAULT 0,
    last_error  TEXT NOT NULL DEFAULT '',
    message_id  TEXT NOT NULL DEFAULT '',
    finished    REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state, next_try);
CREATE INDEX IF NOT EXISTS idx_outbox_base ON outbox(base, created);
CREATE TABLE IF NOT EXISTS inbound (
    message_id  TEXT PRIMARY KEY,
    call        TEXT NOT NULL DEFAULT '',
    sender      TEXT NOT NULL DEFAULT '',
    result      TEXT NOT NULL DEFAULT '',
    at          REAL NOT NULL,
    reason      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS inbound_unsolicited (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL NOT NULL,
    base    TEXT NOT NULL,
    sender  TEXT NOT NULL DEFAULT '',
    domain  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_inbound_unsolicited_base ON inbound_unsolicited(base, ts);
CREATE INDEX IF NOT EXISTS idx_inbound_unsolicited_domain
    ON inbound_unsolicited(domain, ts);
CREATE TABLE IF NOT EXISTS requests (
    base    TEXT PRIMARY KEY,
    call    TEXT NOT NULL DEFAULT '',
    origin  TEXT NOT NULL DEFAULT '',
    at      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gw_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


@dataclass
class QueueItem:
    gid: str
    call: str
    recipient: str
    subject: str
    body: str
    size: int
    origin: str
    created: float
    state: str
    attempts: int
    next_try: float
    last_error: str
    message_id: str
    finished: float


def local_midnight(now: float) -> float:
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


class GatewayQueue:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            # Bestehende Datenbanken: Spalte reason nachtragen (Grund der Ablehnung)
            cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(inbound)")}
            if "reason" not in cols:
                self._conn.execute(
                    "ALTER TABLE inbound ADD COLUMN reason TEXT NOT NULL DEFAULT ''")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _item(row: sqlite3.Row) -> QueueItem:
        return QueueItem(row["gid"], row["call"], row["recipient"], row["subject"],
                         row["body"], row["size"], row["origin"], row["created"],
                         row["state"], row["attempts"], row["next_try"],
                         row["last_error"], row["message_id"], row["finished"])

    def add(self, call: str, recipient: str, subject: str, body: str,
            origin: str = "", now: Optional[float] = None,
            limit: Optional[int] = None) -> Optional[QueueItem]:
        """Einlieferung vormerken; liefert das Element oder ``None``.

        Mit ``limit`` wird die Tagesquote (angenommene Einlieferungen des
        Grundrufzeichens) in derselben Sperre geprueft und belegt.  Liefert
        ``None``, wenn die Quote bereits erreicht ist (Befund M14).

        Die Quote zaehlt angenommene Einlieferungen, nicht erfolgreiche
        Sendungen: auch spaeter dauerhaft fehlgeschlagene Mails verbrauchen
        das Tageskontingent (Flutschutz, Befund N08).
        """
        now = time.time() if now is None else now
        call = call.strip().upper()
        base = call.split("-", 1)[0]
        size = len(subject.encode("utf-8")) + len(body.encode("utf-8"))
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if limit and self._count_today_locked(base, now) >= limit:
                return None
            while True:
                gid = "G" + uuid.uuid4().hex[:6].upper()
                if self._get_locked(gid) is None:
                    break
            self._conn.execute(
                """INSERT INTO outbox (gid, call, base, recipient, subject, body, size,
                   origin, created, next_try) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (gid, call, base, recipient, subject, body, size,
                 origin, now, now))
            return self._get_locked(gid)

    def get(self, gid: str) -> Optional[QueueItem]:
        with self._lock:
            return self._get_locked(gid.strip().upper())

    def _get_locked(self, gid: str) -> Optional[QueueItem]:
        row = self._conn.execute("SELECT * FROM outbox WHERE gid=?",
                                 (gid,)).fetchone()
        return self._item(row) if row else None

    def count_today(self, call: str, now: Optional[float] = None) -> int:
        """Angenommene Einlieferungen des Grundrufzeichens am heutigen Tag.

        Zaehlt alle ``outbox``-Eintraege seit Mitternacht unabhaengig vom
        Zustand: auch dauerhaft fehlgeschlagene Sendungen verbrauchen das
        Tageskontingent (Flutschutz, Befund N08).
        """
        now = time.time() if now is None else now
        with self._lock:
            return self._count_today_locked(call.strip().upper().split("-", 1)[0], now)

    def _count_today_locked(self, base: str, now: float) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM outbox WHERE base=? AND created>=?",
            (base, local_midnight(now))).fetchone()[0]

    def count_today_open_meshcom(self, call: str, domains, now: Optional[float] = None) -> int:
        """Heute per MeshCom an offene Domains angenommene Einlieferungen."""
        from .address import in_domains
        now = time.time() if now is None else now
        base = call.strip().upper().split("-", 1)[0]
        with self._lock:
            rows = self._conn.execute(
                "SELECT recipient FROM outbox WHERE base=? AND origin='meshcom' "
                "AND created>=?", (base, local_midnight(now))).fetchall()
        return sum(1 for row in rows if in_domains(row["recipient"], domains))

    def count_unsolicited(self, base: str, domain: str,
                          now: Optional[float] = None) -> tuple[int, int]:
        """Heute zugestellte unaufgeforderte Mails: (je Grundrufzeichen, je Domain)."""
        now = time.time() if now is None else now
        base = base.strip().upper().split("-", 1)[0]
        domain = (domain or "").strip().lower()
        day = local_midnight(now)
        with self._lock:
            n_base = self._conn.execute(
                "SELECT COUNT(*) FROM inbound_unsolicited WHERE base=? AND ts>=?",
                (base, day)).fetchone()[0]
            n_dom = 0
            if domain:
                n_dom = self._conn.execute(
                    "SELECT COUNT(*) FROM inbound_unsolicited WHERE domain=? AND ts>=?",
                    (domain, day)).fetchone()[0]
        return int(n_base), int(n_dom)

    def note_unsolicited(self, base: str, sender: str, domain: str,
                         now: Optional[float] = None) -> None:
        """Eine zugestellte unaufgeforderte Mail zaehlen (alte Eintraege raeumen)."""
        now = time.time() if now is None else now
        base = base.strip().upper().split("-", 1)[0]
        domain = (domain or "").strip().lower()
        with self._lock:
            self._conn.execute(
                "INSERT INTO inbound_unsolicited (ts, base, sender, domain) "
                "VALUES (?, ?, ?, ?)",
                (now, base, (sender or "").strip().lower(), domain))
            self._conn.execute("DELETE FROM inbound_unsolicited WHERE ts < ?",
                               (now - 3 * 86400.0,))
            self._conn.commit()

    def pending(self, call: str = "") -> list[QueueItem]:
        sql, args = "SELECT * FROM outbox WHERE state='queued'", []
        if call:
            sql += " AND base=?"
            args.append(call.strip().upper().split("-", 1)[0])
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY id", args).fetchall()
        return [self._item(r) for r in rows]

    def due(self, now: float) -> list[QueueItem]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outbox WHERE state='queued' AND next_try<=? ORDER BY id",
                (now,)).fetchall()
        return [self._item(r) for r in rows]

    def has_written(self, base: str, address: str) -> bool:
        """Hat das Grundrufzeichen schon erfolgreich an diese Adresse geschrieben?"""
        address = (address or "").strip().lower()
        if not address:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM outbox WHERE base=? AND LOWER(recipient)=? AND state='sent' "
                "LIMIT 1", (base.upper(), address)).fetchone()
        return row is not None

    def mark_sent(self, gid: str, message_id: str, now: float) -> None:
        self._update(gid, state="sent", message_id=message_id, finished=now,
                     last_error="", bump=True)

    def mark_retry(self, gid: str, error: str, next_try: float) -> None:
        self._update(gid, last_error=error, next_try=next_try, bump=True)

    def mark_failed(self, gid: str, error: str, now: float, bump: bool = True) -> None:
        self._update(gid, state="failed", last_error=error, finished=now, bump=bump)

    def _update(self, gid: str, bump: bool = False, **values) -> None:
        sets = ", ".join(f"{k}=?" for k in values)
        if bump:
            sets += ", attempts=attempts+1"
        with self._lock:
            self._conn.execute(f"UPDATE outbox SET {sets} WHERE gid=?",
                               (*values.values(), gid))
            self._conn.commit()

    def recent_errors(self, limit: int = 3) -> list[QueueItem]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outbox WHERE last_error<>'' ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
        return [self._item(r) for r in rows]

    def list_since(self, ts: float, limit: int = 500) -> list[QueueItem]:
        """Ausgehende Gateway-Mails ab ``ts`` (neueste zuerst)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outbox WHERE created >= ? "
                "ORDER BY created DESC, id DESC LIMIT ?",
                (float(ts), int(limit)),
            ).fetchall()
        return [self._item(r) for r in rows]

    def by_message_id(self, message_id: str) -> Optional[QueueItem]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM outbox WHERE message_id=?",
                                     (message_id.strip(),)).fetchone()
        return self._item(row) if row else None

    # -- Eingang (Phase 2): jede Message-ID nur einmal zustellen ---------------
    def inbound_seen(self, message_id: str, results: tuple = ()) -> bool:
        """Schon verarbeitet?  Mit ``results`` nur mit einem dieser Ergebnisse."""
        if not message_id:
            return False
        with self._lock:
            row = self._conn.execute("SELECT result FROM inbound WHERE message_id=?",
                                     (message_id,)).fetchone()
        return row is not None and (not results or row[0] in results)

    def note_inbound(self, message_id: str, call: str, sender: str, result: str,
                     now: float, reason: str = "") -> None:
        if not message_id:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO inbound "
                "(message_id, call, sender, result, at, reason) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (message_id, call, sender, result, now, (reason or "")[:300]))
            self._conn.commit()

    def recent_rejected(self, limit: int = 10) -> list[dict]:
        """Letzte abgewiesene/unzustellbare Eingaenge, neueste zuerst."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, sender, call, result, reason FROM inbound "
                "WHERE result != 'delivered' ORDER BY at DESC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        return [{"at": r["at"], "sender": r["sender"], "call": r["call"],
                 "result": r["result"], "reason": r["reason"]} for r in rows]

    # -- Antraege auf Freischaltung (mi:antrag) --------------------------------
    REQUEST_REPEAT = 24 * 3600.0      # s: erneuter Antrag meldet sich wieder

    def add_request(self, call: str, origin: str, now: Optional[float] = None) -> bool:
        """Antrag merken; True, wenn er neu ist (oder der letzte >24 h alt)."""
        now = time.time() if now is None else now
        call = call.strip().upper()
        base = call.split("-")[0]
        with self._lock:
            row = self._conn.execute("SELECT at FROM requests WHERE base=?",
                                     (base,)).fetchone()
            if row is not None and now - row["at"] < self.REQUEST_REPEAT:
                return False
            self._conn.execute(
                "INSERT OR REPLACE INTO requests (base, call, origin, at) VALUES (?, ?, ?, ?)",
                (base, call, origin, now))
            self._conn.commit()
        return True

    def requests(self) -> list[tuple[str, str, str, float]]:
        """Offene Antraege: (Grundrufzeichen, Rufzeichen, Herkunft, Zeit)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT base, call, origin, at FROM requests ORDER BY at").fetchall()
        return [(r["base"], r["call"], r["origin"], r["at"]) for r in rows]

    def drop_request(self, call: str) -> Optional[tuple[str, str]]:
        """Antrag entfernen; (Rufzeichen, Herkunft) oder None."""
        base = call.strip().upper().split("-")[0]
        with self._lock:
            row = self._conn.execute("SELECT call, origin FROM requests WHERE base=?",
                                     (base,)).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM requests WHERE base=?", (base,))
            self._conn.commit()
        return row["call"], row["origin"]

    # -- Zustand (Fehlerzaehler, Abschaltung) ----------------------------------
    def state(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM gw_state WHERE key=?",
                                     (key,)).fetchone()
        return row["value"] if row else default

    def set_state(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO gw_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
            self._conn.commit()
