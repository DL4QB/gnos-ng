"""Routentabelle fuer das Mesh-Routing (passiv, Phase 1).

Verwaltet Pfade (Path-Vector) mit Alternativen, Sperren und Ablauf. Der Score
ist kleiner = besser. Code-Kommentare deutsch ohne Umlaute, Meldungen englisch.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, replace
from typing import Optional

_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-(?:[0-9]|1[0-5]))?$")


def _normalize_call(call: str) -> str:
    """Rufzeichen GROSS, Whitespace entfernt, SSID 0 ohne Zusatz."""
    c = str(call or "").strip().upper()
    if c.endswith("-0"):
        c = c[:-2]
    return c


def _valid_call(call: str) -> bool:
    return bool(_CALL_RE.match(_normalize_call(call)))


@dataclass(frozen=True)
class Route:
    """Eine Route; path = Stationen NACH mir inklusive Ziel."""

    dest: str
    next_hop: str
    path: tuple[str, ...]
    hops: int
    medium: str
    source: str            # direct | rip | dsr
    learned: float
    expires: float
    quality: float         # 0..1
    blocked: bool = False
    confirmed: float = 0.0  # 0 = unbekannt (Altbestand); sonst letzte Bestaetigung


class RouteTable:
    """Threadsichere Routentabelle (RLock)."""

    def __init__(self, own_call, clock=time.monotonic, max_alternatives=3,
                 max_hops=16, max_routes=500, default_ttl=700.0) -> None:
        self.own_call = _normalize_call(own_call)
        self._clock = clock
        self.max_alternatives = int(max_alternatives)
        self.max_hops = int(max_hops)
        self.max_routes = int(max_routes)
        self.default_ttl = float(default_ttl)
        self._lock = threading.RLock()
        self._routes = {}          # dest -> [Route, ...]
        self._block_links = {}     # (a, b) -> Ablauf (Monotonie)
        self._block_nodes = {}     # call -> Ablauf (Monotonie)
        self.stats = {"added": 0, "rejected": 0, "expired": 0}

    def score(self, route: Route) -> float:
        """Score einer Route; kleiner = besser."""
        age_s = max(0.0, self._clock() - route.learned)
        return route.hops * 100 + (1.0 - route.quality) * 60 + age_s / 60.0

    def _is_blocked(self, path, medium=None) -> bool:
        now = self._clock()
        for c in path:
            exp = self._block_nodes.get(c)
            if exp is not None and exp > now:
                return True
        chain = [self.own_call] + list(path)
        for a, b in zip(chain, chain[1:]):
            exp = self._block_links.get((a, b))
            if exp is not None and exp > now:
                return True
            if medium:
                exp = self._block_links.get((a, b, medium))
                if exp is not None and exp > now:
                    return True
        return False

    def _effective(self, route: Route) -> Route:
        return replace(route, blocked=self._is_blocked(route.path, route.medium))

    def _valid(self, route: Route) -> bool:
        return route.expires > self._clock()

    def refresh_via(self, next_hop: str, medium: str, ttl=None,
                    direct_only: bool = False) -> int:
        """Alle Routen ueber ``next_hop`` auf dem Medium verlaengern (0.47.19:
        waehrend einer offenen Verbindung zu diesem Nachbarn).

        ``direct_only`` (0.47.92): nur die direkte Route zum Nachbarn selbst
        (Pfadlaenge 1), keine Transit-/2-Hop-Routen.  Eine offene Verbindung
        beweist die Erreichbarkeit genau dieses Nachbarn, nicht die von
        Stationen dahinter."""
        ttl_f = float(self.default_ttl if ttl is None else ttl)
        now = self._clock()
        count = 0
        with self._lock:
            for routes in self._routes.values():
                for i, r in enumerate(routes):
                    if r.next_hop == next_hop and r.medium == medium \
                            and r.expires > now:
                        if direct_only and len(r.path) != 1:
                            continue
                        routes[i] = replace(
                            r, expires=max(r.expires, now + ttl_f),
                            confirmed=now)
                        count += 1
        return count

    def add(self, path, medium, source, quality=1.0, ttl=None) -> bool:
        """Route hinzufuegen oder auffrischen; False bei Ablehnung."""
        if ttl is None:
            ttl = self.default_ttl
        try:
            ttl_f = float(ttl)
        except (TypeError, ValueError):
            ttl_f = -1.0
        reject = ttl_f <= 0 or not path
        npath = []
        seen = set()
        if not reject:
            for c in path:
                nc = _normalize_call(c)
                if not _valid_call(nc) or nc == self.own_call or nc in seen:
                    reject = True
                    break
                seen.add(nc)
                npath.append(nc)
            if not reject and len(npath) > self.max_hops:
                reject = True
        if reject:
            with self._lock:
                self.stats["rejected"] += 1
            return False
        try:
            quality = min(1.0, max(0.0, float(quality)))
        except (TypeError, ValueError):
            quality = 1.0
        now = self._clock()
        with self._lock:
            dest = npath[-1]
            routes = self._routes.get(dest)
            if routes is not None:
                # Gleicher (dest, path, medium): auffrischen (je Medium eine Route)
                for i, r in enumerate(routes):
                    if r.path == tuple(npath) and r.medium == medium:
                        # 0.47.92: neue Ankuendigung setzt den Ablauf auf den
                        # aktuellen TTL-Wert (verkuerzt auch Altbestand mit
                        # frueherer langer 3.5x-Laufzeit).
                        routes[i] = replace(
                            r, expires=now + ttl_f,
                            quality=quality, confirmed=now)
                        self.stats["added"] += 1
                        return True
            new_route = Route(dest=dest, next_hop=npath[0], path=tuple(npath),
                              hops=len(npath), medium=medium, source=source,
                              learned=now, expires=now + ttl_f, quality=quality,
                              confirmed=now)
            if routes is None:
                routes = []
            elif len(routes) >= self.max_alternatives:
                worst = max(routes, key=self.score)
                if self.score(new_route) < self.score(worst):
                    routes.remove(worst)
                else:
                    self.stats["rejected"] += 1
                    return False
            routes.append(new_route)
            self._routes[dest] = routes
            self.stats["added"] += 1
            self._enforce_max_routes()
            return True

    def _enforce_max_routes(self) -> None:
        """Gesamtzahl auf max_routes begrenzen (schlechteste/aelteste raus)."""
        while True:
            total = sum(len(v) for v in self._routes.values())
            if total <= self.max_routes:
                return
            worst = None
            worst_dest = None
            for dest, routes in self._routes.items():
                for r in routes:
                    if worst is None or self.score(r) > self.score(worst) or (
                            self.score(r) == self.score(worst)
                            and r.learned < worst.learned):
                        worst = r
                        worst_dest = dest
            if worst is None or worst_dest is None:
                return
            self._routes[worst_dest].remove(worst)
            if not self._routes[worst_dest]:
                del self._routes[worst_dest]

    def best(self, dest) -> Optional[Route]:
        """Beste (nicht blockierte, gueltige) Route zum Ziel."""
        dest = _normalize_call(dest)
        with self._lock:
            routes = [r for r in self._routes.get(dest, [])
                      if self._valid(r) and not self._is_blocked(r.path, r.medium)]
            if not routes:
                return None
            return min(routes, key=self.score)

    def best_any(self, dest) -> Optional[Route]:
        """Wie ``best``; ohne SSID zaehlt jede SSID des Grundrufzeichens."""
        dest = _normalize_call(dest)
        if "-" in dest:
            return self.best(dest)
        with self._lock:
            routes = [r for lst in self._routes.values() for r in lst
                      if r.dest.split("-")[0] == dest and self._valid(r)
                      and not self._is_blocked(r.path, r.medium)]
            return min(routes, key=self.score) if routes else None

    def alternatives(self, dest) -> list:
        """Gueltige, nicht blockierte Routen nach Score (beste zuerst)."""
        dest = _normalize_call(dest)
        with self._lock:
            routes = [r for r in self._routes.get(dest, [])
                      if self._valid(r) and not self._is_blocked(r.path, r.medium)]
            return sorted(routes, key=self.score)

    def routes(self, include_blocked=False) -> list:
        """Alle gueltigen Routen; blockierte nur bei include_blocked=True."""
        with self._lock:
            out = []
            for dest, routes in self._routes.items():
                for r in routes:
                    if not self._valid(r):
                        continue
                    if not include_blocked and self._is_blocked(r.path, r.medium):
                        continue
                    out.append(self._effective(r))
            return sorted(out, key=lambda r: (r.dest, self.score(r)))

    def block_link(self, a, b, seconds, medium=None) -> int:
        """Kante a->b sperren; liefert Anzahl betroffener Routen.

        ``medium`` (0.47.76, Kaskade): Sperre nur fuer dieses Medium
        (portgetrennte HAMNET-Medien HAMNET:<PORT>); ohne Angabe global."""
        a = _normalize_call(a)
        b = _normalize_call(b)
        medium = (medium or "").upper() or None
        now = self._clock()
        try:
            secs = max(0.0, float(seconds))
        except (TypeError, ValueError):
            secs = 0.0
        exp = now + secs
        key = (a, b, medium) if medium else (a, b)
        with self._lock:
            self._block_links[key] = max(self._block_links.get(key, 0.0), exp)
            if exp <= now:
                return 0
            count = 0
            for routes in self._routes.values():
                for r in routes:
                    if medium and (r.medium or "").upper() != medium:
                        continue
                    chain = [self.own_call] + list(r.path)
                    if any(chain[i] == a and chain[i + 1] == b
                           for i in range(len(chain) - 1)):
                        count += 1
            return count

    def block_node(self, call, seconds) -> int:
        """Station sperren; liefert Anzahl betroffener Routen."""
        call = _normalize_call(call)
        now = self._clock()
        try:
            secs = max(0.0, float(seconds))
        except (TypeError, ValueError):
            secs = 0.0
        exp = now + secs
        with self._lock:
            self._block_nodes[call] = max(self._block_nodes.get(call, 0.0), exp)
            if exp <= now:
                return 0
            count = 0
            for routes in self._routes.values():
                for r in routes:
                    if call in r.path:
                        count += 1
            return count

    def down_links(self) -> list:
        """Aktive Link-Sperren als {"a","b","expires_in"}."""
        now = self._clock()
        with self._lock:
            out = []
            for key, exp in sorted(self._block_links.items(), key=lambda kv: str(kv[0])):
                if exp > now:
                    a, b = key[0], key[1]
                    item = {"a": a, "b": b, "expires_in": exp - now}
                    if len(key) > 2 and key[2]:
                        item["medium"] = key[2]
                    out.append(item)
            return out

    def remove_transit_via(self, call, medium=None) -> int:
        """Routen entfernen, die ``call`` als Zwischenstation nutzen.

        Die direkte Route zum Client selbst (``path == (call,)``) bleibt:
        sie ist Ziel, kein Transit.  ``medium`` (0.47.92) beschraenkt das
        Entfernen auf ein Medium (z. B. HAMNET beim Logout eines Clients).
        Liefert Anzahl betroffener Routen."""
        call = _normalize_call(call)
        med = (medium or "").upper() or None
        with self._lock:
            count = 0
            for dest in list(self._routes):
                routes = self._routes[dest]
                kept = [r for r in routes
                        if call not in r.path[:-1]
                        or (med is not None and (r.medium or "").upper() != med)]
                count += len(routes) - len(kept)
                if kept:
                    self._routes[dest] = kept
                else:
                    del self._routes[dest]
            return count

    def invalidate_next_hop(self, call, medium=None) -> int:
        """Alle Routen ueber einen Nachbarn entfernen (optional nur Medium)."""
        call = _normalize_call(call)
        med = (medium or "").upper() or None
        with self._lock:
            count = 0
            for dest in list(self._routes):
                routes = self._routes[dest]
                kept = [r for r in routes
                        if r.next_hop != call
                        or (med is not None and (r.medium or "").upper() != med)]
                count += len(routes) - len(kept)
                if kept:
                    self._routes[dest] = kept
                else:
                    del self._routes[dest]
            return count

    def expire(self) -> list:
        """Abgelaufene Routen entfernen und zurueckgeben."""
        now = self._clock()
        with self._lock:
            removed = []
            for dest in list(self._routes):
                routes = self._routes[dest]
                kept = []
                for r in routes:
                    if r.expires <= now:
                        removed.append(r)
                    else:
                        kept.append(r)
                if kept:
                    self._routes[dest] = kept
                else:
                    del self._routes[dest]
            self.stats["expired"] += len(removed)
            return removed

    def snapshot(self) -> list:
        """Zustand als Liste von Dicts (Monotonie-Zeiten, blocked berechnet)."""
        with self._lock:
            out = []
            for dest in sorted(self._routes):
                for r in self._routes[dest]:
                    e = self._effective(r)
                    out.append({
                        "dest": e.dest, "next_hop": e.next_hop,
                        "path": list(e.path), "hops": e.hops,
                        "medium": e.medium, "source": e.source,
                        "learned": e.learned, "expires": e.expires,
                        "quality": e.quality, "blocked": e.blocked,
                        "confirmed": e.confirmed,
                    })
            return out

    def export(self, wall=time.time) -> list:
        """Persistenz-Datensaetze mit Wanduhr-Zeiten."""
        now_mono = self._clock()
        now_wall = wall()
        offset = now_mono - now_wall
        with self._lock:
            out = []
            for dest in sorted(self._routes):
                for r in self._routes[dest]:
                    out.append({
                        "dest": r.dest, "next_hop": r.next_hop,
                        "path": list(r.path), "hops": r.hops,
                        "medium": r.medium, "source": r.source,
                        "learned": r.learned - offset,
                        "expires": r.expires - offset,
                        "quality": r.quality,
                        "confirmed": (0.0 if r.confirmed == 0.0
                                      else r.confirmed - offset),
                    })
            return out

    def restore(self, records, wall=time.time) -> int:
        """Datensaetze uebernehmen; liefert Anzahl wiederhergestellter Routen."""
        now_mono = self._clock()
        now_wall = wall()
        offset = now_mono - now_wall

        def to_mono(v, default: float) -> float:
            try:
                w = float(v)
            except (TypeError, ValueError):
                return default
            if w <= 0.0:
                return 0.0
            return w + offset

        def as_float(v, default: float) -> float:
            try:
                return float(v)
            except (TypeError, ValueError):
                return default

        count = 0
        with self._lock:
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                path = rec.get("path")
                if not isinstance(path, (list, tuple)):
                    continue
                npath = []
                seen = set()
                ok = True
                for c in path:
                    nc = _normalize_call(c)
                    if not _valid_call(nc) or nc == self.own_call or nc in seen:
                        ok = False
                        break
                    seen.add(nc)
                    npath.append(nc)
                if not ok or not npath or len(npath) > self.max_hops:
                    continue
                dest = _normalize_call(rec.get("dest", "") or npath[-1])
                next_hop = _normalize_call(rec.get("next_hop", "") or npath[0])
                try:
                    hops = int(rec.get("hops", len(npath)) or len(npath))
                except (TypeError, ValueError):
                    hops = len(npath)
                route = Route(
                    dest=dest, next_hop=next_hop, path=tuple(npath),
                    hops=hops, medium=str(rec.get("medium", "") or ""),
                    source=str(rec.get("source", "") or ""),
                    learned=to_mono(rec.get("learned"), now_mono),
                    expires=to_mono(rec.get("expires"), now_mono),
                    quality=min(1.0, max(0.0, as_float(rec.get("quality"), 1.0))),
                    confirmed=(to_mono(rec.get("confirmed"), 0.0)
                               if rec.get("confirmed") is not None else 0.0),
                )
                self._routes.setdefault(dest, []).append(route)
                count += 1
            return count
