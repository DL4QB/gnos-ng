"""Lokale Mailbox (BBS) mit SQLite.

Zustaende:
  queued    - ausgehende Nachricht wartet auf Zustellung
  deferred  - Zustellversuch fehlgeschlagen, neuer Versuch nach next_attempt
  sent      - per SMTP zugestellt
  failed    - endgueltig aufgegeben (z. B. weitergeleitete Mail zu alt)
  received  - eingegangen, ungelesen
  read      - eingegangen und gelesen
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .mailroute import RadioState

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    msgid        TEXT UNIQUE NOT NULL,
    from_call    TEXT NOT NULL,
    to_call      TEXT NOT NULL,
    subject      TEXT NOT NULL DEFAULT '',
    body         TEXT NOT NULL DEFAULT '',
    created      REAL NOT NULL,
    state        TEXT NOT NULL,
    direction    TEXT NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_attempt REAL NOT NULL DEFAULT 0,
    next_attempt REAL NOT NULL DEFAULT 0,
    last_error   TEXT NOT NULL DEFAULT '',
    read_at      REAL NOT NULL DEFAULT 0,
    via          TEXT NOT NULL DEFAULT '',
    path         TEXT NOT NULL DEFAULT '',
    origin       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_messages_pending
    ON messages(direction, state, next_attempt);
CREATE INDEX IF NOT EXISTS idx_messages_to
    ON messages(to_call, direction, state);
CREATE TABLE IF NOT EXISTS radio_state (
    call       TEXT PRIMARY KEY,
    tries      INTEGER NOT NULL,
    rounds     INTEGER NOT NULL,
    not_before REAL NOT NULL,
    failed_at  REAL NOT NULL,
    port       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS stamps (
    name TEXT PRIMARY KEY,
    at   REAL NOT NULL
);
"""


@dataclass
class Message:
    id: int
    msgid: str
    from_call: str
    to_call: str
    subject: str
    body: str
    created: float
    state: str
    direction: str
    attempts: int = 0
    last_attempt: float = 0.0
    next_attempt: float = 0.0
    last_error: str = ""
    read_at: float = 0.0
    # Eingang: Station, ueber die die Mail kam (Rueckweg fuer Antworten).
    # Ausgang: Weiterleitungsstation, falls das Ziel nicht direkt erreichbar.
    via: str = ""
    # Kommagetrennt: gnos-Stationen, die die Mail schon hatten (Schleifenschutz).
    path: str = ""
    # MeshCom-Abholung (BBS-Prinzip): Anzahl der Abholhinweise, Zeitpunkt des
    # ersten/letzten Hinweises, Station war seit dem letzten Hinweis offline.
    mesh_notices: int = 0
    mesh_first: float = 0.0
    mesh_last: float = 0.0
    mesh_gone: int = 0
    origin: str = ""

    @property
    def age(self) -> float:
        return time.time() - self.created

    @property
    def is_unread(self) -> bool:
        return self.direction == "in" and self.state == "received"


class MailStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Rueckruf fuer die Verkehrsstatistik: on_event("mail_in"|"mail_out"|"mail_rx")
        self.on_event = None
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(messages)")}
            for col in ("via", "path", "origin"):
                if col not in cols:
                    self._conn.execute(
                        f"ALTER TABLE messages ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            for col, typ in (("mesh_notices", "INTEGER"), ("mesh_first", "REAL"),
                             ("mesh_last", "REAL"), ("mesh_gone", "INTEGER")):
                if col not in cols:
                    self._conn.execute(
                        f"ALTER TABLE messages ADD COLUMN {col} {typ} NOT NULL DEFAULT 0")
            self._conn.commit()
        from .mail_transfer import MailTransferCache
        self.transfers = MailTransferCache(self._conn, self._lock)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- interne Helfer ------------------------------------------------
    def _new_msgid(self, from_call: str) -> str:
        return f"{int(time.time())}.{uuid.uuid4().hex[:8]}@{from_call.lower()}"

    @staticmethod
    def _row(row: sqlite3.Row) -> Message:
        return Message(
            id=row["id"],
            msgid=row["msgid"],
            from_call=row["from_call"],
            to_call=row["to_call"],
            subject=row["subject"],
            body=row["body"],
            created=row["created"],
            state=row["state"],
            direction=row["direction"],
            attempts=row["attempts"],
            last_attempt=row["last_attempt"],
            next_attempt=row["next_attempt"],
            last_error=row["last_error"],
            read_at=row["read_at"],
            via=row["via"] if "via" in row.keys() else "",
            path=row["path"] if "path" in row.keys() else "",
            mesh_notices=row["mesh_notices"] if "mesh_notices" in row.keys() else 0,
            mesh_first=row["mesh_first"] if "mesh_first" in row.keys() else 0.0,
            mesh_last=row["mesh_last"] if "mesh_last" in row.keys() else 0.0,
            mesh_gone=row["mesh_gone"] if "mesh_gone" in row.keys() else 0,
            origin=row["origin"] if "origin" in row.keys() else "",
        )

    # -- Schreiben -----------------------------------------------------
    def queue_outgoing(self, from_call: str, to_call: str, subject: str, body: str,
                       via: str = "", path: str = "",
                       msgid: Optional[str] = None, origin: str = "") -> Message:
        now = time.time()
        msgid = msgid or self._new_msgid(from_call)
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO messages
                   (msgid, from_call, to_call, subject, body, created, state, direction,
                    via, path, origin)
                   VALUES (?, ?, ?, ?, ?, ?, 'queued', 'out', ?, ?, ?)""",
                (msgid, from_call.upper(), to_call.upper(),
                 subject, body, now, via.upper(), path.upper(), origin),
            )
            self._conn.commit()
            msg = self.get(cur.lastrowid)  # type: ignore[arg-type]
        self._event("mail_in")
        return msg

    def store_incoming(self, from_call: str, to_call: str, subject: str, body: str,
                       msgid: Optional[str] = None, via: str = "",
                       path: str = "", origin: str = "") -> Message:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO messages
                   (msgid, from_call, to_call, subject, body, created, state, direction,
                    via, path, origin)
                   VALUES (?, ?, ?, ?, ?, ?, 'received', 'in', ?, ?, ?)""",
                (msgid or self._new_msgid(from_call), from_call.upper(),
                 to_call.upper(), subject, body, now, via.upper(), path.upper(), origin),
            )
            self._conn.commit()
            msg = self.get(cur.lastrowid)  # type: ignore[arg-type]
        self._event("mail_rx")
        return msg

    def find_by_msgid(self, msgid: str) -> Optional[Message]:
        if not msgid:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM messages WHERE msgid = ? LIMIT 1", (msgid,)
            ).fetchone()
        return self._row(row) if row else None

    def find_recent_duplicate(self, from_call: str, to_call: str, subject: str,
                              body: str, window: float = 7200.0,
                              now: Optional[float] = None) -> Optional[Message]:
        """Gleiche Mail (Absender, Empfaenger, Betreff, Text) innerhalb
        ``window`` s schon abgelegt?  Schutz gegen spaete Mesh-Kopien."""
        now = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM messages WHERE upper(from_call)=? AND upper(to_call)=? "
                "AND subject=? AND body=? AND created>=? ORDER BY id DESC LIMIT 1",
                (from_call.upper(), to_call.upper(), subject, body, now - window),
            ).fetchone()
        return self._row(row) if row else None

    def _event(self, key: str) -> None:
        fn = self.on_event
        if fn is not None:
            try:
                fn(key)
            except Exception:
                pass

    def mark_sent(self, msg_id: int) -> bool:
        """Als zugestellt markieren (nur aus ``queued``/``deferred``).

        Liefert True, wenn die Mail tatsaechlich umgestellt wurde.  Ein
        spaet eintreffendes Zustellergebnis ueberschreibt damit nie einen
        bereits endgueltig abgeschlossenen Zustand (``failed``/``sent``) und
        loest auch keine Verkehrsstatistik mehr aus (Befund M13).
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET state='sent', last_attempt=?, last_error='' "
                "WHERE id=? AND direction='out' AND state IN ('queued','deferred')",
                (time.time(), msg_id),
            )
            self._conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._event("mail_out")
        return changed

    def mark_failed(self, msg_id: int, error: str, retry_after: float) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """UPDATE messages
                   SET state='deferred', attempts=attempts+1, last_attempt=?,
                       next_attempt=?, last_error=?
                   WHERE id=? AND state IN ('queued', 'deferred')""",
                (now, now + max(1.0, retry_after), error[:500], msg_id),
            )
            self._conn.commit()

    def note_attempt(self, msg_id: int, error: str) -> None:
        """Erfolgloser Funkversuch: vermerken, die Mail bleibt sofort faellig.

        Wann wieder gerufen wird, entscheidet allein der Funkzustand des
        Empfaengers; so bleiben alle Mails an ihn im Gleichschritt (sonst
        gingen zwei Abholhinweise statt eines raus)."""
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET state='deferred', attempts=attempts+1, "
                "last_attempt=?, next_attempt=0, last_error=? "
                "WHERE id=? AND state IN ('queued', 'deferred')",
                (time.time(), error[:500], msg_id))
            self._conn.commit()

    def mark_undeliverable(self, msg_id: int, error: str) -> bool:
        """Endgueltig aufgegeben (Zustand ``failed``, nicht mehr faellig).

        Liefert True, wenn die Mail tatsaechlich noch offen war und umgestellt
        wurde (Schutz gegen falsche Bounces bei paralleler Zustellung, H5)."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET state='failed', last_attempt=?, last_error=? "
                "WHERE id=? AND direction='out' AND state IN ('queued', 'deferred')",
                (time.time(), error[:500], msg_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def note_mesh_notice(self, msg_ids: list[int], now: Optional[float] = None) -> None:
        """Abholhinweis per MeshCom gesendet (zaehlt hoch, setzt 'offline' zurueck)."""
        now = time.time() if now is None else now
        with self._lock:
            for msg_id in msg_ids:
                self._conn.execute(
                    """UPDATE messages
                       SET mesh_notices=mesh_notices+1, mesh_last=?,
                           mesh_first=CASE WHEN mesh_first>0 THEN mesh_first ELSE ? END,
                           mesh_gone=0
                       WHERE id=?""", (now, now, msg_id))
            self._conn.commit()

    def kick(self, msg_id: int, now: Optional[float] = None) -> bool:
        """Wartende ausgehende Mail sofort faellig machen (Befehl ``kick``)."""
        now = time.time() if now is None else now
        with self._lock:
            cur = self._conn.execute(
                """UPDATE messages SET next_attempt=?
                   WHERE id=? AND direction='out' AND state IN ('queued','deferred')""",
                (now, msg_id))
            self._conn.commit()
        return cur.rowcount > 0

    def requeue(self, msg_id: int, now: Optional[float] = None) -> bool:
        """Gesendete eigene Mail erneut einreihen (Mesh-Routing: Quittung blieb aus)."""
        now = time.time() if now is None else now
        with self._lock:
            cur = self._conn.execute(
                """UPDATE messages SET state='queued', next_attempt=?, last_error=''
                   WHERE id=? AND direction='out' AND state='sent'""", (now, msg_id))
            self._conn.commit()
        return cur.rowcount > 0

    def undo_mesh_notice(self, msg_ids: list[int], last: float) -> None:
        """Abholhinweis nicht angekommen (nicht gesendet oder vom Knoten des
        Empfaengers nicht quittiert): Zaehler zuruecknehmen."""
        with self._lock:
            for msg_id in msg_ids:
                self._conn.execute(
                    """UPDATE messages
                       SET mesh_notices=MAX(0, mesh_notices-1), mesh_last=?
                       WHERE id=? AND mesh_notices>0""", (last, msg_id))
            self._conn.commit()

    def note_mesh_gone(self, msg_ids: list[int]) -> None:
        """Station nach einem Hinweis nicht mehr online gesehen."""
        with self._lock:
            for msg_id in msg_ids:
                self._conn.execute(
                    "UPDATE messages SET mesh_gone=1 WHERE id=? AND mesh_notices>0", (msg_id,))
            self._conn.commit()

    def gateway_requests(self, since: float) -> list[Message]:
        """Eingegangene Mails mit '[GATEWAY] <adresse>:' im Betreff (Internet-Mail
        ueber das Gateway, auch Antworten darauf)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE direction='in' AND created >= ? "
                "AND subject LIKE '%[GATEWAY] %@%:%' ORDER BY id", (since,)).fetchall()
        return [self._row(r) for r in rows]

    def mark_read(self, msg_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET state='read', read_at=? WHERE id=? AND direction='in'",
                (time.time(), msg_id),
            )
            self._conn.commit()

    def delete(self, msg_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE id=?", (msg_id,))
            self._conn.commit()

    # -- Funkzustand je Empfaenger (gnos_ng.mailroute) ------------------
    def radio_get(self, call: str) -> RadioState:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM radio_state WHERE call=?", (call,)).fetchone()
        if row is None:
            return RadioState()
        return RadioState(row["tries"], row["rounds"], row["not_before"],
                          row["failed_at"], row["port"])

    def radio_put(self, call: str, state: RadioState) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO radio_state VALUES (?, ?, ?, ?, ?, ?)",
                (call, state.tries, state.rounds, state.not_before,
                 state.failed_at, state.port))
            self._conn.commit()

    def radio_reset(self, call: Optional[str] = None) -> None:
        """Zustand eines Empfaengers (ohne Angabe: aller) loeschen."""
        with self._lock:
            if call is None:
                self._conn.execute("DELETE FROM radio_state")
            else:
                self._conn.execute("DELETE FROM radio_state WHERE call=?", (call,))
            self._conn.commit()

    def stamp(self, name: str) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT at FROM stamps WHERE name=?", (name,)).fetchone()
        return float(row["at"]) if row else 0.0

    def set_stamp(self, name: str, at: Optional[float] = None) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO stamps VALUES (?, ?)",
                               (name, time.time() if at is None else at))
            self._conn.commit()

    # -- Lesen ---------------------------------------------------------
    def get(self, msg_id: int) -> Optional[Message]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        return self._row(row) if row else None

    def list_inbox(self, limit: int = 100) -> list[Message]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE direction='in' ORDER BY created DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def list_outbox(self, limit: int = 100) -> list[Message]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE direction='out' ORDER BY created DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def list_recent(self, limit: int = 20) -> list[Message]:
        """Neueste Mails beider Richtungen (Fenster Pruefung)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages ORDER BY created DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def list_since(self, ts: float, limit: int = 500) -> list[Message]:
        """Mails beider Richtungen ab ``ts`` (neueste zuerst)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE created >= ? "
                "ORDER BY created DESC, id DESC LIMIT ?",
                (float(ts), int(limit)),
            ).fetchall()
        return [self._row(r) for r in rows]

    def pending_for(self, call: str, now: Optional[float] = None) -> list[Message]:
        """Faellige ausgehende Nachrichten fuer eine Zielstation."""
        now = now or time.time()
        base = call.upper().split("-")[0]
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM messages
                   WHERE direction='out' AND state IN ('queued','deferred')
                     AND upper(substr(to_call, 1, instr(to_call || '-', '-') - 1))=?
                     AND next_attempt <= ?
                   ORDER BY created ASC""",
                (base, now),
            ).fetchall()
        return [self._row(r) for r in rows]

    def pending_targets(self, now: Optional[float] = None) -> list[str]:
        now = now or time.time()
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT to_call FROM messages
                   WHERE direction='out' AND state IN ('queued','deferred')
                     AND next_attempt <= ?""",
                (now,),
            ).fetchall()
        return [r["to_call"] for r in rows]

    def count_unread(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE direction='in' AND state='received'"
            ).fetchone()
        return int(row["n"] if row else 0)

    def next_attempt(self) -> float:
        """Fruehester geplanter Versuch einer wartenden Mail (0.0 = keiner)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MIN(next_attempt) AS t FROM messages "
                "WHERE direction='out' AND state IN ('queued','deferred')"
            ).fetchone()
        return float(row["t"] or 0.0) if row else 0.0

    def count_retrying(self) -> int:
        """Wartende Mails mit mindestens einem gescheiterten Versuch."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE direction='out' "
                "AND state IN ('queued','deferred') AND attempts > 0"
            ).fetchone()
        return int(row["n"] if row else 0)

    def count_pending(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE direction='out' AND state IN ('queued','deferred')"
            ).fetchone()
        return int(row["n"] if row else 0)
