"""Bild-Pinnwand („Bilder“) fuer die Notfunk-Datenvernetzung (GNOS/1 IMGSYNC).

Eigenschaften:
- Erlaubt ueber HAMNET/LAN, UKW-AX.25 und Kurzwelle (Mercury); Wegwahl
  HAMNET vor UKW vor KW (KW nur, wenn der Mercury-Port frei ist).
- Zweistufiges NNTP-aehnliches Sync-Protokoll (Kopf + Mini-Vorschaubild zuerst,
  Rumpf nach Regeln: HAMNET/LAN sofort alle, UKW durchgehend online alle,
  UKW nach Offline-Phase hoechstens ``ukw_offline_limit`` neueste normale Bilder,
  ``urgent`` / Notfunk-dringend immer sofort und priorisiert; auf KW im
  automatischen Abgleich nur Koepfe ohne Vorschaubild und ohne Ruempfe ausser
  ``urgent``, ausdrueckliches Anfordern und eigener Upload erlaubt).
- Deduplizierung ueber Inhalts-Hash (SHA-256), Aufbewahrung + Tombstones
  (Standard 7 Tage).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import random
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .ax25 import MAX_FRAME_INFO
from .mailbox_box import sync as boxsync
from .mailbox_box.store import base_call as _base_call


IMG_CAP = "imgsync"
DEFAULT_RETENTION_DAYS = 7
DEFAULT_MAX_BYTES = 6144
DEFAULT_UKW_OFFLINE_LIMIT = 5
DEFAULT_POLL_MINUTES = 60
DEFAULT_POLL_JITTER_MINUTES = 20
DEFAULT_MAX_BODY_BYTES = 32768
DEFAULT_MAX_THUMB_BYTES = 4096
MAX_SYNC_METADATA_SIZE = 64 * 1024 * 1024
MAX_SYNC_DURATION = 24 * 3600
FETCH_RETRY_DELAYS = (60.0, 120.0, 240.0, 480.0, 900.0, 1800.0)  # s Abstand zwischen Bild-Wiederholungen
FETCH_RETRY_COUNT = len(FETCH_RETRY_DELAYS)                        # Hoechstzahl Wiederholungen je Bildanforderung
MHEARD_AGE = 7 * 86400.0
BUSY_DELAY = 300.0
HELLO_WAIT = 25.0                                                  # s Warten auf HELLO-Antwort (UKW/HAMNET)
HELLO_WAIT_HF = 180.0                                              # s Warten auf HELLO-Antwort ueber Kurzwelle (Mercury)
ANSWER_WAIT = 300.0                                                # s Funkstille bis Abbruch eines laufenden Abgleichs
RETRY_DELAYS = (120.0, 300.0, 600.0, 1200.0, 2400.0)               # s Pause nach fehlgeschlagenem Media-Abgleich
_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")
ALLOWED_MIMES = {"image/avif", "image/webp", "audio/codec2"}
# Obergrenze fuer ein IMGSYNC-Buendel: der groesste erlaubte Rumpf
# (max_body_bytes, Vorgabe 32768) plus Kopf/Vorschau/Kodierung; Reserve und
# hoechstens 2 MB wie MAX_BUNDLE beim BBS-Sync.  Schuetzt die zentrale Station
# davor, dass ein Client Platte/RAM mit einem unbegrenzten ``total`` fuellt.
MAX_IMG_BUNDLE = 2 * 1024 * 1024
# Buendel-Schluessel duerfen nur harmlose Zeichen enthalten (kein Leerraum,
# keine Pfadtrenner); erlaubt sind "push", "list" und "img:<16-64 hex>".
_IMG_KEY_RE = re.compile(r"^[A-Za-z0-9:._-]{1,64}$")


def port_allowed_for_images(port) -> bool:
    """Erlaubte Transportwege fuer Media-Abgleich: HAMNET/LAN und UKW-AX.25, nie Kurzwelle."""
    if port is None or is_mercury_port(port):
        return False
    eff = (getattr(port, "effective_modem", "") or "").lower()
    link_mode = (getattr(port, "link_mode", "") or "").lower()
    return link_mode == "ax25" or eff == "hamnet"


def is_hamnet_port(port) -> bool:
    """True, wenn *port* ein schneller HAMNET/LAN-Port ist."""
    if port is None:
        return False
    return (getattr(port, "effective_modem", "") or "").lower() == "hamnet"


# Bilder und Ton gehen nie ueber Kurzwelle (dauert viel zu lange).
HF_NO_MEDIA = "no media over HF - needs HAMNET or VHF/UHF"


def is_mercury_port(port) -> bool:
    """True, wenn *port* ein Kurzwellen-Port (Mercury/VARA) ist."""
    if port is None:
        return False
    eff = (getattr(port, "effective_modem", "") or "").lower()
    link_mode = (getattr(port, "link_mode", "") or "").lower()
    return eff == "mercury" or link_mode == "mercury"


def same_station(a: str, b: str) -> bool:
    """Gleiches Grundrufzeichen (SSID egal)."""
    return bool(a) and _base_call(a) == _base_call(b)


def sync_way_label(port, band: str = "") -> str:
    """Lesbarer Uebertragungsweg fuer Log und Sync-Log (HAMNET, UKW, KW)."""
    if is_hamnet_port(port):
        return "HAMNET"
    if is_mercury_port(port) or (band or "").lower() == "hf":
        return "KW"
    if port is not None:
        return "UKW"
    return ""


def _clean_id(raw: str) -> str:
    s = (raw or "").strip().lower()
    return s if _ID_RE.match(s) else ""


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode((text or "").encode("ascii"), validate=True)


def _parse_img_bundle(key: str, total_s: str, sha: str) -> Optional[tuple[str, int, str]]:
    """Prueft eine ``GNOS/1 IMGSYNC BUNDLE``-Zeile; liefert ``(key, total, sha)``
    oder ``None`` bei unbrauchbaren Angaben (Schluessel, Groesse, Pruefsumme)."""
    if not _IMG_KEY_RE.match(key or ""):
        return None
    if not boxsync._SHA_RE.match((sha or "").lower()):
        return None
    try:
        total = int(total_s)
    except (TypeError, ValueError):
        return None
    if not 0 < total <= MAX_IMG_BUNDLE:
        return None
    return key, total, sha.lower()


def expired_ids_from_ack(message: str) -> list[str]:
    """Liest abgelehnte/abgelaufene IDs aus ``ACK push OK expired=...``.

    Der Server meldet beim Push IDs, die ausserhalb seiner Aufbewahrungsfrist
    liegen und deshalb nicht angenommen wurden (Format ``expired=id,id``).
    Alte Clients ignorieren den Zusatz; neue entfernen die Eintraege lokal.
    """
    for part in (message or "").split():
        if part.lower().startswith("expired="):
            raw = part.split("=", 1)[1]
            return [i for i in (_clean_id(x) for x in raw.split(",")) if i]
    return []


class ImageBoardStore:
    """Persistenter Speicher fuer Bild-Koepfe, Mini-Vorschauen, Ruempfe und Tombstones."""

    def __init__(self, root: Path, *, retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
        self.root = Path(root)
        self.bodies_dir = self.root / "bodies"
        self.meta_path = self.root / "meta.json"
        self.db_path = self.root / "images.db"
        self.retention_days = max(1, int(retention_days))
        self._lock = threading.RLock()
        self._seq = 1
        self._images: dict[str, dict] = {}
        self._tombstones: dict[str, dict] = {}
        self._last_sync_ok: float = 0.0
        self._last_srv_digest: str = ""
        self._radio_seq: int = 0
        self._last_delta_cursors: dict[str, int] = {}
        self._last_delta_push_cursors: dict[str, int] = {}
        self._local_dirty: bool = False
        self._unread: int = 0
        self._unread_urgent: int = 0
        self._init_db()
        self._load()

    def _init_db(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(self.db_path), timeout=10)
            try:
                con.execute(
                    "CREATE TABLE IF NOT EXISTS img_sync_log ("
                    "img_id TEXT NOT NULL, "
                    "base_call TEXT NOT NULL, "
                    "peer_call TEXT NOT NULL, "
                    "status TEXT NOT NULL, "
                    "ts REAL NOT NULL, "
                    "way TEXT NOT NULL DEFAULT '', "
                    "detail TEXT NOT NULL DEFAULT '', "
                    "PRIMARY KEY (img_id, base_call))"
                )
                con.commit()
            finally:
                con.close()
        except Exception:
            pass

    def close(self) -> None:
        pass

    def record_sync_event(
        self,
        img_id: str,
        peer_call: str,
        status: str,
        *,
        way: str = "",
        detail: str = "",
        ts: Optional[float] = None,
    ) -> None:
        """Speichert den Sync-Stand je Eintrag und Grundrufzeichen.

        Ein einmal erreichtes ``complete`` wird nie durch ``header`` oder
        ``aborted`` ueberschrieben.  Fehler stoeren den Abgleich nie.
        """
        iid = _clean_id(img_id)
        pcall = (peer_call or "").strip().upper()
        bcall = _base_call(pcall)
        if not iid or not bcall or status not in ("complete", "header", "aborted"):
            return
        if not self.db_path.is_file():
            return
        now = time.time() if ts is None else float(ts)
        try:
            with self._lock:
                con = sqlite3.connect(str(self.db_path), timeout=10)
                try:
                    row = con.execute(
                        "SELECT status FROM img_sync_log WHERE img_id = ? AND base_call = ?",
                        (iid, bcall),
                    ).fetchone()
                    if row and row[0] == "complete" and status != "complete":
                        return
                    con.execute(
                        "INSERT INTO img_sync_log "
                        "(img_id, base_call, peer_call, status, ts, way, detail) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(img_id, base_call) DO UPDATE SET "
                        "peer_call = excluded.peer_call, "
                        "status = excluded.status, "
                        "ts = excluded.ts, "
                        "way = excluded.way, "
                        "detail = excluded.detail",
                        (iid, bcall, pcall, status, now, str(way or ""), str(detail or "")[:160]),
                    )
                    con.commit()
                finally:
                    con.close()
        except Exception:
            pass

    def get_sync_log(self, img_id: str) -> list[dict]:
        """Liefert das Sync-Log zu einem Eintrag (komplett oben, sonst nach Zeit)."""
        iid = _clean_id(img_id)
        if not iid:
            return []
        try:
            with self._lock:
                con = sqlite3.connect(str(self.db_path), timeout=10)
                try:
                    rows = con.execute(
                        "SELECT peer_call, base_call, status, ts, way, detail "
                        "FROM img_sync_log WHERE img_id = ?",
                        (iid,),
                    ).fetchall()
                finally:
                    con.close()
        except Exception:
            return []
        order = {"complete": 0, "header": 1, "aborted": 2}
        out = [
            {
                "call": r[0],
                "base_call": r[1],
                "status": r[2],
                "ts": float(r[3] or 0.0),
                "way": r[4] or "",
                "detail": r[5] or "",
            }
            for r in rows
        ]
        out.sort(key=lambda r: (order.get(r["status"], 9), -r["ts"]))
        return out

    def _delete_sync_log_locked(self, img_ids: list[str]) -> None:
        if not img_ids or not self.db_path.is_file():
            return
        try:
            con = sqlite3.connect(str(self.db_path), timeout=10)
            try:
                con.executemany(
                    "DELETE FROM img_sync_log WHERE img_id = ?",
                    [(iid,) for iid in img_ids],
                )
                con.commit()
            finally:
                con.close()
        except Exception:
            pass

    def _load(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.bodies_dir.mkdir(parents=True, exist_ok=True)
        if not self.meta_path.is_file():
            return
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self._seq = int(data.get("seq") or 1)
        self._last_sync_ok = float(data.get("last_sync_ok") or 0.0)
        self._last_srv_digest = str(data.get("last_srv_digest") or "")
        self._radio_seq = int(data.get("radio_seq") or 0)
        self._last_delta_cursors = {
            str(k).upper(): max(0, int(v))
            for k, v in (data.get("last_delta_cursors") or {}).items()
            if str(k).strip()
        }
        self._last_delta_push_cursors = {
            str(k).upper(): max(0, int(v))
            for k, v in (data.get("last_delta_push_cursors") or {}).items()
            if str(k).strip()
        }
        self._local_dirty = bool(data.get("local_dirty") or False)
        self._unread = int(data.get("unread") or 0)
        self._unread_urgent = int(data.get("unread_urgent") or 0)
        migrated_tombstone_cursor = False
        for item in data.get("images") or []:
            if isinstance(item, dict) and _clean_id(item.get("id", "")):
                iid = _clean_id(item["id"])
                item["id"] = iid
                item["has_body"] = (self.bodies_dir / f"{iid}.bin").is_file()
                if not int(item.get("radio_seq") or 0):
                    self._radio_seq += 1
                    item["radio_seq"] = self._radio_seq
                self._images[iid] = item
                self._radio_seq = max(self._radio_seq, int(item.get("radio_seq") or 0))
        for tomb in data.get("tombstones") or []:
            if isinstance(tomb, dict) and _clean_id(tomb.get("id", "")):
                tid = _clean_id(tomb["id"])
                tomb["id"] = tid
                if not int(tomb.get("radio_seq") or 0):
                    self._radio_seq += 1
                    tomb["radio_seq"] = self._radio_seq
                    migrated_tombstone_cursor = True
                self._tombstones[tid] = tomb
                self._radio_seq = max(self._radio_seq, int(tomb.get("radio_seq") or 0))
        self.prune()
        if migrated_tombstone_cursor:
            self._save_locked()

    def _save_locked(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.bodies_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "seq": self._seq,
            "last_sync_ok": self._last_sync_ok,
            "last_srv_digest": self._last_srv_digest,
            "radio_seq": self._radio_seq,
            "last_delta_cursors": self._last_delta_cursors,
            "last_delta_push_cursors": self._last_delta_push_cursors,
            "local_dirty": self._local_dirty,
            "unread": self._unread,
            "unread_urgent": self._unread_urgent,
            "images": list(self._images.values()),
            "tombstones": list(self._tombstones.values()),
        }
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def last_sync_ok(self) -> float:
        with self._lock:
            return self._last_sync_ok

    @property
    def last_srv_digest(self) -> str:
        with self._lock:
            return self._last_srv_digest

    @property
    def local_dirty(self) -> bool:
        with self._lock:
            return self._local_dirty

    def set_last_sync_ok(
        self,
        ts: float,
        *,
        srv_digest: Optional[str] = None,
        clear_dirty: bool = False,
    ) -> None:
        with self._lock:
            self._last_sync_ok = float(ts)
            if srv_digest is not None:
                self._last_srv_digest = str(srv_digest)
            if clear_dirty:
                self._local_dirty = False
            self._save_locked()

    def last_delta_cursor(self, peer: str) -> int:
        with self._lock:
            return int(self._last_delta_cursors.get((peer or "").strip().upper(), 0))

    def set_last_delta_cursor(self, peer: str, cursor: int) -> None:
        key = (peer or "").strip().upper()
        if not key:
            return
        with self._lock:
            self._last_delta_cursors[key] = max(0, int(cursor or 0))
            self._save_locked()

    def last_delta_push_cursor(self, peer: str) -> Optional[int]:
        with self._lock:
            return self._last_delta_push_cursors.get((peer or "").strip().upper())

    def set_last_delta_push_cursor(self, peer: str, cursor: int) -> None:
        key = (peer or "").strip().upper()
        if not key:
            return
        with self._lock:
            self._last_delta_push_cursors[key] = max(0, int(cursor or 0))
            self._save_locked()

    def export_local_radio_delta(self, since: int = 0, *, since_ts: float = 0.0) -> list[dict]:
        """Geaenderte eigene Bildkoepfe fuer einen UKW-Push."""
        with self._lock:
            result = []
            for item in self._images.values():
                seq = int(item.get("radio_seq") or 0)
                if (item.get("origin") != "local" or not item.get("has_body")
                        or (float(item.get("created") or 0.0) <= since_ts
                            if since_ts > 0 else seq <= int(since or 0))):
                    continue
                header = {k: item.get(k) for k in (
                    "id", "sender", "created", "text", "priority", "size",
                    "mime", "duration", "has_body", "thumb_b64", "thumb_mime")}
                header["radio_seq"] = seq
                result.append(header)
            result.sort(key=lambda h: int(h.get("radio_seq") or 0))
            return result

    def export_local_radio_tombstones(self, since: int = 0, *, since_ts: float = 0.0) -> list[dict]:
        """Eigene lokale Loeschungen (Tombstones) fuer einen UKW-Push."""
        with self._lock:
            self.prune()
            result = []
            for tomb in self._tombstones.values():
                if tomb.get("origin") == "remote":
                    continue
                seq = int(tomb.get("radio_seq") or 0)
                if (float(tomb.get("deleted_at") or 0.0) <= since_ts
                        if since_ts > 0 else seq <= int(since or 0)):
                    continue
                result.append({
                    "id": tomb["id"],
                    "deleted_at": tomb.get("deleted_at"),
                    "deleted_by": tomb.get("deleted_by", ""),
                    "radio_seq": seq,
                })
            result.sort(key=lambda t: int(t.get("radio_seq") or 0))
            return result


    @property
    def radio_seq(self) -> int:
        with self._lock:
            return self._radio_seq

    def export_radio_delta(self, since: int) -> list[dict]:
        """Kompakte UKW-Delta-Koepfe seit dem bestaetigten Empfangscursor."""
        with self._lock:
            self.prune()
            result = []
            for item in self._images.values():
                if (not item.get("has_body")
                        or int(item.get("radio_seq") or 0) <= int(since or 0)):
                    continue
                result.append({k: item.get(k) for k in (
                    "id", "sender", "created", "text", "priority", "size",
                    "mime", "duration", "has_body", "thumb_b64", "thumb_mime")})
            result.sort(key=lambda h: int(self._images[h["id"]].get("radio_seq") or 0))
            return result

    def export_radio_tombstones(self, since: int) -> list[dict]:
        """Loeschungen seit dem bestaetigten UKW-Delta-Cursor."""
        with self._lock:
            self.prune()
            return [dict(t) for t in self._tombstones.values()
                    if int(t.get("radio_seq") or 0) > int(since or 0)]

    def sync_digest(self) -> str:
        """Kompakter Pruef-Hash des exportierbaren Media-Zustands (fuer CHECK/NOOP)."""
        with self._lock:
            self.prune()
            items = sorted(
                (e["id"], bool(e.get("has_body")),
                hashlib.sha256(str(e.get("thumb_b64", "")).encode("ascii", "ignore")).hexdigest()
                 if e.get("thumb_b64") else "",
                 e.get("thumb_mime", ""), e.get("sender", ""),
                 float(e.get("created") or 0.0), e.get("text", ""),
                 e.get("priority", "normal"), int(e.get("size") or 0),
                 e.get("mime", ""), float(e.get("duration") or 0.0))
                for e in self._images.values()
                if e.get("has_body")
            )
            tombs = sorted(
                (t["id"], round(float(t.get("deleted_at") or 0.0), 3))
                for t in self._tombstones.values()
            )
        raw = json.dumps({"i": items, "t": tombs}, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def counts(self) -> dict:
        with self._lock:
            return {
                "count": len(self._images),
                "unread": self._unread,
                "urgent": self._unread_urgent,
            }

    def mark_seen(self) -> None:
        with self._lock:
            if self._unread or self._unread_urgent:
                self._unread = 0
                self._unread_urgent = 0
                self._seq += 1
                self._save_locked()

    def prune(self, now: Optional[float] = None) -> int:
        now = time.time() if now is None else float(now)
        max_age = self.retention_days * 86400.0
        removed = 0
        expired_ids: list[str] = []
        with self._lock:
            for iid in list(self._images):
                created = float(self._images[iid].get("created") or 0.0)
                if now - created > max_age:
                    self._images.pop(iid, None)
                    self._remove_body_file(iid)
                    expired_ids.append(iid)
                    removed += 1
            for tid in list(self._tombstones):
                deleted_at = float(self._tombstones[tid].get("deleted_at") or 0.0)
                if now - deleted_at > max_age:
                    self._tombstones.pop(tid, None)
                    removed += 1
            if expired_ids:
                self._delete_sync_log_locked(expired_ids)
            if removed:
                self._seq += 1
                self._save_locked()
        return removed

    def _remove_body_file(self, img_id: str) -> None:
        p = self.bodies_dir / f"{img_id}.bin"
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass

    def _write_body_file(self, img_id: str, data: bytes) -> None:
        self.bodies_dir.mkdir(parents=True, exist_ok=True)
        p = self.bodies_dir / f"{img_id}.bin"
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def add_local_image(
        self,
        *,
        sender: str,
        image_bytes: bytes,
        mime: str,
        thumb_bytes: bytes = b"",
        thumb_mime: str = "",
        text: str = "",
        priority: str = "normal",
        duration: float = 0.0,
        created: Optional[float] = None,
    ) -> dict:
        if mime not in ALLOWED_MIMES:
            raise ValueError(f"Unsupported image mime: {mime}")
        if thumb_bytes and thumb_mime and thumb_mime not in ALLOWED_MIMES:
            raise ValueError(f"Unsupported thumb mime: {thumb_mime}")
        if not image_bytes:
            raise ValueError("Empty image")
        img_id = hashlib.sha256(image_bytes).hexdigest()[:32]
        now = time.time() if created is None else float(created)
        prio = "urgent" if str(priority).lower() == "urgent" else "normal"
        clean_sender = (sender or "").strip().upper()
        clean_text = (text or "").strip()[:240]
        thumb_b64 = _b64e(thumb_bytes) if thumb_bytes else ""
        with self._lock:
            self.prune(now)
            # Bewusster lokaler Neu-Upload hebt einen aelteren Tombstone auf
            old_tomb = self._tombstones.get(img_id)
            if old_tomb is not None and now >= float(old_tomb.get("deleted_at") or 0.0):
                self._tombstones.pop(img_id, None)
            elif old_tomb is not None:
                return dict(self._images.get(img_id) or {"id": img_id, "tombstoned": True})
            previous = self._images.get(img_id)
            if previous is not None:
                same = (
                    previous.get("sender", "") == clean_sender
                    and previous.get("text", "") == clean_text
                    and previous.get("priority", "normal") == prio
                    and int(previous.get("size") or 0) == len(image_bytes)
                    and previous.get("mime", "") == mime
                    and float(previous.get("duration") or 0.0) == round(max(0.0, float(duration or 0.0)), 1)
                    and previous.get("thumb_b64", "") == thumb_b64
                    and previous.get("thumb_mime", "") == (thumb_mime if thumb_bytes else "")
                    and (created is None or float(previous.get("created") or 0.0) == now)
                )
                if same:
                    result = dict(previous)
                    result["_changed"] = False
                    return result
            if previous is None:
                self._write_body_file(img_id, image_bytes)
            entry = {
                "id": img_id,
                "sender": clean_sender,
                "created": now,
                "text": clean_text,
                "priority": prio,
                "size": len(image_bytes),
                "mime": mime,
                "duration": round(max(0.0, float(duration or 0.0)), 1),
                "thumb_b64": thumb_b64,
                "thumb_mime": thumb_mime if thumb_bytes else "",
                "has_body": True,
                "origin": "local",
            }
            self._images[img_id] = entry
            self._radio_seq += 1
            entry["radio_seq"] = self._radio_seq
            self._local_dirty = True
            self._seq += 1
            self._save_locked()
            self.record_sync_event(img_id, clean_sender, "complete", way="", ts=now)
            result = dict(entry)
            result["_changed"] = True
            return result

    def apply_remote_header(self, header: dict) -> bool:
        """Speichert einen synchronisierten Bild-Kopf (inkl. optionaler 50-%-Vorschau). True, wenn neu."""
        iid = _clean_id(header.get("id", ""))
        if not iid:
            return False
        mime = str(header.get("mime") or "")
        if mime not in ALLOWED_MIMES:
            return False
        thumb_mime = str(header.get("thumb_mime") or "")
        if thumb_mime and thumb_mime not in ALLOWED_MIMES:
            thumb_mime = ""
        now = time.time()
        try:
            created = float(header.get("created", now))
            size = int(header.get("size") or 0)
            duration = float(header.get("duration") or 0)
        except (OverflowError, TypeError, ValueError):
            return False
        if (not now - self.retention_days * 86400 <= created <= now + 300
                or not 0 <= size <= MAX_SYNC_METADATA_SIZE
                or not 0 <= duration <= MAX_SYNC_DURATION):
            return False
        created = min(created, now)
        duration = round(duration, 1)
        with self._lock:
            tomb = self._tombstones.get(iid)
            if tomb is not None:
                if created <= float(tomb.get("deleted_at") or 0.0):
                    return False
                self._tombstones.pop(iid, None)
            prio = "urgent" if str(header.get("priority") or "").lower() == "urgent" else "normal"
            existing = self._images.get(iid)
            if existing is not None:
                updates = {
                    "sender": str(header.get("sender") or "").strip().upper(),
                    "created": created,
                    "text": str(header.get("text") or "").strip()[:240],
                    "priority": prio,
                    "size": size,
                    "mime": mime,
                    "duration": duration,
                }
                if "thumb_b64" in header:
                    updates["thumb_b64"] = str(header.get("thumb_b64") or "")
                    updates["thumb_mime"] = thumb_mime if updates["thumb_b64"] else ""
                changed = any(existing.get(k) != v for k, v in updates.items())
                if not changed:
                    return False
                existing.update(updates)
                self._radio_seq += 1
                existing["radio_seq"] = self._radio_seq
                self._seq += 1
                self._save_locked()
                return True
            entry = {
                "id": iid,
                "sender": str(header.get("sender") or "").strip().upper(),
                "created": created,
                "text": str(header.get("text") or "").strip()[:240],
                "priority": prio,
                "size": size,
                "mime": mime,
                "duration": duration,
                "thumb_b64": str(header.get("thumb_b64") or ""),
                "thumb_mime": thumb_mime,
                "has_body": (self.bodies_dir / f"{iid}.bin").is_file(),
                "origin": "sync",
            }
            self._radio_seq += 1
            entry["radio_seq"] = self._radio_seq
            self._images[iid] = entry
            self._unread += 1
            if prio == "urgent":
                self._unread_urgent += 1
            self._seq += 1
            self._save_locked()
            return True

    def store_body(self, img_id: str, body_bytes: bytes) -> bool:
        iid = _clean_id(img_id)
        if not iid or not body_bytes:
            return False
        if hashlib.sha256(body_bytes).hexdigest()[:32] != iid:
            return False
        with self._lock:
            if iid in self._tombstones or iid not in self._images:
                return False
            was_missing = not self._images[iid].get("has_body")
            self._write_body_file(iid, body_bytes)
            self._images[iid]["has_body"] = True
            self._images[iid]["size"] = len(body_bytes)
            if was_missing:
                self._radio_seq += 1
                self._images[iid]["radio_seq"] = self._radio_seq
            self._seq += 1
            self._save_locked()
            return True

    def apply_tombstone(self, tomb: dict) -> bool:
        tid = _clean_id(tomb.get("id", ""))
        if not tid:
            return False
        now = time.time()
        try:
            deleted_at = float(tomb.get("deleted_at", now))
        except (OverflowError, TypeError, ValueError):
            return False
        if not now - self.retention_days * 86400 <= deleted_at <= now + 300:
            return False
        deleted_at = min(deleted_at, now)
        deleted_by = str(tomb.get("deleted_by") or "").strip().upper()
        with self._lock:
            changed = False
            existing = self._images.get(tid)
            if existing is not None:
                if float(existing.get("created") or 0.0) > deleted_at:
                    return False
                self._images.pop(tid, None)
                self._remove_body_file(tid)
                self._delete_sync_log_locked([tid])
                changed = True
            old_tomb = self._tombstones.get(tid)
            if old_tomb is None or deleted_at > float(old_tomb.get("deleted_at") or 0.0):
                self._radio_seq += 1
                self._tombstones[tid] = {
                    "id": tid,
                    "deleted_at": deleted_at,
                    "deleted_by": deleted_by,
                    "origin": "remote",
                    "radio_seq": self._radio_seq,
                }
                changed = True
            if changed:
                self._seq += 1
                self._save_locked()
            return changed

    def drop_expired(self, ids) -> int:
        """Entfernt Eintraege, die der Server als abgelaufen abgelehnt hat.

        Dazu zaehlen Bilder (samt Rumpf und Sync-Log) und eigene Tombstones.
        So laufen abgelaufene Eintraege nicht endlos in jedem Push mit und
        der Pruef-Hash (CHECK) stimmt wieder mit dem Server ueberein.
        Liefert die Zahl entfernter Eintraege."""
        clean = [iid for iid in (_clean_id(x) for x in (ids or ())) if iid]
        if not clean:
            return 0
        removed = 0
        with self._lock:
            for iid in clean:
                if iid in self._images:
                    self._images.pop(iid, None)
                    self._remove_body_file(iid)
                    removed += 1
                if iid in self._tombstones:
                    self._tombstones.pop(iid, None)
                    removed += 1
            if removed:
                self._delete_sync_log_locked(clean)
                self._seq += 1
                self._save_locked()
        return removed

    def delete_image(
        self,
        img_id: str,
        actor_call: str,
        *,
        is_sysop: bool = False,
        now: Optional[float] = None,
    ) -> tuple[bool, str]:
        iid = _clean_id(img_id)
        if not iid:
            return False, "not_found"
        now = time.time() if now is None else float(now)
        with self._lock:
            entry = self._images.get(iid)
            if entry is None:
                return False, "not_found"
            if not is_sysop and _base_call(actor_call) != _base_call(entry.get("sender", "")):
                return False, "forbidden"
            self._images.pop(iid, None)
            self._remove_body_file(iid)
            self._delete_sync_log_locked([iid])
            self._tombstones[iid] = {
                "id": iid,
                "deleted_at": now,
                "deleted_by": (actor_call or "").strip().upper(),
                "origin": "local",
            }
            self._radio_seq += 1
            self._tombstones[iid]["radio_seq"] = self._radio_seq
            self._local_dirty = True
            self._seq += 1
            self._save_locked()
            return True, "deleted"

    def get_image(self, img_id: str) -> Optional[dict]:
        iid = _clean_id(img_id)
        if not iid:
            return None
        with self._lock:
            e = self._images.get(iid)
            return dict(e) if e else None

    def get_thumb_bytes(self, img_id: str) -> tuple[Optional[bytes], str]:
        e = self.get_image(img_id)
        if not e or not e.get("thumb_b64"):
            return None, ""
        try:
            return _b64d(e.get("thumb_b64", "")), e.get("thumb_mime", "image/avif")
        except Exception:
            return None, ""

    def get_body_bytes(self, img_id: str) -> tuple[Optional[bytes], str]:
        iid = _clean_id(img_id)
        if not iid:
            return None, ""
        with self._lock:
            e = self._images.get(iid)
            if not e:
                return None, ""
            p = self.bodies_dir / f"{iid}.bin"
            if not p.is_file():
                return None, ""
            try:
                return p.read_bytes(), e.get("mime", "image/avif")
            except OSError:
                return None, ""

    def list_images(self) -> list[dict]:
        with self._lock:
            self.prune()
            items = list(self._images.values())
        # Dringende Bilder zuerst, danach neueste zuerst
        items.sort(
            key=lambda e: (1 if e.get("priority") == "urgent" else 0, float(e.get("created") or 0.0)),
            reverse=True,
        )
        return [
            {
                "id": e["id"],
                "sender": e["sender"],
                "created": e["created"],
                "text": e.get("text", ""),
                "priority": e.get("priority", "normal"),
                "size": e.get("size", 0),
                "mime": e.get("mime", "image/avif"),
                "duration": e.get("duration", 0.0),
                "thumb_mime": e.get("thumb_mime", "image/avif"),
                "has_thumb": bool(e.get("thumb_b64")),
                "has_body": bool(e.get("has_body")),
                "origin": e.get("origin", "local"),
            }
            for e in items
        ]

    def export_sync(self, since: float = 0.0, *, limit: int = 0, include_thumbs: bool = True) -> dict:
        with self._lock:
            self.prune()
            headers = []
            for e in self._images.values():
                # Unvollstaendige Eingaenge (z.B. Push nach Header abgebrochen,
                # Rumpf noch als .part oder fehlend) erst verteilen, wenn der
                # vollstaendige Rumpf vorliegt.
                if not e.get("has_body"):
                    continue
                if float(e.get("created") or 0.0) >= float(since or 0.0):
                    header = {
                        "id": e["id"],
                        "sender": e["sender"],
                        "created": e["created"],
                        "text": e.get("text", ""),
                        "priority": e.get("priority", "normal"),
                        "size": e.get("size", 0),
                        "mime": e.get("mime", "image/avif"),
                        "duration": e.get("duration", 0.0),
                        "has_body": bool(e.get("has_body")),
                    }
                    # 50-%-Vorschau mitsynchronisieren (auf KW weggelassen).  Aeltere
                    # Clients ohne thumb-Unterstuetzung ignorieren die Felder.
                    if include_thumbs and e.get("thumb_b64"):
                        header["thumb_b64"] = e["thumb_b64"]
                        header["thumb_mime"] = e.get("thumb_mime", "image/avif")
                    headers.append(header)
            if limit and limit > 0 and len(headers) > limit:
                # Nur die letzten ``limit`` Medien mit 50-%-Vorschau ausliefern;
                # aeltere Eintraege bleiben als reine Metadaten (klickbare
                # Symbol-/Text-Downloads) im Header-Export erhalten.
                headers.sort(
                    key=lambda h: (1 if h.get("priority") == "urgent" else 0, float(h.get("created") or 0.0)),
                    reverse=True,
                )
                for h in headers[max(0, int(limit)):]:
                    h.pop("thumb_b64", None)
                    h.pop("thumb_mime", None)
            tombs = list(self._tombstones.values())
        return {"headers": headers, "tombstones": tombs, "digest": self.sync_digest()}

    def select_bodies_to_fetch(
        self,
        remote_headers: list[dict],
        *,
        is_hamnet: bool = False,
        is_kw: bool = False,
        was_offline: bool = False,
        ukw_offline_limit: int = DEFAULT_UKW_OFFLINE_LIMIT,
        since_ts: float = 0.0,
    ) -> list[str]:
        """Waehlt fehlende Ruempfe aus.

        - HAMNET: immer alle fehlenden Ruempfe sofort vollstaendig.
        - UKW: ``urgent`` immer; Sprachnachrichten (``audio/codec2``) beim
          Erstsync bzw. nach Offline-Phase nur innerhalb der letzten
          ``ukw_offline_limit`` (5) Medien (sonst neue nach ``since_ts``).
        - KW (Mercury): nie Ruempfe, nur Text (Betreiber 10.12.2026).
        """
        if is_kw:
            return []
        ordered = sorted(
            remote_headers,
            key=lambda h: float(h.get("created") or 0.0),
            reverse=True,
        )
        recent_ids: set[str] = set()
        if not is_hamnet and not is_kw and ukw_offline_limit and ukw_offline_limit > 0:
            for h in ordered[: int(ukw_offline_limit)]:
                rid = _clean_id(h.get("id", ""))
                if rid:
                    recent_ids.add(rid)
        with self._lock:
            candidates = []
            for h in remote_headers:
                iid = _clean_id(h.get("id", ""))
                if not iid or not h.get("has_body"):
                    continue
                if iid in self._tombstones:
                    continue
                local = self._images.get(iid)
                if local and local.get("has_body"):
                    continue
                prio = str(h.get("priority") or "").lower()
                mime = str(h.get("mime") or "").lower()
                created = float(h.get("created") or 0.0)
                if is_hamnet or prio == "urgent":
                    want = True
                elif mime == "audio/codec2":
                    want = (iid in recent_ids) or (not was_offline and created > float(since_ts or 0.0))
                else:
                    want = False
                if want:
                    candidates.append({
                        "id": iid,
                        "urgent": 1 if prio == "urgent" else 0,
                        "created": created,
                    })
        candidates.sort(key=lambda c: (c["urgent"], c["created"]), reverse=True)
        return [c["id"] for c in candidates]


class ImageSyncMixin:
    """Client-/Server-Abgleich der Bild-Pinnwand ueber ``GNOS/1 IMGSYNC``."""

    def _imgsync_setup(self) -> None:
        ret_days = self.cfg.getint("images", "retention_days", DEFAULT_RETENTION_DAYS)
        data_dir = self.cfg.mailbox_path.parent
        self.image_store = ImageBoardStore(data_dir / "images", retention_days=ret_days)
        self._img_thread: Optional[threading.Thread] = None
        self._img_fetch_lock = threading.Lock()
        self._img_fetch_active: set[str] = set()
        self._img_rx: Optional[dict] = None
        self._img_where = None
        self._img_fail_count = 0
        self._img_cancel = False
        self._img_progress_lock = threading.Lock()
        self._img_progress = {
            "seq": 0,
            "active": False,
            "phase": "",
            "id": "",
            "received": 0,
            "total": 0,
            "pct": 0,
            "cancelled": False,
            "status": "",
        }
        self._img_next = self._imgsync_next_ts(time.time(), initial=True)

    def get_img_progress(self) -> dict:
        with self._img_progress_lock:
            return dict(self._img_progress)

    def _set_img_progress(self, **kw) -> None:
        if not hasattr(self, "_img_progress_lock"):
            return
        with self._img_progress_lock:
            self._img_progress.update(kw)
            total = int(self._img_progress.get("total") or 0)
            rec = int(self._img_progress.get("received") or 0)
            if "pct" not in kw:
                self._img_progress["pct"] = min(100, int(rec * 100 / total)) if total > 0 else 0
            self._img_progress["seq"] = int(self._img_progress.get("seq") or 0) + 1

    def cancel_imgsync(self) -> dict:
        """Bricht jede laufende/geplante Bilduebertragung sofort ab."""
        self._img_cancel = True
        self._img_fail_count = 0
        rx = getattr(self, "_img_rx", None)
        if rx is not None:
            rx["err"] = "cancelled"
            rx["event"].set()
        where = getattr(self, "_img_where", None)
        if where is not None:
            try:
                with self.port_context(where[0], where[1]):
                    if self.link is not None and not self._link_down():
                        self.link.disconnect()
            except Exception:
                pass
        self._set_img_progress(active=False, cancelled=True, status="cancelled")
        return self.get_img_progress()

    def _imgsync_next_ts(self, now: float, *, initial: bool = False) -> float:
        poll_m = max(1, self.cfg.getint("images", "poll_minutes", DEFAULT_POLL_MINUTES))
        jitter_m = max(0, self.cfg.getint("images", "poll_jitter_minutes", DEFAULT_POLL_JITTER_MINUTES))
        if initial:
            return now + random.uniform(45.0, 120.0)
        lo = float(poll_m) * 60.0
        hi = float(poll_m + jitter_m) * 60.0
        return now + random.uniform(lo, hi)

    def _imgsync_target(self) -> str:
        if not self.cfg.getbool("images", "enabled", True):
            return ""
        target = (self.cfg.get("images", "sync_target", "") or "").strip().upper()
        if not target:
            target = self._bbs_sync_target()
        if not target:
            gw = _base_call(self.cfg.get("smtp", "internet_gateway", ""))
            target = f"{gw}-10" if gw else ""
        if not target or _base_call(target) == _base_call(self.cfg.base_call):
            return ""
        return target

    def _imgsync_candidates(self, target: str) -> list:
        cands = [p for p in self._radio_candidates(target, max_age=MHEARD_AGE) if port_allowed_for_images(p)]
        cands.sort(key=lambda p: (0 if is_hamnet_port(p) else (2 if is_mercury_port(p) else 1)))
        return cands

    @staticmethod
    def _mercury_port_busy(port) -> bool:
        if port is None:
            return False
        lnk = getattr(port, "link", None)
        if lnk is not None and getattr(lnk, "connected", False):
            return True
        for s in getattr(port, "slots", None) or ():
            if getattr(s, "busy", False) or (s.link is not None and getattr(s.link, "connected", False)):
                return True
        return False

    def trigger_imgsync_now(self) -> None:
        self._img_next = time.time() + 0.5

    def _tick_imgsync(self, now: float) -> None:
        if self._img_next is None or now < self._img_next:
            return
        if not self._imgsync_target():
            self._img_next = self._imgsync_next_ts(now)
            return
        thread = self._img_thread
        if thread is not None and thread.is_alive():
            return
        self._img_next = self._imgsync_next_ts(now)
        self._img_thread = threading.Thread(
            target=self._imgsync_worker, name="img-sync", daemon=True
        )
        self._img_thread.start()

    def _imgsync_worker(self, fetch_only_id: str = "") -> tuple[bool, str]:
        self._img_cancel = False
        target = self._imgsync_target()
        if not target:
            return False, "no sync target"
        cands = self._imgsync_candidates(target)
        if not cands:
            self.log.info("imgsync: %s not reachable on HAMNET/VHF/UHF/HF - skipped", target)
            return False, "no allowed port"
        port = cands[0]
        if is_mercury_port(port) and self._mercury_port_busy(port):
            self._img_next = time.time() + BUSY_DELAY
            self._set_img_progress(active=False, status="mercury busy")
            return False, "mercury busy"
        self._set_img_progress(
            active=True,
            phase="fetch" if fetch_only_id else "sync",
            id=fetch_only_id or "",
            received=0,
            total=0,
            pct=0,
            cancelled=False,
            status="connecting",
        )
        ok, busy, detail = False, "", "failed"
        try:
            with self._reserved_slot(port) as index, self.port_context(port, index):
                if self._slot_with(target) is not None:
                    busy = f"already connected to {target}"
                elif self._port_has_purpose(port, "smtp") or self._mail_priority_pending():
                    busy = "SMTP active" if self._port_has_purpose(port, "smtp") else "mail waiting"
                elif is_mercury_port(port) and self._port_has_purpose(port, "chat", "box", "bbsync", "bcsync", "meshsync", "mhsync", "ping"):
                    busy = "mercury busy"
                elif not self._acquire_link("imgsync"):
                    busy = "link busy"
                else:
                    try:
                        ok, detail = self._imgsync_over_port(port, target, fetch_only_id=fetch_only_id)
                    finally:
                        self._release_link("imgsync")
        except Exception as exc:
            self.log.exception("imgsync worker")
            ok, detail = False, str(exc)
        if self._img_cancel:
            self._set_img_progress(active=False, cancelled=True, status="cancelled")
            return False, "cancelled"
        if busy:
            self._img_next = time.time() + BUSY_DELAY
            self._set_img_progress(active=False, status=busy)
            return False, busy
        if ok:
            self._img_fail_count = 0
            self._set_img_progress(active=False, pct=100, status="done")
            self.log.info("imgsync with %s: %s", target, detail)
        elif fetch_only_id:
            self._set_img_progress(active=False, status=detail)
            self.log.info("imgsync fetch %s failed (%s)", fetch_only_id[:12], detail)
        else:
            self._set_img_progress(active=False, status=detail)
            if self._img_fail_count < len(RETRY_DELAYS):
                delay = RETRY_DELAYS[self._img_fail_count]
                self._img_fail_count += 1
                self._img_next = time.time() + delay
                self.log.info("imgsync with %s failed (%s) - retry %d/%d in %.0fs",
                              target, detail, self._img_fail_count, len(RETRY_DELAYS), delay)
            else:
                self._img_fail_count = 0
                self.log.info("imgsync with %s failed (%s) - next run at regular poll", target, detail)
        return ok, detail

    def _imgsync_over_port(self, port, target: str, *, fetch_only_id: str = "") -> tuple[bool, str]:
        if not port_allowed_for_images(port):
            return False, "no allowed port"
        self._img_where = (port, self._ctx_slot(port))
        try:
            return self._imgsync_call(port, target, fetch_only_id=fetch_only_id)
        finally:
            rx = self._img_rx
            if rx is not None and rx.get("receiver") is not None:
                rx["receiver"].close()
                rx["receiver"] = None
            self._img_where = None
            self._img_rx = None
            link = self.link
            was_up = bool(link and link.connected)
            if link is not None and not self._link_down():
                link.disconnect()
                self._wait_link_down()
                if was_up:
                    self.disconnected_event.wait(2.0)

    def _img_pending(self) -> int:
        link = getattr(self, "link", None)
        pending_f = getattr(link, "pending_frames", None)
        if callable(pending_f):
            return int(pending_f() or 0)
        return int(getattr(link, "pending_tx", 0) or 0)

    def _enable_img_sync_retry(self) -> None:
        from .link import SYNC_LINK_RETRY
        link = getattr(self, "link", None)
        fn = getattr(link, "set_sync_retry", None)
        if callable(fn):
            fn(SYNC_LINK_RETRY)

    def _imgsync_wait(self, done, timeout: float, rx: Optional[dict] = None) -> bool:
        timeout = self._hf_data_timeout(timeout)
        start = time.time()
        while True:
            if done():
                return True
            if self._img_cancel or self.call_aborted or self._link_down():
                return False
            if rx is not None and self._img_pending():
                rx["last_rx"] = time.time()
            ref = rx["last_rx"] if (rx is not None and rx.get("last_rx")) else start
            rem = (ref + timeout) - time.time()
            if rem <= 0:
                break
            ev = rx["event"] if rx is not None else self._sync_hello_event
            ev.wait(min(0.5, max(0.05, rem)))
        return bool(done())

    def _imgsync_send_bytes(self, data: bytes) -> bool:
        if not self.link or not self.link.connected:
            return False
        self.link.send_data(data)
        return True

    def _imgsync_call(self, port, target: str, *, fetch_only_id: str = "") -> tuple[bool, str]:
        if not port_allowed_for_images(port):
            return False, "no allowed port"
        if fetch_only_id and is_mercury_port(port):
            return False, HF_NO_MEDIA
        self._wait_dcd_or_report(port)
        self.call_aborted = False
        self.connected_event.clear()
        self.disconnected_event.clear()
        self._sync_hello_event.clear()
        self.peer_caps = set()
        if not self.link or not self.link.connect(target):
            return False, "connect failed"
        ctimeout = min(self.cfg.getint("smtp", "connect_timeout", 45), 60)
        if not self._wait_call(ctimeout) or not (self.link and self.link.connected):
            return False, "call aborted" if self.call_aborted else "connect timeout"
        hello = (
            f"GNOS/1 HELLO {self.cfg.local_call} "
            f"{self.cfg.get('station', 'hostname')} caps=zlib,fbin,imgsync,imgcheck,imgdelta\n"
        )
        self.link.send_data(hello.encode("utf-8", "replace"))
        hello_wait = HELLO_WAIT_HF if is_mercury_port(port) else HELLO_WAIT
        if not self._imgsync_wait(self._sync_hello_event.is_set, hello_wait):
            return False, "no HELLO reply"
        if IMG_CAP not in (self.peer_caps or set()):
            return False, f"{target} has no imgsync"

        tmp_dir = self.image_store.root / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        rx = {
            "event": threading.Event(),
            "receiver": None,
            "bundles": {},
            "noop": False,
            "resume_q": queue.Queue(),
            "ack_q": queue.Queue(),
            "err": "",
            "done": False,
            "tmp_dir": tmp_dir,
            "peer": target,
            "last_rx": time.time(),
        }
        self._img_rx = rx

        if fetch_only_id:
            iid = _clean_id(fetch_only_id)
            if not iid:
                return False, "invalid id"
            self.link.send_data(f"GNOS/1 IMGSYNC GET {iid}\n".encode("ascii"))
            if not self._imgsync_wait(lambda: rx["done"] or bool(rx["err"]), ANSWER_WAIT, rx):
                return False, "timeout"
            if rx["err"]:
                return False, rx["err"]
            raw = rx["bundles"].get(f"img:{iid}")
            if not raw:
                return False, "not available"
            ok = self.image_store.store_body(iid, raw)
            return ok, "fetched 1 image" if ok else "hash mismatch"

        # 1) Liste + Tombstones vom Server holen (UKW nach Offline-Phase: nur die letzten N mit Vorschau; HAMNET immer vollstaendig; KW ohne Vorschau)
        now = time.time()
        is_hamnet = is_hamnet_port(port)
        is_kw = is_mercury_port(port)
        poll_m = max(1, self.cfg.getint("images", "poll_minutes", DEFAULT_POLL_MINUTES))
        jitter_m = max(0, self.cfg.getint("images", "poll_jitter_minutes", DEFAULT_POLL_JITTER_MINUTES))
        grace = (poll_m + jitter_m + 10) * 60.0
        last_ok = self.image_store.last_sync_ok
        was_offline = (last_ok <= 0.0) or ((now - last_ok) > grace)
        offline_limit = self.cfg.getint("images", "ukw_offline_limit", DEFAULT_UKW_OFFLINE_LIMIT)
        # KW: immer die ganze Liste (ohne Vorschau klein), sonst hielte der
        # Client dem Server unbekannte Eintraege fuer fehlend und luede sie hoch
        limit_arg = offline_limit if (was_offline and not is_hamnet and not is_kw) else 0
        use_check = (
            "imgcheck" in (self.peer_caps or set())
            and not self.image_store.local_dirty
            and bool(self.image_store.last_srv_digest)
        )
        delta_mode = (
            not is_hamnet and not is_kw
            and "imgdelta" in (self.peer_caps or set())
        )
        tail = " nothumb" if is_kw else ""
        if delta_mode:
            push_cursor = self.image_store.last_delta_push_cursor(target)
            if push_cursor is None:
                if self.image_store.local_dirty:
                    local_delta = self.image_store.export_local_radio_delta(0, since_ts=last_ok)
                    local_tombs = self.image_store.export_local_radio_tombstones(0, since_ts=last_ok)
                else:
                    local_delta = []
                    local_tombs = []
                if not local_delta and not local_tombs:
                    push_cursor = self.image_store.radio_seq
                    self.image_store.set_last_delta_push_cursor(target, push_cursor)
            else:
                local_delta = self.image_store.export_local_radio_delta(push_cursor)
                local_tombs = self.image_store.export_local_radio_tombstones(push_cursor)
            if local_delta or local_tombs:
                use_fbin = "fbin" in (self.peer_caps or set())
                alive_fn = lambda: bool(
                    not self._img_cancel and self.link and self.link.connected and not self.call_aborted)
                push_headers = [{k: v for k, v in h.items() if k != "radio_seq"}
                                for h in local_delta]
                push_tombs = [{k: v for k, v in t.items() if k not in ("radio_seq", "origin")}
                              for t in local_tombs]
                push_payload = boxsync.pack_json({"items": push_headers, "tombstones": push_tombs})
                ok, err = self._send_img_bundle(
                    self._imgsync_send_bytes, "push", push_payload,
                    rx["resume_q"], rx["ack_q"], alive_fn,
                    fbin=use_fbin, pending=self._img_pending,
                    timeout=self._hf_data_timeout(ANSWER_WAIT),
                )
                if not ok:
                    return False, f"delta push headers: {err}"
                expired = set(expired_ids_from_ack(err))
                if expired:
                    self.image_store.drop_expired(expired)
                    local_delta = [h for h in local_delta if h.get("id") not in expired]
                    local_tombs = [t for t in local_tombs if t.get("id") not in expired]
                for header in local_delta:
                    body, _mime = self.image_store.get_body_bytes(header["id"])
                    if body is None:
                        return False, "delta push image body missing"
                    ok, err = self._send_img_bundle(
                        self._imgsync_send_bytes, f"img:{header['id']}", body,
                        rx["resume_q"], rx["ack_q"], alive_fn,
                        fbin=use_fbin, pending=self._img_pending,
                    )
                    if not ok:
                        return False, f"delta push body: {err}"
                if local_delta or local_tombs:
                    max_seq = max(
                        [int(h.get("radio_seq") or 0) for h in local_delta]
                        + [int(t.get("radio_seq") or 0) for t in local_tombs]
                    )
                    self.image_store.set_last_delta_push_cursor(target, max_seq)
            cursor = self.image_store.last_delta_cursor(target)
            cmd = f"GNOS/1 IMGSYNC DELTA {cursor}\n"
        elif use_check:
            cmd = f"GNOS/1 IMGSYNC CHECK {self.image_store.last_srv_digest} 0 {limit_arg}{tail}\n"
        else:
            cmd = f"GNOS/1 IMGSYNC LIST 0 {limit_arg}{tail}\n" if (limit_arg or is_kw) else "GNOS/1 IMGSYNC LIST 0\n"
        self.link.send_data(cmd.encode("ascii"))
        if not self._imgsync_wait(lambda: rx["noop"] or ("list" in rx["bundles"]) or bool(rx["err"]), ANSWER_WAIT, rx):
            return False, "list timeout"
        if rx["err"]:
            return False, rx["err"]
        if rx["noop"]:
            self.image_store.set_last_sync_ok(now, clear_dirty=delta_mode)
            if delta_mode and rx.get("cursor") is not None:
                self.image_store.set_last_delta_cursor(target, rx["cursor"])
            return True, "no changes"
        srv_list = boxsync.unpack_json(rx["bundles"]["list"])
        srv_tombs = srv_list.get("tombstones") or []
        srv_headers = srv_list.get("headers") or []

        for tb in srv_tombs:
            self.image_store.apply_tombstone(tb)
        new_headers = 0
        for h in srv_headers:
            if self.image_store.apply_remote_header(h):
                new_headers += 1

        # 2) Eigene fehlende Bilder/Tombstones an den Server hochladen (Push, binaer ohne Doppel-Base64)
        srv_ids = {h.get("id") for h in srv_headers}
        srv_tomb_ids = {t.get("id") for t in srv_tombs}
        local_exp = self.image_store.export_sync(0.0)
        push_headers = []
        push_bodies = []
        if not delta_mode:
            for lh in local_exp["headers"]:
                if is_kw and not same_station(lh.get("sender", ""), self.cfg.local_call):
                    continue            # auf KW nur eigene Uploads hochladen
                if lh["id"] not in srv_ids and lh["id"] not in srv_tomb_ids:
                    body_b, _ = self.image_store.get_body_bytes(lh["id"])
                    if body_b is not None:
                        if is_kw:
                            # nur Text; Rumpf und Vorschau folgen ueber HAMNET/UKW
                            push_headers.append({k: v for k, v in lh.items()
                                                 if k not in ("thumb_b64", "thumb_mime", "body_b64")})
                            continue
                        push_headers.append(lh)
                        push_bodies.append((lh["id"], body_b, lh.get("priority") == "urgent", float(lh.get("created") or 0.0)))
        push_tombs = ([] if delta_mode else
                      [lt for lt in local_exp["tombstones"] if lt["id"] not in srv_tomb_ids])
        use_fbin = "fbin" in (self.peer_caps or set())
        alive_fn = lambda: bool(not self._img_cancel and self.link and self.link.connected and not self.call_aborted)
        pending_fn = self._img_pending
        if not delta_mode and (push_headers or push_tombs):
            push_payload = boxsync.pack_json({"items": push_headers, "tombstones": push_tombs})
            _ok, ack_msg = self._send_img_bundle(
                self._imgsync_send_bytes, "push", push_payload,
                rx["resume_q"], rx["ack_q"], alive_fn,
                fbin=use_fbin, pending=pending_fn,
                timeout=self._hf_data_timeout(ANSWER_WAIT),
            )
            # Vom Server als abgelaufen abgelehnte Eintraege lokal entfernen:
            # sonst laufen sie bei jedem Abgleich erneut mit und der
            # Pruef-Hash (CHECK) bleibt leer.
            expired = set(expired_ids_from_ack(ack_msg))
            if expired:
                self.image_store.drop_expired(expired)
                push_headers = [h for h in push_headers if h.get("id") not in expired]
                push_tombs = [t for t in push_tombs if t.get("id") not in expired]
                push_bodies = [b for b in push_bodies if b[0] not in expired]
            # Ruempfe roh (ohne Base64/zlib) senden, urgent zuerst
            push_bodies.sort(key=lambda x: (1 if x[2] else 0, x[3]), reverse=True)
            for iid, body_b, _, _ in push_bodies:
                self._send_img_bundle(
                    self._imgsync_send_bytes, f"img:{iid}", body_b,
                    rx["resume_q"], rx["ack_q"], alive_fn,
                    fbin=use_fbin, pending=pending_fn,
                )
        push_items = push_headers

        # 3) Fehlende Ruempfe vom Server gemaess Regeln anfordern (nur urgent automatisch)
        now = time.time()
        want_ids = self.image_store.select_bodies_to_fetch(
            srv_headers,
            is_hamnet=is_hamnet,
            is_kw=is_kw,
            was_offline=was_offline,
            ukw_offline_limit=offline_limit,
            since_ts=last_ok,
        )
        fetched = 0
        for iid in want_ids:
            rx["done"] = False
            rx["event"].clear()
            self.link.send_data(f"GNOS/1 IMGSYNC GET {iid}\n".encode("ascii"))
            if not self._imgsync_wait(lambda: rx["done"] or bool(rx["err"]), ANSWER_WAIT, rx):
                break
            raw = rx["bundles"].get(f"img:{iid}")
            if raw and self.image_store.store_body(iid, raw):
                fetched += 1

        srv_digest = str(srv_list.get("digest") or "")
        srv_cursor = int(srv_list.get("cursor") or 0)
        all_fetched = (not want_ids) or (fetched == len(want_ids))
        # Nach KW fehlen Ruempfe: Stand nicht als erledigt merken, sonst
        # antwortete der Server spaeter ueber HAMNET/UKW nur "no changes".
        next_digest = srv_digest if (all_fetched and not push_headers and not push_tombs and not is_kw) else ""
        self.image_store.set_last_sync_ok(now, srv_digest=next_digest,
                                          clear_dirty=not (is_kw and push_headers))
        if delta_mode and all_fetched:
            self.image_store.set_last_delta_cursor(target, srv_cursor)
        delta_pushed = (len(local_delta) + len(local_tombs)) if delta_mode else 0
        return True, f"{new_headers} headers, {fetched} bodies, {delta_pushed or len(push_items)} pushed"

    def _send_img_bundle(
        self,
        send_bytes: Callable[[bytes], bool],
        key: str,
        payload: bytes,
        resume_q: "queue.Queue",
        ack_q: "queue.Queue",
        alive: Callable[[], bool],
        *,
        fbin: bool = False,
        chunk_size: int = 200,
        pending: Callable[[], int] = lambda: 0,
        timeout: float = ANSWER_WAIT,
        sent_out: Optional[list[int]] = None,
    ) -> tuple[bool, str]:
        sha = boxsync.hashlib.sha256(payload).hexdigest()
        total = len(payload)
        def _set_sent(n: int) -> None:
            if sent_out is not None:
                if sent_out:
                    sent_out[0] = n
                else:
                    sent_out.append(n)
        _set_sent(0)
        if not send_bytes(f"GNOS/1 IMGSYNC BUNDLE {key} {total} {sha}\n".encode("ascii")):
            return False, "send failed"
        deadline = time.time() + timeout
        offset = -1
        while time.time() < deadline:
            if not alive():
                return False, "disconnected"
            try:
                rkey, roff = resume_q.get(timeout=0.1)
                if rkey == key:
                    offset = max(0, min(total, int(roff)))
                    _set_sent(offset)
                    break
            except queue.Empty:
                if pending():
                    deadline = time.time() + timeout
            try:
                akey, aok, msg = ack_q.get_nowait()
                if akey == key and not aok:
                    return False, msg or "bundle refused"
            except queue.Empty:
                pass
        if offset < 0:
            return False, "resume timeout"
        pos = offset
        base_step = max(64, min(512, chunk_size)) if fbin else 1800
        while pos < total:
            while alive() and pending() > 6:
                time.sleep(0.05)
            if not alive():
                return False, "disconnected"
            if fbin:
                # Header + Chunk muessen zusammen in einen AX.25-Frame passen
                # (FX.25: Info-Feld hoechstens MAX_FRAME_INFO Byte).
                probe_head = f"GNOS/1 IMGSYNC BIN {key} {pos} 200\n"
                max_chunk = max(64, MAX_FRAME_INFO - len(probe_head))
                step = min(base_step, max_chunk)
                chunk = payload[pos:pos + step]
                head = f"GNOS/1 IMGSYNC BIN {key} {pos} {len(chunk)}\n".encode("ascii")
                ok = send_bytes(head + chunk)
            else:
                chunk = payload[pos:pos + base_step]
                ok = send_bytes(f"GNOS/1 IMGSYNC CHUNK {key} {pos} {boxsync._b64e(chunk)}\n".encode("ascii"))
            if not ok:
                return False, "send failed"
            pos += len(chunk)
            _set_sent(pos)
            if key.startswith("img:") and hasattr(self, "_set_img_progress"):
                self._set_img_progress(phase="push", id=key[4:], received=pos, total=total, status="transferring")
        if not send_bytes(f"GNOS/1 IMGSYNC BEND {key}\n".encode("ascii")):
            return False, "send failed"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not alive():
                return False, "disconnected"
            try:
                akey, aok, msg = ack_q.get(timeout=0.1)
                if akey == key:
                    return (True, msg) if aok else (False, msg or "ack error")
            except queue.Empty:
                if pending():
                    deadline = time.time() + timeout
        return False, "ack timeout"

    def on_imgsync_binary(self, key: str, off: int, data: bytes) -> None:
        """Nimmt einen rohen ``GNOS/1 IMGSYNC BIN``-Block auf Client-Seite an."""
        rx = self._img_rx
        if rx is None or self._img_where is None or rx["receiver"] is None:
            return
        if key == rx["receiver"].key:
            self._enable_img_sync_retry()
            rx["last_rx"] = time.time()
            rx["receiver"].write_chunk(off, data)
            if key.startswith("img:"):
                self._set_img_progress(
                    phase="fetch", id=key[4:],
                    received=rx["receiver"].received, total=rx["receiver"].total,
                    status="transferring",
                )

    def on_imgsync(self, peer: str, arg: str) -> None:
        """Verarbeitet ``GNOS/1 IMGSYNC ...``-Antworten auf Client-Seite."""
        rx = self._img_rx
        if rx is None or self._img_where is None:
            return
        words = (arg or "").strip().split()
        if not words:
            return
        self._enable_img_sync_retry()
        rx["last_rx"] = time.time()
        sub = words[0].upper()
        if sub == "NOOP":
            rx["noop"] = True
            if len(words) >= 2:
                try:
                    rx["cursor"] = max(0, int(words[1]))
                except ValueError:
                    pass
            rx["done"] = True
            rx["event"].set()
            return
        if sub == "ERR":
            rx["err"] = " ".join(words[1:]) or "error"
            rx["event"].set()
            return
        if sub == "RESUME" and len(words) >= 3:
            rx["resume_q"].put((words[1], int(words[2])))
            return
        if sub == "ACK" and len(words) >= 3:
            rx["ack_q"].put((words[1], words[2].upper() == "OK", " ".join(words[3:])))
            return
        if sub == "PUSHOK":
            rx["ack_q"].put(("push", True, ""))
            rx["done"] = True
            rx["event"].set()
            return
        if sub == "BUNDLE" and len(words) >= 4:
            parsed = _parse_img_bundle(words[1], words[2], words[3])
            if parsed is None:
                rx["err"] = "bundle refused"
                self._imgsync_send_bytes(
                    f"GNOS/1 IMGSYNC ACK {words[1]} ERR bundle refused\n".encode("ascii"))
                return
            key, total, sha = parsed
            if rx["receiver"] is not None:
                rx["receiver"].close()
            try:
                rec = boxsync._BundleReceiver(rx["tmp_dir"], key, total, sha, peer=rx.get("peer", peer))
            except ValueError:
                rx["err"] = "bundle refused"
                self._imgsync_send_bytes(
                    f"GNOS/1 IMGSYNC ACK {key} ERR bundle refused\n".encode("ascii"))
                return
            rx["receiver"] = rec
            if key.startswith("img:"):
                self._set_img_progress(phase="fetch", id=key[4:], received=rec.received, total=total, status="transferring")
            self._imgsync_send_bytes(f"GNOS/1 IMGSYNC RESUME {key} {rec.received}\n".encode("ascii"))
            return
        if sub == "CHUNK" and len(words) >= 4 and rx["receiver"] is not None:
            key = words[1]
            if key == rx["receiver"].key:
                try:
                    rx["receiver"].write_chunk(int(words[2]), boxsync._b64d(words[3]))
                except (ValueError, TypeError):
                    pass
                if key.startswith("img:"):
                    self._set_img_progress(phase="fetch", id=key[4:], received=rx["receiver"].received, total=rx["receiver"].total, status="transferring")
            return
        if sub == "BEND" and len(words) >= 2 and rx["receiver"] is not None:
            key = words[1]
            if key == rx["receiver"].key:
                ok, result = rx["receiver"].finish()
                rx["receiver"] = None
                if ok:
                    rx["bundles"][key] = result
                    self._imgsync_send_bytes(f"GNOS/1 IMGSYNC ACK {key} OK\n".encode("ascii"))
                else:
                    rx["err"] = str(result)
                    self._imgsync_send_bytes(f"GNOS/1 IMGSYNC ACK {key} ERR {result}\n".encode("ascii"))
                rx["done"] = True
                rx["event"].set()

    def handle_imgsync_server(self, conn, arg: str, raw: Optional[bytes] = None) -> None:
        """Serverseitige ``GNOS/1 IMGSYNC ...``-Verarbeitung in der Mailbox-Verbindung."""
        port = getattr(conn, "port", None)
        peer = str(getattr(conn, "call", "") or "?")
        # Server-Protokoll (Betreiber 09.12.2026): wer hat was abgeglichen/angefordert
        _lg = getattr(self, "log", None)
        slog = _lg.info if _lg else (lambda *a, **k: None)
        words = (arg or "").strip().split()
        if not words:
            return
        sub = words[0].upper()
        if sub == "BIN" and len(words) >= 3 and raw is not None:
            rec = getattr(conn, "_img_rx", None)
            if rec is not None and words[1] == rec.key:
                try:
                    rec.write_chunk(int(words[2]), raw)
                except (ValueError, TypeError):
                    pass
            return
        if getattr(conn, "_img_resume_q", None) is None:
            conn._img_resume_q = queue.Queue()
            conn._img_ack_q = queue.Queue()

        def send_bytes(b: bytes) -> bool:
            conn.link.send(b)
            return True

        use_fbin = "fbin" in (getattr(conn, "peer_caps", set()) or set())
        way = sync_way_label(port, getattr(conn, "band", ""))

        def link_pending() -> int:
            lnk = getattr(conn, "link", None)
            if lnk is None:
                return 0
            pf = getattr(lnk, "pending_frames", None)
            if callable(pf):
                return int(pf() or 0)
            return int(getattr(lnk, "pending_tx", 0) or 0)

        def start_tx(key: str, payload: bytes, head_ids: Optional[list[str]] = None) -> None:
            def run() -> None:
                t0 = time.time()
                sent_box = [0]
                try:
                    ok, err = self._send_img_bundle(
                        send_bytes, key, payload, conn._img_resume_q, conn._img_ack_q,
                        lambda: bool(getattr(conn, "link", None) and getattr(conn.link, "connected", True)),
                        fbin=use_fbin,
                        pending=link_pending,
                        sent_out=sent_box,
                        timeout=self.HF_DATA_TIMEOUT if way == "KW" else ANSWER_WAIT,
                    )
                except Exception as exc:          # nie den Server-Thread verlieren
                    ok, err = False, f"error {exc}"
                if ok:
                    slog("imgsync server: %s %s sent (%d B, %.0f s)",
                         peer, key[:16], len(payload), time.time() - t0)
                    if key == "list" and head_ids:
                        for hid in head_ids:
                            self.image_store.record_sync_event(hid, peer, "header", way=way)
                    elif key.startswith("img:"):
                        self.image_store.record_sync_event(
                            key[4:], peer, "complete", way=way, detail=f"{len(payload)} B"
                        )
                else:
                    slog("imgsync server: %s %s NOT delivered: %s (%d B, %.0f s)",
                         peer, key[:16], err, len(payload), time.time() - t0)
                    if key.startswith("img:"):
                        self.image_store.record_sync_event(
                            key[4:], peer, "aborted", way=way,
                            detail=f"{err} ({sent_box[0]}/{len(payload)} B)",
                        )
            threading.Thread(target=run, name=f"img-tx-{key[:12]}", daemon=True).start()

        def list_payload(since: float, limit: int, what: str, *, include_thumbs: bool = True) -> tuple[bytes, list[str]]:
            data = self.image_store.export_sync(
                since, limit=limit, include_thumbs=include_thumbs and way != "KW")
            heads = data.get("headers") or []
            ids = ", ".join(str(h.get("id", ""))[:12] for h in heads[:10])
            more = f" +{len(heads) - 10}" if len(heads) > 10 else ""
            slog("imgsync server: %s %s since=%s limit=%d -> %d entries (%s%s), %d tombstones",
                 peer, what, time.strftime("%d.%m. %H:%M", time.localtime(since)) if since else "0",
                 limit, len(heads), ids or "-", more, len(data.get("tombstones") or []))
            return boxsync.pack_json(data), [str(h.get("id", "")) for h in heads if h.get("id")]

        if sub == "RESUME" and len(words) >= 3:
            if words[2] != "0":
                slog("imgsync server: %s resumes %s at %s", peer, words[1][:16], words[2])
            conn._img_resume_q.put((words[1], int(words[2])))
            return

        if sub == "ACK" and len(words) >= 3:
            if words[2].upper() != "OK":
                slog("imgsync server: %s refused %s: %s", peer, words[1][:16], " ".join(words[2:]))
            conn._img_ack_q.put((words[1], words[2].upper() == "OK", " ".join(words[3:])))
            return

        if sub == "CHECK":
            client_digest = words[1] if len(words) >= 2 else ""
            since = float(words[2]) if len(words) >= 3 else 0.0
            limit = int(words[3]) if len(words) >= 4 else 0
            no_thumb = "nothumb" in [w.lower() for w in words[1:]]
            if client_digest and client_digest == self.image_store.sync_digest():
                slog("imgsync server: %s check - no changes", peer)
                conn.link.send(b"GNOS/1 IMGSYNC NOOP\n")
                return
            payload, head_ids = list_payload(since, limit, "check", include_thumbs=not no_thumb)
            start_tx("list", payload, head_ids=head_ids)
            return

        if sub == "DELTA":
            if "imgdelta" not in (getattr(conn, "peer_caps", set()) or set()):
                conn.link.send(b"GNOS/1 IMGSYNC ERR unsupported\n")
                return
            try:
                cursor = max(0, int(words[1])) if len(words) >= 2 else 0
            except ValueError:
                conn.link.send(b"GNOS/1 IMGSYNC ERR invalid_cursor\n")
                return
            current_cursor = self.image_store.radio_seq
            if cursor > current_cursor:
                # Serverseitiger Ruecksprung/Neuaufbau: Delta-Cursor verwerfen
                # und den aktiven Bestand einmal kompakt neu anbieten.
                cursor = 0
            headers = self.image_store.export_radio_delta(cursor)
            tombstones = self.image_store.export_radio_tombstones(cursor)
            if not headers and not tombstones:
                slog("imgsync server: %s delta - no new images (cursor=%d)", peer, current_cursor)
                conn.link.send(f"GNOS/1 IMGSYNC NOOP {current_cursor}\n".encode("ascii"))
                return
            payload = boxsync.pack_json({
                "headers": headers,
                "tombstones": tombstones,
                "digest": self.image_store.sync_digest(),
                "cursor": current_cursor,
            })
            slog("imgsync server: %s delta cursor=%d -> %d new image(s), %d B",
                 peer, cursor, len(headers), len(payload))
            start_tx("list", payload, head_ids=[str(h.get("id", "")) for h in headers])
            return

        if sub == "LIST":
            since = float(words[1]) if len(words) >= 2 else 0.0
            limit = int(words[2]) if len(words) >= 3 else 0
            no_thumb = "nothumb" in [w.lower() for w in words[1:]]
            payload, head_ids = list_payload(since, limit, "list", include_thumbs=not no_thumb)
            start_tx("list", payload, head_ids=head_ids)
            return

        if sub == "GET" and len(words) >= 2:
            iid = _clean_id(words[1])
            if way == "KW":
                slog("imgsync server: %s requests %s - refused on HF", peer, (iid or words[1])[:12])
                conn.link.send(b"GNOS/1 IMGSYNC ERR no_media_on_hf\n")
                return
            body_b, _mime = self.image_store.get_body_bytes(iid) if iid else (None, "")
            if body_b is None:
                slog("imgsync server: %s requests %s - not found", peer, (iid or words[1])[:12])
                conn.link.send(b"GNOS/1 IMGSYNC ERR not_found\n")
                return
            slog("imgsync server: %s requests %s (%d B)", peer, iid[:12], len(body_b))
            start_tx(f"img:{iid}", body_b)
            return

        if sub == "BUNDLE" and len(words) >= 4:
            parsed = _parse_img_bundle(words[1], words[2], words[3])
            if parsed is None or (way == "KW" and parsed[0].startswith("img:")):
                conn.link.send(
                    f"GNOS/1 IMGSYNC ACK {words[1]} ERR bundle refused\n".encode("ascii"))
                return
            key, total, sha = parsed
            tmp_dir = self.image_store.root / "tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            if getattr(conn, "_img_rx", None) is not None:
                conn._img_rx.close()
            try:
                rec = boxsync._BundleReceiver(tmp_dir, key, total, sha, peer=getattr(conn, "call", ""))
            except ValueError:
                conn.link.send(
                    f"GNOS/1 IMGSYNC ACK {key} ERR bundle refused\n".encode("ascii"))
                return
            conn._img_rx = rec
            conn.link.send(f"GNOS/1 IMGSYNC RESUME {key} {rec.received}\n".encode("ascii"))
            return

        if sub == "CHUNK" and len(words) >= 4 and getattr(conn, "_img_rx", None) is not None:
            if words[1] == conn._img_rx.key:
                try:
                    conn._img_rx.write_chunk(int(words[2]), boxsync._b64d(words[3]))
                except (ValueError, TypeError):
                    pass
            return

        if sub == "BEND" and len(words) >= 2 and getattr(conn, "_img_rx", None) is not None:
            key = words[1]
            if key == conn._img_rx.key:
                ok, result = conn._img_rx.finish()
                conn._img_rx = None
                if not ok:
                    slog("imgsync server: %s upload %s failed: %s", peer, key[:16], result)
                    conn.link.send(f"GNOS/1 IMGSYNC ERR {result}\n".encode("ascii"))
                    return
                if key == "push":
                    obj = boxsync.unpack_json(result)
                    peer_base = _base_call(peer)
                    now = time.time()
                    max_age = self.image_store.retention_days * 86400.0
                    expired: list[str] = []
                    for tb in obj.get("tombstones") or []:
                        if not isinstance(tb, dict):
                            continue
                        tid = _clean_id(tb.get("id", ""))
                        if not tid or not peer_base or peer_base == "?":
                            continue
                        try:
                            deleted_at = float(tb.get("deleted_at", now))
                        except (OverflowError, TypeError, ValueError):
                            deleted_at = now
                        if deleted_at < now - max_age:
                            # ausserhalb der Aufbewahrungsfrist: nicht annehmen,
                            # aber dem Client ausdruecklich als abgelaufen melden
                            expired.append(tid)
                            continue
                        deleted_by = str(tb.get("deleted_by") or "").strip().upper()
                        if deleted_by and _base_call(deleted_by) != peer_base:
                            continue
                        existing = self.image_store.get_image(tid)
                        if existing is not None and _base_call(existing.get("sender", "")) != peer_base:
                            continue
                        if not deleted_by:
                            tb = dict(tb, deleted_by=peer.strip().upper())
                        self.image_store.apply_tombstone(tb)
                    max_body = self.cfg.getint("images", "max_body_bytes", DEFAULT_MAX_BODY_BYTES)
                    for item in obj.get("items") or []:
                        if not isinstance(item, dict):
                            continue
                        iid = _clean_id(item.get("id", ""))
                        if iid:
                            try:
                                created = float(item.get("created", now))
                            except (OverflowError, TypeError, ValueError):
                                created = now
                            if created < now - max_age:
                                # zu alt fuer die eigene Aufbewahrung (Prune hat
                                # das Bild beim Server bereits entfernt)
                                expired.append(iid)
                                continue
                        self.image_store.apply_remote_header(item)
                        if item.get("body_b64"):
                            try:
                                bb = _b64d(item["body_b64"])
                            except Exception:
                                bb = b""
                            if 0 < len(bb) <= max_body:
                                if self.image_store.store_body(item.get("id", ""), bb):
                                    self.image_store.record_sync_event(
                                        item.get("id", ""), peer, "complete", way=way, detail=f"{len(bb)} B"
                                    )
                    expired = sorted(set(expired))
                    slog("imgsync server: %s pushed %d entries (%s), %d tombstones%s", peer,
                         len(obj.get("items") or []),
                         ", ".join(str(i.get("id", ""))[:12] for i in (obj.get("items") or [])[:10]) or "-",
                         len(obj.get("tombstones") or []),
                         f", {len(expired)} expired" if expired else "")
                    ack = "GNOS/1 IMGSYNC ACK push OK"
                    if expired:
                        ack += " expired=" + ",".join(expired)
                    conn.link.send((ack + "\n").encode("ascii"))
                elif key.startswith("img:"):
                    iid = _clean_id(key[4:])
                    max_body = self.cfg.getint("images", "max_body_bytes", DEFAULT_MAX_BODY_BYTES)
                    if iid and 0 < len(result) <= max_body and self.image_store.store_body(iid, result):
                        self.image_store.record_sync_event(
                            iid, peer, "complete", way=way, detail=f"{len(result)} B"
                        )
                        slog("imgsync server: %s uploaded body %s (%d B)", peer, iid[:12], len(result))
                        conn.link.send(f"GNOS/1 IMGSYNC ACK {key} OK\n".encode("ascii"))
                    else:
                        conn.link.send(f"GNOS/1 IMGSYNC ACK {key} ERR invalid_body\n".encode("ascii"))

    def _get_fetch_lock(self) -> threading.Lock:
        lock = getattr(self, "_img_fetch_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._img_fetch_lock = lock
        return lock

    def _get_fetch_active(self) -> set[str]:
        active = getattr(self, "_img_fetch_active", None)
        if active is None:
            active = set()
            self._img_fetch_active = active
        return active

    def start_image_fetch(self, img_id: str) -> tuple[str, str]:
        """Prueft ID, Vorhandensein und laufenden Job vor dem Threadstart."""
        iid = _clean_id(img_id)
        if not iid:
            return "rejected", "invalid_id"
        store = getattr(self, "image_store", None)
        if store is None:
            return "rejected", "store_unavailable"
        lock = self._get_fetch_lock()
        active = self._get_fetch_active()
        with lock:
            if store.get_image(iid) is None:
                return "rejected", "not_found"
            body, _ = store.get_body_bytes(iid)
            if body is not None:
                return "already_present", "already_present"
            if iid in active:
                return "already_running", "already_running"
            active.add(iid)
        try:
            threading.Thread(
                target=self.fetch_image_body_now,
                args=(iid,),
                kwargs={"_owned": True},
                name=f"img-fetch-{iid[:8]}",
                daemon=True,
            ).start()
        except Exception:
            with lock:
                active.discard(iid)
            raise
        return "accepted", "started"

    def fetch_image_body_now(
        self, img_id: str, *, _allow_retry: bool = True, _owned: bool = False
    ) -> tuple[bool, str]:
        """Laedt einen einzelnen Bild-Rumpf per Funk/HAMNET/KW nach.

        Bei Abbruch bis zu 6 Wiederholungen (60..1800 s, mit Byte-Offset-RESUME);
        danach oder bei manuellem Abbruch erst wieder auf erneuten Klick.
        """
        iid = _clean_id(img_id)
        lock = self._get_fetch_lock()
        active = self._get_fetch_active()
        if not iid:
            return False, "invalid_id"
        store = getattr(self, "image_store", None)
        if store is None or store.get_image(iid) is None:
            if _owned:
                with lock:
                    active.discard(iid)
            return False, "not_found"
        body, _ = store.get_body_bytes(iid)
        if body is not None:
            if _owned:
                with lock:
                    active.discard(iid)
            return True, "already_present"
        if not _owned:
            with lock:
                if iid in active:
                    return False, "already_running"
                active.add(iid)
        handed_off = False
        try:
            ok, detail = self._imgsync_worker(fetch_only_id=iid)
            if not ok and not self._img_cancel and _allow_retry and detail not in ("cancelled", "no sync target", "no allowed port", "not_found", "invalid id", HF_NO_MEDIA):
                def _retry_loop() -> None:
                    try:
                        for attempt, delay in enumerate(FETCH_RETRY_DELAYS, 1):
                            steps = max(1, int(round(delay * 2)))
                            for _ in range(steps):
                                if self._img_cancel:
                                    return
                                time.sleep(0.5)
                            if self._img_cancel:
                                return
                            self.log.info("imgsync: retrying %s (%d/%d) after %.0fs",
                                          iid[:12], attempt, FETCH_RETRY_COUNT, delay)
                            r_ok, r_detail = self._imgsync_worker(fetch_only_id=iid)
                            if r_ok or self._img_cancel or r_detail in ("cancelled", "not_found"):
                                return
                    finally:
                        with lock:
                            active.discard(iid)
                threading.Thread(target=_retry_loop, name=f"img-retry-{iid[:8]}", daemon=True).start()
                handed_off = True
                return False, f"{detail} (retry 1/{FETCH_RETRY_COUNT} in {int(FETCH_RETRY_DELAYS[0])}s)"
            return ok, detail
        finally:
            if not handed_off:
                with lock:
                    active.discard(iid)
