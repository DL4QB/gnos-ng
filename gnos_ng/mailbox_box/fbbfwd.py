"""FBB-/RLI-Forward (Store and Forward) gegen OpenBCM 1.13.

Reine Zustandsmaschine ohne Socket-/Link-E/A: die Sitzung bekommt
Eingabezeilen (:meth:`FbbForwardSession.feed_line`) bzw. -Bytes
(:meth:`FbbForwardSession.feed_raw`) und schreibt Ausgaben ueber ein
transportunabhaengiges ``LineTransport``-Protokoll (``send_line`` /
``send_raw``) oder die gleichnamigen Callbacks.

Protokoll: ``docs/openbcm-forward-protokoll.md`` (kein OpenBCM-Code
uebernommen).  Stufe 1: FBB unkomprimiert (kein ``B``/``D`` in der eigenen
SID), dazu RLI/ASCII als Rueckfall, wenn der Partner kein ``F`` meldet.

Code-Kommentare deutsch ohne Umlaute; Programmmeldungen/Logs englisch.
"""

from __future__ import annotations

import calendar
import configparser
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol

from .store import BoxMessage, BoxStore, base_call
from .users import valid_bbs_address, valid_call

MAX_PROPOSALS = 5          # 1..5 Vorschlaege je Block
MAX_TITLE = 80             # Titelzeile hoechstens 80 Zeichen
MAX_BID = 12               # BID hoechstens 12 Zeichen
MAX_FWD_MSG_BYTES = 512 * 1024  # Groessenlimit je weitergeleiteter Nachricht
DEFAULT_INTERVAL = 6 * 3600.0   # s ohne Angabe: alle 6 Stunden


# -- Zeichensatz -----------------------------------------------------------

def decode_fwd_bytes(data: bytes) -> str:
    """Eingehende Bytes: erst UTF-8, dann CP437, dann Latin-1."""
    if isinstance(data, str):
        return data
    for enc in ("utf-8", "cp437", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, ValueError):
            continue
    return data.decode("latin-1", "replace")


def encode_fwd_text(text: str) -> bytes:
    """Ausgehender Text: Latin-1 mit Ersatzzeichen."""
    return (text or "").encode("latin-1", "replace")


# -- SID -------------------------------------------------------------------

_SID_RE = re.compile(r"^>?\s*\[([^\]]+)\]$")


@dataclass(frozen=True)
class SidInfo:
    """Partner-SID: Name, Version und Optionsbuchstaben (inkl. ``$``)."""
    name: str
    version: str
    options: frozenset

    def has(self, letter: str) -> bool:
        return letter.upper() in self.options

    @property
    def fbb(self) -> bool:
        return self.has("F")

    @property
    def bid(self) -> bool:
        return "$" in self.options


def make_sid(version: str) -> str:
    """Eigene SID: ``[GNOS-<version>-FHM$]`` (F=FBB, H=Adressen, M=MID, $=BID)."""
    return f"[GNOS-{version}-FHM$]"


def parse_sid(line: str) -> Optional[SidInfo]:
    """Partner-SID auswerten; fuehrende ``>`` werden ueberlesen."""
    text = (line or "").strip()
    m = _SID_RE.match(text)
    if not m:
        return None
    inner = m.group(1)
    name, _, rest = inner.partition("-")
    version, _, options = rest.partition("-")
    if not name or not version:
        return None
    return SidInfo(name=name, version=version,
                   options=frozenset(options.upper()))


# -- R:-Zeilen -------------------------------------------------------------

_R_TS = re.compile(r"(\d{6})/(\d{4})Z")
_R_ADDR = re.compile(r"@:\s*([A-Z0-9]+)")


def has_r_loop(body: str, own_call: str) -> bool:
    """Grundrufzeichen schon in einer ``R:``-Zeile (Schleife)?

    Prueft ``@:<haddr>`` (erste Komponente ist das Rufzeichen) und
    ``R:... @<call>``.
    """
    base = base_call(own_call)
    if not base:
        return False
    for line in (body or "").splitlines():
        upper = line.strip().upper()
        if not upper.startswith("R:"):
            continue
        m = _R_ADDR.search(upper)
        if m and m.group(1) == base:
            return True
        m = re.search(r"@\s*([A-Z0-9]+)", upper)
        if m and m.group(1) == base:
            return True
    return False


def first_r_timestamp(body: str) -> Optional[float]:
    """``YYMMDD/HHMMZ`` aus der ersten ``R:``-Zeile als UTC-Epoche."""
    for line in (body or "").splitlines():
        if not line.strip().upper().startswith("R:"):
            continue
        m = _R_TS.search(line)
        if not m:
            continue
        try:
            t = time.strptime(m.group(1) + m.group(2), "%y%m%d%H%M")
        except ValueError:
            return None
        return calendar.timegm(t)
    return None


def prepend_r_line(body: str, haddress: str, msg_no: int,
                   ts: Optional[float] = None, bid: str = "") -> str:
    """Eigene ``R:``-Zeile oben anfuegen (UTC-Zeit, ``@:``-Adresse, ``#:``-Nr, ``$:``-BID).

    Steht darunter noch keine ``R:``-Zeile, trennt eine Leerzeile den
    Header-Block vom Nachrichtentext (FBB/OpenBCM/BPQMail-Standard).
    """
    ts = time.time() if ts is None else ts
    stamp = time.strftime("%y%m%d/%H%MZ", time.gmtime(ts))
    haddr = (haddress or "").strip().upper()
    parts = [f"R:{stamp}", f"@:{haddr}" if haddr else "", f"#:{msg_no}"]
    if bid:
        parts.append(f"$:{bid.strip().upper()}")
    line = " ".join(p for p in parts if p)
    if not body:
        return line
    if body.lstrip().upper().startswith("R:"):
        return f"{line}\n{body}"
    return f"{line}\n\n{body}"


def _format_fbb_payload(title: str, body: str) -> bytes:
    """Nachrichtentitel und -text FBB/BPQMail-konform mit CRLF und Ctrl-Z kodieren."""
    clean_title = " ".join((title or "").replace("\x1a", "").split())[:MAX_TITLE] or "-"
    clean_body = (body or "").replace("\x1a", "")
    norm_body = clean_body.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    return encode_fwd_text(f"{clean_title}\r\n{norm_body}\r\n\x1a\r\n")


def make_bid(msg_no: int, base_call: str) -> str:
    """``<no>_<Grundrufzeichen>``, hoechstens 12 Zeichen."""
    base = str(base_call or "").strip().upper().split("-")[0]
    return f"{msg_no}_{base}"[:MAX_BID]


# -- Vorschlaege und Pruefsumme --------------------------------------------

@dataclass
class Proposal:
    verb: str = "FB"          # FA | FB | FD
    typ: str = "B"            # B = Bulletin, P = Personal
    sender: str = ""
    target: str = ""          # z. B. "@DL" oder "@"
    board: str = ""
    bid: str = ""
    size: int = 0
    lifetime: Optional[int] = None

    def line(self) -> str:
        parts = [self.verb, self.typ, self.sender, self.target, self.board,
                 self.bid, str(self.size)]
        if self.lifetime is not None:
            parts.append(str(self.lifetime))
        return " ".join(parts)


def parse_proposal(line: str) -> Optional[Proposal]:
    """``FA/FB/FD <Typ> <Von> <@BBS> <Board> <BID> <Bytes> [<Lifetime>]``."""
    parts = (line or "").strip().split()
    if not parts or parts[0].upper() not in ("FA", "FB", "FD"):
        return None
    verb = parts[0].upper()
    rest = parts[1:]
    if len(rest) < 6:
        return None
    try:
        size = int(rest[5])
    except ValueError:
        return None
    lifetime = None
    if len(rest) > 6:
        try:
            lifetime = int(rest[6])
        except ValueError:
            lifetime = None
    return Proposal(verb=verb, typ=rest[0], sender=rest[1], target=rest[2],
                    board=rest[3], bid=rest[4], size=size, lifetime=lifetime)


def proposal_checksum(lines: list[str]) -> int:
    """``(-sum(bytes_with_CR)) & 0xFF`` ueber die Vorschlagszeilen."""
    total = 0
    for line in lines:
        total += sum(line.encode("latin-1", "replace")) + 0x0D
    return (-total) & 0xFF


# -- Konfiguration ---------------------------------------------------------

@dataclass
class BoardRule:
    board: str            # FBB-Boardname (z. B. "TECH")
    rubric: str           # gnos-Rubrik (z. B. "Technik")
    direction: str = "both"   # in | out | both
    target: str = "*"     # Ziel (z. B. "@DL", "@EU", "*")

    def allows(self, direction: str) -> bool:
        return self.direction in (direction, "both")


@dataclass
class FwdPartner:
    call: str
    path: str = ""
    password: str = ""
    schedule: str = ""
    enabled: bool = True
    boards: list = field(default_factory=list)
    unknown_board: str = ""
    mycall: str = ""
    max_age_days: int = 0

    def rules_for(self, direction: str) -> list[BoardRule]:
        return [r for r in self.boards if r.allows(direction)]

    def rule_for_board(self, board: str, direction: str) -> Optional[BoardRule]:
        for rule in self.boards:
            if rule.allows(direction) and rule.board.upper() == (board or "").upper():
                return rule
        return None


@dataclass
class FwdConfig:
    partners: list = field(default_factory=list)
    haddress: str = ""
    call: str = ""

    def partner(self, call: str) -> Optional[FwdPartner]:
        base = base_call(call)
        for p in self.partners:
            if base_call(p.call) == base:
                return p
        return None


def parse_bool(text: str, default: bool = True) -> bool:
    v = str(text).strip().lower()
    if v in ("1", "yes", "true", "on"):
        return True
    if v in ("0", "no", "false", "off"):
        return False
    return default


def parse_board_rule(text: str) -> Optional[BoardRule]:
    parts = (text or "").strip().split(":")
    if len(parts) < 2:
        return None
    board = parts[0].strip()
    rubric = parts[1].strip()
    direction = parts[2].strip().lower() if len(parts) > 2 else "both"
    target = parts[3].strip() if len(parts) > 3 else "*"
    if not board or not rubric:
        return None
    if direction not in ("in", "out", "both"):
        direction = "both"
    if not target:
        target = "*"
    return BoardRule(board=board, rubric=rubric, direction=direction, target=target)


def parse_boards(text: str) -> list[BoardRule]:
    out = []
    for part in (text or "").replace(";", ",").split(","):
        rule = parse_board_rule(part)
        if rule is not None:
            out.append(rule)
    return out


def load_fwd_config(path) -> FwdConfig:
    """``bbs_fwd.ini`` lesen; ohne Datei ist der Forward aus (keine Partner)."""
    path = Path(path)
    if not path.is_file():
        return FwdConfig()
    cp = configparser.ConfigParser(allow_no_value=True)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return FwdConfig()
    haddress = ""
    own_call = ""
    if cp.has_section("forward"):
        haddress = cp.get("forward", "haddress", fallback="").strip()
        own_call = cp.get("forward", "call", fallback="").strip().upper()
    partners: list[FwdPartner] = []
    for sec in cp.sections():
        if not sec.lower().startswith("partner:"):
            continue
        call = sec.split(":", 1)[1].strip()
        if not call:
            continue
        partners.append(FwdPartner(
            call=cp.get(sec, "call", fallback=call).strip() or call,
            path=cp.get(sec, "path", fallback="").strip(),
            password=cp.get(sec, "password", fallback="").strip(),
            schedule=cp.get(sec, "schedule", fallback="").strip(),
            enabled=parse_bool(cp.get(sec, "enabled", fallback="yes"), True),
            boards=parse_boards(cp.get(sec, "boards", fallback="")),
            unknown_board=cp.get(sec, "unknown_board", fallback="").strip(),
            mycall=cp.get(sec, "mycall", fallback="").strip().upper(),
            max_age_days=max(0, cp.getint(sec, "max_age_days", fallback=0)),
        ))
    return FwdConfig(partners=partners, haddress=haddress, call=own_call)


# -- Zeitplan --------------------------------------------------------------

def next_fwd_ts(schedule: str, now: float) -> float:
    """Naechster Lauf: ``HH:MM`` taeglich, Zahl = Minuten, leer = 6 h."""
    s = (schedule or "").strip()
    if not s:
        return now + DEFAULT_INTERVAL
    from .sync import parse_hhmm, next_schedule_ts
    if parse_hhmm(s):
        return next_schedule_ts(s, now)
    try:
        minutes = int(s)
    except ValueError:
        return now + DEFAULT_INTERVAL
    return now + max(1, minutes) * 60.0


class FwdScheduler:
    """Einfache Zeitplan-Verwaltung je Partner (``due`` / ``mark_done``)."""

    def __init__(self, now: Optional[float] = None) -> None:
        self._now = time.time() if now is None else now
        self._next: dict[str, float] = {}
        self._schedule: dict[str, str] = {}

    def set_schedule(self, partner: str, schedule: str,
                     now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self._schedule[partner] = schedule
        self._next[partner] = next_fwd_ts(schedule, now)

    def due(self, now: Optional[float] = None) -> list[str]:
        now = time.time() if now is None else now
        return sorted(p for p, ts in self._next.items() if ts and now >= ts)

    def mark_done(self, partner: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self._next[partner] = next_fwd_ts(self._schedule.get(partner, ""), now)


# -- Transportprotokoll ----------------------------------------------------

class LineTransport(Protocol):
    """Transport der Forward-Sitzung: Textzeile bzw. Rohbytes senden."""
    def send_line(self, line: str) -> None: ...
    def send_raw(self, data: bytes) -> None: ...


_BBS_CALL_RE = re.compile(r"^[A-Z0-9]{1,7}(?:-[0-9]{1,2})?$")
_BBS_HADDR_RE = re.compile(r"^[A-Z0-9]{3,7}(?:-[0-9]{1,2})?(?:\.#[A-Z0-9.]+)?$")
_WP_LINE_RE = re.compile(
    r"^\s*(?:On\s+\d+\s+)?([A-Z0-9]{3,7})(?:/[A-Z])?\s+@\s*([A-Z0-9]{3,7}(?:-[0-9]{1,2})?(?:\.#[A-Z0-9.]+)?)",
    re.IGNORECASE,
)


def parse_bbs_address(addr: str) -> Optional[tuple[str, str]]:
    """Parst ``CALL@BBS`` (z. B. ``DL4QB@DB0SEP`` oder ``DL1ABC@DB0RES.#NRW.DEU.EU``).

    Internet-Adressen wie ``user@gmail.com`` haben keinen ``#``-H-Adress-Teil
    und werden bewusst nicht als BBS-Adresse erkannt.
    """
    raw = (addr or "").strip().upper()
    if raw.count("@") != 1:
        return None
    call_part, _, bbs_part = raw.partition("@")
    call_part = call_part.strip()
    bbs_part = bbs_part.strip()
    if not call_part or not bbs_part:
        return None
    if not _BBS_CALL_RE.match(call_part):
        return None
    if not _BBS_HADDR_RE.match(bbs_part):
        return None
    return call_part, bbs_part


def _is_own_bbs(target: str, own_call: str, haddress: str = "") -> bool:
    t = (target or "").strip().lstrip("@").upper()
    if not t:
        return False
    if haddress and t == haddress.strip().upper():
        return True
    own_base = base_call(own_call).upper()
    t_base = base_call(t.split(".", 1)[0]).upper()
    return bool(own_base and t_base == own_base)


def _strip_r_headers(body: str) -> str:
    """Entfernt fuehrende ``R:``-Forward-Kopfzeilen fuer die GNOS-Postfach-Zustellung."""
    lines = (body or "").splitlines()
    idx = 0
    while idx < len(lines) and lines[idx].startswith("R:"):
        idx += 1
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    return "\n".join(lines[idx:])


@dataclass
class _Sent:
    proposal: Proposal
    msg: Optional[BoxMessage]
    text: bytes
    priv_id: Optional[int] = None


# -- Sitzung ---------------------------------------------------------------

class FbbForwardSession:
    """Zustandsmaschine fuer FBB- und RLI-Forward (ohne Socket-E/A).

    ``role`` = "in" (Gerufener/Slave) oder "out" (Anrufer/Master).  Eingabe
    ueber ``feed_line``/``feed_raw``; Ausgabe ueber ``transport`` oder die
    Callbacks ``send_line``/``send_raw``.
    """

    def __init__(self, store: BoxStore, partner: FwdPartner, own_call: str,
                 haddress: str = "", role: str = "in",
                 transport: Optional[LineTransport] = None,
                 send_line: Optional[Callable[[str], None]] = None,
                 send_raw: Optional[Callable[[bytes], None]] = None,
                 on_store: Optional[Callable[[BoxMessage, str], None]] = None,
                 private_deliver: Optional[Callable[[str, str, str, str], str]] = None,
                 can_route_private: Optional[Callable[[str, str], bool]] = None,
                 log: Optional[Callable[[str], None]] = None,
                 version: str = "0.0.0",
                 send_greeting: bool = True) -> None:
        self.store = store
        self.partner = partner
        self.own_call = base_call(own_call)
        self.haddress = haddress or ""
        self.role = "in" if role not in ("out", "in") else role
        self.version = version
        self.on_store = on_store
        self.private_deliver = private_deliver
        self.can_route_private = can_route_private
        self._log = log or (lambda _s: None)

        if transport is not None:
            self._send_line = transport.send_line
            self._send_raw = transport.send_raw
        else:
            self._send_line = send_line or (lambda _s: None)
            self._send_raw = send_raw or (lambda _b: None)

        self.state = "wait_sid"
        self.mode = "fbb"           # fbb | rli
        self.peer_sid: Optional[SidInfo] = None
        self.finished = False
        self.session_ts = time.time()

        # FBB-Empfang
        self.rx_proposals: list[Proposal] = []
        self._block_lines: list[str] = []
        self.rx_queue: list[Proposal] = []
        self.rx_proposal: Optional[Proposal] = None
        self.rx_title: Optional[str] = None
        self.rx_body: list[str] = []
        self.rx_bytes: int = 0

        # FBB-Ausgang
        self.sent: list[_Sent] = []
        self.pending_sent: list[_Sent] = []
        self._session_skip: set[str] = set()
        self._i_empty = False
        self._rxbuf = ""

        # RLI
        self.rli_current = None
        self._rli_sent: Optional[_Sent] = None

        if self.role == "in" and send_greeting:
            self._send_line(make_sid(version))
            self._send_line(">")

    # -- Eigenschaften -----------------------------------------------------
    @property
    def done(self) -> bool:
        return self.finished or self.state == "done"

    def step(self) -> None:
        """Kein eigener Zeittakt noetig; Eingaben treiben die Maschine."""

    def feed_line(self, line: str) -> None:
        line = (line or "").rstrip("\r\n")
        if self.done:
            return
        if self.state == "wait_sid":
            self._on_sid(line)
            return
        if self.mode == "rli":
            self._feed_rli(line)
        else:
            self._feed_fbb(line)

    def feed_raw(self, data: bytes) -> None:
        if self.done:
            return
        if isinstance(data, str):
            data = data.encode("latin-1", "replace")
        self._rxbuf += decode_fwd_bytes(data)
        self._drain()

    def _drain(self) -> None:
        while not self.done:
            nl = self._rxbuf.find("\n")
            za = self._rxbuf.find("\x1a")
            positions = [p for p in (nl, za) if p >= 0]
            if not positions:
                if len(self._rxbuf) > (1 << 20):
                    self._rxbuf = ""
                return
            pos = min(positions)
            line = self._rxbuf[:pos]
            term = self._rxbuf[pos:pos + 1]
            self._rxbuf = self._rxbuf[pos + 1:]
            if term == "\n":
                if line.endswith("\r"):
                    line = line[:-1]
            else:  # \x1a
                line += "\x1a"
                if self._rxbuf.startswith("\r\n"):
                    self._rxbuf = self._rxbuf[2:]
                elif self._rxbuf.startswith("\n"):
                    self._rxbuf = self._rxbuf[1:]
            self.feed_line(line)

    def close(self) -> None:
        """Verbindung weg: keine halbe Mail speichern, nichts als gesendet markieren."""
        self.finished = True
        self.state = "done"
        self.rx_title = None
        self.rx_body = []
        self.pending_sent = []

    # -- SID ---------------------------------------------------------------
    def _on_sid(self, line: str) -> None:
        sid = parse_sid(line)
        if sid is None:
            return
        self.peer_sid = sid
        if sid.fbb:
            self.mode = "fbb"
            if self.role == "out":
                self._send_line(make_sid(self.version))
                self._begin_send_turn()
            else:
                self.state = "wait_proposal"
        else:
            self.mode = "rli"
            if self.role == "out":
                self._send_line(make_sid(self.version))
                self._begin_rli_send_turn()
            else:
                self.state = "rli_wait"

    # -- FBB ---------------------------------------------------------------
    def _feed_fbb(self, line: str) -> None:
        if self.state == "recv_message":
            self._on_message_line(line)
            return
        verb = line.split(None, 1)[0].upper() if line.strip() else ""
        if verb in ("FA", "FB", "FD", "F>", "FS", "FF", "FQ") or line.startswith("***"):
            self._log(f"BBS fwd rx ({self.partner.call}): {line}")
        if verb in ("FA", "FB", "FD"):
            self._on_proposal_line(line)
        elif verb == "F>":
            self._on_fend(line)
        elif verb == "FS":
            self._on_fs(line)
        elif verb == "FF":
            self._on_ff()
        elif verb == "FQ":
            self._on_fq()
        elif line.startswith("***"):
            self._on_error()
        # sonst: unbekannte Zeile, ignorieren

    def _on_proposal_line(self, line: str) -> None:
        if self.state not in ("wait_proposal", "recv_proposal"):
            return
        if self.state == "wait_proposal":
            self.rx_proposals = []
            self._block_lines = []
            self.state = "recv_proposal"
        if len(self.rx_proposals) >= MAX_PROPOSALS:
            self._send_line("*** too many lines in proposal")
            self._abort()
            return
        prop = parse_proposal(line)
        if prop is None:
            self._send_line("*** invalid proposal")
            self._abort()
            return
        self.rx_proposals.append(prop)
        self._block_lines.append(line)

    def _on_fend(self, line: str) -> None:
        if not self.rx_proposals:
            self._send_line("*** empty proposal")
            self._abort()
            return
        checksum_text = line[2:].strip() if len(line) > 2 else ""
        if checksum_text and not self._check_checksum(checksum_text):
            self._send_line("*** proposal checksum error")
            self._abort()
            return
        # gueltiger Block: unsere zuvor gesendeten Mails gelten als uebernommen
        self._flush_pending_sent()
        statuses: list[str] = []
        queue: list[Proposal] = []
        for prop in self.rx_proposals:
            code, accept = self._decide(prop)
            statuses.append(code)
            if accept:
                queue.append(prop)
        self._send_line("FS " + "".join(statuses))
        self.rx_proposals = []
        if queue:
            self.rx_queue = queue
            self.rx_proposal = self.rx_queue.pop(0)
            self.rx_title = None
            self.rx_body = []
            self.rx_bytes = 0
            self.state = "recv_message"
        else:
            self._begin_send_turn()

    def _check_checksum(self, text: str) -> bool:
        try:
            value = int(text.strip(), 16)
        except ValueError:
            return False
        return (value & 0xFF) == proposal_checksum(self._block_lines)

    def _is_private_for_us(self, prop: Proposal) -> bool:
        if _is_own_bbs(prop.target, self.own_call, self.haddress):
            return True
        if not (prop.target or "").strip() and hasattr(self.store, "get_mybbs"):
            mybbs = self.store.get_mybbs(prop.board)
            if mybbs and _is_own_bbs(mybbs, self.own_call, self.haddress):
                return True
        return False

    def _decide(self, prop: Proposal) -> tuple[str, bool]:
        if prop.size > MAX_FWD_MSG_BYTES:
            self._log(f"fbbfwd: {prop.bid} from {self.partner.call} refused (too large)")
            return "-", False
        if self.store.has_fwd_bid(prop.bid):
            return "-", False
        if (prop.typ or "").upper() == "P":
            if self._is_private_for_us(prop):
                return "+", True
            if self.can_route_private and self.can_route_private(prop.target, self.partner.call):
                return "+", True
            return "-", False
        if self.partner.rule_for_board(prop.board, "in") is None \
                and not self.partner.unknown_board:
            return "-", False
        return "+", True

    def _append_rx_line(self, line: str) -> bool:
        """Haengt eine Rumpfzeile an und bricht bei Ueberschreitung von MAX_FWD_MSG_BYTES ab."""
        self.rx_bytes += len(line.encode("utf-8", errors="replace")) + 1
        if self.rx_bytes > MAX_FWD_MSG_BYTES:
            self._log(f"fbbfwd: message from {self.partner.call} exceeds "
                      f"{MAX_FWD_MSG_BYTES} bytes - aborting")
            self._send_line("*** message too large")
            self._abort()
            return False
        self.rx_body.append(line)
        return True

    def _on_message_line(self, line: str) -> None:
        if self.rx_title is None:
            if line.strip() == "\x1a":
                self.rx_title = "-"
                self._finish_message()
                return
            self.rx_title = line[:MAX_TITLE]
            return
        if "\x1a" in line:
            before = line.split("\x1a", 1)[0]
            if before and not self._append_rx_line(before):
                return
            self._finish_message()
            return
        self._append_rx_line(line)

    def _finish_message(self) -> None:
        prop = self.rx_proposal
        title = self.rx_title or "-"
        body = "\n".join(self.rx_body).rstrip("\n")
        self.rx_title = None
        self.rx_body = []
        self.rx_bytes = 0
        if prop is not None:
            if (prop.typ or "").upper() == "P":
                self._store_private_message(prop, title, body)
            else:
                rule = self.partner.rule_for_board(prop.board, "in")
                if rule is None and not self.partner.unknown_board:
                    self._log(f"BBS fwd: unknown board {prop.board} from "
                              f"{self.partner.call} dropped")
                else:
                    rubric = self._target_rubric(prop.board, rule)
                    self._store_message(prop, rubric, title, body)
        if self.rx_queue:
            self.rx_proposal = self.rx_queue.pop(0)
            self.rx_title = None
            self.rx_body = []
            self.rx_bytes = 0
        else:
            self.rx_proposal = None
            self._begin_send_turn()

    def _target_rubric(self, board: str, rule: Optional[BoardRule]) -> str:
        if rule is not None:
            return rule.rubric
        ub = (self.partner.unknown_board or "").strip()
        if ub == "*":
            clean = (board or "").strip()
            return clean.capitalize() if clean else "Allgemein"
        return ub

    def _store_message(self, prop: Proposal, rubric: str, title: str,
                       body: str) -> None:
        if has_r_loop(body, self.own_call):
            self._log(f"BBS fwd: R-loop from {self.partner.call} - message dropped")
            self._record_bid(prop.bid)
            return
        if self.store.has_fwd_bid(prop.bid):
            return
        created = first_r_timestamp(body) or time.time()
        max_age = int(getattr(self.partner, "max_age_days", 0) or 0)
        if max_age > 0 and (time.time() - created) > max_age * 86400.0:
            self._record_bid(prop.bid)
            self._log(f"BBS fwd: {prop.bid} skipped (older than {max_age}d) "
                      f"from {self.partner.call}")
            return
        try:
            bulletin = self.store.ensure_bulletin(rubric, prop.sender)
        except ValueError:
            self._log(f"BBS fwd: rubric {rubric!r} invalid - message dropped")
            return
        msg = self.store.add_message(bulletin.id, prop.sender, title, body,
                                     created=created, source="sf")
        self._record_bid(prop.bid, msgid=msg.msgid)
        self.store.mark_fwd_sent(msg.msgid, self.partner.call)
        self._log_rx("bulletin", rubric, title, prop.sender, "", prop.bid)
        self._log(f"BBS fwd: {prop.bid} -> {rubric} #{msg.no} from "
                  f"{self.partner.call}")
        if self.on_store is not None:
            self.on_store(msg, rubric)
        if prop.board.upper() == "$WP":
            self._ingest_wp_body(body)

    def _ingest_wp_body(self, body: str) -> None:
        if not hasattr(self.store, "set_mybbs"):
            return
        for line in (body or "").splitlines():
            m = _WP_LINE_RE.match(line)
            if not m:
                continue
            call, bbs = m.group(1).upper(), m.group(2).upper()
            if not valid_call(call) or not valid_bbs_address(bbs):
                continue
            try:
                self.store.set_mybbs(call, bbs, source="wp")
            except Exception:
                pass

    def _store_private_message(self, prop: Proposal, title: str, body: str) -> None:
        if has_r_loop(body, self.own_call):
            self._log(f"BBS fwd: R-loop on private {prop.bid} from {self.partner.call} dropped")
            self._record_bid(prop.bid)
            return
        if self.store.has_fwd_bid(prop.bid):
            return
        recipient = base_call(prop.board).upper()
        sender = (prop.sender or "").strip().upper()
        if self._is_private_for_us(prop):
            clean_body = _strip_r_headers(body)
            self._record_bid(prop.bid)
            # Sonderfall White Pages: DB0RES & Co. schicken die WP-Aktualisierung
            # als privates Proposal mit dem Board-/Empfaengerfeld "WP".  Das ist
            # kein Rufzeichen, sondern die besondere Rubrik ($WP) und wird direkt
            # in die MyBBS-Liste uebernommen statt als Postfach-Mail zu scheitern.
            if (prop.board or "").strip().upper() in ("WP", "$WP") or recipient == "WP":
                self._ingest_wp_body(clean_body)
                self._log(f"BBS fwd: private {prop.bid} WP update from {sender} ingested")
                return
            if not valid_call(recipient):
                self._log(f"BBS fwd: private {prop.bid} invalid recipient {recipient} dropped")
                return
            if self.private_deliver is not None:
                err = self.private_deliver(sender, recipient, title, clean_body)
                if err:
                    self._log(f"BBS fwd: private {prop.bid} -> {recipient} failed: {err}")
                else:
                    self._log_rx("private", "", title, sender, recipient, prop.bid)
                    self._log(f"BBS fwd: private {prop.bid} from {sender} -> "
                              f"{recipient}@{prop.target} (GNOS Postfach)")
            else:
                self._log(f"BBS fwd: private {prop.bid} for {recipient} (no private_deliver)")
            return
        if not valid_call(recipient):
            self._record_bid(prop.bid)
            self._log(f"BBS fwd: private {prop.bid} invalid recipient {recipient} dropped")
            return
        if hasattr(self.store, "queue_private_fwd"):
            fwd_body = prepend_r_line(body, self.haddress, 0)
            self.store.queue_private_fwd(
                sender, recipient, prop.target, title, fwd_body, bid=prop.bid
            )
            self._record_bid(prop.bid)
            target = (prop.target or "").strip().lstrip("@").upper()
            recip_target = f"{recipient}@{target}" if target else recipient
            self._log_rx("transit", "", title, sender, recip_target, prop.bid)
            self._log(f"BBS fwd: private transit {prop.bid} {sender} -> "
                      f"{recipient}@{prop.target}")

    def _log_rx(self, kind: str, rubric: str, title: str, sender: str,
                recipient: str, bid: str) -> None:
        """Schreibt den S&F-Eingang ins Protokoll, ohne den Forward zu stoeren."""
        if not hasattr(self.store, "log_fwd_rx"):
            return
        try:
            self.store.log_fwd_rx(
                partner=self.partner.call,
                kind=kind,
                rubric=rubric,
                title=title,
                sender=sender,
                recipient=recipient,
                bid=bid,
                session=self.session_ts,
            )
        except Exception as exc:
            self._log(f"BBS fwd: rx log warning: {exc}")

    def _record_bid(self, bid: str, msgid: str = "") -> None:
        self.store.record_fwd_bid(bid, msgid=msgid, partner=self.partner.call,
                                  direction="in")

    def _on_fs(self, line: str) -> None:
        if self.state != "wait_fs":
            return
        status = (line[2:].strip() if len(line) > 2 else "").replace(" ", "")
        if len(status) < len(self.sent):
            self._send_line("*** fbbstatus too short")
            self._abort()
            return
        for ch in status[:len(self.sent)]:
            if ch not in "+-=HRE":
                self._send_line("*** invalid fbbstatus character")
                self._abort()
                return
        for i, item in enumerate(self.sent):
            ch = status[i]
            skip_key = f"priv:{item.priv_id}" if item.priv_id is not None else item.msg.msgid
            if ch in "+H":
                self._send_raw(item.text)
                self.pending_sent.append(item)
            elif ch in "-R":
                # Partner hat die Mail schon (-) oder lehnt sie ab (R) -> nicht erneut anbieten
                if item.priv_id is not None and hasattr(self.store, "mark_private_fwd_sent"):
                    self.store.mark_private_fwd_sent(item.priv_id, self.partner.call)
                elif item.msg is not None:
                    self.store.mark_fwd_sent(item.msg.msgid, self.partner.call)
                self._session_skip.add(skip_key)
            elif ch == "E":
                self._log(f"BBS fwd ({self.partner.call}): proposal error FS E for {item.proposal.bid}")
                self._session_skip.add(skip_key)
            elif ch == "=":
                self._session_skip.add(skip_key)
        self.sent = []
        self.state = "wait_proposal"

    def _on_ff(self) -> None:
        self._flush_pending_sent()
        self._begin_send_turn()

    def _on_fq(self) -> None:
        self._flush_pending_sent()
        self.finished = True
        self.state = "done"

    def _on_error(self) -> None:
        self._abort()

    def _abort(self) -> None:
        self.finished = True
        self.state = "done"
        self.rx_title = None
        self.rx_body = []
        self.rx_bytes = 0
        self.rx_queue = []
        self.rx_proposal = None
        self.rli_current = None

    def _flush_pending_sent(self) -> None:
        for item in self.pending_sent:
            if item.priv_id is not None and hasattr(self.store, "mark_private_fwd_sent"):
                self.store.mark_private_fwd_sent(item.priv_id, self.partner.call)
                self.store.record_fwd_bid(item.proposal.bid, msgid="",
                                          partner=self.partner.call, direction="out")
            elif item.msg is not None:
                self.store.mark_fwd_sent(item.msg.msgid, self.partner.call)
                self.store.record_fwd_bid(item.proposal.bid, msgid=item.msg.msgid,
                                          partner=self.partner.call, direction="out")
        self.pending_sent = []

    def _begin_send_turn(self) -> None:
        candidates = self._collect_candidates()
        if candidates:
            self._i_empty = False
            self.sent = candidates
            lines = [item.proposal.line() for item in candidates]
            self._block_lines = lines
            for ln in lines:
                self._send_line(ln)
            self._send_line(f"F> {proposal_checksum(lines):02X}")
            self.state = "wait_fs"
        elif self._i_empty:
            self._send_line("FQ")
            self.finished = True
            self.state = "done"
        else:
            self._i_empty = True
            self._send_line("FF")
            self.state = "wait_proposal"

    def _collect_candidates(self) -> list[_Sent]:
        out: list[_Sent] = []
        if hasattr(self.store, "list_private_fwd_candidates"):
            for pm in self.store.list_private_fwd_candidates(limit=MAX_PROPOSALS):
                skip_key = f"priv:{pm['id']}"
                if skip_key in self._session_skip:
                    continue
                if has_r_loop(pm["body"], self.own_call):
                    continue
                dest = (pm.get("dest_bbs") or "").strip().lstrip("@").upper()
                if not dest or _is_own_bbs(dest, self.own_call, self.haddress):
                    known = self.store.get_mybbs(pm["recipient"]) if hasattr(self.store, "get_mybbs") else None
                    dest = known if (known and not _is_own_bbs(known, self.own_call, self.haddress)) else self.partner.call.split("-")[0].upper()
                bid = (pm["bid"] or make_bid(pm["id"], self.own_call))[:MAX_BID]
                body = prepend_r_line(pm["body"], self.haddress or self.own_call, pm["id"], bid=bid)
                text = _format_fbb_payload(pm["title"] or "-", body)
                prop = Proposal(
                    verb="FB", typ="P",
                    sender=(base_call(pm["sender"] or self.own_call) or base_call(self.own_call)).upper()[:6],
                    target=dest,
                    board=base_call(pm["recipient"]).upper()[:6],
                    bid=bid,
                    size=len(text),
                )
                out.append(_Sent(proposal=prop, msg=None, text=text, priv_id=pm["id"]))
                if len(out) >= MAX_PROPOSALS:
                    return out
        for rule in self.partner.rules_for("out"):
            for msg in self.store.list_fwd_candidates(
                    rule.rubric, self.partner.call, limit=MAX_PROPOSALS):
                if msg.msgid in self._session_skip:
                    continue
                if (msg.dist or "").upper() == "LOCAL":
                    continue
                if has_r_loop(msg.body, self.own_call):
                    continue
                body = msg.body
                if msg.att_name:
                    note = (f"[Attachment not forwarded: {msg.att_name} "
                            f"({msg.att_size} bytes)]")
                    body = f"{body}\n{note}" if body else note
                bid = make_bid(msg.id, self.own_call)
                body = prepend_r_line(body, self.haddress or self.own_call, msg.no, bid=bid)
                text = _format_fbb_payload(msg.title, body)
                msg_dist = (msg.dist or "").strip().upper().lstrip("@")
                target = msg_dist if msg_dist else self._target_field(rule, self.partner.call)
                sender = (base_call(msg.creator or self.own_call) or base_call(self.own_call)).upper()[:6]
                prop = Proposal(verb="FB", typ="B", sender=sender,
                                target=target, board=rule.board,
                                bid=bid, size=len(text))
                out.append(_Sent(proposal=prop, msg=msg, text=text))
                if len(out) >= MAX_PROPOSALS:
                    return out
        return out

    @staticmethod
    def _target_field(rule: BoardRule, fallback: str = "WW") -> str:
        """Ziel fuer den Vorschlag ohne fuehrendes ``@`` (OpenBCM: ``DL``, ``WW``)."""
        t = (rule.target or "").strip().lstrip("@")
        if not t or t == "*":
            return (fallback or "WW").strip().upper().split("-")[0]
        return t.upper()

    # -- RLI (Rueckfall) ---------------------------------------------------
    _RLI_SEND_RE = re.compile(
        r"^(?:S|SB|SP|ST)\s+(\S+)\s+@\s*(\S*)\s*<\s*(\S+)\s*\$(\S+)\s*$",
        re.IGNORECASE)

    def _feed_rli(self, line: str) -> None:
        if self.state == "rli_recv":
            self._on_rli_message_line(line)
            return
        verb = line.strip().split(None, 1)[0].upper() if line.strip() else ""
        if line.startswith("***"):
            self._abort()
        elif self.state == "rli_wait_ok" and verb in ("OK", "NO"):
            self._on_rli_ok_no(verb)
        elif self.state == "rli_wait_ack" and line.strip() == ">":
            self._on_rli_ack()
        elif verb in ("S", "SB", "SP", "ST"):
            self._on_rli_send(line)
        elif verb == "F>":
            self._begin_rli_send_turn()
        elif verb in ("B", "Q", "FQ"):
            self._flush_pending_sent()
            self.finished = True
            self.state = "done"

    def _on_rli_send(self, line: str) -> None:
        m = self._RLI_SEND_RE.match(line.strip())
        if not m:
            self._send_line("NO")
            return
        verb = line.strip().split(None, 1)[0].upper()
        board, dist, sender, bid = m.groups()
        if self.store.has_fwd_bid(bid):
            self._send_line("NO")
            return
        if verb == "SP":
            prop = Proposal(typ="P", board=board, target=dist, sender=sender, bid=bid)
            code, accept = self._decide(prop)
            if not accept:
                self._send_line("NO")
                return
            self.rli_current = ("P", board, dist, sender, bid, None)
        else:
            rule = self.partner.rule_for_board(board, "in")
            if rule is None and not self.partner.unknown_board:
                self._send_line("NO")
                return
            self.rli_current = ("B", board, dist, sender, bid, rule)
        self._send_line("OK")
        self.rx_title = None
        self.rx_body = []
        self.rx_bytes = 0
        self.state = "rli_recv"

    def _on_rli_message_line(self, line: str) -> None:
        if self.rx_title is None:
            if line.strip() in ("/EX", "\x1a"):
                self.rx_title = "-"
                self._finish_rli_message()
                return
            self.rx_title = line[:MAX_TITLE]
            return
        if "\x1a" in line or line.strip() == "/EX":
            if line.strip() != "/EX":
                before = line.split("\x1a", 1)[0]
                if before and not self._append_rx_line(before):
                    return
            self._finish_rli_message()
            return
        self._append_rx_line(line)

    def _finish_rli_message(self) -> None:
        typ, board, dist, sender, bid, rule = self.rli_current
        title = self.rx_title or "-"
        body = "\n".join(self.rx_body).rstrip("\n")
        self.rx_title = None
        self.rx_body = []
        self.rx_bytes = 0
        self.rli_current = None
        if typ == "P":
            self._store_private_message(
                Proposal(typ="P", board=board, target=dist, sender=sender, bid=bid),
                title, body,
            )
        else:
            rubric = self._target_rubric(board, rule)
            self._store_message(Proposal(board=board, sender=sender, bid=bid),
                                rubric, title, body)
        self._send_line(">")
        self.state = "rli_wait"

    def _begin_rli_send_turn(self) -> None:
        candidates = self._collect_candidates()
        if not candidates:
            self._flush_pending_sent()
            self._send_line("B")
            self.finished = True
            self.state = "done"
            return
        self._rli_sent = candidates[0]
        p = self._rli_sent.proposal
        dist = p.target[1:] if p.target.startswith("@") else p.target
        cmd = "SP" if (p.typ or "").upper() == "P" else "SB"
        self._send_line(f"{cmd} {p.board} @ {dist} < {p.sender} ${p.bid}")
        self.state = "rli_wait_ok"

    def _on_rli_ok_no(self, verb: str) -> None:
        if verb == "OK":
            self._send_raw(self._rli_sent.text)
            self.state = "rli_wait_ack"
        else:
            self._rli_sent = None
            self._send_line("F>")
            self.state = "rli_wait"

    def _on_rli_ack(self) -> None:
        item = self._rli_sent
        if item is not None:
            if item.priv_id is not None and hasattr(self.store, "mark_private_fwd_sent"):
                self.store.mark_private_fwd_sent(item.priv_id, self.partner.call)
                self.store.record_fwd_bid(item.proposal.bid, msgid="",
                                          partner=self.partner.call, direction="out")
            elif item.msg is not None:
                self.store.mark_fwd_sent(item.msg.msgid, self.partner.call)
                self.store.record_fwd_bid(item.proposal.bid, msgid=item.msg.msgid,
                                          partner=self.partner.call, direction="out")
            self._rli_sent = None
        self._send_line("F>")
        self.state = "rli_wait"


def run_telnet_forward(
    store: BoxStore,
    partner: FwdPartner,
    own_call: str,
    haddress: str = "",
    version: str = "0.0.0",
    on_store: Optional[Callable[[BoxMessage, str], None]] = None,
    private_deliver: Optional[Callable[[str, str, str, str], str]] = None,
    log: Optional[Callable[[str], None]] = None,
    timeout: float = 30.0,
) -> tuple[bool, str]:
    """Fuehrt einen ausgehenden Store-and-Forward-Lauf per Telnet aus."""
    import socket
    from .telnet_bbs import TelnetLineChannel

    log_fn = log or (lambda _s: None)
    raw = (partner.path or "").strip()
    if not raw.lower().startswith("telnet:"):
        return False, f"unsupported path: {raw}"
    rest = raw.split(":", 1)[1]
    host, sep, port_str = rest.rpartition(":")
    if not sep or not host:
        return False, f"invalid telnet path: {raw}"
    try:
        port = int(port_str)
    except ValueError:
        return False, f"invalid telnet port: {port_str}"
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        return False, f"connect {host}:{port} failed: {exc}"

    ch = TelnetLineChannel(sock)
    try:
        # OpenBCM-Anmeldeablauf: Leerzeile, eigenes Rufzeichen, optional Passwort
        ch.send_line("")
        ch.send_line((own_call or "").strip().upper())
        if partner.password:
            ch.send_line(partner.password)

        sess = FbbForwardSession(
            store=store,
            partner=partner,
            own_call=own_call,
            haddress=haddress,
            role="out",
            transport=ch,
            on_store=on_store,
            private_deliver=private_deliver,
            log=log_fn,
            version=version,
        )
        # Auf Partner-SID warten (Banner/Prompt davor ueberlesen)
        deadline = time.monotonic() + timeout
        while not sess.finished and time.monotonic() < deadline:
            rem = max(0.2, deadline - time.monotonic())
            line = ch.read_line(rem, preserve_ctrl_z=True)
            if line is None:
                return False, "connection closed before SID"
            if sess.state == "wait_sid":
                if parse_sid(line) is None and "[" in line and "$]" in line:
                    idx = line.find("[")
                    end = line.find("$]", idx)
                    if end > idx:
                        line = line[idx:end + 2]
                if parse_sid(line) is None:
                    continue
            sess.feed_line(line)
        while not sess.finished:
            line = ch.read_line(300.0, preserve_ctrl_z=True)
            if line is None:
                return False, "connection closed during forward"
            sess.feed_line(line)
        return True, "ok"
    finally:
        ch.close()


__all__ = [
    "BoardRule", "FwdConfig", "FwdPartner", "FwdScheduler", "Proposal",
    "SidInfo", "FbbForwardSession", "LineTransport",
    "decode_fwd_bytes", "encode_fwd_text", "first_r_timestamp",
    "has_r_loop", "load_fwd_config", "make_bid", "make_sid",
    "parse_bbs_address", "parse_proposal",
    "parse_sid", "prepend_r_line", "proposal_checksum",
]
