"""HELLO-Frames fuer Mesh-Routing Phase 1 (passiv).

Wire-Format (AX.25-UI, Info-Feld, ASCII, max. 240 Byte):

    GNOS/1 MESH H1 <seq> <flags> <items>

Details siehe docs/mesh-routing-phase1-spec.md, Abschnitt 1. Es wird nur der
Typ H1 (HELLO, Version 1) verstanden; andere Typen/Versionen liefern in
parse() None (Phase 2 ergaenzt R, P, E).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

PREFIX = "GNOS/1 MESH "
MAX_INFO = 240
MAX_ITEMS = 32

# Rufzeichen: 1-6 Grossbuchstaben/Ziffern, optionale SSID 0..15.
_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}(-([0-9]|1[0-5]))?$")
# Sequenznummer: 0..65535, rein dezimal.
_SEQ_RE = re.compile(r"^[0-9]{1,5}$")
# Flags: "-" (keine) oder Kleinbuchstaben ohne Trennzeichen.
_FLAGS_RE = re.compile(r"^[a-z]+$")
# Takt-Klassen a..z: a=100 s, jede Stufe +20 %, z=9540 s.
INTERVAL_CLASSES = tuple(int(round(100 * (1.2 ** k))) for k in range(26))


def class_seconds(letter: str) -> float:
    """Sekundenwert einer Takt-Klasse a..z."""
    if not isinstance(letter, str) or len(letter) != 1 or not ("a" <= letter <= "z"):
        raise ValueError(f"invalid interval class: {letter!r}")
    return float(INTERVAL_CLASSES[ord(letter) - ord("a")])


def interval_class(seconds: float) -> str:
    """Kleinste Takt-Klasse a..z, deren Sekunden >= seconds (Deckel z)."""
    for idx, val in enumerate(INTERVAL_CLASSES):
        if val >= seconds:
            return chr(ord("a") + idx)
    return "z"


def parse_flags(flags: str) -> tuple[bool, Optional[float]]:
    """Liest HELLO-Flags (w=Fenster, v<L>=Taktklasse); wirft nie."""
    if not isinstance(flags, str) or not flags or flags == "-":
        return (False, None)
    windowed = False
    interval_s: Optional[float] = None
    i = 0
    n = len(flags)
    while i < n:
        ch = flags[i]
        if ch == "v":
            if i + 1 < n and "a" <= flags[i + 1] <= "z":
                interval_s = class_seconds(flags[i + 1])
                i += 2
                continue
        elif ch == "w":
            windowed = True
        i += 1
    return (windowed, interval_s)


def build_flags(windowed: bool, interval_s: Optional[float]) -> str:
    """Baut HELLO-Flags aus Kleinbuchstaben: m[w][v<L>]."""
    out = "m"
    if windowed:
        out += "w"
    if interval_s is not None:
        out += "v" + interval_class(interval_s)
    return out


def is_client(flags: str) -> bool:
    """Endstation/Client-Flag ``c`` (kein Mail-Transit/kein Forwarder).

    ``c`` direkt nach ``v`` ist eine Taktklasse (v<c>) und kein Client-Flag.
    """
    if not isinstance(flags, str) or not flags or flags == "-":
        return False
    i = 0
    n = len(flags)
    while i < n:
        ch = flags[i]
        if ch == "v":
            if i + 1 < n and "a" <= flags[i + 1] <= "z":
                i += 2
                continue
        elif ch == "c":
            return True
        i += 1
    return False


@dataclass(frozen=True)
class HelloItem:
    """Ein Nachbar in der HELLO-Liste."""

    call: str
    bidir: bool = False
    quality: int = -1


@dataclass(frozen=True)
class Hello:
    """Ein geparster HELLO-Frame."""

    seq: int
    flags: str
    items: tuple[HelloItem, ...]


def valid_call(call: str) -> bool:
    """True, wenn `call` nach upper() ein gueltiges Rufzeichen ist."""
    if not isinstance(call, str):
        return False
    return _CALL_RE.match(call.upper()) is not None


def is_mesh_text(text: str) -> bool:
    """True, wenn der Text mit dem Mesh-Praefix beginnt."""
    return isinstance(text, str) and text.startswith(PREFIX)


def _normalize_call(call: str) -> Optional[str]:
    """Normalisiert ein Rufzeichen (gross, SSID 0 entfernt) oder liefert None."""
    if not isinstance(call, str):
        return None
    call = call.strip().upper()
    if call.endswith("-0"):
        call = call[:-2]
    if not valid_call(call):
        return None
    return call


def _format_item(item: HelloItem) -> str:
    """Formatiert ein HelloItem fuer das Wire-Format ([+]CALL[/q])."""
    text = item.call
    if item.bidir:
        text = "+" + text
    if item.quality != -1:
        text += "/" + str(item.quality)
    return text


def encode_hello(
    seq: int,
    flags: str,
    items: Iterable[HelloItem],
    max_bytes: int = MAX_INFO,
) -> str:
    """Baut einen HELLO-Frame; kuerzt Items von hinten, bis es passt.

    Ungueltige Rufzeichen, doppelte Eintraege und ungueltige Guetewerte
    (ausser -1..9) werden weggelassen.
    """
    if not isinstance(flags, str) or flags == "":
        flags = "-"
    head = f"{PREFIX}H1 {seq} {flags} "
    valid_items: list[HelloItem] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, HelloItem):
            continue
        call = _normalize_call(item.call)
        if call is None or call in seen:
            continue
        quality = item.quality
        if quality != -1 and not 0 <= quality <= 9:
            continue
        seen.add(call)
        valid_items.append(
            HelloItem(call=call, bidir=bool(item.bidir), quality=quality)
        )
    encoded = [_format_item(item) for item in valid_items]
    while encoded:
        candidate = head + ",".join(encoded)
        if len(candidate) <= max_bytes:
            return candidate
        encoded.pop()
    return head + "-"


def _parse_item(token: str) -> Optional[HelloItem]:
    """Liest ein Item `[+]CALL[/q]`; ungueltige Bestandteile -> None."""
    if not token:
        return None
    bidir = False
    if token.startswith("+"):
        bidir = True
        token = token[1:]
    quality = -1
    if "/" in token:
        call, tail = token.rsplit("/", 1)
        if len(tail) == 1 and "0" <= tail <= "9":
            quality = int(tail)
        else:
            return None
    else:
        call = token
    call = _normalize_call(call)
    if call is None:
        return None
    return HelloItem(call=call, bidir=bidir, quality=quality)


def parse(text: str) -> Optional[Hello]:
    """Liest einen HELLO-Frame; tolerant, wirft nie eine Exception.

    Liefert None bei falschem Praefix, unbekanntem Typ/Version, Sequenz
    ausserhalb 0..65535, ungueltigen Flags oder Text laenger als 300 Zeichen.
    Ungueltige oder doppelte Items werden einzeln verworfen, mehr als
    MAX_ITEMS werden ignoriert.
    """
    if not isinstance(text, str):
        return None
    text = text.strip()
    if len(text) > 300 or not text.startswith(PREFIX):
        return None
    parts = text[len(PREFIX):].split()
    if len(parts) != 4:
        return None
    typ, seq_text, flags, items_text = parts
    if typ != "H1":
        return None
    if not _SEQ_RE.match(seq_text):
        return None
    seq = int(seq_text)
    if not 0 <= seq <= 65535:
        return None
    if flags != "-" and not _FLAGS_RE.match(flags):
        return None
    if items_text == "-":
        return Hello(seq=seq, flags=flags, items=())
    collected: list[HelloItem] = []
    seen: set[str] = set()
    for token in items_text.split(","):
        if len(collected) >= MAX_ITEMS:
            break
        item = _parse_item(token)
        if item is None or item.call in seen:
            continue
        seen.add(item.call)
        collected.append(item)
    return Hello(seq=seq, flags=flags, items=tuple(collected))


# -- Phase 2: DSR-Frames (RREQ, RREP, RERR) ------------------------------
#
#   GNOS/1 MESH Q1 <orig> <rid> <target> <ttl> <path>      Routensuche (RREQ)
#   GNOS/1 MESH P1 <nh> <orig> <rid> <flags> <path>         Antwort (RREP)
#   GNOS/1 MESH E1 <ttl> <a> <b>                            Linkfehler (RERR)
#
# ``path`` = kommagetrennte Stationen oder ``-``; beim RREQ die Zwischen-
# stationen nach ``orig`` (ohne orig und Empfaenger), beim RREP der volle Weg
# nach ``orig`` bis zum Ziel.  ``ttl`` beim RREQ = noch erlaubte Hops
# (Empfaenger leitet nur bei ttl > 1 weiter), ``flags`` = ``-`` oder ``c``
# (Antwort aus dem Route Cache einer Zwischenstation).

MAX_PATH = 32
MAX_TTL = 32


@dataclass(frozen=True)
class Rreq:
    orig: str
    rid: int
    target: str
    ttl: int
    path: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rrep:
    nh: str
    orig: str
    rid: int
    path: tuple[str, ...]
    flags: str = "-"


@dataclass(frozen=True)
class Rerr:
    ttl: int
    a: str
    b: str


def _check_call(call: str) -> str:
    norm = _normalize_call(call)
    if norm is None:
        raise ValueError(f"invalid callsign: {call!r}")
    return norm


def _check_path(path: Iterable[str], allow_empty: bool) -> tuple[str, ...]:
    out = tuple(_check_call(c) for c in path)
    if len(out) > MAX_PATH or len(set(out)) != len(out):
        raise ValueError("invalid path")
    if not out and not allow_empty:
        raise ValueError("empty path")
    return out


def _fit(text: str) -> str:
    if len(text) > MAX_INFO:
        raise ValueError("frame too long")
    return text


def encode_rreq(q: Rreq) -> str:
    """RREQ-Text; ``ValueError`` bei ungueltigen Feldern oder zu langem Frame."""
    if not 0 <= q.rid <= 65535 or not 1 <= q.ttl <= MAX_TTL:
        raise ValueError("invalid rid/ttl")
    path = _check_path(q.path, True)
    return _fit(f"{PREFIX}Q1 {_check_call(q.orig)} {q.rid} {_check_call(q.target)} "
                f"{q.ttl} {','.join(path) or '-'}")


def encode_rrep(p: Rrep) -> str:
    if not 0 <= p.rid <= 65535 or p.flags not in ("-", "c"):
        raise ValueError("invalid rid/flags")
    path = _check_path(p.path, False)
    return _fit(f"{PREFIX}P1 {_check_call(p.nh)} {_check_call(p.orig)} {p.rid} "
                f"{p.flags} {','.join(path)}")


def encode_rerr(e: Rerr) -> str:
    if not 1 <= e.ttl <= MAX_TTL:
        raise ValueError("invalid ttl")
    return _fit(f"{PREFIX}E1 {e.ttl} {_check_call(e.a)} {_check_call(e.b)}")


def _parse_path(token: str, allow_empty: bool) -> Optional[tuple[str, ...]]:
    if token == "-":
        return () if allow_empty else None
    calls = [_normalize_call(c) for c in token.split(",")]
    if None in calls or len(calls) > MAX_PATH or len(set(calls)) != len(calls):
        return None
    return tuple(calls)  # type: ignore[arg-type]


def _parse_uint(token: str, hi: int, lo: int = 0) -> Optional[int]:
    if not token.isdigit() or len(token) > 5:
        return None
    val = int(token)
    return val if lo <= val <= hi else None


def parse_any(text: str):
    """Liest HELLO, RREQ, RREP oder RERR; sonst ``None``.  Wirft nie."""
    try:
        if not isinstance(text, str):
            return None
        text = text.strip()
        if len(text) > 300 or not text.startswith(PREFIX):
            return None
        parts = text[len(PREFIX):].split()
        if not parts:
            return None
        kind = parts[0]
        if kind == "H1":
            return parse(text)
        if kind == "Q1" and len(parts) == 6:
            orig, target = _normalize_call(parts[1]), _normalize_call(parts[3])
            rid, ttl = _parse_uint(parts[2], 65535), _parse_uint(parts[4], MAX_TTL, 1)
            path = _parse_path(parts[5], True)
            if None in (orig, target, rid, ttl, path) or orig == target:
                return None
            if orig in path or target in path:
                return None
            return Rreq(orig, rid, target, ttl, path)
        if kind == "P1" and len(parts) == 6:
            nh, orig = _normalize_call(parts[1]), _normalize_call(parts[2])
            rid = _parse_uint(parts[3], 65535)
            path = _parse_path(parts[5], False)
            if None in (nh, orig, rid, path) or parts[4] not in ("-", "c"):
                return None
            if orig in path:
                return None
            return Rrep(nh, orig, rid, path, parts[4])
        if kind == "E1" and len(parts) == 4:
            ttl = _parse_uint(parts[1], MAX_TTL, 1)
            a, b = _normalize_call(parts[2]), _normalize_call(parts[3])
            if None in (ttl, a, b) or a == b:
                return None
            return Rerr(ttl, a, b)
    except Exception:
        return None
    return None
