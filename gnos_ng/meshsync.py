"""Mesh-Live-Persistenz (6 h) und Lese-Abgleich fuer Stationen ohne Knoten.

Die Eintraege des Fensters "Mesh Live" werden in ``mesh_live.json`` neben
``mailbox.db`` gespeichert (Rechte 600, atomar per Temp-Datei + os.replace,
hoechstens einmal je Minute und beim Beenden).  Behalten werden nur die
letzten 6 Stunden und hoechstens 3000 Eintraege.

Stationen ohne aktiven MeshCom-Knoten holen sich die Eintraege lesend
ueber UKW-AX.25 oder HAMNET (nie ueber Kurzwelle/Mercury) von der Mailbox
des Servers (``GNOS/1 MESHSYNC``).

Protokoll (nur zu Mailboxen mit ``caps=...,meshsync`` im HELLO):

    Client: GNOS/1 HELLO <call> <host> caps=zlib,meshsync
    Server: GNOS/1 HELLO <call> mailbox caps=...,meshsync
    Client: GNOS/1 MESHSYNC GET since=<epoch> [groups=*,262,...] [latest=<epoch>]
    Server: GNOS/1 MESHSYNC NOOP <anzahl>   (wenn kein Eintrag mit ts > latest)
       oder GNOS/1 MESHSYNC PART <i> <n> <base64>   (i = 1..n)
            GNOS/1 MESHSYNC END <n> <anzahl>
    Client: GNOS/1 MESHSYNC OK <neu>   (danach trennt der Client)
"""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import random
import re
import socket
import threading
import time
import zlib
from pathlib import Path
from typing import Iterable, Optional

RETENTION_SECONDS = 6 * 3600.0   # so lange bleibt Mesh Live lokal erhalten
SYNC_HOURS = 3                   # so weit zurueck wird abgeglichen
SYNC_SECONDS = SYNC_HOURS * 3600.0
MAX_KEEP = 3000
MAX_ITEMS = 10                   # hoechstens so viele Nachrichten je Abgleich
MAX_TEXT = 500
PART_CHARS = 1200
MAX_PARTS = 200
MAX_UNPACKED = 1024 * 1024  # hoechstens so gross ist die entpackte Antwort
TOLERANCE = 600.0          # s: gleicher Eintrag trotz abweichender Uhrzeit
FIRST_MIN = 180.0          # s: erster Abgleich nach 3 min ...
FIRST_JITTER = 180.0       # ... + Zufall 0..3 min
INTERVAL_MIN = 1800.0      # s: danach alle 30 min ...
INTERVAL_JITTER = 900.0    # ... + Zufall 0..15 min
SAVE_INTERVAL = 60.0       # s: hoechstens einmal je Minute speichern
NODE_RX_MAX_AGE = 1800.0   # s: 30 min ohne UDP-Datagramm
MHEARD_AGE = 7 * 86400.0
ANSWER_WAIT = 300.0        # s Funkstille, bis der Abgleich aufgibt
SYNC_MARK = "↺"
HF_LINES = 2               # Zeilen je Ziel ueber Kurzwelle
HF_GROUPS = ("*", "262")
HF_HELLO_WAIT = 180.0

_GROUP_RE = re.compile(r"^[A-Z0-9-]{1,9}$")


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def _base(call: str) -> str:
    return (call or "").strip().upper().split("-")[0]


def _restrict_mode(path: Path, mode: int = 0o600) -> None:
    try:
        os.chmod(path, mode)
    except (OSError, NotImplementedError):
        pass


def local_interface_ips() -> set[str]:
    """Eigene IP-Adressen ueber Standardbibliothek ermitteln."""
    ips: set[str] = {"127.0.0.1"}
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("0."):
                ips.add(ip)
    except OSError:
        pass
    for target in ("10.255.255.255", "192.0.2.1", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 1))
                ip = sock.getsockname()[0]
                if ip and not ip.startswith("0."):
                    ips.add(ip)
        except OSError:
            pass
    return ips


def is_ip_in_local_network(node_ip: str, own_ips: Optional[Iterable[str]] = None) -> bool:
    """True, wenn ``node_ip`` im Netz (/24-Fallback) einer eigenen Schnittstelle liegt."""
    raw = (node_ip or "").strip()
    if not raw:
        return False
    try:
        target = ipaddress.ip_address(raw)
    except ValueError:
        return False
    ips = local_interface_ips() if own_ips is None else set(own_ips)
    for item in ips:
        try:
            local = ipaddress.ip_address(str(item).strip())
        except ValueError:
            continue
        if local.version != target.version:
            continue
        if local.is_loopback and target.is_loopback:
            return True
        prefix = 24 if local.version == 4 else 64
        net = ipaddress.ip_network(f"{local}/{prefix}", strict=False)
        if target in net:
            return True
    return False


def mesh_node_active(app, now: Optional[float] = None,
                     own_ips: Optional[Iterable[str]] = None) -> bool:
    """True, wenn die Station einen aktiven lokalen MeshCom-Knoten hat."""
    cfg = getattr(app, "cfg", None)
    if cfg is None or not cfg.getbool("meshcom", "enabled", False):
        return False
    now = time.time() if now is None else now
    gw = getattr(app, "meshcom", None)
    if gw is not None:
        if not hasattr(gw, "rx_count"):
            return True
        if getattr(gw, "verified_reachable", False):
            return True
        rx_count = int(getattr(gw, "rx_count", 0) or 0)
        last_rx = float(getattr(gw, "last_rx_at", 0.0) or 0.0)
        if rx_count > 0 and last_rx > 0.0 and (now - last_rx) <= NODE_RX_MAX_AGE:
            return True
    node_ip = (
        (getattr(gw, "node_ip", "") if gw is not None else "")
        or cfg.get("meshcom", "node_ip", "")
        or ""
    )
    return is_ip_in_local_network(node_ip, own_ips=own_ips)


def _port_allowed_for_meshsync(port) -> bool:
    """UKW-AX.25 (Direwolf/KISS), HAMNET oder Kurzwelle (dort nur wenige Zeilen)."""
    eff = (getattr(port, "effective_modem", "") or "").lower()
    link_mode = (getattr(port, "link_mode", "") or "").lower()
    return link_mode in ("ax25", "mercury") or eff in ("hamnet", "mercury")


def _is_hf_port(port) -> bool:
    eff = (getattr(port, "effective_modem", "") or "").lower()
    link_mode = (getattr(port, "link_mode", "") or "").lower()
    return eff == "mercury" or link_mode == "mercury"


def hf_lines(items: list[dict]) -> list[dict]:
    """Kurzwelle: je die letzten ``HF_LINES`` Zeilen an ``*`` und an Gruppe 262."""
    out: list[dict] = []
    for dst in HF_GROUPS:
        rows, seen = [], set()
        for item in sorted(items, key=lambda i: float(i.get("ts") or 0.0)):
            if str(item.get("dst", "")).strip().upper() != dst:
                continue
            key = (item.get("ts"), item.get("src"), item.get("text"))
            if key not in seen:
                seen.add(key)
                rows.append(item)
        out.extend(rows[-HF_LINES:])
    out.sort(key=lambda i: float(i.get("ts") or 0.0))
    return out


def _clean_msgnum(val) -> Optional[str]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return None
    s = str(val).strip()[:32]
    return s or None


def export_entries(entries: Iterable[dict], since: float,
                   groups: Optional[Iterable[str]] = None,
                   now: Optional[float] = None) -> list[dict]:
    """Die neuesten lokalen Mesh-Live-Eintraege ab ``since`` (ohne DMs)."""
    now = time.time() if now is None else now
    cutoff = max(float(since), now - SYNC_SECONDS)
    wanted: Optional[set[str]] = None
    if groups is not None:
        gset = {str(g).strip().upper() for g in groups if str(g).strip()}
        if gset and "*" not in gset:
            wanted = gset
    out: list[dict] = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        if (e.get("origin") or "local") != "local":
            continue
        if e.get("dm"):
            continue
        ts = float(e.get("ts") or 0.0)
        if ts < cutoff or ts > now + TOLERANCE:
            continue
        dst = str(e.get("dst", "")).strip().upper()
        if not dst or (dst != "*" and not _GROUP_RE.match(dst)):
            continue
        if wanted is not None and dst not in wanted:
            continue
        item = {
            "ts": round(ts, 1),
            "src": str(e.get("src", "")).strip(),
            "dst": dst,
            "text": str(e.get("text", "")),
        }
        msgnum = _clean_msgnum(e.get("msgnum"))
        if msgnum is not None:
            item["msgnum"] = msgnum
        out.append(item)
    return out[-MAX_ITEMS:]


def encode_parts(items: list[dict]) -> list[str]:
    raw = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    data = base64.b64encode(zlib.compress(raw.encode("utf-8"), 9)).decode("ascii")
    return [data[i:i + PART_CHARS] for i in range(0, len(data), PART_CHARS)] or [""]


def decode_parts(parts: list[str]) -> list:
    raw = base64.b64decode("".join(parts))
    unzip = zlib.decompressobj()
    try:
        data = unzip.decompress(raw, MAX_UNPACKED + 1)
    except zlib.error as exc:
        raise ValueError(str(exc)) from None
    if len(data) > MAX_UNPACKED or unzip.unconsumed_tail or not unzip.eof:
        raise ValueError("payload too large or damaged")
    items = json.loads(data.decode("utf-8"))
    if not isinstance(items, list):
        raise ValueError("not a list")
    return items


def clean_remote(items: list, since: float, now: Optional[float] = None) -> list[dict]:
    """Eintraege vom Server pruefen, bereinigen und begrenzen."""
    now = time.time() if now is None else now
    cutoff = max(float(since), now - SYNC_SECONDS)
    out: list[dict] = []
    # Aeltere Server schicken mehr: die neuesten stehen hinten.
    for item in items[-MAX_ITEMS:]:
        if not isinstance(item, dict):
            continue
        try:
            ts = float(item.get("ts") or 0.0)
        except (TypeError, ValueError):
            continue
        src = "".join(ch for ch in str(item.get("src", ""))
                      if ch.isprintable()).strip().upper()[:16]
        dst = str(item.get("dst", "")).strip().upper()[:9]
        text = "".join(ch for ch in str(item.get("text", ""))
                       if ch.isprintable()).strip()[:MAX_TEXT]
        if not src or not dst or not text:
            continue
        if dst != "*" and not _GROUP_RE.match(dst):
            continue
        if ts < cutoff - TOLERANCE or ts > now + TOLERANCE:
            continue
        cleaned = {
            "ts": ts,
            "src": src,
            "dst": dst,
            "text": text,
            "msgnum": _clean_msgnum(item.get("msgnum")),
        }
        out.append(cleaned)
    out.sort(key=lambda e: e["ts"])
    return out


def merge(local: Iterable[dict], remote: list[dict],
          own_call: str = "", tolerance: float = TOLERANCE) -> list[dict]:
    """Eintraege aus ``remote``, die lokal fehlen.

    Gleich ist: gleiche MeshCom-Nachrichtennummer (falls beidseitig
    vorhanden), sonst gleicher Absender + Ziel + Text mit Zeitabstand
    hoechstens ``tolerance`` (10 min).
    """
    own_up = (own_call or "").strip().upper()
    seen_nums: set[str] = set()
    pool: dict[tuple, list[float]] = {}

    def _src_key(src: str) -> str:
        s = (src or "").strip().upper()
        if s == "ME" and own_up:
            return own_up
        return s

    for e in local:
        num = _clean_msgnum(e.get("msgnum"))
        if num is not None:
            seen_nums.add(num)
        key = (_src_key(e.get("src", "")), str(e.get("dst", "")).strip().upper(),
               _norm(e.get("text", "")))
        pool.setdefault(key, []).append(float(e.get("ts") or 0.0))

    missing: list[dict] = []
    for r in remote:
        num = _clean_msgnum(r.get("msgnum"))
        if num is not None and num in seen_nums:
            continue
        key = (_src_key(r.get("src", "")), str(r.get("dst", "")).strip().upper(),
               _norm(r.get("text", "")))
        times = pool.get(key) or []
        best = None
        for i, ts in enumerate(times):
            gap = abs(ts - r["ts"])
            if gap <= tolerance and (best is None or gap < abs(times[best] - r["ts"])):
                best = i
        if best is not None:
            times.pop(best)
            if num is not None:
                seen_nums.add(num)
            continue
        if num is not None:
            seen_nums.add(num)
        missing.append(r)
    return missing


class MeshSyncMixin:
    """Persistenz von Mesh Live (24 h) und Lese-Abgleich ohne eigenen Knoten."""

    # -- Einrichtung & Persistenz --------------------------------------
    def _meshsync_setup(self) -> None:
        self._mesh_live_lock = threading.RLock()
        self._mesh_live_path = (
            Path(self.cfg.mailbox_path).expanduser().with_name("mesh_live.json")
        )
        self._mesh_live_entries: list[dict] = []
        self._mesh_live_dirty = False
        self._mesh_live_last_save = 0.0
        self._meshsync_next: Optional[float] = (
            time.time() + FIRST_MIN + random.uniform(0.0, FIRST_JITTER)
        )
        self._meshsync_thread: Optional[threading.Thread] = None
        self._meshsync_rx: Optional[dict] = None
        self._meshsync_where = None
        self._meshsync_last_at: float = 0.0
        self._meshsync_last_result: str = ""
        self._load_mesh_live()

    def mesh_node_active(self, now: Optional[float] = None,
                         own_ips: Optional[Iterable[str]] = None) -> bool:
        """True, wenn die Station einen aktiven MeshCom-Knoten hat."""
        return mesh_node_active(self, now=now, own_ips=own_ips)

    def _prune_mesh_live_locked(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        cutoff = now - RETENTION_SECONDS
        kept = [e for e in self._mesh_live_entries if float(e.get("ts") or 0.0) >= cutoff]
        kept.sort(key=lambda e: float(e.get("ts") or 0.0))
        if len(kept) > MAX_KEEP:
            kept = kept[-MAX_KEEP:]
        self._mesh_live_entries = kept
        self._mesh_stream_entries.clear()
        for e in kept:
            self._mesh_stream_entries.append(
                (float(e["ts"]), e["src"], e["dst"], e["text"], bool(e.get("own", False)))
            )

    def _load_mesh_live(self, now: Optional[float] = None) -> None:
        if not self._mesh_live_path.is_file():
            return
        try:
            raw = self._mesh_live_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return
        if not isinstance(data, list):
            return
        now = time.time() if now is None else now
        cutoff = now - RETENTION_SECONDS
        loaded: list[dict] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                ts = float(item.get("ts") or 0.0)
            except (TypeError, ValueError):
                continue
            if ts < cutoff or ts > now + TOLERANCE:
                continue
            src = str(item.get("src", "")).strip()
            dst = str(item.get("dst", "")).strip().upper()
            text = str(item.get("text", ""))
            if not src or not dst or not text:
                continue
            origin = "sync" if item.get("origin") == "sync" else "local"
            rec = {
                "ts": ts,
                "src": src,
                "dst": dst,
                "text": text,
                "own": bool(item.get("own", False)),
                "msgnum": _clean_msgnum(item.get("msgnum")),
                "origin": origin,
            }
            loaded.append(rec)
        with self._mesh_live_lock:
            self._mesh_live_entries = loaded
            self._prune_mesh_live_locked(now=now)
        if self._mesh_live_entries:
            self._rebuild_mesh_stream()

    def _save_mesh_live(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        try:
            self._mesh_live_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._mesh_live_path.with_suffix(".json.tmp")
            with self._mesh_live_lock:
                self._prune_mesh_live_locked(now=now)
                payload = []
                for e in self._mesh_live_entries:
                    rec = {
                        "ts": round(float(e["ts"]), 3),
                        "src": e["src"],
                        "dst": e["dst"],
                        "text": e["text"],
                        "own": bool(e.get("own", False)),
                        "origin": "sync" if e.get("origin") == "sync" else "local",
                    }
                    if e.get("msgnum") is not None:
                        rec["msgnum"] = e["msgnum"]
                    payload.append(rec)
                self._mesh_live_dirty = False
                self._mesh_live_last_save = now
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            _restrict_mode(tmp, 0o600)
            os.replace(tmp, self._mesh_live_path)
            _restrict_mode(self._mesh_live_path, 0o600)
        except OSError:
            pass

    def _maybe_save_mesh_live(self, now: float) -> None:
        if self._mesh_live_dirty and (now - self._mesh_live_last_save) >= SAVE_INTERVAL:
            self._save_mesh_live(now=now)

    def _append_mesh_stream(self, ts: float, src: str, dst: str, text: str,
                            own: bool, msgnum=None, origin: str = "local") -> None:
        dst_up = (dst or "").strip().upper()
        with self._mesh_live_lock:
            self._mesh_live_entries.append({
                "ts": float(ts),
                "src": src,
                "dst": dst_up,
                "text": text,
                "own": bool(own),
                "msgnum": _clean_msgnum(msgnum),
                "origin": "sync" if origin == "sync" else "local",
            })
            if len(self._mesh_live_entries) > MAX_KEEP:
                self._mesh_live_entries = self._mesh_live_entries[-MAX_KEEP:]
            self._mesh_stream_entries.append((float(ts), src, dst_up, text, bool(own)))
            self._mesh_live_dirty = True

    def _mesh_live_has(self, src: str, dst: str, msgnum=None,
                       now: Optional[float] = None) -> bool:
        """True, wenn (src, dst, msgnum) schon in den letzten 24 h liegt.

        Ueberlebt einen Neustart, weil die Eintraege aus ``mesh_live.json``
        geladen werden und nicht nur im Speicher stehen.  Ohne msgnum immer
        False (dann greift nur der kurze Textfilter von ``_mesh_stream_dedup``).
        """
        num = _clean_msgnum(msgnum)
        if num is None:
            return False
        now = time.time() if now is None else now
        cutoff = now - RETENTION_SECONDS
        src_low = (src or "").strip().lower()
        dst_up = (dst or "").strip().upper()
        with self._mesh_live_lock:
            for e in self._mesh_live_entries:
                if float(e.get("ts") or 0.0) < cutoff:
                    continue
                if _clean_msgnum(e.get("msgnum")) != num:
                    continue
                if str(e.get("src", "")).strip().lower() != src_low:
                    continue
                if str(e.get("dst", "")).strip().upper() != dst_up:
                    continue
                return True
        return False

    # -- Server (Mailbox) ----------------------------------------------
    def meshsync_export(self, since: float,
                        groups: Optional[Iterable[str]] = None) -> Optional[list[dict]]:
        """Lokale Mesh-Live-Eintraege ab ``since`` fuer ``MESHSYNC GET``.

        Liefert ``None``, wenn MeshCom nicht aktiv ist (disabled oder
        Gateway laeuft nicht).
        """
        if (not self.cfg.getbool("meshcom", "enabled", False)
                or getattr(self, "meshcom", None) is None):
            return None
        with self._mesh_live_lock:
            return export_entries(list(self._mesh_live_entries), since, groups=groups)

    # -- Client --------------------------------------------------------
    def _meshsync_target(self) -> str:
        return self._bcsync_target()

    def _meshsync_groups(self) -> list[str]:
        """Aktive Gruppenliste fuer ``MESHSYNC GET groups=...``."""
        if self._mesh_stream_enabled and (self._mesh_stream_target or "*") == "*":
            return ["*"]
        groups: list[str] = []
        if self._mesh_stream_enabled and self._mesh_stream_target:
            groups.append(self._mesh_stream_target.strip().upper())
        mg = getattr(self, "_web_meshgroups_inst", None)
        if mg is None and hasattr(self, "_web_meshgroups"):
            try:
                mg = self._web_meshgroups()
            except Exception:
                mg = None
        if mg is not None:
            for meta in mg.metas():
                g = (meta.get("group") or "").strip().upper()
                if g and g not in groups:
                    groups.append(g)
        return groups or ["*"]

    def _schedule_next_meshsync(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self._meshsync_next = now + INTERVAL_MIN + random.uniform(0.0, INTERVAL_JITTER)

    def _tick_meshsync(self, now: float) -> None:
        self._maybe_save_mesh_live(now)
        if self._meshsync_next is None or now < self._meshsync_next:
            return
        if self.simple_ui:
            self._meshsync_next = None
            return
        if self.mesh_node_active(now=now) or not self._meshsync_target():
            self._schedule_next_meshsync(now)
            return
        thread = self._meshsync_thread
        if thread is not None and thread.is_alive():
            return
        self._meshsync_next = now + 3600.0
        self._meshsync_thread = threading.Thread(
            target=self._meshsync_worker, name="mesh-sync", daemon=True
        )
        self._meshsync_thread.start()

    def _meshsync_worker(self) -> None:
        target = self._meshsync_target()
        ok, busy, detail = False, "", "failed"
        try:
            if self.mesh_node_active() or not target:
                self._schedule_next_meshsync()
                return
            candidates = self._radio_candidates(target, max_age=MHEARD_AGE)
            candidates = [p for p in candidates if _port_allowed_for_meshsync(p)]
            candidates.sort(key=_is_hf_port)       # Kurzwelle nur als letzter Weg
            if not candidates:                     # nie gehoert: auf Kurzwelle trotzdem anrufen
                from .bcsync import hf_fallback
                candidates = hf_fallback(self)
            if not candidates:
                self.log.debug("meshsync: %s not reachable via VHF/UHF or HAMNET - skipped", target)
                self._schedule_next_meshsync()
                return
            port = candidates[0]
            thread = getattr(self, "_sync_thread", None)
            with self._reserved_slot(port) as index, self.port_context(port, index):
                if thread is not None and thread.is_alive():
                    busy = "mailbox sync active"
                elif self._slot_with(target) is not None:
                    busy = f"already connected to {target}"
                elif self._port_has_purpose(port, "smtp") or self._mail_priority_pending():
                    busy = "SMTP active" if self._port_has_purpose(port, "smtp") else "mail waiting"
                elif _is_hf_port(port) and self._port_has_purpose(port, "chat", "box", "bbsync", "imgsync", "ping"):
                    busy = "HF busy"
                elif not self._acquire_link("bbsync"):
                    busy = "link busy"
                else:
                    try:
                        ok, detail = self._meshsync_over_port(port, target)
                    finally:
                        self._release_link("bbsync")
        except Exception as exc:
            self.log.exception("meshsync worker")
            ok, detail = False, str(exc)
        self._schedule_next_meshsync()
        if busy:
            self.log.info("meshsync: %s - next regular slot", busy)
            self._meshsync_last_at = time.time()
            self._meshsync_last_result = f"skipped ({busy})"
            return
        self._meshsync_last_at = time.time()
        self._meshsync_last_result = detail
        if ok:
            self.log.info("meshsync with %s: %s", target, detail)
        else:
            self.log.info("meshsync with %s failed: %s", target, detail)

    def _meshsync_over_port(self, port, target: str) -> tuple[bool, str]:
        self._meshsync_where = (port, self._ctx_slot(port))
        try:
            return self._meshsync_call(target)
        finally:
            self._meshsync_where = None
            self._meshsync_rx = None
            link = self.link
            was_up = bool(link and link.connected)
            if link is not None and not self._link_down():
                link.disconnect()
                self._wait_link_down()
                if was_up:
                    self.disconnected_event.wait(2.0)

    def _meshsync_latest_ts(self, since: float) -> Optional[float]:
        """Groesster Server-Zeitstempel der per Sync empfangenen Eintraege im Fenster."""
        with self._mesh_live_lock:
            times = [
                float(e.get("ts") or 0.0)
                for e in self._mesh_live_entries
                if e.get("origin") == "sync" and float(e.get("ts") or 0.0) >= since
            ]
        return max(times) if times else None

    def _meshsync_call(self, target: str) -> tuple[bool, str]:
        port = self._ctx_port()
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
        hello = (f"GNOS/1 HELLO {self.cfg.local_call} "
                 f"{self.cfg.get('station', 'hostname')} caps=zlib,meshsync\n")
        self.link.send_data(hello.encode("utf-8", "replace"))
        hf = _is_hf_port(port)
        hello_wait = HF_HELLO_WAIT if hf else 25.0
        if not self._meshsync_wait(self._sync_hello_event.is_set, hello_wait):
            return False, "no HELLO reply"
        if "meshsync" not in (self.peer_caps or set()):
            return False, "remote mailbox does not support mesh sync"
        since = time.time() - SYNC_SECONDS
        groups = ",".join(HF_GROUPS if hf else self._meshsync_groups())
        latest = self._meshsync_latest_ts(since)
        rx = {"since": since, "parts": {}, "total": 0, "done": None,
              "last": time.time()}
        self._meshsync_rx = rx
        cmd = f"GNOS/1 MESHSYNC GET since={int(since)} groups={groups}"
        if latest is not None:
            cmd += f" latest={latest:.1f}"
        self.link.send_data(f"{cmd}\n".encode("ascii"))
        answer_wait = self._hf_data_timeout(ANSWER_WAIT) if hf else ANSWER_WAIT
        if not self._meshsync_wait(lambda: rx["done"] is not None, answer_wait, rx):
            return False, "no answer"
        if rx["done"] == "noop":
            self.link.send_data(b"GNOS/1 MESHSYNC OK 0\n")
            if self._meshsync_pending():
                self._meshsync_wait(lambda: not self._meshsync_pending(), 20.0)
            self._log_monitor("SYS", None, error=f"Mesh sync with {target}: nothing new")
            return True, "nothing new"
        if rx["done"] is not True:
            return False, str(rx["done"])
        try:
            items = decode_parts([rx["parts"][i] for i in range(1, rx["total"] + 1)])
        except Exception as exc:
            return False, f"bad data ({exc})"
        remote = clean_remote(items, since)
        if hf:
            remote = hf_lines(remote)
        added = self.meshsync_merge(remote, target)
        self.link.send_data(f"GNOS/1 MESHSYNC OK {added}\n".encode("ascii"))
        if self._meshsync_pending():
            self._meshsync_wait(lambda: not self._meshsync_pending(), 20.0)
        return True, f"{len(remote)} received, {added} new"

    def _meshsync_pending(self) -> int:
        pending = getattr(self.link, "pending_frames", None)
        return int(pending() or 0) if callable(pending) else 0

    def _meshsync_wait(self, done, timeout: float, rx: Optional[dict] = None) -> bool:
        start = time.time()
        while True:
            if done():
                return True
            if self._stop.is_set() or self.disconnected_event.is_set():
                return bool(done())
            if not (self.link and self.link.connected):
                return bool(done())
            last = rx["last"] if rx is not None else start
            if self._meshsync_pending():
                last = time.time()
                if rx is not None:
                    rx["last"] = last
            if time.time() - last > timeout:
                return False
            time.sleep(0.1)

    def on_meshsync(self, peer: str, arg: str) -> None:
        """``GNOS/1 MESHSYNC ...`` der Mailbox an den laufenden Abgleich."""
        where, rx = self._meshsync_where, self._meshsync_rx
        if where is None or rx is None:
            return
        port = self._ctx_port()
        if port is not where[0] or self._ctx_slot(port) != where[1]:
            return
        rx["last"] = time.time()
        from .link import SYNC_LINK_RETRY
        fn = getattr(getattr(self, "link", None), "set_sync_retry", None)
        if callable(fn):
            fn(SYNC_LINK_RETRY)
        parts = arg.split()
        if not parts:
            return
        verb = parts[0].upper()
        try:
            if verb == "PART" and len(parts) >= 4:
                i, n = int(parts[1]), int(parts[2])
                if 1 <= i <= n <= MAX_PARTS:
                    rx["total"] = n
                    rx["parts"][i] = parts[3]
            elif verb == "PART" and len(parts) == 3:
                i, n = int(parts[1]), int(parts[2])
                if 1 <= i <= n <= MAX_PARTS:
                    rx["total"] = n
                    rx["parts"][i] = ""
            elif verb == "END" and len(parts) >= 2:
                n = int(parts[1])
                if n != rx["total"] or len(rx["parts"]) != n:
                    rx["done"] = f"incomplete ({len(rx['parts'])}/{n} parts)"
                else:
                    rx["done"] = True
            elif verb == "NOOP":
                rx["done"] = "noop"
            elif verb == "ERR":
                rx["done"] = " ".join(parts[1:])[:80] or "refused"
        except ValueError:
            return

    def meshsync_merge(self, remote: list[dict], source: str) -> int:
        """Fehlende Mesh-Live-Eintraege ergaenzen; vorhandene bleiben unveraendert."""
        filtered = [r for r in remote if not self._is_stream_ignored(r.get("text", ""))]
        own_call = self.cfg.mesh_call or self.cfg.local_call
        with self._mesh_live_lock:
            missing = merge(list(self._mesh_live_entries), filtered, own_call=own_call)
            if missing:
                for r in missing:
                    self._mesh_live_entries.append({
                        "ts": float(r["ts"]),
                        "src": r["src"],
                        "dst": r["dst"],
                        "text": r["text"],
                        "own": False,
                        "msgnum": _clean_msgnum(r.get("msgnum")),
                        "origin": "sync",
                    })
                self._prune_mesh_live_locked()
                self._mesh_live_dirty = True
        if missing:
            self._rebuild_mesh_stream()
            win = self._mesh_stream_window()
            if win is not None and self._mesh_stream_enabled and win is not self.win:
                target = self._mesh_stream_target
                new_visible = sum(1 for r in missing if r["dst"] == target)
                if new_visible:
                    win.unread += new_visible
            self._save_mesh_live()
        self._log_monitor("SYS", None, error=f"Mesh sync with {source}: {len(missing)} new")
        return len(missing)

    # -- Sysop-Befehl --------------------------------------------------
    def cmd_meshsync(self, args: list[str]) -> None:
        """Zustand von MeshSync anzeigen oder Abgleich sofort starten."""
        if args and args[0].lower() == "now":
            if self.simple_ui:
                self.system("meshsync: not available in MeshCom profile", "warn")
                return
            if self.mesh_node_active():
                self.system("meshsync: own MeshCom node is active (server mode)", "info")
                return
            target = self._meshsync_target()
            if not target:
                self.system("meshsync: no sync target configured", "warn")
                return
            thread = self._meshsync_thread
            if thread is not None and thread.is_alive():
                self.system("meshsync: sync already running", "info")
                return
            self._meshsync_next = time.time()
            self.system(f"meshsync: starting sync with {target}...", "info")
            return

        if self.simple_ui:
            mode = "disabled (MeshCom profile)"
        elif self.mesh_node_active():
            mode = "server (MeshCom node active)"
        elif self._meshsync_target():
            mode = f"client (read-only sync from {self._meshsync_target()})"
        else:
            mode = "client (no sync target)"
        last_str = (
            f"{time.strftime('%H:%M:%S', time.localtime(self._meshsync_last_at))} "
            f"({self._meshsync_last_result or 'ok'})"
            if self._meshsync_last_at else "never"
        )
        if self._meshsync_next is None or self.mesh_node_active():
            next_str = "n/a"
        else:
            rem = max(0, int(self._meshsync_next - time.time()))
            next_str = f"{time.strftime('%H:%M:%S', time.localtime(self._meshsync_next))} (in {rem // 60}m {rem % 60}s)"
        with self._mesh_live_lock:
            count = len(self._mesh_live_entries)
        self.system(f"MeshSync mode : {mode}", "info")
        self.system(f"Last sync     : {last_str}", "info")
        self.system(f"Next sync     : {next_str}", "info")
        self.system(f"Stored entries: {count} (24h)", "info")


__all__ = [
    "MeshSyncMixin",
    "clean_remote",
    "decode_parts",
    "encode_parts",
    "export_entries",
    "is_ip_in_local_network",
    "local_interface_ips",
    "merge",
    "mesh_node_active",
]
