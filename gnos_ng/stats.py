"""Verkehrsstatistik fuer die Weboberflaeche (Lagezentrum).

Zaehlt je Minute Ereignisse je Weg und Richtung:

* ``hf_tx``/``hf_rx``     Kurzwelle (Port mit Mercury/VARA): Nutzframes/Payloads
* ``vhf_tx``/``vhf_rx``   UKW (AX.25 ueber Direwolf/KISS): I- und UI-Frames mit Inhalt
* ``mesh_tx``/``mesh_rx`` MeshCom-Zeilen
* ``mail_in``             eingelieferte Mails (in die Warteschlange)
* ``mail_out``            zugestellte Mails
* ``mail_rx``             empfangene bzw. abgeholte Mails (Eingang)

Dazu fuer jeden Funk-Port den Kanalzustand (DCD frei/belegt/unbekannt) und,
wenn vorhanden, den SN-Wert von Mercury/VARA - je Minute, 30 Minuten, nur im
Speicher.

Gespeichert wird in ``web_stats.json`` neben der Mailbox, hoechstens einmal
je Minute, 7 Tage aufbewahrt.  Keine erfundenen Werte: was nicht gezaehlt
wurde, ist 0 bzw. fehlt.  Nur Standardbibliothek.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

KEYS = ("hf_tx", "hf_rx", "vhf_tx", "vhf_rx", "mesh_tx", "mesh_rx",
        "mail_in", "mail_out", "mail_rx")
DAILY_KEYS = (
    "bc_rx", "bc_tx",
    "conn_total", "conn_box", "conn_convers",
    "bbs_msg", "bbs_msg_local", "bbs_msg_sync", "bbs_msg_sf",
    "mail_in", "mail_out", "mail_rx",
    "mesh_live", "beacons",
)
MAIL_DAILY_KEYS = ("mail_in", "mail_out", "mail_rx")
WAYS = ("hf", "vhf", "mesh")             # Funkwege mit Ring
KEEP_DAYS = 7
DAILY_KEEP_DAYS = 8
SAVE_EVERY = 60.0
CHANNEL_MINUTES = 30
FILE_NAME = "web_stats.json"
VERSION = 1
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def minute_of(ts: float) -> int:
    return int(ts // 60)


def _day_date(ts: Optional[float] = None) -> datetime.date:
    t = time.time() if ts is None else ts
    lt = time.localtime(t)
    return datetime.date(lt.tm_year, lt.tm_mon, lt.tm_mday)


def local_day(ts: Optional[float] = None) -> str:
    return _day_date(ts).isoformat()


def _base_call(call: str) -> str:
    text = (call or "").strip().upper()
    if not text:
        return ""
    return text.split("-", 1)[0].strip()


class TrafficStats:
    """Minutenzaehler je Weg, thread-sicher, mit JSON-Sicherung."""

    def __init__(self, path: Optional[Path] = None, log=None) -> None:
        self.path = Path(path) if path else None
        self.log = log
        self._lock = threading.Lock()
        self._minutes: dict[int, dict[str, int]] = {}
        self._daily: dict[str, dict[str, int]] = {}
        self._daily_calls: dict[str, set[str]] = {}
        self._daily_hamnet: dict[str, set[str]] = {}
        self._dirty = False
        self._saved_at = 0.0
        self.started = time.time()
        # Kanalverlauf: Port -> {Minute: {"free": n, "busy": n, "unknown": n, "snr": [..]}}
        self._channels: dict[str, dict[int, dict]] = {}
        self._channel_kind: dict[str, str] = {}
        self._mesh_tx_seen: Optional[int] = None
        self.load_problem = ""

    # -- Zaehlen -------------------------------------------------------------
    def count(self, key: str, n: int = 1, ts: Optional[float] = None) -> None:
        if key not in KEYS or n <= 0:
            return
        t = time.time() if ts is None else ts
        m = minute_of(t)
        day = local_day(t) if key in MAIL_DAILY_KEYS else ""
        with self._lock:
            bucket = self._minutes.setdefault(m, {})
            bucket[key] = bucket.get(key, 0) + int(n)
            if day:
                db = self._daily.setdefault(day, {})
                db[key] = db.get(key, 0) + int(n)
            self._dirty = True

    def count_daily(self, key: str, n: int = 1, ts: Optional[float] = None) -> None:
        if key not in DAILY_KEYS or n <= 0:
            return
        day = local_day(ts)
        with self._lock:
            db = self._daily.setdefault(day, {})
            db[key] = db.get(key, 0) + int(n)
            self._dirty = True

    def record_heard(self, call: str, ts: Optional[float] = None) -> None:
        base = _base_call(call)
        if not base:
            return
        day = local_day(ts)
        with self._lock:
            seen = self._daily_calls.setdefault(day, set())
            if base not in seen:
                seen.add(base)
                self._dirty = True

    def record_hamnet_login(self, call: str, ts: Optional[float] = None) -> None:
        base = _base_call(call)
        if not base:
            return
        day = local_day(ts)
        with self._lock:
            seen = self._daily_hamnet.setdefault(day, set())
            if base not in seen:
                seen.add(base)
                self._dirty = True

    def mesh_tx_total(self, total: int, ts: Optional[float] = None) -> None:
        """Sendezaehler des MeshCom-Gateways abgleichen (Differenz zaehlen)."""
        total = int(total or 0)
        prev = self._mesh_tx_seen
        self._mesh_tx_seen = total
        if prev is None or total < prev:      # erster Blick bzw. neues Gateway
            if prev is not None and total > 0:
                self.count("mesh_tx", total, ts)
            return
        self.count("mesh_tx", total - prev, ts)

    def sample_channel(self, port: str, kind: str, dcd: str,
                       snr: Optional[float] = None, ts: Optional[float] = None) -> None:
        state = dcd if dcd in ("free", "busy") else "unknown"
        m = minute_of(time.time() if ts is None else ts)
        with self._lock:
            self._channel_kind[port] = kind
            per = self._channels.setdefault(port, {})
            slot = per.setdefault(m, {"free": 0, "busy": 0, "unknown": 0, "snr": []})
            slot[state] += 1
            if snr is not None:
                slot["snr"].append(float(snr))
            for old in [k for k in per if k <= m - CHANNEL_MINUTES]:
                del per[old]

    # -- Auswerten -------------------------------------------------------------
    def _range(self, first: int, last: int) -> list[dict]:
        with self._lock:
            return [dict(self._minutes.get(m, {})) for m in range(first, last + 1)]

    def hours(self, now: Optional[float] = None, count: int = 24) -> list[dict]:
        """Stundensummen der letzten ``count`` Stunden (aelteste zuerst);
        die letzte Stunde ist die laufende."""
        now = time.time() if now is None else now
        this_hour = int(now // 3600)
        out = []
        with self._lock:
            items = list(self._minutes.items())
        for h in range(this_hour - count + 1, this_hour + 1):
            total = dict.fromkeys(KEYS, 0)
            for m, bucket in items:
                if m // 60 == h:
                    for k, v in bucket.items():
                        total[k] += v
            out.append({"start": h * 3600, **total})
        return out

    def ring(self, way: str, now: Optional[float] = None, minutes: int = 60) -> int:
        """Anteil der Minuten (0-100) der letzten ``minutes`` mit Verkehr."""
        now = time.time() if now is None else now
        last = minute_of(now)
        active = 0
        for bucket in self._range(last - minutes + 1, last):
            if bucket.get(f"{way}_tx", 0) or bucket.get(f"{way}_rx", 0):
                active += 1
        return round(100 * active / minutes)

    def channels(self, now: Optional[float] = None) -> list[dict]:
        now = time.time() if now is None else now
        last = minute_of(now)
        out = []
        with self._lock:
            names = list(self._channels)
            for name in names:
                per = self._channels[name]
                if not per:
                    continue
                cells, snr = [], []
                for m in range(last - CHANNEL_MINUTES + 1, last + 1):
                    slot = per.get(m)
                    if slot is None:
                        cells.append(None)
                        continue
                    if slot["busy"]:
                        state = "busy"
                    elif slot["free"]:
                        state = "free"
                    else:
                        state = "unknown"
                    cells.append(state)
                    if slot["snr"]:
                        snr.append({"t": m * 60, "db": round(sum(slot["snr"]) / len(slot["snr"]), 1)})
                out.append({"port": name, "kind": self._channel_kind.get(name, ""),
                            "start": (last - CHANNEL_MINUTES + 1) * 60, "dcd": cells, "snr": snr})
        return out

    def daily_snapshot(self, now: Optional[float] = None) -> dict:
        """Tageszaehler fuer heute, gestern und die letzten 7 Tage (aelteste zuerst)."""
        today = _day_date(now)
        days_7 = [(today - datetime.timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
        yesterday = (today - datetime.timedelta(days=1)).isoformat()
        prev_7 = [(today - datetime.timedelta(days=i)).isoformat() for i in range(1, 8)]
        today_str = days_7[-1]
        with self._lock:
            counts = {d: dict(self._daily.get(d, {})) for d in days_7}
            y_counts = dict(self._daily.get(yesterday, {}))
            heard_series = [len(self._daily_calls.get(d, ())) for d in days_7]
            heard_today = set(self._daily_calls.get(today_str, ()))
            heard_yesterday = len(self._daily_calls.get(yesterday, ()))
            heard_prev = set()
            for d in prev_7:
                heard_prev.update(self._daily_calls.get(d, ()))
            hamnet_series = [len(self._daily_hamnet.get(d, ())) for d in days_7]
            hamnet_today = len(self._daily_hamnet.get(today_str, ()))
            hamnet_yesterday = len(self._daily_hamnet.get(yesterday, ()))
        return {
            "days": days_7,
            "yesterday": yesterday,
            "counts": counts,
            "y_counts": y_counts,
            "heard": {
                "today": len(heard_today),
                "yesterday": heard_yesterday,
                "series": heard_series,
                "new": len(heard_today - heard_prev),
            },
            "hamnet": {
                "today": hamnet_today,
                "yesterday": hamnet_yesterday,
                "series": hamnet_series,
            },
        }

    # -- Aufbewahren --------------------------------------------------------------
    def prune(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        limit = minute_of(now - KEEP_DAYS * 86400)
        keep_min = (_day_date(now) - datetime.timedelta(days=DAILY_KEEP_DAYS - 1)).isoformat()
        with self._lock:
            old = [m for m in self._minutes if m < limit]
            for m in old:
                del self._minutes[m]
            dirty = bool(old)
            for store in (self._daily, self._daily_calls, self._daily_hamnet):
                old_days = [d for d in store if d < keep_min]
                for d in old_days:
                    del store[d]
                if old_days:
                    dirty = True
            if dirty:
                self._dirty = True

    def load(self) -> None:
        """Einlesen; fehlt die Datei oder ist sie kaputt: leer starten."""
        self.load_problem = ""
        if self.path is None:
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.load_problem = "missing"
            self._note("web stats: %s not found - starting empty", self.path)
            return
        except OSError as exc:
            self.load_problem = f"unreadable: {exc}"
            self._warn("web stats: %s unreadable (%s) - starting empty", self.path, exc)
            return
        try:
            data = json.loads(raw)
            minutes = {}
            for key, bucket in (data.get("minutes") or {}).items():
                m = int(key)
                minutes[m] = {k: int(v) for k, v in bucket.items() if k in KEYS and int(v) > 0}
            daily = {}
            for day, bucket in (data.get("daily") or {}).items():
                if isinstance(day, str) and _DAY_RE.match(day) and isinstance(bucket, dict):
                    cleaned = {k: int(v) for k, v in bucket.items() if k in DAILY_KEYS and int(v) > 0}
                    if cleaned:
                        daily[day] = cleaned
            daily_calls = self._load_call_sets(data.get("daily_calls"))
            daily_hamnet = self._load_call_sets(data.get("daily_hamnet"))
        except (ValueError, TypeError, AttributeError) as exc:
            self.load_problem = f"damaged: {exc}"
            self._warn("web stats: %s damaged (%s) - starting empty", self.path, exc)
            return
        with self._lock:
            self._minutes = minutes
            self._daily = daily
            self._daily_calls = daily_calls
            self._daily_hamnet = daily_hamnet
        self.prune()

    @staticmethod
    def _load_call_sets(raw_map) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        if not raw_map:
            return out
        for day, calls in raw_map.items():
            if not (isinstance(day, str) and _DAY_RE.match(day)):
                continue
            vals = {_base_call(str(c)) for c in calls if str(c).strip()}
            vals.discard("")
            if vals:
                out[day] = vals
        return out

    def save(self, force: bool = False, now: Optional[float] = None) -> bool:
        """Hoechstens einmal je Minute schreiben (``force`` beim Beenden)."""
        now = time.time() if now is None else now
        if self.path is None or not self._dirty:
            return False
        if not force and now - self._saved_at < SAVE_EVERY:
            return False
        self.prune(now)
        with self._lock:
            data = {
                "version": VERSION,
                "saved": now,
                "minutes": {str(m): b for m, b in sorted(self._minutes.items()) if b},
                "daily": {d: b for d, b in sorted(self._daily.items()) if b},
                "daily_calls": {d: sorted(s) for d, s in sorted(self._daily_calls.items()) if s},
                "daily_hamnet": {d: sorted(s) for d, s in sorted(self._daily_hamnet.items()) if s},
            }
            self._dirty = False
        self._saved_at = now
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            self._warn("web stats: could not write %s (%s)", self.path, exc)
            with self._lock:
                self._dirty = True
            return False
        return True

    def _warn(self, fmt, *args) -> None:
        if self.log is not None:
            self.log.warning(fmt, *args)

    def _note(self, fmt, *args) -> None:
        if self.log is not None:
            self.log.info(fmt, *args)


class StatsMixin:
    """Anbindung an ``GnosApp``: Zaehlpunkte und Zeitgeber."""

    STATS_SAMPLE_EVERY = 10.0      # Kanalzustand abtasten (s)

    def _stats_init(self) -> None:
        path = Path(self.cfg.mailbox_path).expanduser().parent / FILE_NAME
        self.stats = TrafficStats(path, self.log)
        self.stats.load()
        self._stats_sampled = 0.0

    def _stats_way(self, port=None) -> str:
        from .web.state import port_kind
        try:
            kind = port_kind(port if port is not None else self._ctx_port())
        except Exception:
            return ""
        return {"KW": "hf", "UKW": "vhf"}.get(kind, "")

    def _stats_frame(self, direction: str, frame, port=None) -> None:
        """AX.25-Nutzframe (I/UI mit Inhalt) zaehlen."""
        stats = getattr(self, "stats", None)
        if stats is None or frame is None or direction not in ("TX", "RX"):
            return
        if frame.type not in ("I", "UI") or not frame.info:
            return
        way = self._stats_way(port)
        if way:
            stats.count(f"{way}_{direction.lower()}")

    def _stats_count(self, key: str, n: int = 1) -> None:
        try:
            stats = getattr(self, "stats", None)
            if stats is not None:
                stats.count(key, n)
        except Exception:
            pass

    def _stats_daily(self, key: str, n: int = 1) -> None:
        try:
            stats = getattr(self, "stats", None)
            if stats is not None:
                stats.count_daily(key, n)
        except Exception:
            pass

    def _stats_heard(self, entry) -> None:
        try:
            stats = getattr(self, "stats", None)
            if stats is not None and entry is not None:
                stats.record_heard(getattr(entry, "call", ""))
        except Exception:
            pass

    def _stats_hamnet_login(self, call: str) -> None:
        try:
            stats = getattr(self, "stats", None)
            if stats is not None:
                stats.record_hamnet_login(call)
        except Exception:
            pass

    def _stats_bbs_message(self, source: str = "") -> None:
        try:
            stats = getattr(self, "stats", None)
            if stats is None:
                return
            stats.count_daily("bbs_msg")
            if source == "local":
                stats.count_daily("bbs_msg_local")
            elif source == "sync":
                stats.count_daily("bbs_msg_sync")
            elif source == "sf":
                stats.count_daily("bbs_msg_sf")
        except Exception:
            pass

    def _tick_stats(self, now: float) -> None:
        stats = getattr(self, "stats", None)
        if stats is None:
            return
        gw = getattr(self, "meshcom", None)
        if gw is not None:
            stats.mesh_tx_total(getattr(gw, "tx_count", 0), now)
        if now - self._stats_sampled >= self.STATS_SAMPLE_EVERY:
            self._stats_sampled = now
            from .web.state import port_kind
            for name, port in list(self.ports.items()):
                if not getattr(port, "running", False):
                    continue
                try:
                    dcd = port.dcd_status()
                except Exception:
                    dcd = "unknown"
                transport = getattr(port, "transport", None)
                snr = getattr(transport, "snr_db", None) if hasattr(transport, "bitrate_bps") else None
                stats.sample_channel(name, port_kind(port), dcd, snr or None, now)
        stats.save(now=now)

    def _stats_close(self) -> None:
        stats = getattr(self, "stats", None)
        if stats is not None:
            stats.save(force=True)
