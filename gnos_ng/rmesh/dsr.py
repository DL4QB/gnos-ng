"""DSR-Engine fuer das Mesh-Routing (Phase 2).

Setzt RREQ/RREP/RERR nach docs/mesh-routing-phase2-spec.md, Abschnitt 1, um:
Expanding Ring Search (ERS), Route Cache, Backoff, Rate-Limits, Linkfehler.
Code-Kommentare deutsch ohne Umlaute, Meldungen englisch. Nur Standardbibliothek,
Python >= 3.9. Alle Zeiten intern relativ (injizierbare Uhr), Zufall injizierbar.
"""

from __future__ import annotations

import heapq
import random
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Optional

from .frames import Rerr, Rrep, Rreq, encode_rerr, encode_rrep, encode_rreq

_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-(?:[0-9]|1[0-5]))?$")


def _normalize_call(call) -> str:
    """Rufzeichen GROSS, Whitespace entfernt, SSID 0 ohne Zusatz."""
    c = str(call or "").strip().upper()
    if c.endswith("-0"):
        c = c[:-2]
    return c


def _valid_call(call) -> bool:
    return bool(_CALL_RE.match(_normalize_call(call)))


def _scope_medium(medium) -> "str | None":
    """Medium fuer RERR-/Blocksperren: nur portgetrennte HAMNET-Medien
    (HAMNET:<PORT>, Kaskade) werden getrennt gesperrt; UKW/HAMNET bleiben
    wie bisher medienuebergreifend (0.47.68-Verhalten)."""
    m = (medium or "").upper()
    return m if m.startswith("HAMNET:") else None


@dataclass
class DsrConfig:
    """Konfiguration der DSR-Engine (siehe Spec Abschnitt 1)."""

    ring: tuple = (1, 3, 6, 12, 16)   # Expanding Ring Search (Hop-Grenzen je Stufe)
    max_hops: int = 16                # Stufen > max_hops entfallen
    wait_base: float = 4.0            # Wartezeit je Stufe = wait_base + wait_hop * 2 * ttl
    wait_hop: float = 1.5
    jitter: tuple = (0.5, 3.0)        # Zufallsverzoegerung vor Weiterleiten/Antworten
    seen_ttl: float = 300.0           # RREQ-Duplikatcache (orig, rid)
    seen_max: int = 2000
    backoff_min: float = 60.0         # nach gescheiterter Suche, verdoppelt je Fehlschlag
    backoff_max: float = 900.0
    rate_per_min: int = 6             # selbst ausgesandte RREQ (alle Stufen) je Minute
    forward_per_min: int = 30         # weitergeleitete RREQ je Minute
    cache_reply: bool = True          # Zwischenstation antwortet aus Route Cache
    cache_reply_min_left: float = 120.0  # Restlaufzeit der Cache-Route (s)
    block_s: float = 300.0            # Sperrdauer eines ausgefallenen Links
    rerr_ttl: int = 3
    rerr_min_interval: float = 10.0   # gleicher Linkfehler hoechstens alle ... s
    rerr_backoff_max: float = 600.0   # Wiederholungen verdoppeln bis hoechstens ... s
    rerr_rate_max: int = 6            # eigene RERR je rerr_rate_window (Sturmschutz)
    rerr_fwd_rate_max: int = 10       # weitergeleitete RERR je rerr_rate_window
    rerr_rate_window: float = 60.0
    suppress_dups: int = 2            # Weiterleiten entfaellt, wenn RREQ so oft gehoert
    result_keep: float = 600.0        # beendete Suchen so lange im Monitor behalten


@dataclass
class _Search:
    """Interner Zustand einer laufenden oder beendeten Suche."""

    target: str
    state: str                     # searching | found | failed
    step: int                      # aktueller Ring-Index
    steps: int                     # Anzahl Stufen
    stages: tuple                  # wirksame Hop-Grenzen (<= eff. max_hops)
    ttl: int                       # Hop-Grenze der aktuellen Stufe
    rid: int                       # letzte/aktuelle rid
    started: float
    next_at: float                 # Zeitpunkt der naechsten Stufe (Monotonie)
    finished: float                # Zeitpunkt des Endes (found/failed)
    reason: str
    route: Optional[tuple] = None
    rids: list = field(default_factory=list)


class DsrEngine:
    """Threadsichere DSR-Engine (RLock)."""

    def __init__(self, own, neighbors, routes, send, clock=time.monotonic,
                 rng=None, cfg=None) -> None:
        self.own = _normalize_call(own)
        self.neighbors = neighbors
        self.routes = routes
        self._send = send
        self._clock = clock
        self._rng = rng if rng is not None else random.Random()
        self.cfg = cfg if cfg is not None else DsrConfig()
        self._lock = threading.RLock()
        self._queue = []                     # heap (due, seq, key, action)
        self._queue_keys = set()             # Dedup-Schluessel in der Warteschlange
        self._seq = 0
        self._seen = OrderedDict()           # (orig, rid) -> [zeit, zaehler]
        self._rrep_seen = OrderedDict()      # (orig, rid, nh) -> zeit
        self._searches = {}                  # target -> _Search
        self._rid_to_search = {}             # rid -> _Search
        self._fail = {}                      # target -> fehlschlaege
        self._backoff = {}                   # target -> naechster erlaubter Start
        self._rerr_state = {}                # (a, b) -> [letzte Zeit, Anzahl] (Backoff)
        self._rerr_times = deque()           # eigene RERR (globales Rate-Limit)
        self._rerr_fwd_times = deque()       # weitergeleitete RERR (globales Limit)
        # zufaelliger Start: nach einem Neustart keine Kollision mit dem Duplikatcache der Nachbarn
        self._rid = self._rng.randrange(65536)
        self._tx_times = deque()             # selbst ausgesandte RREQ (Rate-Limit)
        self._fwd_times = deque()            # weitergeleitete RREQ (Rate-Limit)
        self.stats = {
            "rreq_tx": 0, "rreq_rx": 0, "rreq_fwd": 0, "rreq_dup": 0,
            "rreq_unidir": 0, "rreq_drop": 0, "rrep_tx": 0, "rrep_rx": 0,
            "rrep_fwd": 0, "rrep_drop": 0, "rerr_tx": 0, "rerr_rx": 0,
            "rerr_fwd": 0, "rerr_limited": 0, "cache_replies": 0, "searches_ok": 0,
            "searches_failed": 0, "rate_limited": 0,
        }

    # -- kleine Helfer ---------------------------------------------------
    def _now(self) -> float:
        return self._clock()

    def _wait(self, ttl) -> float:
        return self.cfg.wait_base + self.cfg.wait_hop * 2.0 * float(ttl)

    def _jitter(self) -> float:
        return self._rng.uniform(self.cfg.jitter[0], self.cfg.jitter[1])

    def _new_rid(self) -> int:
        rid = self._rid
        self._rid = (self._rid + 1) % 65536
        return rid

    def _issue_rid(self, search: _Search) -> int:
        rid = self._new_rid()
        search.rids.append(rid)
        self._rid_to_search[rid] = search
        return rid

    def _prune_window(self, window, now) -> None:
        while window and now - window[0] > 60.0:
            window.popleft()

    # -- Warteschlange ---------------------------------------------------
    def _push(self, due, key, action) -> None:
        if key in self._queue_keys:
            return
        self._seq += 1
        heapq.heappush(self._queue, (due, self._seq, key, action))
        self._queue_keys.add(key)

    def _enqueue_rreq_fwd(self, orig, rid, target, ttl, path, now) -> None:
        key = f"rreq:{orig}:{rid}"
        self._push(now + self._jitter(), key,
                   ("rreq_fwd", orig, rid, target, ttl, path))

    def _enqueue_rrep(self, nh, orig, rid, path, flags, port, now, stat) -> None:
        key = f"rrep:{orig}:{rid}:{nh}"
        self._push(now + self._jitter(), key,
                   ("rrep", nh, orig, rid, path, flags, port, stat))

    def _enqueue_rerr_fwd(self, ttl, a, b, now, medium=None) -> None:
        key = f"rerr:{a}:{b}:{medium or ''}"
        self._push(now + self._jitter(), key, ("rerr", ttl, a, b, medium))

    def _process_queue(self, now) -> None:
        while self._queue and self._queue[0][0] <= now:
            _, _, key, action = heapq.heappop(self._queue)
            self._queue_keys.discard(key)
            kind = action[0]
            if kind == "rreq_fwd":
                _, orig, rid, target, ttl, path = action
                entry = self._seen.get((orig, rid))
                cnt = entry[1] if entry is not None else 0
                if cnt >= self.cfg.suppress_dups:
                    continue  # passiv bestaetigt: Weiterleiten entfaellt
                self._send_rreq(orig, rid, target, ttl, path)
                self.stats["rreq_fwd"] += 1
            elif kind == "rrep":
                _, nh, orig, rid, path, flags, port, stat = action
                self._send_rrep(nh, orig, rid, path, flags, port)
                self.stats[stat] += 1
            elif kind == "rerr":
                _, ttl, a, b = action[:4]
                self._send_rerr(ttl, a, b)
                self.stats["rerr_fwd"] += 1

    # -- Senden (nie mit Verzoegerung, Fehler geschluckt) -----------------
    def _send_rreq(self, orig, rid, target, ttl, path) -> None:
        try:
            text = encode_rreq(Rreq(orig, rid, target, ttl, path))
        except (ValueError, TypeError):
            return
        self._call_send(text, None)

    def _send_rrep(self, nh, orig, rid, path, flags, port) -> None:
        try:
            text = encode_rrep(Rrep(nh, orig, rid, path, flags))
        except (ValueError, TypeError):
            return
        self._call_send(text, port)

    def _send_rerr(self, ttl, a, b) -> None:
        try:
            text = encode_rerr(Rerr(ttl, a, b))
        except (ValueError, TypeError):
            return
        self._call_send(text, None)

    def _call_send(self, text, port) -> None:
        try:
            self._send(text, port)
        except Exception:
            pass

    # -- Suche -----------------------------------------------------------
    def start_search(self, target, max_hops=None, reason="manual") -> dict:
        target = _normalize_call(target)
        now = self._now()
        with self._lock:
            if not _valid_call(target) or target == self.own:
                return {"state": "error", "error": "invalid target"}
            best = self.routes.best_any(target)
            if best is not None:
                return {"state": "cached", "route": list(best.path)}
            running = self._searches.get(target)
            if running is not None and running.state == "searching":
                return self._search_dict(running, now)
            nxt = self._backoff.get(target)
            if nxt is not None and now < nxt and reason not in ("manual", "failover"):
                return {"state": "backoff", "retry_in": max(0.0, nxt - now)}
            self._prune_window(self._tx_times, now)
            if len(self._tx_times) >= self.cfg.rate_per_min:
                self.stats["rate_limited"] += 1
                return {"state": "rate_limited"}
            eff = self.cfg.max_hops
            if max_hops is not None:
                try:
                    eff = int(max_hops)
                except (TypeError, ValueError):
                    eff = self.cfg.max_hops
            stages = tuple(t for t in self.cfg.ring if t <= eff)
            if not stages:
                return {"state": "error", "error": "max_hops too small"}
            # Failover: die nahe Stufe 1 ueberspringen (der alte Nachbar ist
            # ohnehin weg), wenn eine Stufe >= 3 existiert.
            if reason == "failover":
                upper = tuple(t for t in stages if t >= 3)
                if upper:
                    stages = upper
            self._drop_search(target)
            search = _Search(target=target, state="searching", step=0,
                             steps=len(stages), stages=stages, ttl=stages[0],
                             rid=0, started=now, next_at=0.0, finished=0.0,
                             reason=reason)
            self._searches[target] = search
            self._originate(search, now)
            return self._search_dict(search, now)

    def _originate(self, search: _Search, now) -> None:
        search.rid = self._issue_rid(search)
        search.ttl = search.stages[search.step]
        search.next_at = now + self._wait(search.ttl)
        self._prune_window(self._tx_times, now)
        self._tx_times.append(now)
        self._send_rreq(self.own, search.rid, search.target, search.ttl, ())
        self.stats["rreq_tx"] += 1

    def _drop_search(self, target) -> None:
        search = self._searches.pop(target, None)
        if search is not None:
            for rid in search.rids:
                self._rid_to_search.pop(rid, None)

    def _finish_found(self, search: _Search, path, now) -> None:
        if search.state != "searching":
            return
        search.state = "found"
        search.route = tuple(path)
        search.finished = now
        search.next_at = 0.0
        self._fail.pop(search.target, None)
        self._backoff.pop(search.target, None)
        self.stats["searches_ok"] += 1

    def _finish_failed(self, search: _Search, now) -> None:
        if search.state != "searching":
            return
        search.state = "failed"
        search.finished = now
        search.next_at = 0.0
        fail = self._fail.get(search.target, 0) + 1
        self._fail[search.target] = fail
        delay = min(self.cfg.backoff_min * (2.0 ** (fail - 1)),
                    self.cfg.backoff_max)
        self._backoff[search.target] = now + delay
        self.stats["searches_failed"] += 1

    def _advance_searches(self, now) -> None:
        for search in list(self._searches.values()):
            if search.state != "searching" or now < search.next_at:
                continue
            best = self.routes.best_any(search.target)
            if best is not None:
                self._finish_found(search, best.path, now)
                continue
            if search.step + 1 < search.steps:
                search.step += 1
                self._originate(search, now)
            else:
                self._finish_failed(search, now)

    def _prune_finished(self, now) -> None:
        for target in list(self._searches):
            search = self._searches[target]
            if search.state != "searching" and \
                    now - search.finished >= self.cfg.result_keep:
                self._drop_search(target)

    def _search_dict(self, search: _Search, now) -> dict:
        d = {
            "target": search.target,
            "state": search.state,
            "step": search.step,
            "steps": search.steps,
            "ttl": search.ttl,
            "rid": search.rid,
            "age": max(0.0, now - search.started),
            "next_in": 0.0,
            "retry_in": 0.0,
            "reason": search.reason,
            "route": list(search.route) if search.route is not None else None,
        }
        if search.state == "searching":
            d["next_in"] = max(0.0, search.next_at - now)
        else:
            nxt = self._backoff.get(search.target)
            if nxt is not None:
                d["retry_in"] = max(0.0, nxt - now)
        return d

    def searches(self) -> list:
        now = self._now()
        with self._lock:
            return [self._search_dict(s, now) for s in
                    sorted(self._searches.values(), key=lambda s: s.target)]

    # -- Tick ------------------------------------------------------------
    def tick(self) -> None:
        now = self._now()
        with self._lock:
            self._process_queue(now)
            self._advance_searches(now)
            self._prune_finished(now)

    # -- Empfang ---------------------------------------------------------
    def handle(self, msg, src, port, medium) -> bool:
        try:
            with self._lock:
                now = self._now()
                if isinstance(msg, Rreq):
                    self._handle_rreq(msg, src, port, medium, now)
                    return True
                if isinstance(msg, Rrep):
                    self._handle_rrep(msg, src, port, medium, now)
                    return True
                if isinstance(msg, Rerr):
                    self._handle_rerr(msg, src, port, medium, now)
                    return True
                return False
        except Exception:
            return False

    def _seen_get(self, key, now):
        entry = self._seen.get(key)
        if entry is None:
            return None
        if now - entry[0] > self.cfg.seen_ttl:
            del self._seen[key]
            return None
        return entry

    def _seen_add(self, key, now) -> None:
        if len(self._seen) >= self.cfg.seen_max:
            self._seen.popitem(last=False)
        self._seen[key] = [now, 1]

    def _handle_rreq(self, msg, src, port, medium, now) -> None:
        self.stats["rreq_rx"] += 1
        own = self.own
        orig = _normalize_call(msg.orig)
        target = _normalize_call(msg.target)
        if isinstance(msg.path, (tuple, list)):
            path = tuple(_normalize_call(c) for c in msg.path)
        else:
            path = ()
        rid = msg.rid if isinstance(msg.rid, int) else -1
        ttl = msg.ttl if isinstance(msg.ttl, int) else 0
        src = _normalize_call(src)
        # 1. eigenes Rufzeichen als Ursprung oder im Pfad
        if orig == own or own in path:
            self.stats["rreq_drop"] += 1
            return
        # 2. Absenderpruefung
        expected = path[-1] if path else orig
        if expected != src:
            self.stats["rreq_drop"] += 1
            return
        nb = self.neighbors.get(src, medium)
        if nb is None or not nb.bidir:
            self.stats["rreq_unidir"] += 1
            return
        # 3. Duplikat (orig, rid)
        key = (orig, rid)
        entry = self._seen_get(key, now)
        if entry is not None:
            entry[1] += 1
            self.stats["rreq_dup"] += 1
            return
        self._seen_add(key, now)
        # 4. Hop-Grenze
        if len(path) + 1 > self.cfg.max_hops:
            self.stats["rreq_drop"] += 1
            return
        # 5. Ziel ist eigenes Rufzeichen
        # ohne SSID im Ziel genuegt das Grundrufzeichen (entfernte Stationen kennen die SSID nicht)
        if target == own or ("-" not in target and target == own.split("-")[0]):
            self._enqueue_rrep(src, orig, rid, path + (own,), "-", port,
                               now, "rrep_tx")
            return
        # 6. Cache-Antwort
        if self.cfg.cache_reply:
            route = self.routes.best_any(target)
            if route is not None and \
                    route.expires - now >= self.cfg.cache_reply_min_left:
                forbidden = {orig} | set(path) | {own}
                if not (set(route.path) & forbidden):
                    if len(path) + 1 + len(route.path) <= self.cfg.max_hops:
                        combined = path + (own,) + tuple(route.path)
                        self._enqueue_rrep(src, orig, rid, combined, "c",
                                           port, now, "cache_replies")
                        return
        # 7. weiterleiten - nur wenn es jemanden gibt, der noch nichts davon weiss
        # (sonst Echo an den Absender, z. B. bei nur zwei Stationen)
        skip = {orig, src} | set(path)
        if ttl > 1 and not any(n.call not in skip for n in self.neighbors.bidirectional()):
            self.stats["rreq_nofwd"] = self.stats.get("rreq_nofwd", 0) + 1
        elif ttl > 1:
            self._prune_window(self._fwd_times, now)
            if len(self._fwd_times) < self.cfg.forward_per_min:
                self._fwd_times.append(now)
                self._enqueue_rreq_fwd(orig, rid, target, ttl - 1,
                                       path + (own,), now)

    def _rrep_seen_has(self, key, now) -> bool:
        ts = self._rrep_seen.get(key)
        if ts is None:
            return False
        if now - ts > self.cfg.seen_ttl:
            del self._rrep_seen[key]
            return False
        return True

    def _rrep_seen_add(self, key, now) -> None:
        if len(self._rrep_seen) >= self.cfg.seen_max:
            self._rrep_seen.popitem(last=False)
        self._rrep_seen[key] = now

    def _handle_rrep(self, msg, src, port, medium, now) -> None:
        own = self.own
        nh = _normalize_call(msg.nh)
        orig = _normalize_call(msg.orig)
        src = _normalize_call(src)
        if isinstance(msg.path, (tuple, list)):
            path = tuple(_normalize_call(c) for c in msg.path)
        else:
            path = ()
        rid = msg.rid if isinstance(msg.rid, int) else -1
        flags = msg.flags if msg.flags in ("-", "c") else "-"
        if nh != own:
            return  # nicht fuer uns, nicht zaehlen
        if orig == own:
            search = self._rid_to_search.get(rid)
            if search is None:
                self.stats["rrep_drop"] += 1
                return
            if not path or own in path or len(set(path)) != len(path):
                self.stats["rrep_drop"] += 1
                return
            nb = self.neighbors.get(path[0], medium)
            if nb is None or not nb.bidir or src != path[0]:
                self.stats["rrep_drop"] += 1
                return
            q = nb.rx_quality * (0.9 ** (len(path) - 1))
            if flags == "c":
                q *= 0.8
            self.routes.add(path, medium, "dsr", quality=q)
            self.stats["rrep_rx"] += 1
            self._finish_found(search, path, now)
            return
        # Zwischenstation
        if own not in path:
            self.stats["rrep_drop"] += 1
            return
        i = path.index(own)
        if i + 1 < len(path):
            nb = self.neighbors.get(path[i + 1], medium)
            if nb is not None and nb.bidir:
                self.routes.add(path[i + 1:], medium, "dsr")
        prev = path[i - 1] if i > 0 else orig
        nb_prev = self.neighbors.get(prev, medium)
        if nb_prev is None or not nb_prev.bidir:
            self.stats["rrep_drop"] += 1
            return
        dkey = (orig, rid, prev)
        if self._rrep_seen_has(dkey, now):
            self.stats["rrep_drop"] += 1
            return
        self._rrep_seen_add(dkey, now)
        self._enqueue_rrep(prev, orig, rid, path, flags, port, now, "rrep_fwd")

    def _rerr_allowed(self, a, b, now, medium=None) -> bool:
        """Backoff je Kante: 1. Meldung sofort, dann rerr_min_interval, verdoppelt
        bis rerr_backoff_max (Sturmschutz).  medium (Kaskade) trennt die
        portgetrennten HAMNET-Medien."""
        st = self._rerr_state.get((a, b, medium))
        if st is None:
            return True
        last, count = st
        gap = self.cfg.rerr_min_interval * (2 ** min(max(count - 1, 0), 10))
        gap = min(gap, max(self.cfg.rerr_backoff_max, self.cfg.rerr_min_interval))
        return now - last >= gap

    def _rerr_note(self, a, b, now, medium=None) -> None:
        st = self._rerr_state.get((a, b, medium))
        if st is None:
            self._rerr_state[(a, b, medium)] = [now, 1]
        else:
            st[0] = now
            st[1] = min(st[1] + 1, 30)

    def _rerr_window_ok(self, times, limit, now) -> bool:
        while times and now - times[0] > self.cfg.rerr_rate_window:
            times.popleft()
        return len(times) < max(1, int(limit))

    def link_up(self, a, b, medium=None) -> None:
        """Link lebt wieder (HELLO/Verbindung): RERR-Backoff der Kante zuruecksetzen."""
        a = _normalize_call(a)
        b = _normalize_call(b)
        medium = _scope_medium(medium)
        with self._lock:
            self._rerr_state.pop((a, b, medium), None)

    def _handle_rerr(self, msg, src, port, medium, now) -> None:
        a = _normalize_call(msg.a)
        b = _normalize_call(msg.b)
        # Ein RERR-Frame traegt kein Medium.  Deshalb gilt er fuer die Kante
        # (a, b) mediumuebergreifend (Sperre, Backoff, Weiterleitung wie
        # bisher); nur lokale Linkausfaelle (link_failed) sind portgenau.
        med = None
        ttl = msg.ttl if isinstance(msg.ttl, int) else 0
        if not _valid_call(a) or not _valid_call(b) or a == b:
            return
        if not self._rerr_allowed(a, b, now, med):
            return
        n = self.routes.block_link(a, b, self.cfg.block_s, med)
        self.stats["rerr_rx"] += 1
        if a == self.own:
            return      # eigene Meldung kommt zurueck: nicht noch einmal weiterreichen
        if n > 0 and ttl > 1:
            if not self._rerr_window_ok(self._rerr_fwd_times,
                                        self.cfg.rerr_fwd_rate_max, now):
                self.stats["rerr_limited"] += 1
                return
            self._rerr_note(a, b, now, med)
            self._rerr_fwd_times.append(now)
            self._enqueue_rerr_fwd(ttl - 1, a, b, now, med)

    # -- Linkfehler ------------------------------------------------------
    def link_failed(self, a, b, medium=None) -> None:
        a = _normalize_call(a)
        b = _normalize_call(b)
        med = _scope_medium(medium)
        now = self._now()
        with self._lock:
            if not _valid_call(a) or not _valid_call(b) or a == b:
                return
            self.routes.block_link(a, b, self.cfg.block_s, med)
            if not self._rerr_allowed(a, b, now, med):
                return
            if not self._rerr_window_ok(self._rerr_times, self.cfg.rerr_rate_max, now):
                self.stats["rerr_limited"] += 1
                return
            self._rerr_note(a, b, now, med)
            self._rerr_times.append(now)
            self._send_rerr(self.cfg.rerr_ttl, a, b)
            self.stats["rerr_tx"] += 1
