"""Mesh-Routing: reiner Kern ohne AX.25/Ports (testbar mit virtuellem Netz).

``MeshCore`` verbindet Nachbarschaft (HELLO), Routentabelle und DSR-Engine.
Die GnosApp-Anbindung (``mixin.py``) liefert nur Frames hinein und sendet,
was der Kern ueber den ``send``-Rueckruf ausgibt.
"""
from __future__ import annotations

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


@dataclass
class MeshSettings:
    """Alle einstellbaren Werte (Abschnitt ``[mesh_route]``)."""

    hello_interval: float = 200.0
    hello_jitter: float = 30.0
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

        d.hello_interval = max(10.0, num("hello_interval", d.hello_interval))
        d.hello_jitter = max(0.0, num("hello_jitter", d.hello_jitter))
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
        self._down: set[tuple[str, str]] = set()
        self.stats = {"hello_tx": 0, "hello_rx": 0, "ignored": 0,
                      "mirror_ignored": 0, "mirror_skipped": 0}

    # -- Empfang --------------------------------------------------------
    def on_text(self, text: str, src: str, port: str, medium: str,
                direct: bool = True) -> bool:
        """Mesh-Frame auswerten.  True = Text war ein Mesh-Frame (verbraucht)."""
        if not mf.is_mesh_text(text):
            return False
        medium = (medium or "").upper()
        msg = mf.parse_any(text)
        if msg is None or medium not in self.media or not direct:
            self._count("ignored")
            return True
        src = (src or "").upper()
        self._note_known(msg, src)
        if isinstance(msg, mf.Hello):
            self._on_hello(msg, src, port, medium)
        else:
            self.dsr.handle(msg, src, port, medium)
        return True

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

    def observe_frame(self, src: str, port: str, medium: str, direct: bool) -> None:
        """Beliebigen Frame eines echten Funkports passiv beobachten."""
        medium = (medium or "").upper()
        if medium == "HAMNET":
            self._count("mirror_ignored")
        self.neighbors.observe_frame((src or "").upper(), port, medium, direct)

    def _on_hello(self, hello: mf.Hello, src: str, port: str, medium: str) -> None:
        nb = self.neighbors.observe_hello(src, port, medium, hello)
        self._count("hello_rx")
        if nb is None:
            return
        with self._lock:
            self._down.discard((self.own, nb.call))
        if nb.bidir:
            self._learn(nb, hello, medium)

    def _learn(self, nb, hello: mf.Hello, medium: str) -> None:
        """Direkte und angekuendigte 2-Hop-Routen aus einem bestaetigten HELLO."""
        q = max(0.0, min(1.0, nb.rx_quality))
        self.routes.add((nb.call,), medium, "direct", quality=q)
        for item in hello.items:
            if not item.bidir or item.call == self.own or item.call == nb.call:
                continue
            qi = q if item.quality < 0 else min(q, item.quality / 9.0)
            self.routes.add((nb.call, item.call), medium, "rip", quality=qi)

    # -- Aussendung -----------------------------------------------------
    def hello_text(self, port: str, medium: str) -> str:
        """Naechster HELLO-Text fuer einen Port (Sequenznummer je Port)."""
        with self._lock:
            seq = (self._seq.get(port, self._rng.randrange(0, 65536)) + 1) % 65536
            self._seq[port] = seq
        items = self.neighbors.hello_items(medium, limit=1000)
        fit = self._hello_fit(seq, items)
        if fit and len(items) > fit:
            # Mehr Nachbarn als in einen Frame passen: ein Fenster der (nach Ruf
            # sortierten) Liste je HELLO, das mit der Sequenznummer weiterlaeuft.
            # So kommt jede Station innerhalb weniger HELLO vor (Gueltigkeit 700 s).
            items = sorted(items, key=lambda it: it.call)
            start = (seq * fit) % len(items)
            items = items[start:] + items[:start]
        return mf.encode_hello(seq, FLAGS, items)

    @staticmethod
    def _hello_fit(seq: int, items: list) -> int:
        """Wie viele Eintraege passen (von vorn) in einen HELLO-Frame."""
        text = mf.encode_hello(seq, FLAGS, items)
        return 0 if text.endswith(" -") else text.count(",") + 1

    def note_hello_sent(self) -> None:
        self._count("hello_tx")

    # -- Pflege ---------------------------------------------------------
    def tick(self) -> None:
        """DSR-Timer, Ablauf und Linkausfall-Erkennung."""
        self.dsr.tick()
        for call, medium in self.neighbors.expire():
            self._link_down(call)
        self.routes.expire()
        fail = self.settings.neighbor_fail or 3.0 * self.settings.hello_interval
        now = self._clock()
        for nb in self.neighbors.neighbors():
            if nb.heard_only or nb.last_hello <= 0.0:
                continue
            if now - nb.last_hello > fail:
                self._link_down(nb.call)

    def link_alive(self, base: str, medium: str) -> int:
        """Offene Verbindung zu einem Nachbarn: Nachbar und Routen darueber frischen."""
        medium = (medium or "").upper()
        calls = self.neighbors.link_alive(base, medium)
        count = 0
        for call in calls:
            count += self.routes.refresh_via(call, medium)
            with self._lock:
                self._down.discard((self.own, call))
        return count

    def _link_down(self, call: str) -> None:
        key = (self.own, call)
        with self._lock:
            if key in self._down:
                return
            self._down.add(key)
        self.dsr.link_failed(self.own, call)

    def note_link_failure(self, call: str) -> bool:
        """Zustellung zu einem Nachbarn ist gescheitert: Link sperren, RERR senden."""
        call = (call or "").upper()
        base = call.split("-")[0]
        hit = [nb.call for nb in self.neighbors.neighbors()
               if nb.call == call or (not call.count("-") and nb.call.split("-")[0] == base)]
        for name in hit:
            self._link_down(name)
        return bool(hit)

    # -- Suche und Anzeige ---------------------------------------------
    def find(self, target: str, reason: str = "manual") -> dict:
        target = (target or "").upper().strip()
        return self.dsr.start_search(target, reason=reason)

    def snapshot(self, ports: Optional[list] = None, enabled: bool = True) -> dict:
        now = self._clock()
        data = {"enabled": enabled, "own_call": self.own, "ports": ports or [],
                "neighbors": [], "routes": [], "down_links": [],
                "searches": [], "queue": [], "stats": {}}
        for nb in self.neighbors.neighbors():
            data["neighbors"].append({
                "call": nb.call, "medium": nb.medium, "port": nb.port,
                "bidir": bool(nb.bidir), "heard_only": bool(nb.heard_only),
                "they_hear_me": bool(nb.they_hear_me),
                "rx_quality": round(float(nb.rx_quality), 2),
                "their_quality": int(nb.their_quality),
                "age": max(0, int(now - nb.last_heard)),
                "hellos": int(nb.hellos), "flags": nb.flags})
        seen: set[str] = set()
        for route in sorted(self.routes.routes(include_blocked=True),
                            key=self.routes.score):
            data["routes"].append({
                "dest": route.dest, "next_hop": route.next_hop,
                "path": list(route.path), "hops": route.hops,
                "medium": route.medium, "source": route.source,
                "quality": round(float(route.quality), 2),
                "age": max(0, int(now - route.learned)),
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
        self.neighbors.restore(neighbors)
        self.routes.restore(routes)

    def _count(self, key: str) -> None:
        with self._lock:
            self.stats[key] = self.stats.get(key, 0) + 1
