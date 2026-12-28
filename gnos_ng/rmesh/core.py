"""Mesh-Routing: reiner Kern ohne AX.25/Ports (testbar mit virtuellem Netz).

``MeshCore`` verbindet Nachbarschaft (HELLO), Routentabelle und DSR-Engine.
Die GnosApp-Anbindung (``mixin.py``) liefert nur Frames hinein und sendet,
was der Kern ueber den ``send``-Rueckruf ausgibt.
"""
from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from . import frames as mf
from .dsr import DsrConfig, DsrEngine
from .neighbors import NeighborTable
from .table import RouteTable

FLAGS = "m"
RESTORE_MAX_AGE = 3600.0        # s: aeltere Nachbarn beim Laden verwerfen
RIP_TTL_FACTOR = 2.0            # 0.47.92: 2-Hop-RIP-Routen kuerzer halten als direkte


@dataclass
class MeshSettings:
    """Alle einstellbaren Werte (Abschnitt ``[mesh_route]``)."""

    hello_interval: float = 200.0
    hello_jitter: float = 30.0
    hello_adaptive: bool = True
    hello_max_ukw: float = 900.0
    hello_max_hamnet: float = 1200.0
    hello_density: int = 10
    fast_hello: bool = True
    neighbor_valid: float = 700.0
    neighbor_fail: float = 0.0          # 0 = 3 * hello_interval
    max_hops: int = 16
    route_ttl: float = 700.0
    max_alternatives: int = 3
    ring: tuple = (1, 3, 6, 12, 16)
    wait_base: float = 4.0
    wait_hop: float = 1.5
    jitter: tuple = (0.5, 3.0)
    search_rate: int = 6
    forward_rate: int = 30
    backoff_min: float = 60.0
    backoff_max: float = 900.0
    cache_reply: bool = True
    block_s: float = 300.0

    @classmethod
    def from_config(cls, cfg, section: str = "mesh_route") -> "MeshSettings":
        d = cls()

        def num(key, default, kind=float):
            try:
                return kind(cfg.get(section, key, str(default)))
            except (TypeError, ValueError):
                return default

        def flag(key, default):
            raw = cfg.get(section, key, "yes" if default else "no")
            return str(raw).strip().lower() in ("1", "yes", "true", "on")

        d.hello_interval = max(10.0, num("hello_interval", d.hello_interval))
        d.hello_jitter = max(0.0, num("hello_jitter", d.hello_jitter))
        d.hello_adaptive = flag("hello_adaptive", d.hello_adaptive)
        d.hello_max_ukw = max(10.0, min(3600.0, num("hello_max_ukw", d.hello_max_ukw)))
        d.hello_max_hamnet = max(10.0, min(3600.0, num("hello_max_hamnet", d.hello_max_hamnet)))
        d.hello_density = max(0, num("hello_density", d.hello_density, int))
        d.fast_hello = flag("fast_hello", d.fast_hello)
        d.neighbor_valid = max(60.0, num("neighbor_valid", d.neighbor_valid))
        d.max_hops = max(1, num("max_hops", d.max_hops, int))
        d.route_ttl = max(30.0, num("route_ttl", d.route_ttl))
        d.max_alternatives = max(1, num("max_alternatives", d.max_alternatives, int))
        ring = []
        for word in str(cfg.get(section, "ring", "1,3,6,12,16")).split(","):
            try:
                step = int(word.strip())
            except ValueError:
                continue
            if 1 <= step <= mf.MAX_TTL and step not in ring:
                ring.append(step)
        d.ring = tuple(sorted(ring)) or d.ring
        d.wait_base = max(0.5, num("rreq_wait_base", d.wait_base))
        d.wait_hop = max(0.0, num("rreq_wait_hop", d.wait_hop))
        lo = max(0.0, num("rreq_jitter_min", d.jitter[0]))
        hi = max(lo, num("rreq_jitter_max", d.jitter[1]))
        d.jitter = (lo, hi)
        d.search_rate = max(1, num("search_rate", d.search_rate, int))
        d.forward_rate = max(1, num("forward_rate", d.forward_rate, int))
        d.backoff_min = max(1.0, num("backoff_min", d.backoff_min))
        d.backoff_max = max(d.backoff_min, num("backoff_max", d.backoff_max))
        d.cache_reply = str(cfg.get(section, "cache_reply", "yes")).strip().lower() \
            in ("1", "yes", "true", "on")
        d.block_s = max(10.0, num("block_seconds", d.block_s))
        return d

    def dsr(self) -> DsrConfig:
        return DsrConfig(
            ring=self.ring, max_hops=self.max_hops, wait_base=self.wait_base,
            wait_hop=self.wait_hop, jitter=self.jitter, backoff_min=self.backoff_min,
            backoff_max=self.backoff_max, rate_per_min=self.search_rate,
            forward_per_min=self.forward_rate, cache_reply=self.cache_reply,
            block_s=self.block_s)


class MeshCore:
    """Nachbarn, Routen und DSR eines Knotens."""

    def __init__(self, own: str, send: Callable[[str, Optional[str]], None],
                 settings: Optional[MeshSettings] = None, clock=time.monotonic,
                 rng: Optional[random.Random] = None,
                 media: tuple = ("UKW",)) -> None:
        self.own = (own or "").upper()
        self.settings = settings or MeshSettings()
        self.media = {m.upper() for m in media}
        self._clock = clock
        self._rng = rng or random.Random()
        self._lock = threading.RLock()
        s = self.settings
        self.neighbors = NeighborTable(self.own, clock=clock, valid_s=s.neighbor_valid)
        self.routes = RouteTable(self.own, clock=clock,
                                 max_alternatives=s.max_alternatives,
                                 max_hops=s.max_hops, default_ttl=s.route_ttl)
        self.dsr = DsrEngine(self.own, self.neighbors, self.routes, send,
                             clock=clock, rng=self._rng, cfg=s.dsr())
        self._seq: dict[str, int] = {}
        self._known: dict[str, float] = {}     # Grundruf -> Zeit: nimmt am Mesh teil
        self._down: set[tuple[str, str, str]] = set()
        self._hello_state: dict[str, dict] = {}
        self._hello_k: dict[str, int] = {}
        self._bidir_state: dict[tuple[str, str], bool] = {}
        self._hello_requests: list[str] = []
        self._fast_hello_at: dict[str, float] = {}
        self._hello_logs: list[str] = []
        self.stats = {"hello_tx": 0, "hello_rx": 0, "ignored": 0,
                      "mirror_ignored": 0, "mirror_skipped": 0}

    # -- Empfang --------------------------------------------------------
    def on_text(self, text: str, src: str, port: str, medium: str,
                direct: bool = True, assume_bidir: bool = False) -> bool:
        """Mesh-Frame auswerten.  True = Text war ein Mesh-Frame (verbraucht)."""
        if not mf.is_mesh_text(text):
            return False
        medium = (medium or "").upper()
        msg = mf.parse_any(text)
        if msg is None or not self._medium_enabled(medium) or not direct:
            self._count("ignored")
            return True
        src = (src or "").upper()
        self._note_known(msg, src)
        if isinstance(msg, mf.Hello):
            self._on_hello(msg, src, port, medium, assume_bidir=assume_bidir)
        else:
            self.dsr.handle(msg, src, port, medium)
        return True

    def _medium_enabled(self, medium: str) -> bool:
        """Medium aktiv?  Portgetrennte HAMNET-Medien (HAMNET:<PORT>, Kaskade)
        zaehlen zur Familie HAMNET."""
        medium = (medium or "").upper()
        return medium in self.media or (
            medium.split(":", 1)[0] == "HAMNET" and "HAMNET" in self.media)

    # -- Wer nimmt am Mesh teil? -----------------------------------------
    KNOWN_KEEP = 7 * 86400.0

    def _note_known(self, msg, src: str) -> None:
        """Rufzeichen merken, die selbst Mesh-Frames senden oder weiterreichen.

        Das Ziel einer Suche zaehlt nicht: danach kann jeder fragen."""
        calls = [src]
        if isinstance(msg, mf.Hello):
            calls += [i.call for i in msg.items]
        elif isinstance(msg, mf.Rreq):
            calls += [msg.orig, *msg.path]
        elif isinstance(msg, mf.Rrep):
            calls += [msg.orig, msg.nh, *msg.path]
        now = self._clock()
        with self._lock:
            for call in calls:
                base = (call or "").upper().split("-")[0]
                if base and base != self.own.split("-")[0]:
                    self._known[base] = now
            if len(self._known) > 2000:
                for key in sorted(self._known, key=self._known.get)[:500]:
                    self._known.pop(key, None)

    def is_known(self, call: str) -> bool:
        """Ist ``call`` (Grundrufzeichen) als Mesh-Station erkennbar?"""
        base = (call or "").upper().split("-")[0]
        if not base:
            return False
        now = self._clock()
        with self._lock:
            seen = self._known.get(base)
        if seen is not None and now - seen <= self.KNOWN_KEEP:
            return True
        for nb in self.neighbors.neighbors():
            if nb.call.split("-")[0] == base:
                return True
        for route in self.routes.routes():
            if base in {c.split("-")[0] for c in route.path}:
                return True
        return False

    def is_client(self, call: str) -> bool:
        """Ist ``call`` als Endstation/Client markiert (kein Mail-Transit)?"""
        call = (call or "").strip().upper()
        if call.endswith("-0"):
            call = call[:-2]
        for nb in self.neighbors.neighbors():
            if nb.call == call and nb.client:
                return True
        return False

    def observe_frame(self, src: str, port: str, medium: str, direct: bool) -> None:
        """Beliebigen Frame eines echten Funkports passiv beobachten."""
        medium = (medium or "").upper()
        if medium.split(":", 1)[0] == "HAMNET":
            self._count("mirror_ignored")
        self.neighbors.observe_frame((src or "").upper(), port, medium, direct)

    def _on_hello(self, hello: mf.Hello, src: str, port: str, medium: str,
                  assume_bidir: bool = False) -> None:
        prev = self.neighbors.get(src, medium)
        is_new = prev is None or prev.heard_only
        prev_bidir = prev.bidir if prev is not None else False
        nb = self.neighbors.observe_hello(src, port, medium, hello)
        self._count("hello_rx")
        if nb is None:
            return
        if assume_bidir:
            # Angemeldeter HAMNET-Server-Client: der Server verteilt unsere
            # HELLOs an genau diesen Client, also ist die Strecke bidirektional,
            # auch wenn ein minimaler Client (wie gnos-mobile) keine eigene
            # Nachbarliste im HELLO mitschickt.
            nb.they_hear_me = True
            nb.they_hear_me_at = self._clock()
        now_bidir = nb.bidir
        if nb.client:
            # Endstation/Client (z. B. Handy-App): nie als Transit/Forwarder
            # verwenden, auch wenn alte Routen ueber sie im Bestand waren.
            removed = self.routes.remove_transit_via(nb.call)
            if removed:
                self._hello_logs.append(
                    f"mesh routing: client {nb.call} not used as transit "
                    f"({removed} route(s) removed)"
                )
        with self._lock:
            self._down.discard((self.own, nb.call, medium))
            self._bidir_state[(nb.call, medium)] = now_bidir
        self.dsr.link_up(self.own, nb.call, medium)
        self.dsr.link_up(nb.call, self.own, medium)
        if is_new or prev_bidir != now_bidir:
            self._mark_medium_changed(medium)
        if is_new and self.settings.fast_hello:
            too_dense = (
                medium == "UKW"
                and self.settings.hello_density > 0
                and len(self._hello_heard_neighbors("UKW")) > 2 * self.settings.hello_density
            )
            if not too_dense:
                now = self._clock()
                with self._lock:
                    last_fast = self._fast_hello_at.get(port, -1e9)
                    if now - last_fast >= 120.0:
                        self._fast_hello_at[port] = now
                        if port not in self._hello_requests:
                            self._hello_requests.append(port)
                        self._hello_logs.append(
                            f"mesh routing: fast hello on {port} for new neighbor {nb.call}"
                        )
        if now_bidir:
            self._learn(nb, hello, medium)

    def _learn(self, nb, hello: mf.Hello, medium: str) -> None:
        """Direkte und angekuendigte 2-Hop-Routen aus einem bestaetigten HELLO."""
        q = max(0.0, min(1.0, nb.rx_quality))
        _, interval_s = mf.parse_flags(hello.flags)
        ttl = self.settings.route_ttl
        rip_ttl = self.settings.route_ttl
        if interval_s is not None:
            ttl = max(ttl, 3.5 * interval_s)
            # 0.47.92: 2-Hop-RIP-Routen leben nur bis zur naechsten erwarteten
            # Ankuendigung (plus eine verpasste), nicht wie der direkte Nachbar.
            rip_ttl = max(rip_ttl, RIP_TTL_FACTOR * interval_s)
        self.routes.add((nb.call,), medium, "direct", quality=q, ttl=ttl)
        if nb.client or mf.is_client(hello.flags):
            # Clients (z. B. gnos-mobile) leiten keine Mesh-/Mailwege weiter.
            self.routes.remove_transit_via(nb.call)
            return
        for item in hello.items:
            if not item.bidir or item.call == self.own or item.call == nb.call:
                continue
            qi = q if item.quality < 0 else min(q, item.quality / 9.0)
            self.routes.add((nb.call, item.call), medium, "rip", quality=qi,
                            ttl=rip_ttl)

    # -- Aussendung -----------------------------------------------------
    def _hello_heard_neighbors(self, medium: str) -> list:
        """Nachbarn eines Mediums mit mindestens einem HELLO (nicht heard_only)."""
        return [
            nb for nb in self.neighbors.neighbors()
            if nb.medium == medium and not nb.heard_only and nb.last_hello > 0.0
        ]

    def _hello_floor_cap(self, medium: str) -> tuple[float, float, str]:
        """Berechnet (floor, cap, grund) fuer den HELLO-Takt eines Mediums."""
        s = self.settings
        floor = s.hello_interval
        reason = "stable"
        if s.hello_adaptive and medium == "UKW" and s.hello_density > 0:
            n = len(self._hello_heard_neighbors("UKW"))
            if n > s.hello_density:
                floor = s.hello_interval * n / s.hello_density
                reason = "density"
        floor = min(3600.0, floor)
        max_med = s.hello_max_hamnet if medium.split(":", 1)[0] == "HAMNET" else s.hello_max_ukw
        cap = min(3600.0, max(floor, max_med))
        return (floor, cap, reason)

    def _legacy_neighbor(self, medium: str) -> Optional[str]:
        """Liefert das erste Rufzeichen ohne Takt-Hinweis v auf dem Medium."""
        for nb in self._hello_heard_neighbors(medium):
            _, interval_s = mf.parse_flags(nb.flags)
            if interval_s is None:
                return nb.call
        return None

    def _cap_for_z(self, current: float, k: int) -> float:
        """Begrenzt current so, dass (current + Jitter) * k Klasse z nicht sprengt."""
        max_z = mf.class_seconds("z")
        k = max(1, int(k))
        budget = max_z / k
        jitter = max(self.settings.hello_jitter, 0.15 * current)
        if current + jitter <= budget:
            return current
        c1 = budget / 1.15
        c2 = budget - self.settings.hello_jitter
        limit = c1 if 0.15 * c1 >= self.settings.hello_jitter else c2
        return max(10.0, min(current, limit))

    def _next_interval_params(self, port: str, medium: str, k: int) -> tuple[float, str]:
        """Ermittelt (naechster_takt, grund) fuer einen Port ohne Zustand fortzuschreiben."""
        medium = (medium or "UKW").upper()
        floor, cap, floor_reason = self._hello_floor_cap(medium)
        if not self.settings.hello_adaptive:
            return (self._cap_for_z(self.settings.hello_interval, k), "stable")
        legacy = self._legacy_neighbor(medium)
        st = self._hello_state.get(port)
        if legacy is not None:
            # alte Stationen rechnen fest mit 700 s Gueltigkeit: Takt wie bisher,
            # auch bei hoher Dichte (kein Abfall bei alten Nachbarn)
            target = self.settings.hello_interval
            reason = f"legacy neighbor {legacy}"
        elif st is None or st["changed"]:
            target = floor
            reason = "change" if (st is not None and st["changed"]) else floor_reason
        else:
            target = min(cap, max(floor, st["current"] * 2.0))
            reason = floor_reason if floor_reason == "density" and target == floor else "stable"
        target = self._cap_for_z(target, k)
        return (target, reason)

    def _mark_medium_changed(self, medium: str) -> None:
        medium = (medium or "").upper()
        with self._lock:
            for st in self._hello_state.values():
                if st["medium"] == medium:
                    st["changed"] = True

    def hello_text(self, port: str, medium: str) -> str:
        """Naechster HELLO-Text fuer einen Port (Sequenznummer je Port)."""
        medium = (medium or "UKW").upper()
        with self._lock:
            seq = (self._seq.get(port, self._rng.randrange(0, 65536)) + 1) % 65536
            self._seq[port] = seq
        items = self.neighbors.hello_items(medium, limit=1000)
        fit = self._hello_fit(seq, items, "mva")
        windowed = bool(fit and len(items) > fit)
        if windowed:
            # Mehr Nachbarn als in einen Frame passen: ein Fenster der (nach Ruf
            # sortierten) Liste je HELLO, das mit der Sequenznummer weiterlaeuft.
            fit = self._hello_fit(seq, items, "mwva")
            k = math.ceil(len(items) / fit) if fit > 0 else 1
            items = sorted(items, key=lambda it: it.call)
            start = (seq * fit) % len(items)
            items = items[start:] + items[:start]
        else:
            k = 1
        with self._lock:
            self._hello_k[port] = k
            target, _ = self._next_interval_params(port, medium, k)
        jitter = max(self.settings.hello_jitter, 0.15 * target)
        announced = (target + jitter) * k
        flags = mf.build_flags(windowed, announced)
        return mf.encode_hello(seq, flags, items)

    @staticmethod
    def _hello_fit(seq: int, items: list, flags: str = FLAGS) -> int:
        """Wie viele Eintraege passen (von vorn) in einen HELLO-Frame."""
        text = mf.encode_hello(seq, flags, items)
        return 0 if text.endswith(" -") else text.count(",") + 1

    def next_hello_delay(self, port: str, medium: str) -> float:
        """Liefert den Abstand bis zum naechsten HELLO und schreibt den Zustand fort."""
        medium = (medium or "UKW").upper()
        now = self._clock()
        with self._lock:
            k = self._hello_k.get(port, 1)
            target, reason = self._next_interval_params(port, medium, k)
            st = self._hello_state.get(port)
            prev_current = st["current"] if st is not None else None
            self._hello_state[port] = {
                "medium": medium,
                "current": target,
                "last_sent": now,
                "changed": False,
                "reason": reason,
            }
            if prev_current is not None and abs(target - prev_current) >= 1.0:
                self._hello_logs.append(
                    f"mesh routing: hello interval on {port} now {int(round(target))} s ({reason})"
                )
            elif prev_current is None and reason != "stable":
                self._hello_logs.append(
                    f"mesh routing: hello interval on {port} now {int(round(target))} s ({reason})"
                )
        jitter = max(self.settings.hello_jitter, 0.15 * target)
        delay = target + self._rng.uniform(-jitter, jitter)
        return max(1.0, delay)

    def hello_reset(self, port: Optional[str] = None) -> None:
        """Setzt den adaptiven HELLO-Takt fuer einen oder alle Ports auf floor zurueck."""
        with self._lock:
            if port is None:
                for st in self._hello_state.values():
                    st["changed"] = True
            elif port in self._hello_state:
                self._hello_state[port]["changed"] = True

    def current_hello_interval(self, port: str, medium: str = "UKW") -> float:
        """Aktueller HELLO-Grundtakt eines Ports (fuer Anzeige/Tests)."""
        with self._lock:
            st = self._hello_state.get(port)
            if st is not None:
                return float(st["current"])
        floor, _, _ = self._hello_floor_cap((medium or "UKW").upper())
        return float(floor)

    def pop_hello_requests(self) -> list[str]:
        """Liefert Ports mit angefordertem Schnell-HELLO und leert die Liste."""
        with self._lock:
            out = list(self._hello_requests)
            self._hello_requests.clear()
            return out

    def pop_hello_logs(self) -> list[str]:
        """Liefert aufgelaufene Takt-Logmeldungen und leert die Liste."""
        with self._lock:
            out = list(self._hello_logs)
            self._hello_logs.clear()
            return out

    def note_hello_sent(self) -> None:
        self._count("hello_tx")

    # -- Pflege ---------------------------------------------------------
    def tick(self) -> None:
        """DSR-Timer, Ablauf und Linkausfall-Erkennung."""
        self.dsr.tick()
        for call, medium in self.neighbors.expire():
            self._link_down(call, medium)
            with self._lock:
                self._bidir_state.pop((call, medium), None)
            self._mark_medium_changed(medium)
        self.routes.expire()
        now = self._clock()
        for nb in self.neighbors.neighbors():
            key = (nb.call, nb.medium)
            cur_bidir = nb.bidir
            with self._lock:
                prev_bidir = self._bidir_state.get(key)
                self._bidir_state[key] = cur_bidir
            if prev_bidir is not None and prev_bidir != cur_bidir:
                self._mark_medium_changed(nb.medium)
            if nb.heard_only or nb.last_hello <= 0.0:
                continue
            if self.settings.neighbor_fail > 0:
                fail = self.settings.neighbor_fail
            else:
                _, interval_s = mf.parse_flags(nb.flags)
                fail = 3.0 * (interval_s if interval_s is not None else self.settings.hello_interval)
            if now - nb.last_hello > fail:
                if self._link_down(nb.call, nb.medium):
                    self._mark_medium_changed(nb.medium)

    def link_alive(self, base: str, medium: str, direct_only: bool = False,
                   ports=None) -> int:
        """Offene Verbindung zu einem Nachbarn: Nachbar und Routen darueber frischen.

        ``direct_only=True`` (0.47.92, HAMNET-Server-Keepalive) frischt nur die
        direkte Route zum Nachbarn selbst, keine Transit-/2-Hop-Routen;
        ``ports`` beschraenkt die Nachbarauswahl auf Portnamen."""
        medium = (medium or "").upper()
        calls = self.neighbors.link_alive(base, medium, ports=ports)
        count = 0
        for call in calls:
            count += self.routes.refresh_via(call, medium,
                                             direct_only=direct_only)
            with self._lock:
                self._down.discard((self.own, call, medium))
            self.dsr.link_up(self.own, call, medium)
            self.dsr.link_up(call, self.own, medium)
        return count

    def hamnet_client_gone(self, base: str, medium: str, ports=None) -> dict:
        """HAMNET-Server-Client endgueltig abgemeldet (0.47.92): Nachbar und
        Routen dieses Clients auf dem Medium entfernen.  Kein RERR und keine
        Kantensperre (sauberer Logout; ein Reconnect soll nicht 300 s warten)."""
        medium = (medium or "").upper()
        base = (base or "").upper().split("-")[0]
        if not base or not medium:
            return {"neighbors": 0, "routes": 0}
        calls = self.neighbors.drop_base(base, medium, ports)
        n_routes = 0
        for call in calls:
            n_routes += self.routes.remove_transit_via(call, medium)
            n_routes += self.routes.invalidate_next_hop(call, medium)
            with self._lock:
                self._bidir_state.pop((call, medium), None)
                self._down.discard((self.own, call, medium))
            self._mark_medium_changed(medium)
        return {"neighbors": len(calls), "routes": n_routes}

    def _fail_s(self, nb) -> float:
        if self.settings.neighbor_fail > 0:
            return self.settings.neighbor_fail
        _, interval_s = mf.parse_flags(nb.flags)
        return 3.0 * (interval_s if interval_s is not None
                      else self.settings.hello_interval)

    def _other_medium_alive(self, call: str, medium: str) -> bool:
        """Lebt derselbe Link (Grundrufzeichen) auf einem anderen Medium?"""
        base = (call or "").upper().split("-")[0]
        now = self._clock()
        fam = (medium or "").upper().split(":", 1)[0]
        for nb in self.neighbors.neighbors():
            if nb.medium == medium or nb.heard_only or nb.last_hello <= 0.0:
                continue
            # Portgetrennte HAMNET-Medien (Kaskade) sind verschiedene Kanaele,
            # kein Ersatzmedium: nur UKW vs. HAMNET zaehlt als anderes Medium.
            if str(nb.medium).upper().split(":", 1)[0] == fam:
                continue
            if nb.call.upper().split("-")[0] != base:
                continue
            if now - nb.last_hello <= self._fail_s(nb):
                return True
        return False

    def _link_down(self, call: str, medium: str = "") -> bool:
        med = (medium or "").upper()
        key = (self.own, call, med)
        with self._lock:
            if key in self._down:
                return False
            self._down.add(key)
        if med and self._other_medium_alive(call, med):
            # Derselbe Link lebt ueber ein anderes Medium (z. B. UKW-Eintrag
            # abgelaufen, HAMNET-Nachbar/Client aktiv): kein Linkausfall, kein
            # RERR, keine Routensperre (sonst Dauer-RERR alle 10 s).
            return False
        self.dsr.link_failed(self.own, call, med or None)
        return True

    def note_link_failure(self, call: str) -> bool:
        """Zustellung zu einem Nachbarn ist gescheitert: Link sperren, RERR senden."""
        call = (call or "").upper()
        base = call.split("-")[0]
        hit = [(nb.call, nb.medium) for nb in self.neighbors.neighbors()
               if nb.call == call or (not call.count("-") and nb.call.split("-")[0] == base)]
        for name, med in hit:
            self._link_down(name, med)
        return bool(hit)

    # -- Suche und Anzeige ---------------------------------------------
    def find(self, target: str, reason: str = "manual") -> dict:
        target = (target or "").upper().strip()
        return self.dsr.start_search(target, reason=reason)

    def snapshot(self, ports: Optional[list] = None, enabled: bool = True) -> dict:
        now = self._clock()
        port_list = []
        for p in (ports or []):
            if isinstance(p, dict) and "name" in p:
                pc = dict(p)
                pc["hello_interval"] = int(round(
                    self.current_hello_interval(p["name"], p.get("kind", "UKW"))
                ))
                port_list.append(pc)
            else:
                port_list.append(p)
        data = {"enabled": enabled, "own_call": self.own, "ports": port_list,
                "neighbors": [], "routes": [], "down_links": [],
                "searches": [], "queue": [], "stats": {}}
        for nb in self.neighbors.neighbors():
            _, interval_s = mf.parse_flags(nb.flags)
            data["neighbors"].append({
                "call": nb.call, "medium": nb.medium, "port": nb.port,
                "bidir": bool(nb.bidir), "heard_only": bool(nb.heard_only),
                "they_hear_me": bool(nb.they_hear_me),
                "rx_quality": round(float(nb.rx_quality), 2),
                "their_quality": int(nb.their_quality),
                "age": max(0, int(now - nb.last_heard)),
                "hellos": int(nb.hellos), "flags": nb.flags,
                "interval": int(round(interval_s)) if interval_s is not None else None})
        seen: set[str] = set()
        for route in sorted(self.routes.routes(include_blocked=True),
                            key=self.routes.score):
            data["routes"].append({
                "dest": route.dest, "next_hop": route.next_hop,
                "path": list(route.path), "hops": route.hops,
                "medium": route.medium, "source": route.source,
                "quality": round(float(route.quality), 2),
                "age": max(0, int(now - route.learned)),
                "confirmed_age": (max(0, int(now - route.confirmed))
                                  if route.confirmed != 0.0 else None),
                "expires_in": max(0, int(route.expires - now)),
                "blocked": bool(route.blocked), "alt": route.dest in seen})
            seen.add(route.dest)
        data["down_links"] = self.routes.down_links()
        data["searches"] = self.dsr.searches()
        with self._lock:
            stats = dict(self.stats)
        stats["ignored"] += self.neighbors.stats.get("ignored", 0)
        stats["neighbors"] = len(data["neighbors"])
        stats["routes"] = len(data["routes"])
        for key, val in self.dsr.stats.items():
            stats["dsr_" + key] = int(val)
        data["stats"] = stats
        return data

    # -- Persistenz -----------------------------------------------------
    def export(self) -> tuple[list, list]:
        return self.neighbors.export(), self.routes.export()

    def restore(self, neighbors: list, routes: list) -> None:
        # 0.47.69: Beim Laden der Mesh-Datenbank veraltete Nachbarn verwerfen
        # (z. B. Alt-Eintraege alter Frequenzen/Medien); frische kommen per HELLO.
        wall_now = time.time()
        keep = []
        for rec in neighbors or ():
            try:
                heard = float(rec.get("last_heard", 0) or 0)
            except (TypeError, ValueError, AttributeError):
                continue
            # nur echte Wanduhr-Zeitstempel pruefen (Tests nutzen monotone Uhr)
            if heard > 1e9 and wall_now - heard > RESTORE_MAX_AGE:
                continue
            keep.append(rec)
        self.neighbors.restore(keep)
        self.routes.restore(routes)

    def _count(self, key: str) -> None:
        with self._lock:
            self.stats[key] = self.stats.get(key, 0) + 1
