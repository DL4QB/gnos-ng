"""Broadcast-Abgleich mit der Mailbox des Servers (z. B. DL4QB-10).

Eine Station, die nicht immer laeuft, verpasst Broadcasts.  Beim
Programmstart fragt sie deshalb (hoechstens zweimal) die Mailbox des
Servers nach den Broadcasts der letzten 24 h und ergaenzt ihr eigenes
Broadcast-Fenster.  Vorhandene Eintraege werden nie ueberschrieben oder
geloescht, Doppelte nie eingefuegt.

Protokoll (nur zu Mailboxen mit ``caps=...,bcsync`` im HELLO):

    Client: GNOS/1 HELLO <call> <host> caps=zlib,bcsync
    Server: GNOS/1 HELLO <call> mailbox caps=...,bcsync
    Client: GNOS/1 BCSYNC GET <since-unixzeit>
    Server: GNOS/1 BCSYNC PART <i> <n> <base64>   (i = 1..n)
    Server: GNOS/1 BCSYNC END <n> <anzahl>
    Client: GNOS/1 BCSYNC OK <neu>   (danach trennt der Client)

Die Nutzlast ist eine zlib-komprimierte JSON-Liste aus
``{"ts", "call", "text", "rep"}``.
"""
from __future__ import annotations

import base64
import json
import random
import threading
import time
import zlib
from typing import Iterable, Optional

from .config import is_valid_callsign

SYNC_HOURS = 24            # so weit zurueck wird gefragt
PRIO_TTL = 8 * 3600.0      # s: Prio-Rundruf bleibt 8 Stunden gueltig
TOLERANCE = 600.0          # s: gleicher Broadcast trotz abweichender Uhrzeit
MAX_KEEP = 300             # Eintraege im Broadcast-Fenster (vorher 100)
MAX_ITEMS = 500            # hoechstens so viele Eintraege je Antwort
MAX_TEXT = 300             # Zeichen je Broadcast (wie beim Empfang)
PART_CHARS = 1200          # base64-Zeichen je Zeile (Zeilenlimit 8192 Byte)
MAX_PARTS = 200
MAX_UNPACKED = 1024 * 1024  # hoechstens so gross ist die entpackte Antwort
FIRST_DELAY = 60.0         # s Mindestverzoegerung nach Programmstart (seit 0.47.29, vorher 20 min)
FIRST_DELAY_JITTER = 120.0  # s zusaetzliche Zufallsstreuung (vorher 10 min)
SECOND_DELAY = 300.0       # s bis zum zweiten Versuch
RETRY_DELAYS = (SECOND_DELAY, 900.0, 1800.0, 3600.0)  # s Wartezeit nach Fehlversuchen (insg. 5 Versuche)
BUSY_DELAY = 60.0          # s: Funk belegt -> zaehlt nicht als Versuch
MAX_BUSY = 30              # so oft wird hoechstens verschoben
MHEARD_AGE = 7 * 86400.0   # Server muss in 7 Tagen gehoert worden sein
ANSWER_WAIT = 300.0        # s Funkstille, bis der Abgleich aufgibt
SYNC_MARK = "↺"       # nachgeholt


def _base(call: str) -> str:
    return (call or "").strip().upper().split("-")[0]


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def prio_expired(entry: dict, now: Optional[float] = None) -> bool:
    """True, wenn ein Prio-Rundruf aelter als ``PRIO_TTL`` (8 h) ist."""
    if not isinstance(entry, dict):
        return False
    is_prio = (bool(entry.get("prio"))
               or str(entry.get("text", "")).strip().upper().startswith("[PRIO] "))
    if not is_prio:
        return False
    now = time.time() if now is None else now
    try:
        ts = float(entry.get("ts") or 0.0)
    except (TypeError, ValueError):
        return False
    return (now - ts) >= PRIO_TTL


def export_entries(entries: Iterable[dict], since: float,
                   now: Optional[float] = None) -> list[dict]:
    """Broadcasts ab ``since`` fuer die Antwort des Servers."""
    now = time.time() if now is None else now
    out = []
    for e in entries:
        ts = float(e.get("ts") or 0.0)
        if ts < since:
            continue
        if prio_expired(e, now):
            continue
        out.append({"ts": round(ts, 1), "call": str(e.get("call", "")),
                    "text": str(e.get("text", "")),
                    "rep": bool(e.get("rep", False)),
                    "prio": bool(e.get("prio", False)),
                    "uv": bool(e.get("uv", False))})
    return out[-MAX_ITEMS:]


HF_ITEMS = 2               # Rundrufe je Abgleich ueber Kurzwelle
HF_HELLO_WAIT = 180.0


def is_mercury_port(port) -> bool:
    eff = (getattr(port, "effective_modem", "") or "").lower()
    link_mode = (getattr(port, "link_mode", "") or "").lower()
    return eff == "mercury" or link_mode == "mercury"


def hf_fallback(app) -> list:
    """Nie gehoert: den Server auf Kurzwelle trotzdem anrufen (wie bei Mail)."""
    return [p for p in getattr(app, "ports", {}).values()
            if getattr(p, "running", False) and is_mercury_port(p)]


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
    """Eintraege von aussen pruefen und begrenzen."""
    now = time.time() if now is None else now
    out = []
    for item in items[:MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        try:
            ts = float(item.get("ts") or 0.0)
        except (TypeError, ValueError):
            continue
        call = str(item.get("call", "")).strip().upper()[:12]
        text = "".join(ch for ch in str(item.get("text", ""))
                       if ch.isprintable()).strip()[:MAX_TEXT]
        if (not text or not is_valid_callsign(call)
                or ts < since - TOLERANCE or ts > now + TOLERANCE):
            continue
        prio = bool(item.get("prio", False))
        if prio and ts < now - PRIO_TTL:
            continue                    # abgelaufener Prio-Rundruf
        out.append({"ts": ts, "call": call, "text": text,
                    "rep": bool(item.get("rep", False)),
                    "prio": prio,
                    "uv": bool(item.get("uv", False))})
    out.sort(key=lambda e: e["ts"])
    return out


def merge(local: Iterable[dict], remote: list[dict],
          tolerance: float = TOLERANCE,
          now: Optional[float] = None) -> list[dict]:
    """Die Eintraege aus ``remote``, die lokal fehlen.

    Gleich ist: gleiches Grundrufzeichen, gleicher Text, Zeitabstand
    hoechstens ``tolerance``.  Gezaehlt wird paarweise: steht derselbe Text
    beim Server zweimal und lokal einmal, fehlt genau einer.
    """
    pool: dict[tuple, list[float]] = {}
    for e in local:
        key = (_base(e.get("call", "")), _norm(e.get("text", "")))
        pool.setdefault(key, []).append(float(e.get("ts") or 0.0))
    missing = []
    now = time.time() if now is None else now
    for r in remote:
        if prio_expired(r, now):
            continue
        key = (_base(r["call"]), _norm(r["text"]))
        times = pool.get(key) or []
        best = None
        for i, ts in enumerate(times):
            gap = abs(ts - r["ts"])
            if gap <= tolerance and (best is None or gap < abs(times[best] - r["ts"])):
                best = i
        if best is not None:
            times.pop(best)             # dieser lokale Eintrag ist vergeben
            continue
        missing.append(r)
    return missing


class BroadcastSyncMixin:
    """Abgleich des Broadcast-Fensters mit der Mailbox des Servers."""

    # -- Server (Mailbox) ----------------------------------------------
    def bcsync_export(self, since: float) -> list[dict]:
        with self._bc_lock:
            return export_entries(list(self.broadcasts), since)

    def _prune_broadcasts(self, now: Optional[float] = None) -> int:
        """Abgelaufene Prio-Rundrufe (aelter als 8 h) entfernen."""
        now = time.time() if now is None else now
        removed = 0
        with self._bc_lock:
            keep = []
            for b in self.broadcasts:
                if prio_expired(b, now):
                    removed += 1
                else:
                    keep.append(b)
            if removed:
                self.broadcasts.clear()
                self.broadcasts.extend(keep)
        if removed:
            self._rebuild_broadcasts()
            self._save_broadcasts()
        return removed

    # -- Client --------------------------------------------------------
    def _bcsync_setup(self) -> None:
        self._bc_next = time.time() + random.uniform(
            FIRST_DELAY, FIRST_DELAY + FIRST_DELAY_JITTER)
        self._bc_tries = 0
        self._bc_busy = 0
        self._bc_thread: Optional[threading.Thread] = None
        self._bc_rx: Optional[dict] = None
        self._bc_where = None

    def _bcsync_target(self) -> str:
        """Mailbox des Servers: das Ziel des BBS-Syncs, sonst die Mailbox
        (``-10``) des Internet-Mail-Gateways."""
        target = self._bbs_sync_target()
        if not target:
            gw = _base(self.cfg.get("smtp", "internet_gateway", ""))
            target = f"{gw}-10" if gw else ""
        if not target or _base(target) == _base(self.cfg.base_call):
            return ""
        return target

    def _tick_bcsync(self, now: float) -> None:
        if self._bc_next is None or now < self._bc_next:
            return
        if self.simple_ui or not self._bcsync_target():
            self._bc_next = None
            return
        thread = self._bc_thread
        if thread is not None and thread.is_alive():
            return
        self._bc_next = now + 3600.0    # gesetzt vom Arbeits-Thread
        self._bc_thread = threading.Thread(target=self._bcsync_worker,
                                           name="bc-sync", daemon=True)
        self._bc_thread.start()

    def _bcsync_retry(self, ok: bool, busy: str = "") -> None:
        if busy:
            self._bc_busy += 1
            self._bc_next = (time.time() + BUSY_DELAY
                             if self._bc_busy <= MAX_BUSY else None)
            return
        idx = self._bc_tries
        self._bc_tries += 1
        if ok or idx >= len(RETRY_DELAYS):
            self._bc_next = None
        else:
            self._bc_next = time.time() + RETRY_DELAYS[idx]

    def _bcsync_worker(self) -> None:
        target = self._bcsync_target()
        ok, busy, detail = False, "", "failed"
        try:
            candidates = self._radio_candidates(target, max_age=MHEARD_AGE)
            candidates = [p for p in candidates
                          if getattr(p, "link_mode", "") == "ax25" or is_mercury_port(p)]
            candidates.sort(key=is_mercury_port)    # Kurzwelle nur als letzter Weg
            candidates = candidates or hf_fallback(self)
            if not candidates:
                self._bcsync_retry(False)
                self.log.info("bcsync: %s not heard on any port (attempt %d/%d) - skipped",
                              target, self._bc_tries, 1 + len(RETRY_DELAYS))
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
                elif is_mercury_port(port) and self._port_has_purpose(port, "chat", "box", "imgsync", "meshsync", "ping"):
                    busy = "HF busy"
                elif not self._acquire_link("bbsync"):
                    busy = "link busy"
                else:
                    try:
                        ok, detail = self._bcsync_over_port(port, target)
                    finally:
                        self._release_link("bbsync")
        except Exception as exc:
            self.log.exception("bcsync worker")
            ok, detail = False, str(exc)
        if busy:
            self.log.info("bcsync: %s - later again", busy)
            self._bcsync_retry(False, busy)
            return
        self._bcsync_retry(ok)
        if ok:
            self.log.info("bcsync with %s: %s", target, detail)
        else:
            self.log.info("bcsync with %s failed (attempt %d/%d): %s",
                          target, self._bc_tries, 1 + len(RETRY_DELAYS), detail)
            self._log_monitor("SYS", None,
                              error=f"Broadcast sync with {target} failed: {detail}")

    def _bcsync_over_port(self, port, target: str) -> tuple[bool, str]:
        self._bc_where = (port, self._ctx_slot(port))
        try:
            return self._bcsync_call(target)
        finally:
            self._bc_where = None
            self._bc_rx = None
            link = self.link
            was_up = bool(link and link.connected)
            if link is not None and not self._link_down():
                link.disconnect()
                self._wait_link_down()
                if was_up:
                    self.disconnected_event.wait(2.0)

    def _bcsync_call(self, target: str) -> tuple[bool, str]:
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
        hf = is_mercury_port(port)
        caps = "zlib,bcsync" if hf else "zlib,bcsync,mhsync"    # KW: keine MHeard-Liste
        hello = (f"GNOS/1 HELLO {self.cfg.local_call} "
                 f"{self.cfg.get('station', 'hostname')} caps={caps}\n")
        self.link.send_data(hello.encode("utf-8", "replace"))
        if not self._bcsync_wait(self._sync_hello_event.is_set, HF_HELLO_WAIT if hf else 25.0):
            return False, "no HELLO reply"
        if "bcsync" not in (self.peer_caps or set()):
            return False, "remote mailbox does not support broadcast sync"
        since = time.time() - SYNC_HOURS * 3600
        rx = {"since": since, "parts": {}, "total": 0, "done": None,
              "last": time.time()}
        self._bc_rx = rx
        self.link.send_data(f"GNOS/1 BCSYNC GET {int(since)}\n".encode())
        answer_wait = self._hf_data_timeout(ANSWER_WAIT) if hf else ANSWER_WAIT
        if not self._bcsync_wait(lambda: rx["done"] is not None, answer_wait, rx):
            return False, "no answer"
        if rx["done"] is not True:
            return False, str(rx["done"])
        try:
            items = decode_parts([rx["parts"][i] for i in range(1, rx["total"] + 1)])
        except Exception as exc:
            return False, f"bad data ({exc})"
        remote = clean_remote(items, since)
        if hf:
            remote = remote[-HF_ITEMS:]
        added = self.bcsync_merge(remote, target)
        if not hf and "mhsync" in (self.peer_caps or set()) and hasattr(self, "_mhsync_rx_fetch"):
            mh_since = time.time() - MHEARD_AGE
            mh_items = self._mhsync_rx_fetch(mh_since)
            if mh_items is not None:
                from .mheard_sync import clean_remote_mheard
                mh_remote = clean_remote_mheard(mh_items, mh_since)
                mh_added = self.mhsync_merge(mh_remote, target)
                self.link.send_data(f"GNOS/1 MHSYNC OK {mh_added}\n".encode())
        self.link.send_data(f"GNOS/1 BCSYNC OK {added}\n".encode())
        if self._bc_pending():
            self._bcsync_wait(lambda: not self._bc_pending(), 20.0)
        return True, f"{len(remote)} received, {added} new"

    def _bc_pending(self) -> int:
        pending = getattr(self.link, "pending_frames", None)
        return int(pending() or 0) if callable(pending) else 0

    def _bcsync_wait(self, done, timeout: float, rx: Optional[dict] = None) -> bool:
        """Warten, bis ``done()``; bei ``rx`` zaehlt nur die Funkstille."""
        start = time.time()
        while True:
            if done():
                return True
            if self._stop.is_set() or self.disconnected_event.is_set():
                return bool(done())
            if not (self.link and self.link.connected):
                return bool(done())
            last = rx["last"] if rx is not None else start
            if self._bc_pending():
                last = time.time()
                if rx is not None:
                    rx["last"] = last
            if time.time() - last > timeout:
                return False
            time.sleep(0.1)

    def on_bcsync(self, peer: str, arg: str) -> None:
        """``GNOS/1 BCSYNC ...`` der Mailbox an den laufenden Abgleich."""
        where, rx = self._bc_where, self._bc_rx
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
                i, n = int(parts[1]), int(parts[2])        # leerer Teil
                if 1 <= i <= n <= MAX_PARTS:
                    rx["total"] = n
                    rx["parts"][i] = ""
            elif verb == "END" and len(parts) >= 2:
                n = int(parts[1])
                if n != rx["total"] or len(rx["parts"]) != n:
                    rx["done"] = f"incomplete ({len(rx['parts'])}/{n} parts)"
                else:
                    rx["done"] = True
            elif verb == "ERR":
                rx["done"] = " ".join(parts[1:])[:80] or "refused"
        except ValueError:
            return

    def bcsync_merge(self, remote: list[dict], source: str) -> int:
        """Fehlende Broadcasts einfuegen; vorhandene bleiben unveraendert."""
        now = time.time()
        self._prune_broadcasts(now)
        with self._bc_lock:
            missing = merge(list(self.broadcasts), remote, now=now)
            if missing:
                missing = [r for r in missing
                           if not self._bcadmin_revoked(r["call"], r["text"])
                           and not self._bcadmin_deleted(r["call"], r["text"], r["ts"])]
            if missing:
                entries = list(self.broadcasts)
                for r in missing:
                    entries.append({"ts": r["ts"], "call": r["call"],
                                    "text": r["text"], "dir": "RX",
                                    "seen": self.active == 2,
                                    "rep": r["rep"],
                                    "prio": bool(r.get("prio", False)),
                                    "sync": True})
                    if r.get("uv"):
                        entries[-1]["uv"] = True
                entries.sort(key=lambda e: float(e.get("ts") or 0.0))
                self.broadcasts.clear()
                self.broadcasts.extend(entries[-MAX_KEEP:])
        if missing:
            self._rebuild_broadcasts()
            self._save_broadcasts()
            self.notify(f"{len(missing)} broadcast(s) from {source}")
        self._log_monitor("SYS", None, error=(
            f"Broadcast sync with {source}: {len(missing)} new"
            if missing else f"Broadcast sync with {source}: nothing new"))
        return len(missing)


__all__ = ["BroadcastSyncMixin", "merge", "clean_remote", "export_entries",
           "encode_parts", "decode_parts", "prio_expired", "PRIO_TTL"]
