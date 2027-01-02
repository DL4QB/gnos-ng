"""Zentraler APRS-Dienst (Koordination von Store, Dedup, KISS-RX und IS)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .. import __version__ as _GNOS_VERSION
from .is_client import IsClient
from .kiss_client import KissClient
from .model import AprsPacket
from .parser import parse_line
from .store import AprsStore

_DEDUP_WINDOW_S = 30.0
_PRUNE_INTERVAL_S = 300.0


def _is_valid_passcode(value: str) -> bool:
    s = (value or "").strip()
    if not s or len(s) > 5 or not s.isdigit():
        return False
    num = int(s)
    return 0 <= num <= 32767


def _parse_home_coords(cfg) -> tuple[float | None, float | None]:
    raw_lat = cfg.get("aprs", "home_lat", "").strip()
    raw_lon = cfg.get("aprs", "home_lon", "").strip()
    if not raw_lat or not raw_lon:
        return None, None
    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except ValueError:
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return lat, lon


def _is_printable_single_line(text: str) -> bool:
    if "\r" in text or "\n" in text:
        return False
    return all(ch.isprintable() for ch in text)


class AprsService:
    """Verwaltet APRS-Empfang, Deduplizierung, SQLite-Store und IS-TX."""

    def __init__(
        self,
        cfg,
        logger=None,
        store_path: str | Path | None = None,
        version: str | None = None,
        is_client_factory: Optional[Callable[..., IsClient]] = None,
        kiss_client_factory: Optional[Callable[..., KissClient]] = None,
    ) -> None:
        self.cfg = cfg
        self.log = logger
        self._store_path = Path(store_path) if store_path is not None else None
        self.version = version or _GNOS_VERSION
        self._is_client_factory = is_client_factory or IsClient
        self._kiss_client_factory = kiss_client_factory or KissClient

        self._lock = threading.RLock()
        self._store: Optional[AprsStore] = None
        self._is_client: Optional[IsClient] = None
        self._kiss_client: Optional[KissClient] = None

        self._enabled = False
        self._callsign = ""
        self._map_tiles = "osm"
        self._home_lat: float | None = None
        self._home_lon: float | None = None
        self._is_enabled = False
        self._is_host = "euro.aprs2.net"
        self._is_port = 14580
        self._is_filter = ""
        self._is_tx_enabled = False
        self._is_init_error = ""
        self._kiss_enabled = False
        self._kiss_host = ""
        self._kiss_port = 8001
        self._kiss_init_error = ""

        self._dedup: dict[tuple[str, str, str], tuple[float, int]] = {}
        self._rx_packets = 0
        self._rx_duplicates = 0
        self._parse_errors = 0
        self._last_prune_ts = 0.0

    def _effective_callsign(self) -> str:
        explicit = self.cfg.get("aprs", "callsign", "").strip().upper()
        if explicit:
            return explicit
        return (self.cfg.local_call or "").strip().upper()

    def _read_static_cfg(self) -> None:
        self._callsign = self._effective_callsign()
        tiles = self.cfg.get("aprs", "map_tiles", "osm").strip().lower()
        self._map_tiles = tiles if tiles in ("osm", "none") else "osm"
        self._home_lat, self._home_lon = _parse_home_coords(self.cfg)
        self._is_enabled = self.cfg.getbool("aprs", "is_enabled", False)
        self._is_host = self.cfg.get("aprs", "is_host", "euro.aprs2.net").strip()
        self._is_port = self.cfg.getint("aprs", "is_port", 14580) or 14580
        self._is_filter = self.cfg.get("aprs", "is_filter", "").strip()
        self._is_tx_enabled = self.cfg.getbool("aprs", "is_tx_enabled", False)
        self._kiss_enabled = self.cfg.getbool("aprs", "kiss_enabled", False)
        self._kiss_host = self.cfg.get("aprs", "kiss_host", "").strip()
        self._kiss_port = self.cfg.getint("aprs", "kiss_port", 8001) or 8001

    def start(self) -> None:
        with self._lock:
            self._enabled = self.cfg.getbool("aprs", "enabled", False)
            self._read_static_cfg()
            self._is_init_error = ""
            self._kiss_init_error = ""

            if not self._enabled:
                return

            db_path = (
                self._store_path
                if self._store_path is not None
                else Path(self.cfg.mailbox_path).parent / "aprs.db"
            )
            pkt_days = self.cfg.getint("aprs", "packet_retention_days", 7) or 7
            stn_days = self.cfg.getint("aprs", "station_retention_days", 30) or 30
            self._store = AprsStore(
                db_path,
                packet_retention_days=pkt_days,
                station_retention_days=stn_days,
            )
            self._last_prune_ts = time.time()

            if self._is_enabled:
                passcode = self.cfg.get("aprs", "passcode", "").strip()
                if not self._callsign:
                    self._is_init_error = "missing callsign"
                elif not self._is_host:
                    self._is_init_error = "missing is_host"
                elif not _is_valid_passcode(passcode):
                    self._is_init_error = "invalid passcode"
                else:
                    self._is_client = self._is_client_factory(
                        host=self._is_host,
                        port=self._is_port,
                        callsign=self._callsign,
                        passcode=passcode,
                        filter_text=self._is_filter,
                        version=self.version,
                        on_packet=lambda line: self._handle_raw(line, "is"),
                        logger=self.log,
                    )
                    self._is_client.start()

            if self._kiss_enabled:
                if not self._kiss_host:
                    self._kiss_init_error = "missing kiss_host"
                else:
                    self._kiss_client = self._kiss_client_factory(
                        host=self._kiss_host,
                        port=self._kiss_port,
                        on_packet=lambda line: self._handle_raw(line, "kiss"),
                        logger=self.log,
                    )
                    self._kiss_client.start()

    def stop(self) -> None:
        with self._lock:
            is_client = self._is_client
            kiss_client = self._kiss_client
            store = self._store
            self._is_client = None
            self._kiss_client = None
            self._store = None
            self._enabled = False
            self._dedup.clear()

        if is_client is not None:
            try:
                is_client.stop()
            except Exception:
                if self.log:
                    self.log.exception("error stopping APRS-IS client")
        if kiss_client is not None:
            try:
                kiss_client.stop()
            except Exception:
                if self.log:
                    self.log.exception("error stopping APRS KISS client")
        if store is not None:
            try:
                store.close()
            except Exception:
                if self.log:
                    self.log.exception("error closing APRS store")

    def reconfigure(self) -> None:
        try:
            self.stop()
            self.start()
        except Exception:
            if self.log:
                self.log.exception("error reconfiguring APRS service")

    def tick(self, now: Optional[float] = None) -> None:
        with self._lock:
            if not self._enabled or self._store is None:
                return
            ref = time.time() if now is None else float(now)
            if ref - self._last_prune_ts < _PRUNE_INTERVAL_S:
                return
            store = self._store
            self._last_prune_ts = ref
        try:
            store.prune(ref)
        except Exception:
            if self.log:
                self.log.exception("error pruning APRS store")

    def _cleanup_dedup(self, now: float) -> None:
        if len(self._dedup) < 128:
            return
        expired = [
            key
            for key, (first_ts, _pid) in self._dedup.items()
            if (now - first_ts) > _DEDUP_WINDOW_S
        ]
        for key in expired:
            del self._dedup[key]

    def _handle_raw(self, raw: str, transport: str) -> None:
        try:
            parsed = parse_line(raw)
        except Exception:
            with self._lock:
                self._parse_errors += 1
            return

        if not parsed.get("ok"):
            with self._lock:
                self._parse_errors += 1
            return

        now = time.time()
        key = (
            str(parsed["src"]).upper(),
            str(parsed["dst"]).upper(),
            str(parsed["payload"]),
        )
        path_list = list(parsed.get("path") or [])
        path_str = ",".join(path_list)

        with self._lock:
            store = self._store
            if store is None:
                return
            self._cleanup_dedup(now)
            existing = self._dedup.get(key)
            if existing is not None:
                first_ts, packet_id = existing
                if (now - first_ts) <= _DEDUP_WINDOW_S:
                    self._rx_duplicates += 1
                    store.add_observation(packet_id, transport, now, path_str)
                    return

            pkt = AprsPacket(
                raw=parsed["raw"],
                transport=transport,
                rx_ts=now,
                src=parsed["src"],
                dst=parsed["dst"],
                path=path_list,
                payload=parsed["payload"],
                kind=parsed["kind"],
                lat=parsed["lat"],
                lon=parsed["lon"],
                ambiguity=parsed["ambiguity"],
                symbol_table=parsed["symbol_table"],
                symbol_code=parsed["symbol_code"],
                comment=parsed["comment"],
                msg_to=parsed["msg_to"],
                msg_text=parsed["msg_text"],
                msg_id=parsed["msg_id"],
                parse_status=parsed["parse_status"],
            )
            packet_id = store.add_packet(pkt)
            store.add_observation(packet_id, transport, now, path_str)
            store.upsert_station(pkt)
            self._dedup[key] = (now, packet_id)
            self._rx_packets += 1

    def _can_send_is(self) -> tuple[bool, list[str]]:
        errors: list[str] = []
        if not self._enabled:
            errors.append("APRS service is disabled")
            return False, errors
        if not self._is_tx_enabled:
            errors.append("APRS-IS TX is disabled")
            return False, errors
        if not self._callsign:
            errors.append("missing callsign")
            return False, errors
        if self._is_client is None or not self._is_client.is_connected():
            errors.append("APRS-IS is not connected")
            return False, errors
        if not self._is_client.is_verified():
            errors.append("APRS-IS connection is not verified")
            return False, errors
        return True, errors

    def send_status(self, text: str) -> dict:
        with self._lock:
            ok, errors = self._can_send_is()
            if not ok:
                return {"ok": False, "sent": [], "errors": errors}
            if not isinstance(text, str) or not text or not text.strip():
                return {"ok": False, "sent": [], "errors": ["empty status text"]}
            if len(text) > 100 or not _is_printable_single_line(text):
                return {"ok": False, "sent": [], "errors": ["invalid status text"]}

            line = f"{self._callsign}>APRS,TCPIP*:>{text}"
            client = self._is_client

        if client is None or not client.send_line(line):
            return {"ok": False, "sent": [], "errors": ["failed to send APRS-IS line"]}
        self._handle_raw(line, "is-tx")
        return {"ok": True, "sent": ["is"], "errors": []}

    def send_message(self, to: str, text: str) -> dict:
        with self._lock:
            ok, errors = self._can_send_is()
            if not ok:
                return {"ok": False, "sent": [], "errors": errors}
            target = (to or "").strip().upper() if isinstance(to, str) else ""
            if not (1 <= len(target) <= 9) or not all(
                33 <= ord(ch) <= 126 for ch in target
            ):
                return {"ok": False, "sent": [], "errors": ["invalid addressee"]}
            if not isinstance(text, str) or not text:
                return {"ok": False, "sent": [], "errors": ["empty message text"]}
            if len(text) > 67 or not _is_printable_single_line(text):
                return {"ok": False, "sent": [], "errors": ["invalid message text"]}

            line = f"{self._callsign}>APRS,TCPIP*::" + f"{target.ljust(9)}:{text}"
            client = self._is_client

        if client is None or not client.send_line(line):
            return {"ok": False, "sent": [], "errors": ["failed to send APRS-IS line"]}
        self._handle_raw(line, "is-tx")
        return {"ok": True, "sent": ["is"], "errors": []}

    def summary(self) -> dict:
        """Kurzer Status ohne Datenbankzugriffe (fuer /api/status und SSE)."""
        with self._lock:
            if not self._enabled:
                return {
                    "enabled": False,
                    "is_connected": False,
                    "is_verified": False,
                    "kiss_connected": False,
                    "tx_enabled": False,
                }
            is_st = (
                self._is_client.status()
                if self._is_client is not None
                else {"state": "error" if self._is_init_error else "disabled",
                      "verified": False}
            )
            kiss_st = (
                self._kiss_client.status()
                if self._kiss_client is not None
                else {"state": "error" if self._kiss_init_error else "disabled"}
            )
            return {
                "enabled": True,
                "is_connected": is_st.get("state") == "connected",
                "is_verified": bool(is_st.get("verified")),
                "kiss_connected": kiss_st.get("state") == "connected",
                "tx_enabled": bool(self._is_tx_enabled),
            }

    def stations(self, since_hours: float = 24.0, limit: int = 500) -> list[dict]:
        with self._lock:
            if not self._enabled or self._store is None:
                return []
            store = self._store
        return store.stations(since_hours=since_hours, limit=limit)

    def packets(self, limit: int = 100, offset: int = 0) -> list[dict]:
        with self._lock:
            if not self._enabled or self._store is None:
                return []
            store = self._store
        return store.packets(limit=limit, offset=offset)

    def status(self) -> dict:
        with self._lock:
            if not self._enabled:
                self._read_static_cfg()
                return {
                    "enabled": False,
                    "callsign": self._callsign,
                    "is": {
                        "enabled": self._is_enabled,
                        "host": self._is_host,
                        "port": self._is_port,
                        "filter": self._is_filter,
                        "state": "disabled",
                        "verified": False,
                        "server": "",
                        "last_error": "",
                        "last_rx_ts": 0.0,
                        "rx_count": 0,
                        "tx_count": 0,
                    },
                    "kiss": {
                        "enabled": self._kiss_enabled,
                        "host": self._kiss_host,
                        "port": self._kiss_port,
                        "state": "disabled",
                        "last_error": "",
                        "last_rx_ts": 0.0,
                        "rx_count": 0,
                    },
                    "map_tiles": self._map_tiles,
                    "home_lat": self._home_lat,
                    "home_lon": self._home_lon,
                    "is_tx_enabled": self._is_tx_enabled,
                    "packet_count": 0,
                    "station_count": 0,
                    "rx_packets": 0,
                    "rx_duplicates": 0,
                    "parse_errors": 0,
                }

            is_st = (
                self._is_client.status()
                if self._is_client is not None
                else {
                    "state": "error" if self._is_init_error else "disabled",
                    "verified": False,
                    "server": "",
                    "last_error": self._is_init_error,
                    "last_rx_ts": 0.0,
                    "rx_count": 0,
                    "tx_count": 0,
                }
            )
            kiss_st = (
                self._kiss_client.status()
                if self._kiss_client is not None
                else {
                    "state": "error" if self._kiss_init_error else "disabled",
                    "last_error": self._kiss_init_error,
                    "last_rx_ts": 0.0,
                    "rx_count": 0,
                }
            )
            store = self._store
            pkt_cnt = store.packet_count() if store is not None else 0
            stn_cnt = store.station_count() if store is not None else 0

            return {
                "enabled": True,
                "callsign": self._callsign,
                "is": {
                    "enabled": self._is_enabled,
                    "host": self._is_host,
                    "port": self._is_port,
                    "filter": self._is_filter,
                    "state": is_st["state"],
                    "verified": bool(is_st["verified"]),
                    "server": is_st["server"],
                    "last_error": is_st["last_error"],
                    "last_rx_ts": float(is_st["last_rx_ts"]),
                    "rx_count": int(is_st["rx_count"]),
                    "tx_count": int(is_st["tx_count"]),
                },
                "kiss": {
                    "enabled": self._kiss_enabled,
                    "host": self._kiss_host,
                    "port": self._kiss_port,
                    "state": kiss_st["state"],
                    "last_error": kiss_st["last_error"],
                    "last_rx_ts": float(kiss_st["last_rx_ts"]),
                    "rx_count": int(kiss_st["rx_count"]),
                },
                "map_tiles": self._map_tiles,
                "home_lat": self._home_lat,
                "home_lon": self._home_lon,
                "is_tx_enabled": self._is_tx_enabled,
                "packet_count": pkt_cnt,
                "station_count": stn_cnt,
                "rx_packets": self._rx_packets,
                "rx_duplicates": self._rx_duplicates,
                "parse_errors": self._parse_errors,
            }
