"""Nachbarschaftstabelle fuer das Mesh-Routing (passiv, Phase 1).

Beobachtet HELLO-Frames und passive UKW-Frames, bestimmt Bidirektionalitaet,
Verlustquote und Ablauf. Code-Kommentare deutsch ohne Umlaute, Meldungen
englisch. Zeiten intern relativ (injizierte Uhr, Standard time.monotonic),
Persistenz ueber Wanduhr (time.time).
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

try:
    from .frames import Hello, HelloItem, parse_flags, is_client as _is_client_flag
except ImportError:  # frames.py entsteht parallel; Ersatz mit gleichen Feldern
    @dataclass(frozen=True)
    class HelloItem:
        call: str
        bidir: bool = False
        quality: int = -1

    @dataclass(frozen=True)
    class Hello:
        seq: int
        flags: str
        items: tuple[HelloItem, ...] = ()

    def parse_flags(flags: str) -> tuple[bool, Optional[float]]:
        return (False, None)

    def _is_client_flag(flags: str) -> bool:
        return False


def _neighbor_valid_s(base_valid: float, flags: str) -> float:
    """Gueltigkeit je Nachbar: max(neighbor_valid, 3.5 * angekuendigter Takt)."""
    _, interval_s = parse_flags(flags)
    if interval_s is not None:
        return max(base_valid, 3.5 * interval_s)
    return base_valid


# Wie frames.MAX_ITEMS, hier lokal (neighbors importiert nur Hello/HelloItem).
MAX_ITEMS = 32

_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-(?:[0-9]|1[0-5]))?$")


def _normalize_call(call: str) -> str:
    """Rufzeichen GROSS, Whitespace entfernt, SSID 0 ohne Zusatz."""
    c = str(call or "").strip().upper()
    if c.endswith("-0"):
        c = c[:-2]
    return c


def _valid_call(call: str) -> bool:
    return bool(_CALL_RE.match(_normalize_call(call)))


@dataclass
class Neighbor:
    """Ein Nachbar auf einem Medium. Schluessel ist (call, medium)."""

    call: str
    medium: str
    port: str
    first_seen: float
    last_heard: float
    last_hello: float = 0.0        # 0.0 = nie
    hellos: int = 0
    rx_quality: float = 0.0        # 0..1 aus Sequenzluecken
    they_hear_me: bool = False
    they_hear_me_at: float = 0.0
    their_quality: int = -1        # -1 unbekannt
    flags: str = ""
    heard_only: bool = False       # True = nur passiv gehoert, noch kein HELLO
    _clock: object = field(default=time.monotonic, init=False, repr=False, compare=False)
    _valid_s: float = field(default=700.0, init=False, repr=False, compare=False)

    @property
    def client(self) -> bool:
        """True bei Endstation/Client-Flag (kein Mail-Transit/Forwarder)."""
        return _is_client_flag(self.flags)

    @property
    def bidir(self) -> bool:
        """True, wenn die Strecke bidirektional bestaetigt ist (siehe Regeln)."""
        if self.heard_only or not self.they_hear_me:
            return False
        if self.rx_quality <= 0.0:
            return False
        now = self._clock()
        if now - self.last_hello > self._valid_s:
            return False
        if now - self.they_hear_me_at > self._valid_s:
            return False
        return True


class NeighborTable:
    """Threadsichere Nachbarschaftstabelle (RLock)."""

    def __init__(self, own_call, clock=time.monotonic, valid_s=700.0,
                 window=8, max_entries=200) -> None:
        self.own_call = _normalize_call(own_call)
        self._clock = clock
        self.valid_s = valid_s
        self.window = int(window)
        self.max_entries = int(max_entries)
        self._lock = threading.RLock()
        self._table = {}            # (call, medium) -> Neighbor
        self._seq = {}              # (call, medium) -> deque der letzten HELLO-Sequenzen
        self.stats = {"hello_rx": 0, "ignored": 0}

    def _make(self, call, medium, port, now, heard_only) -> Neighbor:
        n = Neighbor(call=call, medium=medium, port=port,
                     first_seen=now, last_heard=now, heard_only=heard_only)
        n._clock = self._clock
        n._valid_s = self.valid_s
        return n

    def _seq_window(self, key) -> deque:
        seq = self._seq.get(key)
        if seq is None:
            seq = deque(maxlen=self.window)
            self._seq[key] = seq
        return seq

    def observe_hello(self, src, port, medium, hello) -> Optional[Neighbor]:
        """HELLO eines Nachbarn verarbeiten; liefert den Nachbarn oder None."""
        src = _normalize_call(src)
        if not _valid_call(src) or src == self.own_call:
            with self._lock:
                self.stats["ignored"] += 1
            return None
        now = self._clock()
        with self._lock:
            self.stats["hello_rx"] += 1
            key = (src, medium)
            n = self._table.get(key)
            if n is None:
                n = self._make(src, medium, port, now, heard_only=False)
                self._table[key] = n
            else:
                n.port = port
                n.heard_only = False
            n.last_heard = now
            n.last_hello = now
            n.hellos += 1
            n.flags = str(hello.flags or "")
            n._valid_s = _neighbor_valid_s(self.valid_s, n.flags)
            # Verlustquote aus Sequenzluecken
            seq = self._seq_window(key)
            if not seq:
                seq.append(int(hello.seq))
                n.rx_quality = 1.0
            else:
                diff = (int(hello.seq) - seq[-1]) % 65536
                if diff > 64:
                    # Neustart des Gegners: Fenster zuruecksetzen
                    seq.clear()
                    seq.append(int(hello.seq))
                    n.rx_quality = 1.0
                elif diff >= 1:
                    seq.append(int(hello.seq))
                    expected = (seq[-1] - seq[0] + 1) % 65536
                    n.rx_quality = len(seq) / expected
                # diff == 0: Duplikat, Qualitaet unveraendert
            # Bidirektionalitaet: eigenes Rufzeichen in hello.items?
            # Bei Fenster-HELLO (Flag w) ohne eigenes Rufzeichen bleibt der
            # bestehende Zustand bis zum Ablauf der Gueltigkeit erhalten.
            windowed, _ = parse_flags(n.flags)
            heard = False
            quality = -1
            for item in (hello.items or ()):
                if _normalize_call(item.call) == self.own_call:
                    heard = True
                    quality = item.quality
                    break
            if heard:
                n.they_hear_me = True
                n.their_quality = quality
                n.they_hear_me_at = now
            elif not windowed:
                n.they_hear_me = False
                n.their_quality = -1
                n.they_hear_me_at = 0.0
            return n

    def observe_frame(self, src, port, medium, direct: bool) -> None:
        """Passiven Frame beobachten; nur UKW direkt erzeugt/frischt Nachbarn."""
        src = _normalize_call(src)
        if not _valid_call(src) or src == self.own_call:
            with self._lock:
                self.stats["ignored"] += 1
            return None
        if medium != "UKW":
            if (medium or "").upper().split(":", 1)[0] in ("HAMNET", "KW"):
                # Gespiegelte Frames duerfen keine UKW-Nachbarschaft erzeugen
                with self._lock:
                    self.stats["ignored"] += 1
            return None
        if not direct:
            return None
        now = self._clock()
        with self._lock:
            key = (src, medium)
            n = self._table.get(key)
            if n is None:
                n = self._make(src, medium, port, now, heard_only=True)
                self._table[key] = n
            else:
                n.last_heard = now
                n.port = port
            # Ein passiver Frame veraendert they_hear_me nie.
        return None

    def drop_base(self, base: str, medium: str, ports=None) -> list:
        """Alle Nachbarn eines Grundrufs auf einem Medium entfernen (0.47.92:
        HAMNET-Server-Client abgemeldet).  ``ports`` beschraenkt auf bestimmte
        Portnamen (z. B. nur der Server-Port).  Liefert die Rufzeichen."""
        base = _normalize_call(base).split("-")[0]
        medium = (medium or "").upper()
        allowed = set(ports) if ports is not None else None
        removed = []
        with self._lock:
            for key in list(self._table):
                call, med = key
                if med != medium or call.split("-")[0] != base:
                    continue
                n = self._table[key]
                if allowed is not None and n.port not in allowed:
                    continue
                del self._table[key]
                self._seq.pop(key, None)
                if call not in removed:
                    removed.append(call)
        return removed

    def link_alive(self, base: str, medium: str, ports=None) -> list:
        """Eine offene Verbindung beweist die Erreichbarkeit: bereits per HELLO
        bestaetigte Nachbarn mit diesem Grundrufzeichen auf dem Medium frischen
        (0.47.19).  Neue Nachbarn entstehen daraus nie.  ``ports`` (0.47.92)
        beschraenkt auf Nachbarn bestimmter Portnamen.  Liefert die Rufzeichen."""
        base = _normalize_call(base).split("-")[0]
        allowed = set(ports) if ports is not None else None
        now = self._clock()
        hit = []
        with self._lock:
            for (call, med), n in self._table.items():
                if med != medium or call.split("-")[0] != base:
                    continue
                if allowed is not None and n.port not in allowed:
                    continue
                if n.heard_only or n.last_hello <= 0.0:
                    continue
                n.last_heard = now
                n.last_hello = now
                if n.they_hear_me:
                    n.they_hear_me_at = now
                hit.append(call)
        return hit

    def expire(self) -> list:
        """Entfernt abgelaufene Eintraege und verdraengt bei max_entries."""
        now = self._clock()
        removed = []
        with self._lock:
            for key in list(self._table):
                n = self._table[key]
                if now - n.last_heard > n._valid_s:
                    del self._table[key]
                    self._seq.pop(key, None)
                    removed.append(key)
            while len(self._table) > self.max_entries:
                key = min(self._table, key=lambda k: (
                    self._table[k].last_heard, self._table[k].first_seen))
                del self._table[key]
                self._seq.pop(key, None)
                removed.append(key)
            return removed

    def get(self, call, medium=None) -> Optional[Neighbor]:
        """Nachbar abrufen; ohne medium den besten (UKW > HAMNET > KW)."""
        call = _normalize_call(call)
        with self._lock:
            if medium is not None:
                return self._table.get((call, medium))
            for m in ("UKW", "HAMNET", "KW"):
                n = self._table.get((call, m))
                if n is not None:
                    return n
            # portgetrennte HAMNET-Medien (Kaskade): HAMNET:<PORT> -
            # den frischesten (bidirektionalen) Eintrag nehmen
            cands = [n for (c, m), n in self._table.items()
                     if c == call and str(m).startswith("HAMNET:")]
            if cands:
                return max(cands, key=lambda n: (bool(n.bidir), n.last_heard))
            return None

    def neighbors(self) -> list:
        """Alle Nachbarn, sortiert nach Rufzeichen."""
        with self._lock:
            return sorted(self._table.values(),
                          key=lambda n: (n.call, n.medium))

    def bidirectional(self) -> list:
        """Alle bidirektionalen Nachbarn."""
        with self._lock:
            return sorted((n for n in self._table.values() if n.bidir),
                          key=lambda n: (n.call, n.medium))

    def hello_items(self, medium="UKW", limit=MAX_ITEMS) -> list:
        """HELLO-Eintraege; bidirektionale zuerst.

        Seit 0.47.17 aus ALLEN Medien: ein Gateway (UKW + HAMNET) meldet auf
        jedem Medium auch die Nachbarn der anderen Medien, damit die Gegenstelle
        die 2-Hop-Route ueber das Gateway lernt.  Das ist ohne Rundlauf moeglich,
        denn ein HELLO enthaelt nur direkte Nachbarn, nie gelernte Routen.
        ``medium`` bleibt nur der Aufrufschnittstelle wegen erhalten."""
        now = self._clock()
        with self._lock:
            best = {}
            for n in self._table.values():
                if now - n.last_heard > n._valid_s:
                    continue
                quality = -1 if n.heard_only else int(round(n.rx_quality * 9))
                item = HelloItem(call=n.call, bidir=n.bidir, quality=quality)
                cur = best.get(n.call)
                # Gleiche Station auf zwei Medien: den besseren Eintrag melden
                if cur is None or (item.bidir, item.quality) > (cur.bidir, cur.quality):
                    best[n.call] = item
            items = sorted(best.values(), key=lambda it: (not it.bidir, it.call))
            return items[:limit]

    def snapshot(self) -> list:
        """Zustand als Liste von Dicts (Monotonie-Zeiten, bidir/age berechnet)."""
        now = self._clock()
        with self._lock:
            out = []
            for key in sorted(self._table):
                n = self._table[key]
                out.append({
                    "call": n.call, "medium": n.medium, "port": n.port,
                    "first_seen": n.first_seen, "last_heard": n.last_heard,
                    "last_hello": n.last_hello, "hellos": n.hellos,
                    "rx_quality": n.rx_quality,
                    "they_hear_me": n.they_hear_me,
                    "they_hear_me_at": n.they_hear_me_at,
                    "their_quality": n.their_quality, "flags": n.flags,
                    "heard_only": n.heard_only, "bidir": n.bidir,
                    "age": now - n.last_heard,
                })
            return out

    def export(self, wall=time.time) -> list:
        """Persistenz-Datensaetze mit Wanduhr-Zeiten."""
        now_mono = self._clock()
        now_wall = wall()
        offset = now_mono - now_wall

        def to_wall(mono: float) -> float:
            return 0.0 if mono <= 0.0 else mono - offset

        with self._lock:
            out = []
            for key in sorted(self._table):
                n = self._table[key]
                out.append({
                    "call": n.call, "medium": n.medium, "port": n.port,
                    "first_seen": to_wall(n.first_seen),
                    "last_heard": to_wall(n.last_heard),
                    "last_hello": to_wall(n.last_hello),
                    "hellos": n.hellos, "rx_quality": n.rx_quality,
                    "they_hear_me": n.they_hear_me,
                    "they_hear_me_at": to_wall(n.they_hear_me_at),
                    "their_quality": n.their_quality, "flags": n.flags,
                    "heard_only": n.heard_only,
                })
            return out

    def restore(self, records, wall=time.time) -> int:
        """Datensaetze uebernehmen; liefert Anzahl wiederhergestellter Nachbarn."""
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

        def as_int(v, default: int) -> int:
            try:
                return int(v)
            except (TypeError, ValueError):
                return default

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
                call = _normalize_call(rec.get("call", ""))
                medium = rec.get("medium", "")
                if not _valid_call(call) or not (
                        medium in ("UKW", "HAMNET", "KW")
                        or str(medium).startswith("HAMNET:")):
                    continue
                n = Neighbor(
                    call=call, medium=medium,
                    port=str(rec.get("port", "") or ""),
                    first_seen=to_mono(rec.get("first_seen"), now_mono),
                    last_heard=to_mono(rec.get("last_heard"), now_mono),
                    last_hello=to_mono(rec.get("last_hello"), 0.0),
                    hellos=as_int(rec.get("hellos"), 0),
                    rx_quality=min(1.0, max(0.0, as_float(rec.get("rx_quality"), 0.0))),
                    they_hear_me=bool(rec.get("they_hear_me", False)),
                    they_hear_me_at=to_mono(rec.get("they_hear_me_at"), 0.0),
                    their_quality=as_int(rec.get("their_quality"), -1),
                    flags=str(rec.get("flags", "") or ""),
                    heard_only=bool(rec.get("heard_only", False)),
                )
                n._clock = self._clock
                n._valid_s = _neighbor_valid_s(self.valid_s, n.flags)
                self._table[(call, medium)] = n
                count += 1
            return count
