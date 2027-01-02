"""SQLite-Persistenz fuer APRS-Pakete, Beobachtungen und Stationen."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from .model import AprsPacket


class AprsStore:
    """Thread-sicherer SQLite-Speicher fuer APRS-Daten."""

    _PRUNE_BATCH = 1000

    def __init__(
        self,
        path: str | Path,
        packet_retention_days: int = 7,
        station_retention_days: int = 30,
        max_packets: int = 50000,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.packet_retention_days = max(1, int(packet_retention_days))
        self.station_retention_days = max(1, int(station_retention_days))
        self.max_packets = max(1, int(max_packets))

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS packets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                src TEXT NOT NULL,
                dst TEXT NOT NULL,
                path TEXT NOT NULL,
                raw TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload TEXT NOT NULL,
                lat REAL,
                lon REAL,
                ambiguity INTEGER NOT NULL DEFAULT 0,
                symbol_table TEXT NOT NULL DEFAULT '',
                symbol_code TEXT NOT NULL DEFAULT '',
                comment TEXT NOT NULL DEFAULT '',
                msg_to TEXT NOT NULL DEFAULT '',
                msg_text TEXT NOT NULL DEFAULT '',
                msg_id TEXT NOT NULL DEFAULT '',
                parse_status TEXT NOT NULL DEFAULT 'ok'
            );
            CREATE INDEX IF NOT EXISTS idx_packets_ts ON packets(ts DESC);

            CREATE TABLE IF NOT EXISTS observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                packet_id INTEGER NOT NULL REFERENCES packets(id) ON DELETE CASCADE,
                transport TEXT NOT NULL,
                rx_ts REAL NOT NULL,
                path TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_observations_packet_id
                ON observations(packet_id);

            CREATE TABLE IF NOT EXISTS stations (
                call TEXT PRIMARY KEY,
                lat REAL,
                lon REAL,
                ambiguity INTEGER NOT NULL DEFAULT 0,
                symbol_table TEXT NOT NULL DEFAULT '',
                symbol_code TEXT NOT NULL DEFAULT '',
                comment TEXT NOT NULL DEFAULT '',
                last_rx_ts REAL NOT NULL DEFAULT 0.0,
                last_pos_ts REAL NOT NULL DEFAULT 0.0,
                last_transport TEXT NOT NULL DEFAULT '',
                packet_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_stations_last_rx
                ON stations(last_rx_ts DESC);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None  # type: ignore[assignment]

    def _open(self) -> bool:
        return self._conn is not None

    def add_packet(self, packet: AprsPacket) -> int:
        path_str = ",".join(packet.path)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO packets (
                    ts, src, dst, path, raw, kind, payload,
                    lat, lon, ambiguity, symbol_table, symbol_code, comment,
                    msg_to, msg_text, msg_id, parse_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(packet.rx_ts),
                    packet.src,
                    packet.dst,
                    path_str,
                    packet.raw,
                    packet.kind,
                    packet.payload,
                    packet.lat,
                    packet.lon,
                    int(packet.ambiguity),
                    packet.symbol_table,
                    packet.symbol_code,
                    packet.comment,
                    packet.msg_to,
                    packet.msg_text,
                    packet.msg_id,
                    packet.parse_status,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def add_observation(
        self, packet_id: int, transport: str, rx_ts: float, path: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO observations (packet_id, transport, rx_ts, path)
                VALUES (?, ?, ?, ?)
                """,
                (int(packet_id), transport, float(rx_ts), path),
            )
            self._conn.commit()

    def upsert_station(self, packet: AprsPacket) -> None:
        call = (packet.src or "").strip().upper()
        if not call:
            return
        rx_ts = float(packet.rx_ts)
        has_pos = packet.lat is not None and packet.lon is not None

        with self._lock:
            row = self._conn.execute(
                """
                SELECT last_rx_ts, last_pos_ts, last_transport, packet_count
                FROM stations WHERE call = ?
                """,
                (call,),
            ).fetchone()

            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO stations (
                        call, lat, lon, ambiguity, symbol_table, symbol_code,
                        comment, last_rx_ts, last_pos_ts, last_transport,
                        packet_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        call,
                        packet.lat if has_pos else None,
                        packet.lon if has_pos else None,
                        int(packet.ambiguity) if has_pos else 0,
                        packet.symbol_table if has_pos else "",
                        packet.symbol_code if has_pos else "",
                        packet.comment if has_pos else "",
                        rx_ts,
                        rx_ts if has_pos else 0.0,
                        packet.transport,
                    ),
                )
            else:
                new_count = int(row["packet_count"]) + 1
                prev_rx = float(row["last_rx_ts"])
                prev_pos = float(row["last_pos_ts"])
                new_rx = rx_ts if rx_ts >= prev_rx else prev_rx
                new_transport = (
                    packet.transport if rx_ts >= prev_rx else row["last_transport"]
                )
                if has_pos and rx_ts >= prev_pos:
                    self._conn.execute(
                        """
                        UPDATE stations
                        SET lat = ?, lon = ?, ambiguity = ?, symbol_table = ?,
                            symbol_code = ?, comment = ?, last_rx_ts = ?,
                            last_pos_ts = ?, last_transport = ?, packet_count = ?
                        WHERE call = ?
                        """,
                        (
                            packet.lat,
                            packet.lon,
                            int(packet.ambiguity),
                            packet.symbol_table,
                            packet.symbol_code,
                            packet.comment,
                            new_rx,
                            rx_ts,
                            new_transport,
                            new_count,
                            call,
                        ),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE stations
                        SET last_rx_ts = ?, last_transport = ?, packet_count = ?
                        WHERE call = ?
                        """,
                        (new_rx, new_transport, new_count, call),
                    )
            self._conn.commit()

    def prune(self, now: Optional[float] = None) -> dict:
        ref = time.time() if now is None else float(now)
        pkt_cutoff = ref - self.packet_retention_days * 86400.0
        stn_cutoff = ref - self.station_retention_days * 86400.0

        deleted_packets = 0
        with self._lock:
            if not self._open():
                return {"packets": 0, "stations": 0}
            # Aeltere Pakete batchweise loeschen.
            while True:
                cur = self._conn.execute(
                    """
                    DELETE FROM packets
                    WHERE id IN (
                        SELECT id FROM packets WHERE ts < ? LIMIT ?
                    )
                    """,
                    (pkt_cutoff, self._PRUNE_BATCH),
                )
                self._conn.commit()
                if cur.rowcount <= 0:
                    break
                deleted_packets += cur.rowcount

            # Ueberzahl an Paketen (aelteste zuerst) batchweise kuerzen.
            while True:
                total = self.packet_count()
                excess = total - self.max_packets
                if excess <= 0:
                    break
                batch = min(excess, self._PRUNE_BATCH)
                cur = self._conn.execute(
                    """
                    DELETE FROM packets
                    WHERE id IN (
                        SELECT id FROM packets ORDER BY ts ASC, id ASC LIMIT ?
                    )
                    """,
                    (batch,),
                )
                self._conn.commit()
                if cur.rowcount <= 0:
                    break
                deleted_packets += cur.rowcount

            cur_stn = self._conn.execute(
                "DELETE FROM stations WHERE last_rx_ts < ?",
                (stn_cutoff,),
            )
            self._conn.commit()
            deleted_stations = max(0, cur_stn.rowcount)

        return {"packets": deleted_packets, "stations": deleted_stations}

    def packet_count(self) -> int:
        with self._lock:
            if not self._open():
                return 0
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM packets").fetchone()
            return int(row["cnt"]) if row else 0

    def station_count(self) -> int:
        with self._lock:
            if not self._open():
                return 0
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM stations").fetchone()
            return int(row["cnt"]) if row else 0

    def stations(self, since_hours: float = 24.0, limit: int = 500) -> list[dict]:
        cutoff = time.time() - max(0.0, float(since_hours)) * 3600.0
        lim = max(1, int(limit))
        with self._lock:
            if not self._open():
                return []
            rows = self._conn.execute(
                """
                SELECT call, lat, lon, ambiguity, symbol_table, symbol_code,
                       comment, last_rx_ts, last_transport, packet_count
                FROM stations
                WHERE last_rx_ts >= ?
                ORDER BY last_rx_ts DESC
                LIMIT ?
                """,
                (cutoff, lim),
            ).fetchall()
        return [
            {
                "call": row["call"],
                "lat": row["lat"],
                "lon": row["lon"],
                "ambiguity": row["ambiguity"],
                "symbol_table": row["symbol_table"],
                "symbol_code": row["symbol_code"],
                "comment": row["comment"],
                "last_rx_ts": row["last_rx_ts"],
                "last_transport": row["last_transport"],
                "packet_count": row["packet_count"],
            }
            for row in rows
        ]

    def packets(self, limit: int = 100, offset: int = 0) -> list[dict]:
        lim = max(1, int(limit))
        off = max(0, int(offset))
        with self._lock:
            if not self._open():
                return []
            rows = self._conn.execute(
                """
                SELECT id, ts, src, dst, path, raw, kind, payload,
                       lat, lon, ambiguity, symbol_table, symbol_code, comment,
                       msg_to, msg_text, msg_id, parse_status
                FROM packets
                ORDER BY ts DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (lim, off),
            ).fetchall()

            ids = [int(r["id"]) for r in rows]
            transports_by_id: dict[int, list[str]] = {pid: [] for pid in ids}
            if ids:
                placeholders = ",".join("?" for _ in ids)
                obs_rows = self._conn.execute(
                    f"""
                    SELECT packet_id, transport
                    FROM observations
                    WHERE packet_id IN ({placeholders})
                    ORDER BY id ASC
                    """,
                    ids,
                ).fetchall()
                for obs in obs_rows:
                    pid = int(obs["packet_id"])
                    tr = obs["transport"]
                    if tr not in transports_by_id[pid]:
                        transports_by_id[pid].append(tr)

        return [
            {
                "id": int(row["id"]),
                "ts": row["ts"],
                "src": row["src"],
                "dst": row["dst"],
                "path": row["path"],
                "raw": row["raw"],
                "kind": row["kind"],
                "payload": row["payload"],
                "lat": row["lat"],
                "lon": row["lon"],
                "ambiguity": row["ambiguity"],
                "symbol_table": row["symbol_table"],
                "symbol_code": row["symbol_code"],
                "comment": row["comment"],
                "msg_to": row["msg_to"],
                "msg_text": row["msg_text"],
                "msg_id": row["msg_id"],
                "parse_status": row["parse_status"],
                "transports": transports_by_id.get(int(row["id"]), []),
            }
            for row in rows
        ]
