"""Bidirektionaler Abgleich der Mailbox-Rubriken ueber Funk (GNOS/1 BBSYNC).

Konzeptuell an NNTP angelehnt (globale ``msgid`` je Nachricht, Abgleich nur
abonnierter Rubriken aus ``bbs_sync.ini``), aber ueber ``GNOS/1`` mit
``zlib``-Kompression, ``SHA-256``-Pruefung, Batch-Commit und Byte-Offset-Resume
bei Verbindungsabbruch.  Ausschliesslich ueber Funk-Ports, niemals MeshCom.
"""

from __future__ import annotations

import base64
import configparser
import hashlib
import json
import math
import os
import queue
import random
import re
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..ax25 import MAX_FRAME_INFO
from .store import BoxStore, MSGID_RE, NAME_RE, base_call

SYNC_CAP = "bbsync"
DEFAULT_MAX_ATTACH_BYTES = 30 * 1024
DEFAULT_MAX_AGE_DAYS = 14
INITIAL_SYNC_LIMIT = 10
STALE_SYNC_DAYS = 5
BATCH_SIZE = 5
MAX_RETRIES = 5
BUSY_DELAY = 300.0           # s bis zum naechsten Anlauf, wenn der Funk belegt ist
RANDOM_WINDOW = 2 * 3600.0   # time = 00:00: je Fenster ein Lauf zu zufaelliger Minute
RANDOM_MIN_GAP = 15 * 60.0   # s Mindestabstand zweier solcher Laeufe
IDLE_TIMEOUT = 300.0         # s ohne jedes Lebenszeichen der Gegenstelle
MAX_BUNDLE = 2 * 1024 * 1024     # komprimiertes Buendel
MAX_UNPACKED = 8 * 1024 * 1024   # nach dem Entpacken
# Gegenstellen verwerfen Zeilen ueber 8192 Byte: ein groesserer Plan geht als
# Buendel "plan" (Client meldet plan_bundle), an 0.37.8 gekuerzt.
MAX_PLAN_LINE = 7000
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _effective_attach_limit(own_limit: int, peer_limit: object) -> int:
    """Beidseitiges wirksames Anhanglimit aus eigenem und Gegenstellen-Wert."""
    own = max(0, int(own_limit))
    if peer_limit is None or peer_limit == "" or isinstance(peer_limit, bool):
        return own
    try:
        peer = max(0, int(peer_limit))
    except (TypeError, ValueError):
        return own
    return min(own, peer)

DEFAULT_SYNC_INI = """\
# Abonnierte Mailbox-Rubriken fuer den automatischen Abgleich (bbs_sync.ini).
# Nur Rubriken, die auf dem Server (z. B. DL4QB-10) existieren, werden in
# beide Richtungen synchronisiert.  Komma- oder zeilenweise angeben.
# Anfangs ist nichts abonniert: der erste Abgleich holt nur die Liste der
# Server-Rubriken; was hier (oder in der Weboberflaeche) abonniert wird,
# gleicht GNOS danach ab.
[bbs_sync]
rubrics =
"""


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def ensure_sync_ini(path: Path) -> Path:
    """Legt eine Beispiel-``bbs_sync.ini`` an, falls noch keine existiert."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_SYNC_INI, encoding="utf-8")
    return path


def load_sync_rubrics(path: Path) -> list[str]:
    """Liest abonnierte Rubriken aus ``bbs_sync.ini`` (Reihenfolge bleibt)."""
    path = Path(path)
    if not path.is_file():
        return []
    cp = configparser.ConfigParser(allow_no_value=True)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return []
    seen: set[str] = set()
    out: list[str] = []

    def add(name: str) -> None:
        clean = name.strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)

    for sec in ("bbs_sync", "rubrics"):
        if not cp.has_section(sec):
            continue
        for key, val in cp.items(sec):
            if sec == "bbs_sync" and key.lower() == "rubrics":
                for part in (val or "").replace(";", ",").replace("\n", ",").split(","):
                    for token in part.split():
                        add(token)
            elif val is None or str(val).strip().lower() in ("", "1", "yes", "true", "on"):
                add(key)
    return out


def save_sync_rubrics(path: Path, rubrics: list[str]) -> list[str]:
    """Speichert abonnierte Rubriken in ``bbs_sync.ini`` (Sektion ``[rubrics]``)."""
    path = Path(path)
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in rubrics or []:
        name = str(raw or "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            cleaned.append(name)
    lines = ["# Abonnierte Rubriken fuer BBS-Sync (eine je Zeile)", "[rubrics]"]
    lines.extend(cleaned)
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return cleaned


def load_server_rubrics(path: Path) -> dict:
    """Liest den zuletzt vom BBS-Server gemeldeten Rubrik-Katalog."""
    path = Path(path)
    empty = {"updated_at": 0.0, "server": "", "rubrics": []}
    if not path.is_file():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return empty
    if not isinstance(data, dict):
        return empty
    raw_list = data.get("rubrics", [])
    rubrics: list[dict] = []
    seen: set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            try:
                count = max(0, int(item.get("count", 0) or 0))
            except (TypeError, ValueError):
                count = 0
            rubrics.append({"name": name, "count": count})
    try:
        updated = float(data.get("updated_at", 0.0) or 0.0)
    except (TypeError, ValueError):
        updated = 0.0
    return {
        "updated_at": updated,
        "server": str(data.get("server", "") or ""),
        "rubrics": rubrics,
    }


def save_server_rubrics(path: Path, rubrics: list[dict], server: str = "") -> list[dict]:
    """Speichert den vom BBS-Server uebermittelten Rubrik-Katalog atomar."""
    path = Path(path)
    seen: set[str] = set()
    cleaned: list[dict] = []
    for item in rubrics or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        try:
            count = max(0, int(item.get("count", 0) or 0))
        except (TypeError, ValueError):
            count = 0
        cleaned.append({"name": name, "count": count})
    cleaned.sort(key=lambda r: r["name"].lower())
    payload = {
        "updated_at": round(time.time(), 1),
        "server": str(server or ""),
        "rubrics": cleaned,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return cleaned


def parse_hhmm(text: str) -> Optional[tuple[int, int]]:
    """Parst ``HH:MM`` (00:00..23:59) -> ``(hour, minute)`` oder ``None``."""
    raw = (text or "").strip()
    if ":" not in raw:
        return None
    h_s, _, m_s = raw.partition(":")
    if not (h_s.isdigit() and m_s.isdigit()):
        return None
    h, m = int(h_s), int(m_s)
    if 0 <= h <= 23 and 0 <= m <= 59:
        return h, m
    return None


def next_schedule_ts(hhmm: str, now: Optional[float] = None) -> float:
    """Naechster Zeitstempel fuer ``HH:MM`` ab ``now``."""
    parsed = parse_hhmm(hhmm)
    if parsed is None:
        return 0.0
    now = time.time() if now is None else now
    lt = time.localtime(now)
    cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                        parsed[0], parsed[1], 0, lt.tm_wday, lt.tm_yday, lt.tm_isdst))
    if cand < now:
        cand += 86400.0
    return cand


def is_random_sync(hhmm: str) -> bool:
    """``00:00`` heisst: alle 2 Stunden zu einer zufaelligen Minute."""
    return parse_hhmm(hhmm) == (0, 0)


def next_random_ts(now: float, rng: random.Random) -> float:
    """Zufaellige Minute im naechsten 2-Stunden-Fenster (0-2, 2-4, ... Uhr),
    fruehestens nach ``RANDOM_MIN_GAP`` (sonst laegen 11:59 und 12:01 direkt
    hintereinander)."""
    lt = time.localtime(now)
    since_midnight = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
    start = now - since_midnight % RANDOM_WINDOW + RANDOM_WINDOW
    return rng.uniform(max(start, now + RANDOM_MIN_GAP), start + RANDOM_WINDOW)


def retry_delay_seconds(failed_attempts: int, rng: Optional[random.Random] = None) -> float:
    """Wartezeit nach ``failed_attempts`` (1..4) vor dem naechsten Versuch.

    Versuch 2: 10 min + 0..5 min
    Versuch 3: 30 min + 0..10 min
    Versuch 4: 60 min + 0..10 min
    Versuch 5: 90 min + 0..10 min
    """
    r = rng or random
    if failed_attempts <= 1:
        return 10 * 60 + r.uniform(0, 5 * 60)
    step = failed_attempts - 2  # 0 -> 30m, 1 -> 60m, 2 -> 90m
    return (30 + 30 * step) * 60 + r.uniform(0, 10 * 60)


@dataclass
class SyncStatus:
    """Anzeigestatus fuer das virtuelle ``Mailbox``-Fenster."""
    state: str = "idle"          # idle|ok|incomplete|running|disabled
    detail: str = ""
    last_sync_at: float = 0.0
    next_attempt_at: float = 0.0
    attempt: int = 0
    max_attempts: int = MAX_RETRIES
    paused_until_window: bool = False

    def summary_line(self, scheduled_time: str = "", target: str = "") -> str:
        if not target:
            return "Sync: off (no target configured)"
        last = time.strftime("%H:%M", time.localtime(self.last_sync_at)) if self.last_sync_at else "-"
        if self.state == "running":
            return f"Last sync: {last} | status: running ({target}) ..."
        nxt = self._next_label(scheduled_time)
        if self.state == "ok":
            return f"Last sync: {last} | status: OK{nxt}"
        if self.state == "incomplete":
            reason = f" ({self.detail})" if self.detail else ""
            return f"Last sync: {last} | status: incomplete{reason}{nxt}"
        return f"Last sync: {last} | status: ready ({target}){nxt}"

    def _next_label(self, scheduled_time: str) -> str:
        if self.paused_until_window:
            if scheduled_time:
                return f" - paused until {scheduled_time}"
            return " - paused (5/5 failed)"
        if is_random_sync(scheduled_time) and not self.next_attempt_at:
            return " - next sync: every 2 h"
        if self.next_attempt_at > 0:
            stamp = time.strftime("%H:%M", time.localtime(self.next_attempt_at))
            if self.attempt > 0:
                return f" - next sync: {stamp} ({self.attempt + 1}/{self.max_attempts})"
            return f" - next sync: {stamp}"
        if scheduled_time:
            return f" - next sync: {scheduled_time}"
        return ""


class SyncScheduler:
    """Zeitfenster- und 5-Stufen-Retry-Planer (ohne eigene Threads)."""

    def __init__(self, store: BoxStore, rng: Optional[random.Random] = None) -> None:
        self.store = store
        self.rng = rng or random.Random()
        self.status = SyncStatus()
        self._dirty_while_running = False
        self._load_persisted()

    def _load_persisted(self) -> None:
        last_at = float(self.store.get_sync_state("last_sync_at", "0") or "0")
        last_ok = self.store.get_sync_state("last_sync_ok", "")
        detail = self.store.get_sync_state("last_sync_detail", "")
        pending = self.store.get_sync_state("sync_pending", "0") == "1"
        self.status.last_sync_at = last_at
        if last_ok == "1" and not pending:
            self.status.state = "ok"
            self.status.detail = detail
        elif pending or last_ok == "0":
            self.status.state = "incomplete"
            self.status.detail = detail or "pending"

    def _first_ts(self, scheduled_time: str, now: float) -> float:
        """Erster Lauf nach Programmstart oder geaenderter Uhrzeit."""
        if is_random_sync(scheduled_time):
            return now + self.rng.uniform(0, RANDOM_WINDOW)
        return next_schedule_ts(scheduled_time, now)

    def _following_ts(self, scheduled_time: str, now: float) -> float:
        """Naechster regulaerer Lauf nach einem beendeten (0 = keiner)."""
        if is_random_sync(scheduled_time):
            return next_random_ts(now, self.rng)
        return next_schedule_ts(scheduled_time, now + 61.0)

    def on_startup(self, target: str, scheduled_time: str,
                   now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        if not target:
            self.status.state = "disabled"
            self.status.next_attempt_at = 0.0
            return
        pending = self.store.get_sync_state("sync_pending", "0") == "1"
        if pending:
            # Programmneustart bei offenem/unvollstaendigem Stand: 0..5 min Random
            self.status.state = "incomplete"
            self.status.attempt = 0
            self.status.paused_until_window = False
            self.status.next_attempt_at = now + self.rng.uniform(0, 5 * 60)
        elif parse_hhmm(scheduled_time):
            self.status.next_attempt_at = self._first_ts(scheduled_time, now)

    def on_schedule_changed(self, target: str, scheduled_time: str,
                            now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        if not target:
            self.status.state = "disabled"
            self.status.next_attempt_at = 0.0
            return
        if parse_hhmm(scheduled_time):
            self.status.paused_until_window = False
            if is_random_sync(scheduled_time):
                self.status.attempt = 0
            self.status.next_attempt_at = self._first_ts(scheduled_time, now)
        elif self.status.attempt == 0:
            self.status.next_attempt_at = 0.0

    def trigger_now(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self.status.attempt = 0
        self.status.paused_until_window = False
        self.status.next_attempt_at = now
        self.store.set_sync_state("sync_pending", "1")

    def mark_local_dirty(self) -> None:
        self.store.set_sync_state("sync_pending", "1")
        if self.status.state == "running":
            # Der laufende Abgleich hat seinen Bestand schon gemeldet.
            self._dirty_while_running = True
        elif self.status.state == "ok":
            self.status.state = "incomplete"
            self.status.detail = "local changes"

    def should_run(self, target: str, scheduled_time: str,
                   now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        if not target or self.status.state == "running":
            return False
        if self.status.paused_until_window:
            if parse_hhmm(scheduled_time) and self.status.next_attempt_at and now >= self.status.next_attempt_at:
                self.status.paused_until_window = False
                self.status.attempt = 0
                return True
            return False
        if self.status.next_attempt_at and now >= self.status.next_attempt_at:
            return True
        if parse_hhmm(scheduled_time) and not self.status.next_attempt_at:
            self.status.next_attempt_at = self._first_ts(scheduled_time, now)
        return False

    def mark_started(self, now: Optional[float] = None) -> None:
        self._dirty_while_running = False
        self.status.state = "running"
        self.status.detail = ""

    def mark_success(self, detail: str = "", scheduled_time: str = "",
                     now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self.status.state = "ok"
        self.status.detail = detail
        self.status.last_sync_at = now
        self.status.attempt = 0
        self.status.paused_until_window = False
        self.status.next_attempt_at = self._following_ts(scheduled_time, now)
        self.store.set_sync_state("last_sync_at", str(now))
        self.store.set_sync_state("last_sync_ok", "1")
        self.store.set_sync_state("last_sync_detail", detail)
        self.store.set_sync_state("sync_pending", "0")
        if self._dirty_while_running:
            self._dirty_while_running = False
            self.mark_local_dirty()

    def postpone(self, reason: str, now: Optional[float] = None) -> None:
        """Funk gerade belegt: kein Fehlversuch, in Kuerze erneut."""
        now = time.time() if now is None else now
        self.status.state = "incomplete"
        self.status.detail = reason
        self.status.paused_until_window = False
        self.status.next_attempt_at = now + BUSY_DELAY
        self.store.set_sync_state("sync_pending", "1")

    def mark_failed(self, reason: str, scheduled_time: str = "",
                    now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self.status.attempt += 1
        self.status.state = "incomplete"
        self.status.detail = reason
        self.store.set_sync_state("last_sync_ok", "0")
        self.store.set_sync_state("last_sync_detail", reason)
        self.store.set_sync_state("sync_pending", "1")
        if is_random_sync(scheduled_time):
            # Der naechste Lauf ist die Wiederholung: keine Stufen, keine Pause
            self.status.attempt = 0
            self.status.paused_until_window = False
            self.status.next_attempt_at = self._following_ts(scheduled_time, now)
        elif self.status.attempt >= MAX_RETRIES:
            self.status.paused_until_window = True
            self.status.next_attempt_at = self._following_ts(scheduled_time, now)
        else:
            self.status.paused_until_window = False
            self.status.next_attempt_at = now + retry_delay_seconds(self.status.attempt, self.rng)


def pack_json(obj: dict | list) -> bytes:
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return zlib.compress(raw, 9)


def unpack_json(data: bytes) -> dict:
    """Entpacken mit Groessengrenze; ``ValueError`` bei unbrauchbaren Daten."""
    unzip = zlib.decompressobj()
    try:
        raw = unzip.decompress(data, MAX_UNPACKED)
    except zlib.error as exc:
        raise ValueError(str(exc)) from None
    if unzip.unconsumed_tail or not unzip.eof:
        raise ValueError("sync data too large or damaged")
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("sync data damaged")
    return obj


# -- Buendel-Transfer mit Byte-Offset-Resume -------------------------------

class _BundleReceiver:
    """Empfaengt einen komprimierten Sync-Block mit ``BBSYNC RESUME``-Unterstuetzung."""

    def __init__(self, tmp_dir: Path, key: str, total: int, sha256: str,
                 peer: str = "") -> None:
        self.tmp_dir = tmp_dir
        self.key = key
        self.total = total
        self.sha256 = sha256.lower()
        # Verteidigung in der Tiefe: der Dateiname haengt an sha256 (und an
        # peer).  Ein ungeprueftes sha256 koennte unter Windows als Pfad
        # ("..\\") ausgelegt werden; ein total <= 0 machte jeden Resume kaputt.
        if not _SHA_RE.match(self.sha256):
            raise ValueError("invalid sha256")
        if total <= 0:
            raise ValueError("invalid total")
        # Je Gegenstelle eine eigene Datei: zwei Stationen koennen dasselbe
        # Buendel gleichzeitig senden.
        tag = re.sub(r"[^A-Za-z0-9]", "", peer)
        self.part_path = tmp_dir / f"sync-{tag}-{self.sha256[:24]}.part"
        self.received = 0
        if self.part_path.is_file():
            size = self.part_path.stat().st_size
            if 0 <= size <= self.total:
                self.received = size
            else:
                self.part_path.unlink(missing_ok=True)
        self._fp = self.part_path.open("ab" if self.received else "wb")

    def write_chunk(self, offset: int, data: bytes) -> tuple[bool, str]:
        if offset != self.received:
            return False, f"offset {offset} != {self.received}"
        if self.received + len(data) > self.total:
            return False, "bundle overflow"
        self._fp.write(data)
        self._fp.flush()
        self.received += len(data)
        return True, ""

    def finish(self) -> tuple[bool, bytes | str]:
        self._fp.close()
        if self.received != self.total:
            return False, f"incomplete ({self.received}/{self.total})"
        raw = self.part_path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest().lower()
        if digest != self.sha256:
            self.part_path.unlink(missing_ok=True)
            return False, "sha256 mismatch"
        self.part_path.unlink(missing_ok=True)
        return True, raw

    def close(self) -> None:
        try:
            self._fp.close()
        except Exception:
            pass


def _send_bundle(send_bytes: Callable[[bytes], bool], key: str, payload: bytes,
                 resume_queue: "queue.Queue", ack_queue: "queue.Queue",
                 alive: Callable[[], bool], fbin: bool = False,
                 chunk_size: int = 200, pending: Callable[[], int] = lambda: 0,
                 timeout: float = IDLE_TIMEOUT) -> tuple[bool, str]:
    sha = hashlib.sha256(payload).hexdigest()
    total = len(payload)
    if not send_bytes(f"GNOS/1 BBSYNC BUNDLE {key} {total} {sha}\n".encode()):
        return False, "send failed"
    deadline = time.time() + timeout
    offset = -1
    while time.time() < deadline:
        if not alive():
            return False, "disconnected"
        try:
            rkey, roffset = resume_queue.get(timeout=0.1)
            if rkey == key:
                offset = max(0, min(total, int(roffset)))
                break
        except queue.Empty:
            if pending():
                deadline = time.time() + timeout
        try:
            akey, aok, msg = ack_queue.get_nowait()
            if akey == key and not aok:
                return False, msg or "rejected"
        except queue.Empty:
            pass
    if offset < 0:
        return False, "resume timeout"
    base_step = max(64, min(512, chunk_size))
    pos = offset
    while pos < total:
        while alive() and pending() > 6:
            time.sleep(0.05)
        if not alive():
            return False, "disconnected"
        if fbin:
            # Kopf + Block muessen in einen AX.25-Frame passen (FX.25-Grenze,
            # Info-Feld hoechstens MAX_FRAME_INFO Byte).
            probe_head = f"GNOS/1 BBSYNC BIN {key} {pos} {base_step}\n"
            step = min(base_step, max(64, MAX_FRAME_INFO - len(probe_head)))
            chunk = payload[pos : pos + step]
            head = f"GNOS/1 BBSYNC BIN {key} {pos} {len(chunk)}\n".encode()
            ok = send_bytes(head + chunk)
        else:
            chunk = payload[pos : pos + base_step]
            ok = send_bytes(f"GNOS/1 BBSYNC CHUNK {key} {pos} {_b64e(chunk)}\n".encode())
        if not ok:
            return False, "send failed"
        pos += len(chunk)
    if not send_bytes(f"GNOS/1 BBSYNC BEND {key}\n".encode()):
        return False, "send failed"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not alive():
            return False, "disconnected"
        try:
            akey, aok, msg = ack_queue.get(timeout=0.1)
            if akey == key:
                return (True, msg) if aok else (False, msg or "ack error")
        except queue.Empty:
            if pending():
                # Die letzten Rahmen sind noch unterwegs (schlechte Strecke):
                # die Frist beginnt erst, wenn alles bestaetigt ist.
                deadline = time.time() + timeout
    return False, "ack timeout"


class _SyncPeerBase:
    """Gemeinsame Bundle-Empfangs- und Steuerlogik fuer Server und Client."""

    def __init__(self, store: BoxStore, peer_call: str, link,
                 max_attach_bytes: int = DEFAULT_MAX_ATTACH_BYTES,
                 fbin: bool = False,
                 log: Callable[[str], None] = lambda _s: None) -> None:
        self.store = store
        self.peer_call = base_call(peer_call)
        self.link = link
        self.max_attach_bytes = max_attach_bytes
        self.fbin = fbin
        self._log = log
        self._rx: Optional[_BundleReceiver] = None
        self._resume_q: "queue.Queue" = queue.Queue()
        self._ack_q: "queue.Queue" = queue.Queue()
        self._events: "queue.Queue" = queue.Queue()
        self.dead = False
        self.last_rx = time.time()
        self._sync_retry_set = False

    def _enable_sync_retry(self) -> None:
        if not self._sync_retry_set:
            self._sync_retry_set = True
            from ..link import SYNC_LINK_RETRY
            fn = getattr(self.link, "set_sync_retry", None)
            if callable(fn):
                fn(SYNC_LINK_RETRY)

    def _alive(self) -> bool:
        return not self.dead and self.link.connected()

    def _send(self, line: str) -> bool:
        return bool(self.link.send((line + "\n").encode("utf-8", "replace")))

    def _send_raw(self, data: bytes) -> bool:
        return bool(self.link.send(data))

    min_idle = 0.0      # Kurzwelle: Mindestgeduld in s (sehr hoch gesetzt)

    def _next_event(self, idle: float = IDLE_TIMEOUT):
        """Naechstes Ereignis; ``None`` bei Verbindungsende oder wenn die
        Gegenstelle ``idle`` s lang nichts mehr gesendet hat."""
        idle = max(idle, self.min_idle)
        self.last_rx = time.time()
        while self._alive():
            try:
                return self._events.get(timeout=0.2)
            except queue.Empty:
                pass
            if self.link.pending():
                self.last_rx = time.time()     # eigene Aussendung laeuft noch
            elif time.time() - self.last_rx > idle:
                return None
        return None

    def handle_line(self, arg: str) -> None:
        self._enable_sync_retry()
        self.last_rx = time.time()
        verb, _, rest = arg.strip().partition(" ")
        verb = verb.upper()
        if verb == "RESUME":
            parts = rest.split()
            if len(parts) >= 2:
                try:
                    self._resume_q.put((parts[0], int(parts[1])))
                except ValueError:
                    pass
        elif verb == "ACK":
            parts = rest.split(None, 2)
            if len(parts) >= 2:
                ok = parts[1].upper() == "OK"
                msg = parts[2] if len(parts) > 2 else ""
                self._ack_q.put((parts[0], ok, msg))
        elif verb == "BUNDLE":
            parts = rest.split()
            if len(parts) >= 3:
                key = parts[0]
                try:
                    total = int(parts[1])
                except ValueError:
                    return
                sha = parts[2].lower()
                if not 0 < total <= MAX_BUNDLE or not _SHA_RE.match(sha):
                    self._send(f"GNOS/1 BBSYNC ACK {key} ERR bundle refused")
                    return
                if self._rx is not None:
                    self._rx.close()
                try:
                    self._rx = _BundleReceiver(self.store.incoming, key, total, sha,
                                               self.peer_call)
                except ValueError:
                    self._send(f"GNOS/1 BBSYNC ACK {key} ERR bundle refused")
                    return
                self._send(f"GNOS/1 BBSYNC RESUME {key} {self._rx.received}")
        elif verb == "CHUNK":
            parts = rest.split()
            if len(parts) >= 3 and self._rx is not None:
                key, off_s, data_b64 = parts[0], parts[1], parts[2]
                if key == self._rx.key:
                    try:
                        self.handle_bin(key, int(off_s), _b64d(data_b64))
                    except Exception:
                        pass
        elif verb == "BEND":
            key = rest.strip()
            if self._rx is not None and key == self._rx.key:
                rx, self._rx = self._rx, None
                ok, res = rx.finish()
                if not ok:
                    self._send(f"GNOS/1 BBSYNC ACK {key} ERR {res}")
                else:
                    self._on_bundle(key, res)  # type: ignore[arg-type]
        else:
            self._events.put((verb, rest))

    def handle_bin(self, key: str, offset: int, data: bytes) -> None:
        self.last_rx = time.time()
        rx = self._rx
        if rx is None or key != rx.key:
            return
        ok, err = rx.write_chunk(offset, data)
        if not ok:
            self._send(f"GNOS/1 BBSYNC ACK {key} ERR {err}")
            rx.close()
            if self._rx is rx:
                self._rx = None

    def _on_bundle(self, key: str, raw: bytes) -> None:
        self._events.put(("BUNDLE_DONE", (key, raw)))

    def close(self) -> None:
        self.dead = True
        if self._rx is not None:
            self._rx.close()
            self._rx = None


def _server_sync_digest(store: BoxStore, req_rubrics: list[str]) -> str:
    """Kompakter Pruef-Hash des Server-Zustands fuer ``BBSYNC CHECK/NOOP``."""
    srv_rubrics = sorted((b.name, int(b.count)) for b in store.bulletins())
    manifest = store.manifest_for(req_rubrics) if req_rubrics else {}
    state_items = []
    for req in sorted({str(r).strip().lower() for r in req_rubrics if str(r).strip()}):
        srv_key = next((k for k in manifest if k.lower() == req), None)
        if srv_key is None or not manifest[srv_key].get("exists"):
            state_items.append((req, False, [], []))
        else:
            entry = manifest[srv_key]
            mids = sorted(str(m) for m in entry.get("msgids", []))
            tombs = sorted(
                (str(t.get("msgid", "")), round(float(t.get("deleted_at") or 0.0), 3))
                for t in entry.get("tombstones", [])
            )
            state_items.append((srv_key.lower(), True, mids, tombs))
    raw = json.dumps({"r": srv_rubrics, "s": state_items}, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _manifest_token(manifest: dict) -> str:
    normalized = {}
    for name in sorted(manifest, key=lambda value: str(value).lower()):
        entry = manifest[name] if isinstance(manifest[name], dict) else {}
        normalized[str(name)] = {
            "exists": bool(entry.get("exists", False)),
            "synced": bool(entry.get("synced", False)),
            "msgids": sorted(str(mid) for mid in entry.get("msgids", [])),
            "tombstones": sorted(entry.get("tombstones", []),
                                  key=lambda item: str(item.get("msgid", ""))),
        }
        if "since" in entry:
            normalized[str(name)]["since"] = float(entry["since"] or 0.0)
    raw = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _manifest_delta(before: dict, after: dict) -> dict:
    """Kompakter Patch zweier BBS-Sync-Manifeste."""
    changes = {}
    for name in sorted(set(before) | set(after), key=str.lower):
        old = before.get(name, {})
        new = after.get(name, {})
        old_ids, new_ids = set(old.get("msgids", [])), set(new.get("msgids", []))
        old_tombs = {str(t.get("msgid", "")): t for t in old.get("tombstones", [])
                     if isinstance(t, dict) and t.get("msgid")}
        new_tombs = {str(t.get("msgid", "")): t for t in new.get("tombstones", [])
                     if isinstance(t, dict) and t.get("msgid")}
        tomb_add = [new_tombs[mid] for mid in sorted(new_tombs)
                    if old_tombs.get(mid) != new_tombs[mid]]
        tomb_remove = sorted(set(old_tombs) - set(new_tombs))
        entry = {
            "exists": bool(new.get("exists", False)),
            "synced": bool(new.get("synced", False)),
            "add": sorted(new_ids - old_ids),
            "remove": sorted(old_ids - new_ids),
            "tomb_add": tomb_add,
            "tomb_remove": tomb_remove,
        }
        if "since" in new:
            entry["since"] = float(new["since"] or 0.0)
        changes[name] = entry
    return changes


def _apply_manifest_delta(before: dict, delta: dict) -> dict:
    """Wendet einen validierten Delta-Patch auf eine gespeicherte Baseline an."""
    if not isinstance(delta, dict) or len(delta) > 256:
        raise ValueError("invalid manifest delta")
    out = json.loads(json.dumps(before))
    for name, patch in delta.items():
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or not isinstance(patch, dict):
            raise ValueError("invalid manifest delta entry")
        for field in ("add", "remove", "tomb_add", "tomb_remove"):
            if not isinstance(patch.get(field, []), list):
                raise ValueError("invalid manifest delta list")
        add_ids = patch.get("add", [])
        remove_ids = patch.get("remove", [])
        tomb_remove = patch.get("tomb_remove", [])
        if (len(add_ids) > 200000 or len(remove_ids) > 200000
                or len(patch.get("tomb_add", [])) > 200000
                or len(tomb_remove) > 200000
                or set(map(str, add_ids)) & set(map(str, remove_ids))):
            raise ValueError("invalid manifest delta size or overlap")
        if any(not isinstance(mid, str) or not MSGID_RE.fullmatch(mid)
               for mid in add_ids + remove_ids + tomb_remove):
            raise ValueError("invalid manifest delta message id")
        entry = out.setdefault(name, {"exists": False, "synced": False,
                                      "msgids": [], "tombstones": []})
        ids = set(str(x) for x in entry.get("msgids", []))
        ids.difference_update(remove_ids)
        ids.update(add_ids)
        tombs = {str(t.get("msgid", "")): t for t in entry.get("tombstones", [])
                 if isinstance(t, dict) and t.get("msgid")}
        for mid in patch.get("tomb_remove", []):
            tombs.pop(str(mid), None)
        for tomb in patch.get("tomb_add", []):
            if (not isinstance(tomb, dict) or not isinstance(tomb.get("msgid"), str)
                    or not MSGID_RE.fullmatch(tomb["msgid"])):
                raise ValueError("invalid manifest tombstone")
            tombs[str(tomb["msgid"])] = tomb
        entry.update({"exists": bool(patch.get("exists", False)),
                      "synced": bool(patch.get("synced", False)),
                      "msgids": sorted(ids),
                      "tombstones": [tombs[k] for k in sorted(tombs)]})
        entry.pop("since", None)
        if "since" in patch:
            since = float(patch["since"] or 0.0)
            if not math.isfinite(since) or since < 0:
                raise ValueError("invalid manifest since")
            entry["since"] = since
        if ids.intersection(tombs):
            raise ValueError("message id cannot be active and deleted")
    return out


def _client_manifest_key(peer: str, rubrics: list[str]) -> str:
    ident = json.dumps([peer.upper(), sorted({str(r).strip().lower() for r in rubrics
                                               if str(r).strip()})],
                       separators=(",", ":"))
    return "bbsdelta:" + hashlib.sha256(ident.encode("utf-8")).hexdigest()


class SyncServerSession(_SyncPeerBase):
    """Serverseitiger Ablauf fuer einen Sync-Client auf ``-10``."""

    def __init__(self, store: BoxStore, peer_call: str, link,
                 max_attach_bytes: int = DEFAULT_MAX_ATTACH_BYTES,
                 fbin: bool = False,
                 bbsdelta: bool = False,
                 log: Callable[[str], None] = lambda _s: None,
                 own_call: str = "") -> None:
        super().__init__(store, peer_call, link, max_attach_bytes, fbin, log)
        self.bbsdelta = bool(bbsdelta)
        self.own_call = base_call(own_call)
        self._thread = threading.Thread(
            target=self._run, name="bbsync-server", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        try:
            self._serve()
        except Exception as exc:
            self._log(f"bbsync server error ({self.peer_call}): {exc}")
        finally:
            if not self.dead:
                self.link.disconnect()

    def _serve(self) -> None:
        # 1. Manifest-Bundle vom Client abwarten (grosse Bestaende brauchen auf
        # langsamen Strecken Minuten: es zaehlt nur die Funkstille)
        manifest_obj = None
        delta_key = _client_manifest_key(self.peer_call, [])
        while manifest_obj is None:
            event = self._next_event()
            if event is None:
                return
            verb, payload = event
            if verb == "CHECK":
                parts = str(payload or "").split(None, 1)
                cli_digest = parts[0] if parts else ""
                chk_rubrics: list[str] = []
                if len(parts) > 1 and parts[1].strip():
                    try:
                        obj = unpack_json(_b64d(parts[1].strip()))
                        chk_rubrics = obj.get("rubrics", [])
                    except Exception:
                        obj = {}
                        chk_rubrics = []
                else:
                    obj = {}
                delta_ready = False
                if (self.bbsdelta and isinstance(obj, dict)
                        and obj.get("base_token")
                        and isinstance(obj.get("rubrics"), list)):
                    rubrics = [str(r).strip() for r in obj["rubrics"] if str(r).strip()]
                    state_key = _client_manifest_key(self.peer_call, rubrics)
                    try:
                        baseline = json.loads(self.store.get_sync_state(state_key, "{}"))
                    except Exception:
                        baseline = {}
                    if (obj.get("base_token") and baseline.get("token") == obj.get("base_token")
                            and isinstance(baseline.get("manifest"), dict)):
                        delta_key = state_key
                        delta_ready = True
                if (cli_digest and isinstance(chk_rubrics, list)
                        and cli_digest == _server_sync_digest(self.store, chk_rubrics)
                        and (not obj.get("base_token") or delta_ready)):
                    self._send("GNOS/1 BBSYNC NOOP")
                    return
                if delta_ready:
                    self._send("GNOS/1 BBSYNC DELTA")
                    continue
                self._send("GNOS/1 BBSYNC CHANGED")
            elif verb == "BUNDLE_DONE" and payload[0] in ("manifest", "delta"):
                try:
                    received = unpack_json(payload[1])
                    if payload[0] == "delta":
                        rubrics = [str(r).strip() for r in received.get("rubrics", [])
                                   if str(r).strip()]
                        if (not rubrics or len(rubrics) > 256
                                or any(not NAME_RE.fullmatch(r) for r in rubrics)
                                or len({r.lower() for r in rubrics}) != len(rubrics)):
                            raise ValueError("invalid manifest rubrics")
                        delta = received.get("delta", {})
                        if (not isinstance(delta, dict)
                                or any(str(r).lower() not in {x.lower() for x in rubrics}
                                       for r in delta)):
                            raise ValueError("delta rubric not requested")
                        delta_key = _client_manifest_key(self.peer_call, rubrics)
                        baseline = json.loads(self.store.get_sync_state(delta_key, "{}"))
                        if baseline.get("token") != received.get("base_token"):
                            raise ValueError("baseline mismatch")
                        manifest = _apply_manifest_delta(baseline.get("manifest", {}),
                                                         received.get("delta", {}))
                        manifest_obj = dict(received)
                        manifest_obj["manifest"] = manifest
                    else:
                        manifest_obj = received
                        rubrics = [str(r).strip() for r in manifest_obj.get("rubrics", [])
                                   if str(r).strip()]
                        delta_key = _client_manifest_key(self.peer_call, rubrics)
                    snapshot = manifest_obj.get("manifest", {})
                    if not isinstance(snapshot, dict):
                        raise ValueError("invalid manifest")
                    token = _manifest_token(snapshot)
                    if received.get("token") and received.get("token") != token:
                        raise ValueError("manifest token mismatch")
                    self.store.set_sync_state(delta_key, json.dumps(
                        {"token": token, "manifest": snapshot},
                        separators=(",", ":")))
                    self._send(f"GNOS/1 BBSYNC ACK {payload[0]} OK {token}")
                except Exception as exc:
                    self._log(f"bbsync invalid {payload[0]} manifest ({self.peer_call}): {exc}")
                    self._send(f"GNOS/1 BBSYNC ACK {payload[0]} ERR invalid manifest")
                    manifest_obj = None

        req_rubrics = [str(r).strip() for r in manifest_obj.get("rubrics", []) if str(r).strip()]
        client_manifest = manifest_obj.get("manifest", {})
        attach_limit = _effective_attach_limit(
            self.max_attach_bytes, manifest_obj.get("max_attach")
        )
        max_age_days = max(0, int(manifest_obj.get("max_age_days", 0) or 0))
        raw_limits = manifest_obj.get("rubric_limits")
        req_limits: dict[str, int] = {}
        if isinstance(raw_limits, dict):
            for k, v in raw_limits.items():
                name = str(k or "").strip()
                if not name or isinstance(v, bool):
                    continue
                try:
                    lim_val = int(v)
                except (TypeError, ValueError):
                    continue
                if 1 <= lim_val <= 10000:
                    req_limits[name.lower()] = lim_val
        now_ts = time.time()

        server_manifest = self.store.manifest_for(req_rubrics)
        # Nur Rubriken, die auf dem Server bereits existieren
        active_rubrics: list[str] = []
        skipped_rubrics: list[str] = []
        client_delete: list[dict] = []
        need_from_server: list[str] = []
        need_from_client: list[str] = []
        rubric_floors: dict[str, float] = {}

        for req in req_rubrics:
            # Case-insensitiven Namen aus server_manifest finden
            srv_key = next((k for k in server_manifest if k.lower() == req.lower()), None)
            if srv_key is None or not server_manifest[srv_key]["exists"]:
                skipped_rubrics.append(req)
                continue
            active_rubrics.append(srv_key)
            srv = server_manifest[srv_key]
            cli_key = next((k for k in client_manifest if k.lower() == req.lower()), None)
            cli = client_manifest.get(cli_key, {}) if cli_key else {}
            cli_synced = bool(cli.get("synced", False)) and bool(cli.get("exists", False))
            cli_msgids = set(cli.get("msgids", []))

            # Loeschungen vom Client nur uebernehmen, wenn kein Erst-Sync und eigener Ersteller
            if cli_synced:
                for t in cli.get("tombstones", []):
                    self.store.apply_sync_deletion(
                        t.get("msgid", ""), srv_key, self.peer_call,
                        False, float(t.get("deleted_at", time.time())),
                        enforce_owner=True,
                    )

            # Nach eventuellen Loeschungen Server-Stand neu lesen.  Altersgrenze:
            # beim Erstsync ab jetzt, danach der vom Client gemerkte Zeitpunkt
            # ("since"); 0.37.8 meldet keinen, dort gilt weiter das Alter.
            min_created = now_ts - max_age_days * 86400 if max_age_days > 0 else 0.0
            if cli_synced and "since" in cli:
                since_val = max(0.0, float(cli["since"] or 0.0))
                if since_val > 0.0:
                    min_created = since_val
            srv = self.store.manifest_for([srv_key]).get(srv_key, srv)
            srv_msgids = set(srv.get("msgids", []))
            srv_tombs = {t["msgid"]: t for t in srv.get("tombstones", [])}

            for mid in cli_msgids:
                if mid in srv_tombs:
                    client_delete.append({"rubric": srv_key, **srv_tombs[mid]})
                elif mid not in srv_msgids:
                    need_from_client.append(mid)

            lim = req_limits.get(srv_key.lower(), req_limits.get(req.lower(), 0))
            wanted_ids, cut_floor = self.store.select_sync_messages(
                srv_key, min_created=min_created, limit=lim
            )
            if cut_floor > 0.0:
                rubric_floors[srv_key] = cut_floor
            for mid in wanted_ids:
                if mid not in cli_msgids:
                    need_from_server.append(mid)

        batches = [
            need_from_server[i : i + BATCH_SIZE]
            for i in range(0, len(need_from_server), BATCH_SIZE)
        ]
        server_rubrics = [
            {"name": b.name, "count": int(b.count)}
            for b in self.store.bulletins()
        ]
        plan = {
            "active_rubrics": active_rubrics,
            "skipped_rubrics": skipped_rubrics,
            "client_delete": client_delete,
            "server_batches": len(batches),
            "need_from_client": need_from_client,
            "server_rubrics": server_rubrics,
            "srv_digest": _server_sync_digest(self.store, req_rubrics),
            "max_attach": attach_limit,
        }
        if rubric_floors:
            plan["rubric_floors"] = rubric_floors
        if not self._send_plan(plan, bool(manifest_obj.get("plan_bundle"))):
            return

        # 2. Server -> Client Batches senden
        sent_count = 0
        for idx, batch in enumerate(batches):
            items = self.store.export_messages(batch, max_attach_bytes=attach_limit)
            ok, err = _send_bundle(
                self._send_raw, f"s{idx}", pack_json({"items": items}),
                self._resume_q, self._ack_q, self._alive, fbin=self.fbin,
                pending=self.link.pending,
            timeout=max(IDLE_TIMEOUT, self.min_idle))
            if not ok:
                self._log(f"bbsync server send abort ({self.peer_call}): {err}")
                return
            sent_count += len(items)

        # 3. Client -> Server Batches + DONE empfangen
        rx_count = 0
        while True:
            event = self._next_event()
            if event is None:
                if self._alive():
                    self._log(f"bbsync: {self.peer_call} silent - disconnecting")
                return
            verb, payload = event
            if verb == "BUNDLE_DONE":
                key, raw = payload
                data = unpack_json(raw)
                for rec in data.get("items", []):
                    if not isinstance(rec, dict):
                        continue
                    # Nur in bereits existierende, abonnierte Server-Rubriken einordnen
                    rec_rubric = str(rec.get("rubric") or "").strip()
                    if not any(r.lower() == rec_rubric.lower() for r in active_rubrics):
                        continue
                    # Fremde Urheber bleiben erhalten (Nutzer der Client-Box);
                    # der Sysop dieser Box laesst sich so nicht vortaeuschen.
                    creator = base_call(str(rec.get("creator") or ""))
                    if creator != self.peer_call:
                        if creator in ("SYSOP", self.own_call):
                            self._log(f"bbsync: message by {creator} from "
                                      f"{self.peer_call} refused")
                            continue
                        self._log(f"bbsync: message by {creator} from {self.peer_call}")
                    res = self.store.apply_sync_message(rec, max_attach_bytes=attach_limit)
                    if res == "inserted":
                        rx_count += 1
                self._send(f"GNOS/1 BBSYNC ACK {key} OK")
            elif verb == "DONE":
                self._send(f"GNOS/1 BBSYNC FIN {sent_count} {rx_count}")
                self._log(
                    f"bbsync: {self.peer_call} done (tx={sent_count}, rx={rx_count}, "
                    f"rubrics={','.join(active_rubrics) or '-'})"
                )
                return


    def _send_plan(self, plan: dict, as_bundle: bool) -> bool:
        packed = pack_json(plan)
        if len(packed) * 4 // 3 > MAX_PLAN_LINE:
            if as_bundle:
                ok, err = _send_bundle(
                    self._send_raw, "plan", packed, self._resume_q, self._ack_q,
                    self._alive, fbin=self.fbin, pending=self.link.pending,timeout=max(IDLE_TIMEOUT, self.min_idle))
                if not ok:
                    self._log(f"bbsync plan abort ({self.peer_call}): {err}")
                return ok
            # Aeltere Clients kennen das Buendel nicht: kuerzen, der Rest folgt
            # beim naechsten Abgleich.
            while len(packed) * 4 // 3 > MAX_PLAN_LINE and (
                    plan["need_from_client"] or plan["client_delete"]):
                for key in ("need_from_client", "client_delete"):
                    plan[key] = plan[key][: len(plan[key]) * 3 // 4]
                packed = pack_json(plan)
        return self._send("GNOS/1 BBSYNC PLAN " + _b64e(packed))


class SyncClientSession(_SyncPeerBase):
    """Clientseitiger Ablauf fuer den Sync mit einem Server (z. B. ``DL4QB-10``)."""

    def __init__(self, store: BoxStore, server_call: str, rubrics: list[str], link,
                 max_attach_bytes: int = DEFAULT_MAX_ATTACH_BYTES,
                 max_age_days: int = DEFAULT_MAX_AGE_DAYS,
                 fbin: bool = False,
                 log: Callable[[str], None] = lambda _s: None,
                 server_rubrics_path: Optional[Path] = None,
                 bbscheck: bool = False,
                 bbsdelta: bool = False,
                 initial_limit: int = INITIAL_SYNC_LIMIT,
                 stale_days: int = STALE_SYNC_DAYS) -> None:
        super().__init__(store, server_call, link, max_attach_bytes, fbin, log)
        self.rubrics = rubrics
        self.max_age_days = max(0, int(max_age_days))
        self.initial_limit = max(0, int(initial_limit))
        self.stale_days = max(0, int(stale_days))
        self.server_rubrics_path = Path(server_rubrics_path) if server_rubrics_path else None
        self.server_rubrics: list[dict] = []
        self.bbscheck = bool(bbscheck)
        self.bbsdelta = bool(bbsdelta)
        self._check_path = Path(self.store.dir) / "bbsync_check.json"

    def run(self) -> tuple[bool, str]:
        try:
            return self._run_sync()
        except Exception as exc:
            return False, str(exc)

    def _load_check_state(self) -> Optional[dict]:
        try:
            if self._check_path.is_file():
                data = json.loads(self._check_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else None
        except Exception:
            pass
        return None

    def _save_check_state(self, digest: str = "", snapshot: Optional[dict] = None,
                          token: str = "") -> None:
        if not digest and (snapshot is None or not token):
            return
        try:
            payload = {
                "server": self.peer_call,
                "digest": digest,
                "local_rev": int(getattr(self.store, "local_revision", 0)),
                "rubrics": sorted({str(r).strip().lower() for r in self.rubrics if str(r).strip()}),
            }
            if snapshot is not None and token:
                payload["snapshot"] = snapshot
                payload["token"] = token
            tmp = self._check_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self._check_path)
        except Exception:
            pass

    def _run_sync(self) -> tuple[bool, str]:
        if not self.rubrics and self.server_rubrics_path is None:
            return True, "no rubrics configured"
        norm_rubrics = sorted({str(r).strip().lower() for r in self.rubrics if str(r).strip()})
        cached = self._load_check_state() if self.bbscheck else None
        manifest = self.store.manifest_for(self.rubrics) if self.rubrics else {}
        now_ts = time.time()
        # Eigene Aufbewahrungsfrist: Abgelaufenes nicht erneut holen
        keep = self.store.keep_days
        max_age = self.max_age_days
        if keep > 0 and (max_age <= 0 or max_age > keep):
            max_age = keep
        rubric_limits: dict[str, int] = {}
        for name, entry in manifest.items():
            is_synced = bool(entry.get("synced")) and bool(entry.get("exists"))
            if entry["synced"]:
                since = self.store.sync_floor(name, max_age)
                if keep > 0:
                    since = max(since, now_ts - keep * 86400.0)
                entry["since"] = since
            synced_at = self.store.rubric_synced_at(name) if is_synced else 0.0
            stale = (
                is_synced
                and self.stale_days > 0
                and (synced_at <= 0.0 or (now_ts - synced_at) > self.stale_days * 86400.0)
            )
            if self.initial_limit > 0 and (not is_synced or stale):
                rubric_limits[name] = self.initial_limit
        manifest_revision = int(getattr(self.store, "local_revision", 0))
        cache_ok = bool(
            cached is not None
            and cached.get("server") == self.peer_call
            and cached.get("rubrics") == norm_rubrics
        )
        try:
            local_unchanged = bool(cache_ok and int(cached.get("local_rev", -1))
                                   == int(getattr(self.store, "local_revision", 0)))
        except (TypeError, ValueError):
            local_unchanged = False
        cache_snapshot = cached.get("snapshot") if cache_ok else None
        cache_token = str(cached.get("token", "")) if cache_ok else ""
        if isinstance(cache_snapshot, dict) and cache_token != _manifest_token(cache_snapshot):
            cache_snapshot, cache_token = None, ""
        manifest_sent = False
        if self.bbsdelta and cache_ok and isinstance(cache_snapshot, dict) and cache_token:
            delta = _manifest_delta(cache_snapshot, manifest)
            check = {
                "rubrics": list(self.rubrics), "base_token": cache_token,
            }
            rub_b64 = _b64e(pack_json(check))
            digest = str(cached.get("digest", "")) if local_unchanged else "-"
            self._send(f"GNOS/1 BBSYNC CHECK {digest or '-'} {rub_b64}")
            while True:
                event = self._next_event(30.0)
                if event is None:
                    break
                verb, _item = event
                if verb == "NOOP":
                    for r in self.rubrics:
                        if self.store.has_rubric_synced(r):
                            self.store.mark_rubric_synced(r, ts=now_ts)
                    return True, "no changes"
                if verb == "DELTA":
                    delta_obj = {
                        "rubrics": self.rubrics,
                        "base_token": cache_token,
                        "token": _manifest_token(manifest),
                        "delta": delta,
                        "max_attach": self.max_attach_bytes,
                        "max_age_days": max_age,
                        "plan_bundle": True,
                    }
                    if rubric_limits:
                        delta_obj["rubric_limits"] = rubric_limits
                    delta_payload = pack_json(delta_obj)
                    ok, ack = _send_bundle(
                        self._send_raw, "delta", delta_payload,
                        self._resume_q, self._ack_q, self._alive, fbin=self.fbin,
                        pending=self.link.pending, timeout=max(IDLE_TIMEOUT, self.min_idle))
                    if not ok:
                        if ack == "invalid manifest" and self._alive():
                            break
                        return False, f"manifest delta: {ack}"
                    if ack != _manifest_token(manifest):
                        return False, "manifest delta acknowledgement mismatch"
                    self._save_check_state(snapshot=manifest, token=ack)
                    manifest_sent = True
                    break
                if verb == "CHANGED":
                    break
        elif (self.bbscheck and not self.bbsdelta and local_unchanged
              and cached.get("digest")):
            rub_b64 = _b64e(pack_json({"rubrics": list(self.rubrics)}))
            self._send(f"GNOS/1 BBSYNC CHECK {cached['digest']} {rub_b64}")
            while True:
                event = self._next_event(30.0)
                if event is None:
                    break
                verb, _item = event
                if verb == "NOOP":
                    for r in self.rubrics:
                        if self.store.has_rubric_synced(r):
                            self.store.mark_rubric_synced(r, ts=now_ts)
                    return True, "no changes"
                if verb == "CHANGED":
                    break
        if not manifest_sent:
            manifest_obj = {
                "rubrics": self.rubrics,
                "manifest": manifest,
                "max_attach": self.max_attach_bytes,
                "max_age_days": max_age,
                "plan_bundle": True,
            }
            if rubric_limits:
                manifest_obj["rubric_limits"] = rubric_limits
            payload = pack_json(manifest_obj)
            ok, err = _send_bundle(
                self._send_raw, "manifest", payload,
                self._resume_q, self._ack_q, self._alive, fbin=self.fbin,
                pending=self.link.pending,
            timeout=max(IDLE_TIMEOUT, self.min_idle))
            if not ok:
                return False, f"manifest: {err}"
            if self.bbsdelta:
                token = _manifest_token(manifest)
                if err != token:
                    return False, "manifest acknowledgement mismatch"
                self._save_check_state(snapshot=manifest, token=token)

        # PLAN abwarten
        plan = None
        while plan is None:
            event = self._next_event()
            if event is None:
                break
            verb, item = event
            if verb == "PLAN":
                plan = unpack_json(_b64d(item.strip()))
            elif verb == "BUNDLE_DONE" and item[0] == "plan":
                plan = unpack_json(item[1])
                self._send("GNOS/1 BBSYNC ACK plan OK")
        if plan is None:
            return False, "no sync plan received"

        # Aeltere Server senden max_attach nicht im Plan: dann gilt das eigene Limit
        attach_limit = _effective_attach_limit(
            self.max_attach_bytes, plan.get("max_attach")
        )

        srv_rubrics = plan.get("server_rubrics")
        if isinstance(srv_rubrics, list):
            parsed = [
                {"name": str(r.get("name", "") or "").strip(), "count": max(0, int(r.get("count", 0) or 0))}
                for r in srv_rubrics
                if isinstance(r, dict) and str(r.get("name", "") or "").strip()
            ]
            parsed.sort(key=lambda r: r["name"].lower())
            self.server_rubrics = parsed
            if self.server_rubrics_path is not None:
                save_server_rubrics(self.server_rubrics_path, parsed, server=self.peer_call)

        # Nur abonnierte Rubriken anfassen, was immer der Server meldet
        wanted = {r.lower() for r in self.rubrics}
        active_rubrics = [r for r in plan.get("active_rubrics", [])
                          if str(r).lower() in wanted]
        active = {r.lower() for r in active_rubrics}
        for r in active_rubrics:
            self.store.ensure_bulletin(r, self.peer_call)

        # Loeschungen vom Server lokal nachziehen
        for d in plan.get("client_delete", []):
            self.store.apply_sync_deletion(
                d.get("msgid", ""), str(d.get("rubric", "")),
                d.get("deleted_by", ""), bool(d.get("by_sysop", False)),
                float(d.get("deleted_at", time.time())),
                enforce_owner=False,
            )

        # Server -> Client Batches empfangen
        expected_batches = int(plan.get("server_batches", 0))
        rx_count = 0
        got_batches = 0
        while got_batches < expected_batches:
            event = self._next_event()
            if event is None:
                return False, f"interrupted ({got_batches}/{expected_batches})"
            verb, item = event
            if verb == "BUNDLE_DONE":
                key, raw = item
                data = unpack_json(raw)
                for rec in data.get("items", []):
                    if (not isinstance(rec, dict)
                            or str(rec.get("rubric") or "").strip().lower() not in active):
                        continue
                    if self.store.apply_sync_message(rec, max_attach_bytes=attach_limit) == "inserted":
                        rx_count += 1
                self._send(f"GNOS/1 BBSYNC ACK {key} OK")
                got_batches += 1

        # Client -> Server Batches senden
        # (die Beispieltexte des Sysops legt jede Installation selbst an)
        need_tx = []
        for mid in plan.get("need_from_client", []):
            msg = self.store.message_by_msgid(str(mid))
            if msg is not None and msg.creator != "SYSOP" and msg.rubric.lower() in active:
                need_tx.append(msg.msgid)
        tx_batches = [need_tx[i : i + BATCH_SIZE] for i in range(0, len(need_tx), BATCH_SIZE)]
        tx_count = 0
        for idx, batch in enumerate(tx_batches):
            items = self.store.export_messages(batch, max_attach_bytes=attach_limit)
            ok, err = _send_bundle(
                self._send_raw, f"c{idx}", pack_json({"items": items}),
                self._resume_q, self._ack_q, self._alive, fbin=self.fbin,
                pending=self.link.pending,
            timeout=max(IDLE_TIMEOUT, self.min_idle))
            if not ok:
                return False, f"upload interrupted ({idx}/{len(tx_batches)}): {err}"
            tx_count += len(items)

        self._send("GNOS/1 BBSYNC DONE")
        finished = False
        while not finished:
            event = self._next_event(60.0)
            if event is None:
                break               # alles uebertragen, nur das FIN fehlt
            finished = event[0] == "FIN"
        if not finished:
            return False, "sync completed without server confirmation"

        raw_floors = plan.get("rubric_floors")
        srv_floors: dict[str, float] = {}
        if isinstance(raw_floors, dict):
            for k, v in raw_floors.items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv) and fv > 0.0:
                    srv_floors[str(k).strip().lower()] = fv
        floor = now_ts - max_age * 86400.0 if max_age else 0.0
        for r in active_rubrics:
            srv_floor = srv_floors.get(r.lower(), 0.0)
            if srv_floor > 0.0:
                self.store.mark_rubric_synced(
                    r, ts=now_ts, floor=max(floor, srv_floor), advance_floor=True
                )
            else:
                self.store.mark_rubric_synced(r, ts=now_ts, floor=floor)
        if (tx_count == 0 and plan.get("srv_digest")
                and int(getattr(self.store, "local_revision", 0)) == manifest_revision):
            if self.bbsdelta:
                self._save_check_state(str(plan["srv_digest"]), snapshot=manifest,
                                       token=_manifest_token(manifest))
            else:
                self._save_check_state(str(plan["srv_digest"]))
        return True, f"rx={rx_count}, tx={tx_count}"
