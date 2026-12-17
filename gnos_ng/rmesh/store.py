"""SQLite-Ablage fuer die Mesh-Routing-Zustaende (mesh.db).

Speichert Nachbarn und Routen als JSON-Datensaetze (Export-Format). WAL-Modus,
eine Transaktion je save (ersetzt alles). Kaputte Dateien werden nach
<name>.corrupt umbenannt und neu angelegt. Code-Kommentare deutsch ohne
Umlaute, Meldungen englisch.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS neighbors (
    call   TEXT NOT NULL,
    medium TEXT NOT NULL,
    data   TEXT NOT NULL,
    PRIMARY KEY (call, medium)
);
CREATE TABLE IF NOT EXISTS routes (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    dest TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS msg_seen (
    msgid TEXT PRIMARY KEY,
    ts    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ack_req (
    msgid TEXT PRIMARY KEY,
    orig  TEXT NOT NULL,
    ts    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deliveries (
    msgid   TEXT PRIMARY KEY,
    dest    TEXT NOT NULL,
    via     TEXT NOT NULL DEFAULT '',
    state   TEXT NOT NULL,
    handed  REAL NOT NULL,
    updated REAL NOT NULL
);
"""


class MeshStore:
    def __init__(self, path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = self._connect()
        with self._lock:
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(deliveries)")}
            if "tries" not in cols:
                self._conn.execute(
                    "ALTER TABLE deliveries ADD COLUMN tries INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()
        self._restrict_mode()

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            # Lesbarkeit pruefen; kaputte Datei wirft hier eine DatabaseError
            conn.execute("SELECT name FROM sqlite_master").fetchall()
            return conn
        except sqlite3.DatabaseError:
            try:
                conn.close()
            except Exception:
                pass
            self._mark_corrupt()
            conn = sqlite3.connect(str(self.path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            return conn

    def _mark_corrupt(self) -> None:
        """Kaputte Datei samt WAL/SHM nach <name>.corrupt umbenennen."""
        if not self.path.exists():
            return
        corrupt = Path(str(self.path) + ".corrupt")
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(self.path) + suffix)
            if src.exists():
                try:
                    os.replace(src, Path(str(corrupt) + suffix))
                except OSError:
                    pass

    def _restrict_mode(self) -> None:
        """Rechte best effort einschraenken (nur Besitzer)."""
        try:
            os.chmod(self.path, 0o600)
        except (OSError, NotImplementedError):
            pass

    def save(self, neighbors, routes) -> None:
        """Eine Transaktion: alle Nachbarn und Routen ersetzen."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM neighbors")
            self._conn.execute("DELETE FROM routes")
            for n in neighbors or ():
                self._conn.execute(
                    "INSERT INTO neighbors (call, medium, data) VALUES (?, ?, ?)",
                    (str(n.get("call", "") or ""), str(n.get("medium", "") or ""),
                     json.dumps(n)))
            for r in routes or ():
                self._conn.execute(
                    "INSERT INTO routes (dest, data) VALUES (?, ?)",
                    (str(r.get("dest", "") or ""), json.dumps(r)))

    def load(self):
        """Alle Nachbarn und Routen als (neighbors, routes) laden."""
        with self._lock:
            neighbors = []
            for row in self._conn.execute(
                    "SELECT data FROM neighbors ORDER BY call, medium").fetchall():
                data = self._decode(row[0])
                if data is not None:
                    neighbors.append(data)
            routes = []
            for row in self._conn.execute(
                    "SELECT data FROM routes ORDER BY id").fetchall():
                data = self._decode(row[0])
                if data is not None:
                    routes.append(data)
            return neighbors, routes

    # -- Mail: Duplikat-Register, Quittungswunsch, Zustellstatus ------------
    def seen_has(self, msgid: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM msg_seen WHERE msgid=?", (msgid,)).fetchone() is not None

    def seen_add(self, msgid: str, ts: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO msg_seen (msgid, ts) VALUES (?, ?)", (msgid, ts))

    def prune(self, now: float, seen_keep: float, ack_keep: float, deliv_keep: float) -> None:
        """Alte Eintraege loeschen (Register 30 Tage, Quittungen/Status kuerzer)."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM msg_seen WHERE ts < ?", (now - seen_keep,))
            self._conn.execute("DELETE FROM ack_req WHERE ts < ?", (now - ack_keep,))
            self._conn.execute("DELETE FROM deliveries WHERE updated < ?", (now - deliv_keep,))

    def ack_req_set(self, msgid: str, orig: str, ts: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO ack_req (msgid, orig, ts) VALUES (?, ?, ?)",
                (msgid, orig, ts))

    def ack_req_get(self, msgid: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT orig FROM ack_req WHERE msgid=?", (msgid,)).fetchone()
        return row[0] if row else None

    def delivery_set(self, msgid: str, dest: str, via: str, state: str, now: float,
                     tries=None, restart: bool = False) -> None:
        """Zustellstatus einer eigenen Mail (handed | resend | delivered | unconfirmed).

        ``tries`` None behaelt den Zaehler; ``restart`` setzt die Wartezeit neu."""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT handed, tries FROM deliveries WHERE msgid=?", (msgid,)).fetchone()
            handed = now if (restart or not row) else row[0]
            count = int(tries if tries is not None else (row[1] if row else 0))
            self._conn.execute(
                "INSERT OR REPLACE INTO deliveries "
                "(msgid, dest, via, state, handed, updated, tries) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (msgid, dest, via, state, handed, now, count))

    def delivery_get(self, msgid: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT msgid, dest, via, state, handed, updated, tries FROM deliveries "
                "WHERE msgid=?", (msgid,)).fetchone()
        return dict(row) if row else None

    def deliveries(self, limit: int = 50) -> list:
        with self._lock:
            rows = self._conn.execute(
                "SELECT msgid, dest, via, state, handed, updated, tries FROM deliveries "
                "ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _decode(text):
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
