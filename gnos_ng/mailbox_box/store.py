"""Datenablage der Mailbox: SQLite ``bbs.db``, Anhaenge als Binaerdateien.

Nummern je Rubrik laufen fort und werden nach dem Loeschen nie neu vergeben
(Zaehler ``next_no`` in der Rubrik).  Eine Sperre je Ablage reicht fuer die
wenigen gleichzeitigen Sitzungen.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from ..files import safe_filename

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{2,16}$")

# Grenzen fuer Nachrichten aus dem Abgleich (kommen von aussen)
MSGID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
CREATOR_RE = re.compile(r"^[A-Z0-9/]{1,12}$")
SYNC_TITLE_CHARS = 200
SYNC_BODY_CHARS = 65536
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _sync_time(value) -> float:
    """Zeitstempel einer Gegenstelle: nie in der Zukunft, sonst jetzt."""
    now = time.time()
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return now
    return ts if math.isfinite(ts) and 0 < ts <= now else now

SCHEMA = """
CREATE TABLE IF NOT EXISTS bulletins (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    next_no INTEGER NOT NULL DEFAULT 1,
    creator TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bulletin    INTEGER NOT NULL,
    no          INTEGER NOT NULL,
    creator     TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    created     REAL NOT NULL,
    att_name    TEXT NOT NULL DEFAULT '',
    att_size    INTEGER NOT NULL DEFAULT 0,
    att_sha256  TEXT NOT NULL DEFAULT '',
    att_file    TEXT NOT NULL DEFAULT '',
    msgid       TEXT NOT NULL DEFAULT '',
    dist        TEXT NOT NULL DEFAULT '',
    UNIQUE (bulletin, no)
);
CREATE TABLE IF NOT EXISTS users (
    call         TEXT PRIMARY KEY,
    last_connect REAL NOT NULL DEFAULT 0,
    draft        TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sync_tombstones (
    msgid       TEXT PRIMARY KEY,
    rubric      TEXT NOT NULL COLLATE NOCASE,
    creator     TEXT NOT NULL DEFAULT '',
    deleted_by  TEXT NOT NULL DEFAULT '',
    by_sysop    INTEGER NOT NULL DEFAULT 0,
    deleted_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_rubrics (
    rubric      TEXT PRIMARY KEY COLLATE NOCASE,
    synced_at   REAL NOT NULL DEFAULT 0,
    floor       REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sync_state (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS fwd_bids (
    bid       TEXT PRIMARY KEY,
    msgid     TEXT NOT NULL DEFAULT '',
    partner   TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT '',
    seen_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS fwd_sent (
    msgid    TEXT NOT NULL,
    partner  TEXT NOT NULL,
    sent_at  REAL NOT NULL,
    PRIMARY KEY (msgid, partner)
);
CREATE TABLE IF NOT EXISTS bbs_mybbs (
    call    TEXT PRIMARY KEY,
    mybbs   TEXT NOT NULL,
    source  TEXT NOT NULL DEFAULT 'local',
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS fwd_private (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    sender    TEXT NOT NULL,
    recipient TEXT NOT NULL,
    dest_bbs  TEXT NOT NULL,
    title     TEXT NOT NULL,
    body      TEXT NOT NULL,
    bid       TEXT NOT NULL UNIQUE,
    created   REAL NOT NULL,
    status    TEXT NOT NULL DEFAULT 'queued',
    partner   TEXT NOT NULL DEFAULT '',
    sent_at   REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fwd_rx_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    partner   TEXT NOT NULL DEFAULT '',
    kind      TEXT NOT NULL DEFAULT 'bulletin',
    rubric    TEXT NOT NULL DEFAULT '',
    title     TEXT NOT NULL DEFAULT '',
    sender    TEXT NOT NULL DEFAULT '',
    recipient TEXT NOT NULL DEFAULT '',
    bid       TEXT NOT NULL DEFAULT '',
    session   REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_fwd_rx_ts ON fwd_rx_log(ts DESC);
"""


CREATOR_SYSOP = "SYSOP"     # Ersteller der Beispieltexte (seed.py)


def base_call(call: str) -> str:
    return (call or "").strip().upper().split("-")[0]


@dataclass
class Bulletin:
    id: int
    name: str
    count: int = 0


@dataclass
class BoxMessage:
    id: int
    bulletin: int
    rubric: str
    no: int
    creator: str
    title: str
    body: str
    created: float
    att_name: str = ""
    att_size: int = 0
    att_sha256: str = ""
    att_file: str = ""
    msgid: str = ""
    dist: str = ""

    def owned_by(self, call: str) -> bool:
        return base_call(self.creator) == base_call(call)


class BoxStore:
    def __init__(self, data_dir: Path | str, seed: bool = True) -> None:
        self.dir = Path(data_dir)
        self.files = self.dir / "files"
        self.incoming = self.dir / "tmp"
        self.files.mkdir(parents=True, exist_ok=True)
        # Reste abgebrochener Uploads einer frueheren Laufzeit
        shutil.rmtree(self.incoming, ignore_errors=True)
        self.incoming.mkdir(parents=True, exist_ok=True)
        path = self.dir / "bbs.db"
        fresh = not path.exists()
        self._lock = threading.RLock()
        self.local_revision = 0
        # Aufbewahrung in Tagen ([bbs] keep_days, 0 = unbegrenzt); setzt die App
        self.keep_days = 0
        self.on_message = None
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate_locked()
            self._conn.commit()
        if fresh and seed:
            from .seed import seed_store
            seed_store(self)

    def _migrate_locked(self) -> None:
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "msgid" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN msgid TEXT NOT NULL DEFAULT ''")
        if "dist" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN dist TEXT NOT NULL DEFAULT ''")
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(sync_rubrics)").fetchall()}
        if "floor" not in cols:
            self._conn.execute(
                "ALTER TABLE sync_rubrics ADD COLUMN floor REAL NOT NULL DEFAULT 0")
        rows = self._conn.execute(
            "SELECT id FROM messages WHERE msgid IS NULL OR msgid = ''"
        ).fetchall()
        for r in rows:
            self._conn.execute(
                "UPDATE messages SET msgid=? WHERE id=?", (uuid.uuid4().hex, r["id"])
            )
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_msgid ON messages(msgid)"
        )
        # FBB-/RLI-Forward: auch fuer aeltere bbs.db nachruesten
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS fwd_bids (
                bid       TEXT PRIMARY KEY,
                msgid     TEXT NOT NULL DEFAULT '',
                partner   TEXT NOT NULL DEFAULT '',
                direction TEXT NOT NULL DEFAULT '',
                seen_at   REAL NOT NULL
            )"""
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS fwd_sent (
                msgid    TEXT NOT NULL,
                partner  TEXT NOT NULL,
                sent_at  REAL NOT NULL,
                PRIMARY KEY (msgid, partner)
            )"""
        )
        # MYBBS-Ablage und private Store-and-Forward-Queue
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS bbs_mybbs (
                call    TEXT PRIMARY KEY,
                mybbs   TEXT NOT NULL,
                source  TEXT NOT NULL DEFAULT 'local',
                updated REAL NOT NULL
            )"""
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS fwd_private (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                sender    TEXT NOT NULL,
                recipient TEXT NOT NULL,
                dest_bbs  TEXT NOT NULL,
                title     TEXT NOT NULL,
                body      TEXT NOT NULL,
                bid       TEXT NOT NULL UNIQUE,
                created   REAL NOT NULL,
                status    TEXT NOT NULL DEFAULT 'queued',
                partner   TEXT NOT NULL DEFAULT '',
                sent_at   REAL NOT NULL DEFAULT 0
            )"""
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS fwd_rx_log (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                ts        REAL NOT NULL,
                partner   TEXT NOT NULL DEFAULT '',
                kind      TEXT NOT NULL DEFAULT 'bulletin',
                rubric    TEXT NOT NULL DEFAULT '',
                title     TEXT NOT NULL DEFAULT '',
                sender    TEXT NOT NULL DEFAULT '',
                recipient TEXT NOT NULL DEFAULT '',
                bid       TEXT NOT NULL DEFAULT '',
                session   REAL NOT NULL DEFAULT 0
            )"""
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_fwd_rx_ts ON fwd_rx_log(ts DESC)"
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- Rubriken ---------------------------------------------------------
    def bulletins(self) -> list[Bulletin]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT b.id, b.name, COUNT(m.id) AS n FROM bulletins b
                   LEFT JOIN messages m ON m.bulletin = b.id
                   GROUP BY b.id ORDER BY b.name COLLATE NOCASE ASC, b.id ASC""").fetchall()
        return [Bulletin(r["id"], r["name"], r["n"]) for r in rows]

    def bulletin(self, bulletin_id: int) -> Optional[Bulletin]:
        return next((b for b in self.bulletins() if b.id == bulletin_id), None)

    def find_bulletins(self, text: str) -> list[Bulletin]:
        """Exakter Name (ohne Gross/Klein) oder alle mit diesem Anfang."""
        want = text.strip().lower()
        if not want:
            return []
        all_ = self.bulletins()
        exact = [b for b in all_ if b.name.lower() == want]
        return exact or [b for b in all_ if b.name.lower().startswith(want)]

    def add_bulletin(self, name: str, creator: str) -> Bulletin:
        """Neue Rubrik; ``ValueError`` bei ungueltigem oder vergebenem Namen."""
        if not NAME_RE.match(name):
            raise ValueError("name")
        with self._lock:
            try:
                cur = self._conn.execute(
                    "INSERT INTO bulletins (name, creator, created) VALUES (?, ?, ?)",
                    (name, base_call(creator), time.time()))
            except sqlite3.IntegrityError:
                raise ValueError("exists") from None
            self._conn.commit()
            self.local_revision += 1
            return Bulletin(cur.lastrowid, name, 0)

    def delete_bulletin(self, bulletin_id: int) -> int:
        """Rubrik samt Nachrichten und Anhaengen loeschen; Anzahl der Mails."""
        with self._lock:
            b = self._conn.execute(
                "SELECT name FROM bulletins WHERE id=?", (bulletin_id,)
            ).fetchone()
            msgs = self.messages(bulletin_id)
            self._conn.execute("DELETE FROM messages WHERE bulletin=?", (bulletin_id,))
            self._conn.execute("DELETE FROM bulletins WHERE id=?", (bulletin_id,))
            if b is not None:
                self._conn.execute("DELETE FROM sync_rubrics WHERE rubric=?", (b["name"],))
                self._conn.execute("DELETE FROM sync_tombstones WHERE rubric=?", (b["name"],))
            self._conn.commit()
            self.local_revision += 1
        for msg in msgs:
            self._unlink(msg.att_file)
        return len(msgs)

    # -- Nachrichten -------------------------------------------------------
    _SELECT = ("SELECT m.*, b.name AS rubric FROM messages m "
               "JOIN bulletins b ON b.id = m.bulletin ")

    @staticmethod
    def _row(r: sqlite3.Row) -> BoxMessage:
        return BoxMessage(r["id"], r["bulletin"], r["rubric"], r["no"],
                          base_call(r["creator"]),   # auch aeltere Eintraege
                          r["title"], r["body"], r["created"], r["att_name"],
                          r["att_size"], r["att_sha256"], r["att_file"],
                          r["msgid"] if "msgid" in r.keys() else "",
                          r["dist"] if "dist" in r.keys() else "")

    def messages(self, bulletin_id: int) -> list[BoxMessage]:
        with self._lock:
            rows = self._conn.execute(
                self._SELECT + "WHERE m.bulletin=? ORDER BY m.no", (bulletin_id,)).fetchall()
        return [self._row(r) for r in rows]

    def message(self, bulletin_id: int, no: int) -> Optional[BoxMessage]:
        with self._lock:
            row = self._conn.execute(
                self._SELECT + "WHERE m.bulletin=? AND m.no=?", (bulletin_id, no)).fetchone()
        return self._row(row) if row else None

    def newer_than(self, since: float) -> list[BoxMessage]:
        """Neue Nachrichten aller Rubriken, neueste zuerst."""
        with self._lock:
            rows = self._conn.execute(
                self._SELECT + "WHERE m.created > ? ORDER BY m.created DESC, m.id DESC",
                (since,)).fetchall()
        return [self._row(r) for r in rows]

    def latest(self, limit: int) -> list[BoxMessage]:
        with self._lock:
            rows = self._conn.execute(
                self._SELECT + "ORDER BY m.created DESC, m.id DESC LIMIT ?",
                (limit,)).fetchall()
        return [self._row(r) for r in rows]

    def add_message(self, bulletin_id: int, creator: str, title: str, body: str,
                    attachment: Optional[tuple[Path, str]] = None,
                    created: Optional[float] = None,
                    msgid: Optional[str] = None,
                    dist: str = "",
                    source: str = "") -> BoxMessage:
        """``attachment`` = (Datei, Dateiname); die Datei wird uebernommen."""
        mid = (msgid or "").strip() or uuid.uuid4().hex
        src_path: Optional[Path] = None
        dst_path: Optional[Path] = None
        dst_created = False
        with self._lock:
            row = self._conn.execute(
                "SELECT next_no FROM bulletins WHERE id=?", (bulletin_id,)).fetchone()
            if row is None:
                raise ValueError("rubric gone")
            no = row["next_no"]
            att_name, att_size, att_sha, att_file = "", 0, "", ""
            if attachment:
                src_path, att_name = Path(attachment[0]), attachment[1]
                data = src_path.read_bytes()
                att_size, att_sha = len(data), hashlib.sha256(data).hexdigest()
                att_file = f"{bulletin_id}-{no}-{att_sha[:16]}-{uuid.uuid4().hex}.bin"
                dst_path = self.files / att_file
            try:
                if dst_path is not None:
                    with dst_path.open("xb") as stream:
                        dst_created = True
                        stream.write(data)
                cur = self._conn.execute(
                    """INSERT INTO messages (bulletin, no, creator, title, body, created,
                           att_name, att_size, att_sha256, att_file, msgid, dist)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (bulletin_id, no, base_call(creator), title, body,
                     time.time() if created is None else created,
                     att_name, att_size, att_sha, att_file, mid,
                     (dist or "").strip().upper().lstrip("@")))
                self._conn.execute(
                    "UPDATE bulletins SET next_no=? WHERE id=?", (no + 1, bulletin_id))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                # Neue Zieldatei nur entfernen, wenn sie hier angelegt wurde
                if dst_path is not None and dst_created:
                    try:
                        if src_path is None or dst_path.resolve() != src_path.resolve():
                            dst_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            # Quelldatei erst nach erfolgreichem DB-Commit entfernen
            if src_path is not None and dst_path is not None:
                try:
                    if src_path.resolve() != dst_path.resolve():
                        src_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.local_revision += 1
            row = self._conn.execute(
                self._SELECT + "WHERE m.id=?", (cur.lastrowid,)).fetchone()
        if self.on_message is not None:
            try:
                self.on_message(source)
            except Exception:
                pass
        return self._row(row)

    def delete_message(self, message_id: int, deleted_by: str = "",
                       by_sysop: bool = False) -> bool:
        with self._lock:
            row = self._conn.execute(
                """SELECT m.att_file, m.msgid, m.creator, b.name AS rubric
                   FROM messages m JOIN bulletins b ON b.id = m.bulletin
                   WHERE m.id=?""", (message_id,)).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM messages WHERE id=?", (message_id,))
            if row["msgid"]:
                self._conn.execute(
                    """INSERT OR REPLACE INTO sync_tombstones
                       (msgid, rubric, creator, deleted_by, by_sysop, deleted_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (row["msgid"], row["rubric"], base_call(row["creator"]),
                     base_call(deleted_by) if deleted_by else base_call(row["creator"]),
                     1 if by_sysop else 0, time.time()),
                )
            self._conn.commit()
            self.local_revision += 1
        self._unlink(row["att_file"])
        return True

    def expire_old(self, keep_days: int, now: Optional[float] = None,
                   tombstones: bool = True, deleted_by: str = "SYSOP") -> int:
        """Nachrichten aelter als ``keep_days`` Tage loeschen (0 = nie).

        Die Beispieltexte des Sysops (Ersteller ``SYSOP``) bleiben.  Mit
        ``tombstones`` (Server) loeschen die Sync-Clients beim naechsten
        Abgleich mit; ein Client loescht nur bei sich.  Loesch-Tombstones
        aelter als die Frist werden ebenfalls entfernt.
        """
        if keep_days <= 0:
            return 0
        now = time.time() if now is None else now
        cutoff = now - keep_days * 86400.0
        actor = base_call(deleted_by) or "SYSOP"
        with self._lock:
            rows = self._conn.execute(
                """SELECT m.id, m.att_file, m.msgid, m.creator, b.name AS rubric
                   FROM messages m JOIN bulletins b ON b.id = m.bulletin
                   WHERE m.created < ? AND UPPER(m.creator) <> ?""",
                (cutoff, CREATOR_SYSOP)).fetchall()
            for r in rows:
                self._conn.execute("DELETE FROM messages WHERE id=?", (r["id"],))
                if tombstones and r["msgid"]:
                    self._conn.execute(
                        """INSERT OR REPLACE INTO sync_tombstones
                           (msgid, rubric, creator, deleted_by, by_sysop, deleted_at)
                           VALUES (?, ?, ?, ?, 1, ?)""",
                        (r["msgid"], r["rubric"], base_call(r["creator"]), actor, now))
            self._conn.execute(
                "DELETE FROM sync_tombstones WHERE deleted_at < ?", (cutoff,))
            # immer abschliessen: auch ein DELETE ohne Treffer haelt sonst
            # die Schreibsperre der Datenbank (Sicherung, andere Zugriffe)
            self._conn.commit()
            if rows:
                self.local_revision += 1
        for r in rows:
            self._unlink(r["att_file"])
        return len(rows)

    def attachment_path(self, msg: BoxMessage) -> Path:
        return self.files / msg.att_file

    def _unlink(self, name: str) -> None:
        if name:
            try:
                (self.files / name).unlink()
            except OSError:
                pass

    # -- Benutzer ----------------------------------------------------------
    def connect_user(self, call: str, now: Optional[float] = None) -> float:
        """Connect vermerken; liefert den Zeitpunkt des vorigen (0 = nie)."""
        key, now = base_call(call), time.time() if now is None else now
        with self._lock:
            row = self._conn.execute(
                "SELECT last_connect FROM users WHERE call=?", (key,)).fetchone()
            previous = row["last_connect"] if row else 0.0
            self._conn.execute(
                """INSERT INTO users (call, last_connect) VALUES (?, ?)
                   ON CONFLICT(call) DO UPDATE SET last_connect=excluded.last_connect""",
                (key, now))
            self._conn.commit()
        return previous

    def save_draft(self, call: str, draft: Optional[dict]) -> None:
        key = base_call(call)
        text = json.dumps(draft) if draft else ""
        with self._lock:
            self._conn.execute(
                """INSERT INTO users (call, draft) VALUES (?, ?)
                   ON CONFLICT(call) DO UPDATE SET draft=excluded.draft""", (key, text))
            self._conn.commit()

    def draft(self, call: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT draft FROM users WHERE call=?", (base_call(call),)).fetchone()
        if not row or not row["draft"]:
            return None
        try:
            return json.loads(row["draft"])
        except ValueError:
            return None

    # -- Abgleich / Sync ---------------------------------------------------
    def ensure_bulletin(self, name: str, creator: str) -> Bulletin:
        """Rubrik nach Namen holen oder neu anlegen."""
        hits = [b for b in self.bulletins() if b.name.lower() == name.strip().lower()]
        if hits:
            return hits[0]
        return self.add_bulletin(name.strip(), creator)

    def has_rubric_synced(self, rubric: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT synced_at FROM sync_rubrics WHERE rubric=?",
                (rubric.strip(),),
            ).fetchone()
        return row is not None and float(row["synced_at"]) > 0

    def rubric_synced_at(self, rubric: str) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT synced_at FROM sync_rubrics WHERE rubric=?",
                (rubric.strip(),),
            ).fetchone()
        return float(row["synced_at"]) if row and row["synced_at"] else 0.0

    def sync_floor(self, rubric: str, max_age_days: int) -> float:
        """Aeltester Zeitpunkt, ab dem Nachrichten der Rubrik geholt werden.

        Die Altersgrenze gilt ab dem ersten Abgleich und bleibt danach fest:
        sonst holte der zweite Lauf alles Aeltere nach.  Ein bereits
        gespeicherter floor gilt auch ohne max_age_days (z. B. nach Limit auf
        die letzten 10 Nachrichten).  Vor dem ersten Abgleich und ohne Grenze 0.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT synced_at, floor FROM sync_rubrics WHERE rubric=?",
                (rubric.strip(),)).fetchone()
        if row is None or not row["synced_at"]:
            return 0.0
        if float(row["floor"]) > 0:
            return float(row["floor"])
        if max_age_days <= 0:
            return 0.0
        return float(row["synced_at"]) - max_age_days * 86400.0

    def mark_rubric_synced(self, rubric: str, ts: Optional[float] = None,
                           floor: float = 0.0,
                           advance_floor: bool = False) -> None:
        now = time.time() if ts is None else ts
        if advance_floor:
            sql = """INSERT INTO sync_rubrics (rubric, synced_at, floor) VALUES (?, ?, ?)
                     ON CONFLICT(rubric) DO UPDATE SET synced_at=excluded.synced_at,
                     floor=MAX(sync_rubrics.floor, excluded.floor)"""
        else:
            sql = """INSERT INTO sync_rubrics (rubric, synced_at, floor) VALUES (?, ?, ?)
                     ON CONFLICT(rubric) DO UPDATE SET synced_at=excluded.synced_at,
                     floor=CASE WHEN sync_rubrics.floor > 0 THEN sync_rubrics.floor
                                ELSE excluded.floor END"""
        with self._lock:
            self._conn.execute(sql, (rubric.strip(), now, floor))
            self._conn.commit()

    def message_by_msgid(self, msgid: str) -> Optional[BoxMessage]:
        if not msgid:
            return None
        with self._lock:
            row = self._conn.execute(
                self._SELECT + "WHERE m.msgid=?", (msgid,)
            ).fetchone()
        return self._row(row) if row else None

    # -- FBB-/RLI-Forward (BIDs und gesendete Nachrichten) -----------------
    def has_fwd_bid(self, bid: str) -> bool:
        """Ist diese BID schon bekannt (empfangen oder selbst vergeben)?"""
        if not bid:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM fwd_bids WHERE bid=?", (bid,)
            ).fetchone()
        return row is not None

    def record_fwd_bid(self, bid: str, msgid: str = "", partner: str = "",
                       direction: str = "in",
                       seen_at: Optional[float] = None) -> None:
        """BID vermerken (``direction`` = "in" oder "out")."""
        if not bid:
            return
        seen = time.time() if seen_at is None else seen_at
        with self._lock:
            self._conn.execute(
                """INSERT OR REPLACE INTO fwd_bids
                   (bid, msgid, partner, direction, seen_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (bid, msgid or "", partner or "", direction or "in", seen),
            )
            self._conn.commit()

    def prune_fwd_bids(self, keep_days: int) -> int:
        """BIDs aelter als ``max(keep_days, 30)`` Tage entfernen; Anzahl."""
        keep = max(int(keep_days), 30)
        cutoff = time.time() - keep * 86400.0
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM fwd_bids WHERE seen_at < ?", (cutoff,)
            )
            self._conn.commit()
        return cur.rowcount

    def has_fwd_partner_sent(self, msgid: str, partner: str) -> bool:
        """Wurde ``msgid`` schon an ``partner`` gesendet?"""
        if not msgid:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM fwd_sent WHERE msgid=? AND partner=?",
                (msgid, partner),
            ).fetchone()
        return row is not None

    def mark_fwd_sent(self, msgid: str, partner: str,
                      sent_at: Optional[float] = None) -> None:
        """Nachricht als an ``partner`` gesendet markieren (verhindert Doppelte)."""
        if not msgid:
            return
        ts = time.time() if sent_at is None else sent_at
        with self._lock:
            self._conn.execute(
                """INSERT OR REPLACE INTO fwd_sent (msgid, partner, sent_at)
                   VALUES (?, ?, ?)""",
                (msgid, partner, ts),
            )
            self._conn.commit()

    def list_fwd_candidates(self, rubric: str, partner: str,
                            limit: int = 20) -> list[BoxMessage]:
        """Nachrichten einer Rubrik, die ``partner`` noch nicht bekommen hat.

        Bereits ueber ``fwd_sent`` an diesen Partner gesendete Nachrichten
        werden ausgelassen; damit liefert jeder Lauf nur wirklich Neues.
        """
        name = (rubric or "").strip()
        if not name:
            return []
        hits = [b for b in self.bulletins() if b.name.lower() == name.lower()]
        if not hits:
            return []
        bulletin_id = hits[0].id
        with self._lock:
            rows = self._conn.execute(
                """SELECT m.*, b.name AS rubric FROM messages m
                   JOIN bulletins b ON b.id = m.bulletin
                   WHERE m.bulletin = ?
                     AND NOT EXISTS (
                         SELECT 1 FROM fwd_sent s
                         WHERE s.msgid = m.msgid AND s.partner = ?
                     )
                   ORDER BY m.no LIMIT ?""",
                (bulletin_id, partner, max(0, int(limit))),
            ).fetchall()
        return [self._row(r) for r in rows]

    def fwd_daily_stats(self, days: int = 14) -> dict[str, dict[str, int]]:
        """Tagesstatistik fuer Store and Forward (S&F-Admin-Oberflaeche).

        Je Tag (``YYYY-MM-DD``, Lokalzeit) der letzten ``days`` Tage werden
        gezahlt: ``in`` = Eintraege in ``fwd_bids`` mit ``direction='in'``,
        ``out`` = Eintraege in ``fwd_bids`` mit ``direction='out'``
        (``seen_at >= cutoff``).  Alle Tage werden geliefert, auch ohne
        Eintraege (dann 0).
        """
        days = max(1, int(days))
        now = time.time()
        cutoff = now - days * 86400.0
        result: dict[str, dict[str, int]] = {}
        for i in range(days):
            key = (date.today() - timedelta(days=i)).isoformat()
            result[key] = {"in": 0, "out": 0}
        with self._lock:
            for direction in ("in", "out"):
                rows = self._conn.execute(
                    "SELECT seen_at FROM fwd_bids WHERE direction=? AND seen_at >= ?",
                    (direction, cutoff),
                ).fetchall()
                for r in rows:
                    key = date.fromtimestamp(float(r["seen_at"])).isoformat()
                    if key in result:
                        result[key][direction] += 1
        return result

    # -- MYBBS und private Store-and-Forward-Queue -------------------------
    def set_mybbs(self, call: str, mybbs: str, source: str = "local") -> None:
        """Home-BBS eines Rufzeichens setzen; ``ValueError`` bei leerem Wert."""
        key = base_call(call).upper()
        value = mybbs.strip().upper()
        if not key or not value:
            raise ValueError("empty")
        with self._lock:
            if source == "wp":
                # WP-Eintraege duerfen lokale Vorgaben nicht ueberschreiben
                self._conn.execute(
                    """INSERT INTO bbs_mybbs (call, mybbs, source, updated)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(call) DO UPDATE SET mybbs=excluded.mybbs,
                       source=excluded.source, updated=excluded.updated
                       WHERE bbs_mybbs.source != 'local'""",
                    (key, value, source, time.time()),
                )
            else:
                self._conn.execute(
                    """INSERT INTO bbs_mybbs (call, mybbs, source, updated)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(call) DO UPDATE SET mybbs=excluded.mybbs,
                       source=excluded.source, updated=excluded.updated""",
                    (key, value, source, time.time()),
                )
            self._conn.commit()

    def get_mybbs(self, call: str) -> Optional[str]:
        """Home-BBS eines Rufzeichens oder ``None``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT mybbs FROM bbs_mybbs WHERE call=?",
                (base_call(call).upper(),),
            ).fetchone()
        return row["mybbs"] if row else None

    def list_mybbs(self) -> list[dict]:
        """Alle Home-BBS-Eintraege, nach Rufzeichen sortiert."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT call, mybbs, source, updated FROM bbs_mybbs ORDER BY call"
            ).fetchall()
        return [{"call": r["call"], "mybbs": r["mybbs"], "source": r["source"],
                 "updated": r["updated"]} for r in rows]

    def queue_private_fwd(self, sender: str, recipient: str, dest_bbs: str,
                          title: str, body: str, bid: str = "") -> int:
        """Private Nachricht in die S&F-Queue legen; liefert die Zeilen-ID.

        Ohne ``bid`` wird eine eindeutige BID aus Zeitstempel und Inhalt gebaut.
        """
        if not bid:
            bid = f"P{int(time.time() * 1000) % 0xFFFFFF:06X}_{abs(hash((sender, recipient, title, time.time()))) % 0xFFF:03X}"
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO fwd_private
                   (sender, recipient, dest_bbs, title, body, bid, created)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (sender, recipient, dest_bbs, title, body, bid, time.time()),
            )
            self._conn.commit()
        return cur.lastrowid

    def list_private_fwd_candidates(self, limit: int = 50) -> list[dict]:
        """Offene (``status='queued'``) private S&F-Nachrichten, aelteste zuerst."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, sender, recipient, dest_bbs, title, body, bid, created
                   FROM fwd_private WHERE status='queued' ORDER BY id ASC LIMIT ?""",
                (max(0, int(limit)),),
            ).fetchall()
        return [{"id": r["id"], "sender": r["sender"], "recipient": r["recipient"],
                 "dest_bbs": r["dest_bbs"], "title": r["title"], "body": r["body"],
                 "bid": r["bid"], "created": r["created"]} for r in rows]

    def mark_private_fwd_sent(self, pid: int, partner: str) -> None:
        """Private S&F-Nachricht als gesendet markieren (Partner wird gross)."""
        with self._lock:
            self._conn.execute(
                "UPDATE fwd_private SET status='sent', partner=?, sent_at=? WHERE id=?",
                (partner.upper(), time.time(), pid),
            )
            self._conn.commit()

    def manifest_for(self, rubrics: list[str], min_created: float = 0.0) -> dict[str, dict]:
        """Liefert je Rubrik Bestand, Sync-Flag, msgids und Loesch-Tombstones."""
        out: dict[str, dict] = {}
        all_bulletins = {b.name.lower(): b for b in self.bulletins()}
        with self._lock:
            for name in rubrics:
                key = name.strip()
                if not key:
                    continue
                b = all_bulletins.get(key.lower())
                synced = self.has_rubric_synced(key)
                if b is None:
                    out[key] = {
                        "exists": False,
                        "synced": False,
                        "msgids": [],
                        "tombstones": [],
                    }
                    continue
                if min_created > 0.0:
                    rows = self._conn.execute(
                        "SELECT msgid FROM messages WHERE bulletin=? AND created>=? ORDER BY no",
                        (b.id, min_created),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT msgid FROM messages WHERE bulletin=? ORDER BY no",
                        (b.id,),
                    ).fetchall()
                trows = self._conn.execute(
                    """SELECT msgid, creator, deleted_by, by_sysop, deleted_at
                       FROM sync_tombstones WHERE rubric=?""",
                    (b.name,),
                ).fetchall()
                out[b.name] = {
                    "exists": True,
                    "synced": synced,
                    "msgids": [r["msgid"] for r in rows if r["msgid"]],
                    "tombstones": [
                        {
                            "msgid": tr["msgid"],
                            "creator": tr["creator"],
                            "deleted_by": tr["deleted_by"],
                            "by_sysop": bool(tr["by_sysop"]),
                            "deleted_at": float(tr["deleted_at"]),
                        }
                        for tr in trows
                    ],
                }
        return out

    def select_sync_messages(self, rubric: str, min_created: float = 0.0,
                             limit: int = 0) -> tuple[list[str], float]:
        """Liefert ``(msgids, cut_floor)`` fuer eine Sync-Rubrik.

        Bei ``limit > 0`` und mehr als ``limit`` Treffern werden nur die
        ``limit`` neuesten Nachrichten (nach ``created, no``) zurueckgegeben
        und ``cut_floor`` so gesetzt, dass die uebersprungenen aelteren
        Nachrichten beim naechsten Abgleich nicht nachgeladen werden.
        """
        key = rubric.strip()
        if not key:
            return [], 0.0
        all_bulletins = {b.name.lower(): b for b in self.bulletins()}
        b = all_bulletins.get(key.lower())
        if b is None:
            return [], 0.0
        with self._lock:
            if min_created > 0.0:
                rows = self._conn.execute(
                    "SELECT msgid, created FROM messages "
                    "WHERE bulletin=? AND created>=? ORDER BY created ASC, no ASC",
                    (b.id, min_created),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT msgid, created FROM messages "
                    "WHERE bulletin=? ORDER BY created ASC, no ASC",
                    (b.id,),
                ).fetchall()
        valid = [(str(r["msgid"]), float(r["created"])) for r in rows if r["msgid"]]
        if limit <= 0 or len(valid) <= limit:
            return [mid for mid, _ts in valid], 0.0
        dropped = valid[:-limit]
        kept = valid[-limit:]
        max_dropped = max(ts for _mid, ts in dropped)
        min_kept = min(ts for _mid, ts in kept)
        cut_floor = min_kept if min_kept > max_dropped else max_dropped + 0.001
        return [mid for mid, _ts in kept], cut_floor

    def export_messages(self, msgids: list[str],
                        max_attach_bytes: int = 30720) -> list[dict]:
        """Nachrichten samt kleinem Anhang fuer den Sync verpacken."""
        items: list[dict] = []
        for mid in msgids:
            msg = self.message_by_msgid(mid)
            if msg is None:
                continue
            att_b64 = ""
            att_name = ""
            att_skipped = ""
            if msg.att_name and msg.att_size > max_attach_bytes:
                att_skipped = f"{msg.att_name} ({(msg.att_size + 1023) // 1024} KB)"
            elif msg.att_name and msg.att_file:
                path = self.attachment_path(msg)
                if path.is_file():
                    att_name = msg.att_name
                    att_b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            items.append({
                "msgid": msg.msgid,
                "rubric": msg.rubric,
                "creator": msg.creator,
                "title": msg.title,
                "body": msg.body,
                "created": msg.created,
                "att_name": att_name,
                "att_b64": att_b64,
                **({"att_skipped": att_skipped} if att_skipped else {}),
            })
        return items

    def apply_sync_message(self, record: dict,
                           max_attach_bytes: int = 30720) -> str:
        """Synchronisierte Nachricht idempotent uebernehmen.

        Alle Felder kommen von der Gegenstelle und werden hier begrenzt.
        """
        if not isinstance(record, dict):
            return "skipped"
        msgid = str(record.get("msgid") or "").strip()
        rubric = str(record.get("rubric") or "").strip()
        if not MSGID_RE.match(msgid) or not NAME_RE.match(rubric):
            return "skipped"
        if self.message_by_msgid(msgid) is not None:
            return "exists"
        creator = base_call(str(record.get("creator") or ""))
        if not CREATOR_RE.match(creator):
            creator = "NOCALL"
        title = " ".join(_CONTROL.sub("", str(record.get("title") or "")).split())
        title = title[:SYNC_TITLE_CHARS] or "-"
        body = _CONTROL.sub("", str(record.get("body") or ""))[:SYNC_BODY_CHARS]
        skipped = _CONTROL.sub("", str(record.get("att_skipped") or ""))
        skipped = " ".join(skipped.split())[:120]
        if skipped:
            body = f"{body}\n[Anhang {skipped} zu gross fuer den Abgleich]".lstrip("\n")
        created = _sync_time(record.get("created"))
        if self.keep_days > 0 and created < time.time() - self.keep_days * 86400.0:
            # schon abgelaufen: nicht wieder einlagern
            return "expired"
        bulletin = self.ensure_bulletin(rubric, creator)
        att_tuple: Optional[tuple[Path, str]] = None
        att_name = str(record.get("att_name") or "").strip()
        att_b64 = str(record.get("att_b64") or "").strip()
        tmp_path: Optional[Path] = None
        if att_name and att_b64:
            safe_name = safe_filename(att_name)[:120]
            try:
                raw: Optional[bytes] = base64.b64decode(
                    "".join(att_b64.split()).encode("ascii"), validate=True
                )
            except Exception:
                raw = None
            if raw is None:
                if not skipped:
                    body = (
                        f"{body}\n[Anhang {safe_name} defekt, beim Abgleich ausgelassen]"
                    ).lstrip("\n")
            elif len(raw) > max_attach_bytes:
                # Altclients ignorieren max_attach im Plan: uebergrossen Anhang sichtbar markieren
                if not skipped:
                    kb = (len(raw) + 1023) // 1024
                    body = (
                        f"{body}\n[Anhang {safe_name} ({kb} KB) zu gross fuer den Abgleich]"
                    ).lstrip("\n")
            else:
                tmp_path = self.incoming / f"sync-{uuid.uuid4().hex}.bin"
                tmp_path.write_bytes(raw)
                # Nur der reine Dateiname: "../x" verliesse sonst beim
                # Speichern den Empfangsordner.
                att_tuple = (tmp_path, safe_name)
        try:
            self.add_message(
                bulletin.id, creator, title, body,
                attachment=att_tuple, created=created, msgid=msgid,
                source="sync",
            )
            with self._lock:
                self._conn.execute(
                    "DELETE FROM sync_tombstones WHERE msgid=?", (msgid,)
                )
                self._conn.commit()
            return "inserted"
        except sqlite3.IntegrityError:
            return "exists"
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def apply_sync_deletion(self, msgid: str, rubric: str, deleted_by: str,
                            by_sysop: bool, deleted_at: float,
                            enforce_owner: bool = True) -> str:
        """Loeschung anwenden; bei ``enforce_owner`` nur eigene Nachrichten."""
        msgid = str(msgid or "").strip()
        if not MSGID_RE.match(msgid):
            return "absent"
        deleted_by, deleted_at = str(deleted_by or ""), _sync_time(deleted_at)
        msg = self.message_by_msgid(msgid)
        actor = base_call(deleted_by)
        if msg is None:
            if not enforce_owner:
                with self._lock:
                    self._conn.execute(
                        """INSERT OR IGNORE INTO sync_tombstones
                           (msgid, rubric, creator, deleted_by, by_sysop, deleted_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (msgid, rubric, "", actor, 1 if by_sysop else 0, deleted_at),
                    )
                    self._conn.commit()
            return "absent"
        if enforce_owner:
            # Server-Schutz: Client darf ueber Sync nur eigene Nachrichten loeschen.
            if not actor or base_call(msg.creator) != actor:
                return "forbidden"
            effective_sysop = False
        else:
            if not by_sysop and actor and base_call(msg.creator) != actor:
                return "forbidden"
            effective_sysop = bool(by_sysop)
        self.delete_message(msg.id, deleted_by=actor or msg.creator,
                            by_sysop=effective_sysop)
        return "deleted"

    def get_sync_state(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM sync_state WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_sync_state(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO sync_state (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                (key, str(value)),
            )
            self._conn.commit()

    # -- S&F-Eingangsprotokoll (administrative Anzeige) -------------------
    def log_fwd_rx(self, partner: str = "", kind: str = "bulletin",
                   rubric: str = "", title: str = "", sender: str = "",
                   recipient: str = "", bid: str = "", session: float = 0.0,
                   ts: Optional[float] = None) -> None:
        """Protokolliert eine per S&F angenommene Nachricht und raeumt alte Eintraege auf."""
        now = time.time()
        entry_ts = now if ts is None else float(ts)
        cutoff = now - 30.0 * 86400.0
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO fwd_rx_log
                   (ts, partner, kind, rubric, title, sender, recipient, bid, session)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    entry_ts,
                    (partner or "").strip().upper(),
                    (kind or "bulletin").strip().lower(),
                    (rubric or "").strip(),
                    (title or "").strip(),
                    (sender or "").strip().upper(),
                    (recipient or "").strip().upper(),
                    (bid or "").strip(),
                    float(session or 0.0),
                ),
            )
            # Aufraeumen nur beim Schreiben: aelter als 30 Tage und hoechstens 5000 Zeilen
            self._conn.execute("DELETE FROM fwd_rx_log WHERE ts < ?", (cutoff,))
            if (cur.lastrowid or 0) % 50 == 0:
                self._conn.execute(
                    """DELETE FROM fwd_rx_log
                       WHERE id NOT IN (SELECT id FROM fwd_rx_log ORDER BY id DESC LIMIT 5000)"""
                )
            self._conn.commit()

    def fwd_rx_last_session(self) -> Optional[float]:
        """Liefert den Zeitstempel der juengsten S&F-Eingangssitzung oder None."""
        with self._lock:
            row = self._conn.execute(
                """SELECT session FROM fwd_rx_log
                   WHERE session > 0
                   ORDER BY ts DESC, id DESC LIMIT 1"""
            ).fetchone()
        return float(row["session"]) if row else None

    def fwd_rx_list(self, limit: int = 500, since: Optional[float] = None,
                    session: Optional[float] = None) -> list[dict]:
        """Liefert eingegangene S&F-Nachrichten (neueste zuerst)."""
        lim = max(0, min(int(limit), 2000))
        clauses: list[str] = []
        params: list[object] = []
        if since is not None:
            clauses.append("ts >= ?")
            params.append(float(since))
        if session is not None:
            clauses.append("session = ?")
            params.append(float(session))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(lim)
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT id, ts, partner, kind, rubric, title, sender, recipient, bid, session
                    FROM fwd_rx_log {where}
                    ORDER BY ts DESC, id DESC LIMIT ?""",
                params,
            ).fetchall()
        return [
            {
                "id": r["id"],
                "ts": r["ts"],
                "partner": r["partner"],
                "kind": r["kind"],
                "rubric": r["rubric"],
                "title": r["title"],
                "sender": r["sender"],
                "recipient": r["recipient"],
                "bid": r["bid"],
                "session": r["session"],
            }
            for r in rows
        ]
